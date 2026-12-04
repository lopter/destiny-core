# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import contextlib
import logging
import subprocess
import sys
import tempfile

import pexpect  # type: ignore

from collections.abc import Generator
from pathlib import Path

from . import utils


DEFAULT_SYSCTLS: dict[str, str] = {
    # Disable the *per-destination* ICMP error rate limiter that otherwise
    # makes mtr read false loss at the gateway hop. v4 keeps a global backstop
    # (net.ipv4.icmp_msgs_per_sec, ~1000/s, untouched), so 0 is safe there. v6
    # on the gateway's kernel has no such global cap, so keep a small nonzero
    # per-dest limit (50ms => ~20 errors/s/target; ~20x the monitoring's need).
    "net.ipv4.icmp_ratelimit": "0",
    "net.ipv6.icmp.ratelimit": "50",
    # UniFi OS routes IPv4 egress purely by fwmark, yet leaves rp_filter at its
    # firmware default of 2 (loose) on every interface. fib_validate_source()
    # ignores skb->mark unless src_valid_mark is set, so the reverse lookup for
    # a LAN client's reply runs unmarked and can only succeed via UniFi's
    # `from all lookup <wan>` rule -- which its WAN-failover code deletes and
    # never re-adds, silently discarding every WAN->LAN reply until a reboot.
    # Setting this makes that lookup honour the mark UBIOS_WF_RESTORE_MARK has
    # already restored in mangle PREROUTING, so the return path stops depending
    # on a rule we do not own. src_valid_mark is OR-combined over `all` and the
    # interface (IN_DEV_ORCONF), so `all` also covers interfaces created later,
    # such as ppp1 after a redial; rp_filter is max-combined and cannot be
    # relaxed that way. Unsolicited inbound traffic carries no mark and stays
    # rejected.
    "net.ipv4.conf.all.src_valid_mark": "1",
    # The gateway's own replies to WAN traffic are routed unmarked, so they
    # depend on UniFi's `from <wan address> lookup <wan>` rule, which the same
    # failover code can also drop: the public address then stops answering.
    # fwmark_reflect makes socketless replies (ICMP echo replies and errors,
    # RSTs) carry the mark UBIOS_WF_IN_WANS set on the inbound packet, so they
    # leave through the WAN they came in on. Replies to LAN hosts still resolve
    # in `main`, whose rule precedes the fwmark ones.
    "net.ipv4.fwmark_reflect": "1",
    "net.ipv6.fwmark_reflect": "1",
    # Same for connections accepted by the gateway's own TCP listeners: the
    # accepted socket inherits the SYN's mark, from the SYN-ACK on. Despite its
    # name, this one covers v6 too.
    "net.ipv4.tcp_fwmark_accept": "1",
}

# Applied on every UDM boot by systemd-sysctl, so it survives reboots;
# firmware upgrades wipe /etc and are repaired by the next reconcile.
DROPIN_PATH = "/etc/sysctl.d/99-clan-destiny.conf"

# Relative to the home directory of the SSH user. A firmware upgrade wipes it,
# as it wipes /etc, and the next reconcile writes it again.
AUTHORIZED_KEYS_PATH = ".ssh/authorized_keys"

# Host-key checking is disabled on purpose: the gateway host key lives in wiped
# storage and rotates across firmware upgrades. host->gateway is a wired LAN.
_SSH_OPTS: tuple[str, ...] = (
    "-o", "StrictHostKeyChecking=no",
    "-o", "UserKnownHostsFile=/dev/null",
    "-o", "ConnectTimeout=15",
)
_PASSWORD_PROMPT = r"[Pp]assword:"
_SSH_TIMEOUT = 30  # seconds to wait for the password prompt / EOF


@click.group(help="Ubiquiti UniFi OS (UDM) operations")
def udm() -> None:
    pass


@udm.command(
    name="reconcile",
    help="Re-apply kernel tunables and policy routing to a UDM.",
)
@click.option("--host", required=True, help="UDM management IP or hostname.")
@click.option("--user", default="root", show_default=True)
@click.option(
    "--routing-policy-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="JSON array of `ip rule` routing-policy rules to reconcile.",
)
@click.option(
    "--password-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Read the SSH password here; prompt interactively if unset.",
)
@click.option(
    "--authorized-keys-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help=(
        "Make the authorized keys of the SSH user on the UDM equal to this "
        "file: a key that is not in it is removed. Without this option the "
        "file on the UDM is left as it is."
    ),
)
def reconcile(
    host: str,
    user: str,
    routing_policy_file: Path | None,
    password_file: Path | None,
    authorized_keys_file: Path | None,
) -> None:
    dest = f"{user}@{host}"
    # Parse the policy before touching the network so a bad file fails fast.
    rules = []
    if routing_policy_file is not None:
        rules = utils.udm.load_routing_policy(routing_policy_file)
    with _control_master(host, user, password_file) as ssh:
        body = "".join(f"{k} = {v}\n" for k, v in DEFAULT_SYSCTLS.items())
        with tempfile.NamedTemporaryFile("w", suffix=".conf") as dropin:
            dropin.write(body)
            dropin.flush()
            target = f"{dest}:{DROPIN_PATH}"
            subprocess.run(["scp", *ssh, dropin.name, target], check=True)
        settings = [f"{k}={v}" for k, v in DEFAULT_SYSCTLS.items()]
        subprocess.run(
            ["ssh", *ssh, dest, "sysctl", "-w", *settings], check=True,
        )
        _reconcile_routing_policy(ssh, dest, rules)
        if authorized_keys_file is not None:
            wanted = authorized_keys_file.read_text()
            _reconcile_authorized_keys(ssh, dest, wanted)
    logging.info("Reconciled UDM %s", host)


def _reconcile_routing_policy(
    ssh: tuple[str, ...],
    dest: str,
    rules: list[utils.udm.PolicyRule],
) -> None:
    """Reconcile the rules against what is already installed, touching only
    those that are missing or wrong. A steady-state run mutates nothing, so
    it never blips traffic. A rule that must change is deleted then re-added
    (a brief gap the kill-switch pref covers, and only on an actual change);
    rules dropped from the policy are not pruned and clear on the next UDM
    reboot/re-provision. The reconcile owns only the prefs it is handed, so
    those prefs must stay clear of the ones UniFi assigns."""
    rules_by_family: dict[utils.udm.Family, list[utils.udm.PolicyRule]] = {}
    for rule in rules:
        rules_by_family.setdefault(rule.family, []).append(rule)
    for family, family_rules in rules_by_family.items():
        installed = _rule_bodies(ssh, dest, family)
        for rule in family_rules:
            if installed.get(rule.priority) == rule.show_body():
                continue  # already present and correct — leave it in place
            subprocess.run(
                ["ssh", *ssh, dest, *rule.del_argv()],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            subprocess.run(["ssh", *ssh, dest, *rule.add_argv()], check=True)


def _rule_bodies(
    ssh: tuple[str, ...],
    dest: str,
    family: utils.udm.Family,
) -> dict[int, str]:
    """Map pref -> whitespace-normalized rule body from `ip rule show` for one
    family, so the caller can compare against PolicyRule.show_body()."""
    shown = subprocess.run(
        ["ssh", *ssh, dest, "ip", family.ip_flag, "rule", "show"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    bodies: dict[int, str] = {}
    for line in shown.splitlines():
        pref, sep, body = line.partition(":")
        if sep and pref.strip().isdigit():
            bodies[int(pref.strip())] = " ".join(body.split())
    return bodies


def _reconcile_authorized_keys(
    ssh: tuple[str, ...],
    dest: str,
    wanted: str,
) -> None:
    """Make the authorized keys of the SSH user equal to `wanted`. A
    steady-state run writes nothing. A file that does not exist counts as
    empty, so no keys wanted and no file is a steady state too."""
    installed = subprocess.run(
        ["ssh", *ssh, dest, "cat", AUTHORIZED_KEYS_PATH],
        check=False,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ).stdout
    if installed == wanted:
        return
    # sshd reads the file at each login: the rename gives it the old keys or
    # the new ones, never a part of them.
    staged = f"{AUTHORIZED_KEYS_PATH}.new"
    write = (
        f"umask 077 && mkdir -p .ssh && cat > {staged} "
        f"&& mv {staged} {AUTHORIZED_KEYS_PATH}"
    )
    argv = ["ssh", *ssh, dest, write]
    subprocess.run(argv, check=True, input=wanted, text=True)
    logging.info("Replaced %s on %s", AUTHORIZED_KEYS_PATH, dest)


@contextlib.contextmanager
def _control_master(
    host: str,
    user: str,
    password_file: Path | None,
) -> Generator[tuple[str, ...]]:
    """Open a persistent SSH ControlMaster, authenticate once (password from
    --password-file or an interactive prompt), and yield the ssh/scp options
    that reuse it. Tear the master down on exit."""
    if password_file is not None:
        password = password_file.read_text().strip()
    else:
        password = click.prompt("UDM SSH password", hide_input=True)
    with tempfile.TemporaryDirectory(prefix="clan-destiny-udm-") as tmp:
        socket = str(Path(tmp) / "control")
        shared = (*_SSH_OPTS, "-o", f"ControlPath={socket}")
        master = pexpect.spawn(
            "ssh",
            ["-M", "-o", "ControlPersist=yes", *shared,
             f"{user}@{host}", "true"],
            timeout=_SSH_TIMEOUT,
            encoding="utf-8",
        )
        try:
            if master.expect([_PASSWORD_PROMPT, pexpect.EOF]) == 0:
                master.sendline(password)
                master.expect(pexpect.EOF)
        except pexpect.TIMEOUT:
            master.close(force=True)
            logging.error(
                "no SSH password prompt from %s within %ss "
                "(unreachable, or an unexpected prompt)",
                host, _SSH_TIMEOUT,
            )
            sys.exit(1)
        master.close()
        if master.exitstatus != 0:
            logging.error(
                "opening ssh master to %s failed (status %s)",
                host, master.exitstatus,
            )
            sys.exit(1)
        try:
            yield shared
        finally:
            subprocess.run(
                ["ssh", "-O", "exit", *shared, f"{user}@{host}"],
                check=False,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

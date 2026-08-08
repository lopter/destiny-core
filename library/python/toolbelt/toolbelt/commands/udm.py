import click
import contextlib
import logging
import subprocess
import sys
import tempfile

import pexpect  # type: ignore

from collections.abc import Iterator
from pathlib import Path


# Disable the *per-destination* ICMP error rate limiter that otherwise makes
# mtr read false loss at the gateway hop. v4 keeps a global backstop
# (net.ipv4.icmp_msgs_per_sec, ~1000/s, untouched), so 0 is safe there. v6 on
# the gateway's kernel has no such global cap, so keep a small nonzero per-dest
# limit (50ms => ~20 errors/s/target; ~20x the monitoring's need).
DEFAULT_SYSCTLS: dict[str, str] = {
    "net.ipv4.icmp_ratelimit": "0",
    "net.ipv6.icmp.ratelimit": "50",
}

# Applied on every UDM boot by systemd-sysctl, so it survives reboots;
# firmware upgrades wipe /etc and are repaired by the next reconcile.
DROPIN_PATH = "/etc/sysctl.d/99-clan-destiny.conf"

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


@udm.command(name="reconcile", help="Re-apply kernel tunables to a UDM.")
@click.option("--host", required=True, help="UDM management IP or hostname.")
@click.option("--user", default="root", show_default=True)
@click.option(
    "--password-file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    help="Read the SSH password here; prompt interactively if unset.",
)
def reconcile(host: str, user: str, password_file: Path | None) -> None:
    dest = f"{user}@{host}"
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
    logging.info("Reconciled UDM %s", host)


@contextlib.contextmanager
def _control_master(
    host: str,
    user: str,
    password_file: Path | None,
) -> Iterator[tuple[str, ...]]:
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

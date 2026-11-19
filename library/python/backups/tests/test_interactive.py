# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the interactive commands (spec AR-1§4.4, AR-1§4.5).

Two concerns, in this order:

1. The rendered rsync dump.sh/restore.sh are run through a shell, so the rsync
   command must survive re-tokenisation: the whole `ssh -F none -o ... -i KEY
   -i CERT` transport has to reach rsync as ONE `--rsh=` argument (else the
   shell splits it and the ssh options are handed to rsync instead of ssh),
   while the cert path — minted just-in-time into "$d" — must stay an
   expandable `$CERT` reference (not a literal `'$CERT'` shlex.quote would
   otherwise produce).
2. Locality: both commands must refuse a job this host does not own.
"""

import contextlib
import os
import shlex
import shutil

import pytest

from click.testing import CliRunner, Result
from dobles import expect, InstanceDouble  # type: ignore[import-untyped]
from pathlib import Path
from typing import NamedTuple

from clan_destiny.backups import __main__, config, ssh_ca
from clan_destiny.backups.job import RsyncBackupJob

FQDN = "client.kalessin.fr"
OTHER = "other.kalessin.fr"
SHELL = "/test/bin/shell"


def test_rendered_dump_uses_expandable_cert(tmp_path: Path) -> None:
    script = _rendered(tmp_path, "dump.sh")
    # The cert path is minted at run time, so the rendered command must keep a
    # live, expandable $CERT — not a literal the shell would pass verbatim.
    assert "$CERT" in script
    assert "'$CERT'" not in script  # single-quoted would not expand
    assert "__CERT__" not in script  # the sentinel was substituted
    # The host private key keeps its real path inside the transport command.
    assert str(tmp_path / "host") in script


def test_rendered_restore_uses_expandable_cert(tmp_path: Path) -> None:
    script = _rendered(tmp_path, "restore.sh")
    assert "$CERT" in script
    assert "'$CERT'" not in script
    assert "__CERT__" not in script


def test_rendered_rsh_survives_shell_tokenisation(tmp_path: Path) -> None:
    # Regression guard: shlex.split mimics the shell that runs the script. The
    # whole ssh transport must come back as a SINGLE --rsh= argument; if it is
    # not quoted, the shell splits it and every ssh option (-F, -o ..., -i ...)
    # is handed to rsync instead of ssh.
    scripts = _render_both(tmp_path)
    for name, script in scripts.items():
        tokens = _rsync_tokens(script)
        rsh = [t for t in tokens if t.startswith("--rsh=")]
        assert len(rsh) == 1, (name, tokens)
        # The transport options live INSIDE that one token, not as bare argv.
        assert "ssh -F none" in rsh[0]
        assert "-i $CERT" in rsh[0]
        for leaked in ("-F", "none", "-o", "BatchMode=yes", "-i"):
            assert leaked not in tokens, (name, leaked, tokens)


def _rsync_tokens(script: str) -> list[str]:
    line = next(
        each for each in script.splitlines() if each.startswith("rsync ")
    )
    return shlex.split(line)


def _rendered(tmp_path: Path, name: str) -> str:
    return _render_both(tmp_path)[name]


def _render_both(tmp_path: Path) -> dict[str, str]:
    ssh_config = _ssh(tmp_path)
    # RsyncBackupJob.__init__ builds an ssh_ca.Client (which would log into
    # OpenBao); stub the constructor — rendering never uses the client. One
    # render writes BOTH scripts, so the stub is set up exactly once (dobles
    # replaces ssh_ca.Client for the test, so re-stubbing it would fail).
    client = InstanceDouble("clan_destiny.backups.ssh_ca.Client")
    expect(ssh_ca).Client.with_args(ssh_config).and_return(client).once()
    job = RsyncBackupJob("j", _rsync_job(), ssh_config)
    dest = tmp_path / "scripts"
    dest.mkdir()
    job.render_interactive_scripts(
        dest, config_path=tmp_path / "cfg.json"
    )
    return {
        "dump.sh": (dest / "dump.sh").read_text(),
        "restore.sh": (dest / "restore.sh").read_text(),
    }


def _ssh(tmp_path: Path) -> config.SSH:
    pub = tmp_path / "host.pub"
    pub.write_text("ssh-ed25519 AAAA host")
    priv = tmp_path / "host"
    priv.write_text("priv")
    ca_pub = tmp_path / "ca.pub"
    ca_pub.write_text("ssh-ed25519 BBBB ca")
    rid = tmp_path / "rid"
    rid.write_text("r")
    sid = tmp_path / "sid"
    sid.write_text("s")
    return config.SSH(
        ca=config.OpenBao(
            addr="https://vault.test:8200",
            role_id_path=rid,
            secret_id_path=sid,
            engine_path="ssh-backups-ca",
            signer_role="sshd-agent",
            public_key_path=str(ca_pub),
        ),
        public_key_path=pub,
        private_key_path=priv,
    )


def _rsync_job() -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RSYNC,
        direction=config.BackupDirection.PUSH,
        local_host=FQDN,
        local_path="/srv/data/",
        remote_host="peer",
        remote_path="/backups/data/",
    )


# ========================================================================== #
# Locality: the config lists every job of the FLEET, so `interactive` and
# `interactive-issue-cert` must refuse a job this host does not own. Neither
# command checks that itself; both build the job through
# `BackupJob.from_name_and_config`, which holds the rule (spec AR-1§4.4), and
# report what it says. `interactive` would otherwise render runnable scripts
# for another host's job — reading a local_path that does not exist here, with
# no hooks, and `restore.sh` runs `rsync --delete`.
# ========================================================================== #


class RejectCase(NamedTuple):
    # The subcommand and its job argument, as typed on the command line.
    argv: tuple[str, ...]
    # Every fragment must appear in the output, so a case pins the whole
    # reason rather than just its first clause.
    fragments: tuple[str, ...]


_OWNER_FRAGMENTS = (
    "job theirs runs on " + OTHER,
    "not on this host (" + FQDN + ")",
    "run the command on " + OTHER,
)
_UNKNOWN_FRAGMENTS = ("unknown job nope", "this config lists: mine, theirs")

_REJECTED: dict[str, RejectCase] = {
    "interactive-refuses-a-foreign-job": RejectCase(
        argv=("interactive", "theirs"), fragments=_OWNER_FRAGMENTS
    ),
    "interactive-lists-the-known-jobs": RejectCase(
        argv=("interactive", "nope"), fragments=_UNKNOWN_FRAGMENTS
    ),
    "issue-cert-refuses-a-foreign-job": RejectCase(
        argv=("interactive-issue-cert", "theirs"),
        fragments=_OWNER_FRAGMENTS,
    ),
    "issue-cert-lists-the-known-jobs": RejectCase(
        argv=("interactive-issue-cert", "nope"),
        fragments=_UNKNOWN_FRAGMENTS,
    ),
}


@pytest.mark.parametrize(
    "case", tuple(_REJECTED.values()), ids=tuple(_REJECTED)
)
def test_command_refuses(case: RejectCase, tmp_path: Path) -> None:
    expect(ssh_ca).Client.never()
    result = _run(tmp_path, case.argv)
    assert result.exit_code != 0
    for fragment in case.fragments:
        assert fragment in result.output


def test_interactive_renders_scripts_for_a_local_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The positive counterpart: a job this host owns still gets its scripts.
    # `interactive` ends in os.execvp, which would replace the test process,
    # and it chdirs into the temp dir it just made; double both. `expect`,
    # because reaching the subshell IS the behaviour under test.
    client = InstanceDouble("clan_destiny.backups.ssh_ca.Client")
    # `from_name_and_config` builds the rsync job, whose cert client this
    # replaces; rendering never uses it, but it must still be constructed.
    expect(ssh_ca).Client.with_args(_ssh(tmp_path)).and_return(client).once()
    expect(os).chdir.with_args_validator(_is_script_dir).once()
    monkeypatch.setenv("SHELL", SHELL)
    expect(os).execvp.with_args(SHELL, [SHELL]).once()

    result = _run(tmp_path, ("interactive", "mine"))

    assert result.exit_code == 0, result.output
    rendered = _rendered_dir(result.output)
    try:
        assert (rendered / "dump.sh").is_file()
        assert (rendered / "restore.sh").is_file()
    finally:
        shutil.rmtree(rendered, ignore_errors=True)


def test_issue_cert_mints_for_a_local_job(tmp_path: Path) -> None:
    cert = tmp_path / "signed-cert.pub"
    cert.write_text("ssh-ed25519-cert-v01@openssh.com AAAA")
    client = InstanceDouble("clan_destiny.backups.ssh_ca.Client")
    # Twice: once inside the rsync job `from_name_and_config` builds, and once
    # by the command itself to mint the cert.
    expect(ssh_ca).Client.with_args(_ssh(tmp_path)).and_return(client).twice()
    # issue_cert is a context manager yielding the signed cert's path.
    expect(client).issue_cert.with_args(id="interactive-mine").and_return(
        contextlib.nullcontext(cert)
    ).once()
    out_dir = tmp_path / "run"

    result = _run(
        tmp_path,
        ("interactive-issue-cert", "mine", "--out-dir", str(out_dir)),
    )

    assert result.exit_code == 0, result.output
    dest = out_dir / "clan-destiny-backups-mine-cert.pub"
    # stdout is exactly the path, which the rendered scripts read as $CERT.
    assert result.output.strip() == str(dest)
    assert dest.is_file()


def _is_script_dir(path: Path) -> bool:
    return all((path / name).is_file() for name in ("dump.sh", "restore.sh"))


def _rendered_dir(output: str) -> Path:
    prefix = "Debug scripts for mine written to "
    line = next(each for each in output.splitlines() if each.startswith(prefix))
    return Path(line.removeprefix(prefix).rstrip("."))


def _run(tmp_path: Path, argv: tuple[str, ...]) -> Result:
    # Drive the real CLI group so `config.load` and the root
    # `--config-path` param (which `interactive` reads back) are exercised
    # too. mix_stderr is gone in click 8.2: `output` already holds both.
    config_path = tmp_path / "clan-destiny-backups.json"
    config_path.write_text(_fleet_config(tmp_path).model_dump_json())
    return CliRunner().invoke(__main__.main, ["-c", str(config_path), *argv])


def _fleet_config(tmp_path: Path) -> config.Config:
    # One job this host owns and one it does not, as every host now carries.
    return config.Config(
        fqdn=FQDN,
        ssh=_ssh(tmp_path),
        jobs_by_name={
            "mine": _rsync_job(),
            "theirs": config.BackupJob(
                type=config.BackupType.RSYNC,
                direction=config.BackupDirection.PUSH,
                local_host=OTHER,
                local_path="/srv/elsewhere/",
                remote_host="peer",
                remote_path="/backups/elsewhere/",
            ),
        },
    )

# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the interactive script renderer (spec AR-1§4.4).

The rendered rsync dump.sh/restore.sh are run through a shell, so the rsync
command must survive re-tokenisation: the whole `ssh -F none -o ... -i KEY -i
CERT` transport has to reach rsync as ONE `--rsh=` argument (else the shell
splits it and the ssh options are handed to rsync instead of ssh), while the
cert path — minted just-in-time into "$d" — must stay an expandable `$CERT`
reference (not a literal `'$CERT'` shlex.quote would otherwise produce).
"""

import shlex

from pathlib import Path

from dobles import expect, InstanceDouble  # type: ignore[import-untyped]

from clan_destiny.backups import config, ssh_ca
from clan_destiny.backups.job import RsyncBackupJob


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
    expect(ssh_ca).Client.and_return(client)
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
        local_host="client",
        local_path="/srv/data/",
        remote_host="peer",
        remote_path="/backups/data/",
    )

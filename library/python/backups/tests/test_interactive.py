"""Unit tests for the interactive script renderer (spec §4.4).

The rendered rsync dump.sh/restore.sh mint a certificate just-in-time into
"$d" and must actually *use* it: the `-i` for the cert has to be an
expandable shell reference, not a literal `'$CERT'` (which mirror_copy's
shlex.quote would otherwise produce).
"""

from pathlib import Path

from dobles import expect, InstanceDouble  # type: ignore[import-untyped]

from clan_destiny.backups import config, ssh_ca
from clan_destiny.backups.job import RsyncBackupJob


def _rsync_job() -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RSYNC,
        direction=config.BackupDirection.PUSH,
        local_host="client",
        local_path="/srv/data/",
        remote_host="peer",
        remote_path="/backups/data/",
    )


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


def _rendered(tmp_path: Path, name: str) -> str:
    ssh_config = _ssh(tmp_path)
    # RsyncBackupJob.__init__ builds an ssh_ca.Client (which would log into
    # OpenBao); stub the constructor — rendering never uses the client.
    client = InstanceDouble("clan_destiny.backups.ssh_ca.Client")
    expect(ssh_ca).Client.and_return(client)
    job = RsyncBackupJob("j", _rsync_job(), ssh_config)
    dest = tmp_path / "scripts"
    dest.mkdir()
    job.render_interactive_scripts(
        dest, config_path=tmp_path / "cfg.json", self_bin="/bin/cdb"
    )
    return (dest / name).read_text()


def test_rendered_dump_uses_expandable_cert(tmp_path: Path) -> None:
    script = _rendered(tmp_path, "dump.sh")
    # The cert -i must be the expandable shell variable, not a literal that
    # the shell passes through verbatim.
    assert '-i "$CERT"' in script
    assert "-i '$CERT'" not in script
    assert "__CERT__" not in script
    # The host private key keeps its proper (quoted) path.
    assert str(tmp_path / "host") in script


def test_rendered_restore_uses_expandable_cert(tmp_path: Path) -> None:
    script = _rendered(tmp_path, "restore.sh")
    assert '-i "$CERT"' in script
    assert "-i '$CERT'" not in script

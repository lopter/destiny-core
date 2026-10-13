# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Unit tests for the config schema changes (spec AR-1§1, AR-1§7.5). Pure, no
doubles.

Covers: fqdn is required; hooks are push-only (AR-1§1.3); ssh is required
whenever the host is an rsync client OR server (AR-1§1.6); restic required for
local B2 jobs.

One table for every model (BackupJob, Config, ZfsSettings, OpenBao), grouped by
comment banner. A case is `build` + `expected`; `build` returns the model under
test typed as `object` because the value is discarded — a case asserts only
whether *construction* raises / warns, never on the built value (that would
test pydantic, not our validators). Behaviour the code actually derives is
covered by the remote_endpoint tests at the end.

The parametrized `case` fixture feeds two aliased fixtures the test takes as
arguments — a `validate` thunk (the deferred construction) and an
`expected_outcome` — so the body reads `with expected_outcome: validate()`.
"""

import contextlib
import functools
import json

import pydantic
import pytest

from click.testing import CliRunner
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from clan_destiny.backups import __main__, config

FQDN = "host.kalessin.fr"

# The `expected` slot of every case: pytest.raises(...) for a reject,
# pytest.warns(...) for the zfs-pull warning, contextlib.nullcontext() for a
# valid build. The entered value is never bound (no `as`), so this union only
# pins the closed set of outcomes. RaisesExc and WarningsRecorder are public
# pytest exports; pytest.warns returns a WarningsChecker, a WarningsRecorder
# subclass, so the public base covers it without a private import.
type ExpectedOutcome = (
    pytest.RaisesExc[BaseException]
    | pytest.WarningsRecorder
    | contextlib.nullcontext[None]
)

# Builds the model under test; the result is discarded — a case asserts only on
# whether *construction* raises / warns, never on the built value. Typed
# `object` (not Any): every model-returning builder is assignable to it by
# return covariance, and `object` stays sound where `Any` would not.
type ModelBuilder = Callable[[Path], object]


@dataclass(frozen=True)
class Case:
    build: ModelBuilder
    expected: ExpectedOutcome


_CASES: dict[str, Case] = {
    # ----- BackupJob: field validators + validate_job_requirements --------- #
    # Push + a hook is accepted (the positive counterpart to the pull reject).
    "hooks-allowed-on-push": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            pre_dump_command="/nix/store/x/bin/pre",
        ),
        expected=contextlib.nullcontext(),
    ),
    "hooks-rejected-on-pull": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            direction=config.BackupDirection.PULL,
            post_restore_command="/nix/store/x/bin/post",
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="hooks are only supported on push",
        ),
    ),
    # Field-level (not cross-field) validator on the hook path.
    "hook-path-must-be-absolute": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            pre_dump_command="relative/path",
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="path must be absolute"
        ),
    ),
    "local-host-required": Case(
        build=lambda _tmp: _rsync_job(
            local_host="", remote_host="peer.kalessin.fr"
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="local_host is required"
        ),
    ),
    "rsync-remote-host-required": Case(
        build=lambda _tmp: _rsync_job(local_host=FQDN, remote_host=""),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="remote_host is required for rsync jobs",
        ),
    ),
    "rsync-remote-path-required": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN, remote_host="peer.kalessin.fr", remote_path=""
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="remote_path is required for rsync jobs",
        ),
    ),
    "rsync-paths-must-be-absolute": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            local_path="relative/path",
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="rsync local_path/remote_path must be absolute",
        ),
    ),
    "zfs-remote-host-required": Case(
        build=lambda _tmp: _zfs_job(local_host=FQDN, remote_host=""),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="remote_host is required for zfs jobs",
        ),
    ),
    "zfs-remote-path-required": Case(
        build=lambda _tmp: _zfs_job(local_host=FQDN, remote_path=""),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="remote_path is required for zfs jobs",
        ),
    ),
    "zfs-paths-must-be-dataset-names": Case(
        build=lambda _tmp: _zfs_job(
            local_host=FQDN, local_path="/not/a/dataset"
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="zfs local_path/remote_path must be dataset names",
        ),
    ),
    "restic-retention-required": Case(
        build=lambda _tmp: _b2_job(local_host=FQDN, retention=""),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="retention is required for restic-b2 jobs",
        ),
    ),
    "restic-push-only": Case(
        build=lambda _tmp: _b2_job(
            local_host=FQDN, direction=config.BackupDirection.PULL
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="restic-b2 jobs only support push direction",
        ),
    ),
    "restic-local-path-must-be-absolute": Case(
        build=lambda _tmp: _b2_job(local_host=FQDN, local_path="relative"),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="restic local_path must be absolute",
        ),
    ),
    "zfs-raw-send-only-for-zfs": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            zfs_raw_send=True,
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="zfsRawSend is only valid for zfs jobs",
        ),
    ),
    "zfs-retention-only-for-zfs": Case(
        build=lambda _tmp: _rsync_job(
            local_host=FQDN,
            remote_host="peer.kalessin.fr",
            zfs_retention=config.ZfsRetention(),
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="zfsRetention is only valid for zfs jobs",
        ),
    ),
    "retention-string-is-restic-only": Case(
        build=lambda _tmp: _zfs_job(local_host=FQDN, retention="6m"),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="is only valid for restic-b2 jobs",
        ),
    ),
    # ----- Config: validate_config_requirements ---------------------------- #
    "requires-fqdn": Case(
        build=lambda _tmp: config.Config(  # type: ignore[call-arg]
            jobs_by_name={}
        ),
        expected=pytest.raises(pydantic.ValidationError),
    ),
    "ssh-required-when-host-is-client": Case(
        # local_host == fqdn -> this host is the client -> ssh is required.
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(
                    local_host=FQDN, remote_host="peer.kalessin.fr"
                )
            },
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="ssh config is missing"
        ),
    ),
    "ssh-required-when-host-is-server": Case(
        # remote_host == fqdn -> this host is the server (runs sshd-agent) ->
        # ssh is required even with no LOCAL job (the AR-1§1.6 gap fix).
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(
                    local_host="peer.kalessin.fr", remote_host=FQDN
                )
            },
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="ssh config is missing"
        ),
    ),
    "ssh-not-required-when-host-uninvolved": Case(
        # Neither client nor server for the only rsync job -> ssh may be None,
        # so construction is accepted.
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(
                    local_host="a.kalessin.fr", remote_host="b.kalessin.fr"
                )
            },
        ),
        expected=contextlib.nullcontext(),
    ),
    "restic-required-for-local-b2": Case(
        build=lambda tmp: config.Config(
            fqdn=FQDN,
            restic=None,
            jobs_by_name={
                "b": _b2_job(local_host=FQDN, password_path=_write_pw(tmp))
            },
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="restic config is missing"
        ),
    ),
    "password-required-for-local-b2": Case(
        # local_host == fqdn -> this host owns the B2 job -> a password file is
        # required (strict where it matters: the ashpool case).
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            restic=None,
            jobs_by_name={"b": _b2_job(local_host=FQDN)},
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="runs on this host but has no password file",
        ),
    ),
    "password-not-required-for-non-local-b2": Case(
        # local_host != fqdn -> this host does not own the B2 job; the
        # fleet-wide jobsByName still carries it, but construction is accepted
        # here (the wintermute case that carries ashpool's B2 jobs).
        build=lambda _tmp: config.Config(
            fqdn="wks-sfo-wintermute.kalessin.fr",
            restic=None,
            jobs_by_name={
                "certbot_on_b2": _b2_job(
                    local_host="nsrv-sfo-ashpool.kalessin.fr"
                )
            },
        ),
        expected=contextlib.nullcontext(),
    ),
    # ----- Config: the owning host checks its own hook programs ------------ #
    "local-job-hook-must-exist": Case(
        # A hook is a store path the owning host's clan service role put on
        # its own row. If it names nothing, the orchestrator fails with ENOENT
        # at run time -- possibly after a pre-dump hook already changed state.
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(
                    local_host=FQDN,
                    remote_host="peer.kalessin.fr",
                    pre_dump_command="/nix/store/absent/bin/pre",
                )
            },
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="hook pre_dump_command is not a file",
        ),
    ),
    "local-job-hook-that-exists-is-accepted": Case(
        # A local rsync job makes this host the client, so `ssh` is required
        # too; the point of the case is that the hook check passes.
        build=lambda tmp: config.Config(
            fqdn=FQDN,
            ssh=_ssh(tmp),
            jobs_by_name={
                "j": _rsync_job(
                    local_host=FQDN,
                    remote_host="peer.kalessin.fr",
                    pre_dump_command=str(_write_hook(tmp)),
                )
            },
        ),
        expected=contextlib.nullcontext(),
    ),
    "non-local-job-hook-is-not-checked": Case(
        # Only the owning host can check a hook, so the same absent path on
        # another host's row must load. Every host carries every row, and a
        # hook there would be that host's own store path anyway.
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _rsync_job(
                    local_host="other.kalessin.fr",
                    remote_host="peer.kalessin.fr",
                    pre_dump_command="/nix/store/absent/bin/pre",
                )
            },
        ),
        expected=contextlib.nullcontext(),
    ),
    # ----- Config: validate_config_requirements, continued ----------------- #
    "zfs-targets-must-be-unique": Case(
        # Two zfs jobs sharing (remote_host, remote_path) would interleave
        # streams onto one backup dataset; rejected fleet-wide (AR-2§2.3/AR-2§4.4).
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "a": _zfs_job(local_host="a.kalessin.fr"),
                "b": _zfs_job(local_host="b.kalessin.fr"),
            },
        ),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="backup datasets must be unique",
        ),
    ),
    "ssh-required-counts-a-zfs-job": Case(
        # A zfs job involving this host requires ssh too (not just rsync, AR-2§4.4).
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={"j": _zfs_job(local_host=FQDN)},
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="ssh config is missing"
        ),
    ),
    "warn-on-zfs-pull": Case(
        # restore-pull is unsupported; the validator WARNS (not errors — a
        # dump-pull is valid) so it surfaces in validate-config (AR-2§2.5.3).
        build=lambda _tmp: config.Config(
            fqdn=FQDN,
            ssh=None,
            jobs_by_name={
                "j": _zfs_job(
                    local_host="other.kalessin.fr",
                    direction=config.BackupDirection.PULL,
                )
            },
        ),
        expected=pytest.warns(UserWarning, match="restore is unsupported"),
    ),
    # ----- ZfsSettings: sync_snap_prefix field validators ------------------ #
    "sync-snap-prefix-charset": Case(
        build=lambda _tmp: config.ZfsSettings(sync_snap_prefix="bad prefix:"),
        expected=pytest.raises(
            pydantic.ValidationError,
            match="sync_snap_prefix must be leading-alnum",
        ),
    ),
    "sync-snap-prefix-too-long": Case(
        build=lambda _tmp: config.ZfsSettings(
            sync_snap_prefix="a" * 40 + ":"
        ),
        expected=pytest.raises(
            pydantic.ValidationError, match="sync_snap_prefix is too long"
        ),
    ),
    # ----- OpenBao: TLS-server-name derivation field validator ------------- #
    "openbao-tls-server-name-underivable": Case(
        build=lambda tmp: _openbao(tmp, addr=""),
        expected=pytest.raises(
            pydantic.ValidationError, match="cannot be derived from addr"
        ),
    ),
}


@pytest.fixture(params=tuple(_CASES.values()), ids=tuple(_CASES))
def case(request: pytest.FixtureRequest) -> Case:
    return request.param


@pytest.fixture
def validate(case: Case, tmp_path: Path) -> Callable[[], object]:
    return functools.partial(case.build, tmp_path)


@pytest.fixture
def expected_outcome(case: Case) -> ExpectedOutcome:
    return case.expected


def test_config_validation(
    validate: Callable[[], object],
    expected_outcome: ExpectedOutcome,
) -> None:
    with expected_outcome:
        validate()


# ========================================================================== #
# remote_endpoint — field default + camelCase (de)serialization
# (addendum: spec-addendum-remote-endpoint.md). These DO assert derived
# behaviour (the alias the Nix module's JSON relies on), so they are real
# positive tests rather than the framework-echoing kind we dropped.
# ========================================================================== #


def test_remote_endpoint_defaults_none() -> None:
    job = _rsync_job(local_host=FQDN, remote_host="peer.kalessin.fr")
    assert job.remote_endpoint is None


def test_remote_endpoint_camel_case_roundtrip() -> None:
    # The NixOS module emits the camelCase key `remoteEndpoint`; the model
    # reads it via its alias. Use model_validate_json (the model is
    # strict=True, so JSON parsing — not dict validation — performs the
    # str->enum/Path coercion the module's JSON relies on).
    job = config.BackupJob.model_validate_json(
        json.dumps(
            {
                "type": "rsync",
                "direction": "push",
                "localHost": FQDN,
                "localPath": "/srv/data",
                "remoteHost": "peer.kalessin.fr",
                "remotePath": "/backups/data",
                "remoteEndpoint": "[2001:db8::1]",
            }
        )
    )
    assert job.remote_endpoint == "[2001:db8::1]"
    # model_dump_json defaults to field (snake_case) names, like the other
    # fields, and populate_by_name lets it round-trip straight back in.
    dumped = job.model_dump_json()
    assert '"remote_endpoint":"[2001:db8::1]"' in dumped
    assert (
        config.BackupJob.model_validate_json(dumped).remote_endpoint
        == "[2001:db8::1]"
    )


# ========================================================================== #
# `validate-config --ignore-missing-paths`: the Nix `checkPhase` validates the
# rendered JSON inside the build sandbox, where a hook's store path is not yet
# realized. The flag is documented as ignoring "validation errors for files
# that don't exist", and `hook_not_file` is one, so it must be skipped there
# and reported without the flag.
# ========================================================================== #


def test_ignore_missing_paths_skips_an_absent_hook(tmp_path: Path) -> None:
    config_path = tmp_path / "clan-destiny-backups.json"
    config_path.write_text(
        json.dumps(
            {
                "fqdn": FQDN,
                "jobs_by_name": {
                    "j": {
                        "type": "rsync",
                        "direction": "push",
                        "local_host": FQDN,
                        "local_path": "/srv/data",
                        "remote_host": "peer.kalessin.fr",
                        "remote_path": "/backups/data",
                        "pre_dump_command": "/nix/store/absent/bin/pre",
                    }
                },
            }
        )
    )
    runner = CliRunner()

    skipped = runner.invoke(
        __main__.main,
        ["-c", str(config_path), "validate-config",
         "--ignore-missing-paths"],
    )
    reported = runner.invoke(
        __main__.main, ["-c", str(config_path), "validate-config"]
    )

    # Without the flag the only error left is the absent hook; `ssh config is
    # missing` is a plain value_error the flag never hides, so asserting a
    # clean exit WITH the flag also proves the hook error is what it skipped.
    assert skipped.exit_code == 0, skipped.output
    assert reported.exit_code != 0
    assert "hook pre_dump_command is not a file" in reported.output


# --------------------------------------------------------------------------- #
# Construction helpers — each returns one concrete model, so a case only has to
# spell out the field that trips (or satisfies) the validator under test. Kept
# at the bottom; the `build` lambdas above reference them lazily (resolved when
# a test runs, not at import), so definition order is free. Only the two
# helpers that create on-disk files for `FilePath` fields consume tmp_path
# (`_write_pw` for the B2 password, `_openbao` for the role/secret-id files);
# every other case ignores it as `_tmp`.
# --------------------------------------------------------------------------- #


def _rsync_job(
    *,
    local_host: str,
    remote_host: str,
    direction: config.BackupDirection = config.BackupDirection.PUSH,
    **overrides: object,
) -> config.BackupJob:
    fields: dict[str, object] = {
        "type": config.BackupType.RSYNC,
        "direction": direction,
        "local_host": local_host,
        "local_path": "/srv/data",
        "remote_host": remote_host,
        "remote_path": "/backups/data",
        **overrides,
    }
    return config.BackupJob.model_validate(fields)


def _zfs_job(
    *,
    local_host: str,
    direction: config.BackupDirection = config.BackupDirection.PUSH,
    **overrides: object,
) -> config.BackupJob:
    fields: dict[str, object] = {
        "type": config.BackupType.ZFS,
        "direction": direction,
        "local_host": local_host,
        "local_path": "tank/source",
        "remote_host": "peer.kalessin.fr",
        "remote_path": "tank/backup",
        **overrides,
    }
    return config.BackupJob.model_validate(fields)


def _b2_job(
    *,
    local_host: str,
    direction: config.BackupDirection = config.BackupDirection.PUSH,
    local_path: str = "/srv/db",
    retention: str = "6m",
    password_path: Path | None = None,
) -> config.BackupJob:
    return config.BackupJob(
        type=config.BackupType.RESTIC_B2,
        direction=direction,
        local_host=local_host,
        local_path=local_path,
        retention=retention,
        password_path=password_path,
    )


def _ssh(tmp_path: Path) -> config.SSH:
    pub = tmp_path / "host.pub"
    pub.write_text("ssh-ed25519 AAAA host")
    priv = tmp_path / "host"
    priv.write_text("priv")
    return config.SSH(
        ca=_openbao(tmp_path),
        public_key_path=pub,
        private_key_path=priv,
    )


def _openbao(
    tmp_path: Path, *, addr: str = "https://vault.test:8200"
) -> config.OpenBao:
    role_id = tmp_path / "role_id"
    role_id.write_text("r")
    secret_id = tmp_path / "secret_id"
    secret_id.write_text("s")
    return config.OpenBao(
        addr=addr,
        role_id_path=role_id,
        secret_id_path=secret_id,
        engine_path="ssh-backups-ca",
        signer_role="sshd-agent",
        public_key_path="/abs/ca.pub",
    )


def _write_pw(tmp_path: Path) -> Path:
    pw = tmp_path / "pw"
    pw.write_text("secret")  # password_path is a FilePath; it must exist.
    return pw


def _write_hook(tmp_path: Path) -> Path:
    # A hook field is an AbsolutePath, not a FilePath, so pydantic itself
    # never checks it; validate_config_requirements does, for a local job.
    hook = tmp_path / "pre"
    hook.write_text("#!/bin/sh\n")
    return hook

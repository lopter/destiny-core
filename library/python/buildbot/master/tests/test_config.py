# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests that load the master configuration with buildbot, and check its
builders, schedulers and settings.

`MasterConfig.loadFromDict` does the checks of `buildbot checkconfig`.
"""

import json
from pathlib import Path

import buildbot.config.master as master_config
import click.testing
import pytest

from clan_destiny.buildbot.master import config
from clan_destiny.buildbot.master import settings as master_settings
from clan_destiny.buildbot.master.builders import hold as builders_hold
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    constants,
    tables,
)
from clan_destiny.buildbot.master.codebases.clan_destiny import (
    settings as codebase_settings,
)
from clan_destiny.buildbot.master.commands import validate_config

from . import fixtures

DATA = fixtures.DATA


@pytest.fixture
def loaded(
    settings: master_settings.Settings,
) -> master_config.MasterConfig:
    return master_config.MasterConfig.loadFromDict(
        config.initialize(settings), "master.cfg"
    )


def test_it_loads(loaded: master_config.MasterConfig) -> None:
    """buildbot loads the configuration, or raises `ConfigErrors`."""
    assert loaded.builders
    assert loaded.schedulers


def test_every_built_machine_has_a_pipeline_and_a_deployment(
    loaded: master_config.MasterConfig,
) -> None:
    names = {builder.name for builder in loaded.builders}
    for machine, _ in tables.Ownership.built():
        assert constants.builder_build_name(machine) in names
        assert constants.builder_deploy_name(machine) in names


def test_an_unbuilt_machine_gets_no_builder(
    loaded: master_config.MasterConfig,
) -> None:
    """A machine that the clan does not build has no builder."""
    whole = tables.Ownership.from_path(DATA / "ownership.json")
    unbuilt = [
        name for name, entry in whole.machines.items() if not entry.buildable
    ]
    assert unbuilt, "the fixture needs a machine it does not build"
    for machine in unbuilt:
        for builder in loaded.builders:
            assert machine not in builder.name


def test_there_is_one_evaluation_builder_for_the_whole_fleet(
    loaded: master_config.MasterConfig,
) -> None:
    names = {builder.name for builder in loaded.builders}
    assert "eval" in names
    for machine, _entry in tables.Ownership.built():
        assert f"eval-{machine}" not in names


def test_the_evaluation_builder_holds_and_collapses_by_generation(
    loaded: master_config.MasterConfig,
) -> None:
    (builder,) = [
        builder
        for builder in loaded.builders
        if builder.name == constants.BUILDER_EVAL
    ]
    assert builder.canStartBuild is builders_hold.can_start_build
    assert builder.collapseRequests is builders_hold.collapse_requests


def test_no_force_scheduler_names_a_machine_pipeline(
    loaded: master_config.MasterConfig,
) -> None:
    """No force scheduler starts a `build-<machine>` builder.

    Only an evaluation gives the inputs of that builder.
    """
    for name, scheduler in loaded.schedulers.items():
        if not name.startswith("force-"):
            continue
        for builder in scheduler.builderNames:
            assert not builder.startswith("build-")


def test_every_triggerable_scheduler_owns_one_builder(
    loaded: master_config.MasterConfig,
) -> None:
    """Each trigger and force scheduler has one builder.

    buildbot's `trigger()` starts a build on each builder of the scheduler.
    """
    for name, scheduler in loaded.schedulers.items():
        if name.startswith(("trigger-", "force-")):
            assert len(scheduler.builderNames) == 1


def test_the_dummy_builder_has_a_scheduler_to_reach_it(
    loaded: master_config.MasterConfig,
) -> None:
    """A scheduler starts the `eval-failed` builder.

    The evaluation step gets that scheduler from the scheduler manager,
    which raises if it does not exist.
    """
    reached = {
        builder
        for scheduler in loaded.schedulers.values()
        for builder in scheduler.builderNames
    }
    assert "eval-failed" in reached


def test_the_web_interface_is_a_filesystem_socket(
    loaded: master_config.MasterConfig,
) -> None:
    """The web interface listens on a socket, not on a TCP port.

    Only nginx can open the socket, so only nginx can send the identity
    header.
    """
    assert str(loaded.www["port"]).startswith("unix:")
    assert "change_hook_dialects" not in loaded.www


def test_the_worker_listener_is_ssl_with_a_key_and_a_certificate(
    loaded: master_config.MasterConfig,
) -> None:
    """The worker endpoint is `ssl:`, with a key and a certificate.

    The Twisted `tls:` server parser takes a PEM directory, not these
    parameters. `caCertsDir=` is only for a client, and the server parser
    raises `TypeError` for it.
    """
    descriptor = loaded.protocols["pb"]["port"]
    assert descriptor.startswith("ssl:")
    assert "privateKey=" in descriptor
    assert "certKey=" in descriptor
    assert "caCertsDir=" not in descriptor


def test_the_database_url_names_the_socket_in_the_query(
    loaded: master_config.MasterConfig,
) -> None:
    """The socket directory is in the query, and not in the host.

    SQLAlchemy does not decode a percent-encoded host, so the driver gets
    the host name `%2Frun%2Fpostgresql`.
    """
    assert "%2f" not in loaded.db.db_url.lower()
    with pytest.raises(ValueError, match="percent-encodes"):
        master_settings.Database(
            url="postgresql://%2Frun%2Fpostgresql/buildbot-master"
        )


def _rendered_with_secrets_at(directory: Path, secret: str) -> Path:
    """Write settings in which the two password paths are `secret`."""
    rendered = fixtures.write(directory)
    tree = json.loads(rendered.read_text())
    tree["workers"]["latent"]["passwordPath"] = secret
    tree["changeSource"]["passwordPath"] = secret
    rendered.write_text(json.dumps(tree))
    return rendered


def test_validate_config_reads_no_secret(tmp_path: Path) -> None:
    """`validate-config` succeeds when the secret files do not exist.

    The command runs in the Nix build, which has no secrets.
    """
    rendered = _rendered_with_secrets_at(
        tmp_path / "absent", "/run/secrets/does-not-exist"
    )
    result = click.testing.CliRunner().invoke(
        validate_config.validate_config, ["--settings", str(rendered)]
    )
    assert result.exit_code == 0, result.output
    assert "builder(s)" in result.output


def test_validate_config_refuses_a_relative_secret_path(
    tmp_path: Path,
) -> None:
    """`validate-config` refuses a relative secret path with a message."""
    rendered = _rendered_with_secrets_at(tmp_path / "relative", "password")
    result = click.testing.CliRunner().invoke(
        validate_config.validate_config, ["--settings", str(rendered)]
    )
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "not absolute" in result.output
    assert str(rendered) in result.output


@pytest.mark.parametrize(
    "content",
    ["not json", "{}"],
    ids=["unparseable", "missing-sections"],
)
def test_validate_config_names_the_option_a_bad_file_came_from(
    tmp_path: Path, content: str
) -> None:
    """The error names `--settings`, not the environment variable."""
    rendered = tmp_path / "settings.json"
    rendered.write_text(content)
    result = click.testing.CliRunner().invoke(
        validate_config.validate_config, ["--settings", str(rendered)]
    )
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "--settings" in result.output
    assert str(rendered) in result.output
    assert master_settings.SETTINGS_PATH_VARIABLE not in result.output
    assert "Traceback" not in result.output


def test_the_master_names_the_variable_its_path_came_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The error of the master names the environment variable."""
    missing = tmp_path / "absent.json"
    monkeypatch.setenv(master_settings.SETTINGS_PATH_VARIABLE, str(missing))
    with pytest.raises(master_settings.Error) as raised:
        master_settings.Settings.from_env()
    message = str(raised.value)
    assert message.startswith(master_settings.SETTINGS_PATH_VARIABLE)
    assert str(missing) in message


def test_the_master_reads_the_secret_files(tmp_path: Path) -> None:
    """`initialize()` reads the secret files, and names a missing one."""
    rendered = _rendered_with_secrets_at(
        tmp_path / "absent", "/run/secrets/does-not-exist"
    )
    built = master_settings.Settings.from_path(rendered)
    with pytest.raises(master_settings.Error, match="does-not-exist"):
        config.initialize(built)


def test_the_evaluation_step_outlasts_the_client() -> None:
    """The step time limit must be longer than the client timeout."""
    with pytest.raises(ValueError, match="must be longer"):
        codebase_settings.Services(
            evaluator_socket_path=Path("/run/clan-evaluator/sock"),
            evaluator_client_timeout_sec=600,
            evaluator_step_max_time_sec=600,
        )


@pytest.mark.parametrize(
    "field",
    [
        "register_root_max_time_sec",
        "add_signatures_max_time_sec",
        "probe_max_time_sec",
    ],
)
def test_an_ssh_step_outlasts_the_ssh_connect_timeout(field: str) -> None:
    """The step time limit must be longer than the connect timeout of ssh.

    Then an unreachable host gives the error of ssh, not a step timeout.
    """
    identity = codebase_settings.SshIdentity(
        identity_path=Path("/run/credentials/id"),
        known_hosts_path=Path("/etc/ssh/ssh_known_hosts"),
    )
    with pytest.raises(ValueError, match="greater than 10"):
        codebase_settings.Deploy.model_validate(
            {"master": identity, "worker": identity, field: 10}
        )
    defaults = codebase_settings.Deploy(master=identity, worker=identity)
    assert getattr(defaults, field) > 10

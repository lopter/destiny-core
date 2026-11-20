# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The settings of the master deployment.

Nix renders the settings into a JSON file. The environment variable
`CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS` gives the path of this file.
The settings give secrets as paths, not values, because the environment
of a process is visible in `/proc/<pid>/environ` and `systemctl show`.

The paths are `Path` and not `FilePath`, because `validate-config` runs
in a Nix build where the secrets do not exist. `config.initialize()`
installs the settings, and other modules read them with `current()`.
"""

import contextlib
import functools
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Annotated, Self

import pydantic
import pydantic.alias_generators

#: The environment variable that gives the path of the settings file.
SETTINGS_PATH_VARIABLE = "CLAN_DESTINY_BUILDBOT_MASTER_SETTINGS"


class Error(Exception):
    """The settings are not valid or not available."""


#: A port that is not privileged.
Port = Annotated[int, pydantic.Field(ge=1024, le=65535)]

#: A unix socket path. On Linux, `sun_path` holds 108 bytes, with the
#: terminator.
UnixSocketPath = Annotated[
    Path, pydantic.AfterValidator(lambda p: _within_sun_path(p))
]

#: A request header name with no underscore. nginx drops a header with
#: an underscore, because `underscores_in_headers` is off. The request
#: then becomes anonymous.
HeaderName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9-]{0,62}$")
]

#: A MAC address in lower case, with colons.
MacAddress = Annotated[
    str, pydantic.StringConstraints(pattern=r"^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
]

#: A network interface name. `IFNAMSIZ` is 16 bytes, with the terminator.
InterfaceName = Annotated[
    str, pydantic.StringConstraints(pattern=r"^[A-Za-z0-9._-]{1,15}$")
]

#: A domain name with two or more labels.
_LABEL = r"[a-z0-9]([a-z0-9-]*[a-z0-9])?"
DomainName = Annotated[
    str,
    pydantic.StringConstraints(pattern=rf"^{_LABEL}(\.{_LABEL})+$"),
]


def _within_sun_path(path: Path) -> Path:
    encoded = len(str(path).encode()) + 1
    if encoded > 108:
        raise ValueError(
            f"{path} is {encoded} bytes with its terminator, and a unix "
            "socket address holds 108: a longer path binds nowhere, and "
            "the failure would be at the bind rather than here"
        )
    return path


class BaseModel(pydantic.BaseModel):
    """The base of the settings models: strict, frozen, camelCase keys."""

    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class Web(BaseModel):
    """The settings of the web interface."""

    #: The public URL of the web interface, for links and the origin check.
    url: pydantic.HttpUrl
    title: str = pydantic.Field(min_length=1)
    title_url: pydantic.HttpUrl
    socket_path: UnixSocketPath
    #: The header in which nginx sends the authenticated login.
    auth_header: HeaderName
    #: If True, an anonymous session can read. It has no default, so that
    #: a missing value does not open the interface.
    allow_anonymous_read: bool
    #: The domain of the email of each user. `RolesFromOwner` compares
    #: only the email.
    email_domain: DomainName

    @property
    def socket_descriptor(self) -> str:
        """The `strports` descriptor of the web interface socket.

        Twisted does the `chmod` after the `bind`, so the socket has the
        mode `0777 & ~umask` for a short time. `RuntimeDirectoryMode=0750`
        of the unit is the access control.
        """
        return f"unix:{self.socket_path}:mode=660"


class Database(BaseModel):
    """The PostgreSQL database, on a unix socket with peer authentication.

    The URL has no host, no user and no password. The `host` query
    parameter gives the socket directory.
    """

    url: str = pydantic.Field(min_length=1)

    @pydantic.field_validator("url")
    @classmethod
    def _host_is_not_percent_encoded(cls, url: str) -> str:
        """Refuse a percent-encoded socket directory in the host.

        libpq accepts `postgresql://%2Frun%2Fpostgresql/db`. SQLAlchemy
        does not decode the host, so the connection fails.
        """
        if "%2f" in url.lower():
            raise ValueError(
                f"{url} percent-encodes a socket directory, which "
                "SQLAlchemy passes to the driver undecoded. Name the "
                "directory in the query instead: "
                "`postgresql+psycopg2:///<db>?host=/run/postgresql`"
            )
        return url


class PbListener(BaseModel):
    """The PB listener of the workers and the change source."""

    port: Port
    cert_chain_path: Path
    key_path: Path

    @property
    def descriptor(self) -> str:
        """The `strports` descriptor of the PB listener.

        The twisted `tls:` server parser takes a PEM directory, so this
        uses `ssl:`. `_parseSSL` has no `caCertsDir=`, and raises
        `TypeError` for it. The listener binds all addresses, because the
        tailnet address does not exist before `tailscaled` authenticates.
        The firewall limits the port to the tailnet.
        """
        key = f"privateKey={self.key_path}"
        cert = f"certKey={self.cert_chain_path}"
        return f"ssl:{self.port}:{key}:{cert}"


class WakeOnLan(BaseModel):
    """The Wake-on-LAN target of the build host.

    The magic packet goes on the local network, not on the tailnet, so
    the settings give the interface.
    """

    mac: MacAddress
    interface: InterfaceName


class LocalWorker(BaseModel):
    """The worker on the host of the master, for the deployment builders."""

    host: str = pydantic.Field(min_length=1)


class LatentWorker(BaseModel):
    """The worker on the build host, which the master wakes when needed."""

    host: str = pydantic.Field(min_length=1)
    password_path: Path
    wake_on_lan: WakeOnLan


class Workers(BaseModel):
    """The two workers and their PB listener."""

    pb: PbListener
    local: LocalWorker
    latent: LatentWorker


class ChangeSource(BaseModel):
    """The account of the PB change source."""

    password_path: Path


class Host(BaseModel):
    #: The name of the host of the master in the machines of its fleet.
    machine: str = pydantic.Field(min_length=1)
    #: The file that gives the generation of the master unit that is
    #: installed on this host. It contains the path of the settings file
    #: of that unit, with optional whitespace around it.
    installed_generation_path: Path


class Settings(BaseModel):
    """The settings of the master.

    `codebases` maps the name of a codebase to the path of its own
    settings file. The module of the codebase reads and validates this
    file.
    """

    web: Web
    database: Database
    workers: Workers
    change_source: ChangeSource
    host: Host
    codebases: dict[str, Path] = pydantic.Field(min_length=1)

    @classmethod
    def from_path(cls, path: Path) -> Self:
        """Read the settings from `path`.

        Raises:
            Error: The file cannot be read or is not valid.
        """
        try:
            return cls.model_validate_json(path.read_text())
        except (OSError, ValueError) as ex:
            raise Error(f"{path} is not a usable settings file: {ex}") from ex

    @classmethod
    def from_env(cls) -> Self:
        """Read the settings from the file in `SETTINGS_PATH_VARIABLE`.

        Raises:
            Error: The variable is not set, or the file is not valid.
        """
        path = _path_from_env()
        try:
            return cls.from_path(Path(path))
        except Error as ex:
            raise Error(f"{SETTINGS_PATH_VARIABLE} names {ex}") from ex

    def codebase_path(self, name: str) -> Path:
        """Return the path of the settings file of codebase `name`.

        Raises:
            Error: `codebases` does not contain `name`.
        """
        try:
            return self.codebases[name]
        except KeyError as ex:
            raise Error(
                f"this master builds {', '.join(sorted(self.codebases))} "
                f"and not {name}, so {name} has no settings file. Add it "
                "to the `codebases` of the master's settings"
            ) from ex


# The value stays the same for the life of the process, also if a caller
# changes the environment.
@functools.cache
def running_generation() -> str:
    return _path_from_env()


def _path_from_env() -> str:
    try:
        return os.environ[SETTINGS_PATH_VARIABLE]
    except KeyError as ex:
        raise Error(
            f"{SETTINGS_PATH_VARIABLE} is not set, so this master has "
            "been told nothing about where it runs. The unit passes it; "
            "a master started by hand has to as well"
        ) from ex


def read_installed_generation() -> str:
    path = current().host.installed_generation_path
    try:
        generation = path.read_text().strip()
    except OSError as ex:
        raise Error(
            f"{path} is named by `host.installedGenerationPath` in the "
            f"master's settings and cannot be read: {ex}. Deploy the host "
            "of the master with a configuration that writes this file, or "
            "correct the setting"
        ) from ex
    if not Path(generation).is_absolute():
        raise Error(
            f"{path} is named by `host.installedGenerationPath` in the "
            f"master's settings and contains {generation!r}, which is not "
            "the absolute path of a settings file. Deploy the host of the "
            "master with a configuration that writes this path, or correct "
            "the setting"
        )
    return generation


#: A function that returns the secret at a path.
SecretReader = Callable[[Path], str]

#: The value that `placeholder_secret` returns. It is not a credential.
PLACEHOLDER_SECRET = "placeholder-secret-not-read"


def read_secret_file(path: Path) -> str:
    """Read the secret in the file `path`, without surrounding whitespace.

    Raises:
        Error: The file cannot be read.
    """
    try:
        return path.read_text().strip()
    except OSError as ex:
        raise Error(
            f"{path} is named by the master's settings and cannot be "
            f"read: {ex}. The secret is passed as a path, so the file "
            "has to exist and be readable by the master's user"
        ) from ex


def placeholder_secret(path: Path) -> str:
    """Return `PLACEHOLDER_SECRET` without reading `path`.

    `validate-config` uses it in the Nix build, where the secrets do not
    exist.

    Raises:
        Error: `path` is not absolute.
    """
    if not path.is_absolute():
        raise Error(
            f"{path} is named by the master's settings as a secret and "
            "is not absolute, so what it names depends on the master's "
            "working directory"
        )
    return PLACEHOLDER_SECRET


_installed: Settings | None = None
_secret_reader: SecretReader = read_secret_file


def install(
    settings: Settings, secret_reader: SecretReader = read_secret_file
) -> None:
    """Install the settings that `current()` returns.

    Args:
        settings: The settings.
        secret_reader: The function that `read_secret` calls.
    """
    global _installed, _secret_reader
    _installed = settings
    _secret_reader = secret_reader


def read_secret(path: Path) -> str:
    """Return the secret at `path`, with the installed secret reader."""
    return _secret_reader(path)


def current() -> Settings:
    """Return the installed settings.

    Raises:
        Error: No settings are installed.
    """
    if _installed is None:
        raise Error(
            "the master's settings have not been installed. "
            "`config.initialize()` installs them before it builds "
            "anything; a caller that reaches configuration another way "
            "has to call `install` first"
        )
    return _installed


@contextlib.contextmanager
def installed(
    settings: Settings, secret_reader: SecretReader = read_secret_file
) -> Iterator[Settings]:
    """Install the settings in a `with` block, then restore the previous ones.

    The secret reader is also restored, so the blocks can nest.
    """
    global _installed, _secret_reader
    previous = (_installed, _secret_reader)
    _installed, _secret_reader = settings, secret_reader
    try:
        yield settings
    finally:
        _installed, _secret_reader = previous

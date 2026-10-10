# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

import click
import functools
import json
import logging
import os.path
import subprocess
import urllib.error
import urllib.request
import yaml

from pathlib import Path
from typing import Any

from . import utils

logger = logging.getLogger("commands.tailscale")

DEFAULT_PASS_NAME = "com/tailscale/lopter.github"
DEFAULT_TAILNET = "lopter.github"
DEFAULT_ACLS_CONFIG = "config/tailscale-acls.json"
DEFAULT_KNOWN_HOSTS_CONFIG = "library/nix/knownHosts.json"
TAILSCALE_API = "https://api.tailscale.com/api/v2"


class TailscalePassEntry:
    """A Tailscale pass entry. The `pass show` shell-out, YAML decode, and
    shape validation are deferred to first access of `api_access_token`, so
    `clan-destiny tailscale --help` and `… apply-* --help` don't trigger a
    `pass` lookup just to render help text.
    """

    def __init__(self, pass_name: str) -> None:
        self.pass_name: str = pass_name

    @functools.cached_property
    def api_access_token(self) -> str:
        try:
            raw = utils.pass_store.show(self.pass_name)
        except subprocess.CalledProcessError as exc:
            raise click.ClickException(
                f"`pass show {self.pass_name}` exited {exc.returncode}."
            ) from exc
        try:
            parsed = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            raise click.ClickException(
                f"`pass show {self.pass_name}` did not parse as YAML: {exc}"
            ) from exc
        match parsed:
            case {"api_access_token": str(token)} if token:
                return token
            case _:
                raise click.ClickException(
                    f"`pass show {self.pass_name}` must be a YAML mapping "
                    "with a non-empty string `api_access_token` key."
                )

    class FromClick(click.ParamType):
        """`click.ParamType` that wraps a `pass` entry name in a
        `TailscalePassEntry`. Resolution is deferred — see the class
        docstring.
        """

        name: str = "tailscale-pass-entry"

        def convert(
            self,
            value: str,
            param: click.Parameter | None,
            ctx: click.Context | None,
        ) -> "TailscalePassEntry":
            return TailscalePassEntry(pass_name=value)


class DestinyConfig(click.ParamType):
    """Resolve a path relative to `--destiny-config-out`, validate it, and
    return the decoded JSON contents.

    Raises a self-documenting error if `--destiny-config-out` is unset.
    """

    name: str = "destiny-config-relpath"

    def convert(
        self,
        value: str,
        param: click.Parameter | None,
        ctx: click.Context | None,
    ) -> Any:
        base: Path | None = (ctx.obj if ctx is not None else {}).get(
            "destiny_config_out"
        )
        if base is None:
            self.fail(
                (
                    "this command needs the path to the `destiny-config` build "
                    "output, but neither `--destiny-config-out` nor the "
                    "`DESTINY_CONFIG_OUT` env var is set. Either:\n"
                    "  • use the wrapped `clan-destiny` from your NixOS / "
                    "home-manager profile (it sets `DESTINY_CONFIG_OUT` "
                    "automatically), or\n"
                    "  • run "
                    "`nix build <destiny-config-flake>#config --print-out-paths "
                    "--no-link` and pass the result via `--destiny-config-out` "
                    "or `DESTINY_CONFIG_OUT`."
                ),
                param,
                ctx,
            )
        # Lexical normalization (no symlink resolution): destiny-config-out is
        # a `symlinkJoin`, so `.resolve()` would follow into individual bundle
        # store paths and the relative-to check would always fail.
        path = Path(os.path.normpath(base / value))
        try:
            path.relative_to(base)
        except ValueError:
            self.fail(
                f"{value!r} escapes --destiny-config-out {base}", param, ctx
            )
        if not path.is_file():
            self.fail(
                f"{value!r} is not a readable file under {base}", param, ctx
            )
        try:
            with path.open() as fp:
                return json.load(fp)
        except json.JSONDecodeError as exc:
            self.fail(f"{path}: invalid JSON: {exc}", param, ctx)
        except OSError as exc:
            self.fail(f"{path}: cannot read: {exc}", param, ctx)


@click.group(help="Manage the Tailscale tailnet via the API.")
@click.option(
    "--pass-name",
    "pass_entry",
    required=True,
    default=DEFAULT_PASS_NAME,
    show_default=True,
    type=TailscalePassEntry.FromClick(),
    help=(
        "`pass` entry containing the Tailscale API access token. The entry "
        "must parse as YAML and contain an `api_access_token` key."
    ),
)
@click.option(
    "--tailnet",
    required=True,
    default=DEFAULT_TAILNET,
    show_default=True,
    help=(
        "Tailnet identifier (e.g. `lopter.github`, or `-` for the default "
        "tailnet of the API token)."
    ),
)
@click.pass_context
def tailscale(
    ctx: click.Context,
    pass_entry: TailscalePassEntry,
    tailnet: str,
) -> None:
    obj = ctx.ensure_object(dict)
    obj["tailscale"] = {"pass_entry": pass_entry, "tailnet": tailnet}


@tailscale.command(
    name="apply-acls",
    help=(
        "Push the tailnet ACL configuration to the Tailscale API. The "
        "configuration is always POSTed to `/acl/validate` first; if "
        "validation fails the command aborts before applying."
    ),
)
@click.option(
    "--config",
    required=True,
    default=DEFAULT_ACLS_CONFIG,
    show_default=True,
    type=DestinyConfig(),
    help="Path to ACL JSON, relative to --destiny-config-out.",
)
@click.option(
    "--dry-run/--no-dry-run",
    default=False,
    show_default=True,
    help="Validate the ACL but do not apply it.",
)
@click.pass_context
def apply_acls(
    ctx: click.Context,
    config: dict[str, Any],
    dry_run: bool,
) -> None:
    cfg = ctx.obj["tailscale"]
    token = cfg["pass_entry"].api_access_token
    _validate_acls(token, cfg["tailnet"], config)
    logger.info("ACLs validated.")
    if dry_run:
        logger.info("Dry run: not applying ACLs.")
        return
    url = f"{TAILSCALE_API}/tailnet/{cfg['tailnet']}/acl"
    logger.info(f"POST {url}")
    _api_call("POST", url, token, body=config)
    logger.info("ACLs applied.")


def _validate_acls(token: str, tailnet: str, acl: dict[str, Any]) -> None:
    """POST the ACL JSON to /acl/validate. Raise `ClickException` if the
    response indicates validation errors.

    Tailscale returns 200 with an empty body (or empty `message`/`data`
    fields) when the ACL is valid, and 200 with a populated
    `{"message": ..., "data": [...]}` shape otherwise. Non-2xx responses are
    handled by `_api_call`.
    """
    url = f"{TAILSCALE_API}/tailnet/{tailnet}/acl/validate"
    logger.info(f"POST {url}")
    resp = _api_call("POST", url, token, body=acl) or {}
    message = resp.get("message", "")
    data = resp.get("data", [])
    if not message and not data:
        return
    details = "\n".join(f"  - {item}" for item in data) if data else ""
    raise click.ClickException(
        "ACL validation failed:\n"
        f"{message}\n{details}".rstrip()
    )


@tailscale.command(
    name="apply-tags",
    help=(
        "Push per-device tags to the Tailscale API based on the "
        "`tailscale.tags` attribute of each entry in knownHosts. "
        "Note: this is a *full replace* — any tag set on a device outside "
        "of knownHosts.nix will be removed."
    ),
)
@click.option(
    "--config",
    required=True,
    default=DEFAULT_KNOWN_HOSTS_CONFIG,
    show_default=True,
    type=DestinyConfig(),
    help="Path to knownHosts JSON, relative to --destiny-config-out.",
)
@click.option(
    "--dry-run/--no-dry-run",
    default=False,
    show_default=True,
    help=(
        "List the devices and the tags that would be applied, but do not "
        "POST to the Tailscale API."
    ),
)
@click.pass_context
def apply_tags(
    ctx: click.Context,
    config: dict[str, dict[str, Any]],
    dry_run: bool,
) -> None:
    cfg = ctx.obj["tailscale"]
    tailnet = cfg["tailnet"]
    known_hosts = config
    token = cfg["pass_entry"].api_access_token

    # Tailscale's tag-set endpoint takes a device id, not a hostname, so we
    # list devices once to build a name → device map. We index by the
    # Tailscale "machine name" — the leftmost label of the FQDN in the
    # `name` field. That's the canonical identifier per
    # https://tailscale.com/kb/1098/machine-names: it can be set explicitly
    # via `tailscale up --hostname=…` and is what knownHosts attr names
    # mirror. The OS-announced `hostname` field is unreliable for fleet
    # deployments (e.g. all fly.io PoPs report `fly-io-pop`).
    devices_url = f"{TAILSCALE_API}/tailnet/{tailnet}/devices"
    devices_resp = _api_call("GET", devices_url, token) or {}
    devices = devices_resp.get("devices", [])
    by_short_name = {d["name"].split(".", 1)[0]: d for d in devices}
    logger.info(
        f"Tailnet has {len(devices)} devices: {sorted(by_short_name)}"
    )

    status = 0
    for host_name, host in known_hosts.items():
        tags = host.get("tailscale", {}).get("tags", [])
        if not tags:
            continue
        device = by_short_name.get(host_name)
        if device is None:
            logger.warning(
                f"{host_name} has tags {tags} but is not in the tailnet, "
                "skipping."
            )
            status = 1
            continue
        wire_tags = [t if t.startswith("tag:") else f"tag:{t}" for t in tags]
        url = f"{TAILSCALE_API}/device/{device['id']}/tags"
        if dry_run:
            logger.info(f"{host_name}: would POST {url} {wire_tags}")
            continue
        logger.info(f"POST {url} {wire_tags}")
        try:
            _api_call("POST", url, token, body={"tags": wire_tags})
        except click.ClickException as exc:
            logger.error(f"{host_name}: {exc.message}")
            status = 1
            continue
        logger.info(f"{host_name}: applied {wire_tags}")
    ctx.exit(status)


def _api_call(
    method: str,
    url: str,
    token: str,
    body: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    data = None
    headers = {"Authorization": f"Bearer {token}"}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, method=method, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req) as resp:
            payload = resp.read()
    except urllib.error.HTTPError as exc:
        body_text = exc.read().decode("utf-8", errors="replace")
        raise click.ClickException(
            f"{method} {url} → {exc.code} {exc.reason}\n{body_text}"
        ) from exc
    except urllib.error.URLError as exc:
        raise click.ClickException(f"{method} {url} → {exc.reason}") from exc
    if not payload:
        return None
    return json.loads(payload)

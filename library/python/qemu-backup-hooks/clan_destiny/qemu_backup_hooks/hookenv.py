"""The clan-destiny-backups hook protocol (spec §2.5), from the hook side.

`clan-destiny-backups` invokes a hook with these environment variables
(`clan_destiny/backups/job.py` `_hook_env`):

    CLAN_DESTINY_BACKUPS_JOB         the job name
    CLAN_DESTINY_BACKUPS_ACTION      "dump" | "restore"
    CLAN_DESTINY_BACKUPS_LOCAL_PATH  the configured/resolved transfer path
    CLAN_DESTINY_BACKUPS_TMP_DIR     the job's temporary directory
    CLAN_DESTINY_BACKUPS_RUN_STATUS  "ok" | "failed"  (post-hooks only)

A pre-dump hook may print, on stdout, a path to transfer instead of the
configured `local_path`. The runner (`job.py` `_resolve_local_path`) requires
that path to resolve *inside* `local_path` OR strictly inside `TMP_DIR`. We
re-implement the same containment check here so the hook can validate the path
it is about to print and fail loud locally rather than have the runner abort
the whole job with a less specific message.
"""

import os

from dataclasses import dataclass
from pathlib import Path


class HookEnvError(Exception):
    """A required hook environment variable is missing or malformed."""


@dataclass(frozen=True)
class HookEnv:
    job: str
    action: str
    local_path: Path
    tmp_dir: Path
    run_status: str | None


def load(environ: dict[str, str] | None = None) -> HookEnv:
    """Read the hook environment, raising `HookEnvError` if a required
    variable is absent (post-only `RUN_STATUS` may be absent for pre-hooks)."""
    env = os.environ if environ is None else environ

    def required(name: str) -> str:
        value = env.get(name)
        if not value:
            raise HookEnvError(f"missing required env var {name}")
        return value

    return HookEnv(
        job=required("CLAN_DESTINY_BACKUPS_JOB"),
        action=required("CLAN_DESTINY_BACKUPS_ACTION"),
        local_path=Path(required("CLAN_DESTINY_BACKUPS_LOCAL_PATH")),
        tmp_dir=Path(required("CLAN_DESTINY_BACKUPS_TMP_DIR")),
        run_status=env.get("CLAN_DESTINY_BACKUPS_RUN_STATUS"),
    )


def check_containment(
    path: Path,
    *,
    local_path: Path,
    tmp_dir: Path,
) -> Path:
    """Mirror of `job.py` `_resolve_local_path` (spec §2.5.1).

    Resolves `path` strictly and requires it to be inside `local_path` OR
    strictly inside `tmp_dir` (and not equal to `tmp_dir` itself). Returns the
    resolved path, or raises `HookEnvError` so a pre-hook can refuse to print a
    path the runner would reject.
    """
    try:
        resolved = path.resolve(strict=True)
    except OSError as ex:
        raise HookEnvError(f"cannot resolve path {path}: {ex}") from ex
    try:
        local_resolved = local_path.resolve(strict=True)
    except OSError as ex:
        raise HookEnvError(
            f"cannot resolve local_path {local_path}: {ex}"
        ) from ex
    tmp_resolved = tmp_dir.resolve(strict=False)
    inside_local = resolved.is_relative_to(local_resolved)
    inside_tmp = (
        resolved.is_relative_to(tmp_resolved) and resolved != tmp_resolved
    )
    if not inside_local and not inside_tmp:
        raise HookEnvError(
            f"path {resolved} is not under local_path ({local_resolved}) or "
            f"tmp_dir ({tmp_resolved}); the backups runner would reject it"
        )
    return resolved

"""The clan-destiny-backups hook protocol (spec §2.5), from the hook side.

`clan-destiny-backups` invokes a hook with these environment variables
(`clan_destiny/backups/job.py` `_hook_env`):

    CLAN_DESTINY_BACKUPS_JOB         the job name
    CLAN_DESTINY_BACKUPS_ACTION      "dump" | "restore"
    CLAN_DESTINY_BACKUPS_LOCAL_PATH  the configured/resolved transfer path
    CLAN_DESTINY_BACKUPS_TMP_DIR     the job's temporary directory
    CLAN_DESTINY_BACKUPS_RUN_STATUS  "ok" | "failed"  (post-hooks only)

This module only parses that environment. A pre-hook may print a path to
transfer on stdout; the runner (`job.py` `_resolve_local_path`) is the
authority on whether that path is acceptable (it must resolve inside
`local_path` or strictly inside `TMP_DIR`). The hook does not re-police that
rule — it simply prints a path it has deliberately kept under `local_path`.
"""

import os

from dataclasses import dataclass


class HookEnvError(Exception):
    """A required hook environment variable is missing or malformed."""


@dataclass(frozen=True)
class HookEnv:
    job: str
    action: str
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
        run_status=env.get("CLAN_DESTINY_BACKUPS_RUN_STATUS"),
    )

# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The shared request-marker head, used by both transport backends (spec AR-2§3.2).

`SSH_ORIGINAL_COMMAND` carries a base64url-wrapped request marker for both
rsync and zfs jobs. The `{jobName, action}` *head* is identical across backends —
the agent decodes it first to resolve and authorise the job before it knows the
job type (AR-2§3.10 step 4). This leaf module owns the marker prefix and the head
decoder so `rsync.py` and `zfs.py` both depend on one source of truth and cannot
drift; it imports nothing from the package (it must stay a leaf to avoid an
import cycle).
"""

import base64
import json

REQUEST_PREFIX = "clan-destiny-backups-request:"


def decode_head(marker: str) -> tuple[str, str]:
    """Decode only `{jobName, action}` from a request marker, for either backend.

    Returns ``(job_name, action_value)``; raises ``ValueError`` on any shape
    problem (bad prefix, bad base64, wrong object shape, unknown action). The
    agent maps the ValueError to the normative decode error (AR-2§3.2).
    """
    if not marker.startswith(REQUEST_PREFIX):
        raise ValueError("missing request prefix")
    try:
        raw = base64.urlsafe_b64decode(marker[len(REQUEST_PREFIX) :].encode())
        obj = json.loads(raw)
    except (ValueError, json.JSONDecodeError) as ex:
        raise ValueError(f"undecodable request marker: {ex}") from ex
    match obj:
        case {"jobName": str(job_name), "action": ("dump" | "restore") as a}:
            return job_name, a
        case _:
            raise ValueError("malformed request object")

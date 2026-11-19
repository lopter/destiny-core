# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The evaluator socket server.

The server resolves a reference, evaluates the commit, and sends a record
for each machine. It serves one request at a time, because the memory
limit of an evaluation applies to the full host.
"""

import datetime
import logging
import socket
import socketserver
from collections.abc import Iterable, Iterator
from pathlib import Path

from clan_destiny.buildbot.common import peers, records, refs, wire
from clan_destiny.buildbot.common.protocol import evaluator as protocol
from clan_destiny.buildbot.vars_gate import gate
from clan_destiny.common import netstrings

from clan_destiny.buildbot.evaluator import models

from . import config, evaluate

logger = logging.getLogger(__name__)


def serve(cfg: config.Config, socket_name: str) -> None:
    """Serve the evaluator socket that systemd passed as `socket_name`."""
    # The `from` form does not type check, because python-systemd is also
    # named `systemd`. The import is here, thus the other commands do not
    # need python-systemd.
    import clan_destiny.common.systemd

    handler = type(
        "BoundHandler",
        (Handler,),
        {
            # The timeout of the request only. `_evaluate` increases it
            # for the response. The server accepts one connection at a
            # time, thus a long timeout lets a silent peer block all
            # evaluations.
            "timeout": float(cfg.request_timeout_sec),
            "config": cfg,
            "records": records.Store(
                cfg.records_dir, cfg.records_kept, cfg.records_max
            ),
            "accepted_uids": peers.uids_of(cfg.peer_users),
            "eval_log_dir": cfg.state_dir / "logs",
        },
    )
    server = clan_destiny.common.systemd.UnixStreamServer(socket_name, handler)
    logger.info(
        "evaluating %s on %s for %s",
        cfg.repository,
        socket_name,
        ", ".join(sorted(cfg.peer_users)),
    )
    try:
        server.serve_forever()
    finally:
        server.server_close()


class Handler(socketserver.StreamRequestHandler):
    """Answer one evaluate request on one connection."""

    # `serve` sets these attributes.
    config: config.Config
    records: records.Store
    accepted_uids: frozenset[int]
    eval_log_dir: Path

    def handle(self) -> None:
        try:
            peers.check(self.connection, self.accepted_uids)
        except peers.PeerError as ex:
            self._refuse(str(ex))
            return
        try:
            # Do not use `self.rfile`. It is buffered, thus it can keep
            # bytes that the session must see.
            frame = wire.RequestSession(self.connection.recv).read_one()
        except netstrings.errors.Error as ex:
            self._refuse(f"could not read the request: {ex}")
            return
        if frame is None:
            return
        try:
            request = protocol.decode_request(frame)
        except wire.DecodeError as ex:
            self._refuse(f"could not decode request: {ex}")
            return
        try:
            self._evaluate(request)
        except Exception as ex:
            logger.exception("request failed")
            self._refuse(str(ex))
        # Tell the caller that the response is complete before the
        # pruning, which lists the remote.
        try:
            self.connection.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        self._prune()

    def _refuse(self, message: str) -> None:
        logger.warning("refused: %s", message)
        self._send(protocol.Failure(error=wire.clamp_error(message)))

    def _send(self, message: wire.Response) -> None:
        # `StreamRequestHandler` sets `wbufsize` to 0, thus each write goes
        # to the socket in full.
        self.wfile.write(message.to_frame())
        self.wfile.flush()

    def _evaluate(self, request: protocol.EvaluateRequest) -> None:
        # The deadline of the caller is longer than this one, thus a slow
        # evaluation gives a `failure` and not a closed socket.
        self.connection.settimeout(float(self.config.deadline_sec))
        commit = refs.resolve(
            repository=self.config.repository,
            ref=request.ref,
            timeout_sec=self.config.ls_remote_timeout_sec,
        )
        log_path = self._open_log(commit, request.ref)
        source = evaluate.source_path(self.config, request.ref, commit)
        self._stream(request, commit, source, log_path)

    def _stream(
        self,
        request: protocol.EvaluateRequest,
        commit: str,
        source: str,
        log_path: Path,
    ) -> None:
        seen: list[models.Job] = []
        vars_metadata: dict[str, gate.Metadata] = {}
        violations: list[str] = []
        commit_machines: frozenset[str] = frozenset()
        errors = 0
        fatal = False
        for record in evaluate.run(
            self.config, request.ref, commit, request.machines, log_path
        ):
            if isinstance(record, evaluate.Absent):
                errors += 1
                self._send(
                    protocol.JobError(
                        commit=commit,
                        source_path=source,
                        attr=record.machine,
                        error=(
                            f"{record.machine} is not in "
                            f"`{self.config.flake_attr}` at {commit}, so "
                            "the caller asked for a machine that this "
                            "commit does not have"
                        ),
                        absent=True,
                    )
                )
                continue
            if isinstance(record, models.JobError):
                errors += 1
                fatal = fatal or record.fatal
                self._send(
                    protocol.JobError(
                        commit=commit,
                        source_path=source,
                        attr=record.attr,
                        error=wire.clamp_error(record.error),
                        fatal=record.fatal,
                    )
                )
                continue
            out = record.out_path
            if out is None:
                # Each attribute of the select expression is a
                # `toplevel`, thus this record is malformed.
                errors += 1
                self._send(
                    protocol.JobError(
                        commit=commit,
                        source_path=source,
                        attr=record.attr,
                        error=(
                            "nix-eval-jobs reported no `out` output for "
                            "this attribute, so there is nothing to "
                            "build, sign or copy"
                        ),
                    )
                )
                continue
            commit_machines = record.commit_machines or commit_machines
            job = models.Job.from_record(commit, record)
            violations += _violations(job, seen)
            seen.append(job)
            if violations:
                # The trigger order is not correct now. Send no more
                # records.
                continue
            # Build the message before the record. Thus the store does
            # not keep a value that the protocol refuses.
            message = protocol.JobRecord(
                commit=commit,
                source_path=source,
                machine=job.machine,
                drv_path=job.drv_path,
                out_path=out,
                cache_status=record.cache_status,
                vars=self._verdict(
                    source, job.machine, record, log_path, vars_metadata
                ),
            )
            # Write the record before the message. The caller can start a
            # signature when the message arrives, and the signer reads the
            # record.
            self.records.add(
                commit=commit,
                ref=request.ref,
                source_path=source,
                machine=message.machine,
                toplevel=message.out_path,
            )
            self._send(message)

        if violations:
            self._refuse(
                "the jobs of this run are not independent, so the order "
                "they were triggered in is not trustworthy; this attribute "
                "set needs a buffered, dependency-ordered trigger:\n"
                + "\n".join(violations)
            )
            return
        if fatal:
            # The records in the store are correct, but the list is not
            # complete. Thus the full run failed.
            self._refuse(
                f"the evaluation of {commit} hit a fatal error and was "
                "aborted, so the job list from it is incomplete"
            )
            return
        conflicts = [
            message
            for message, _ in gate.shared_generator_conflicts(vars_metadata)
        ]
        unrequested = sorted(
            name
            for name in commit_machines - set(request.machines)
            if self.config.is_machine(name)
        )
        self._append_log(log_path, (f"vars: {m}" for m in conflicts))
        self._send(
            protocol.EvaluateDone(
                commit=commit,
                source_path=source,
                jobs=len(seen),
                errors=errors,
                shared_vars_problems=wire.clamp_items(
                    conflicts, protocol.MAX_SHARED_VARS_BYTES
                ),
                unrequested_machines=wire.clamp_items(
                    unrequested, protocol.MAX_UNREQUESTED_BYTES
                ),
            )
        )

    def _verdict(
        self,
        source: str,
        machine: str,
        record: models.JobSuccess,
        log_path: Path,
        vars_metadata: dict[str, gate.Metadata],
    ) -> protocol.VarsVerdict:
        """Return the vars verdict of a machine.

        Add the metadata of the record to `vars_metadata`, for the check
        across machines. Write the full list of problems to the log.
        """
        metadata = gate.read_guarded(record.vars_metadata)
        if metadata is None:
            return protocol.VarsVerdict.from_error(
                f"the vars metadata of {machine} did not evaluate: a "
                "`throw` or a failed `assert` in its generators; evaluate "
                f"`nixosConfigurations.{machine}.config.clan.core.vars."
                "generators` for the message"
            )
        vars_metadata[machine] = metadata
        try:
            problems = list(gate.check_machine(Path(source), machine, metadata))
        except OSError as ex:
            return protocol.VarsVerdict.from_error(
                f"the vars of {machine} could not be read from {source}: {ex}"
            )
        self._append_log(log_path, (f"vars {machine}: {p}" for p in problems))
        return protocol.VarsVerdict.from_problems(problems)

    def _open_log(self, commit: str, ref: str) -> Path:
        """Add a header for this run to the log of the commit.

        The log keeps the earlier runs of the commit, for comparison.

        Returns:
            The path of the log.
        """
        self.eval_log_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.eval_log_dir / f"{commit}.log"
        now = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
        self._append_log(
            log_path, [f"{evaluate.RUN_HEADER}{now} {ref} at {commit}"]
        )
        return log_path

    @staticmethod
    def _append_log(log_path: Path, lines: Iterable[str]) -> None:
        try:
            with log_path.open("a", encoding="utf-8") as handle:
                for line in lines:
                    handle.write(f"{line}\n")
        except OSError as ex:
            logger.warning("could not write %s: %s", log_path, ex)

    def _prune(self) -> None:
        """Remove the old records, garbage collection roots and logs.

        First, forget the references that the remote does not have. Then
        keep only the roots and the logs of the commits in the store. If
        the remote is not available, the other steps still run.
        """
        try:
            self.records.forget_refs(
                refs.list_heads(
                    repository=self.config.repository,
                    timeout_sec=self.config.ls_remote_timeout_sec,
                )
            )
        except (refs.ResolutionError, records.Error, OSError) as ex:
            logger.warning("could not prune deleted branches: %s", ex)
        try:
            recorded = self.records.commits()
        except OSError as ex:
            logger.warning("could not list the records: %s", ex)
            return
        try:
            evaluate.prune_gc_roots(self.config, recorded)
        except OSError as ex:
            logger.warning("could not prune the evaluation roots: %s", ex)
        self._prune_logs(recorded)

    def _prune_logs(self, recorded: set[str]) -> None:
        """Keep the logs of the commits in the store, and the newest others.

        The order of the other logs comes from their modification time.
        """
        try:
            unrecorded = sorted(
                (
                    path
                    for path in self.eval_log_dir.glob("*.log")
                    if path.stem not in recorded
                ),
                key=lambda path: path.stat().st_mtime,
                reverse=True,
            )
            for stale in unrecorded[self.config.records_kept :]:
                stale.unlink(missing_ok=True)
        except OSError as ex:
            logger.warning("could not prune the evaluation logs: %s", ex)


def _violations(job: models.Job, seen: list[models.Job]) -> list[str]:
    """Return the dependencies between `job` and the jobs in `seen`.

    The caller triggers each machine when its record arrives. This is
    correct only if no job of the run depends on another. The check looks
    in the two directions, because a record can arrive before or after the
    job that it depends on.

    `neededBuilds` contains derivation paths, and `neededSubstitutes`
    contains output paths. nix-eval-jobs fills them only for a job that
    needs a build. Thus the check does not find a dependency on a machine
    that is already built, but that dependency does not affect the order.
    """
    found: list[str] = []
    for other in seen:
        found.extend(_between(job, other))
        found.extend(
            f"{message}, and was already announced"
            for message in _between(other, job)
        )
    return found


def _between(job: models.Job, other: models.Job) -> Iterator[str]:
    """Yield a message if `job` needs the derivation or output of `other`."""
    if other.drv_path in set(job.record.needed_builds):
        yield f"{job.machine} needs {other.machine}'s {other.drv_path}"
    other_out = other.record.out_path
    if other_out is not None and other_out in set(
        job.record.needed_substitutes
    ):
        yield f"{job.machine} needs {other.machine}'s {other_out}"

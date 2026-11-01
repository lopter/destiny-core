# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The record store: the toplevel of each machine at an evaluated commit.

The evaluator writes the records, and the signer reads them to check a
sign request. The store writes each machine when its result arrives,
because the signer can get a request before the evaluation ends.

Each reference keeps its newest `records_kept` commits, and the store
deletes a record that no reference keeps. Thus, many pushes to one
branch do not delete the records of another branch. The store also
keeps no more than `records_max` records.
"""

import json
import os
import tempfile
import threading
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Self

import pydantic

#: The number of commits that each reference keeps. The signer refuses a
#: request when the record is not in the store.
DEFAULT_RECORDS_KEPT = 30

#: The maximum number of records in a store, for all the references.
DEFAULT_RECORDS_MAX = 200

#: The signer reads the records through the group of the directory.
#: `mkstemp` creates a file with mode 0600, thus the store sets the mode.
RECORD_MODE = 0o640


class Error(Exception):
    """A record exists, but the store cannot read it.

    A missing record is not an error. It means that the evaluator did not
    evaluate the commit.
    """


class Store:
    """A directory with one record file for each commit.

    The store writes each file to a temporary name and then renames it,
    thus a reader does not see a partial record. The lock is for a reader
    and a writer in one process, as in the tests. The file permissions
    keep a reader from writing.
    """

    def __init__(
        self,
        directory: Path,
        records_kept: int = DEFAULT_RECORDS_KEPT,
        records_max: int = DEFAULT_RECORDS_MAX,
    ) -> None:
        self._dir = directory
        self._records_kept = records_kept
        self._records_max = records_max
        self._lock = threading.Lock()

    def add(
        self,
        *,
        commit: str,
        ref: str,
        source_path: str,
        machine: str,
        toplevel: str,
    ) -> None:
        """Add the toplevel of one machine to the record of `commit`.

        The store prunes old records by `ref`.

        Raises:
            Error: The existing record of `commit` cannot be read.
        """
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            existing = self._read(commit)
            toplevels = dict(existing.toplevels) if existing else {}
            toplevels[machine] = toplevel
            refs = dict(existing.refs) if existing else {}
            highest = self._next_sequence() - 1
            if refs.get(ref) != highest:
                # The first machine of a run makes the commit the newest of
                # `ref`. The next machines of the run find it the newest
                # already, and do not change it.
                refs[ref] = highest + 1
            self._write(
                Evaluation(
                    commit=commit,
                    sequence=max(refs.values()),
                    refs=refs,
                    source_path=source_path,
                    toplevels=toplevels,
                )
            )
            self._prune()

    def get(self, commit: str) -> "Evaluation | None":
        with self._lock:
            return self._read(commit)

    def forget_refs(self, live: Iterable[str]) -> None:
        """Remove each reference that is not in `live` from the records.

        The store deletes a record that has no reference after this.

        Args:
            live: The references on the remote.
        """
        live = set(live)
        with self._lock:
            for path, evaluation in list(self._readable()):
                if evaluation is None:
                    continue
                refs = {r: q for r, q in evaluation.refs.items() if r in live}
                if refs == evaluation.refs:
                    continue
                if not refs:
                    path.unlink(missing_ok=True)
                    continue
                self._write(
                    evaluation.model_copy(
                        update={
                            "refs": refs,
                            "sequence": max(refs.values()),
                        }
                    )
                )
            self._prune()

    def commits(self) -> set[str]:
        """Return the commits that have a record file."""
        with self._lock:
            return {path.stem for path in self._iter_records()}

    def _path_for(self, commit: str) -> Path:
        return self._dir / f"{commit}.json"

    def _read(self, commit: str) -> "Evaluation | None":
        """Return the record of `commit`, or None if there is no record.

        Do not return None for a record that cannot be read. If you do,
        `add` replaces the record and loses the machines in it.

        Raises:
            Error: The record exists, but cannot be read.
        """
        return self._read_path(self._path_for(commit))

    def _read_path(self, path: Path) -> "Evaluation | None":
        if not path.is_file():
            return None
        try:
            return Evaluation.from_path(path)
        except OSError as ex:
            raise Error(
                f"the record at {path} exists and cannot be read: {ex}"
            ) from ex
        except (pydantic.ValidationError, json.JSONDecodeError) as ex:
            raise Error(
                f"the record at {path} is not a record this evaluator "
                f"wrote: {ex}"
            ) from ex

    def _write(self, evaluation: "Evaluation") -> None:
        """Write `evaluation`. The caller must hold the lock."""
        payload = evaluation.model_dump_json(indent=2) + "\n"
        fd, tmp_name = tempfile.mkstemp(dir=self._dir, suffix=".tmp")
        tmp = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            tmp.chmod(RECORD_MODE)
            tmp.replace(self._path_for(evaluation.commit))
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _iter_records(self) -> Iterator[Path]:
        if not self._dir.is_dir():
            return
        yield from (p for p in self._dir.iterdir() if p.suffix == ".json")

    def _readable(self) -> Iterator[tuple[Path, "Evaluation | None"]]:
        """Yield each record file, and its record or None if it is not valid."""
        for path in self._iter_records():
            try:
                yield path, self._read_path(path)
            except Error:
                yield path, None

    def _next_sequence(self) -> int:
        """Return one more than the highest sequence in the store.

        The caller must hold the lock. The function ignores a record that it
        cannot read.
        """
        highest = 0
        for _, evaluation in self._readable():
            if evaluation is not None:
                highest = max(highest, evaluation.sequence)
        return highest + 1

    def _prune(self) -> None:
        """Delete the records that the limits do not keep.

        The caller must hold the lock. The function also deletes each record
        that it cannot read.
        """
        loaded = list(self._readable())
        by_ref: dict[str, list[tuple[int, Path]]] = {}
        for path, evaluation in loaded:
            if evaluation is None:
                continue
            for ref, sequence in evaluation.refs.items():
                by_ref.setdefault(ref, []).append((sequence, path))
        kept: set[Path] = set()
        for entries in by_ref.values():
            entries.sort(reverse=True)
            kept.update(path for _, path in entries[: self._records_kept])
        order = {
            path: evaluation.sequence
            for path, evaluation in loaded
            if evaluation is not None
        }
        newest = sorted(kept, key=lambda path: order[path], reverse=True)
        kept = set(newest[: self._records_max])
        for path, _ in loaded:
            if path not in kept:
                path.unlink(missing_ok=True)


class Evaluation(pydantic.BaseModel):
    #: The writer and the reader run on different hosts, and can run
    #: different revisions.
    model_config = pydantic.ConfigDict(extra="ignore", frozen=True)

    commit: str
    #: The highest value in `refs`, which sets the pruning order. Do not use
    #: a time: the clock of the build host can go back after a suspend.
    sequence: int = pydantic.Field(ge=1)
    #: Each reference that the evaluation used, and its sequence in the
    #: store. Only the pruning uses this.
    refs: dict[str, int] = pydantic.Field(default_factory=dict)
    #: The store path of the flake source that the evaluation read. The vars
    #: gate reads the same tree.
    source_path: str
    #: The toplevel out path of each machine.
    toplevels: dict[str, str]

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())

    def toplevel_for(self, machine: str) -> str | None:
        return self.toplevels.get(machine)

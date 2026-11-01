# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Resolve a git reference to a commit on the remote, and match references.

A service resolves a reference itself, and does not take a commit from
the caller. A caller that names the commit can give an old commit, or a
commit that nobody pushed.
"""

import subprocess
from collections.abc import Iterable, Iterator
from typing import Annotated, Literal

import pydantic
import pydantic.alias_generators


class ResolutionError(Exception):
    pass


class RuleError(Exception):
    """Two signing policies cover one reference, or none covers it."""


class _Rule(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class LiteralRef(_Rule):
    """A rule that accepts one reference."""

    kind: Literal["literal"]
    ref: str = pydantic.Field(min_length=1)

    def accepts(self, ref: str) -> bool:
        return ref == self.ref

    def under(self, prefix: str) -> bool:
        return self.ref.startswith(f"{prefix}/")


class OwnerPrefix(_Rule):
    """A rule that accepts each reference below a path, but not the path."""

    kind: Literal["ownerPrefix"]
    prefix: str = pydantic.Field(min_length=1)

    def accepts(self, ref: str) -> bool:
        return (
            ref.startswith(f"{self.prefix}/")
            and len(ref) > len(self.prefix) + 1
        )

    def under(self, prefix: str) -> bool:
        return self.prefix == prefix or self.prefix.startswith(f"{prefix}/")


#: The references that a signing policy covers. Do not use a regular
#: expression. An anchored pattern with an alternation, such as
#: `^refs/heads/(wip|x)|y$`, matches `refs/heads/wip-sneaky`.
RefRule = Annotated[
    LiteralRef | OwnerPrefix, pydantic.Field(discriminator="kind")
]


def overlapping(
    rules: Iterable[tuple[str, RefRule]],
) -> Iterator[tuple[str, str]]:
    """Yield each pair of names whose rules accept the same reference.

    Args:
        rules: Pairs of a policy name and its rule.
    """
    rows = list(rules)
    for index, (left_name, left) in enumerate(rows):
        for right_name, right in rows[index + 1 :]:
            if _overlap(left, right):
                yield (left_name, right_name)


def _overlap(left: RefRule, right: RefRule) -> bool:
    match (left, right):
        case (LiteralRef(), LiteralRef()):
            return left.ref == right.ref
        case (LiteralRef(), OwnerPrefix()):
            return left.under(right.prefix)
        case (OwnerPrefix(), LiteralRef()):
            return right.under(left.prefix)
        case (OwnerPrefix(), OwnerPrefix()):
            return left.under(right.prefix) or right.under(left.prefix)
    return False


def flake_url(*, repository: str, ref: str, commit: str, attr: str = "") -> str:
    """Return the flake reference for one commit of one branch.

    All the services must use this function. Two different URLs for a
    commit can give two different trees.

    Without `allRefs=1`, Nix fetches the commit by its id.
    `git-upload-pack` refuses that, unless
    `uploadpack.allowReachableSHA1InWant` is set for the repository.
    With `ref`, Nix does not ask the remote for HEAD.
    """
    url = f"{repository}?ref={ref}&rev={commit}&allRefs=1"
    return f"{url}#{attr}" if attr else url


def resolve(*, repository: str, ref: str, timeout_sec: int) -> str:
    """Return the commit that `ref` points to on the remote.

    Raises:
        ResolutionError: `ref` does not exist, or git failed or did not
            answer in `timeout_sec` seconds.
    """
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--exit-code", repository, ref],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as ex:
        raise ResolutionError(
            f"git ls-remote against {repository} did not answer within "
            f"{timeout_sec} seconds"
        ) from ex
    if proc.returncode == 2:
        raise ResolutionError(f"{ref} does not exist in {repository}")
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"git exited {proc.returncode}"
        raise ResolutionError(
            f"could not resolve {ref} in {repository}: {stderr}"
        )
    return _commit_of(repository, ref, proc.stdout)


def list_heads(*, repository: str, timeout_sec: int) -> set[str]:
    """Return the full reference name of each branch on the remote.

    Use `resolve` to get the commit of a reference.

    Raises:
        ResolutionError: git failed, or did not answer in `timeout_sec`
            seconds.
    """
    try:
        proc = subprocess.run(
            ["git", "ls-remote", "--heads", repository],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as ex:
        raise ResolutionError(
            f"git ls-remote against {repository} did not answer within "
            f"{timeout_sec} seconds"
        ) from ex
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"git exited {proc.returncode}"
        raise ResolutionError(
            f"could not list the branches of {repository}: {stderr}"
        )
    heads: set[str] = set()
    for line in proc.stdout.splitlines():
        columns = line.split("\t", 1)
        if len(columns) == 2 and columns[1].startswith("refs/heads/"):
            heads.add(columns[1].strip())
    return heads


def _commit_of(repository: str, ref: str, stdout: str) -> str:
    """Return the commit of the line whose reference name is exactly `ref`.

    `git ls-remote` matches the end of each name. Thus `refs/heads/wip` also
    matches `refs/heads/someone/refs/heads/wip`, which a user can push.
    Do not use the first line, and do not refuse when there are many lines.

    Raises:
        ResolutionError: No line, or more than one line, has the name `ref`,
            or the commit id is not valid.
    """
    matched = [
        line.split("\t", 1) for line in stdout.splitlines() if line.strip()
    ]
    commits = [
        columns[0].strip()
        for columns in matched
        if len(columns) == 2 and columns[1].strip() == ref
    ]
    if not commits:
        others = ", ".join(sorted(columns[-1].strip() for columns in matched))
        raise ResolutionError(
            f"{ref} does not exist in {repository}; git ls-remote matched "
            f"{len(matched)} reference(s) by their tail: {others or 'none'}"
        )
    if len(commits) > 1:
        raise ResolutionError(
            f"{repository} reported {ref} {len(commits)} times, so there is "
            "no single commit it points at"
        )
    commit = commits[0]
    if len(commit) != 40 or not all(c in "0123456789abcdef" for c in commit):
        raise ResolutionError(
            f"git ls-remote returned {commit!r} for {ref}, which is not a "
            "commit id"
        )
    return commit

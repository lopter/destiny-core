# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""The signing policy table, and `Config.select`, which selects a row.

Nix writes the table, and `validate-config` checks it at build time. The
reference selects the policy, and thus the keys. The caller does not
supply a policy name.
"""

import collections
from collections.abc import Iterable
from pathlib import Path
from typing import Self

import pydantic
import pydantic.alias_generators
from clan_destiny.buildbot.common import refs


class Error(Exception):
    """A reference has no usable signing policy, or more than one.

    The message names the reference, the policies that matched, or the
    policy and the key file that this host cannot read.
    """


class BaseModel(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(
        alias_generator=pydantic.alias_generators.to_camel,
        populate_by_name=True,
        extra="forbid",
        frozen=True,
        strict=True,
    )


class Policy(BaseModel):
    """One row: the references that it covers, and the keys that sign them."""

    policy_name: str
    #: The references that this policy covers.
    ref_rule: refs.RefRule
    #: The machines that this policy can sign for. Only the sign path
    #: checks this set.
    machines: frozenset[str]
    #: The names of the live keys, oldest first. The signer sends them in
    #: `sign-done` for the build log, and does not compare them with a
    #: signature.
    key_names: tuple[str, ...] = pydantic.Field(min_length=1)
    #: The private key files, in the same order as `key_names`. Only the
    #: account of the signer can read them. During a rotation, a policy
    #: signs with two keys.
    secret_key_paths: tuple[Path, ...] = pydantic.Field(min_length=1)

    #: The reason why this row cannot sign, or empty if it can sign. It is
    #: a private attribute because the model is frozen.
    _unusable: str = pydantic.PrivateAttr(default="")

    @pydantic.field_validator("machines")
    @classmethod
    def _not_empty(cls, value: frozenset[str]) -> frozenset[str]:
        if not value:
            raise ValueError(
                "machines must not be empty: a policy that may sign for "
                "no machine can only ever refuse, which is a silent way "
                "to take a reference out of the fleet"
            )
        return value

    @pydantic.model_validator(mode="after")
    def _one_key_file_per_key_name(self) -> Self:
        # A different length gives a key name with no file, or a key file
        # that the signer uses but does not report.
        if len(self.key_names) != len(self.secret_key_paths):
            raise ValueError(
                f"policy {self.policy_name!r} names "
                f"{len(self.key_names)} key(s) and "
                f"{len(self.secret_key_paths)} key file(s); the two are "
                "one list of versions written as two and are read in the "
                "same order"
            )
        return self

    def accepts_ref(self, ref: str) -> bool:
        """Return True if the rule of this policy covers `ref`.

        The master uses the same function to route a push, thus the two
        always select the same row.
        """
        return self.ref_rule.accepts(ref)

    @property
    def unusable(self) -> str:
        return self._unusable

    def check_keys(self) -> str:
        """Make sure that each key file exists and is readable.

        A clan var that was not generated becomes `/no-such-path`. This
        check gives a clear error before `nix` gives an unclear one. The
        method disables the row and does not raise, thus the other rows
        continue to sign.

        Returns:
            The reason why the row cannot sign, or empty.
        """
        for path in self.secret_key_paths:
            if str(path) == "/no-such-path" or not path.exists():
                self.disable(
                    f"{path} does not exist: the clan var holding a "
                    f"private key of {self.policy_name} has not been "
                    "generated, or it is not deployed to this machine"
                )
                break
            try:
                with path.open("rb"):
                    pass
            except OSError as ex:
                self.disable(f"{path} is not readable by this service: {ex}")
                break
        else:
            self.disable("")
        return self._unusable

    def disable(self, reason: str) -> None:
        """Refuse the requests of this row. Empty `reason` enables it."""
        self._unusable = reason


class BuildHost(BaseModel):
    """The host whose store holds the closure, and how the signer connects.

    The signer opens the connection with its own key, and checks the host
    key. `nix store sign` signs the hash that the store gives. Thus a store
    from the caller, such as a forwarded daemon socket, lets the caller
    select the hash. The same applies to the evaluator record.
    """

    #: The name that ssh connects to. The known hosts file must contain it.
    host: str = pydantic.Field(min_length=1)
    #: The account whose forced command serves the signer. The nix daemon
    #: of the build host does not trust it.
    user: str = pydantic.Field(min_length=1)
    #: The private ssh key of the signer for that account.
    identity_path: Path
    #: The host keys of the build host. The check is strict, thus ssh
    #: refuses an unknown host.
    known_hosts_path: Path
    connect_timeout_sec: int = pydantic.Field(default=10, ge=1)

    def ssh_options(self) -> list[str]:
        """Return all the ssh options, with no value left to a default.

        `-F /dev/null` ignores the ssh configuration files.
        `IdentitiesOnly` offers only this key. `BatchMode` makes a refused
        key fail, not prompt.
        """
        return [
            "-F",
            "/dev/null",
            "-o",
            "BatchMode=yes",
            "-o",
            "IdentitiesOnly=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            f"UserKnownHostsFile={self.known_hosts_path}",
            "-o",
            f"ConnectTimeout={self.connect_timeout_sec}",
            "-i",
            str(self.identity_path),
        ]

    def ssh_command(self, *remote: str) -> list[str]:
        """Return an ssh command that runs `remote` on the build host."""
        return [
            "ssh",
            *self.ssh_options(),
            f"{self.user}@{self.host}",
            "--",
            *remote,
        ]

    def store_uri(self) -> str:
        """Return the store URI of the build host for `nix store sign`.

        Use `ssh-ng://`, not `ssh://`: the legacy protocol cannot add a
        signature. The URI has no `ssh-key` parameter, because
        `NIX_SSHOPTS` gives the key.
        """
        return f"ssh-ng://{self.user}@{self.host}"


class Config(BaseModel):
    #: The repository that the signer uses to resolve each reference. The
    #: caller never supplies the commit or the repository.
    repository: str
    #: The host with the closure and the evaluator record. One record
    #: serves all the rows.
    build_host: BuildHost
    #: sshd gives a forced command no timeout. Without these, a hung
    #: subprocess holds the build step of the caller.
    ls_remote_timeout_sec: int = pydantic.Field(default=15, ge=1)
    record_timeout_sec: int = pydantic.Field(default=30, ge=1)
    sign_timeout_sec: int = pydantic.Field(default=900, ge=60)
    #: One row for each signing policy.
    policies: tuple[Policy, ...] = pydantic.Field(min_length=1)

    @pydantic.model_validator(mode="after")
    def _nothing_is_named_twice(self) -> Self:
        """Make sure that policy names, key names and key files are unique.

        Two rows with one key file share a keypair, and the target cannot
        tell the two policies apart.
        """
        _no_duplicates(
            field="policyName",
            values=(row.policy_name for row in self.policies),
        )
        _no_duplicates(
            field="keyNames",
            values=(name for row in self.policies for name in row.key_names),
        )
        _no_duplicates(
            field="secretKeyPaths",
            values=(
                str(path)
                for row in self.policies
                for path in row.secret_key_paths
            ),
        )
        return self

    @classmethod
    def from_path(cls, path: Path) -> Self:
        return cls.model_validate_json(path.read_text())

    @pydantic.model_validator(mode="after")
    def _rules_are_disjoint(self) -> Self:
        """Make sure that no reference matches the rules of two policies.

        If two rules overlap, the order of the table selects the key. The
        count in `select` is a second, separate check.
        """
        overlaps = list(
            refs.overlapping(
                (row.policy_name, row.ref_rule) for row in self.policies
            )
        )
        if overlaps:
            pairs = "; ".join(f"{a} and {b}" for a, b in overlaps)
            raise ValueError(
                f"these signing policies cover a common reference: "
                f"{pairs}. Which key signs a push would depend on the "
                "order of this table"
            )
        return self

    def select(self, ref: str) -> Policy:
        """Return the policy of a reference, and thus the keys that sign.

        This is the only function that selects a key. Do not add a lookup
        by policy name: it gives the caller a second path to a key.

        Raises:
            Error: No policy or more than one policy covers `ref`, or the
                key files of the policy are not usable.
        """
        matched = [row for row in self.policies if row.accepts_ref(ref)]
        if not matched:
            raise Error(
                f"{ref} belongs to no signing policy of this table, so "
                "there is no key that may sign it"
            )
        if len(matched) > 1:
            names = ", ".join(row.policy_name for row in matched)
            raise Error(
                f"{ref} is covered by the rules of {names}; the policy "
                "rules must be disjoint, or which key signs a push "
                "depends on the order of the table, so this is refused "
                "rather than resolved"
            )
        selected = matched[0]
        # Each request is a new process, thus check the key files each time.
        selected.check_keys()
        if selected.unusable:
            raise Error(
                f"the signing policy {selected.policy_name!r} cannot "
                f"sign: {selected.unusable}"
            )
        return selected

    def check_keys(self) -> tuple[Policy, ...]:
        """Check the key files of each row.

        Returns:
            The rows that cannot sign. The result is a tuple, not a
            generator, because a generator that nobody reads checks no row.
        """
        return tuple(row for row in self.policies if row.check_keys())


def _no_duplicates(*, field: str, values: Iterable[str]) -> None:
    counted = collections.Counter(values)
    repeated = sorted(value for value, count in counted.items() if count > 1)
    if repeated:
        raise ValueError(
            f"{field} is repeated in the policy table: "
            f"{', '.join(repeated)}. Each row names its own policy, its "
            "own key and its own key file"
        )

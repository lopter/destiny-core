# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Check whether the vars of a machine are current.

The module gives a Nix expression that reduces the generators of a
machine to metadata, and the rules that compare this metadata with the
files of the source. The rules read no key material and do not run sops.
"""

import json
import subprocess
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, NamedTuple

#: The name of the validation hash file in the directory of a generator.
VALIDATION_HASH_NAME = ".validation-hash"

#: The `neededFor` values that only `clan machines update` delivers. A
#: switch does not deliver these files.
OUT_OF_BAND_PHASES = frozenset({"activation", "partitioning"})

#: A Nix function that keeps the fields of each generator that the rules
#: read. `relDir` comes from Nix, because it must agree with
#: `GeneratorId.rel_dir` in clan-core's `clan_lib/vars/_types.py`. The
#: fields do not include the owner and mode of a file or the display
#: options of a prompt, because these do not change the generated files.
#: Each field is a string, a boolean or a list of strings, thus the result
#: always serializes to JSON.
_GENERATORS = (
    "g: builtins.mapAttrs (n: x: {"
    " inherit (x) share validationHash dependencies;"
    " prompts = builtins.mapAttrs (pn: p: {"
    " inherit (p) name persist description type;"
    " }) x.prompts;"
    " files = builtins.mapAttrs (fn: f: {"
    " inherit (f) secret deploy neededFor; relDir = f.rel_dir;"
    " }) x.files;"
    "}) g"
)


class GateError(Exception):
    """The check could not run."""


class Verdict(NamedTuple):
    """The problems with the vars of one machine."""

    machine: str
    problems: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """True when the vars of the machine have no problems."""
        return not self.problems


class Metadata(NamedTuple):
    """The generators and default sops groups of one machine, from Nix."""

    generators: Mapping[str, Any]
    default_groups: tuple[str, ...]


def metadata_expression(config: str) -> str:
    """Return the Nix expression for the vars metadata of one machine.

    Args:
        config: A Nix expression for the `config` of the machine. The
            caller makes it from a machine name that it validated.
    """
    return (
        f"{{ defaultGroups = ({config}).clan.core.sops.defaultGroups"
        " or [ ];"
        f" generators = ({_GENERATORS}) ({config}).clan.core.vars.generators;"
        " }"
    )


def guarded_metadata(config: str) -> str:
    """Return `metadata_expression`, with a `throw` changed to `ok = false`.

    The expression runs in the nix-eval-jobs job of the machine. There, an
    error would replace the toplevel of the machine with an error line.
    `tryEval` catches a `throw` or a failed `assert`. It does not catch
    other errors, for example a missing attribute.
    """
    return (
        f"(let m = {metadata_expression(config)};"
        " r = builtins.tryEval (builtins.deepSeq m m);"
        " in if r.success then { ok = true; value = r.value; }"
        " else { ok = false; })"
    )


def read_guarded(payload: object) -> Metadata | None:
    """Return the metadata from the result of `guarded_metadata`.

    Returns:
        The metadata, or None if the expression threw or if the payload
        has a different shape.
    """
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return None
    return read_metadata_entry(payload.get("value"))


def read_metadata_entry(entry: object) -> Metadata | None:
    """Return the metadata from one result of `metadata_expression`.

    Returns:
        The metadata, or None if the entry has a different shape.
    """
    if not isinstance(entry, dict):
        return None
    generators = entry.get("generators")
    groups = entry.get("defaultGroups") or []
    if not isinstance(generators, dict) or not isinstance(groups, list):
        return None
    return Metadata(
        generators=generators,
        default_groups=tuple(str(g) for g in groups),
    )


def check_machines(
    *,
    flake: str,
    source: Path,
    machines: Sequence[str],
    timeout_sec: float,
    attr: str = "nixosConfigurations",
) -> list[Verdict]:
    """Evaluate the metadata of the machines and check each machine.

    Args:
        flake: The flake reference that the metadata comes from.
        source: The store path of the same tree. The rules read its files.
        machines: The machines to check.
        timeout_sec: The time limit of the evaluation, in seconds.
        attr: The flake attribute that contains the machines.

    Returns:
        One verdict for each machine. A conflict between the machines of
        a shared generator is in the verdict of each of these machines.

    Raises:
        GateError: The evaluation failed or gave no metadata for a
            machine.
    """
    metadata = read_metadata(
        flake=flake, attr=attr, machines=machines, timeout_sec=timeout_sec
    )
    shared: dict[str, list[str]] = {}
    for message, involved in shared_generator_conflicts(metadata):
        for machine in involved:
            shared.setdefault(machine, []).append(message)
    verdicts = []
    for machine in machines:
        entry = metadata.get(machine)
        if entry is None:
            raise GateError(f"nix eval returned no metadata for {machine}")
        problems = list(check_machine(source, machine, entry))
        problems += shared.get(machine, [])
        verdicts.append(Verdict(machine=machine, problems=tuple(problems)))
    return verdicts


def read_metadata(
    *,
    flake: str,
    attr: str,
    machines: Sequence[str],
    timeout_sec: float,
) -> dict[str, Metadata]:
    """Evaluate the vars metadata of each machine with `nix eval`.

    The evaluation does not update the lock file and does not use the
    registries. Thus the result depends only on the commit.

    The machine names go into a Nix expression without escaping. The
    caller must give only valid machine names.

    Raises:
        GateError: The evaluation failed, timed out, or gave an
            unexpected result.
    """
    selected = " ".join(f'"{m}"' for m in machines)
    apply_expr = (
        "cs: builtins.listToAttrs (map (n: { name = n; value ="
        f" {metadata_expression('cs.${n}.config')};"
        f" }}) [ {selected} ])"
    )
    try:
        proc = subprocess.run(
            [
                "nix",
                "eval",
                "--json",
                "--no-update-lock-file",
                "--no-use-registries",
                f"{flake}#{attr}",
                "--apply",
                apply_expr,
            ],
            capture_output=True,
            encoding="utf-8",
            check=False,
            timeout=timeout_sec,
        )
    except subprocess.TimeoutExpired as ex:
        raise GateError(
            f"the generators did not evaluate within {timeout_sec:g} seconds"
        ) from ex
    if proc.returncode != 0:
        stderr = proc.stderr.strip() or f"nix exited {proc.returncode}"
        raise GateError(f"could not read the generators: {stderr}")
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError as ex:
        raise GateError(f"nix eval did not return JSON: {ex}") from ex
    if not isinstance(payload, dict):
        raise GateError("nix eval returned an unexpected shape")
    metadata: dict[str, Metadata] = {}
    for machine, raw in payload.items():
        entry = read_metadata_entry(raw)
        if entry is None:
            raise GateError(f"nix eval returned no metadata for {machine}")
        metadata[machine] = entry
    return metadata


def shared_generator_conflicts(
    metadata: Mapping[str, Metadata],
) -> list[tuple[str, list[str]]]:
    """Find the shared generators that the machines define differently.

    A shared generator has one set of files, thus only one definition can
    be current. The function cannot know which definition is correct.
    Thus each conflict names all the machines that declare the generator.
    The comparison uses the fields that clan compares: the files, the
    prompts, the dependencies and the validation hash.

    Returns:
        One pair for each conflict: the message and the machines.
    """
    definitions: dict[str, dict[str, list[str]]] = {}
    for machine, entry in metadata.items():
        for name, raw in entry.generators.items():
            generator = raw if isinstance(raw, dict) else {}
            if not generator.get("share"):
                continue
            key = json.dumps(_comparable(generator), sort_keys=True)
            definitions.setdefault(name, {}).setdefault(key, []).append(machine)
    conflicts = []
    for name, by_definition in sorted(definitions.items()):
        if len(by_definition) < 2:
            continue
        groups = sorted(sorted(ms) for ms in by_definition.values())
        described = "; ".join(", ".join(ms) for ms in groups)
        message = (
            f"{name}: the shared generator is defined differently across "
            f"machines ({described}), so its files can be current for "
            "only one definition"
        )
        conflicts.append((message, [m for ms in groups for m in ms]))
    return conflicts


def _comparable(generator: dict[str, Any]) -> dict[str, Any]:
    return {
        "dependencies": generator.get("dependencies"),
        "prompts": generator.get("prompts"),
        "validationHash": generator.get("validationHash"),
        "files": generator.get("files"),
    }


def check_machine(
    source: Path, machine: str, metadata: Metadata
) -> Iterator[str]:
    """Yield each problem with the vars of one machine."""
    machine_keys = keys_of(source / "sops" / "machines" / machine)
    if not machine_keys:
        yield (
            f"sops/machines/{machine}/key.json is missing or names no key, "
            "so no secret can be encrypted to this machine"
        )
    group_keys = default_group_keys(source, metadata.default_groups)
    for name, raw in metadata.generators.items():
        generator = raw if isinstance(raw, dict) else {}
        files = generator.get("files") or {}
        directory = generator_dir(source, machine, name, generator)
        yield from check_files(
            directory, files, name, machine, machine_keys, group_keys
        )
        yield from check_validation(
            directory, generator.get("validationHash"), name
        )
    age_key = source / "sops" / "secrets" / f"{machine}-age.key" / "secret"
    if not age_key.is_file():
        yield (
            f"{age_key} is missing, so the machine cannot decrypt anything "
            "it is given"
        )


def generator_dir(
    source: Path, machine: str, name: str, generator: dict[str, Any]
) -> Path:
    """Return the directory of the files of a generator.

    All the files of a generator have the same `relDir`, thus any file
    gives the directory. A generator with no files has a directory for
    its validation hash too. For it, the function uses the rule of clan.
    """
    for spec in (generator.get("files") or {}).values():
        rel_dir = spec.get("relDir") if isinstance(spec, dict) else None
        if isinstance(rel_dir, str):
            return source / "vars" / rel_dir
    if generator.get("share"):
        return source / "vars" / "shared" / name
    return source / "vars" / "per-machine" / machine / name


def check_files(
    directory: Path,
    files: dict[str, Any],
    generator: str,
    machine: str,
    machine_keys: set[str],
    group_keys: set[str],
) -> Iterator[str]:
    """Yield each problem with the files of one generator."""
    for file_name, raw in files.items():
        spec = raw if isinstance(raw, dict) else {}
        label = f"{generator}/{file_name}"
        # `deploy` defaults to true in clan-core.
        deployed = bool(spec.get("deploy", True))
        needed_for = spec.get("neededFor")
        if deployed and needed_for in OUT_OF_BAND_PHASES:
            yield (
                f"{label}: needed for {needed_for}, which only `clan "
                "machines update` delivers; deploy this machine with it"
            )
        secret = bool(spec.get("secret", False))
        path = directory / file_name / ("secret" if secret else "value")
        if not path.is_file():
            yield f"{label}: {path} is missing"
            continue
        if secret and deployed:
            yield from check_recipients(
                directory / file_name,
                label,
                machine,
                machine_keys,
                group_keys,
            )


def check_recipients(
    file_dir: Path,
    label: str,
    machine: str,
    machine_keys: set[str],
    group_keys: set[str],
) -> Iterator[str]:
    """Yield each problem with the recipients of one secret.

    The checks are the same as in clan. The first check is that a key of
    the machine is in the sops header. The second check is that the
    header has the recipients that the tree declares: the symlinks beside
    the file and the default groups of the machine. Thus the check finds
    a recipient that was added or removed without a new encryption.
    """
    try:
        in_header = header_recipients(file_dir / "secret")
    except (OSError, json.JSONDecodeError) as ex:
        yield f"{label}: could not read the sops header: {ex}"
        return
    if machine_keys and not machine_keys & in_header:
        yield f"{label}: not encrypted to {machine}, which deploys it"
    intended = intended_recipients(file_dir) | group_keys
    missing = intended - in_header
    extra = in_header - intended
    if missing:
        yield f"{label}: not encrypted to {', '.join(sorted(missing))}"
    if extra:
        yield f"{label}: still encrypted to {', '.join(sorted(extra))}"


def header_recipients(secret: Path) -> set[str]:
    """Return the age recipients and PGP fingerprints in a sops header.

    Raises:
        OSError: The file cannot be read.
        json.JSONDecodeError: The file is not JSON.
    """
    payload = json.loads(secret.read_text())
    sops = payload.get("sops") if isinstance(payload, dict) else None
    sops = sops if isinstance(sops, dict) else {}
    return {
        str(entry["recipient"])
        for entry in sops.get("age") or []
        if isinstance(entry, dict) and "recipient" in entry
    } | {
        str(entry["fp"])
        for entry in sops.get("pgp") or []
        if isinstance(entry, dict) and "fp" in entry
    }


def intended_recipients(file_dir: Path) -> set[str]:
    """Return the keys that the symlinks beside a secret name, as clan does."""
    recipients: set[str] = set()
    for holder in _recipient_dirs(file_dir):
        recipients |= keys_of_type(holder)
    return recipients


def default_group_keys(source: Path, groups: Iterable[str]) -> set[str]:
    """Return the keys of the members of the default sops groups.

    clan adds these keys to the recipients of each secret, also when the
    secret has no symlink to the group.
    """
    keys: set[str] = set()
    for group in groups:
        for kind in ("machines", "users"):
            keys |= keys_of_type(source / "sops" / "groups" / group / kind)
    return keys


def _recipient_dirs(file_dir: Path) -> Iterable[Path]:
    for kind in ("machines", "users"):
        yield file_dir / kind
    groups = file_dir / "groups"
    if groups.is_dir():
        for group in groups.iterdir():
            for kind in ("machines", "users"):
                yield group / kind


def keys_of_type(folder: Path) -> set[str]:
    """Return the keys of the members that a `machines` or `users` links to.

    As in clan's `collect_keys_for_type`, only a symlink counts, and only
    when it resolves into a directory with the same name. A plain
    directory or a link into a different directory is not a recipient.
    """
    keys: set[str] = set()
    if not folder.is_dir():
        return keys
    for link in folder.iterdir():
        if not link.is_symlink():
            continue
        try:
            target = link.resolve(strict=True)
        except (FileNotFoundError, RuntimeError):
            continue
        if target.parent.name != folder.name:
            continue
        keys |= keys_of(target)
    return keys


def keys_of(member_dir: Path) -> set[str]:
    """Return the public keys in the `key.json` of a member.

    A missing or unreadable `key.json` gives an empty set.
    """
    key_json = member_dir / "key.json"
    if not key_json.is_file():
        return set()
    try:
        payload = json.loads(key_json.read_text())
    except (OSError, json.JSONDecodeError):
        return set()
    entries = payload if isinstance(payload, list) else [payload]
    return {
        str(entry["publickey"])
        for entry in entries
        if isinstance(entry, dict) and "publickey" in entry
    }


def check_validation(
    directory: Path, validation_hash: object, generator: str
) -> Iterator[str]:
    """Yield a problem if the validation hash on disk disagrees with Nix.

    A generator with a null `validation` must have no hash file. Most
    generators of this clan have a null validation, thus for them the
    check finds a stale hash.
    """
    path = directory / VALIDATION_HASH_NAME
    if validation_hash is None:
        if path.exists():
            yield (
                f"{generator}: {path} exists but the generator has no "
                "validation, so the hash can never be checked"
            )
        return
    if not path.is_file():
        yield (
            f"{generator}: {path} is missing, so the generator has never "
            "been run against its current inputs"
        )
        return
    try:
        on_disk = path.read_text().strip()
    except (OSError, UnicodeDecodeError) as ex:
        yield f"{generator}: could not read {path}: {ex}"
        return
    if on_disk != str(validation_hash):
        yield (
            f"{generator}: the validation hash on disk does not match the "
            "one Nix computed; the generator must be run again"
        )

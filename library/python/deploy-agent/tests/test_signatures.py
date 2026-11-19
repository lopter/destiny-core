# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

"""Tests for the check of a signature over the copy of this store, and
for the binary cache that `nix store copy-sigs` reads.

The fixture is a real path info: `nix store sign` signed the copy with a
test key, and `nix hash convert` printed the nix32 hash.
"""

import json
import subprocess
from pathlib import Path
from typing import NamedTuple

import pytest
from dobles import expect  # type: ignore[import-untyped]

from clan_destiny.deploy_agent import signatures

from . import fixtures

DATA = fixtures.DATA

PATH = "/nix/store/z8xc608nkbygys7ynwwkbzxxd31qxhfi-unit-script-nginx-pre-start"
OTHER_PATH = "/nix/store/xr0arxghwxs581d3nak43r7a0ka111j9-nginx.conf"
#: The public key of the test key that signed the fixture.
TEST_KEY = "test-1:Cddj46yyBzjyshdFw+egC7lhdyeaN3hemnBTorI6YOU="
#: What `nix hash convert --to nix32` printed for the NAR hash.
NIX32 = "sha256:0rgbxn1lhrmvx8klcxb0vy8wsmg3wjqiiw1y136087n7zbjinjcx"
#: A key of the integrity set of the fixture policy, which is not an
#: Ed25519 key.
NOT_ED25519 = (
    "clan-admin-1:YWRtaW4tb25lLXB1YmxpYy1oYWxmLW5vdC1yZWFsLWF0LWFsbA=="
)


def _signed() -> signatures.PathInfo:
    payload = json.loads((DATA / "path-info-test-signed.json").read_text())
    return signatures.PathInfo.from_json(PATH, payload[PATH])


SIGNED = _signed()
SIGNATURE = SIGNED.signatures[0]
UNSIGNED = SIGNED._replace(signatures=())
KEYS = signatures.public_keys([TEST_KEY, NOT_ED25519])


def test_the_nar_hash_converts_as_nix_converts_it() -> None:
    assert signatures.nar_hash_nix32(SIGNED.nar_hash) == NIX32


class CheckCase(NamedTuple):
    info: signatures.PathInfo
    signature: str
    #: A part of the reason, or None for an accepted signature.
    reason: str | None


_CHECKS: dict[str, CheckCase] = {
    "verifies-over-an-unsigned-copy": CheckCase(
        info=UNSIGNED, signature=SIGNATURE, reason=None
    ),
    "name-outside-the-integrity-set": CheckCase(
        info=UNSIGNED,
        signature="test-2:" + SIGNATURE.partition(":")[2],
        reason="test-2 is not a key of the integrity set",
    ),
    "made-over-another-path": CheckCase(
        info=UNSIGNED._replace(path=OTHER_PATH),
        signature=SIGNATURE,
        reason="does not verify over this store's copy",
    ),
    "copy-with-another-nar-hash": CheckCase(
        info=UNSIGNED._replace(
            nar_hash="sha256-" + "A" * 43 + "=",
        ),
        signature=SIGNATURE,
        reason="does not verify over this store's copy",
    ),
    "copy-with-another-reference": CheckCase(
        info=UNSIGNED._replace(references=UNSIGNED.references[1:]),
        signature=SIGNATURE,
        reason="does not verify over this store's copy",
    ),
    "bytes-that-do-not-decode": CheckCase(
        info=UNSIGNED,
        signature="test-1:not!base64",
        reason="not valid base64",
    ),
    "bytes-that-are-not-a-signature": CheckCase(
        info=UNSIGNED,
        signature="test-1:" + "A" * 4,
        reason="not an Ed25519 signature",
    ),
    "key-that-is-not-ed25519": CheckCase(
        info=UNSIGNED,
        signature="clan-admin-1:" + SIGNATURE.partition(":")[2],
        reason="is not an Ed25519 public key",
    ),
}


@pytest.mark.parametrize(
    "info, signature, reason", tuple(_CHECKS.values()), ids=tuple(_CHECKS)
)
def test_check(
    info: signatures.PathInfo, signature: str, reason: str | None
) -> None:
    found = signatures.check(info, signature, KEYS)
    if reason is None:
        assert found is None
    else:
        assert found is not None
        assert reason in found


class EntriesCase(NamedTuple):
    closure: dict[str, signatures.PathInfo]
    entries: dict[str, tuple[str, ...]]
    accepted: dict[str, tuple[str, ...]]
    #: The reason of each refusal, by path.
    refused: dict[str, str]
    unsigned: tuple[str, ...]


#: A signature by a key outside the integrity set.
OTHER_NAME_SIGNATURE = "test-2:" + SIGNATURE.partition(":")[2]
#: A signature by a key of the integrity set, that verifies over nothing.
NOT_VERIFYING = "test-1:" + "A" * 86 + "=="

_ENTRIES: dict[str, EntriesCase] = {
    "accepted": EntriesCase(
        closure={PATH: UNSIGNED},
        entries={PATH: (SIGNATURE,)},
        accepted={PATH: (SIGNATURE,)},
        refused={},
        unsigned=(),
    ),
    "outside-the-closure": EntriesCase(
        closure={OTHER_PATH: SIGNED._replace(path=OTHER_PATH)},
        entries={PATH: (SIGNATURE,)},
        accepted={},
        refused={PATH: "the path is not in the closure"},
        unsigned=(OTHER_PATH,),
    ),
    "copy-with-a-signature-that-verifies-is-not-checked": EntriesCase(
        closure={PATH: SIGNED},
        entries={PATH: (OTHER_NAME_SIGNATURE,)},
        accepted={},
        refused={},
        unsigned=(),
    ),
    "copy-with-a-signature-outside-the-set-is-checked": EntriesCase(
        closure={PATH: UNSIGNED._replace(signatures=(OTHER_NAME_SIGNATURE,))},
        entries={PATH: (SIGNATURE,)},
        accepted={PATH: (SIGNATURE,)},
        refused={},
        unsigned=(),
    ),
    "copy-with-an-integrity-name-that-does-not-verify": EntriesCase(
        closure={PATH: UNSIGNED._replace(signatures=(NOT_VERIFYING,))},
        entries={PATH: (SIGNATURE,)},
        accepted={PATH: (SIGNATURE,)},
        refused={},
        unsigned=(),
    ),
    "content-addressed-is-not-checked": EntriesCase(
        closure={PATH: UNSIGNED._replace(content_addressed=True)},
        entries={PATH: (OTHER_NAME_SIGNATURE,)},
        accepted={},
        refused={},
        unsigned=(),
    ),
    "unsigned-copy-without-an-entry": EntriesCase(
        closure={PATH: UNSIGNED},
        entries={},
        accepted={},
        refused={},
        unsigned=(PATH,),
    ),
    "one-accepted-one-refused": EntriesCase(
        closure={PATH: UNSIGNED},
        entries={PATH: (OTHER_NAME_SIGNATURE, SIGNATURE)},
        accepted={PATH: (SIGNATURE,)},
        refused={PATH: "test-2 is not a key of the integrity set"},
        unsigned=(),
    ),
}


@pytest.mark.parametrize(
    "closure, entries, accepted, refused, unsigned",
    tuple(_ENTRIES.values()),
    ids=tuple(_ENTRIES),
)
def test_check_entries(
    closure: dict[str, signatures.PathInfo],
    entries: dict[str, tuple[str, ...]],
    accepted: dict[str, tuple[str, ...]],
    refused: dict[str, str],
    unsigned: tuple[str, ...],
) -> None:
    found = signatures.check_entries(closure, entries, KEYS)
    assert found.accepted == accepted
    assert {r.path: r.reason for r in found.refused} == refused
    assert found.unsigned == unsigned


def test_the_cache_has_the_hash_size_and_references_of_this_copy(
    tmp_path: Path,
) -> None:
    signatures.write_cache(tmp_path, {PATH: UNSIGNED}, {PATH: (SIGNATURE,)})

    narinfo_path = tmp_path / "z8xc608nkbygys7ynwwkbzxxd31qxhfi.narinfo"
    narinfo = narinfo_path.read_text()
    assert narinfo.splitlines() == [
        f"StorePath: {PATH}",
        "URL: nar/z8xc608nkbygys7ynwwkbzxxd31qxhfi.nar",
        "Compression: none",
        f"NarHash: {NIX32}",
        "NarSize: 696",
        "References: cv26lajr20gqq23zdpjzs54z8gf5pvyi-nginx-1.31.8 "
        "nnm9gdr70ihc6zc9298mzz8jpcgaciql-bash-5.3p20 "
        "xr0arxghwxs581d3nak43r7a0ka111j9-nginx.conf",
        f"Sig: {SIGNATURE}",
    ]
    assert (tmp_path / "nix-cache-info").read_text() == (
        "StoreDir: /nix/store\n"
    )


def _completed(
    returncode: int, stdout: str = "", stderr: str = ""
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _is_copy_sigs(argv: list[str], **kwargs: object) -> bool:
    return (
        argv[:3] == ["nix", "store", "copy-sigs"]
        and argv[-1] == "--stdin"
        and argv[4].startswith("file://")
        and kwargs["input"] == f"{PATH}\n"
    )


def _is_path_info(argv: list[str], **kwargs: object) -> bool:
    return (
        argv[:2] == ["nix", "path-info"]
        and argv[-1] == PATH
        and "--store" not in argv
    )


def test_add_runs_copy_sigs_with_the_paths_on_standard_input() -> None:
    expect(subprocess).run.with_args_validator(_is_copy_sigs).and_return(
        _completed(0)
    ).once()

    assert signatures.add({PATH: UNSIGNED}, {PATH: (SIGNATURE,)}) == 1


def test_add_does_not_run_nix_for_signatures_the_copy_has() -> None:
    expect(subprocess).run.never()

    assert signatures.add({PATH: SIGNED}, {PATH: (SIGNATURE,)}) == 0


def test_a_copy_sigs_failure_is_an_error() -> None:
    expect(subprocess).run.with_args_validator(_is_copy_sigs).and_return(
        _completed(1, stderr="boom")
    ).once()

    with pytest.raises(signatures.SignatureError, match="boom"):
        signatures.add({PATH: UNSIGNED}, {PATH: (SIGNATURE,)})


def test_read_closure_reads_the_local_store() -> None:
    payload = (DATA / "path-info-test-signed.json").read_text()
    expect(subprocess).run.with_args_validator(_is_path_info).and_return(
        _completed(0, stdout=payload)
    ).once()

    assert signatures.read_closure(PATH) == {PATH: SIGNED}


def test_read_closure_refuses_an_output_without_the_toplevel() -> None:
    expect(subprocess).run.with_args_validator(_is_path_info).and_return(
        _completed(0, stdout="{}")
    ).once()

    with pytest.raises(signatures.SignatureError, match="reported nothing"):
        signatures.read_closure(PATH)

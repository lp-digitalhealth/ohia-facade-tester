"""The published use cases of ohia-test-data, loaded into the folder test-data/ of this tester.

Nothing is kept here as a copy in git. `python -m tester load` fetches one version (a commit) and keeps, for each use case,
its FHIR files and its 360X messages as published. After that no network is needed.
"""

from __future__ import annotations

import gzip
import http.client
import io
import json
import os
import re
import shutil
import tarfile
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zlib
from pathlib import Path, PurePosixPath
from typing import Any

# The version of the test data that the cases are checked with. A new one is a reviewed change.
CHECKED_VERSION = "16cd4d6d971e564bb9a0f2b1888a433f0becbcfb"
ARCHIVE = "https://codeload.github.com/lp-digitalhealth/ohia-test-data/tar.gz/"
FOLDER = Path(__file__).resolve().parent.parent / "test-data"
# Where a use case's files are in ohia-test-data, and the folder they get here
PARTS = {"fhir-resources/purpose-built": "fhir", "360x": "360x"}
USE_CASE = re.compile(r"^(uc\d+[a-z]?|g10)-")
INTERACTION = re.compile(r"^interaction-(\d+)$")


class DataError(Exception):
    """The test data is not there, or can not be loaded. The message says what to do."""


def fetch(version: str) -> bytes:
    if not re.fullmatch(r"[A-Za-z0-9][\w./-]*", version) or ".." in version:
        raise DataError(f"'{version}' is not a version. Use a commit of ohia-test-data, or main for the newest.")
    try:
        with urllib.request.urlopen(ARCHIVE + urllib.parse.quote(version), timeout=120) as answer:
            return answer.read()
    except urllib.error.HTTPError as e:
        raise DataError(f"ohia-test-data has no version '{version}'." if e.code == 404 else f"GitHub answered {e.code}. Try again later.") from e
    except (OSError, http.client.HTTPException) as e:
        raise DataError(f"GitHub can not be reached: {getattr(e, 'reason', e)}") from e


def unpack(archive: bytes) -> tuple[str, dict[str, dict[str, bytes]]]:
    """(commit, use case -> path here -> content), from GitHub's archive of one version."""
    found: dict[str, dict[str, bytes]] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(gzip.decompress(archive))) as tar:
            commit = tar.pax_headers.get("comment", "")
            for member in tar:
                parts = PurePosixPath(member.name).parts[2:]        # without <repository>/2026-CMS-Connectathon
                for where, name in PARTS.items():
                    at = PurePosixPath(where).parts
                    if member.isfile() and parts[:len(at)] == at and len(parts) > len(at) + 1 and ".." not in parts:
                        folder, inside = parts[len(at)], parts[len(at) + 1:]
                        use_case = USE_CASE.match(folder)
                        if use_case:
                            # The 360X files of a use case can stand in more than one folder: keep their names
                            path = "/".join((name, *((folder,) if name == "360x" else ()), *inside))
                            found.setdefault(use_case[1], {})[path] = tar.extractfile(member).read()
    except (tarfile.TarError, OSError, EOFError, zlib.error) as e:
        raise DataError(f"The download is damaged: {e}. Load it again.") from e
    if not re.fullmatch(r"[0-9a-f]{40}", commit) or not found:
        raise DataError("The download is not a version of ohia-test-data that this tester can read.")
    return commit, found


def load(use_cases: list[str], version: str = CHECKED_VERSION, folder: Path | None = None, archive: bytes | None = None) -> dict[str, str]:
    """Load, or load again, the use cases (none named: all). Returns those that were loaded, with their version.

    What is there stays as it is until the new files are complete.
    """
    folder = folder or FOLDER
    commit, found = unpack(fetch(version) if archive is None else archive)
    unknown = [u for u in use_cases if u not in found]
    if unknown:
        raise DataError(f"There is no use case {', '.join(unknown)}. There are: {', '.join(sorted(found))}.")
    done = {}
    for use_case in sorted(set(use_cases) or found):
        try:
            _put(folder, use_case, found[use_case], commit)
        except OSError as e:
            raise DataError(f"{use_case} can not be written to {folder}: {e}. Load it again. "
                            f"Loaded before that: {', '.join(done) or 'none'}. The others are as they were.") from e
        done[use_case] = commit
    return done


def _put(folder: Path, use_case: str, files: dict[str, bytes], commit: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".loading-") as temporary:
        new = Path(temporary) / use_case
        for path, content in files.items():
            (new / path).parent.mkdir(parents=True, exist_ok=True)
            (new / path).write_bytes(content)
        (new / "version.json").write_text(json.dumps({"commit": commit}) + "\n", encoding="utf-8")
        old = Path(temporary) / "old"
        if (folder / use_case).exists():
            os.replace(folder / use_case, old)
        try:
            os.replace(new, folder / use_case)
        except OSError:
            if old.exists():        # else it is deleted with the temporary folder
                os.replace(old, folder / use_case)
            raise


def loaded(folder: Path | None = None) -> dict[str, str]:
    """use case -> the version that is here"""
    return {p.parent.name: json.loads(p.read_text(encoding="utf-8"))["commit"] for p in sorted((folder or FOLDER).glob("*/version.json"))
            if not p.parent.name.startswith(".")}


def use_case_folder(use_case: str, folder: Path | None = None) -> Path:
    folder = folder or FOLDER
    if use_case not in loaded(folder):
        raise DataError(f"The use case {use_case} is not loaded. Load it first: python -m tester load {use_case}")
    return folder / use_case


def interaction_folder(use_case: str, number: int, folder: Path | None = None) -> Path:
    return use_case_folder(use_case, folder) / "fhir" / "interactions" / f"interaction-{number:02d}"


def interaction_bundle(use_case: str, number: int, folder: Path | None = None) -> dict[str, Any]:
    """The published Bundle. It also holds the records of the interactions before it."""
    path = interaction_folder(use_case, number, folder) / f"interaction-{number:02d}-bundle.json"
    if not path.is_file():
        raise DataError(f"{use_case} has no Bundle for interaction {number}.")
    return json.loads(path.read_text(encoding="utf-8"))


def interactions(use_case: str, folder: Path | None = None) -> list[int]:
    """The interactions that have a Bundle."""
    found = (use_case_folder(use_case, folder) / "fhir").glob("interactions/interaction-*/interaction-*-bundle.json")
    return sorted({int(INTERACTION.match(p.parent.name)[1]) for p in found if p.name == p.parent.name + "-bundle.json"})

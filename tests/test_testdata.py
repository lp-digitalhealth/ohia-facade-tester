"""Loading the use cases, and what a case says when its use case is not there."""

import contextlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tester import testdata
from tester.__main__ import main

OLD, NEW = "a" * 40, "b" * 40


def archive(commit: str, files: dict[str, str]) -> bytes:
    """As GitHub makes it: one folder at the top, and the commit in the header."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": commit}) as tar:
        for name, text in files.items():
            info = tarfile.TarInfo(f"ohia-test-data-x/{name}")
            info.size = len(text.encode())
            tar.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()


def sample(text: str = "1", commit: str = OLD) -> bytes:
    top = "2026-CMS-Connectathon"
    return archive(commit, {
        f"{top}/fhir-resources/purpose-built/uc03-child/interactions/interaction-01/interaction-01-bundle.json": json.dumps({"entry": [], "id": text}),
        f"{top}/fhir-resources/purpose-built/uc03-child/interactions/interaction-01/only-{text}.json": "{}",
        f"{top}/fhir-resources/purpose-built/uc08-kidney/base/patient.json": "{}",
        f"{top}/360x/uc08-kidney/01-request/package.zip": "zip",
        f"{top}/360x/uc08-kidney/../../../escape.txt": "no",
        f"{top}/360x/README.md": "not a use case",
        "README.md": "not a use case"})


class Load(unittest.TestCase):
    def setUp(self):
        held = tempfile.TemporaryDirectory()
        self.addCleanup(held.cleanup)
        self.folder = Path(held.name) / "test-data"
        patch = mock.patch.object(testdata, "FOLDER", self.folder)
        patch.start()
        self.addCleanup(patch.stop)

    def run_main(self, *words: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(words))
        return code, out.getvalue(), err.getvalue()

    def test_all_use_cases_are_loaded_as_published(self):
        self.assertEqual({"uc03": OLD, "uc08": OLD}, testdata.load([], archive=sample()))
        self.assertEqual({"uc03": OLD, "uc08": OLD}, testdata.loaded())
        self.assertEqual("zip", (self.folder / "uc08/360x/uc08-kidney/01-request/package.zip").read_text())
        self.assertEqual("1", testdata.interaction_bundle("uc03", 1)["id"])
        self.assertEqual([], [p for p in self.folder.parent.rglob("escape.txt")])

    def test_loading_again_replaces_one_and_leaves_the_other(self):
        testdata.load([], archive=sample())
        testdata.load(["uc03"], archive=sample("2", NEW))
        self.assertEqual({"uc03": NEW, "uc08": OLD}, testdata.loaded())
        names = {p.name for p in testdata.interaction_folder("uc03", 1).iterdir()}
        self.assertEqual({"interaction-01-bundle.json", "only-2.json"}, names, "a file that is no longer published must go")
        self.assertEqual({"uc03", "uc08"}, {p.name for p in self.folder.iterdir()})

    def test_a_damaged_download_or_an_unknown_use_case_changes_nothing(self):
        testdata.load([], archive=sample())
        for use_cases, data in ((["uc03"], sample("2", NEW)[:200]), (["uc03", "uc99"], sample("2", NEW)), ([], b"<html>")):
            with self.assertRaises(testdata.DataError):
                testdata.load(use_cases, archive=data)
            self.assertEqual({"uc03": OLD, "uc08": OLD}, testdata.loaded())

    def test_a_version_can_not_point_somewhere_else(self):
        for version in ("../../other/repo/tar.gz/main", "-x", "", "a b"):
            with self.assertRaises(testdata.DataError):
                testdata.fetch(version)

    def test_the_command_says_what_and_which_version(self):
        with mock.patch.object(testdata, "fetch", return_value=sample()) as fetch:
            code, out, _ = self.run_main("load")
            fetch.assert_called_once_with(testdata.CHECKED_VERSION)
            self.assertEqual((0, "Loaded uc03, uc08: version aaaaaaa of ohia-test-data.\n"), (code, out))
            fetch.return_value = sample("2", NEW)
            code, out, _ = self.run_main("load", "uc03", "--version", "main")
            fetch.assert_called_with("main")
        self.assertIn("uc03  bbbbbbb", out)
        self.assertIn("uc08  aaaaaaa", out)

    def test_a_case_without_its_use_case_says_so_and_sends_nothing(self):
        with mock.patch.dict("os.environ", {"BASE_URL": "https://server.example.org", "API_TOKEN": "t"}), \
                mock.patch("tester.__main__.run_cases") as run:
            code, _, err = self.run_main("run", "--case", "hie-referral")
        self.assertEqual(2, code)
        self.assertIn("python -m tester load uc03", err)
        run.assert_not_called()

    def test_each_case_names_what_it_uses(self):
        """With only what a case needs, its data can be read; without it, not."""
        from tester.checks.hie_referral import referral_bundle
        from tester.receiver import build_payload
        with self.assertRaisesRegex(testdata.DataError, "load uc03"):
            referral_bundle()
        with self.assertRaisesRegex(testdata.DataError, "load uc04a"):
            build_payload("https://receiver.example.org")


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
import contextlib
import importlib.machinery
import importlib.util
import io
import json
from pathlib import Path
import plistlib
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/spotlight-privacy"
loader = importlib.machinery.SourceFileLoader("spotlight_privacy", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
privacy = importlib.util.module_from_spec(spec)
loader.exec_module(privacy)


class FakeRunner:
    def __init__(self, counts=None, restart_code=0):
        self.counts = counts or {}
        self.restart_code = restart_code
        self.calls = []

    def __call__(self, argv, **_):
        self.calls.append(argv)
        if argv[0] == "/usr/bin/mdfind":
            return subprocess.CompletedProcess(argv, 0, str(self.counts.get(argv[2], 0)) + "\n", "")
        return subprocess.CompletedProcess(argv, self.restart_code, "", "boom" if self.restart_code else "")


class SpotlightPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="spotlight-privacy-test-")
        base = Path(self.temporary.name)
        self.home = base / "home"
        for name in ("GIT", ".cache/sub", "Library/Caches"):
            (self.home / name).mkdir(parents=True)
        self.plist = base / "VolumeConfiguration.plist"
        self.profile = base / "profile.json"
        self.profile.write_text(json.dumps({"version": 1, "home_relative_paths":
                                            ["GIT", ".cache", "Library/Caches", "absent"]}))

    def tearDown(self):
        self.temporary.cleanup()

    def targets(self):
        return privacy.resolve_targets(self.home, privacy.load_profile(self.profile))

    def test_profile_rejects_escaping_paths(self):
        for bad in (["/etc"], ["../x"], ["a/../../b"], [], [3]):
            self.profile.write_text(json.dumps({"version": 1, "home_relative_paths": bad}))
            with self.assertRaises(privacy.PrivacyError):
                privacy.load_profile(self.profile)

    def test_missing_paths_are_skipped(self):
        self.assertEqual(len(self.targets()), 3)
        self.assertFalse(any(path.endswith("absent") for path in self.targets()))

    def test_check_without_root_reports_unknown_and_counts(self):
        targets = self.targets()
        runner = FakeRunner({targets[0]: 42})
        result = privacy.reconcile(targets, self.plist, runner=runner, is_root=False)
        self.assertFalse(result["match"])
        self.assertEqual({row["configured"] for row in result["targets"]}, {"unknown"})
        self.assertEqual(result["targets"][0]["indexed_items"], 42)
        self.assertFalse(self.plist.exists())

    def test_apply_needs_root(self):
        with self.assertRaises(privacy.PrivacyError):
            privacy.reconcile(self.targets(), self.plist, apply=True, runner=FakeRunner(), is_root=False)

    def test_apply_preserves_existing_keys_and_is_idempotent(self):
        original = {"Exclusions": ["/Volumes/Other"], "Stores": {"x": 1}}
        self.plist.write_bytes(plistlib.dumps(original, fmt=plistlib.FMT_BINARY))
        runner = FakeRunner()
        first = privacy.reconcile(self.targets(), self.plist, apply=True, runner=runner, is_root=True)
        self.assertTrue(first["match"])
        self.assertEqual(len(first["written"]), 3)
        self.assertTrue(first["restarted_indexer"])
        stored = plistlib.loads(self.plist.read_bytes())
        self.assertEqual(stored["Stores"], {"x": 1})
        self.assertEqual(stored["Exclusions"][0], "/Volumes/Other")
        self.assertTrue(set(self.targets()) <= set(stored["Exclusions"]))
        self.assertTrue(self.plist.read_bytes().startswith(b"bplist"))
        second = privacy.reconcile(self.targets(), self.plist, apply=True, runner=runner, is_root=True)
        self.assertEqual(second["written"], [])
        self.assertFalse(second["restarted_indexer"])
        self.assertEqual(plistlib.loads(self.plist.read_bytes())["Exclusions"], stored["Exclusions"])

    def test_restart_failure_is_reported(self):
        with self.assertRaises(privacy.PrivacyError):
            privacy.reconcile(self.targets(), self.plist, apply=True, runner=FakeRunner(restart_code=1),
                              is_root=True)

    def test_unexpected_exclusions_shape_fails_closed(self):
        self.plist.write_bytes(plistlib.dumps({"Exclusions": "nope"}))
        with self.assertRaises(privacy.PrivacyError):
            privacy.reconcile(self.targets(), self.plist, apply=True, runner=FakeRunner(), is_root=True)

    def test_main_json_check(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = privacy.main(["--json", "--profile", str(self.profile), "--home", str(self.home),
                                 "--plist", str(self.plist)], runner=FakeRunner())
        payload = json.loads(out.getvalue())
        self.assertIn(code, (0, 1))
        self.assertEqual(payload["mode"], "check")
        self.assertEqual(len(payload["targets"]), 3)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import plistlib
import pwd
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
    def __init__(self, counts=None, restart_code=0, on_restart=None, never_respawn=False):
        self.never_respawn = never_respawn
        self.counts = counts or {}
        self.restart_code = restart_code
        self.on_restart = on_restart
        self.calls = []

    def __call__(self, argv, **_):
        self.calls.append(argv)
        if argv[0] == "/usr/bin/mdfind":
            return subprocess.CompletedProcess(argv, 0, str(self.counts.get(argv[2], 0)) + "\n", "")
        if argv[0] == "/usr/bin/pgrep":
            return subprocess.CompletedProcess(argv, 1 if self.never_respawn else 0, "", "")
        if self.on_restart:
            self.on_restart()
        return subprocess.CompletedProcess(argv, self.restart_code, "", "boom" if self.restart_code else "")

    def restarts(self):
        return [call for call in self.calls if call[0] == "/usr/bin/pkill"]


def no_sleep(_):
    return None


class SpotlightPrivacyTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="spotlight-privacy-test-")
        self.base = Path(os.path.realpath(self.temporary.name))
        self.home = self.base / "home"
        for name in ("GIT", ".cache/sub", "Library/Caches"):
            (self.home / name).mkdir(parents=True)
        self.plist = self.base / "VolumeConfiguration.plist"
        self.profile = self.base / "profile.json"
        self.write_profile(["GIT", ".cache", "Library/Caches", "absent"])

    def tearDown(self):
        self.temporary.cleanup()

    def write_profile(self, entries):
        self.profile.write_text(json.dumps({"version": 1, "home_relative_paths": entries}))

    def write_plist(self, config, fmt=plistlib.FMT_BINARY, mode=0o600):
        self.plist.write_bytes(plistlib.dumps(config, fmt=fmt))
        os.chmod(self.plist, mode)

    def targets(self):
        targets, _ = privacy.resolve_targets(self.home, privacy.load_profile(self.profile), self.base)
        return targets

    def apply(self, runner=None):
        return privacy.reconcile(self.targets(), self.plist, apply=True, runner=runner or FakeRunner(),
                                 is_root=True, sleep=no_sleep)

    def run_main(self, *extra, runner=None, is_root=False):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = privacy.main(["--json", "--profile", str(self.profile), "--home", str(self.home),
                                 "--plist", str(self.plist), "--volume", str(self.base), *extra],
                                runner=runner or FakeRunner(), is_root=is_root, sleep=no_sleep)
        return code, json.loads(out.getvalue())

    def test_profile_rejects_escaping_paths(self):
        for bad in (["/etc"], ["../x"], ["a/../../b"], [], [3]):
            self.write_profile(bad)
            with self.assertRaises(privacy.PrivacyError):
                privacy.load_profile(self.profile)

    def test_missing_paths_are_skipped(self):
        self.assertEqual(len(self.targets()), 3)
        self.assertFalse(any(path.endswith("absent") for path in self.targets()))

    def test_symlink_outside_home_is_skipped(self):
        outside = self.base / "outside"
        outside.mkdir()
        (self.home / "go").symlink_to(outside)
        self.write_profile(["GIT", "go"])
        targets, skipped = privacy.resolve_targets(self.home, privacy.load_profile(self.profile), self.base)
        self.assertEqual(targets, [str(self.home / "GIT")])
        self.assertEqual(skipped, [{"path": str(self.home / "go"), "reason": "resolves outside home"}])

    def test_root_without_sudo_user_refuses(self):
        with self.assertRaises(privacy.PrivacyError):
            privacy.target_home(euid=0, environ={})
        with self.assertRaises(privacy.PrivacyError):
            privacy.target_home(euid=0, environ={"SUDO_USER": "root"})

    def test_sudo_resolves_invoking_user_home(self):
        user = pwd.getpwuid(os.getuid())
        self.assertEqual(privacy.target_home(euid=0, environ={"SUDO_USER": user.pw_name}), Path(user.pw_dir))

    def test_check_without_root_reports_unknown_and_exits_one(self):
        targets = self.targets()
        code, payload = self.run_main(runner=FakeRunner({targets[0]: 42}))
        self.assertEqual(code, 1)
        self.assertFalse(payload["match"])
        self.assertEqual({row["configured"] for row in payload["targets"]}, {"unknown"})
        self.assertEqual(payload["targets"][0]["indexed_items"], 42)
        self.assertFalse(self.plist.exists())

    def test_zero_targets_is_not_success(self):
        self.write_profile(["absent"])
        self.write_plist({"Exclusions": []})
        code, payload = self.run_main(is_root=True)
        self.assertEqual(code, 1)
        self.assertFalse(payload["match"])

    def test_apply_needs_root(self):
        with self.assertRaises(privacy.PrivacyError):
            privacy.reconcile(self.targets(), self.plist, apply=True, runner=FakeRunner(), is_root=False)

    def test_apply_refuses_missing_plist(self):
        runner = FakeRunner()
        with self.assertRaises(privacy.PrivacyError):
            self.apply(runner)
        self.assertFalse(self.plist.exists())
        self.assertEqual(runner.restarts(), [])

    def test_apply_preserves_keys_format_and_mode_and_is_idempotent(self):
        for fmt, prefix in ((plistlib.FMT_BINARY, b"bplist"), (plistlib.FMT_XML, b"<?xml")):
            with self.subTest(fmt=fmt):
                self.write_plist({"Exclusions": ["/Volumes/Other"], "Stores": {"x": 1}}, fmt=fmt, mode=0o640)
                runner = FakeRunner()
                first = self.apply(runner)
                self.assertTrue(first["match"])
                self.assertEqual(len(first["written"]), 3)
                self.assertEqual(len(runner.restarts()), 1)
                stored = plistlib.loads(self.plist.read_bytes())
                self.assertEqual(stored["Stores"], {"x": 1})
                self.assertEqual(stored["Exclusions"][0], "/Volumes/Other")
                self.assertTrue(set(self.targets()) <= set(stored["Exclusions"]))
                self.assertTrue(self.plist.read_bytes().startswith(prefix))
                self.assertEqual(os.stat(self.plist).st_mode & 0o7777, 0o640)
                second = self.apply(runner)
                self.assertEqual(second["written"], [])
                self.assertEqual(len(runner.restarts()), 1)
                self.assertEqual(plistlib.loads(self.plist.read_bytes())["Exclusions"], stored["Exclusions"])
                self.assertEqual([p.name for p in self.base.iterdir() if p.name.startswith(".Volume")], [])

    def test_restart_that_reverts_the_file_fails(self):
        original = {"Exclusions": [], "Stores": {"x": 1}}
        self.write_plist(original)
        runner = FakeRunner(on_restart=lambda: self.write_plist(original))
        with self.assertRaises(privacy.PrivacyError):
            self.apply(runner)

    def test_restart_failure_is_reported(self):
        self.write_plist({"Exclusions": []})
        with self.assertRaises(privacy.PrivacyError):
            self.apply(FakeRunner(restart_code=2))

    def test_restart_uses_sigkill_not_launchctl(self):
        self.write_plist({"Exclusions": []})
        runner = FakeRunner()
        self.apply(runner)
        self.assertEqual(runner.restarts(), [["/usr/bin/pkill", "-KILL", "-x", "mds"]])
        self.assertFalse(any(call[0] == "/bin/launchctl" for call in runner.calls))

    def test_no_running_mds_is_fine_but_no_respawn_fails(self):
        self.write_plist({"Exclusions": []})
        self.assertTrue(self.apply(FakeRunner(restart_code=1))["match"])
        self.write_plist({"Exclusions": []})
        with self.assertRaises(privacy.PrivacyError):
            self.apply(FakeRunner(never_respawn=True))

    def test_concurrent_change_aborts_before_replace(self):
        self.write_plist({"Exclusions": [], "Stores": {}})
        config, fmt, signature = privacy.read_config(self.plist)
        self.write_plist({"Exclusions": [], "Stores": {"new": 1}, "Extra": True})
        with self.assertRaises(privacy.PrivacyError):
            privacy.write_config(self.plist, dict(config, Exclusions=["/x"]), fmt, signature)
        self.assertIn("Extra", plistlib.loads(self.plist.read_bytes()))

    def test_unexpected_exclusions_shape_fails_closed(self):
        self.write_plist({"Exclusions": "nope"})
        code, payload = self.run_main("--apply", is_root=True)
        self.assertEqual(code, 2)
        self.assertIn("error", payload)
        self.assertEqual(plistlib.loads(self.plist.read_bytes()), {"Exclusions": "nope"})


if __name__ == "__main__":
    unittest.main()

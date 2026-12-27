#!/usr/bin/env python3
"""Exercise the isolated installer, with a synthetic CLI and no credentials."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.exes = self.home / ".local/bin"
        self.exes.mkdir(parents=True)
        self.omp = self.exes / "omp"
        self.omp.write_text("""#!/bin/sh
case "$*" in
  --version) echo "19.8.14" ;;
  "config list --json") cat "$HOME/merged.json" ;;
  "completions zsh") echo "#compdef omp" ;;
  *) echo "$OMP_PROFILE" ;;
esac
""")
        self.omp.chmod(0o700)
        self.own = self.home / ".omp/agent"
        self.other = self.home / ".omp/profiles/ultra2/agent"
        self.own.mkdir(mode=0o700, parents=True)
        self.conf = self.own / "config.yml"
        self.config = ("# keep this comment\nupdate:\n  auto: true\ncomposer:\n  shape: band\n"
                       "modelRoles:\n  default: chosen/model\nextra: retain-me\n")
        self.conf.write_text(self.config)
        self.conf.chmod(0o600)
        self.env = dict(HOME=str(self.home), PATH=str(self.exes)+":"+os.environ["PATH"],
                        LANG="en_US.UTF-8", PYTHONDONTWRITEBYTECODE="1")

    def cli(self, *args, good=True):
        result = subprocess.run(args, cwd=self.home, env=self.env, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode == 0, good, result.stderr)
        self.assertNotIn("retain-me", result.stdout + result.stderr)
        return result.stdout

    def setup(self, *args, **kwargs):
        return self.cli("/bin/bash", ROOT / "install.sh", "--omp", *args, **kwargs)

    def test_profiles_only_no_auth_and_idempotent(self):
        source = self.home / ".codex/skills/operations-worktree"
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text("---\nname: operations-worktree\n---\n")
        preview = self.setup("plan")
        self.assertEqual(self.conf.read_text(), self.config)
        self.assertFalse(self.other.exists())
        self.setup("apply", "--expect", preview.split("plan=")[1].strip())
        self.assertIn("changes=0\n", self.setup("plan"))
        self.assertIn("chosen/model", self.conf.read_text())
        self.assertIn("# keep this comment", self.conf.read_text())
        self.assertIn("auto: true", self.conf.read_text())
        self.assertIn("extra: retain-me", self.conf.read_text())
        self.assertNotIn("chosen/model", (self.other / "config.yml").read_text())
        self.assertIn("google-ai-ultra/", (self.other / "config.yml").read_text())
        for agent in (self.own, self.other):
            self.assertFalse((agent / "agent.db").exists())
            self.assertTrue((agent / "extensions/tt.ts").is_file())
            guidance = (agent / "AGENTS.md").read_text()
            self.assertIn("`/session pin`", guidance)
            self.assertNotIn("requires a deliberate profile switch", guidance)
            self.assertEqual((agent / "config.yml").stat().st_mode & 0o777, 0o600)
        self.assertTrue((self.home / ".local/share/omp-dotfiles/skills" / source.name).samefile(source))
        self.assertFalse((self.home / ".tmux.conf").exists())
        self.assertFalse((self.home / ".codex/AGENTS.override.md").exists())
        self.assertFalse((self.home / ".config/tokscale").exists())
        self.env.update(OMP_PROFILE="wrong", PI_PROFILE="wrong")
        for name, expected in (("omp1", "default"), ("omp2", "ultra2")):
            self.assertEqual(self.cli(self.exes / name).strip(), expected)
            for arg in ("--profile=other", "--config=local", "--yolo", "--auto-approve",
                        "--plan-yolo", "--approval-mode", "--api-key"):
                self.cli(self.exes / name, arg, good=False)
        report = self.cli(ROOT / "bin/dotfiles-audit", "--agent", "omp")
        self.assertIn("omp.ultra2.approval=ready", report)
        self.assertIn("omp.tokscale.filter=disabled", report)
        self.assertIn("omp.ultra2.login=missing", report)
        self.assertEqual(report, self.cli(self.exes / "omp-audit"))
        self.cli(self.exes / "omp-audit", "apply", good=False)
        (self.other / "AGENTS.md").write_text("unexpected")
        changed = self.cli(self.exes / "omp-audit", good=False)
        self.assertIn("omp.ultra2.AGENTS.md=drift", changed)

    def test_merged_project_grants_are_checked(self):
        self.setup("apply")
        (self.home / ".omp/settings.json").write_text("{}")
        grants = {"mcp__codebase_memory_mcp_index_repository": "deny"}
        rules = []
        settings = {"tools.approval": {"value": grants}, "bash.patterns": {"value": rules},
                    "tools.approvalMode": {"value": "always-ask-cached"}}
        def launch(good):
            (self.home / "merged.json").write_text(json.dumps(settings))
            self.cli(self.exes / "omp2", good=good)
        launch(True)
        grants["bash"] = "allow"
        launch(False)
        grants["bash"] = "prompt"
        rules.append({"approval": "allow", "match": "*"})
        launch(False)
        rules[0]["approval"] = "deny"
        launch(True)
        self.cli(self.exes / "omp2", "--cwd=other", good=False)

    def test_conflicting_policy_malformed_or_duplicate_yaml_no_partial_apply(self):
        for bad in ("tools: [\n", "tools:\n  approvalMode: yolo\n", "a: true\na: false\n",
                    "mcp:\n  enableProjectConfig: true\n", "x: &a 2\ny: *a\n"):
            with self.subTest(bad=bad):
                self.conf.write_text(bad)
                self.setup("apply", good=False)
                self.assertEqual(self.conf.read_text(), bad)
                self.assertFalse(self.other.exists())
                self.assertEqual(list(self.exes.iterdir()), [self.omp])

    def test_refuse_overwrites_symlinks_and_stale_plan(self):
        self.setup("apply", "--expect", "stale", good=False)
        self.assertFalse(self.other.exists())
        (self.own / "extensions").symlink_to(self.exes)
        self.setup("apply", good=False)
        self.assertFalse((self.exes / "tt.ts").exists())
        (self.own / "extensions").unlink()
        self.setup("apply")
        (self.own / "AGENTS.md").write_text("preserve\n")
        self.setup("apply", good=False)
        self.assertEqual((self.own / "AGENTS.md").read_text(), "preserve\n")
        self.setup("binary", "--file", self.conf, good=False)
        self.assertTrue(self.omp.read_text().startswith("#!/bin/sh"))

    def test_private_overlay_must_remain_explicit(self):
        overlay = self.home / "extra.md"
        overlay.write_text("personal guard\n")
        self.setup("apply", "--overlay", overlay)
        self.assertIn("personal guard", (self.other / "AGENTS.md").read_text())
        self.setup("apply", good=False)
        self.assertIn("changes=0", self.setup("apply", "--overlay", overlay))


if __name__ == "__main__":
    unittest.main()

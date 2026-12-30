#!/usr/bin/env python3
"""Exercise the isolated installer, with a synthetic CLI and no credentials."""
import json
import os
from pathlib import Path
import shutil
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
  "completions zsh") echo "#compdef omp" ;;
  *) exit 1 ;;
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

    def install_skill(self, root, name):
        source = self.home / root / "skills" / name
        source.mkdir(parents=True)
        (source / "SKILL.md").write_text(f"---\nname: {name}\n---\n")
        return source

    def skill_settings(self):
        output = self.cli("ruby", "-ryaml", "-rjson", "-e",
                          'puts JSON.generate(YAML.safe_load(File.read(ARGV.first)).fetch("skills"))',
                          self.conf)
        return json.loads(output)

    def test_native_only_no_auth_and_idempotent(self):
        fallback = [self.install_skill(".codex", name)
                    for name in ("operations-worktree", "tune-flaky-tests")]
        preview = self.setup("plan")
        self.assertEqual(self.conf.read_text(), self.config)
        self.assertFalse(self.other.exists())
        self.setup("apply", "--expect", preview.split("plan=")[1].strip())
        self.assertIn("changes=0\n", self.setup("plan"))
        self.assertIn("chosen/model", self.conf.read_text())
        self.assertIn("# keep this comment", self.conf.read_text())
        self.assertIn("auto: true", self.conf.read_text())
        self.assertIn("extra: retain-me", self.conf.read_text())
        self.assertFalse(self.other.parent.exists())
        self.assertFalse((self.own / "agent.db").exists())
        self.assertTrue((self.own / "extensions/tt.ts").is_file())
        guidance = (self.own / "AGENTS.md").read_text()
        self.assertIn("`/session pin`", guidance)
        self.assertNotIn("requires a deliberate profile switch", guidance)
        self.assertEqual(self.conf.stat().st_mode & 0o777, 0o600)
        completion = self.home / ".oh-my-zsh/custom/completions/_omp"
        self.assertEqual(completion.read_text().strip(), "#compdef omp")
        for name in ("omp1", "omp2", "tt-omp"):
            self.assertFalse((self.exes / name).exists())
        for name in ("tt", "tt-codex-snapshot-writer"):
            self.assertFalse((self.home / ".local/lib/omp-dotfiles" / name).exists())
        discovered = self.home / ".local/share/omp-dotfiles/skills"
        settings = self.skill_settings()
        self.assertIn(str(discovered), settings["customDirectories"])
        self.assertEqual(settings["manualSkills"], ["**"])
        for source in fallback:
            self.assertIn(source.name, settings["includeSkills"])
            self.assertTrue((discovered / source.name).is_symlink(), source.name)
            self.assertTrue((discovered / source.name).samefile(source), source.name)
        self.assertFalse((self.home / ".tmux.conf").exists())
        self.assertFalse((self.home / ".codex/AGENTS.override.md").exists())
        self.assertFalse((self.home / ".config/tokscale").exists())
        report = self.cli(ROOT / "bin/dotfiles-audit", "--agent", "omp")
        for source in fallback:
            self.assertIn(f"omp.default.skill.{source.name}=ready", report.splitlines())
        self.assertIn("omp.default.approval=ready", report)
        self.assertIn("omp.default.approvalMode=always-ask-cached", report)
        self.assertIn("omp.tokscale.filter=disabled", report)
        self.assertIn("omp.default.login=missing", report)
        self.assertEqual(report, self.cli(self.exes / "omp-audit"))
        self.cli(self.exes / "omp-audit", "apply", good=False)
        self.assertIn("omp.tt.hook=ready", report)
        self.assertNotIn("ultra2", report)
        self.assertNotIn("tt.manual", report)
        before = self.conf.read_text()
        selected = settings["includeSkills"]
        custom = [name for name in selected if name != "tune-flaky-tests"]
        edited = before.replace(json.dumps(selected), json.dumps(custom))
        self.conf.write_text(edited)
        self.assertIn("omp.default.skill.tune-flaky-tests=excluded",
                      self.cli(self.exes / "omp-audit").splitlines())
        self.setup("apply", good=False)
        self.assertEqual(self.conf.read_text(), edited)
        self.conf.write_text(before)
        (self.own / "AGENTS.md").write_text("unexpected")
        changed = self.cli(self.exes / "omp-audit", good=False)
        self.assertIn("omp.default.AGENTS.md=drift", changed)

    def provision_tt(self):
        shared = self.home / "bin"
        shared.mkdir()
        for name in ("tt", "tt-omp-session", "tt-codex-snapshot-writer"):
            shutil.copy2(ROOT / "bin" / name, shared / name)
        self.env["PATH"] = str(shared) + os.pathsep + self.env["PATH"]
        return shared / "tt-omp-session"

    def test_existing_bridge_consolidates_without_touching_login_or_history(self):
        self.setup("apply")
        bridge = self.home / ".local/lib/omp-dotfiles/tt-omp-session"
        self.assertFalse(bridge.is_symlink())
        shared = self.provision_tt()
        old = self.other / "sessions/existing.jsonl"
        old.parent.mkdir(parents=True)
        saved = [self.own / "agent.db", self.other / "agent.db", old, self.other / "config.yml"]
        for item in saved:
            item.write_text("retain-me")
        preview = self.setup("plan")
        self.assertFalse(bridge.is_symlink())
        self.setup("apply", "--expect", preview.split("plan=")[1].strip())
        self.assertTrue(bridge.is_symlink())
        self.assertTrue(shared.samefile(bridge))
        self.assertIn("omp.tt=ready", self.cli(self.exes / "omp-audit"))
        self.assertIn("changes=0", self.setup("plan"))
        for item in saved:
            self.assertEqual(item.read_text(), "retain-me")
        shared.write_text("different")
        self.assertIn("omp.tt.hook=drift", self.cli(self.exes / "omp-audit", good=False))
        self.setup("apply", good=False)

    def test_shared_hook_fresh_install_and_unmanaged_bridge_refusal(self):
        shared = self.provision_tt()
        skill = self.install_skill(".agents", "tune-flaky-tests")
        self.install_skill(".codex", skill.name)
        self.setup("apply")
        fallback = self.home / ".local/share/omp-dotfiles/skills" / skill.name
        self.assertFalse(os.path.lexists(fallback), fallback)
        self.assertTrue(self.skill_settings()["enableAgentsUser"])
        self.assertIn(f"omp.default.skill.{skill.name}=ready", self.cli(self.exes / "omp-audit").splitlines())
        bridge = self.home / ".local/lib/omp-dotfiles/tt-omp-session"
        self.assertTrue(bridge.is_symlink())
        self.assertTrue(shared.samefile(bridge))
        self.assertFalse(bridge.with_name("agent-attn-set").exists())
        bridge.unlink()
        bridge.symlink_to(self.omp)
        self.setup("apply", good=False)
        self.assertTrue(bridge.samefile(self.omp))
        bridge.unlink()
        bridge.write_text("edited")
        self.setup("apply", good=False)
        self.assertEqual(bridge.read_text(), "edited")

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
        previous = self.home / "previous"
        (previous / "bin").mkdir(parents=True)
        shutil.copy2(ROOT / "bin/omp-setup", previous / "bin/omp-setup")
        for rel in (".codex", "bin/tt-omp-session", "bin/agent-attn-set"):
            (previous / rel).symlink_to(ROOT / rel)
        shutil.copytree(ROOT / "omp", previous / "omp")
        defaults = previous / "omp/defaults.json"
        prior = json.loads(defaults.read_text())
        prior["skills"]["includeSkills"].remove("tune-flaky-tests")
        defaults.write_text(json.dumps(prior))
        self.cli(previous / "bin/omp-setup", "apply", "--overlay", overlay)
        old = self.conf.read_text()
        self.assertNotIn("tune-flaky-tests", self.skill_settings()["includeSkills"])
        self.setup("apply", good=False)
        self.assertEqual(self.conf.read_text(), old)
        plan = self.setup("plan", "--overlay", overlay)
        self.assertEqual(self.conf.read_text(), old)
        self.setup("apply", "--overlay", overlay, "--expect", plan.split("plan=")[1].strip())
        self.assertIn("tune-flaky-tests", self.skill_settings()["includeSkills"])
        self.assertIn("# keep this comment", self.conf.read_text())
        self.assertIn("personal guard", (self.own / "AGENTS.md").read_text())
        self.setup("apply", good=False)
        self.assertIn("changes=0", self.setup("apply", "--overlay", overlay))


if __name__ == "__main__":
    unittest.main()

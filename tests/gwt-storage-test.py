#!/usr/bin/env python3
"""Real Git boundaries for owner routing, snapshot storage and APFS sharing."""
import json
import os
import runpy
from pathlib import Path
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / "bin/gwt-storage"


class StorageTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "GIT_CONFIG_GLOBAL": os.devnull,
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                    "XDG_CONFIG_HOME": str(self.home / ".config"), "XDG_STATE_HOME": str(self.home / ".local/state"), "GWT_OWNER_ID": "fixture",
                    "DOTFILES_WORKTREES_ROOT": str(self.home / ".codex/worktrees"), "TMUX": ""}
        self.env["DOTFILES_GWT_AGENT_COW"] = "1"
        self.env.pop("DOTFILES_GWT_LOADED", None)
        self.env.pop("DOTFILES_GIT_SPARSE_ROOT", None)
        self.repo = self.root / "source"
        self.repo.mkdir()
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.name", "Fixture")
        self.git(self.repo, "config", "user.email", "fixture@example.invalid")
        self.git(self.repo, "remote", "add", "origin", "https://github.com/example/project.git")
        (self.repo / "file").write_text("old\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "old")
        (self.repo / "file").write_text("current\n")
        (self.repo / "executable").write_text("#!/bin/sh\nexit 0\n")
        (self.repo / "executable").chmod(0o755)
        (self.repo / "link").symlink_to("file")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "current")

    def run_command(self, args, cwd=None, ok=True):
        result = subprocess.run(args, cwd=cwd or (self.repo if self.repo.exists() else self.root), env=self.env, text=True, capture_output=True)
        if ok:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def git(self, repo, *args, ok=True):
        return self.run_command(["git", "-C", str(repo), *args], ok=ok).stdout.strip()

    def helper(self, *args, ok=True):
        return self.run_command([sys.executable, str(HELPER), *map(str, args)], ok=ok)

    def gwt(self, *args, cwd=None, ok=True):
        return self.run_command(["zsh", "-f", "-c", 'source "$1"; shift; gwt "$@"', "fixture",
                                 str(getattr(self, "gwt_source", ROOT / "functions/gwt/gwt.zsh")), *map(str, args)], cwd=cwd, ok=ok)

    def configure(self, owners=None, protected=None):
        path = self.home / ".config/gwt/storage.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"version": 1, "owners": owners or {}, "protected": protected or []}))

    def other_owner(self):
        target = self.root / "preferred"
        self.git(self.repo, "clone", "-q", "--no-hardlinks", str(self.repo), str(target))
        self.git(target, "remote", "set-url", "origin", "git@github.com:example/project.git")
        self.configure({"github.com/example/project": str(target)})
        return target

    def pack_audit_probe(self):
        probe = self.root / "agentrinse"
        probe.write_text(
            '#!/bin/sh\n'
            'test "$GIT_OPTIONAL_LOCKS:$GIT_NO_LAZY_FETCH" = 0:1 || exit 65\n'
            'printf "%s\\n" "$@"\n'
            'exit "$PROBE_RESULT"\n'
        )
        probe.chmod(0o755)
        self.env.update(PATH=str(self.root) + os.pathsep + self.env["PATH"], PROBE_RESULT="0")

    def test_pack_audit_follows_actual_partial_store_from_linked_checkout(self):
        self.pack_audit_probe()
        linked = self.root / "linked checkout"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(linked))
        self.other_owner()
        self.git(self.repo, "config", "remote.origin.promisor", "true")
        before = self.git(self.repo, "worktree", "list", "--porcelain")
        nested = linked / "nested"
        nested.mkdir()
        args = ["git-inventory", "--repo", str(self.repo), "--pack-headers", "--promisor-index"]
        self.assertEqual(self.gwt("pack-audit", cwd=nested).stdout.splitlines(), args + ["auto", "--redact"])
        for width in (40, 64):
            name = "pack-" + "a" * width + ".pack"
            result = self.gwt("pack-audit", "--json", "--pack", name, cwd=linked)
            self.assertEqual(result.stdout.splitlines(), args + [name, "--redact", "--json"])
        self.assertEqual(self.git(self.repo, "worktree", "list", "--porcelain"), before)

    def test_pack_audit_refuses_redirects_and_propagates_failure(self):
        self.pack_audit_probe()
        for args in (["--pack", ""], ["--pack", "../pack-" + "a" * 40 + ".pack"],
                     ["--apply"], ["--repo", str(self.repo)]):
            self.assertEqual(self.gwt("pack-audit", *args, ok=False).stdout, "")
        self.env["PROBE_RESULT"] = "23"
        self.assertEqual(self.gwt("pack-audit", ok=False).returncode, 23)
        self.env["GIT_OBJECT_DIRECTORY"] = str(self.root)
        result = self.gwt("pack-audit", ok=False)
        self.assertIn("repository-routing", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_pack_audit_hint_does_not_admit_partial_owners(self):
        self.git(self.repo, "config", "remote.other.promisor", "true")
        result = self.gwt("owner", ok=False)
        self.assertIn("gwt pack-audit", result.stderr)

    def test_pack_audit_refuses_indirect_or_unregistered_checkout(self):
        self.pack_audit_probe()
        alias = self.root / "alias"
        alias.mkdir()
        marker = alias / ".git"
        marker.symlink_to(self.repo / ".git")
        self.assertEqual(self.gwt("pack-audit", cwd=alias, ok=False).stdout, "")
        marker.unlink()
        linked = self.root / "linked"
        self.git(self.repo, "worktree", "add", "-q", "--detach", str(linked))
        marker.write_bytes((linked / ".git").read_bytes())
        self.assertEqual(self.gwt("pack-audit", cwd=alias, ok=False).stdout, "")
        self.git(self.repo, "config", "core.worktree", str(alias))
        self.assertEqual(self.gwt("pack-audit", cwd=self.repo, ok=False).stdout, "")
        self.assertEqual(self.gwt("pack-audit", cwd=linked, ok=False).stdout, "")

    def test_routes_only_new_work(self):
        self.gwt("new", "existing", "HEAD", "--full")
        old = self.home / ".codex/worktrees/example-project/existing"
        target = self.other_owner()
        self.gwt("new", "existing", "HEAD", "--full")
        self.assertEqual(self.git(old, "rev-parse", "--git-common-dir"), str(self.repo / ".git"))
        self.gwt("new", "fresh", "HEAD", "--full")
        fresh = old.with_name("fresh")
        self.assertEqual(self.git(fresh, "rev-parse", "--git-common-dir"), str(target / ".git"))

    def disk_admission_fixture(self, available):
        source = self.root / "revision"
        for name in ("functions/gwt/gwt.zsh", "bin/gwt-storage",
                     "bin/agent-worktree-ops/worktree-storage-guard"):
            destination = source / name
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, destination)
        self.gwt_source = source / "functions/gwt/gwt.zsh"
        self.runtime_calls = self.root / "runtime-calls.json"
        self.runtime_control = self.root / "runtime-control.json"
        self.runtime_control.write_text(json.dumps({"available": available}))
        self.runtime = source / "bin/task-runtime"
        # Exercise the real admit parser and threshold with only capacity injected.
        self.runtime.write_text(
            "#!/usr/bin/env python3\nimport json, pathlib, runpy, sys\n"
            f"calls_path = pathlib.Path({str(self.runtime_calls)!r})\n"
            f"control = json.loads(pathlib.Path({str(self.runtime_control)!r}).read_text())\n"
            "calls = json.loads(calls_path.read_text()) if calls_path.exists() else []\n"
            "calls.append(sys.argv[1:])\ncalls_path.write_text(json.dumps(calls))\n"
            "if 'failure' in control:\n"
            "    print('fixture admission error', file=sys.stderr)\n"
            "    raise SystemExit(control['failure'])\n"
            f"runtime = runpy.run_path({str(ROOT / 'bin/task-runtime')!r})\n"
            "capacity = control['available'][min(len(calls) - 1, len(control['available']) - 1)]\n"
            "runtime['admit'].__globals__['available_bytes'] = lambda path: capacity\n"
            "raise SystemExit(runtime['main']())\n"
        )
        self.runtime.chmod(0o755)
        finish = source / "bin/agent-worktree-ops/agent-worktree-finish"
        finish.write_text(
            "#!/usr/bin/env python3\nimport pathlib, sys\n"
            f"with pathlib.Path({str(self.root / 'lifecycle-calls')!r}).open('a') as calls:\n"
            "    calls.write(sys.argv[1] + '\\n')\nraise SystemExit(99)\n"
        )
        finish.chmod(0o755)
        config = self.home / ".config/gwt/storage.json"
        if not config.exists():
            self.configure()
        policy = json.loads(config.read_text())
        policy["requireDiskAdmission"] = True
        config.write_text(json.dumps(policy))
        self.env.update(DOTFILES_GWT_COW="0", WORKTREE_STORAGE_GUARD_TESTING="1",
                        WORKTREE_STORAGE_CONFIG=str(self.root / "external-storage.json"))
        for name in ("AGENT_DISK_RESERVE_GIB", "AGENT_PLANNED_WRITE_BYTES", "DOTFILES_GWT_FINISH_STATE"):
            self.env.pop(name, None)

    def admission_calls(self):
        return json.loads(self.runtime_calls.read_text()) if self.runtime_calls.exists() else []

    def git_metadata(self, repo):
        return {str(path.relative_to(repo)): path.read_bytes()
                for path in (repo / ".git").rglob("*") if path.is_file()}

    def test_disk_admission_refuses_all_creation_modes_before_metadata(self):
        self.disk_admission_fixture([8 * 1024**3 - 1])
        self.git(self.repo, "branch", "blocked-6")
        before = self.git_metadata(self.repo)
        for number, (verb, options, sharing) in enumerate((
            ("new", ["--full"], "0"), ("add", ["--full"], "0"),
            ("new", ["--profile", "small"], "0"), ("new", ["--full"], "all"),
            ("new", ["--cow-from", str(self.repo)], "0"),
            ("new", ["--finish-managed"], "0"),
            ("new", ["--full"], "0"),  # Existing branch, absent checkout.
        )):
            with self.subTest(verb=verb, options=options, sharing=sharing):
                self.env["DOTFILES_GWT_COW"] = sharing
                result = self.gwt(verb, f"blocked-{number}", "HEAD", *options, ok=False)
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertIn('"status":"persistence-degraded"', result.stdout)
                self.assertEqual(self.git_metadata(self.repo), before)
                self.assertFalse((self.home / ".codex/worktrees").exists())
                self.assertFalse((self.root / "lifecycle-calls").exists())

    def test_disk_admission_checks_selected_owner_and_preserves_routed_status(self):
        owner = self.other_owner()
        self.disk_admission_fixture([8 * 1024**3, 0])
        before = [self.git_metadata(repo) for repo in (self.repo, owner)]
        result = self.gwt("add", "blocked", "HEAD", "--full", ok=False)
        self.assertEqual(result.returncode, 75, result.stderr)
        destination = self.home / ".codex/worktrees/example-project/blocked"
        self.assertEqual(self.admission_calls(), [
            ["admit", "--path", str(destination)], ["admit", "--path", str(owner / ".git")]])
        self.assertEqual([self.git_metadata(repo) for repo in (self.repo, owner)], before)
        self.assertFalse(destination.parent.exists())

    def test_disk_admission_equal_threshold_preserves_runtime_defaults_and_settings(self):
        self.disk_admission_fixture([8 * 1024**3])
        for branch, reserve, planned in (("defaults", 8 * 1024**3, 0), ("configured", 1024**3, 37)):
            with self.subTest(branch=branch):
                if branch == "configured":
                    self.env.update(AGENT_DISK_RESERVE_GIB="1", AGENT_PLANNED_WRITE_BYTES="37")
                    self.runtime_control.write_text(json.dumps({"available": [reserve + planned]}))
                result = self.gwt("new", branch, "HEAD", "--full")
                reports = [json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"available_bytes"')]
                target = self.home / ".codex/worktrees/example-project" / branch
                self.assertEqual([report["path"] for report in reports], [str(target), str(self.repo / ".git")] * 2)
                self.assertTrue(all(report["reserve_bytes"] == reserve and report["planned_bytes"] == planned
                                    and report["status"] == "admitted" for report in reports))
                self.assertEqual(self.git(target, "rev-parse", "HEAD"), self.git(self.repo, "rev-parse", "HEAD"))

    def test_disk_admission_checks_before_and_after_real_ref_refresh(self):
        self.disk_admission_fixture([8 * 1024**3, 8 * 1024**3, 0])
        remote = self.root / "remote.git"
        self.git(self.repo, "clone", "--bare", "--no-hardlinks", str(self.repo), str(remote))
        self.git(self.repo, "config", f"url.{remote}.insteadOf", "https://github.com/example/project.git")
        original = self.git(self.repo, "rev-parse", "HEAD")
        for index, capacities in enumerate(([0], [8 * 1024**3] * 2 + [0], [8 * 1024**3] * 3 + [0])):
            with self.subTest(refused_path=index):
                updated = self.git(remote, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                                   "commit-tree", "HEAD^{tree}", "-p", "HEAD", "-m", f"remote-{index}")
                self.git(remote, "update-ref", "refs/heads/main", updated)
                self.git(self.repo, "update-ref", "refs/remotes/origin/main", original)
                self.runtime_control.write_text(json.dumps({"available": capacities}))
                self.runtime_calls.unlink(missing_ok=True)
                before = self.git(self.repo, "worktree", "list", "--porcelain")
                result = self.gwt("new", f"refresh-{index}", "origin/main", "--full", ok=False)
                self.assertEqual(result.returncode, 75, result.stderr)
                self.assertEqual(self.git(self.repo, "rev-parse", "origin/main"), original if index == 0 else updated)
                self.assertEqual(self.git(self.repo, "worktree", "list", "--porcelain"), before)
                self.assertFalse(self.git(self.repo, "for-each-ref", "--format=%(refname)", f"refs/heads/refresh-{index}"))
                self.assertFalse((self.repo / ".git/FETCH_HEAD").exists())
                self.assertEqual(len(self.admission_calls()), len(capacities))

    def test_disk_admission_opt_out_does_not_require_runtime(self):
        self.disk_admission_fixture([0])
        self.runtime.unlink()
        config = self.home / ".config/gwt/storage.json"
        for index, policy in enumerate((None, {"version": 1, "owners": {}, "protected": []},
                                        {"version": 1, "owners": {}, "protected": [], "requireDiskAdmission": False})):
            with self.subTest(policy=policy):
                if policy is None:
                    config.unlink()
                else:
                    config.write_text(json.dumps(policy))
                self.gwt("new", f"optional-{index}", "HEAD", "--full")
        self.assertEqual(self.admission_calls(), [])

    def test_disk_admission_errors_fail_closed_without_path_fallback(self):
        self.disk_admission_fixture([0])
        fallback = self.root / "task-runtime"
        fallback.write_text('#!/bin/sh\necho wrong-runtime\nexit 0\n')
        fallback.chmod(0o755)
        self.env["PATH"] = str(self.root) + os.pathsep + self.env["PATH"]
        before = self.git_metadata(self.repo)
        self.runtime_control.write_text(json.dumps({"failure": 23}))
        result = self.gwt("new", "error", "HEAD", "--full", ok=False)
        self.assertEqual(result.returncode, 23)
        self.assertIn("fixture admission error", result.stderr)
        self.runtime.chmod(0o600)
        result = self.gwt("new", "inaccessible", "HEAD", "--full", ok=False)
        self.assertIn("task-runtime", result.stderr)
        self.assertNotIn("wrong-runtime", result.stdout)
        self.runtime.unlink()
        result = self.gwt("new", "missing", "HEAD", "--full", ok=False)
        self.assertIn("task-runtime", result.stderr)
        self.assertNotIn("wrong-runtime", result.stdout)
        self.assertEqual(self.git_metadata(self.repo), before)
        self.assertFalse((self.home / ".codex/worktrees").exists())

    def test_disk_admission_invalid_opt_in_keeps_existing_access_and_owner_inspection(self):
        self.disk_admission_fixture([8 * 1024**3])
        self.gwt("new", "existing", "HEAD", "--full")
        self.runtime_calls.unlink()
        config = self.home / ".config/gwt/storage.json"
        for invalid in ("true", 1, None, {}):
            with self.subTest(invalid=invalid):
                config.write_text(json.dumps({"version": 1, "owners": {}, "protected": [], "requireDiskAdmission": invalid}))
                for verb in ("new", "add", "cd"):
                    self.gwt(verb, "existing")
                self.gwt("owner")
                self.gwt("root")
                result = self.gwt("new", "invalid", "HEAD", "--full", ok=False)
                self.assertIn("requireDiskAdmission must be a boolean", result.stderr)
        self.assertEqual(self.admission_calls(), [])

        for command in ("finish-status", "resume", "recover-missing", "cancel", "release"):
            with self.subTest(command=command):
                target = self.home / ".codex/worktrees/example-project/existing"
                result = self.gwt(command, "--worktree", str(target), ok=False)
                self.assertEqual(result.returncode, 99, result.stderr)
                self.assertNotIn("requireDiskAdmission", result.stderr)
        self.assertEqual(self.admission_calls(), [])

    def test_disk_admission_does_not_replace_external_storage_guard(self):
        self.disk_admission_fixture([8 * 1024**3])
        Path(self.env["WORKTREE_STORAGE_CONFIG"]).write_text('{}')
        for required in (False, True):
            self.configure()
            config = self.home / ".config/gwt/storage.json"
            policy = json.loads(config.read_text())
            policy["requireDiskAdmission"] = required
            config.write_text(json.dumps(policy))
            result = self.gwt("new", "external-blocked", "HEAD", ok=False)
            self.assertIn("required config missing or invalid", result.stderr)
            self.assertEqual(self.admission_calls(), [])
            self.assertFalse((self.home / ".codex/worktrees").exists())

    def test_local_only_branch_does_not_move(self):
        self.other_owner()
        self.git(self.repo, "branch", "local-only")
        result = self.gwt("new", "local-only", "HEAD", "--full", ok=False)
        self.assertIn("absent in preferred owner", result.stderr)

    def test_preferred_only_branch_cannot_replace_requested_start(self):
        target = self.other_owner()
        requested = self.git(self.repo, "rev-parse", "HEAD")
        conflicting = self.git(target, "rev-parse", "HEAD~1")
        self.assertNotEqual(requested, conflicting)
        self.assertEqual(self.git(target, "rev-parse", requested + "^{commit}"), requested)
        self.git(target, "branch", "preferred-only", conflicting)
        self.git(self.repo, "config", "remote.origin.promisor", "true")
        self.git(self.repo, "config", "remote.origin.partialCloneFilter", "blob:none")
        before = {repo: self.git_metadata(repo) for repo in (self.repo, target)}

        result = self.gwt("new", "preferred-only", requested, "--full", ok=False)

        checkout = self.home / ".codex/worktrees/example-project/preferred-only"
        self.assertIn("existing branch", result.stderr)
        self.assertFalse(checkout.exists())
        self.assertEqual({repo: self.git_metadata(repo) for repo in before}, before)

    def test_local_only_start_does_not_fetch(self):
        self.other_owner()
        self.git(self.repo, "commit", "--allow-empty", "-qm", "local")
        self.gwt("new", "fresh", "HEAD", "--full", ok=False)

    def routed_fixture(self, existing=False, branch="routed"):
        target = self.other_owner()
        head = self.git(self.repo, "rev-parse", "HEAD")
        old = self.git(self.repo, "rev-parse", "HEAD~1")
        if existing:
            for repo in (self.repo, target):
                self.git(repo, "branch", branch, head)
        self.git(self.repo, "config", "remote.origin.promisor", "true")
        self.git(self.repo, "config", "remote.origin.partialCloneFilter", "blob:none")
        checkout = self.home / ".codex/worktrees/example-project" / branch
        self.env.update(FIXTURE_SOURCE=str(self.repo), FIXTURE_OWNER=str(target),
                        FIXTURE_CHECKOUT=str(checkout), FIXTURE_HEAD=head, FIXTURE_OLD=old,
                        FIXTURE_CALLS=str(self.root / "calls"))
        return target, checkout, head, old

    def gwt_hooks(self, body):
        self.gwt_source = self.root / "gwt-fixture.zsh"
        self.gwt_source.write_text(f"source {shlex.quote(str(ROOT / 'functions/gwt/gwt.zsh'))}\n" + body)

    def test_owner_without_branch_keeps_output_and_skips_branch_probes(self):
        target, _, _, _ = self.routed_fixture()
        self.assertEqual(self.helper("owner").stdout, str(target) + "\n\n")
        with mock.patch.dict(os.environ, self.env, clear=True):
            ns = runpy.run_path(str(HELPER))
            select = ns["selection"]
            with mock.patch.dict(select.__globals__, branch_tip=mock.Mock(side_effect=AssertionError("branch probe"))):
                self.assertEqual(select(SimpleNamespace(repo=str(self.repo), branch="", start=""))[:2], (target, ""))

    def test_tilde_owner_policy_from_partial_source_and_full_owner(self):
        full = self.other_owner()
        source = self.home / "src/project"
        source.parent.mkdir(parents=True)
        self.repo.rename(source)
        self.repo = source
        target = source.with_name("project-full")
        full.rename(target)
        for repo in (source, target):
            self.git(repo, "remote", "set-url", "origin", "https://github.com/example/project.git")
        self.git(source, "config", "remote.origin.promisor", "true")
        self.git(source, "config", "remote.origin.partialCloneFilter", "blob:none")
        self.configure({"github.com/example/project": "~/src/project-full"})
        policy = self.home / ".config/gwt/storage.json"
        original = policy.read_bytes()
        before = {repo: self.git_metadata(repo) for repo in (source, target)}
        for repo in (source, target):
            with self.subTest(source=repo.name):
                self.assertEqual(self.gwt("owner", cwd=repo).stdout, str(target) + "\n\n")
        self.assertEqual(policy.read_bytes(), original)
        self.assertEqual({repo: self.git_metadata(repo) for repo in before}, before)
        self.assertFalse((self.home / ".codex/worktrees").exists())

    def test_matching_branches_retain_tip_despite_different_start(self):
        target, checkout, head, old = self.routed_fixture(existing=True)
        self.gwt("new", "routed", old, "--full")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(checkout, "rev-parse", "--git-common-dir"), str(target / ".git"))

    def test_routed_empty_start_preserves_handoff_without_fetch(self):
        target, checkout, head, _ = self.routed_fixture()
        self.git(target, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        self.git(target, "update-ref", "-d", "refs/remotes/origin/main")
        for key in ("branch.main.remote", "branch.main.merge"):
            self.git(target, "config", "--unset", key)
        self.gwt("new", "routed", "--full")
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(checkout, "rev-parse", "--git-common-dir"), str(target / ".git"))

    def test_missing_or_malformed_route_never_falls_back_to_same_owner(self):
        target, checkout, head, _ = self.routed_fixture()
        for record in ("", "null", "{}", "not-json"):
            with self.subTest(record=record):
                self.env["FIXTURE_RECORD"] = record
                self.gwt_hooks('''
functions[_fixture_storage]=$functions[_gwt_storage]
_gwt_storage() {
    if [[ "$1" == route ]]; then
        _fixture_storage "$@" | head -n 2
        print -r -- "$FIXTURE_RECORD"
    else
        _fixture_storage "$@"
    fi
}
''')
                self.gwt("new", "routed", head, "--full", ok=False)
                self.assertFalse(checkout.exists())
                self.git(target, "show-ref", "--exists", "refs/heads/routed", ok=False)

    def test_same_owner_existing_branch_keeps_original_behavior(self):
        self.git(self.repo, "branch", "same-owner")
        self.gwt("new", "same-owner", "HEAD~1", "--full")
        checkout = self.home / ".codex/worktrees/example-project/same-owner"
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), self.git(self.repo, "rev-parse", "HEAD"))

    def test_divergent_owner_branches_refuse_without_changes(self):
        target, checkout, head, old = self.routed_fixture(existing=True)
        self.git(target, "update-ref", "refs/heads/routed", old)
        before = {repo: self.git_metadata(repo) for repo in (self.repo, target)}
        result = self.gwt("new", "routed", head, "--full", ok=False)
        self.assertIn("existing branch", result.stderr)
        self.assertFalse(checkout.exists())
        self.assertEqual({repo: self.git_metadata(repo) for repo in before}, before)

    def test_owner_branch_probe_failures_are_not_absence(self):
        target, checkout, head, _ = self.routed_fixture(existing=True)
        with mock.patch.dict(os.environ, self.env, clear=True):
            ns = runpy.run_path(str(HELPER))
            select = ns["selection"]
            real_run = subprocess.run
            for repo in (self.repo, target):
                for command, code in (("--exists", 1), ("--exists", 128), ("--verify", 128), ("--verify", 0)):
                    with self.subTest(repo=repo.name, command=command, code=code):
                        def fail_probe(argv, *args, **kwargs):
                            if argv[:3] == ["git", "-C", str(repo)] and "show-ref" in argv and command in argv:
                                return subprocess.CompletedProcess(argv, code, b"", b"fixture lookup failure")
                            return real_run(argv, *args, **kwargs)
                        with mock.patch.object(subprocess, "run", side_effect=fail_probe):
                            with self.assertRaises(ValueError):
                                select(SimpleNamespace(repo=str(self.repo), branch="routed", start=head))
        self.assertFalse(checkout.exists())

    def test_routed_handoff_refuses_appearing_or_changed_branch(self):
        target, checkout, head, old = self.routed_fixture()
        self.gwt_hooks('''
functions[_fixture_storage]=$functions[_gwt_storage]
_gwt_storage() {
    if [[ "$1" == route ]]; then
        local output
        output=$(_fixture_storage "$@") || return
        command git -C "$FIXTURE_OWNER" update-ref refs/heads/routed "$FIXTURE_OLD" || return
        print -r -- "$output"
    else
        _fixture_storage "$@"
    fi
}
''')
        for existing in (False, True):
            with self.subTest(existing=existing):
                if existing:
                    for repo in (self.repo, target):
                        self.git(repo, "update-ref", "refs/heads/routed", head)
                result = self.gwt("new", "routed", head, "--full", ok=False)
                self.assertIn("branch state changed", result.stderr)
                self.assertFalse(checkout.exists())
                self.assertEqual(self.git(target, "rev-parse", "refs/heads/routed"), old)

    def test_routed_handoff_never_reuses_appearing_registered_path(self):
        target, checkout, head, _ = self.routed_fixture(existing=True)
        self.gwt_hooks('''
functions[_fixture_storage]=$functions[_gwt_storage]
_gwt_storage() {
    if [[ "$1" == route ]]; then
        local output
        output=$(_fixture_storage "$@") || return
        command git -C "$FIXTURE_OWNER" worktree add "$FIXTURE_CHECKOUT" routed >/dev/null || return
        print -r -- "$output"
    else
        _fixture_storage "$@"
    fi
}
''')
        result = self.gwt("new", "routed", head, "--full", ok=False)
        self.assertIn("routed destination appeared", result.stderr)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(checkout, "rev-parse", "--git-common-dir"), str(target / ".git"))

    def test_routed_native_add_keeps_absent_branch_decision(self):
        target, checkout, head, old = self.routed_fixture()
        self.gwt_hooks('''
git() {
    if [[ "$1 $2" == 'worktree add' ]]; then
        print -r -- "$@" >> "$FIXTURE_CALLS"
        command git -C "$FIXTURE_OWNER" update-ref refs/heads/routed "$FIXTURE_OLD" || return
    fi
    command git "$@"
}
''')
        result = self.gwt("new", "routed", head, "--full", ok=False)
        self.assertIn("already exists", result.stderr)
        self.assertIn("-b routed", (self.root / "calls").read_text())
        self.assertEqual(self.git(target, "rev-parse", "refs/heads/routed"), old)
        self.assertFalse(checkout.exists())

    def test_routed_final_admission_rechecks_both_branch_tips(self):
        target, checkout, head, old = self.routed_fixture(existing=True)
        self.gwt_hooks('''
functions[_fixture_storage]=$functions[_gwt_storage]
_fixture_admits=0
_gwt_storage() {
    _fixture_storage "$@" || return
    if [[ "$1" == admit ]]; then
        (( ++_fixture_admits ))
        if (( _fixture_admits == 2 )); then
            command git -C "$FIXTURE_CHANGE" update-ref refs/heads/routed "$FIXTURE_OLD"
        fi
    fi
}
''')
        for changed in (self.repo, target):
            with self.subTest(changed=changed.name):
                for repo in (self.repo, target):
                    self.git(repo, "update-ref", "refs/heads/routed", head)
                self.env["FIXTURE_CHANGE"] = str(changed)
                result = self.gwt("new", "routed", head, "--full", ok=False)
                self.assertIn("branch state changed", result.stderr)
                self.assertEqual(self.git(changed, "rev-parse", "refs/heads/routed"), old)
                self.assertFalse(checkout.exists())

    def test_existing_foreign_registration_is_not_routed_or_adopted(self):
        target, checkout, head, _ = self.routed_fixture(existing=True)
        self.git(target, "worktree", "add", str(checkout), "routed")
        before = {repo: self.git_metadata(repo) for repo in (self.repo, target)}
        result = self.gwt("new", "routed", head, "--full", ok=False)
        self.assertIn("not registered to this repository", result.stderr)
        self.assertTrue(checkout.is_dir())
        self.assertEqual({repo: self.git_metadata(repo) for repo in before}, before)

    def routed_drift(self, phase):
        target, checkout, head, old = self.routed_fixture()
        self.gwt_hooks('''
_gwt_finish_tool() {
    print -r -- "$1" >> "$FIXTURE_CALLS"
    [[ "$1" != creation-token ]] || print 11111111-1111-4111-8111-111111111111
}
functions[_fixture_bootstrap]=$functions[_gwt_bootstrap_worktree]
_gwt_bootstrap_worktree() {
    print bootstrap >> "$FIXTURE_CALLS"
    _fixture_bootstrap "$@" || return
    [[ "$FIXTURE_DRIFT" != setup ]] || command git -C "$FIXTURE_OWNER" update-ref refs/heads/routed "$FIXTURE_OLD"
}
git() {
    command git "$@" || return
    if [[ "$1 $2" == 'worktree add' && "$FIXTURE_DRIFT" == add ]]; then
        command git -C "$FIXTURE_OWNER" update-ref refs/heads/routed "$FIXTURE_OLD"
    elif [[ "$1" == -C && "$2" == "$FIXTURE_CHECKOUT" && "$3 $4" == 'checkout -f' && "$FIXTURE_DRIFT" == checkout ]]; then
        command git -C "$FIXTURE_OWNER" update-ref refs/heads/routed "$FIXTURE_OLD"
    fi
}
''')
        self.env["FIXTURE_DRIFT"] = phase
        profile = ["--full"]
        if phase == "checkout":
            profiles = self.root / "profiles/example-project"
            profiles.mkdir(parents=True)
            (profiles / "selected.patterns").write_text("/*\n!/*/\n")
            self.env["DOTFILES_GIT_SPARSE_ROOT"] = str(profiles.parent)
            profile = ["--profile", "selected"]
        result = self.gwt("new", "routed", head, *profile, "--finish-managed", ok=False)
        self.assertIn("branch state changed", result.stderr)
        self.assertIn("preserved worktree", result.stderr)
        calls = ["creation-check", "creation-token"] + (["bootstrap"] if phase == "setup" else [])
        self.assertEqual((self.root / "calls").read_text().splitlines(), calls)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), old)
        self.assertIn("locked gwt-finish.v2:", self.git(target, "worktree", "list", "--porcelain"))

    def test_routed_post_add_drift_blocks_setup_and_enrollment(self):
        self.routed_drift("add")

    def test_routed_setup_drift_blocks_enrollment(self):
        self.routed_drift("setup")

    def test_routed_sparse_checkout_drift_blocks_bootstrap_and_enrollment(self):
        self.routed_drift("checkout")

    def test_routed_managed_success_verifies_before_setup_and_enrollment(self):
        target, checkout, head, _ = self.routed_fixture()
        self.gwt_hooks('''
_gwt_finish_tool() {
    print -r -- "$1" >> "$FIXTURE_CALLS"
    [[ "$1" != creation-token ]] || print 11111111-1111-4111-8111-111111111111
}
functions[_fixture_verify]=$functions[_gwt_verify_routed_worktree]
_gwt_verify_routed_worktree() { _fixture_verify "$@" && print verify >> "$FIXTURE_CALLS"; }
functions[_fixture_bootstrap]=$functions[_gwt_bootstrap_worktree]
_gwt_bootstrap_worktree() { _fixture_bootstrap "$@" && print bootstrap >> "$FIXTURE_CALLS"; }
''')
        self.gwt("new", "routed", head, "--full", "--finish-managed")
        self.assertEqual((self.root / "calls").read_text().splitlines(),
                         ["creation-check", "creation-token", "verify", "verify", "bootstrap", "verify", "enroll"])
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.assertEqual(self.git(checkout, "rev-parse", "--git-common-dir"), str(target / ".git"))

    def test_routed_branch_named_detached_requires_symbolic_head(self):
        _, checkout, head, _ = self.routed_fixture(branch="detached")
        self.gwt_hooks('''
git() {
    command git "$@" || return
    if [[ "$1 $2" == 'worktree add' ]]; then
        command git -C "$FIXTURE_CHECKOUT" checkout --detach --quiet HEAD
    fi
}
_gwt_bootstrap_worktree() { print bootstrap >> "$FIXTURE_CALLS"; }
''')
        result = self.gwt("new", "detached", head, "--full", ok=False)
        self.assertIn("preserved worktree", result.stderr)
        self.assertEqual(self.git(checkout, "rev-parse", "HEAD"), head)
        self.git(checkout, "symbolic-ref", "--quiet", "HEAD", ok=False)
        self.assertFalse((self.root / "calls").exists())

    def test_routed_changed_common_directory_blocks_setup(self):
        target, checkout, head, _ = self.routed_fixture()
        foreign = self.root / "foreign"
        self.git(self.repo, "worktree", "add", "--detach", str(foreign), head)
        self.env["FIXTURE_FOREIGN"] = str(foreign)
        self.gwt_hooks('''
git() {
    command git "$@" || return
    if [[ "$1 $2" == 'worktree add' ]]; then
        command cp "$FIXTURE_FOREIGN/.git" "$FIXTURE_CHECKOUT/.git"
    fi
}
_gwt_bootstrap_worktree() { print bootstrap >> "$FIXTURE_CALLS"; }
''')
        result = self.gwt("new", "routed", head, "--full", ok=False)
        self.assertIn("preserved worktree", result.stderr)
        self.assertFalse((self.root / "calls").exists())
        self.assertIn(str(checkout), self.git(target, "worktree", "list", "--porcelain"))
        self.assertEqual((checkout / ".git").read_bytes(), (foreign / ".git").read_bytes())

    def prepare_dependencies(self):
        (self.repo / "package.json").write_text('{"packageManager":"pnpm@10.12.1"}\n')
        (self.repo / "pnpm-lock.yaml").write_text("lockfileVersion: '9.0'\n")
        (self.repo / ".gitignore").write_text("node_modules/\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "dependency fixture")
        modules = self.repo / "node_modules"
        (modules / ".pnpm").mkdir(parents=True)
        (modules / ".modules.yaml").write_text("packageManager: pnpm@10.12.1\nnodeLinker: isolated\nvirtualStoreDir: .pnpm\n")
        (modules / ".pnpm/lock.yaml").write_bytes((self.repo / "pnpm-lock.yaml").read_bytes())
        return modules

    def prepare_pnpm12_dependencies(self, wanted, installed=None):
        modules = self.prepare_dependencies()
        (self.repo / "package.json").write_text('{"packageManager":"pnpm@12.3.4"}\n')
        (self.repo / "pnpm-lock.yaml").write_bytes(wanted)
        (modules / ".modules.yaml").write_text(
            "packageManager: pnpm@12.3.4\nnodeLinker: isolated\nvirtualStoreDir: .pnpm\n"
        )
        (modules / ".pnpm/lock.yaml").write_bytes(installed if installed is not None else wanted)
        return modules

    def test_dependency_receipt_gates_new_sharing_and_input_drift(self):
        modules = self.prepare_dependencies()
        self.gwt("new", "unknown-deps", "HEAD", "--full")
        worktrees = self.home / ".codex/worktrees/example-project"
        self.assertFalse((worktrees / "unknown-deps/node_modules").exists())
        self.helper("dependencies", "record", "--source", self.repo, ok=False)
        self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install")
        self.gwt("new", "compatible", "HEAD", "--full")
        target = worktrees / "compatible"
        self.assertEqual((target / "node_modules").resolve(), modules)
        (target / "package.json").write_text('{"packageManager":"pnpm@10.12.1","engines":{"node":">=24"}}')
        self.gwt("new", "compatible", "HEAD", "--full", ok=False)
        self.assertEqual((target / "node_modules").resolve(), modules)
        (modules / ".modules.yaml").write_text("packageManager: pnpm@9.0.0\n")
        self.helper("dependencies", "check", "--source", self.repo, "--target", target, ok=False)

    def test_dependency_receipt_accepts_pnpm12_environment_document(self):
        dependency_lock = b"lockfileVersion: '9.0'\nsettings:\n  autoInstallPeers: true\n"
        self.prepare_pnpm12_dependencies(
            b"---\npackageManager: pnpm@12.3.4\n---\n" + dependency_lock,
            dependency_lock,
        )

        self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install")

    def test_dependency_lock_normalizes_bom_crlf_and_ignores_indented_markers(self):
        dependency_lock = (
            b"lockfileVersion: '9.0'\r\n"
            b"notes: |\r\n"
            b"  ---\r\n"
            b"  ...\r\n"
        )
        self.prepare_pnpm12_dependencies(
            b"\xef\xbb\xbf---\r\npackageManager: pnpm@12.3.4\r\n---\r\n" + dependency_lock,
            b"\xef\xbb\xbf" + dependency_lock,
        )

        self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install")

    def test_dependency_lock_rejects_dependency_and_environment_drift(self):
        dependency_lock = b"lockfileVersion: '9.0'\nsettings:\n  autoInstallPeers: true\n"
        modules = self.prepare_pnpm12_dependencies(
            b"---\npackageManager: pnpm@12.3.4\nchannel: stable\n---\n" + dependency_lock,
            dependency_lock,
        )
        self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install")

        (modules / ".pnpm/lock.yaml").write_bytes(
            dependency_lock.replace(b"autoInstallPeers: true", b"autoInstallPeers: false")
        )
        result = self.helper(
            "dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False
        )
        self.assertIn("installed lockfile differs", result.stderr)

        (modules / ".pnpm/lock.yaml").write_bytes(dependency_lock.rstrip(b"\n"))
        result = self.helper(
            "dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False
        )
        self.assertIn("installed lockfile differs", result.stderr)

        (modules / ".pnpm/lock.yaml").write_bytes(dependency_lock)
        (self.repo / "pnpm-lock.yaml").write_bytes(
            b"---\npackageManager: pnpm@12.3.4\nchannel: next\n---\n" + dependency_lock
        )
        result = self.helper(
            "dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False
        )
        self.assertIn("existing receipt differs", result.stderr)

    def test_dependency_lock_strips_exactly_one_bom(self):
        dependency_lock = b"lockfileVersion: '9.0'\n"
        self.prepare_pnpm12_dependencies(
            b"\xef\xbb\xbf\xef\xbb\xbf---\npackageManager: pnpm@12.3.4\n---\n"
            + dependency_lock,
            dependency_lock,
        )

        result = self.helper(
            "dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False
        )
        self.assertIn("checkout lockfile has an invalid document envelope", result.stderr)

    def test_dependency_lock_rejects_invalid_wanted_document_envelopes(self):
        dependency_lock = b"lockfileVersion: '9.0'\n"
        modules = self.prepare_pnpm12_dependencies(dependency_lock, dependency_lock)
        invalid = {
            "missing separator": b"---\npackageManager: pnpm@12.3.4\n" + dependency_lock,
            "empty environment": b"---\n# comment only\n---\n" + dependency_lock,
            "empty dependency": b"---\npackageManager: pnpm@12.3.4\n---\n# comment only\n",
            "stray separator": dependency_lock + b"---\n",
            "decorated start": b"--- # environment\npackageManager: pnpm@12.3.4\n---\n" + dependency_lock,
            "decorated separator": b"---\npackageManager: pnpm@12.3.4\n--- # dependency\n" + dependency_lock,
            "end marker": dependency_lock + b"...\n",
            "bare carriage return": b"---\rpackageManager: pnpm@12.3.4\r---\r" + dependency_lock,
            "bare carriage return before separator": (
                b"---\npackageManager: pnpm@12.3.4\r---\n" + dependency_lock
            ),
            "third document": (
                b"---\npackageManager: pnpm@12.3.4\n---\n"
                + dependency_lock
                + b"---\nextra: document\n"
            ),
        }
        for name, wanted in invalid.items():
            with self.subTest(name=name):
                (self.repo / "pnpm-lock.yaml").write_bytes(wanted)
                (modules / ".pnpm/lock.yaml").write_bytes(dependency_lock)
                result = self.helper(
                    "dependencies", "record", "--source", self.repo,
                    "--after-frozen-install", ok=False,
                )
                self.assertIn("checkout lockfile", result.stderr)

    def test_dependency_lock_rejects_marked_installed_documents(self):
        dependency_lock = b"lockfileVersion: '9.0'\n"
        wanted = b"---\npackageManager: pnpm@12.3.4\n---\n" + dependency_lock
        modules = self.prepare_pnpm12_dependencies(wanted, dependency_lock)
        invalid = {
            "multiple documents": b"---\nfirst: document\n---\n" + dependency_lock,
            "decorated marker": b"--- # dependency\n" + dependency_lock,
            "end marker": dependency_lock + b"...\n",
            "bare carriage return": b"---\r" + dependency_lock,
        }
        for name, installed in invalid.items():
            with self.subTest(name=name):
                (modules / ".pnpm/lock.yaml").write_bytes(installed)
                result = self.helper(
                    "dependencies", "record", "--source", self.repo,
                    "--after-frozen-install", ok=False,
                )
                self.assertIn("installed lockfile must contain one unmarked document", result.stderr)

    def test_dependency_selector_survives_owner_routing(self):
        self.prepare_dependencies()
        self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install")
        owner = self.other_owner()
        self.gwt("new", "routed-deps", "HEAD", "--full", "--dependency-source", self.repo)
        target = self.home / ".codex/worktrees/example-project/routed-deps"
        self.assertEqual(self.git(target, "rev-parse", "--git-common-dir"), str(owner / ".git"))
        self.assertEqual((target / "node_modules").resolve(), self.repo / "node_modules")
        self.gwt("new", "routed-deps", "HEAD", "--full", "--dependency-source", self.repo, cwd=owner)

    def test_dependency_receipt_rejects_external_links_and_protected_donors(self):
        modules = self.prepare_dependencies()
        (modules / "workspace").symlink_to(self.repo, target_is_directory=True)
        result = self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False)
        self.assertIn("symlink escapes", result.stderr)
        (modules / "workspace").unlink()
        self.configure(protected=[str(self.repo)])
        result = self.helper("dependencies", "record", "--source", self.repo, "--after-frozen-install", ok=False)
        self.assertIn("protected", result.stderr)
        self.assertFalse((self.home / ".local/state/gwt/dependencies").exists())

    def test_dependency_scan_failure_is_not_compatibility_proof(self):
        modules = self.prepare_dependencies()
        original = os.scandir
        def unreadable(path):
            if Path(path) == modules / ".pnpm":
                raise PermissionError("fixture unreadable directory")
            return original(path)
        with mock.patch.dict(os.environ, self.env, clear=True):
            helper = runpy.run_path(str(HELPER))
            with mock.patch("os.scandir", side_effect=unreadable):
                with self.assertRaisesRegex(PermissionError, "unreadable"):
                    helper["dependency_install"](self.repo)

    def test_explicit_donor_cannot_enroll_unsupported_finish_contract(self):
        self.prepare_dependencies()
        result = self.gwt("new", "unsupported", "HEAD", "--full", "--finish-managed", "--dependency-source", self.repo, ok=False)
        self.assertIn("not supported by managed finish", result.stderr)
        self.assertFalse((self.home / ".codex/worktrees/example-project/unsupported").exists())
        self.git(self.repo, "show-ref", "--verify", "refs/heads/unsupported", ok=False)

    def test_scheduled_profile_runs_only_commit_graph(self):
        self.git(self.repo, "remote", "set-url", "origin", str(self.repo))
        self.git(self.repo, "config", "--local", "include.path", str(ROOT / "functions/gwt/maintenance.config"))
        trace = self.root / "maintenance-trace.jsonl"
        self.env["GIT_TRACE2_EVENT"] = str(trace)
        self.git(self.repo, "maintenance", "run", "--schedule=daily", "--no-detach", "--no-quiet")
        events = [json.loads(line) for line in trace.read_text().splitlines()]
        tasks = [event["label"] for event in events if event.get("event") == "region_enter" and event.get("category") == "maintenance"]
        self.assertEqual(tasks, ["commit-graph"])
        self.assertTrue((self.repo / ".git/objects/info/commit-graphs/commit-graph-chain").exists())
        self.assertEqual(self.git(self.repo, "config", "--get", "maintenance.auto"), "false")

    def test_git_environment_cannot_redirect_snapshot_writes(self):
        before = (self.repo / ".git/index").read_bytes()
        for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY", "GIT_CONFIG_COUNT"):
            with self.subTest(name=name):
                self.env[name] = str(self.repo / ".git/index")
                result = self.helper("snapshot", "--task", "proof", "--purpose", "fixture", ok=False)
                self.assertIn("repository-routing", result.stderr)
                del self.env[name]
        self.assertEqual((self.repo / ".git/index").read_bytes(), before)
        self.assertFalse((self.home / "GIT/_Synthetic").exists())

    def test_case_equivalent_github_owner_uses_actual_destination(self):
        target = self.other_owner()
        self.git(target, "remote", "set-url", "origin", "git@github.com:Example/Project.git")
        self.gwt("new", "fresh", "HEAD", "--full")
        self.assertTrue((self.home / ".codex/worktrees/Example-Project/fresh/.git").exists())

    def test_non_github_port_and_path_case_are_distinct(self):
        target = self.other_owner()
        self.git(self.repo, "remote", "set-url", "origin", "ssh://git@example.test:2222/Team/repo.git")
        self.configure({"example.test:2222/Team/repo": str(target)})
        for url in ("ssh://git@example.test:2200/Team/repo.git", "ssh://git@example.test:2222/team/repo.git"):
            self.git(target, "remote", "set-url", "origin", url)
            result = self.helper("owner", ok=False)
            self.assertIn("does not match", result.stderr)

    def test_wrong_partial_alternate_and_protected_owners_fail(self):
        target = self.other_owner()
        self.git(target, "remote", "set-url", "origin", "https://github.com/wrong/repo.git")
        self.helper("owner", ok=False)
        self.git(target, "remote", "set-url", "origin", "https://github.com/example/project.git")
        self.git(target, "config", "remote.extra.promisor", "true")
        self.helper("owner", ok=False)
        self.git(target, "config", "--unset", "remote.extra.promisor")
        alternates = target / ".git/objects/info/alternates"
        alternates.write_text(str(self.repo / ".git/objects") + "\n")
        self.helper("owner", ok=False)
        alternates.unlink()
        self.configure({"github.com/example/project": str(target)}, [str(target)])
        self.helper("owner", ok=False)

    def test_snapshot_is_independent_exact_tree_and_push_guarded(self):
        result = self.helper("snapshot", "--task", "proof", "--purpose", "fixture")
        snapshot = Path(result.stdout.strip())
        self.assertEqual(self.git(snapshot, "rev-list", "--count", "HEAD"), "1")
        self.assertEqual(self.git(snapshot, "rev-parse", "HEAD^{tree}"), self.git(self.repo, "rev-parse", "HEAD^{tree}"))
        self.assertEqual((snapshot / "link").readlink(), Path("file"))
        self.assertTrue((snapshot / "executable").stat().st_mode & stat.S_IXUSR)
        record = json.loads((snapshot / ".git/gwt-synthetic.json").read_text())
        self.assertEqual(record["state"], "ready")
        self.assertEqual(record["borrowed_object_stores"], [])
        self.repo.rename(self.root / "source-hidden")
        self.git(snapshot, "fsck", "--full")
        destination = self.root / "remote.git"
        self.git(snapshot, "init", "--bare", str(destination))
        result = self.run_command(["git", "-C", str(snapshot), "push", str(destination), "HEAD:main"], cwd=snapshot, ok=False)
        self.assertIn("synthetic history must not be published", result.stderr)
        self.helper("owner", "--repo", snapshot, ok=False)

    def test_snapshot_collision_and_protected_source(self):
        self.helper("snapshot", "--task", "proof", "--purpose", "fixture")
        self.helper("snapshot", "--task", "proof", "--purpose", "fixture", ok=False)
        self.configure(protected=[str(self.repo)])
        self.helper("snapshot", "--task", "other", "--purpose", "fixture", ok=False)

    def test_failed_ref_refresh_does_not_use_cached_head(self):
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "missing"))
        result = self.gwt("new", "fresh", "origin/main", "--full", ok=False)
        self.assertIn("ref refresh failed", result.stderr)
        self.git(self.repo, "show-ref", "--verify", "refs/heads/fresh", ok=False)

    def test_ref_refresh_updates_only_the_named_branch(self):
        old = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "commit", "--allow-empty", "-qm", "upstream")
        current = self.git(self.repo, "rev-parse", "HEAD")
        remote = self.root / "remote.git"
        self.git(self.repo, "clone", "--bare", "-q", str(self.repo), str(remote))
        self.git(remote, "update-ref", "refs/heads/unrelated", current)
        self.git(remote, "update-ref", "refs/tags/not-requested", current)
        self.git(self.repo, "remote", "set-url", "origin", str(remote))
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", old)
        fetch_head = self.repo / ".git/FETCH_HEAD"
        fetch_head.write_text("preserved fixture\n")
        self.gwt("new", "fresh", "origin/main", "--full")
        self.assertEqual(self.git(self.repo, "rev-parse", "refs/heads/fresh"), current)
        self.assertEqual(fetch_head.read_text(), "preserved fixture\n")
        self.git(self.repo, "show-ref", "--verify", "refs/remotes/origin/unrelated", ok=False)
        self.git(self.repo, "show-ref", "--verify", "refs/tags/not-requested", ok=False)

    def test_clone_flags_are_separate_and_conflicts_fail(self):
        destination = self.root / "clone"
        self.gwt("clone", self.repo, destination, "--checkout", "full", "--history", "full")
        self.assertEqual(self.git(destination, "rev-parse", "--is-shallow-repository"), "false")
        self.gwt("clone", self.repo, self.root / "conflict", "--history", "full", "--history", "blobless", ok=False)
        self.gwt("clone", self.repo, self.root / "conflict", "--profile", "core", "--full", ok=False)
        self.assertFalse((self.root / "conflict").exists())
        # Keep all local fixture objects present: the download guard can disable
        # lazy hydration. This checks option/config forwarding, not server filtering.
        filtered = self.root / "blobless"
        self.gwt("clone", self.repo.as_uri(), filtered, "--full", "--history", "blobless")
        self.assertEqual(self.git(filtered, "config", "remote.origin.partialclonefilter"), "blob:none")
        self.assertEqual((filtered / "file").read_text(), "current\n")
        self.helper("owner", "--repo", filtered, ok=False)

    @unittest.skipUnless(sys.platform == "darwin", "APFS prototype")
    def test_cow_immutable_seed_isolation_and_modes(self):
        for name in ("file", "executable"):
            os.chflags(self.repo / name, stat.UF_IMMUTABLE)
        self.addCleanup(lambda: [os.chflags(self.repo / name, 0) for name in ("file", "executable")])
        result = self.gwt("new", "cow", "HEAD", "--full", "--cow-from", self.repo)
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"cloned_files"'))
        self.assertEqual(report["cloned_files"], 2)
        target = self.home / ".codex/worktrees/example-project/cow"
        self.assertNotEqual((target / "file").stat().st_ino, (self.repo / "file").stat().st_ino)
        (target / "file").write_text("changed\n")
        self.assertEqual((self.repo / "file").read_text(), "current\n")
        self.assertTrue((target / "executable").stat().st_mode & stat.S_IXUSR)
        self.assertTrue((target / "link").is_symlink())
        print("cow_fixture=" + json.dumps(report))

    def prepare_agent_files(self):
        agents = self.repo / ".agents/skills/example"
        agents.mkdir(parents=True)
        (agents / "SKILL.md").write_text("agent guidance\n")
        (agents / "tool").write_text("#!/bin/sh\nexit 0\n")
        (agents / "tool").chmod(0o755)
        (agents / "link").symlink_to("SKILL.md")
        (self.repo / ".gitattributes").write_text("* text=auto eol=lf\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "agent guidance")
        return agents

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_agent_checkout_shares_before_native_checkout_and_isolates_edits(self):
        agents = self.prepare_agent_files()
        result = self.gwt("new", "agent-shared", "HEAD", "--full")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["cloned_files"], 2)
        target = self.home / ".codex/worktrees/example-project/agent-shared"
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        self.assertTrue((target / ".agents/skills/example/link").is_symlink())
        self.assertTrue((target / ".agents/skills/example/tool").stat().st_mode & stat.S_IXUSR)
        file = target / ".agents/skills/example/SKILL.md"
        before = file.stat()
        self.git(target, "checkout", "-f")
        self.assertEqual((file.stat().st_ino, file.stat().st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        file.write_text("worktree edit\n")
        self.assertEqual((agents / "SKILL.md").read_text(), "agent guidance\n")
        (agents / "tool").write_text("source edit\n")
        self.assertEqual((target / ".agents/skills/example/tool").read_text(), "#!/bin/sh\nexit 0\n")

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_agent_checkout_uses_requested_revision_and_skips_dirty_donor(self):
        agents = self.prepare_agent_files()
        (agents / "SKILL.md").write_text("new committed guidance\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "new guidance")
        (agents / "tool").write_text("uncommitted source\n")
        result = self.gwt("new", "agent-old", "HEAD~1", "--full")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["cloned_files"], 0)
        target = self.home / ".codex/worktrees/example-project/agent-old"
        self.assertEqual((target / ".agents/skills/example/SKILL.md").read_text(), "agent guidance\n")
        self.assertEqual((target / ".agents/skills/example/tool").read_text(), "#!/bin/sh\nexit 0\n")
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

    def test_agent_checkout_preserves_full_post_checkout_hook(self):
        self.prepare_agent_files()
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > hook-args\n')
        hook.chmod(0o755)
        self.gwt("new", "agent-hook", "HEAD", "--full")
        target = self.home / ".codex/worktrees/example-project/agent-hook"
        self.assertEqual((target / "hook-args").read_text().splitlines(),
                         ["0" * 40, self.git(target, "rev-parse", "HEAD"), "1"])

    def test_failed_post_checkout_hook_reports_registered_creation_lock(self):
        hook = self.repo / ".git/hooks/post-checkout"
        hook.write_text('#!/bin/sh\nprintf "keep\\n" > hook-output\nexit 23\n')
        hook.chmod(0o755)
        self.git(self.repo, "branch", "existing-hook")
        for branch in ("new-hook", "existing-hook"):
            with self.subTest(branch=branch):
                result = self.gwt("new", branch, "HEAD", "--full", "--finish-managed", ok=False)
                target = self.home / ".codex/worktrees/example-project" / branch
                self.assertEqual((target / "hook-output").read_text(), "keep\n")
                admin = Path(self.git(target, "rev-parse", "--git-dir"))
                lock = (admin / "locked").read_text().strip()
                self.assertRegex(lock, r"^gwt-finish\.v2:[a-f0-9-]{36}$")
                self.assertIn(f"gwt finish-status --worktree {target} --read-only", result.stderr)
                self.assertIn(f"gwt finish-abandon-creation --worktree {target} "
                              f"--creation-token {lock.split(':')[1]}", result.stderr)
                status = self.gwt("finish-status", "--worktree", target, "--read-only", ok=False)
                self.assertIn("not-enrolled", status.stderr)

    def test_agent_checkout_large_attribute_batch_and_native_fallback(self):
        agents = self.prepare_agent_files()
        for index in range(400):
            (agents / (f"guidance-{index:04}-" + "long-name-" * 5 + ".md")).write_text("guidance\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "large attribute batch")
        result = self.gwt("new", "agent-batch", "HEAD", "--full")
        target = self.home / ".codex/worktrees/example-project/agent-batch"
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        self.assertEqual(len(list((target / ".agents/skills/example").iterdir())), 403)
        self.assertIn('"checkout_sharing"', result.stdout)

    def test_agent_checkout_conversion_and_disable_fallback(self):
        self.prepare_agent_files()
        self.git(self.repo, "config", "core.autocrlf", "yes")
        result = self.gwt("new", "agent-crlf", "HEAD", "--full")
        self.assertIn('"fallback": "checkout-conversion"', result.stdout)
        target = self.home / ".codex/worktrees/example-project/agent-crlf"
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        self.env["DOTFILES_GWT_AGENT_COW"] = "0"
        result = self.gwt("new", "agent-disabled", "HEAD", "--full")
        self.assertNotIn('"checkout_sharing"', result.stdout)

    def test_agent_checkout_preserves_relative_target_hook(self):
        self.prepare_agent_files()
        hooks = self.repo / ".githooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > hook-args\n')
        hook.chmod(0o755)
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "target hook")
        self.git(self.repo, "branch", "target-with-hook")
        self.git(self.repo, "checkout", "HEAD~1")
        self.git(self.repo, "config", "core.hooksPath", ".githooks")
        baseline = self.root / "native-hook"
        self.git(self.repo, "worktree", "add", "--detach", str(baseline), "target-with-hook")
        result = self.gwt("new", "agent-target-hook", "target-with-hook", "--full")
        target = self.home / ".codex/worktrees/example-project/agent-target-hook"
        self.assertNotIn('"checkout_sharing"', result.stdout)
        self.assertEqual((target / "hook-args").exists(), (baseline / "hook-args").exists())
        if (baseline / "hook-args").exists():
            self.assertEqual((target / "hook-args").read_bytes(), (baseline / "hook-args").read_bytes())

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_agent_checkout_sparse_membership(self):
        self.prepare_agent_files()
        profiles = self.root / "profiles/example-project"
        profiles.mkdir(parents=True)
        (profiles / "agents.patterns").write_text("/*\n!/*/\n/.agents/\n")
        (profiles / "no-agents.patterns").write_text("/*\n!/*/\n")
        self.env["DOTFILES_GIT_SPARSE_ROOT"] = str(profiles.parent)
        for profile, present in (("agents", True), ("no-agents", False)):
            with self.subTest(profile=profile):
                result = self.gwt("new", profile, "HEAD", "--profile", profile)
                report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
                self.assertEqual(report["cloned_files"], 2 if present else 0)
                self.assertEqual(report["sparse_omitted_files"], 0 if present else 2)
                self.assertEqual(report["skipped_files"], 0)
                target = self.home / ".codex/worktrees/example-project" / profile
                self.assertEqual((target / ".agents/skills/example/SKILL.md").exists(), present)
                self.assertEqual(self.git(target, "status", "--porcelain"), "")

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_all_tracked_files_share_by_default_and_preserve_git(self):
        self.prepare_agent_files()
        self.env.pop("DOTFILES_GWT_AGENT_COW", None)
        self.env.pop("DOTFILES_GWT_COW", None)
        result = self.gwt("new", "all-files", "HEAD", "--full")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["scope"], "all")
        self.assertEqual(report["cloned_files"], 5)
        target = self.home / ".codex/worktrees/example-project/all-files"
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        self.assertNotEqual((target / "file").stat().st_ino, (self.repo / "file").stat().st_ino)
        self.assertEqual((target / "file").stat().st_nlink, 1)
        self.assertFalse(list(target.glob(".gwt-checkout-*")))
        self.assertTrue((target / "link").is_symlink())
        (target / "file").write_text("independent worktree edit\n")
        self.assertEqual((self.repo / "file").read_text(), "current\n")
        self.git(target, "add", "file")
        self.git(target, "commit", "-qm", "edit shared clone")
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        self.git(target, "checkout", "HEAD~1")
        self.assertEqual((target / "file").read_text(), "current\n")

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_all_tracked_sharing_obeys_sparse_patterns(self):
        self.prepare_agent_files()
        self.env["DOTFILES_GWT_COW"] = "all"
        profiles = self.root / "profiles/example-project"
        profiles.mkdir(parents=True)
        (profiles / "selected.patterns").write_text("/*\n!/*/\n/.agents/\n!/.agents/skills/example/tool\n")
        self.env["DOTFILES_GIT_SPARSE_ROOT"] = str(profiles.parent)
        result = self.gwt("new", "selected", "HEAD", "--profile", "selected")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["cloned_files"], 4)
        self.assertEqual(report["sparse_omitted_files"], 1)
        self.assertEqual(report["skipped_files"], 0)
        target = self.home / ".codex/worktrees/example-project/selected"
        self.assertFalse((target / ".agents/skills/example/tool").exists())
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

        (profiles / "default.profile").write_text("selected\n")
        result = self.gwt("new", "whole", "HEAD", "--full", "--finish-managed")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["sparse_omitted_files"], 0)
        self.assertEqual(report["cloned_files"], 5)
        whole = self.home / ".codex/worktrees/example-project/whole"
        self.assertTrue((whole / ".agents/skills/example/tool").is_file())
        self.assertEqual(self.git(whole, "status", "--porcelain"), "")
        self.assertFalse((target / ".agents/skills/example/tool").exists())

    def test_unreadable_sparse_rules_leave_omission_count_unknown(self):
        target = self.root / "unseeded"
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
        self.env["GWT_NEW_WORKTREE"] = str(target)
        result = self.helper("checkout", "--source", self.repo, "--target", target,
                             "--profile-file", self.root / "missing.patterns")
        report = json.loads(result.stdout)
        self.assertEqual(report["fallback"], "native-sparse-rule-query-unavailable")
        self.assertIsNone(report["sparse_omitted_files"])
        self.assertEqual(self.git(target, "ls-files"), "")
        self.assertEqual(list(target.iterdir()), [target / ".git"])

    @unittest.skipUnless(sys.platform == "darwin", "APFS fallback")
    def test_all_tracked_sharing_falls_back_when_clone_is_unsupported(self):
        self.prepare_agent_files()
        target = self.root / "unsupported-clone"
        self.git(self.repo, "worktree", "add", "--no-checkout", "-b", "unsupported", str(target))
        library = mock.Mock()

        def unavailable(*args):
            import ctypes
            import errno
            ctypes.set_errno(errno.EXDEV)
            return -1

        library.fclonefileat.side_effect = unavailable
        with mock.patch.dict(os.environ, {**self.env, "GWT_NEW_WORKTREE": str(target)}, clear=True):
            namespace = runpy.run_path(str(HELPER))
            with mock.patch("ctypes.CDLL", return_value=library), mock.patch.dict(
                namespace["checkout_files"].__globals__, checkout_directory_fallback=lambda *args: None
            ):
                namespace["checkout_files"](SimpleNamespace(source=self.repo, target=target, scope="all"))
        self.assertFalse(list(target.glob(".gwt-checkout-*")))
        self.git(target, "checkout", "-f")
        self.assertEqual((target / "file").read_text(), "current\n")
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

    @unittest.skipUnless(sys.platform == "darwin", "APFS private publication")
    def test_checkout_keeps_dirty_snapshot_private_until_verified(self):
        agents = self.prepare_agent_files()
        (agents / "SKILL.md").write_text("private dirty donor\n")
        target = self.root / "private-publication"
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
        target.chmod(0o755)
        namespace = runpy.run_path(str(HELPER))
        original_hash = namespace["hashlib"].new
        observed = []

        def inspect_hash(*args, **kwargs):
            stages = list(target.glob(".gwt-checkout-*"))
            self.assertEqual(len(stages), 1)
            self.assertEqual(stat.S_IMODE(stages[0].stat().st_mode), 0o700)
            if (stages[0] / "file").read_text() == "private dirty donor\n":
                self.assertFalse((target / ".agents/skills/example/SKILL.md").exists())
                observed.append(True)
            return original_hash(*args, **kwargs)

        previous_mask = os.umask(0)
        try:
            with mock.patch.dict(os.environ, {**self.env, "GWT_NEW_WORKTREE": str(target)}, clear=True):
                with mock.patch("hashlib.new", side_effect=inspect_hash):
                    namespace["checkout_files"](SimpleNamespace(source=self.repo, target=target, scope="agents"))
        finally:
            os.umask(previous_mask)
        self.assertEqual(observed, [True])
        self.assertFalse(list(target.glob(".gwt-checkout-*")))
        self.assertFalse((target / ".agents/skills/example/SKILL.md").exists())
        self.git(target, "checkout", "-f")
        self.assertEqual((target / ".agents/skills/example/SKILL.md").read_text(), "agent guidance\n")

    @unittest.skipUnless(sys.platform == "darwin", "APFS private publication")
    def test_checkout_does_not_replace_concurrently_created_file(self):
        target = self.root / "publication-race"
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
        namespace = runpy.run_path(str(HELPER))
        original_link = os.link

        def raced_link(source, destination, **kwargs):
            Path(destination).write_text("concurrent writer\n")
            return original_link(source, destination, **kwargs)

        with mock.patch.dict(os.environ, {**self.env, "GWT_NEW_WORKTREE": str(target)}, clear=True):
            with mock.patch("os.link", side_effect=raced_link):
                with self.assertRaises(FileExistsError):
                    namespace["checkout_files"](SimpleNamespace(source=self.repo, target=target, scope="all"))
        self.assertEqual((target / "executable").read_text(), "concurrent writer\n")
        self.assertFalse(list(target.glob(".gwt-checkout-*")))

    @unittest.skipUnless(sys.platform == "darwin", "APFS private publication")
    def test_checkout_cleans_staging_after_hash_failure(self):
        target = self.root / "hash-failure"
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
        namespace = runpy.run_path(str(HELPER))
        with mock.patch.dict(os.environ, {**self.env, "GWT_NEW_WORKTREE": str(target)}, clear=True):
            with mock.patch("hashlib.new", side_effect=RuntimeError("hash failed")):
                with self.assertRaisesRegex(RuntimeError, "hash failed"):
                    namespace["checkout_files"](SimpleNamespace(source=self.repo, target=target, scope="all"))
        self.assertEqual([entry.name for entry in target.iterdir()], [".git"])

    @unittest.skipUnless(sys.platform == "darwin", "native macOS ACL inheritance")
    def test_checkout_acl_fallback_preserves_native_inheritance(self):
        target, baseline = self.root / "acl-target", self.root / "acl-native"
        acl = "everyone allow read,readattr,readextattr,readsecurity,file_inherit,directory_inherit"
        for directory in (target, baseline):
            self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(directory))
            self.run_command(["chmod", "+a", acl, str(directory)])
        self.env["GWT_NEW_WORKTREE"] = str(target)
        result = self.helper("checkout", "--source", self.repo, "--target", target, "--scope", "all")
        self.assertEqual(json.loads(result.stdout)["fallback"], "destination-acl")
        self.assertEqual(self.git(target, "ls-files"), "")
        self.assertFalse(list(target.glob(".gwt-checkout-*")))
        for directory in (target, baseline):
            self.git(directory, "checkout", "-f")
        for name in ("file", "executable"):
            actual = self.run_command(["ls", "-le", str(target / name)]).stdout.splitlines()[1:]
            expected = self.run_command(["ls", "-le", str(baseline / name)]).stdout.splitlines()[1:]
            self.assertTrue(actual)
            self.assertEqual(actual, expected)
            self.assertEqual(stat.S_IMODE((target / name).stat().st_mode), stat.S_IMODE((baseline / name).stat().st_mode))

    def test_checkout_linux_acl_and_setgid_fallback(self):
        namespace = runpy.run_path(str(HELPER))
        import errno

        def no_acl(descriptor, attribute):
            raise OSError(errno.ENODATA, "no ACL")

        for attribute in ("system.posix_acl_access", "system.posix_acl_default", None):
            with self.subTest(attribute=attribute):
                def get_acl(descriptor, requested):
                    return b"acl" if requested == attribute else no_acl(descriptor, requested)

                with mock.patch("os.getxattr", side_effect=get_acl, create=True):
                    self.assertEqual(namespace["checkout_directory_fallback"](self.root, None),
                                     "destination-acl" if attribute else None)
        for error in (errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP):
            with self.subTest(error=error):
                with mock.patch("os.getxattr", side_effect=OSError(error, "unavailable"), create=True):
                    self.assertEqual(namespace["checkout_directory_fallback"](self.root, None), "destination-acl-unavailable")
        self.root.chmod(0o2700)
        self.assertEqual(namespace["checkout_directory_fallback"](self.root, None), "destination-setgid")

    def test_all_tracked_sharing_does_not_follow_source_directory_links(self):
        agents = self.prepare_agent_files()
        outside = self.root / "outside"
        (self.repo / ".agents/skills").rename(outside)
        (self.repo / ".agents/skills").symlink_to(outside, target_is_directory=True)
        self.env["DOTFILES_GWT_COW"] = "all"
        self.gwt("new", "no-follow", "HEAD", "--full")
        target = self.home / ".codex/worktrees/example-project/no-follow"
        self.assertEqual((target / ".agents/skills/example/SKILL.md").read_text(), "agent guidance\n")
        self.assertFalse((target / ".agents/skills").is_symlink())
        self.assertTrue((self.repo / ".agents/skills").is_symlink())
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

    def test_all_tracked_sharing_supports_disabled_hooks(self):
        self.prepare_agent_files()
        self.git(self.repo, "config", "core.hooksPath", "/dev/null")
        self.env["DOTFILES_GWT_COW"] = "all"
        self.gwt("new", "disabled-hooks", "HEAD", "--full")
        target = self.home / ".codex/worktrees/example-project/disabled-hooks"
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_checkout_prefers_nearer_sibling_and_verifies_its_dirty_bytes(self):
        sibling = self.root / "near sibling"
        self.git(self.repo, "worktree", "add", "--lock", "--detach", str(sibling))
        for name in ("new", "dirty", "staged", "later"):
            (sibling / name).write_text(name + "\n")
        self.git(sibling, "add", ".")
        self.git(sibling, "commit", "-qm", "requested")
        requested = self.git(sibling, "rev-parse", "HEAD")
        (sibling / "later").write_text("different revision\n")
        self.git(sibling, "commit", "-qam", "newer")
        (sibling / "dirty").write_text("private work\n")
        (sibling / "staged").write_text("staged work\n")
        self.git(sibling, "add", "staged")
        before = self.git(sibling, "status", "--porcelain")
        self.env["DOTFILES_GWT_COW"] = "all"
        result = self.gwt("new", "nearby", requested, "--full")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["cloned_files"], 3)  # file, executable and new
        self.assertEqual(report["donor_selection"], "registered-worktree-on-target-filesystem")
        target = self.home / ".codex/worktrees/example-project/nearby"
        for name in ("new", "dirty", "staged", "later"):
            self.assertEqual((target / name).read_text(), name + "\n")
        self.assertEqual(self.git(target, "status", "--porcelain"), "")
        (target / "new").write_text("independent\n")
        self.assertEqual((sibling / "new").read_text(), "new\n")
        self.assertEqual(self.git(sibling, "status", "--porcelain"), before)
        self.assertIn("locked", self.git(self.repo, "worktree", "list", "--porcelain"))

    def donor_entries(self, target):
        return [(mode, oid, name) for line in self.git(target, "ls-tree", "-r", "HEAD").encode().splitlines()
                for header, name in [line.split(b"\t", 1)] for mode, _, oid in [header.split()]
                if mode in (b"100644", b"100755")]

    def test_checkout_scores_selected_paths_and_skips_sparse_or_protected_donors(self):
        sibling = self.root / "full"
        sparse = self.root / "sparse"
        target = self.root / "new"
        self.git(self.repo, "worktree", "add", "--detach", str(sibling))
        (sibling / "extra").write_text("extra\n")
        self.git(sibling, "add", ".")
        self.git(sibling, "commit", "-qm", "extra file")
        requested = self.git(sibling, "rev-parse", "HEAD")
        self.git(self.repo, "worktree", "add", "--detach", str(sparse), requested)
        self.git(sparse, "sparse-checkout", "set", "--no-cone", "/file")
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target), requested)
        self.assertFalse((sparse / "extra").exists())
        entries = self.donor_entries(target)
        with mock.patch.dict(os.environ, self.env, clear=True):
            ns = runpy.run_path(str(HELPER))
            choose = ns["same_filesystem_donor"]

            def donor(selected):
                return choose(self.repo, target, self.repo / ".git", selected, [])[0]

            # Selection, not HEAD equality, decides. Full coverage keeps the source.
            score = mock.Mock(wraps=ns["checkout_matches"])
            with mock.patch.dict(choose.__globals__, checkout_matches=score):
                self.assertEqual(donor([entry for entry in entries if entry[2] == b"file"]), self.repo)
                self.assertEqual(score.call_count, 1)
            self.assertEqual(donor(entries), sibling)
            self.configure(protected=[str(sibling)])
            self.assertEqual(donor(entries), self.repo)

    def test_checkout_shortlist_is_bounded_and_keeps_source_on_ties(self):
        target = self.root / "new"
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
        entries = self.donor_entries(target)
        (self.repo / "file").write_text("staged change\n")
        self.git(self.repo, "add", "file")
        with mock.patch.dict(os.environ, self.env, clear=True):
            ns = runpy.run_path(str(HELPER))
            candidates = [self.root / f"linked-{n}" for n in range(ns["DONOR_LIMIT"] + 1)]
            for path in reversed(candidates):
                self.git(self.repo, "worktree", "add", "--detach", str(path))
                self.git(path, "update-index", "--skip-worktree", "file")
                (path / "file").unlink()
                os.utime(path, (1000000000, 1000000000))
            choose = ns["same_filesystem_donor"]
            score = mock.Mock(wraps=ns["checkout_matches"])
            with mock.patch.dict(choose.__globals__, checkout_matches=score):
                self.assertEqual(choose(self.repo, target, self.repo / ".git", entries, [])[0], self.repo)
            self.assertEqual([c.args[0] for c in score.call_args_list], [self.repo, *candidates[:-1]])

    def test_checkout_index_rejects_partial_results_and_unmerged_entries(self):
        import time
        ns = runpy.run_path(str(HELPER))
        metadata = ns["donor_metadata"]
        self.assertEqual(metadata(self.repo, 0, "ls-files"), b"")
        with mock.patch.dict(metadata.__globals__, DONOR_OUTPUT_LIMIT=2):
            self.assertEqual(metadata(self.repo, time.monotonic() + 3, "ls-files"), b"")
        oid = b"1" * 40
        name = b"a\tb\nc"
        rows = [tag + b" " + oid + b" " + stage + b"\t" + name + b"\0" for tag, stage in
                [(b"H 100644", b"0"), (b"H 100644", b"2"), (b"S 100644", b"0"),
                 (b"H 100755", b"0"), (b"H 120000", b"0"), (b"M 100644", b"3")]]
        count = ns["checkout_matches"]
        with mock.patch.dict(count.__globals__, donor_metadata=lambda *args: b"".join(rows)):
            self.assertEqual(count(self.repo, 0, {name: (b"100644", oid)}, []), 1)

    @unittest.skipUnless(sys.platform in ("darwin", "linux"), "native checkout")
    def test_checkout_falls_back_when_donor_root_changes_after_selection(self):
        sibling = self.root / "sibling"
        self.git(self.repo, "worktree", "add", "--detach", str(sibling))
        for kind in ("gone", "directory", "link"):
            with self.subTest(kind=kind):
                target = self.root / kind
                self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target))
                with mock.patch.dict(os.environ, {**self.env, "GWT_NEW_WORKTREE": str(target)}, clear=True):
                    checkout = runpy.run_path(str(HELPER))["checkout_files"]
                    path = self.root / ("replaced-" + kind)
                    if kind == "directory":
                        path.mkdir()
                    elif kind == "link":
                        path.symlink_to(sibling, target_is_directory=True)
                    with mock.patch.dict(checkout.__globals__, same_filesystem_donor=lambda *args: (path, sibling.stat())):
                        with mock.patch("builtins.print") as output:
                            checkout(SimpleNamespace(source=self.repo, target=target, scope="all"))
                    report = json.loads(output.call_args.args[0])
                    self.assertEqual(report["fallback"], "donor-replaced" if kind == "directory" else "donor-unavailable")
                    self.assertEqual([entry.name for entry in target.iterdir()], [".git"])
                self.git(target, "checkout", "-f")
                self.assertEqual((target / "file").read_text(), "current\n")

    def test_cross_volume_source_uses_registered_same_volume_donor(self):
        candidate = self.root / "same-volume-donor"
        target = self.root / "new-target"
        self.git(self.repo, "worktree", "add", "--detach", str(candidate), "HEAD")
        self.git(self.repo, "worktree", "add", "--no-checkout", "--detach", str(target), "HEAD")
        namespace = runpy.run_path(str(HELPER))
        original_stat = Path.lstat

        def different_source_device(path, *args, **kwargs):
            info = original_stat(path, *args, **kwargs)
            if path == self.repo:
                fields = list(info)
                fields[2] += 1
                return os.stat_result(fields)
            return info

        entries = self.donor_entries(target)
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(Path, "lstat", different_source_device):
            donor = namespace["same_filesystem_donor"](self.repo, target, self.repo / ".git", entries, [])
            self.assertEqual(donor[0], candidate)

    @unittest.skipUnless(sys.platform == "darwin", "APFS managed permissions")
    def test_all_tracked_sharing_keeps_managed_full_checkout_private_modes(self):
        self.prepare_agent_files()
        (self.repo / ".gitattributes").write_text("* text=auto eol=lf\nfile ident\n")
        (self.repo / "file").write_text("$Id$\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "native fallback mode")
        self.env["DOTFILES_GWT_COW"] = "all"
        self.gwt("new", "private-full", "HEAD", "--full", "--finish-managed")
        target = self.home / ".codex/worktrees/example-project/private-full"
        for name in ("file", ".agents/skills/example/SKILL.md"):
            self.assertEqual(stat.S_IMODE((target / name).stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((target / "executable").stat().st_mode), 0o700)

    @unittest.skipUnless(sys.platform == "darwin", "APFS native sharing")
    def test_agent_checkout_uses_target_attributes_and_native_metadata(self):
        agents = self.prepare_agent_files()
        (self.repo / ".gitattributes").write_text("* text=auto eol=lf\n.agents/skills/example/SKILL.md ident\n")
        (agents / "SKILL.md").write_text("$Id$\n")
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "-qm", "expanded guidance")
        self.run_command(["xattr", "-w", "com.example.donor", "private", str(agents / "tool")])
        result = self.gwt("new", "agent-attrs", "HEAD", "--full")
        report = next(json.loads(line) for line in result.stdout.splitlines() if line.startswith('{"checkout_sharing"'))
        self.assertEqual(report["cloned_files"], 1)
        target = self.home / ".codex/worktrees/example-project/agent-attrs"
        self.assertIn("$Id: ", (target / ".agents/skills/example/SKILL.md").read_text())
        self.assertNotIn("com.example.donor", self.run_command(["xattr", str(target / ".agents/skills/example/tool")]).stdout)
        self.assertEqual(self.git(target, "status", "--porcelain"), "")

    @unittest.skipUnless(sys.platform == "darwin", "APFS metadata")
    def test_cow_preserves_destination_xattrs(self):
        self.gwt("new", "cow", "HEAD", "--full")
        target = self.home / ".codex/worktrees/example-project/cow"
        self.run_command(["xattr", "-w", "com.example.seed", "seed", str(self.repo / "file")])
        self.run_command(["xattr", "-w", "com.example.target", "target", str(target / "file")])
        os.chflags(self.repo / "file", stat.UF_IMMUTABLE)
        self.addCleanup(lambda: os.chflags(self.repo / "file", 0))
        self.helper("cow", "--source", self.repo, "--target", target, ok=False)
        self.env["GWT_NEW_WORKTREE"] = str(target)
        self.helper("cow", "--source", self.repo, "--target", target)
        self.assertEqual(self.run_command(["xattr", "-p", "com.example.target", str(target / "file")]).stdout.strip(), "target")
        self.assertNotIn("com.example.seed", self.run_command(["xattr", str(target / "file")]).stdout)


if __name__ == "__main__":
    unittest.main()

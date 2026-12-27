#!/usr/bin/env python3
"""Synthetic OMP processes, session files and tmux identities. No operator socket."""

from collections import defaultdict
import importlib.machinery
import importlib.util
import json
import shutil
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


BIN = Path(__file__).resolve().parents[1] / "bin"
loader = importlib.machinery.SourceFileLoader("tt_writer", str(BIN / "tt-codex-snapshot-writer"))
spec = importlib.util.spec_from_loader(loader.name, loader)
writer = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = writer
loader.exec_module(writer)
api = writer.omp_api()
SID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
SERVER = {"host": "fixture", "socket": "/fixture/sock", "device": 1, "inode": 3,
          "process": {"pid": 90, "start": "earlier"}}


class SessionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.cwd = str(self.home / "user's work $(false)")
        Path(self.cwd).mkdir()
        self.state = self.home / ".local/state/tt/omp"
        self.state.mkdir(mode=0o700, parents=True)
        self.roots = {"default": self.home / ".omp/agent/sessions",
                      "ultra2": self.home / ".omp/profiles/ultra2/agent/sessions"}
        self.owners, self.processes, self.panes = {}, {}, {}
        self.bindings = {}
        self.env = dict(PATH=os.environ["PATH"], HOME=str(self.home),
                        TT_TMUX_BIN="/usr/bin/false", XDG_STATE_HOME=str(self.home / ".local/state"))
        for operation in (
            patch.dict(api.process.__globals__, STATE=self.state, ROOTS=self.roots,
                       process=lambda pid: self.owners[pid], terminal=lambda owner: self.bindings[owner["pid"]],
                       attention=lambda *_: None),
            patch.object(writer, "server_identity", return_value=SERVER),
            patch.object(writer, "collect_processes", side_effect=lambda: self.processes),
            patch.object(writer, "collect_panes", side_effect=lambda: self.panes),
            patch.object(writer, "collect_views", return_value={}),
            patch.object(writer, "collect_commands", return_value={}),
            patch.object(writer, "launch_rollouts", return_value=defaultdict(dict)),
            patch.object(writer, "collect_metadata", return_value={}),
        ):
            operation.start()
            self.addCleanup(operation.stop)
        self.one = self.add_owner(1)
        self.file = self.session()
        self.bind(1, self.file)

    def session(self, sid=SID, profile="default", **extra):
        file = self.roots[profile] / "--user's-work--" / f"2026-01-01T01-02-03-000Z_{sid}.jsonl"
        file.parent.mkdir(parents=True, exist_ok=True)
        head = dict(type="session", version=3, id=sid, cwd=self.cwd,
                    timestamp="2026-01-01T01:02:03.000Z", **extra)
        file.write_text('{"type":"title","v":1,"title":"fixture"}\n' + json.dumps(head) + "\n")
        return file

    def add_owner(self, number):
        root, pid, tty = 100 * number, 100 * number + 1, f"pts/{number}"
        self.owners[pid] = dict(pid=pid, parent=root, group=pid, fg=pid, tty=tty,
                                start="start", name="omp", running=True)
        self.processes[root] = writer.Process(root, 1, root, pid, "S", tty, "bash")
        self.processes[pid] = writer.Process(pid, root, pid, pid, "S", tty, "/bin/omp")
        key = f"fixture:1.{number}"
        pane = [key, f"%{number}", str(root), f"/dev/{tty}", "my title", "omp", self.cwd, "0", ""]
        self.panes[key] = pane
        self.bindings[pid] = api.pane_target(pane, SERVER)
        return pane

    def bind(self, number, path, sid=SID, profile="default", activity="running"):
        with patch("os.getppid", return_value=number * 100 + 1):
            api.bind(dict(id=sid, path=str(path), profile=profile, cwd=self.cwd, activity=activity))

    def capture(self):
        activity = {}
        rows = writer.build_rows(omp_activity=activity)
        self.activity = activity
        return rows

    def document(self, row):
        return "\t".join(row) + "\n"

    def test_exact_wrapped_both_schemas_quoted_cwd_profile_and_switch(self):
        self.one[5] = "bash"
        row, = self.capture()
        self.assertEqual(row[1:7], ["omp", self.cwd, "my title", "bash", SID, "exact"])
        self.assertEqual(self.activity, {"fixture:1.1": "running"})
        self.assertEqual(shlex.split(row[7])[-3:], ["omp", "--resume", str(self.file)])
        self.one[4] = "new title"
        self.bind(1, self.session(OTHER, "ultra2"), OTHER, "ultra2", "permission")
        row, = self.capture()
        self.assertEqual(row[3], "new title")
        self.assertEqual(row[5], OTHER)
        self.assertEqual(self.activity, {"fixture:1.1": "permission"})
        for cold in (False, True):
            launch = writer.validate_recovery(self.document(row), "codex", cold=cold)[0][7]
            self.assertEqual(shlex.split(launch)[-5:-1], ["omp", "--profile", "ultra2", "--resume"])
            agent = self.document(["fixture", "1", self.cwd, "title", launch])
            self.assertEqual(writer.validate_recovery(agent, "agents", cold=cold)[0][4], launch)
        self.bind(1, "", OTHER, "ultra2")
        self.assertEqual(self.capture()[0][5:8], ["", "unresolved", ""])
        self.bind(1, self.file)
        self.bind(1, "", activity="clear")
        self.assertFalse((self.state / "101.json").exists())
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_two_sessions_same_cwd_duplicate_owner_and_moved_pane(self):
        two = self.add_owner(2)
        self.bind(2, self.session(OTHER), OTHER)
        self.assertEqual([row[5] for row in self.capture()], [SID, OTHER])
        self.bind(2, self.file)
        self.assertEqual([row[6] for row in self.capture()], ["unresolved"] * 2)
        two[1] = "%123"
        self.assertEqual(self.capture()[1][6], "unresolved")
        self.one[7] = "1"
        self.assertEqual(self.capture()[0][8], "exited")
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_start_tty_socket_start_and_owner_changes_are_unresolved(self):
        for changes in (dict(start="later"), dict(tty="pts/4"), dict(group=20), dict(running=False)):
            with patch.dict(self.owners[101], changes):
                self.assertEqual(self.capture()[0][6], "unresolved")
        for scope in (dict(socket="/other"), dict(inode=555), dict(process={"pid": 90, "start": "later"})):
            with patch.dict(SERVER, scope):
                self.assertEqual(self.capture()[0][6], "unresolved")
        self.one[6] = str(self.home)
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_failed_switch_cannot_leave_the_old_session_authoritative(self):
        with patch("os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.bind(1, self.session(OTHER), OTHER)
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_transition_between_samples_is_not_exact(self):
        real = writer.omp_sample
        def during(*args):
            first = real(*args)
            self.bind(1, self.session(OTHER), OTHER)
            return first
        with patch.object(writer, "omp_sample", side_effect=during):
            self.assertEqual(self.capture()[0][6], "unresolved")

    def test_manual_outside_daemon_and_subagent(self):
        self.bindings[101] = None
        self.bind(1, self.file)
        self.assertEqual(api.live(101, "pts/1", 101, None)["id"], SID)
        self.assertEqual(self.capture()[0][6], "unresolved")
        self.processes[300] = writer.Process(300, 1, 300, 0, "S", "??", "omp")
        self.processes[301] = writer.Process(301, 101, 301, 301, "S", "pts/5", "omp")
        self.assertEqual(set(writer.outside_terminals(self.processes, [])), {101})
        self.assertEqual(writer.outside_terminals(self.processes, [[100, "/dev/pts/1"]]), {})
        for args in ("daemon", "--mode rpc", "--no-session", "-p hello", "--agent-id child"):
            self.assertIsNone(writer.terminal_arguments("omp", "omp " + args))
        self.assertEqual(writer.terminal_arguments("omp", "omp --resume " + SID), "")

    def test_refuse_replaced_missing_moved_sibling_and_symlink(self):
        row, = self.capture()
        data = self.file.read_bytes()
        sibling = self.session(OTHER, continuationOf=SID)
        def refuse():
            for cold in (False, True):
                with self.assertRaises(writer.SnapshotError):
                    writer.validate_recovery(self.document(row), "codex", cold=cold)
        refuse()
        sibling.write_bytes(b"{" * 65537)
        refuse()
        sibling.unlink()
        self.file.rename(sibling)
        refuse()
        self.file.symlink_to(sibling)
        refuse()
        self.file.unlink()
        self.file.write_bytes(data)
        refuse()
        self.assertEqual(self.capture()[0][6], "unresolved")
        self.file.write_text('{"type":"session","version":2}\n')
        self.bind(1, self.file)
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_untrusted_shell_column_is_never_replayed(self):
        row, = self.capture()
        for bad in (row[7] + " ; evil", "omp --continue", row[7].replace(SID, OTHER, 1),
                    row[7].replace(".omp/", ".omp/../.omp/"), row[7].replace("omp --", "omp --profile ultra2 --"),
                    row[7].replace("--resume", "--restore"), "omp --session-id " + SID, "omp '"):
            with self.assertRaises(writer.SnapshotError):
                writer.validate_recovery(self.document(row[:7] + [bad] + row[8:]), "codex")
        self.assertEqual(writer.parse_snapshot_rows(self.document(row[:8]))[0], row[:8])
        with self.assertRaises(writer.SnapshotError):
            writer.validate_recovery(self.document(row).replace("\texact\t", "\npicker\t"), "codex")

    def test_symlink_private_permissions_and_atomic_publication(self):
        path = self.state / "101.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        saved = path.read_bytes()
        with patch("os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                api.replace(path, {})
        self.assertEqual(path.read_bytes(), saved)
        self.assertEqual(list(self.state.iterdir()), [path])
        path.chmod(0o644)
        self.assertEqual(self.capture()[0][6], "unresolved")
        path.unlink()
        path.symlink_to(self.file)
        with self.assertRaises(ValueError):
            self.bind(1, self.file)
        self.assertEqual(self.capture()[0][6], "unresolved")

    def test_duplicate_owner_before_launch_and_positive_post_launch_check(self):
        row, = self.capture()
        command = writer.omp_resume(row[7], self.cwd, SID)[0]
        with patch.dict(api.no_other_owner.__globals__, capture=lambda _: "101 pts/1 /bin/omp\n"):
            with self.assertRaises(writer.SnapshotError):
                writer.omp_launch_check(command, self.cwd)
            self.assertIsNone(api.no_other_owner(OTHER))
        writer.verify_omp_launch(command, self.cwd, "%1", SERVER)
        self.bind(1, self.session(OTHER), OTHER)
        with self.assertRaises(writer.SnapshotError):
            writer.verify_omp_launch(command, self.cwd, "%1", SERVER)

    def test_manual_sidecar_does_not_need_live_tt_or_old_path(self):
        row, = self.capture()
        command = writer.omp_resume(row[7], self.cwd, SID)[0]
        shell = writer.recovery_shell_command(command)[-1]
        self.assertEqual(shlex.split(shell)[0], str(BIN / "tt-omp-session"))
        home = self.home
        lib = home / ".local/lib/omp-dotfiles"
        lib.mkdir(parents=True)
        for name in ("tt", "tt-codex-snapshot-writer", "tt-omp-session"):
            shutil.copy2(BIN / name, lib / name)
        shared = self.state.parent / "codex-cockpit.tsv"
        shared.write_text("keep shared state")
        source = self.state.parent / "history/omp-cockpit/test.tsv"
        source.parent.mkdir(parents=True)
        source.write_text(self.document(row))
        def run(*args, ok=True):
            result = subprocess.run([BIN / "tt-omp", *args], env=self.env,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode == 0, ok, result.stderr)
            return result.stdout
        self.assertEqual(run("history").strip(), str(source))
        self.assertIn("omp --resume", run("preview", source))
        preview = run("restore", row[0], source)
        self.assertIn(SID, preview)
        self.assertIn("reviewed-sha256=", preview)
        run("restore", "fixture:1.2", source, ok=False)
        run("restore", row[0], shared, ok=False)
        run("restore", row[0], source, "--execute", "stale", ok=False)
        self.assertEqual(source.read_text(), self.document(row))
        self.assertEqual(shared.read_text(), "keep shared state")
        fake = lib / "tt-codex-snapshot-writer"
        fake.write_text('#!/bin/sh\n[ "$TT_SNAPSHOT_HISTORY_MAX" = "-1" ] && echo "captured" > "$1"\n')
        self.assertEqual(run("save").strip(), str(self.state.parent / "omp-cockpit.tsv"))
        self.assertEqual((self.state.parent / "omp-cockpit.tsv").read_text(), "captured\n")
        self.assertEqual(shared.read_text(), "keep shared state")

    def test_preview_dry_run_and_omp_topology_gate(self):
        row, = self.capture()
        source = self.home / "fixture.tsv"
        source.write_text(self.document(row))
        for args in (["restore-preview", source], ["codex-restore", "all", source]):
            result = subprocess.run([BIN / "tt", *args], env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("omp --resume", result.stdout)
        result = subprocess.run([BIN / "tt", "topology-authorize", "create", "fixture"],
                                env=dict(self.env, PI_SESSION_ID=SID), capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("TT_OPERATOR_TMUX_SCOPE", result.stderr)
        self.assertEqual(source.read_text(), self.document(row))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Fixture-only snapshot and recovery checks; run in the reviewed test sandbox."""

import contextlib
import copy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import select
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import termios
import textwrap
import time
import unittest
from collections import defaultdict
from unittest.mock import Mock, patch

from tt_menu_test import MenuTests

REPO = pathlib.Path(__file__).resolve().parents[1]
LOADER = importlib.machinery.SourceFileLoader("tt_snapshot_writer", str(REPO / "bin/tt-codex-snapshot-writer"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
writer = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = writer
LOADER.exec_module(writer)
SID = "11111111-1111-1111-1111-111111111111"
OTHER_SID = "22222222-2222-2222-2222-222222222222"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = pathlib.Path(self.temporary.name)
        self.cwd = self.root / "work with spaces"
        self.cwd.mkdir()
        self.source = self.root / "snapshot.tsv"
        self.state = self.root / "state"
        self.server = {"host": "fixture", "uid": os.getuid(), "socket": "/fixture/socket",
                       "device": 1, "inode": 2, "process": {"pid": 100, "start": "3"}}
        self.identity = {"version": 1, "server": self.server, "panes": {
            "cockpit:1.1": {"session": "$1", "window": "@2", "pane": "%3",
                            "pid": 200, "dead": "1", "process": None},
        }}
        self.env = {
            "PATH": "/usr/bin:/bin", "HOME": str(self.root / "home"),
            "XDG_STATE_HOME": str(self.state), "XDG_CONFIG_HOME": str(self.root / "config"),
            "CODEX_HOME": str(self.root / "codex"), "TT_LOGIN_SHELL": "/bin/sh",
            "TT_TMUX_BIN": "/usr/bin/false", "LC_ALL": "C.UTF-8",
        }
        pathlib.Path(self.env["HOME"]).mkdir()
        self.patch("STATE_HOME", self.state)
        self.patch("LOCK_PATH", self.state / "tt/codex-cockpit.lock")
        self.patch("OUTPUT", self.source)
        self.patch("DEADLINE", time.monotonic() + 30)

    def patch(self, name, value):
        operation = patch.object(writer, name, value)
        operation.start()
        self.addCleanup(operation.stop)

    def row(self, **changes):
        row = {"target": "cockpit:1.1", "kind": "codex", "cwd": str(self.cwd),
               "title": "worker", "current": "codex", "sid": SID, "status": "exact",
               "command": "never execute this; touch /unsafe"}
        row.update(changes)
        return list(row.values())

    def document(self, rows=None, identity=True):
        text = ""
        if identity:
            text += "# restore-identity\t" + json.dumps(self.identity) + "\n"
        text += "".join("\t".join(row) + "\n" for row in (rows or [self.row()]))
        self.source.write_text(text)
        return text


class MarkerSnapshotTests(Fixture):
    def marked_document(self, rows=None, colors=None):
        rows = rows or [self.row()]
        colors = colors or {row[0]: "green" for row in rows}
        return writer.marker_header(rows, colors) + self.document(rows)

    def test_marker_metadata_roundtrips_and_rejects_identity_drift(self):
        for color in ("default", "amber", "green", "blue", "violet", "cyan", "dim"):
            text = self.marked_document(colors={"cockpit:1.1": color})
            self.assertEqual(writer.saved_markers(text), {"cockpit:1.1": color})
            for old, new in ((SID, OTHER_SID), (str(self.cwd), str(self.root))):
                lines = text.splitlines(keepends=True)
                lines[-1] = lines[-1].replace(old, new)
                with self.assertRaises(writer.SnapshotError):
                    writer.validate_recovery("".join(lines), "codex")
        self.assertIsNone(writer.saved_markers(self.document()))

    def test_bad_or_incomplete_markers_fail_before_recovery_authorization(self):
        text = self.marked_document()
        for broken in (text.replace('"green"', '"red"'),
                       text.replace('"version": 1', '"version": 2'),
                       text + text.splitlines(keepends=True)[0],
                       text + "\t".join(self.row(target="cockpit:1.2", sid=OTHER_SID)) + "\n"):
            with self.subTest(broken=broken), patch.object(writer, "run") as run:
                self.source.write_text(broken)
                with self.assertRaises(writer.SnapshotError):
                    writer.recover_cold("codex", self.source, "cockpit", "1")
                run.assert_not_called()

    def test_frozen_selection_retains_bound_markers_including_explicit_default(self):
        rows = [self.row(), self.row(target="other:1.1", sid=OTHER_SID)]
        text = self.marked_document(rows, {"cockpit:1.1": "default", "other:1.1": "amber"})
        identity = json.loads(json.dumps(self.identity))
        identity["server"].update(host=os.uname().nodename, uid=os.getuid())
        text = text.replace(json.dumps(self.identity), json.dumps(identity))
        self.source.write_text(text)
        frozen = pathlib.Path(writer.freeze_recovery("codex", self.source, "cockpit"))
        self.assertEqual(writer.saved_markers(frozen.read_text()), {"cockpit:1.1": "default"})
        self.assertEqual(self.source.read_text(), text)

    def test_marker_collection_requires_exact_pane_and_cwd(self):
        self.identity["panes"]["cockpit:1.1"]["dead"] = "0"
        record = f"cockpit:1.1\t%3\t{self.cwd}\tgreen\n"
        with patch.object(writer, "run", return_value=record):
            self.assertEqual(writer.collect_markers([self.row()], self.identity),
                             {"cockpit:1.1": "green"})
        for broken in (record.replace("%3", "%4"), record.replace(str(self.cwd), str(self.root)),
                       record + record, record.replace("green", "invalid")):
            with patch.object(writer, "run", return_value=broken), self.assertRaises(writer.SnapshotError):
                writer.collect_markers([self.row()], self.identity)


    def test_freeze_keeps_unresolved_markers_bound_to_normalized_shell(self):
        rows = [self.row(sid="", status="unresolved")]
        self.source.write_text(writer.marker_header(rows, {rows[0][0]: "violet"}) +
                               self.document(rows, identity=False))
        frozen = pathlib.Path(writer.freeze_recovery("codex", self.source, "cockpit"))
        self.assertEqual(writer.parse_snapshot_rows(frozen.read_text())[0][1], "shell")
        self.assertEqual(writer.saved_markers(frozen.read_text()), {"cockpit:1.1": "violet"})

    def test_linked_physical_panes_cannot_have_conflicting_colors(self):
        self.identity["panes"]["other:1.1"] = copy.deepcopy(self.identity["panes"]["cockpit:1.1"])
        self.identity["panes"]["other:1.1"]["session"] = "$2"
        rows = [self.row(), self.row(target="other:1.1")]
        text = self.marked_document(rows, {"cockpit:1.1": "green", "other:1.1": "blue"})
        with self.assertRaisesRegex(writer.SnapshotError, "linked pane markers"):
            writer.saved_markers(text)


class MarkerRestoreTests(Fixture):
    def setUp(self):
        super().setUp()
        self.source.write_text(writer.marker_header([self.row()], {"cockpit:1.1": "green"}) +
                               self.document())
        self.current = copy.deepcopy(self.identity)
        self.current["panes"]["cockpit:8.2"] = self.current["panes"].pop("cockpit:1.1")
        self.current["panes"]["cockpit:8.2"].update(dead="0", process={"pid": 200, "uid": os.getuid(), "start": "3"})
        self.live = self.row(target="cockpit:8.2")
        self.colors = {"cockpit:8.2": "default"}
        self.calls = []

    def observed_state(self):
        return self.current, [self.live], dict(self.colors)

    def fake_run(self, args, **kwargs):
        self.calls.append(args)
        if args[1:3] == ["marker", "set"]:
            self.colors[self.live[0]] = args[4]
        return ""

    def restore(self, mode="--preview"):
        with patch.object(writer, "marker_restore_state", side_effect=self.observed_state), \
             patch.object(writer, "restore_identity", return_value=self.current), \
             patch.object(writer, "run", side_effect=self.fake_run), \
             contextlib.redirect_stdout(io.StringIO()) as output:
            writer.restore_markers(self.source, "cockpit", mode)
        return output.getvalue()

    def test_preview_is_read_only_and_execute_matches_moved_uuid(self):
        self.assertIn("cockpit:1.1\tcockpit:8.2\tgreen\twould restore", self.restore())
        self.assertEqual(self.calls, [])
        self.restore("--execute")
        self.assertEqual([args[1:] for args in self.calls],
                         [["marker", "set", "%3", "green"], ["marker", "verify", "%3", "green"]])

    def test_newer_amber_color_and_saved_default_never_clear_live_markers(self):
        self.colors[self.live[0]] = "amber"
        self.assertIn("current amber; preserved", self.restore("--execute"))
        self.assertEqual(self.calls, [])
        self.source.write_text(writer.marker_header([self.row()], {"cockpit:1.1": "default"}) +
                               self.document())
        self.restore("--execute")
        self.assertEqual(self.calls, [])

    def test_cwd_drift_other_session_and_unknown_uuid_are_skipped(self):
        for changes in ({"cwd": str(self.root)}, {"target": "outside:8.2"}, {"sid": OTHER_SID}):
            self.live = self.row(target="cockpit:8.2")
            for key, value in changes.items():
                self.live[{"target": 0, "cwd": 2, "sid": 5}[key]] = value
            self.current["panes"][self.live[0]] = self.current["panes"]["cockpit:8.2"]
            self.colors[self.live[0]] = "default"
            self.assertIn("no exact live match", self.restore("--execute"))
            self.assertEqual(self.calls, [])

    def test_stale_identity_or_color_stops_before_set(self):
        initial = self.observed_state()
        changed = (self.current, [self.live], {self.live[0]: "amber"})
        with patch.object(writer, "marker_restore_state", side_effect=[initial, changed]), \
             patch.object(writer, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(writer.SnapshotError, "stale"):
                writer.restore_markers(self.source, "cockpit", "--execute")
            run.assert_not_called()

    def test_duplicate_live_uuid_in_distinct_panes_refuses_all_writes(self):
        second = self.row(target="cockpit:8.3")
        current = copy.deepcopy(self.current)
        current["panes"][second[0]] = dict(current["panes"][self.live[0]], pane="%4")
        with patch.object(writer, "marker_restore_state", return_value=(
                current, [self.live, second], {self.live[0]: "default", second[0]: "default"})), \
             patch.object(writer, "run") as run, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(writer.SnapshotError, "ambiguous live UUID"):
                writer.restore_markers(self.source, "cockpit", "--execute")
            run.assert_not_called()

    def test_legacy_missing_marker_map_refuses_without_live_reads(self):
        self.document()
        with patch.object(writer, "marker_restore_state") as state:
            with self.assertRaisesRegex(writer.SnapshotError, "legacy snapshot"):
                writer.restore_markers(self.source, "cockpit", "--preview")
            state.assert_not_called()


class ParserTests(Fixture):
    def test_eight_and_ten_columns_are_accepted_without_replaying_commands(self):
        for suffix in ([], ["running", ""], ["exited", "137"]):
            with self.subTest(suffix=suffix):
                row = writer.validate_recovery(
                    self.document([self.row() + suffix]), "codex"
                )[0]
                self.assertEqual(row[7], f"codex resume --no-alt-screen {SID}")
                self.assertEqual(len(row), 8 + len(suffix))

    def test_malformed_eight_and_ten_column_rows_are_rejected(self):
        cases = [
            self.row(sid="not-a-uuid"), self.row(kind="unknown"),
            self.row(status="unresolved"), self.row(kind="shell"),
            self.row(target="cockpit:01.1"),
            self.row() + ["exited"], self.row() + ["running", "", "extra"],
            self.row() + ["unknown", ""], self.row() + ["shell", ""],
            self.row() + ["running", "1"], self.row() + ["exited", "-1"],
            self.row() + ["exited", "256"], self.row() + ["exited", "01"],
            self.row() + ["exited", "1; touch /unsafe"],
        ]
        for row in cases:
            with self.subTest(row=row), self.assertRaises(writer.SnapshotError):
                writer.validate_recovery(self.document([row]), "codex")

    def test_unselected_picker_metadata_allows_exact_selection(self):
        for suffix in ([], ["running", ""]):
            for kind in ("codex", "claude"):
                with self.subTest(columns=8 + len(suffix), kind=kind):
                    text = self.document([
                        self.row() + suffix,
                        self.row(target="cockpit:1.2", kind=kind, sid="", status="picker") + suffix,
                    ])
                    rows = writer.validate_recovery(text, "codex", "pane", "cockpit:1.1")
                    self.assertEqual(len(rows), 1)
                    self.assertEqual(rows[0][5], SID)
                    self.assertEqual(rows[0][7], f"codex resume --no-alt-screen {SID}")

    def test_selected_picker_metadata_is_never_executable(self):
        for suffix in ([], ["running", ""]):
            for cold in (False, True):
                text = self.document([
                    self.row(),
                    self.row(target="cockpit:1.2", sid="", status="picker") + suffix,
                ])
                with self.subTest(columns=8 + len(suffix), cold=cold), patch.object(
                    writer, "run"
                ) as run, self.assertRaisesRegex(writer.SnapshotError, "exact saved UUID"):
                    writer.validate_recovery(text, "codex", "pane", "cockpit:1.2", cold=cold)
                run.assert_not_called()

    def test_unselected_picker_still_validates_all_rows(self):
        picker = self.row(target="cockpit:1.2", sid="", status="picker")
        malformed = [
            self.row(target="cockpit:1.2", sid=OTHER_SID, status="picker"),
            self.row(target="cockpit:1.2", sid="bad-uuid", status="picker"),
            self.row(target="cockpit:1.2", kind="shell", sid="", status="picker"),
            self.row(target="cockpit:01.2", sid="", status="picker"),
        ]
        for suffix in ([], ["running", ""]):
            for row in malformed:
                with self.subTest(row=row, suffix=suffix), self.assertRaises(writer.SnapshotError):
                    writer.validate_recovery(
                        self.document([self.row(), row + suffix]), "codex", "pane", "cockpit:1.1"
                    )
        for row in (picker + ["running"], picker + ["running", "1"],
                    picker + ["exited", "bad"], picker + ["running", "", "extra"]):
            with self.subTest(row=row), self.assertRaises(writer.SnapshotError):
                writer.validate_recovery(
                    self.document([self.row(), row]), "codex", "pane", "cockpit:1.1"
                )

    def test_empty_fields_are_preserved(self):
        self.assertEqual(writer.parse_tsv("a\t\tc\t\t\n", (5,)), [["a", "", "c", "", ""]])

    def test_reserved_and_malformed_fields_are_rejected(self):
        for text in ("a\tb\n", "a\tb\tc\td\te\textra\n", "a\tb\tc\td\t\x1c\n",
                     "a\tb\tc\td\tbad\rvalue\n", "a\tb\tc\td\tbad\0value\n"):
            with self.subTest(text=repr(text)), self.assertRaises(writer.SnapshotError):
                writer.parse_tsv(text, (5,))

    def test_resume_is_built_from_exact_uuid_not_shell_column(self):
        rows = writer.validate_recovery(self.document(), "codex")
        self.assertEqual(rows[0][7], f"codex resume --no-alt-screen {SID}")

    def test_cold_unresolved_entries_are_labeled_shells_without_commands(self):
        for kind in ("codex", "claude", "shell"):
            row = self.row(kind=kind, sid="", status="unresolved")
            with self.subTest(kind=kind):
                restored = writer.validate_recovery(self.document([row]), "codex", cold=True)[0]
                self.assertEqual(restored[1], "shell")
                self.assertIn("unresolved", restored[3])
                self.assertEqual(restored[7], "")
                if kind != "shell":
                    with self.assertRaises(writer.SnapshotError):
                        writer.validate_recovery(self.document([row]), "codex")

    def test_cold_snapshot_retains_only_validated_original_launch_flags(self):
        command = f"cd {writer.shlex.quote(str(self.cwd))} && codex resume --dangerously-bypass-approvals-and-sandbox --no-alt-screen {SID}"
        restored = writer.validate_recovery(
            self.document([self.row(command=command)]), "codex", cold=True
        )[0]
        self.assertEqual(restored[7], f"codex resume --dangerously-bypass-approvals-and-sandbox --no-alt-screen {SID}")
        for unsafe in (command + "; touch /unsafe", command.replace(SID, OTHER_SID)):
            restored = writer.validate_recovery(
                self.document([self.row(command=unsafe)]), "codex", cold=True
            )[0]
            self.assertEqual(restored[7], f"codex resume --no-alt-screen {SID}")

    def test_ambiguous_and_duplicate_records_fail_whole_selection(self):
        cases = [
            [self.row(sid=""), self.row(target="cockpit:1.2", sid=OTHER_SID)],
            [self.row(), self.row()],
            [self.row(), self.row(target="cockpit:1.2")],
            [self.row(), self.row(target="cockpit:1.2", sid=OTHER_SID, status="unresolved")],
            [self.row(sid=SID + "; false")],
            [self.row(cwd=str(self.root / "missing"))],
        ]
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(writer.SnapshotError):
                writer.validate_recovery(self.document(rows), "codex")

    def test_claude_requires_exact_uuid(self):
        self.assertEqual(
            writer.validate_recovery(self.document([self.row(kind="claude")]), "codex")[0][7],
            f"claude --resume {SID}",
        )
        with self.assertRaises(writer.SnapshotError):
            writer.validate_recovery(self.document([self.row(kind="claude", sid="", status="resume")]), "codex")

    def test_manifest_commands_are_normalized_or_refused(self):
        command, session_id = writer.manifest_resume_command(
            f"codex resume --dangerously-bypass-approvals-and-sandbox --no-alt-screen {SID}"
        )
        self.assertEqual(command, f"codex resume --dangerously-bypass-approvals-and-sandbox --no-alt-screen {SID}")
        self.assertEqual(session_id, SID)
        for command in ("codex", "codex resume --last", "claude resume",
                        f"codex resume {SID}; touch /unsafe", "printf ready"):
            with self.subTest(command=command), self.assertRaises(writer.SnapshotError):
                writer.manifest_resume_command(command)

    def test_agent_empty_title_and_command_are_not_shifted(self):
        text = f"factory2\t1\t{self.cwd}\t\t\n"
        rows = writer.validate_recovery(text, "agents", cold=True)
        self.assertEqual(rows[0], ["factory2", "1", str(self.cwd), "", ""])

    def test_freeze_keeps_both_schema_inputs_outside_retention(self):
        for schema, text, selector in (
            ("codex", self.document(identity=False), "cockpit"),
            ("agents", f"factory2\t1\t{self.cwd}\t\tcodex resume {SID}\n", "factory2"),
        ):
            self.source.write_text(text)
            with patch.object(writer, "run", return_value="ext2/ext3\n"):
                frozen = pathlib.Path(writer.freeze_recovery(schema, self.source, selector))
            self.source.write_text("replacement\n")
            self.assertIn(SID, frozen.read_text())
            self.assertNotIn("replacement", frozen.read_text())
            self.assertEqual(frozen.stat().st_mode & 0o777, 0o400)
            self.assertEqual(frozen.parent, self.state / "tt/recovery-inputs")

    def test_ram_backed_freeze_fails_before_server_lookup(self):
        self.document(identity=False)
        with patch.object(writer.sys, "platform", "linux"), patch.object(
            writer, "run", return_value="tmpfs\n"
        ) as run, self.assertRaises(writer.SnapshotError):
            writer.freeze_recovery("codex", self.source, "cockpit")
        self.assertEqual(run.call_args.args[0][0], "stat")

    def test_startup_environment_validates_private_disk_scratch(self):
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            writer, "run", return_value="ext2/ext3\n"
        ):
            arguments = writer.recovery_environment()
        scratch = pathlib.Path(self.env["HOME"]) / ".cache/cockpit-tmp"
        self.assertEqual(scratch.stat().st_mode & 0o777, 0o700)
        self.assertIn(f"TMPDIR={scratch}", arguments)
        self.assertIn(f"PATH={self.env['HOME']}/.local/bin:{self.env['HOME']}/bin:"
                      f"{self.env['HOME']}/.local/share/pnpm:/usr/bin:/bin", arguments)
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            writer.sys, "platform", "linux"
        ), patch.object(writer, "run", return_value="tmpfs\n"), self.assertRaises(writer.SnapshotError):
            writer.recovery_environment()
        scratch.chmod(0o755)
        with patch.dict(os.environ, self.env, clear=True), patch.object(
            writer, "run"
        ) as run, self.assertRaises(writer.SnapshotError):
            writer.recovery_environment()
        run.assert_not_called()

    def test_noncanonical_coordinates_fail_before_any_cold_server_lookup(self):
        for target in ("cockpit:01.01", "cockpit:01.1", "cockpit:1.01", "cockpit:1.+1"):
            self.document([self.row(), self.row(target=target, sid=OTHER_SID)], identity=False)
            with self.subTest(target=target), patch.object(
                writer, "run"
            ) as run, self.assertRaises(writer.SnapshotError):
                writer.recover_cold("codex", self.source, "cockpit", "0")
            run.assert_not_called()

    def test_cold_grid_bounds_fail_before_any_server_lookup(self):
        for target in ("cockpit:0.1", "cockpit:100.1", "cockpit:999999.1",
                       "cockpit:6.0", "cockpit:6.7"):
            self.document([self.row(), self.row(target=target, sid=OTHER_SID)], identity=False)
            with self.subTest(target=target), patch.object(
                writer, "run"
            ) as run, self.assertRaisesRegex(writer.SnapshotError, "outside the recovery grid"):
                writer.recover_cold("codex", self.source, "cockpit", "0")
            run.assert_not_called()


class ColdHostTests(Fixture):
    def setUp(self):
        super().setUp()
        self.platform = patch.object(writer.sys, "platform", "darwin")
        self.platform.start()
        self.addCleanup(self.platform.stop)
        self.uname = patch.object(writer.os, "uname", return_value=os.uname_result(
            ("Darwin", "dynamic.example", "", "", "")
        ))
        self.uname.start()
        self.addCleanup(self.uname.stop)

    def test_exact_host_does_not_need_scutil(self):
        self.server["host"] = "dynamic.example"
        self.document()
        with patch.object(writer, "run") as run:
            writer.freeze_recovery("codex", self.source, "cockpit")
        run.assert_not_called()

    def test_stable_mac_host_freezes_without_changing_source(self):
        self.server["host"] = "Fixture-Mac.local"
        original = self.document()
        with patch.object(writer, "run", return_value="Fixture-Mac\n") as run:
            frozen = pathlib.Path(writer.freeze_recovery("codex", self.source, "cockpit"))
        run.assert_called_once_with(["/usr/sbin/scutil", "--get", "LocalHostName"])
        self.assertEqual(self.source.read_text(), original)
        self.assertIn(f"codex resume --no-alt-screen {SID}", frozen.read_text())
        self.assertEqual(frozen.stat().st_mode & 0o777, 0o400)

    def test_different_host_or_user_refuses_before_freezing(self):
        for host, uid in (("Other-Mac.local", os.getuid()),
                          ("Fixture-Mac.local", os.getuid() + 1),
                          ("dynamic.example", os.getuid() + 1)):
            self.server.update(host=host, uid=uid)
            self.document()
            with self.subTest(host=host, uid=uid), patch.object(
                writer, "run", return_value="Fixture-Mac\n"
            ) as run, self.assertRaises(writer.SnapshotError):
                writer.freeze_recovery("codex", self.source, "cockpit")
            if uid != os.getuid():
                run.assert_not_called()
            self.assertFalse(self.state.exists())

    def test_invalid_stable_name_refuses_before_freezing(self):
        for name in ("", "\n", "Fixture-Mac.local", " Fixture-Mac", "Fixture Mac",
                     "Fixture\nMac", "-Fixture", "Fixture-", "a" * 64, "Fïxture"):
            self.server["host"] = name.rstrip("\n") + ".local"
            self.document()
            with self.subTest(name=name), patch.object(
                writer, "run", return_value=name
            ), self.assertRaises(writer.SnapshotError):
                writer.freeze_recovery("codex", self.source, "cockpit")
            self.assertFalse(self.state.exists())

    def test_missing_scutil_refuses_before_freezing(self):
        self.server["host"] = "Fixture-Mac.local"
        self.document()
        with patch.object(writer.subprocess, "Popen", side_effect=FileNotFoundError), self.assertRaises(
            writer.SnapshotError
        ):
            writer.freeze_recovery("codex", self.source, "cockpit")
        self.assertFalse(self.state.exists())

    def test_scutil_error_and_timeout_refuse_before_freezing(self):
        self.server["host"] = "Fixture-Mac.local"
        self.document()
        for timeout in (False, True):
            with self.subTest(timeout=timeout), patch.object(writer.subprocess, "Popen") as popen:
                process = popen.return_value
                process.returncode = 1
                process.communicate.return_value = ("Fixture-Mac\n", None)
                if timeout:
                    process.communicate.side_effect = subprocess.TimeoutExpired("scutil", 5)
                with self.assertRaises(writer.SnapshotError):
                    writer.freeze_recovery("codex", self.source, "cockpit")
                self.assertLessEqual(process.communicate.call_args.kwargs["timeout"],
                                     writer.COMMAND_TIMEOUT_SECONDS)
            self.assertFalse(self.state.exists())

    def test_linux_does_not_accept_mac_alias(self):
        self.server["host"] = "Fixture-Mac.local"
        self.document()
        with patch.object(writer.sys, "platform", "linux"), patch.object(
            writer, "run"
        ) as run, self.assertRaises(writer.SnapshotError):
            writer.freeze_recovery("codex", self.source, "cockpit")
        run.assert_not_called()
        self.assertFalse(self.state.exists())

    def test_linux_exact_host_keeps_existing_disk_check(self):
        self.server["host"] = "dynamic.example"
        self.document()
        with patch.object(writer.sys, "platform", "linux"), patch.object(
            writer, "run", return_value="ext2/ext3\n"
        ) as run:
            writer.freeze_recovery("codex", self.source, "cockpit")
        run.assert_called_once_with(["stat", "-f", "-c", "%T", str(self.state / "tt/recovery-inputs")])

    def test_live_restore_keeps_exact_host_identity(self):
        self.server["host"] = "Fixture-Mac.local"
        self.document()
        current = copy.deepcopy(self.identity)
        current["server"]["host"] = "dynamic.example"
        with patch.object(writer, "restore_identity", return_value=current), patch.object(
            writer, "run"
        ) as run, self.assertRaises(writer.SnapshotError):
            writer.restore_dead(self.source, "all", "")
        run.assert_not_called()


class RecoveryTests(Fixture):
    def setUp(self):
        super().setUp()
        self.patch("recovery_environment", lambda: ["-e", f"TMPDIR={self.cwd}"])

    def test_dead_restore_applies_snapshot_marker_before_agent_start(self):
        self.source.write_text(writer.marker_header([self.row()], {"cockpit:1.1": "green"}) +
                               self.document())
        with patch.object(writer, "restore_identity", return_value=self.identity), \
             patch.object(writer, "live_session_evidence", return_value={}), \
             patch.object(writer, "run", return_value="") as run, \
             contextlib.redirect_stdout(io.StringIO()):
            writer.restore_dead(self.source, "all", "")
        calls = [item.args[0] for item in run.call_args_list]
        setting = next(i for i, args in enumerate(calls) if args[1:3] == ["marker", "set"])
        verification = next(i for i, args in enumerate(calls) if args[1:3] == ["marker", "verify"])
        launch = next(i for i, args in enumerate(calls) if args[1] == "respawn-pane")
        self.assertLess(setting, verification)
        self.assertLess(verification, launch)

    def test_cold_snapshot_lock_contention_never_calls_tmux(self):
        with patch.object(writer, "acquire_snapshot_lock", return_value=None), patch.object(
            writer, "run"
        ) as run, self.assertRaisesRegex(writer.SnapshotError, "snapshot collection is busy"):
            writer.recover_cold("codex", self.source, "cockpit", "0")
        run.assert_not_called()

    def test_cold_missing_pane_index_fails_before_authorization(self):
        self.document([self.row(), self.row(target="cockpit:1.3", sid=OTHER_SID)], identity=False)
        with patch.object(writer, "run") as run, self.assertRaisesRegex(
            writer.SnapshotError, "contiguous saved pane indices"
        ):
            writer.recover_cold("codex", self.source, "cockpit", "0")
        run.assert_not_called()

    def execute(self, identities=None, live=None):
        with patch.object(writer, "restore_identity", side_effect=identities or [
            copy.deepcopy(self.identity), copy.deepcopy(self.identity)
        ]), patch.object(writer, "build_rows", return_value=live or []), patch.object(
            writer, "run", return_value=""
        ) as run, contextlib.redirect_stdout(io.StringIO()):
            writer.restore_dead(self.source, "all", "")
        return run

    def test_dead_restore_has_no_force_or_ui_commands(self):
        self.document()
        run = self.execute()
        self.assertEqual(run.call_count, 1)
        args = run.call_args.args[0]
        self.assertEqual(args[1:4], ["respawn-pane", "-t", "%3"])
        self.assertNotIn("-k", args)
        self.assertLess(args.index(f"TMPDIR={self.cwd}"), args.index("/bin/sh"))
        self.assertEqual(args[args.index("/bin/sh") - 5:args.index("/bin/sh")],
                         ["env", "-u", "NO_COLOR", "-u", "TERMINFO"])
        self.assertIn(f"codex resume --no-alt-screen {SID}", args[-1])
        self.assertNotIn("unsafe", args[-1])

    def test_legacy_is_preview_only(self):
        self.document(identity=False)
        with patch.object(writer, "run") as run, self.assertRaises(writer.SnapshotError):
            writer.restore_dead(self.source, "all", "")
        run.assert_not_called()

    def test_wrong_host_socket_server_and_reused_coordinates_refuse(self):
        self.document()
        for section, key, value in (
            ("server", "host", "elsewhere"), ("server", "inode", 9),
            ("server", "uid", -1), ("pane", "pane", "%99"), ("pane", "pid", 999),
            ("pane", "window", "@99"), ("pane", "session", "$99"),
            ("pane", "process", {"pid": 200, "uid": os.getuid(), "start": "reused"}),
        ):
            changed = copy.deepcopy(self.identity)
            destination = changed["server"] if section == "server" else changed["panes"]["cockpit:1.1"]
            destination[key] = value
            with self.subTest(key=key), self.assertRaises(writer.SnapshotError):
                self.execute(identities=[changed])

    def test_live_shell_and_unresolved_agent_are_never_replaced(self):
        self.document()
        live = copy.deepcopy(self.identity)
        live["panes"]["cockpit:1.1"]["dead"] = "0"
        for rows in ([], [self.row(status="unresolved", sid="")]):
            with self.subTest(rows=rows), self.assertRaises(writer.SnapshotError):
                self.execute(identities=[live], live=rows)

    def test_rerun_skips_exact_live_session_but_rejects_duplicate_elsewhere(self):
        self.document()
        live = copy.deepcopy(self.identity)
        live["panes"]["cockpit:1.1"].update(pid=201, dead="0")
        run = self.execute(identities=[live, live], live=[self.row()])
        run.assert_not_called()
        with self.assertRaises(writer.SnapshotError):
            self.execute(live=[self.row(target="cockpit:2.1")])

    def test_complete_preflight_prevents_partial_restore_on_invalid_second_row(self):
        self.document([self.row(), self.row(target="cockpit:1.2", sid=OTHER_SID)])
        with patch.object(writer, "restore_identity", return_value=self.identity), patch.object(
            writer, "build_rows", return_value=[]
        ), patch.object(writer, "run") as run, self.assertRaises(writer.SnapshotError):
            writer.restore_dead(self.source, "all", "")
        run.assert_not_called()

    def test_last_moment_identity_change_stops_batch(self):
        self.document()
        changed = copy.deepcopy(self.identity)
        changed["panes"]["cockpit:1.1"]["dead"] = "0"
        with self.assertRaises(writer.SnapshotError):
            self.execute(identities=[self.identity, changed])

    def test_unresolved_agent_elsewhere_refuses_dead_target(self):
        self.document()
        with patch.object(writer, "restore_identity", return_value=self.identity), patch.object(
            writer, "build_rows",
            return_value=[self.row(target="unrelated:2.1", status="unresolved", sid="")],
        ), patch.object(writer, "run") as run, self.assertRaisesRegex(writer.SnapshotError, "unresolved"):
            writer.restore_dead(self.source, "all", "")
        run.assert_not_called()

    def test_uuid_and_unresolved_evidence_is_refreshed_immediately_before_execution(self):
        self.document()
        for late_row in (
            self.row(target="unrelated:2.1"),
            self.row(target="unrelated:2.1", status="unresolved", sid=""),
            self.row(),
        ):
            with self.subTest(row=late_row), patch.object(
                writer, "restore_identity", return_value=self.identity
            ), patch.object(writer, "build_rows", side_effect=[[], [late_row]]) as collect, patch.object(
                writer, "run"
            ) as run, self.assertRaises(writer.SnapshotError):
                writer.restore_dead(self.source, "all", "")
            self.assertEqual(collect.call_count, 2)
            run.assert_not_called()

    def test_tmux_active_pane_refusal_is_not_retried_with_force(self):
        self.document()
        with patch.object(writer, "restore_identity", return_value=self.identity), patch.object(
            writer, "build_rows", return_value=[]
        ), patch.object(writer, "run", side_effect=writer.SnapshotError("active")) as run:
            with self.assertRaises(writer.SnapshotError):
                writer.restore_dead(self.source, "all", "")
        self.assertEqual(run.call_count, 1)
        self.assertNotIn("-k", run.call_args.args[0])

    def test_cold_creation_uses_only_new_resources_and_exact_commands(self):
        self.source.write_text(f"factory2\t1\t{self.cwd}\tworker\tcodex resume {SID}\n")
        calls, panes = [], []

        def fake_run(args, **kwargs):
            calls.append(args)
            if args[1] == "list-sessions":
                return "unaffected\n"
            if "new-session" in args:
                panes.append("%1")
                return "$2\t@3\t%1\n"
            if args[1] == "display-message":
                return "0\n"
            if args[1] == "list-panes":
                return "\n".join(panes) + "\n"
            if args[1] == "split-window":
                pane = f"%{len(panes) + 1}"
                panes.append(pane)
                return pane + "\n"
            return ""

        def identity():
            return {"server": self.server, "panes": {
                f"factory2:1.{index}": {
                    "session": "$2", "window": "@3", "pane": pane,
                    "pid": 200 + index, "dead": "0", "process": {"start": str(index)},
                } for index, pane in enumerate(panes, 1)
            }}

        with patch.object(writer, "server_identity", return_value=self.server), patch.object(
            writer, "restore_identity", side_effect=identity
        ), patch.object(
            writer, "build_rows", return_value=[]
        ), patch.object(
            writer, "run", side_effect=fake_run
        ), contextlib.redirect_stdout(io.StringIO()) as output:
            writer.recover_cold("agents", self.source, "factory2", "1")
        self.assertEqual(len(panes), 1)
        self.assertTrue(pathlib.Path(output.getvalue().strip()).is_file())
        self.assertTrue(any("new-session" in args and SID in args[-1] for args in calls))
        for args in calls:
            if "new-session" in args or "split-window" in args:
                self.assertLess(args.index(f"TMPDIR={self.cwd}"), args.index("/bin/sh"))
                self.assertEqual(args[args.index("/bin/sh") - 5:args.index("/bin/sh")],
                                 ["env", "-u", "NO_COLOR", "-u", "TERMINFO"])
        self.assertFalse(any("respawn-pane" in args or "-k" in args or "-g" in args for args in calls))
        self.assertFalse(any("unaffected" in args for args in calls))
        self.assertEqual(calls[0][1:], ["topology-authorize", "recover", "factory2"])

    def test_cold_cockpit_preserves_saved_windows_and_exact_commands(self):
        for saved_windows in ([1], list(range(1, 7)), [99], [8], [9], [10], [11], [12]):
            with self.subTest(saved_windows=saved_windows):
                rows = []
                for window in saved_windows:
                    for pane in range(1, {8: 1, 9: 2, 10: 3, 11: 5, 12: 4}.get(window, 6) + 1):
                        values = {"target": f"cockpit:{window}.{pane}",
                                  "sid": f"11111111-1111-1111-1111-{window * 6 + pane:012d}"}
                        if window == 1 and pane <= 3:
                            values.update(kind="shell", sid="", status="shell")
                        rows.append(self.row(**values))
                self.document(rows, identity=False)
                calls, windows, commands = [], {}, {}

                def fake_run(args, **kwargs):
                    calls.append(args)
                    if args[1] == "list-sessions":
                        return "unaffected\n"
                    if "new-session" in args or args[1] == "new-window":
                        number = saved_windows[0] if "new-session" in args else int(args[args.index("-t") + 1].split(":")[1])
                        pane = f"%{len(commands) + 1}"
                        window = f"@{number}"
                        windows[window] = [pane]
                        commands[pane] = args[-1]
                        prefix = "$2\t" if "new-session" in args else ""
                        return f"{prefix}{window}\t{pane}\n"
                    if args[1] == "display-message":
                        return "1\n"
                    if args[1] == "list-panes":
                        return "\n".join(windows[args[args.index("-t") + 1]]) + "\n"
                    if args[1] == "split-window":
                        parent = args[args.index("-t") + 1]
                        panes = next(panes for panes in windows.values() if parent in panes)
                        pane = f"%{len(commands) + 1}"
                        panes.insert(panes.index(parent) + 1, pane)
                        commands[pane] = args[-1]
                        return pane + "\n"
                    return ""

                def identity():
                    return {"server": self.server, "panes": {
                        f"cockpit:{window[1:]}.{index}": {
                            "session": "$2", "window": window, "pane": pane,
                            "pid": 200 + int(pane[1:]), "dead": "0", "process": {"start": pane[1:]},
                        } for window, panes in windows.items() for index, pane in enumerate(panes, 1)
                    }}

                with patch.object(writer, "server_identity", return_value=self.server), patch.object(
                    writer, "restore_identity", side_effect=identity
                ), patch.object(writer, "build_rows", return_value=[]), patch.object(
                    writer, "run", side_effect=fake_run
                ), contextlib.redirect_stdout(io.StringIO()) as output:
                    writer.recover_cold("codex", self.source, "cockpit", "1")
                expected_windows = set(saved_windows)
                self.assertEqual(set(windows), {f"@{window}" for window in expected_windows})
                self.assertEqual(len(commands), len(rows))
                proof_path = pathlib.Path(output.getvalue().strip())
                proof = json.loads(proof_path.read_text())
                self.assertEqual(set(proof["panes"]), set(commands))
                self.assertEqual(proof["identities"], identity()["panes"])
                expected = {row[0]: row[5] for row in rows}
                for target, pane in proof["identities"].items():
                    sid = expected.get(target, "")
                    program = (f"codex resume --no-alt-screen {sid}; " if sid else "")
                    saved = commands[pane["pane"]]
                    if sid:
                        gate, saved = saved.split(" && ", 1)
                        self.assertRegex(gate, r"wait-for tt-recovery-[a-f0-9]{32}$")
                    self.assertEqual(saved, program + f"exec {writer.LOGIN_SHELL} -il")
                gates = [i for i, args in enumerate(calls) if args[1:3] == ["wait-for", "-S"]]
                markers = [i for i, args in enumerate(calls) if args[1:3] == ["marker", "sync"]]
                self.assertEqual(len(markers), len(rows))
                if gates:
                    self.assertGreater(min(gates), max(markers))
                self.assertEqual(len(gates), sum(bool(row[5]) for row in rows))
                self.assertFalse(any(args[1] == "send-keys" for args in calls))
                self.assertEqual(calls[0][1:], ["topology-authorize", "recover", "cockpit"])
                self.assertFalse(any("respawn-pane" in args or "-k" in args or "-g" in args for args in calls))
                self.assertFalse(any("unaffected" in args for args in calls))
                proof_path.unlink()

    def test_direct_cold_helper_denial_on_second_session_has_zero_tmux_calls(self):
        self.source.write_text(
            f"first\t1\t{self.cwd}\t\tcodex resume {SID}\n"
            f"second\t1\t{self.cwd}\t\tcodex resume {OTHER_SID}\n"
        )
        calls = []

        def authorize(args, **kwargs):
            calls.append(args)
            self.assertEqual(args[1:3], ["topology-authorize", "recover"])
            if args[-1] == "second":
                raise writer.SnapshotError("second session denied")
            return ""

        with patch.object(writer, "run", side_effect=authorize), self.assertRaisesRegex(
            writer.SnapshotError, "second session denied"
        ):
            writer.recover_cold("agents", self.source, "first", "0")
        self.assertEqual([args[-1] for args in calls], ["first", "second"])
        self.assertFalse(self.source.with_suffix(".tmux.conf").exists())

    def test_direct_cold_helper_rejects_unavailable_older_authorizer(self):
        self.document(identity=False)
        with patch.object(writer, "run", side_effect=writer.SnapshotError("unknown command")) as run:
            with self.assertRaises(writer.SnapshotError):
                writer.recover_cold("codex", self.source, "cockpit", "0")
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1:], ["topology-authorize", "recover", "cockpit"])

    def test_cold_conflict_and_malformed_input_never_create_anything(self):
        for text in (
            f"factory2\t1\t{self.cwd}\tworker\tcodex resume {SID}\n",
            f"factory2\t1\t{self.cwd}\tworker\tcodex\n",
        ):
            self.source.write_text(text)
            with patch.object(writer, "server_identity", return_value=self.server), patch.object(
                writer, "run", return_value="factory2\n"
            ) as run, self.assertRaises(writer.SnapshotError):
                writer.recover_cold("agents", self.source, "factory2", "1")
            self.assertFalse(any("new-session" in call.args[0] for call in run.call_args_list))


class OutsideInventoryTests(Fixture):
    def setUp(self):
        super().setUp()
        self.home = self.root / "codex"
        self.home.mkdir()
        self.patch("CODEX_HOME", self.home)
        self.db_path = self.home / "state_5.sqlite"
        self.now = int(time.time())
        with self.database() as db:
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, name TEXT, cwd TEXT, updated_at INTEGER, rollout_path TEXT, source TEXT, archived INTEGER, agent_path TEXT, attached_thread_parent_id TEXT, agent_role TEXT, agent_nickname TEXT, thread_source TEXT)")
            db.execute("CREATE INDEX idx_threads_updated_at ON threads(updated_at DESC, id DESC)")
            db.execute("CREATE INDEX idx_threads_archived ON threads(archived)")
            db.execute("CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT PRIMARY KEY, status TEXT)")
        self.context = {"candidates": [], "processes": [], "opens": {}, "excluded": [],
                        "terminal_partial": False, "terminal_truncated": False,
                        "terminal_deadline": time.monotonic() + 4}

    @contextlib.contextmanager
    def database(self):
        with contextlib.closing(sqlite3.connect(self.db_path)) as db, db:
            yield db

    def thread(self, sid=SID, **changes):
        path = self.home / f"rollout-date-{sid}.jsonl"
        path.write_text("not a transcript; the collector must not read this file\n")
        row = dict(id=sid, name="explicit name", cwd=str(self.cwd), updated_at=self.now,
                   rollout_path=str(path), source="cli", archived=0, agent_path=None,
                   attached_thread_parent_id=None, agent_role=None, agent_nickname=None, thread_source=None)
        row.update(changes)
        with self.database() as db:
            db.execute("INSERT INTO threads VALUES (" + ",".join("?" for _ in row) + ")", list(row.values()))
        return path

    def sample(self, sid=SID, kind="codex", pid=10):
        process = writer.Process(pid, 1, pid, pid, "S", f"ttys{pid}", kind)
        return {pid: (process, {"pid": pid, "start": "stable"}, sid)}, {}, False

    def inventory(self, first=None, second=None):
        first = first if first is not None else ({}, {}, False)
        with patch.object(writer, "outside_terminal_sample", side_effect=[first, second or first]):
            return writer.collect_outside_inventory(self.context)

    def test_startup_references_never_promote_last_fork_prompts_or_services(self):
        for kind, command, expected in (
            ("codex", f"codex resume --no-alt-screen {SID}", SID),
            ("codex", f"codex --model=example resume {SID} 'secret prompt'", SID),
            ("codex", f"codex resume --last {SID}", ""),
            ("codex", f"codex fork {SID}", ""),
            ("codex", "codex resume 'named session' 'secret prompt'", ""),
            ("codex", "codex 'secret initial prompt'", ""),
            ("codex", "codex --future-flag value", ""),
            ("codex", "codex", ""),
            ("codex", f"codex exec resume {SID}", None),
            ("codex", "codex --model example app-server --listen unix://", None),
            ("codex", "codex review", None),
            ("claude", f"claude --resume {SID}", SID),
            ("claude", f"claude --continue --resume {SID}", ""),
            ("claude", f"claude -p --resume {SID}", None),
            ("claude", "claude --output-format=json prompt", None),
            ("claude", "claude --sdk-url wss://fixture", None),
            ("claude", "claude", ""),
        ):
            with self.subTest(command=command):
                self.assertEqual(writer.terminal_arguments(kind, command), expected)

    def test_foreground_ancestry_excludes_all_tmux_and_nested_agents(self):
        def process(pid, parent, tty, executable, group=None, foreground=None):
            return writer.Process(pid, parent, group or pid, foreground or pid, "S", tty, executable)
        processes = {
            10: process(10, 1, "ttys1", "zsh"), 11: process(11, 10, "ttys1", "codex"),
            20: process(20, 1, "??", "tmux: server"), 21: process(21, 20, "ttys2", "zsh"),
            22: process(22, 21, "ttys2", "codex"), 30: process(30, 11, "ttys3", "claude"),
            40: process(40, 1, "??", "codex"), 50: process(50, 10, "ttys4", "codex", foreground=10),
            60: process(60, 999, "ttys6", "codex"),
        }
        self.assertEqual(set(writer.outside_terminals(processes, [])), {11})
        self.assertEqual(writer.outside_terminals(processes, [[10, "/dev/ttys1"]]), {})
        facts = {pid: writer.outside_process(p) for pid, p in processes.items()}
        with patch.object(writer, "run", return_value=""), patch.object(
            writer, "collect_commands", return_value={}
        ) as commands, patch.object(writer, "collect_open_rollouts", return_value={}):
            result, _, partial = writer.outside_terminal_sample({11: facts[11]}, facts)
        self.assertEqual(result, {})
        self.assertTrue(partial)
        if sys.platform == "darwin":
            commands.assert_not_called()
        else:
            commands.assert_called_once_with(set())

    def test_dedupe_overlap_unknown_jobs_and_stable_open_inode(self):
        self.thread()
        path = self.thread(OTHER_SID)
        self.context["opens"][str(path)] = [path.stat().st_dev, path.stat().st_ino]
        self.context["excluded"] = [SID]
        first = self.sample()
        first[0].update(self.sample("", "claude", 12)[0])
        first[0].update(self.sample(SID, "codex", 13)[0])
        result = self.inventory(first)
        self.assertTrue(writer.valid_outside(result))
        self.assertEqual(len(result["terminal"]), 2)
        self.assertTrue(result["terminal"][0]["in_cockpit"])
        self.assertEqual(len(result["terminal"][0]["terminals"]), 2)
        self.assertIsNone(result["terminal"][1]["id"])
        self.assertEqual([entry["id"] for entry in result["open"]], [OTHER_SID])
        self.assertEqual(result["recent"], [])
        self.context["opens"][str(path)][1] += 1
        result = self.inventory(first)
        self.assertEqual(result["open"], [])
        self.assertEqual([entry["id"] for entry in result["recent"]], [OTHER_SID])

    def test_changed_terminal_and_database_failure_remain_explicit(self):
        self.thread()
        first = self.sample()
        second = copy.deepcopy(first)
        second[0][10][1]["start"] = "reused PID"
        result = self.inventory(first, second)
        self.assertEqual(result["terminal"], [])
        self.assertIn("terminal-partial", result["issues"])
        self.db_path.unlink()
        result = self.inventory(first)
        self.assertEqual(len(result["terminal"]), 1)
        self.assertEqual(result["status"], "partial")
        self.assertIn("database-unavailable", result["issues"])
        self.assertFalse(self.db_path.exists())

    def test_root_queries_use_native_indexes_without_prompt_columns(self):
        self.thread()
        original = sqlite3.connect
        queries = []
        class Observed(sqlite3.Connection):
            def execute(self, query, parameters=()):
                queries.append((query, parameters))
                return super().execute(query, parameters)
        def connect(database, **kwargs):
            self.assertTrue(database.endswith("?mode=ro"))
            self.assertEqual(kwargs, {"uri": True, "timeout": 0})
            return original(database, factory=Observed, **kwargs)
        before = self.db_path.read_bytes()
        with patch.object(writer.sqlite3, "connect", side_effect=connect):
            found, recent = writer.outside_database({SID}, set())
        self.assertIn(SID, found)
        self.assertEqual(len(recent), 1)
        self.assertEqual(len(queries), 2)
        for query, parameters in queries:
            with contextlib.closing(original(self.db_path)) as db:
                plan = str(db.execute("EXPLAIN QUERY PLAN " + query, parameters).fetchall())
            self.assertIn("SEARCH", plan)
            self.assertNotIn("TEMP B-TREE", plan)
            for forbidden in ("title", "preview", "first_user_message", "objective"):
                self.assertNotIn(forbidden, query)
        self.assertEqual(self.db_path.read_bytes(), before)

    def test_history_excludes_children_services_archives_old_and_mapped_ids(self):
        self.thread()
        for index, changes in enumerate((
            {"source": "exec"}, {"source": '{"subagent":{}}'}, {"archived": 1},
            {"agent_path": "/agent"}, {"attached_thread_parent_id": SID}, {"agent_role": "worker"},
            {"agent_nickname": "worker"}, {"thread_source": "guardian_review"},
            {"updated_at": self.now - 72 * 3600 - 1}, {},
        ), 3):
            sid = f"00000000-0000-0000-0000-{index:012x}"
            self.thread(sid, **changes)
        with self.database() as db:
            db.execute("INSERT INTO thread_spawn_edges VALUES (?, ?, 'complete')", (SID, sid))
        result = self.inventory()
        self.assertEqual([entry["id"] for entry in result["recent"]], [SID])
        self.context["excluded"] = [SID]
        self.assertEqual(self.inventory()["recent"], [])

    def test_recent_limit_and_unsafe_display_fields(self):
        self.thread(name="\x1b[31mnot a display name", cwd="/fixture/project\u202eunsafe")
        result = self.inventory()
        self.assertEqual(result["recent"][0]["name"], "")
        self.assertEqual(result["recent"][0]["project"], "")
        with self.database() as db:
            for number in range(writer.RECENT_LIMIT + 1):
                sid = f"00000000-0000-0000-0000-{number:012x}"
                db.execute("INSERT INTO threads SELECT ?, name, cwd, updated_at, rollout_path, source, archived, agent_path, attached_thread_parent_id, agent_role, agent_nickname, thread_source FROM threads WHERE id = ?", (sid, SID))
        result = self.inventory()
        self.assertEqual(len(result["recent"]), writer.RECENT_LIMIT)
        self.assertEqual(result["status"], "partial")
        self.assertIn("recent-truncated", result["issues"])

    def test_optional_budget_failure_and_cancellation_do_not_change_core(self):
        rows = [self.row()]
        for error in (writer.SnapshotError("timeout"), ValueError("bad JSON")):
            with patch.object(writer, "run", side_effect=error):
                value = writer.optional_outside(dict(self.context), rows, {})
            self.assertEqual(value["status"], "unavailable")
        with patch.object(writer, "DEADLINE", time.monotonic() + 6), patch.object(writer, "run") as run:
            self.assertIn("budget-exhausted", writer.optional_outside(dict(self.context), rows, {})["issues"])
            run.assert_not_called()
        with patch.object(writer, "run", side_effect=writer.CollectorCancelled(signal.SIGTERM)):
            with self.assertRaises(writer.CollectorCancelled):
                writer.optional_outside(dict(self.context), rows, {})

    def test_reused_core_tables_bound_candidates_and_keep_both_pane_exclusions(self):
        first = {
            10: writer.Process(10, 1, 10, 11, "S", "pts/1", "/private/shell"),
            11: writer.Process(11, 10, 11, 11, "S", "pts/1", "/private/codex"),
            20: writer.Process(20, 1, 20, 21, "S", "pts/2", "/private/shell"),
            21: writer.Process(21, 20, 21, 21, "S", "pts/2", "/private/claude"),
        }
        pane = ["cockpit:1.1", "%1", "20", "/dev/pts/2", "", "", "", "0", ""]
        result = writer.outside_candidates(first, first, {}, {"pane": pane})
        self.assertEqual(result["candidates"], [11])
        self.assertTrue(result["terminal_partial"])
        self.assertNotIn("/private/", json.dumps(result))
        with patch.object(writer, "OUTSIDE_LIMIT", 2):
            result = writer.outside_candidates(first, first, {}, {})
        self.assertEqual(result["candidates"], [11])
        self.assertEqual(len(result["processes"]), 2)
        self.assertTrue(result["terminal_truncated"])
        changed = dict(first)
        changed[10] = writer.Process(10, 99, 10, 11, "S", "pts/1", "/private/shell")
        result = writer.outside_candidates(first, changed, {}, {})
        self.assertNotIn(11, result["candidates"])
        self.assertTrue(result["terminal_partial"])

    def test_targeted_identity_rejects_foreign_reused_or_changed_foreground_before_argv(self):
        facts = {20: writer.Process(20, 1, 20, 30, "S", "pts/1", "other"),
                 30: writer.Process(30, 20, 30, 30, "S", "pts/1", "codex")}
        parent = f"20 {os.getuid()} 1 20 30 S pts/1 Mon Jan 1 00:00:00 2024 /bin/sh\n"
        child = f"30 {os.getuid()} 20 30 30 S pts/1 Mon Jan 1 00:00:00 2024 codex\n"
        for output in ("", "invalid\n", parent,
                       parent + child.replace(f"30 {os.getuid()} ", f"30 {os.getuid() + 1} "),
                       parent + child.replace("30 30 S", "30 31 S"),
                       parent + child.replace("30 30 S", "30 30 T"),
                       parent + child.replace("codex", "claude"),
                       parent.replace("/bin/sh", "tmux: server") + child,
                       parent.replace("20 " + str(os.getuid()) + " 1", "20 " + str(os.getuid()) + " 99") + child):
            with self.subTest(output=output), patch.object(writer, "run", return_value=output), patch.object(
                writer, "collect_commands", return_value={}
            ) as commands, patch.object(writer, "collect_open_rollouts", return_value={}):
                result, _, partial = writer.outside_terminal_sample({30: facts[30]}, facts)
            self.assertEqual(result, {})
            self.assertTrue(partial)
            if sys.platform == "darwin":
                commands.assert_not_called()
            else:
                commands.assert_called_once_with(set())

    def test_small_darwin_argv_queries_keep_platform_and_size_bounds(self):
        for platform, count in (("darwin", 1), ("darwin", 16), ("darwin", 17), ("darwin", 48), ("darwin", 49), ("linux", 12)):
            facts = {pid: writer.Process(pid, 1, pid, pid, "S", f"pts/{pid}", "codex")
                     for pid in range(10, 10 + count)}
            output = "".join(f"{pid} {os.getuid()} 1 {pid} {pid} S pts/{pid} Mon Jan 1 00:00:00 2024 codex\n"
                             for pid in facts)
            def commands(pids):
                return {pid: f"codex resume {SID}" for pid in pids}
            with self.subTest(platform=platform, count=count), patch.object(sys, "platform", platform), patch.object(
                writer, "run", return_value=output
            ) as identities, patch.object(writer, "collect_commands", side_effect=commands) as argv, patch.object(
                writer, "collect_open_rollouts", return_value={}
            ):
                first = writer.outside_terminal_sample(facts, facts)
                second = writer.outside_terminal_sample(facts, facts)
            self.assertEqual(first, second)
            self.assertEqual(set(first[0]), set(facts))
            self.assertFalse(first[2])
            expected = [{pid} for pid in facts] if platform == "darwin" and count <= 16 else [set(facts)]
            self.assertEqual([call.args[0] for call in argv.call_args_list], expected * 2)
            identity_pids = [str(pid) for pid in facts] if platform == "darwin" and count <= 48 else [",".join(map(str, facts))]
            self.assertEqual([call.args[0][3] for call in identities.call_args_list], identity_pids * 2)

    def test_terminal_timeout_reaps_own_reader_and_preserves_database_inventory(self):
        self.thread()
        path = self.thread(OTHER_SID)
        self.context.update(candidates=[10], processes=[[10, 1, 10, 10, "S", "pts/1", "codex"]])
        self.context["opens"][str(path)] = [path.stat().st_dev, path.stat().st_ino]
        original_popen = subprocess.Popen
        for ignore_term in (False, True):
            children = []
            def popen(args, **kwargs):
                self.assertEqual(args[0], "ps")
                program = "import signal,time; "
                if ignore_term:
                    program += "signal.signal(signal.SIGTERM,signal.SIG_IGN); "
                child = original_popen([sys.executable, "-c", program + "time.sleep(10)"], **kwargs)
                children.append(child)
                return child
            before, deadline, started = self.db_path.read_bytes(), writer.DEADLINE, time.monotonic()
            self.context["terminal_deadline"] = started + 0.6
            with self.subTest(ignore_term=ignore_term), patch.object(sys, "argv", ["writer", "--collect-outside"]), patch.object(
                writer.subprocess, "Popen", side_effect=popen
            ), patch.object(writer, "stop_collector") as core_cleanup:
                result = writer.collect_outside_inventory(self.context)
            core_cleanup.assert_not_called()
            self.assertLess(time.monotonic() - started, 2)
            self.assertEqual(writer.DEADLINE, deadline)
            self.assertEqual(len(children), 1)
            self.assertEqual(children[0].returncode, -signal.SIGKILL if ignore_term else -signal.SIGTERM)
            self.assertEqual(result["status"], "partial")
            self.assertIn("terminal-unavailable", result["issues"])
            self.assertEqual([entry["id"] for entry in result["open"]], [OTHER_SID])
            self.assertEqual([entry["id"] for entry in result["recent"]], [SID])
            self.assertEqual(self.db_path.read_bytes(), before)

    def test_optional_reader_never_abandons_an_unreaped_child(self):
        child = Mock(returncode=None, stdin=None, stdout=None, stderr=None)
        child.wait.side_effect = [subprocess.TimeoutExpired("ps", 0.25),
                                  subprocess.TimeoutExpired("ps", 0.25)]
        with patch.object(writer, "abort_optional_group", side_effect=writer.SnapshotError("abort")) as abort:
            with self.assertRaisesRegex(writer.SnapshotError, "abort"):
                writer.stop_optional_reader(child)
        abort.assert_called_once_with()
        self.assertEqual([call[0] for call in child.mock_calls], ["terminate", "wait", "kill", "wait"])
        self.assertEqual([call.kwargs for call in child.wait.call_args_list],
                         [{"timeout": 0.25}, {"timeout": 0.25}])
        for owned, session, group in ((True, 123, 123), (False, 123, 123), (True, 124, 123), (True, 123, 124)):
            with patch.object(writer, "_outside_worker", owned), patch.object(writer.os, "getpid", return_value=123), patch.object(
                writer.os, "getsid", return_value=session
            ), patch.object(writer.os, "getpgrp", return_value=group), patch.object(writer.os, "killpg") as kill:
                with self.assertRaises(writer.SnapshotError):
                    writer.abort_optional_group()
            self.assertEqual(kill.call_count, int(owned and session == group == 123))

    def test_forking_optional_lsof_remains_owned_until_parent_group_cleanup(self):
        stub = self.root / "bin"
        stub.mkdir()
        pids = self.root / "reader-pids"
        ps = stub / "ps"
        ps.write_text(f"#!{sys.executable}\nimport sys\n"
                      f"print('10 {os.getuid()} 1 10 10 S pts/1 Mon Jan 1 00:00:00 2024 codex' "
                      f"if sys.argv[-1].endswith('comm=') else '10 codex resume {SID}')\n")
        ps.chmod(0o700)
        lsof = stub / "lsof"
        lsof.write_text(f"#!{sys.executable}\nimport os,signal,time\n"
                        "signal.signal(signal.SIGTERM,signal.SIG_IGN)\n"
                        "child=os.fork()\n"
                        f"if child: open({str(pids)!r},'w').write(str(os.getpid())+' '+str(child))\n"
                        "time.sleep(30)\n")
        lsof.chmod(0o700)
        context = dict(self.context, candidates=[10], processes=[[10, 1, 10, 10, "S", "pts/1", "codex"]])
        def running(pid):
            result = subprocess.run(["/bin/ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
            return result.returncode == 0 and not result.stdout.strip().startswith("Z")
        owned = []
        try:
            with patch.dict(os.environ, dict(self.env, PATH=str(stub) + ":/usr/bin:/bin")):
                result = writer.optional_outside(context, [self.row()], {})
            owned = [int(pid) for pid in pids.read_text().split()]
            self.assertEqual(len(owned), 2)
            self.assertIn("collection-unavailable", result["issues"])
            self.assertFalse(any(running(pid) for pid in owned))
        finally:
            if pids.exists():
                for pid in map(int, pids.read_text().split()):
                    if running(pid):
                        os.kill(pid, signal.SIGKILL)

    def test_standalone_optional_worker_refuses_without_starting_readers(self):
        with patch.object(sys, "argv", ["writer", "--collect-outside"]), patch.object(
            sys, "stdin", io.StringIO(json.dumps(self.context))
        ), patch.object(writer, "collect_outside_inventory") as collect, contextlib.redirect_stdout(io.StringIO()) as output:
            writer.dispatch()
        collect.assert_not_called()
        self.assertIn("collection-unavailable", json.loads(output.getvalue())["issues"])

    def test_absolute_terminal_deadline_includes_startup_and_invalid_facts_are_visible(self):
        def collect(args, **kwargs):
            context = json.loads(kwargs["input_text"])
            self.assertEqual(context["terminal_deadline"], 103)
            self.assertEqual(kwargs["timeout_seconds"], 4)
            return json.dumps(writer.outside_result())
        with patch.object(writer.time, "monotonic", return_value=100), patch.object(
            writer, "DEADLINE", 130
        ), patch.object(writer, "run", side_effect=collect):
            self.assertTrue(writer.valid_outside(writer.optional_outside(dict(self.context), [self.row()], {})))
        self.thread()
        for changes in ({"terminal_deadline": float("nan")}, {"candidates": None},
                        {"processes": [[10, 1, 10, 10, "S", "pts/1", "unknown"]]}):
            with self.subTest(changes=changes):
                result = writer.collect_outside_inventory(dict(self.context, **changes))
            self.assertIn("terminal-unavailable", result["issues"])
            self.assertEqual(result["recent"][0]["id"], SID)

    def test_stored_reader_is_offline_and_legacy_missing_reader_is_nonfatal(self):
        self.thread()
        inventory = self.inventory(self.sample())
        self.source.write_text(self.document() + writer.outside_header(inventory, 0))
        self.db_path.unlink()
        env = dict(self.env, TT_TMUX_BIN=str(self.root / "no-tmux"))
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "outside", str(self.source)],
                                env=env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(SID, result.stdout)
        self.assertIn("explicit name", result.stdout)
        self.assertNotIn("codex resume", result.stdout)
        self.assertNotIn("never execute", result.stdout)
        old_bin = self.root / "old-bin"
        old_bin.mkdir()
        shutil.copyfile(REPO / "bin/tt", old_bin / "tt")
        old_writer = old_bin / "tt-codex-snapshot-writer"
        old_writer.write_text("#!/bin/sh\ntouch 'should-not-run'\nexit 1\n")
        old_writer.chmod(0o700)
        result = subprocess.run(["/bin/bash", str(old_bin / "tt"), "outside", str(self.source)],
                                env=env, cwd=self.root, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("reader unavailable", result.stdout)
        self.assertFalse((self.root / "should-not-run").exists())
        self.source.write_text(self.document())
        result = subprocess.run(["/bin/bash", str(old_bin / "tt"), "outside", str(self.source)],
                                env=env, cwd=self.root, capture_output=True, text=True, timeout=5)
        self.assertIn("not captured", result.stdout)
        self.assertNotIn("0 terminal", result.stdout)

    def test_malformed_comment_is_nonfatal_and_cannot_supply_restore_targets(self):
        self.thread(OTHER_SID)
        value = self.inventory()
        base = self.document()
        for blob in (json.dumps(value), "{", "[" * 2000 + "]" * 2000,
                     json.dumps(dict(value, version=9)), json.dumps(dict(value, recent=value["recent"] * 2))):
            text = base + writer.OUTSIDE_PREFIX + blob + "\n"
            self.source.write_text(text)
            self.assertEqual(writer.parse_snapshot_rows(text), writer.parse_snapshot_rows(base))
            self.assertEqual(writer.validate_recovery(text, "codex"), writer.validate_recovery(base, "codex"))
            for args in (("restore-preview", str(self.source)), ("codex-restore", "all", str(self.source))):
                result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), *args],
                                        env=self.env, capture_output=True, text=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn(OTHER_SID, result.stdout)
                self.assertNotIn("Traceback", result.stderr)
        with patch.object(writer, "cold_recovery_host_matches", return_value=True):
            frozen = pathlib.Path(writer.freeze_recovery("codex", self.source, "cockpit"))
        self.assertNotIn(writer.OUTSIDE_PREFIX, frozen.read_text())
        self.assertNotIn(OTHER_SID, frozen.read_text())

    def test_optional_nested_readers_stay_in_the_collectors_process_group(self):
        with patch.object(sys, "argv", [str(REPO / "bin/tt-codex-snapshot-writer"), "--collect-outside"]):
            group = writer.run([sys.executable, "-c", "import os; print(os.getpgrp())"])
        self.assertEqual(int(group), os.getpgrp())

    def test_status_summary_and_snapshot_show_keep_optional_failures_nonfatal(self):
        self.thread(OTHER_SID)
        value = self.inventory()
        base = self.document()
        text = base + writer.outside_header(value, 0)
        self.source.write_text(text)
        output = self.state / "tt/codex-cockpit.tsv"
        output.parent.mkdir(parents=True)
        output.write_text(text)
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "status"],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("1 recent histories", result.stdout)
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "codex-snapshot-show", str(self.source)],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertIn("outside FYI inventory: tt outside", result.stdout)
        self.assertNotIn(OTHER_SID, result.stdout)
        self.source.write_text(base + writer.outside_header(writer.outside_result("database-unavailable"), 0))
        with contextlib.redirect_stdout(io.StringIO()) as capture:
            writer.show_outside(self.source, summary=True)
        self.assertIn("unavailable", capture.getvalue())
        self.assertNotIn("0 terminal", capture.getvalue())
        self.source.write_text(text + "# codex-launch\t[]\n")
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "restore-preview", str(self.source)],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)

    def test_manual_and_timer_save_inventory_inside_the_same_lock(self):
        self.thread(OTHER_SID)
        inventory = self.inventory()
        rows = [self.row() + ["running", ""]]
        history = self.root / "history"
        write, archive = writer.write_snapshot, writer.record_snapshot_history
        for autosave in (False, True):
            events = []
            def locked(event):
                self.assertIsNone(writer.acquire_snapshot_lock())
                events.append(event)
            def identity():
                locked("identity")
                return self.identity
            def collect(**kwargs):
                locked("rows")
                kwargs["outside_context"].update(self.context)
                return rows
            def outside(context, saved_rows, references):
                locked("outside")
                self.assertEqual(saved_rows, rows)
                return inventory
            def publish(saved_rows, header=None):
                locked("publish")
                self.assertEqual(header.count(writer.OUTSIDE_PREFIX), 1)
                write(saved_rows, self.source, header)
            def record():
                locked("history")
                archive(self.source, history)
            def tmux_records(args, **kwargs):
                if args[1:3] == ["list-windows", "-a"]:
                    locked("windows")
                    return "cockpit:1\t@2\tops\n"
                locked("agent records")
                self.assertEqual(args[-1], "snapshot-records")
                return ""
            with self.subTest(autosave=autosave), patch.object(writer, "AUTOSAVE", autosave), patch.object(
                writer, "AGENT_ONLY", False
            ), patch.object(writer, "restore_identity", side_effect=identity), patch.object(
                writer, "build_rows", side_effect=collect
            ), patch.object(writer, "optional_outside", side_effect=outside) as optional, patch.object(
                writer, "collect_markers", return_value={rows[0][0]: "default"}
            ), patch.object(writer, "write_snapshot", side_effect=publish), patch.object(
                writer, "record_snapshot_history", side_effect=record
            ), patch.object(writer, "run", side_effect=tmux_records), patch.object(writer.signal, "setitimer"):
                self.assertEqual(writer.main(), 0)
                self.assertEqual(optional.call_count, 1)
            expected = ["identity", "rows", "outside", "identity", "windows", "publish", "history"]
            self.assertEqual(events, (["agent records"] if autosave else []) + expected)
            text = self.source.read_text()
            self.assertEqual(writer.parse_snapshot_rows(text), rows)
            self.assertEqual(writer.saved_window_names(text), {"cockpit:1": "ops"})
            self.assertEqual(len(list(history.iterdir())), 1)
            self.assertEqual(next(history.iterdir()).read_text(), text)
            with writer.acquire_snapshot_lock():
                pass

    def test_terminal_protocol_handles_darwin_linux_and_wsl_ttys(self):
        path = self.thread()
        file = path.stat()
        for platform, tty in (("darwin", "ttys007"), ("linux", "pts/7"), ("wsl", "pts/17")):
            shell = writer.Process(20, 1, 20, 30, "S", tty, "other")
            codex = writer.Process(30, 20, 30, 30, "S", tty, "codex")
            facts = {20: shell, 30: codex}
            calls = []
            def read(args, **kwargs):
                calls.append(args)
                if args[-1] == "pid=,uid=,ppid=,pgid=,tpgid=,state=,tty=,lstart=,comm=":
                    return (f"20 {os.getuid()} 1 20 30 S {tty} Mon Jan  1 00:00:00 2024 /bin/sh\n"
                            f"30 {os.getuid()} 20 30 30 S {tty} Mon Jan  1 00:00:00 2024 /usr/local/bin/codex\n")
                if args[-1] == "pid=,command=":
                    self.assertEqual(args[3], "30")
                    return f"30 /usr/local/bin/codex resume --no-alt-screen {SID}\n"
                if args[0] == "lsof":
                    self.assertEqual(args[-1], "30")
                    return f"p30\nf5\naw\nGAP;0x0\nD0x{file.st_dev:x}\ni{file.st_ino}\nn{path}\n"
                self.fail(f"unexpected collector {args[0]}")
            with self.subTest(platform=platform), patch.object(writer, "run", side_effect=read), patch.object(
                writer, "CODEX_SESSION_DIRS", (self.home,)
            ):
                terminals, opens, partial = writer.outside_terminal_sample({30: codex}, facts)
                repeated = writer.outside_terminal_sample({30: codex}, facts)
            self.assertEqual((terminals, opens, partial), repeated)
            self.assertEqual(set(terminals), {30})
            self.assertEqual(terminals[30][0].tty, tty)
            self.assertEqual(terminals[30][2], SID)
            self.assertEqual(opens[30][str(path)], [file.st_dev, file.st_ino])
            self.assertFalse(partial)
            self.assertEqual([args[0] for args in calls],
                             (["ps", "ps", "ps", "lsof"] if sys.platform == "darwin" else ["ps", "ps", "lsof"]) * 2)


    def test_private_stable_history_and_header_size_preserve_core_limit(self):
        self.thread()
        value = self.inventory()
        rows = [self.row()]
        header = writer.outside_header(value, 1000)
        history = self.root / "history"
        for _ in range(2):
            writer.write_snapshot(rows, self.source, header)
            writer.record_snapshot_history(self.source, history)
        self.assertEqual(len(list(history.iterdir())), 1)
        for path in (self.source, *history.iterdir()):
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.read_bytes(), self.source.read_bytes())
        self.assertEqual(writer.outside_header(value, 8 * 1024 * 1024), "")
        tiny = writer.outside_header(value, 8 * 1024 * 1024 - 200)
        self.assertLessEqual(len(tiny.encode()), 200)
        self.assertNotIn("updated_at", tiny)


class GoalRecordTests(Fixture):
    def setUp(self):
        super().setUp()
        self.home = self.root / "codex"
        self.home.mkdir()
        self.patch("CODEX_HOME", self.home)
        self.state_db = self.home / "state_5.sqlite"
        self.goal_db = self.home / "goals_1.sqlite"
        with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
            db.execute("CREATE TABLE threads (id TEXT PRIMARY KEY, source TEXT, archived INTEGER, attached_thread_parent_id TEXT)")
            db.execute("INSERT INTO threads VALUES (?, 'vscode', 0, NULL)", (SID,))
        with contextlib.closing(sqlite3.connect(self.goal_db)) as db, db:
            db.execute("CREATE TABLE thread_goals (thread_id TEXT PRIMARY KEY, goal_id TEXT, status TEXT)")
            db.execute("INSERT INTO thread_goals VALUES (?, ?, 'blocked')", (SID, OTHER_SID))

    def test_goal_lookup_uses_two_bounded_indexed_read_only_queries_without_content(self):
        queries = []
        original = sqlite3.connect
        class Observed(sqlite3.Connection):
            def execute(self, sql, parameters=()):
                queries.append((sql, parameters))
                return super().execute(sql, parameters)
        def connect(database, **kwargs):
            self.assertTrue(database.endswith("?mode=ro"))
            self.assertEqual(kwargs, {"uri": True, "timeout": 0})
            return original(database, factory=Observed, **kwargs)
        before = {p: p.read_bytes() for p in (self.state_db, self.goal_db)}
        with patch.object(writer.sqlite3, "connect", side_effect=connect):
            proof = writer.read_goal_record(SID, SID[:29])
        self.assertEqual(proof[1][1], (SID, OTHER_SID, "blocked"))
        self.assertEqual(len(queries), 2)
        for path, (query, parameters) in zip((self.state_db, self.goal_db), queries):
            with contextlib.closing(original(path)) as db, db:
                plan = str(db.execute("EXPLAIN QUERY PLAN " + query, parameters).fetchall())
            self.assertIn("SEARCH", plan)
            self.assertNotIn("SCAN", plan)
            self.assertIn("LIMIT 2", query)
            self.assertEqual(path.read_bytes(), before[path])
        self.assertEqual(set(self.home.iterdir()), {self.state_db, self.goal_db})

    def test_goal_lookup_rejects_collisions_even_for_ineligible_other_records(self):
        collision = SID[:-1] + "2"
        for path, query, parameters in (
            (self.state_db, "INSERT INTO threads VALUES (?, 'exec', 1, 'parent')", (collision,)),
            (self.goal_db, "INSERT INTO thread_goals VALUES (?, ?, 'complete')", (collision, OTHER_SID)),
        ):
            with contextlib.closing(sqlite3.connect(path)) as db, db:
                db.execute(query, parameters)
            self.assertIsNone(writer.read_goal_record(SID, SID[:29]))
            with contextlib.closing(sqlite3.connect(path)) as db, db:
                db.execute("DELETE FROM " + ("threads WHERE id" if path == self.state_db else "thread_goals WHERE thread_id") + " = ?", (collision,))

    def test_goal_lookup_requires_an_unarchived_root_and_eligible_goal(self):
        for status in ("paused", "blocked", "usage_limited", "active", "complete", "budget_limited"):
            with contextlib.closing(sqlite3.connect(self.goal_db)) as db, db:
                db.execute("UPDATE thread_goals SET status = ?", (status,))
            self.assertEqual(writer.read_goal_record(SID, SID) is not None,
                             status in ("paused", "blocked", "usage_limited"))
        with contextlib.closing(sqlite3.connect(self.goal_db)) as db, db:
            db.execute("UPDATE thread_goals SET status = 'blocked'")
        for source, archived, parent in (("exec", 0, None), ("vscode", 1, None), ("cli", 0, OTHER_SID)):
            with contextlib.closing(sqlite3.connect(self.state_db)) as db, db:
                db.execute("UPDATE threads SET source = ?, archived = ?, attached_thread_parent_id = ?",
                           (source, archived, parent))
            self.assertIsNone(writer.read_goal_record(SID, SID[:29]))

    def test_goal_lookup_missing_unsafe_or_symlink_database_is_unresolved(self):
        self.assertIsNone(writer.read_goal_record(OTHER_SID, SID[:29]))
        self.goal_db.chmod(0o666)
        self.assertIsNone(writer.read_goal_record(SID, SID[:29]))
        self.goal_db.chmod(0o600)
        saved = self.home / "saved.sqlite"
        self.goal_db.rename(saved)
        self.assertIsNone(writer.read_goal_record(SID, SID[:29]))
        self.assertFalse(self.goal_db.exists())
        self.goal_db.symlink_to(saved)
        self.assertIsNone(writer.read_goal_record(SID, SID[:29]))


class SnapshotTests(Fixture):
    def launch_observation(self):
        pane = ["cockpit:1.1", "%3", "200", "/dev/pts/1", "worker",
                "codex", str(self.cwd), "0", ""]
        command = f"codex resume --no-alt-screen {SID}"
        path = f"/fixture/rollout-date-{SID}.jsonl"
        return {
            "panes": {pane[0]: pane},
            "processes": {
                200: writer.Process(200, 1, 200, 201, "S", "pts/1", "bash"),
                201: writer.Process(201, 200, 201, 201, "S", "pts/1", "codex"),
                400: writer.Process(400, 1, 400, -1, "S", "??", "codex"),
            },
            "commands": {201: command, 400: "codex app-server --listen unix:// --analytics-default-enabled --managed-daemon"},
            "context": ({201: {"pid": 201, "start": "start-201"},
                         400: {"pid": 400, "start": "start-400"}},
                        {pane[0]: [pane[1], command]}),
            "daemon": {"pid": 400, "start": "start-400"},
            "opens": {400: {path}},
            "metadata": {path: {"id": SID, "source": "vscode", "originator": "codex-tui",
                                "file_identity": [1, 2]}},
        }

    def capture_launch(self, first, second=None, *, references_enabled=True, outside_context=None):
        second = copy.deepcopy(first) if second is None else second
        references = {}
        observations = iter((first, second))
        daemon_observations = iter((first, second))
        current = first
        def read(args, **kwargs):
            nonlocal current
            if args[-1] == "--read-goal-record":
                return json.dumps(current.get("goal"))
            current = next(daemon_observations)
            return json.dumps(current["daemon"])
        def opens(pids):
            observation = next(observations)
            return defaultdict(dict, {
                pid: {path: [1, 3 if OTHER_SID in path else 2] for path in paths}
                for pid, paths in observation["opens"].items() if pid in pids
            })
        with contextlib.ExitStack() as stack:
            for name, key in (("collect_panes", "panes"), ("collect_processes", "processes"),
                              ("collect_commands", "commands"), ("collect_metadata", "metadata"),
                              ("collect_launch_context", "context")):
                stack.enter_context(patch.object(writer, name, side_effect=[first[key], second[key]]))
            stack.enter_context(patch.object(writer, "collect_open_rollouts", side_effect=opens))
            stack.enter_context(patch.object(writer, "collect_views",
                                             side_effect=[first.get("views", {}), second.get("views", {})]))
            stack.enter_context(patch.object(writer, "run", side_effect=read))
            self.sources = {}
            rows = writer.build_rows(launch_references=references if references_enabled else None,
                                     view_sources=self.sources, outside_context=outside_context)
        return rows, references

    def test_optional_discovery_failure_preserves_core_rows_and_launch_references(self):
        observation, context = self.launch_observation(), {}
        expected = self.capture_launch(observation, outside_context=context)
        self.assertEqual(context["candidates"], [])
        self.assertEqual(context["processes"], [])
        with patch.object(writer, "outside_candidates", side_effect=ValueError("optional discovery")):
            actual = self.capture_launch(observation, outside_context=context)
        self.assertEqual(actual, expected)
        self.assertIsNone(context["candidates"])
        with patch.object(writer, "outside_candidates", side_effect=writer.SnapshotError("deadline")):
            with self.assertRaisesRegex(writer.SnapshotError, "deadline"):
                self.capture_launch(observation, outside_context={})

    def test_native_view_requires_matching_title_status_and_active_footer(self):
        title = "working | project | " + SID[:29] + "..."
        header = f"%3\t0\t1\t84\t30\t4\t0\t{title}"
        status = f"  {SID} · model high · Standard"
        hints = "  ← for agents · ? for shortcuts"
        def read(frame=header, line=status, footer=hints, end=None):
            with patch.object(writer, "run", side_effect=[
                frame + "\n", "\n".join([line, footer, end if end is not None else frame]) + "\n",
            ]) as run:
                views = writer.collect_views({"%3"})
                if run.call_count == 2:
                    args = run.call_args.args[0]
                    self.assertEqual(args[1:9], ["capture-pane", "-p", "-t", "%3", "-S",
                                                 "#{e|+|:#{cursor_y},2}", "-E", "#{e|+|:#{cursor_y},3}"])
                return views.get("%3")

        self.assertEqual(read()[0], SID)
        self.assertEqual(read(header.replace("\t4\t0", "\t18\t0"))[0], SID)
        alternate = header.replace("\t4\t0", "\t5\t1")
        with patch.object(writer, "run", side_effect=[
            alternate + "\n", "\n".join([status, "  wrapped", hints, alternate]) + "\n",
        ]):
            self.assertEqual(writer.collect_views({"%3"})["%3"][0], SID)
        self.assertEqual(read(header.replace(SID[:29] + "...", SID))[0], SID)
        self.assertEqual(read(end=header.replace("working", "⠋ working")), read())
        self.assertEqual(read(frame=header.replace("working", "⠋ working")), read())
        for case in (
            {"frame": header.replace("%3", "%4")}, {"frame": header.replace(title, "manual")},
            {"frame": header.replace("%3\t0", "%3\t1")},
            {"frame": header.replace("\t1\t84", "\t0\t84")},
            {"frame": header.replace("\t84\t", "\t38\t")},
            {"line": status.replace(SID, OTHER_SID)}, {"line": f"  {SID[:30]}…"},
            {"line": "message " + status}, {"line": f"  model · {SID}"},
            {"footer": "  /resume"}, {"footer": ""},
            {"end": header.replace("84", "94")}, {"end": header.replace("4\t0\tworking", "4\t1\tworking")},
            {"end": header.replace(SID[:29], OTHER_SID[:29])}, {"end": ""},
        ):
            with self.subTest(case=case):
                self.assertIsNone(read(**case))

    def test_native_views_bound_capture_batches_and_contain_partial_failures(self):
        headers = {f"%{index}": f"%{index}\t0\t1\t84\t30\t4\t0\tworker | {SID[:29]}..."
                   for index in range(97)}
        for failed in (None, 1):
            batches = []
            def read(args, **kwargs):
                if args[1] == "list-panes":
                    return "\n".join(headers.values()) + "\n"
                panes = [args[index + 1] for index, arg in enumerate(args) if arg == "-t"][::2]
                self.assertLessEqual(len(panes), 32)
                self.assertLess(len(" ".join(args).encode()), 10000)
                batches.append(panes)
                if len(batches) - 1 == failed:
                    return "partial\n"
                return "\n".join(line for pane in panes for line in
                                 (f"  {SID} · model high · Standard", "  ? for shortcuts", headers[pane])) + "\n"
            with self.subTest(failed=failed), patch.object(writer, "run", side_effect=read):
                views = writer.collect_views(set(headers))
                self.assertEqual(len(batches), 4)
                self.assertEqual(list(views), list(headers))
                unresolved = set(batches[failed]) if failed is not None else set()
                self.assertEqual({pane for pane, view in views.items() if view is None}, unresolved)
                self.assertTrue(all(view[0] == SID for view in views.values() if view))

    def displayed(self):
        sample = self.launch_observation()
        sample["views"] = {"%3": (SID, ("84", "30", 2, "0", SID[:29] + "..."))}
        next(iter(sample["metadata"].values()))["cwd"] = str(self.cwd)
        return sample

    def goal_modal(self):
        sample = self.displayed()
        frame = ("84", "30", "1", "0", SID[:29] + "...", "0", "worker | " + SID[:29] + "...")
        sample["views"] = {"%3": (None, frame, ("%3", "0", "0", "84", "30", "1", "0", frame[-1]))}
        sample["goal"] = [[[1, 20], [SID, "vscode", 0, None]],
                          [[1, 21], [SID, OTHER_SID, "blocked"]]]
        return sample

    def test_goal_modal_reads_only_complete_bottom_choices_and_discards_backdrop(self):
        title = "worker | " + SID[:29] + "..."
        frame = f"%3\t0\t0\t84\t30\t1\t0\t{title}"
        choices = ["      › 1. Resume goal   Mark it active and continue when idle",
                   "        2. Leave paused  Keep it paused; use /goal resume later",
                   "", "        enter select · esc back"]
        def read(header=frame, rows=choices, end=frame):
            with patch.object(writer, "run", side_effect=[header + "\n", "\n".join([*rows, end]) + "\n"]) as run:
                view = writer.collect_views({"%3"}).get("%3")
                if run.call_count == 2:
                    self.assertEqual(run.call_args.args[0][5:9],
                                     ["-S", "#{e|-|:#{pane_height},4}", "-E", "#{e|-|:#{pane_height},1}"])
                return view
        self.assertIsNone(read()[0])
        backdrop = ["secret" + choices[0][6:], *choices[1:]]
        self.assertEqual(read(rows=backdrop), read())
        self.assertNotIn("secret", repr(read(rows=backdrop)))
        for header in (frame.replace("%3\t0", "%3\t1"), frame.replace("\t0\t84", "\t1\t84"),
                       frame.replace("\t84\t", "\t75\t"), frame.replace("\t1\t0\tworker", "\t2\t0\tworker"),
                       frame.replace("\t1\t0\tworker", "\t1\t1\tworker")):
            with self.subTest(header=header):
                self.assertIsNone(read(header=header))
        for index, value in ((0, choices[0][:-1]), (1, " " + choices[1]),
                             (2, "body text"), (3, "        esc back")):
            rows = choices.copy()
            rows[index] = value
            self.assertIsNone(read(rows=rows))
        self.assertIsNone(read(end=frame.replace("worker", "other")))

    def test_goal_modal_requires_explicit_identity_and_two_unchanged_observations(self):
        for foreground in (False, True):
            sample = self.goal_modal()
            if foreground:
                sample["opens"][201] = sample["opens"].pop(400)
                sample["daemon"] = None
            rows, references = self.capture_launch(sample)
            self.assertEqual(rows[0][5:7], [SID, "exact"])
            self.assertEqual(references, {})
            self.assertEqual(self.sources, {"cockpit:1.1":
                                            ("foreground" if foreground else "local-daemon") + "-goal-modal"})
        for case in ("missing-goal", "changed-goal", "changed-status", "changed-db", "changed-writer",
                     "saved-empty", "saved-other", "stale-launch", "switched-title", "title-drift", "duplicate"):
            first = self.goal_modal()
            second = copy.deepcopy(first)
            if case == "missing-goal":
                second["goal"] = None
            elif case == "changed-goal":
                second["goal"][1][1][1] = SID
            elif case == "changed-status":
                second["goal"][1][1][2] = "paused"
            elif case == "changed-db":
                second["goal"][1][0][1] = 99
            elif case == "changed-writer":
                next(iter(second["metadata"].values()))["file_identity"] = [1, 99]
            elif case in ("saved-empty", "saved-other"):
                second["context"][1]["cockpit:1.1"][1] = "" if case == "saved-empty" else f"codex resume {OTHER_SID}"
            elif case == "stale-launch":
                second["commands"][201] = f"codex resume {OTHER_SID}"
            elif case in ("switched-title", "title-drift"):
                frame = list(second["views"]["%3"][1])
                if case == "switched-title":
                    frame[4] = OTHER_SID[:29] + "..."
                else:
                    frame[-1] = "other | " + SID[:29] + "..."
                second["views"]["%3"] = (None, tuple(frame), second["views"]["%3"][2])
            else:
                second["views"]["%8"] = (SID, ())
            with self.subTest(case=case):
                self.assertEqual(self.capture_launch(first, second)[0][0][5:8], ["", "unresolved", ""])
                self.assertEqual(self.sources, {})

    def test_native_selection_not_startup_or_other_daemon_client(self):
        sample = self.displayed()
        other_path = f"/fixture/rollout-new-{OTHER_SID}.jsonl"
        sample["opens"][400].add(other_path)
        sample["metadata"][other_path] = {"id": OTHER_SID, "source": "cli", "originator": "codex-tui",
                                           "file_identity": [1, 3], "cwd": str(self.cwd)}
        for sid in (SID, OTHER_SID):
            sample["views"]["%3"] = (sid, ("84", "30", 2, "0", sid[:29] + "..."))
            for references in (True, False):
                rows, refs = self.capture_launch(sample, references_enabled=references)
                self.assertEqual(rows[0][5:7], [sid, "exact"])
                self.assertTrue(rows[0][7].endswith(f"codex resume --no-alt-screen {sid}"))
                self.assertEqual(refs, {})
                self.assertEqual(self.sources, {"cockpit:1.1": "local-daemon"})
        sample["commands"][201] = "/bin/codex --no-alt-screen"
        sample["opens"][201] = sample["opens"].pop(400)
        sample["daemon"] = None
        self.assertEqual(self.capture_launch(sample)[0][0][5], OTHER_SID)
        self.assertEqual(self.sources, {"cockpit:1.1": "foreground"})
        sample["views"]["%3"] = None
        self.assertEqual(self.capture_launch(sample)[0][0][5:8], ["", "unresolved", ""])
        del sample["views"]
        self.assertEqual(self.capture_launch(sample)[0][0][5:8], ["", "unresolved", ""])

    def test_native_selection_fails_closed_on_stale_or_conflicting_evidence(self):
        def change(sample, case):
            path = next(iter(sample["metadata"]))
            meta = sample["metadata"][path]
            if case == "hidden":
                sample["views"]["%3"] = None
            elif case == "gone":
                sample["views"].clear()
            elif case == "switched":
                sample["views"]["%3"] = (OTHER_SID, ())
            elif case == "resized":
                sample["views"]["%3"] = (SID, ("90", "30", 2, "0", SID[:29] + "..."))
            elif case == "duplicate":
                sample["views"]["%8"] = sample["views"]["%3"]
            elif case == "remote":
                sample["commands"][201] = "codex --remote ws://example.invalid"
            elif case == "reused":
                sample["context"][0][201]["start"] = "other"
            elif case == "replaced":
                meta["file_identity"] = [1, 99]
            elif case == "ambiguous":
                sample["opens"][201] = {path}
            elif case == "moved":
                sample["panes"]["cockpit:1.1"][6] = "/elsewhere"
            elif case == "metadata-cwd-changed":
                meta["cwd"] = "/elsewhere"
            elif case == "invalid-cwd":
                meta["cwd"] = "relative/directory"
            elif case == "subagent":
                meta["source"] = {"subagent": {}}
            elif case == "daemon":
                sample["daemon"] = None
            elif case == "suspended":
                sample["processes"][201] = writer.Process(201, 200, 201, 201, "T", "pts/1", "codex")
            else:
                meta["originator"] = "another-client"
        for case in ("hidden", "gone", "switched", "resized", "duplicate", "remote", "reused",
                     "replaced", "ambiguous", "moved", "metadata-cwd-changed", "invalid-cwd",
                     "subagent", "daemon", "suspended", "foreign"):
            first = self.displayed()
            second = copy.deepcopy(first)
            change(second, case)
            with self.subTest(case=case):
                self.assertEqual(self.capture_launch(first, second)[0][0][5:8], ["", "unresolved", ""])
                self.assertEqual(self.sources, {})
                if case not in ("reused", "resized", "suspended", "moved", "metadata-cwd-changed"):
                    self.assertEqual(self.capture_launch(second)[0][0][5:8], ["", "unresolved", ""])

    def test_native_selection_keeps_pane_cwd_when_rollout_was_created_elsewhere(self):
        for foreground in (False, True):
            with self.subTest(foreground=foreground):
                sample = self.displayed()
                meta = next(iter(sample["metadata"].values()))
                meta["cwd"] = "/original/project"
                if foreground:
                    sample["opens"][201] = sample["opens"].pop(400)
                    sample["daemon"] = None
                rows, references = self.capture_launch(sample)
                self.assertEqual(rows[0][2], str(self.cwd))
                self.assertEqual(rows[0][5:7], [SID, "exact"])
                self.assertEqual(rows[0][7],
                                 f"cd {shlex.quote(str(self.cwd))} && codex resume --no-alt-screen {SID}")
                self.assertEqual(meta["cwd"], "/original/project")
                self.assertEqual(references, {})

    def test_launch_preferences_are_allowlisted_and_complete(self):
        command = (f"codex resume --no-alt-screen -C '{self.cwd}' --model model-name "
                   f"--config 'model_reasoning_effort=\"high\"' {SID}")
        self.assertEqual(writer.launch_arguments(command, str(self.cwd)), (
            SID, {"no_alt_screen": True, "explicit_cwd": True,
                  "model": "model-name", "reasoning_effort": "high"},
        ))
        for command in (
            "codex resume --last", f"codex resume {SID} prompt", f"codex resume --fork {SID}",
            f"codex resume --dangerously-bypass-approvals-and-sandbox {SID}",
            f"codex resume --no-alt-screen --no-alt-screen {SID}",
            f"codex resume -C /elsewhere {SID}", f"codex resume --model 'bad model' {SID}",
            f"codex resume --config 'shell_environment_policy.inherit=all' {SID}",
            f"codex resume --config 'model_reasoning_effort=high,other=true' {SID}",
            f"codex resume '{SID}", f"codex resume {SID}; touch /unsafe",
            f"codex resume\t{SID}", f"wrapper codex resume {SID}",
        ):
            with self.subTest(command=command):
                self.assertIsNone(writer.launch_arguments(command, str(self.cwd)))

    def test_launch_reference_does_not_promote_old_writer_after_new_or_resume(self):
        first = self.launch_observation()
        # /new can leave the sole old writer open and argv untouched. Even this
        # strongest launch corroboration cannot identify the current thread.
        rows, references = self.capture_launch(first)
        self.assertEqual(rows[0][5:8], ["", "unresolved", ""])
        self.assertEqual(references["cockpit:1.1"]["session_id"], SID)
        self.assertNotIn("metadata_path", json.dumps(references))
        self.assertNotIn("/fixture", json.dumps(references))
        self.assertNotIn("codex resume", json.dumps(references))
        # A different thread can be open too; the old launch remains manual.
        other_path = f"/fixture/rollout-new-{OTHER_SID}.jsonl"
        first["opens"][400].add(other_path)
        first["metadata"][other_path] = {"id": OTHER_SID, "source": "vscode", "originator": "codex-tui"}
        rows, references = self.capture_launch(first)
        self.assertEqual(rows[0][5:8], ["", "unresolved", ""])
        self.assertEqual(references["cockpit:1.1"]["session_id"], SID)
        # A native embedded TUI may own the same server-labelled writer itself.
        first["opens"][201] = first["opens"].pop(400)
        first["daemon"] = None
        rows, references = self.capture_launch(first)
        self.assertEqual(rows[0][5:8], ["", "unresolved", ""])
        self.assertEqual(references["cockpit:1.1"]["provenance"], "foreground")

    def test_launch_reference_rejects_changed_absent_and_ambiguous_evidence(self):
        for case in ("absent", "wrong-id", "bad-source", "bad-originator", "malformed-meta",
                     "ambiguous", "other-owner", "stale-command", "tab-command", "bad-command",
                     "foreign-uid", "wrong-daemon", "bad-daemon-command", "two-foregrounds"):
            first = self.launch_observation()
            path = next(iter(first["metadata"]))
            if case == "absent":
                first["opens"] = {}
            elif case == "wrong-id":
                first["metadata"][path]["id"] = OTHER_SID
            elif case == "bad-source":
                first["metadata"][path]["source"] = {"subagent": {}}
            elif case == "bad-originator":
                first["metadata"][path]["originator"] = "other-ui"
            elif case == "malformed-meta":
                first["metadata"][path] = []
            elif case == "ambiguous":
                other = f"/fixture/rollout-duplicate-{SID}.jsonl"
                first["opens"][400].add(other)
                first["metadata"][other] = first["metadata"][path].copy()
            elif case == "other-owner":
                first["opens"][201] = {path}
            elif case in ("stale-command", "tab-command"):
                first["context"][1]["cockpit:1.1"][1] = (
                    f"codex resume {OTHER_SID}" if case == "stale-command" else f"codex\tresume {SID}"
                )
            elif case == "bad-command":
                first["commands"][201] = f"codex resume --last {SID}"
            elif case == "foreign-uid":
                del first["context"][0][201]
            elif case == "wrong-daemon":
                first["daemon"]["start"] = "reused-pid"
            elif case == "bad-daemon-command":
                first["commands"][400] = "codex app-server --listen tcp://other"
            else:
                first["processes"][202] = writer.Process(202, 200, 201, 201, "S", "pts/1", "codex")
            with self.subTest(case=case):
                rows, references = self.capture_launch(first)
                self.assertEqual(rows[0][5:8], ["", "unresolved", ""])
                self.assertEqual(references, {})

        for case in ("command", "metadata", "file", "path", "pid-start", "cwd", "tty", "daemon", "saved-command"):
            first = self.launch_observation()
            second = copy.deepcopy(first)
            path = next(iter(second["metadata"]))
            if case == "command":
                second["commands"][201] = f"codex resume {OTHER_SID}"
            elif case == "metadata":
                second["metadata"][path]["id"] = OTHER_SID
            elif case == "file":
                second["metadata"][path]["file_identity"] = [1, 99]
            elif case == "path":
                other = f"/fixture/rollout-moved-{SID}.jsonl"
                second["opens"][400] = {other}
                second["metadata"][other] = second["metadata"].pop(path)
            elif case == "pid-start":
                second["context"][0][201]["start"] = "reused"
            elif case == "cwd":
                second["panes"]["cockpit:1.1"][6] = "/elsewhere"
            elif case == "tty":
                second["processes"][201] = writer.Process(201, 200, 201, 201, "S", "pts/2", "codex")
            elif case == "daemon":
                second["daemon"] = None
            else:
                second["context"][1]["cockpit:1.1"][1] = "malformed '"
            with self.subTest(changed=case):
                self.assertEqual(self.capture_launch(first, second)[1], {})

    def test_launch_observations_ignore_title_and_unrelated_command_changes(self):
        first = self.launch_observation()
        first["panes"]["cockpit:1.2"] = ["cockpit:1.2", "%4", "300", "/dev/pts/2", "other",
                                            "codex", str(self.cwd), "0", ""]
        first["processes"].update({
            300: writer.Process(300, 1, 300, 301, "S", "pts/2", "bash"),
            301: writer.Process(301, 300, 301, 301, "S", "pts/2", "codex"),
        })
        first["commands"][301] = f"codex resume {OTHER_SID}"
        first["context"][0][301] = {"pid": 301, "start": "start-301"}
        first["context"][1]["cockpit:1.2"] = ["%4", first["commands"][301]]
        path = f"/fixture/rollout-date-{OTHER_SID}.jsonl"
        first["opens"][400].add(path)
        first["metadata"][path] = {"id": OTHER_SID, "source": "vscode", "originator": "codex-tui"}
        second = copy.deepcopy(first)
        second["commands"].pop(301)
        second["processes"].pop(301)
        second["panes"]["cockpit:1.1"][4] = "⠋ changed spinner"
        self.assertEqual(set(self.capture_launch(first, second)[1]), {"cockpit:1.1"})
        # Two different foreground owners claiming one launch ID are ambiguous,
        # even when both connect to the same corroborating daemon writer.
        first["commands"][301] = first["commands"][201]
        first["context"][1]["cockpit:1.2"][1] = first["commands"][301]
        self.assertEqual(self.capture_launch(first)[1], {})

    def test_daemon_reads_are_verified_and_filtered_to_explicit_launches(self):
        paths = {f"/fixture/rollout-date-{SID}.jsonl", f"/fixture/rollout-date-{OTHER_SID}.jsonl"}
        with patch.object(writer, "collect_open_rollouts", return_value={400: dict.fromkeys(paths, [1, 2])}) as collect:
            result = writer.launch_rollouts({201}, {"pid": 400}, {SID})
        collect.assert_called_once_with({201, 400})
        self.assertEqual(result[400], {f"/fixture/rollout-date-{SID}.jsonl": [1, 2]})
        context = ({400: {"pid": 400, "start": "known"}}, {})
        process = {400: writer.Process(400, 1, 400, -1, "S", "??", "codex")}
        self.assertIsNone(writer.verified_daemon(process, {400: "codex app-server --listen unix://"},
                                                context, {"pid": 400, "start": "stale"}))
        home = self.root / "codex"
        directory = home / "app-server-daemon"
        directory.mkdir(parents=True)
        path = directory / "app-server.pid"
        with patch.object(writer, "CODEX_HOME", home):
            for value in (None, [], {}, {"pid": True, "processStartTime": "start"},
                          {"pid": 1, "processStartTime": 1}, "broken json"):
                path.write_text(json.dumps(value))
                self.assertIsNone(writer.read_daemon_record())
            path.write_text(json.dumps({"pid": 400, "processStartTime": "known"}))
            self.assertEqual(writer.read_daemon_record(), {"pid": 400, "start": "known"})
            path.chmod(0o666)
            self.assertIsNone(writer.read_daemon_record())
            path.chmod(0o600)
            dedicated = directory / "daemon.pid"
            dedicated.write_bytes(path.read_bytes())
            self.assertIsNone(writer.read_daemon_record())
            path.unlink()
            self.assertEqual(writer.read_daemon_record(), {"pid": 400, "start": "known"})
            dedicated.chmod(0o666)
            self.assertIsNone(writer.read_daemon_record())
            dedicated.unlink()
            path.write_text(json.dumps({"pid": 400, "processStartTime": "known"}))
            dedicated.symlink_to(path)
            self.assertIsNone(writer.read_daemon_record())
            path.unlink()
            self.assertIsNone(writer.read_daemon_record())

    def test_daemon_argv_requires_local_socket_and_known_roles(self):
        record = {"pid": 400, "start": "known"}
        process = {400: writer.Process(400, 1, 400, -1, "S", "??", "codex")}
        def verify(arguments):
            return writer.verified_daemon(process, {400: f"codex app-server {arguments}"},
                                          ({400: record}, {}), record)
        for options in ("", "--remote-control "):
            base = options + "--listen unix:// --analytics-default-enabled"
            self.assertEqual(verify(base), record)
            self.assertEqual(verify(base + " --managed-daemon"), record)
        for command in ("--listen tcp://host", "daemon pid-update-loop", "--listen unix:// --other"):
            self.assertIsNone(verify(command))

    def test_launch_corroboration_requires_append_writer_and_original_metadata(self):
        home = self.root / "codex"
        sessions = home / "sessions"
        sessions.mkdir(parents=True)
        path = sessions / f"rollout-date-{SID}.jsonl"
        path.write_text(json.dumps({"type": "session_meta", "payload": {
            "id": SID, "source": "vscode", "originator": "codex-tui",
        }}) + "\n")
        meta = writer.read_metadata([str(path)])[str(path)]
        self.assertEqual(meta["id"], SID)
        self.assertEqual(meta["originator"], "codex-tui")
        self.assertEqual(meta["file_identity"], [path.stat().st_dev, path.stat().st_ino])
        for access, flags, expected in (("u", "AP", {str(path)}), ("r", "AP", set()),
                                        ("u", "0x0", set())):
            with patch.object(writer, "CODEX_SESSION_DIRS", (sessions,)), patch.object(
                writer, "run", return_value=f"p400\nf5\na{access}\nG{flags};0x0\nn{path}\ni42\nD0x12\n"
            ):
                observed = writer.collect_open_rollouts({400})[400]
                self.assertEqual(observed, dict.fromkeys(expected, [18, 42]))
        linked = sessions / "link.jsonl"
        linked.symlink_to(path)
        self.assertIsNone(writer.read_metadata([str(linked)])[str(linked)])
        with patch.object(writer.os, "getuid", return_value=path.stat().st_uid + 1):
            self.assertIsNone(writer.read_metadata([str(path)])[str(path)])
        path.write_text('{"type":"session_meta","payload":[]}\n')
        self.assertIsNone(writer.read_metadata([str(path)])[str(path)])

    def test_optional_saved_command_cannot_break_other_panes(self):
        lines = (f"201 {os.getuid()} start-201\n",
                 f"cockpit:1.1\t%3\tcodex resume {SID}\n"
                 "cockpit:1.2\t%4\tmalformed\ttab\n")
        with patch.object(writer, "run", side_effect=lines):
            identities, saved = writer.collect_launch_context({201})
        self.assertEqual(identities[201]["pid"], 201)
        self.assertEqual(saved["cockpit:1.1"], ["%3", f"codex resume {SID}"])

    def test_launch_capture_preview_and_freeze_never_create_restore_authority(self):
        first = self.launch_observation()
        command = (f"codex resume --model model-name --config 'model_reasoning_effort=high' "
                   f"--no-alt-screen -C '{self.cwd}' {SID}")
        first["commands"][201] = command
        first["context"][1]["cockpit:1.1"][1] = command
        rows, references = self.capture_launch(first)
        text = self.document(rows) + "# codex-launch\t" + json.dumps(references) + "\n"
        self.source.write_text(text)
        for arguments in (("restore-preview", str(self.source)),
                          ("codex-restore", "all", str(self.source))):
            result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), *arguments],
                                    env=self.env, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("manual-only launch reference, current thread unverified", result.stdout)
            self.assertIn('"reasoning_effort": "high"', result.stdout)
            self.assertNotIn("codex resume", result.stdout)
        output = self.state / "tt/codex-cockpit.tsv"
        output.parent.mkdir(parents=True)
        output.write_text(text)
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "status"],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("restore: 0 exact, 1 unresolved", result.stdout)
        self.assertIn("launch references: 1 manual-only", result.stdout)
        with patch.object(writer, "cold_recovery_host_matches", return_value=True), patch.object(
            writer, "run", return_value="ext2/ext3\n"
        ):
            frozen = pathlib.Path(writer.freeze_recovery("codex", self.source, "cockpit"))
        frozen_rows = writer.parse_snapshot_rows(frozen.read_text())
        self.assertEqual(frozen_rows[0][1], "shell")
        self.assertEqual(frozen_rows[0][5], "")
        self.assertNotIn(SID, frozen.read_text())
        self.assertNotIn("# codex-launch", frozen.read_text())
        self.assertEqual(self.source.read_text(), text)

    def test_launch_preview_rejects_malformed_or_rebound_metadata_without_traceback(self):
        rows, references = self.capture_launch(self.launch_observation())
        base = self.document(rows)
        for changed in ([], {"cockpit:1.1": None}, {"cockpit:1.1": {}},
                        {"cockpit:1.1": dict(references["cockpit:1.1"], preferences=[])}):
            self.source.write_text(base + "# codex-launch\t" + json.dumps(changed) + "\n")
            result = subprocess.run([sys.executable, str(REPO / "bin/tt-codex-snapshot-writer"),
                                     "--preview-launch", str(self.source), "all", ""],
                                    env=self.env, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
        for field, value in (("pane", "%99"), ("cwd_sha256", "changed"),
                             ("preferences", {"unsafe": "arbitrary"}), ("writer", [])):
            changed = copy.deepcopy(references)
            changed["cockpit:1.1"][field] = value
            self.source.write_text(base + "# codex-launch\t" + json.dumps(changed) + "\n")
            with self.subTest(field=field), self.assertRaises(writer.SnapshotError):
                writer.preview_launch_references(self.source)
        # Preview must preserve the existing marker-validation failure too.
        self.source.write_text(base + '# pane-markers\t{}\n')
        result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "restore-preview", str(self.source)],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        for arguments in (("--preview-launch",), ("--read-daemon-record", "unexpected")):
            result = subprocess.run([sys.executable, str(REPO / "bin/tt-codex-snapshot-writer"), *arguments],
                                    env=self.env, cwd=self.root, capture_output=True, text=True, timeout=5)
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("Traceback", result.stderr)
        self.assertFalse((self.root / "--preview-launch").exists())

    def test_dead_agent_is_not_unresolved_live_evidence(self):
        panes = {"%1": ["cockpit:1.1", "%1", "100", "/dev/pts/1", "worker",
                        "codex", str(self.cwd), "1", "137"]}
        with patch.object(writer, "collect_panes", return_value=panes), patch.object(
            writer, "collect_processes", return_value={}
        ), patch.object(writer, "foreground_job", return_value=[]), patch.object(
            writer, "collect_commands", return_value={}
        ), patch.object(writer, "collect_open_rollouts", return_value={}), patch.object(
            writer, "collect_metadata", return_value={}
        ):
            row = writer.build_rows()[0]
            self.assertEqual(row[6], "unresolved")
            self.assertEqual(row[8:], ["exited", "137"])
            self.assertEqual(writer.live_session_evidence(), {})

    def test_current_nine_field_pane_contract(self):
        line = f"cockpit:1.1\t%1\t100\t/dev/pts/1\tworker\tcodex\t{self.cwd}\t0\t\n"
        with patch.object(writer, "run", return_value=line):
            self.assertEqual(writer.collect_panes()["cockpit:1.1"][2], "100")
        with patch.object(writer, "run", return_value=f"cockpit:1.1\t100\tworker\tcodex\t{self.cwd}\n"):
            with self.assertRaises(writer.SnapshotError):
                writer.collect_panes()

    def test_exited_identity_retention_requires_root_process_start_evidence(self):
        saved = copy.deepcopy(self.identity)
        saved["panes"]["cockpit:1.1"].update(
            dead="0", process={"pid": 200, "uid": os.getuid(), "start": "1234"}
        )
        current = copy.deepcopy(saved)
        current["panes"]["cockpit:1.1"]["dead"] = "1"
        for suffix in ([], ["running", ""], ["exited", "137"]):
            with self.subTest(suffix=suffix):
                self.source.write_text(
                    "# restore-identity\t" + json.dumps(saved) + "\n"
                    + "\t".join(self.row() + suffix) + "\n"
                )
                self.assertEqual(writer.previous_exit_rows(current)["cockpit:1.1"][5], SID)

    def test_exited_retention_rejects_coordinate_pid_and_server_reuse(self):
        saved = copy.deepcopy(self.identity)
        saved["panes"]["cockpit:1.1"]["process"] = {
            "pid": 200, "uid": os.getuid(), "start": "1234"
        }
        self.source.write_text(
            "# restore-identity\t" + json.dumps(saved) + "\n"
            + "\t".join(self.row() + ["exited", "137"]) + "\n"
        )
        cases = [
            ("server", "host", "another-host"), ("server", "inode", 99),
            ("server", "process", {"pid": 100, "start": "reused"}),
            ("pane", "session", "$99"), ("pane", "window", "@99"),
            ("pane", "pane", "%99"), ("pane", "pid", 201),
            ("pane", "dead", "0"), ("pane", "process", None),
            ("pane", "process", {"pid": 200, "uid": os.getuid(), "start": "reused"}),
            ("pane", "process", {"pid": 200, "uid": -1, "start": "1234"}),
        ]
        for section, key, value in cases:
            changed = copy.deepcopy(saved)
            target = changed["server"] if section == "server" else changed["panes"]["cockpit:1.1"]
            target[key] = value
            with self.subTest(section=section, key=key):
                self.assertEqual(writer.previous_exit_rows(changed), {})
        for process in (None, {}, {"pid": 200, "uid": os.getuid()}, {"start": "1234"}):
            current = copy.deepcopy(saved)
            current["panes"]["cockpit:1.1"]["process"] = process
            self.source.write_text(
                "# restore-identity\t" + json.dumps(current) + "\n"
                + "\t".join(self.row()) + "\n"
            )
            self.assertEqual(writer.previous_exit_rows(current), {})

    def test_exited_retention_rejects_missing_and_malformed_prior_evidence(self):
        for text in (
            "\t".join(self.row()) + "\n",
            "# restore-identity\t{}\n" + "\t".join(self.row()) + "\n",
            "# restore-identity\t" + json.dumps(self.identity) + "\n"
            + "\t".join(self.row() + ["exited", "bad"]) + "\n",
            "# restore-identity\t" + json.dumps(self.identity) + "\n"
            + "\t".join(self.row(sid="not-a-uuid")) + "\n",
        ):
            with self.subTest(text=text):
                self.source.write_text(text)
                self.assertEqual(writer.previous_exit_rows(self.identity), {})

    def test_exited_commands_are_rebuilt_never_replayed(self):
        pane = ["cockpit:1.1", "%3", "200", "", "", "", "", "1", "137"]
        with patch.object(writer, "collect_panes", return_value={"%3": pane}), patch.object(
            writer, "collect_processes", return_value={}
        ), patch.object(writer, "previous_exit_rows", return_value={"cockpit:1.1": self.row()}):
            row = writer.build_rows(identity=self.identity)[0]
        self.assertEqual(row[5:7], [SID, "exact"])
        self.assertEqual(row[8:], ["exited", "137"])
        self.assertIn(f"codex resume --no-alt-screen {SID}", row[7])
        self.assertNotIn("unsafe", row[7])
        self.assertEqual(row[2], str(self.cwd))

    def test_recovery_menu_table_keeps_rows_aligned_on_inherited_tty(self):
        picker = self.root / "fzf"
        picker.write_text("#!/bin/sh\nawk '/^Recovery status/{print}'\n")
        picker.chmod(0o700)
        env = dict(self.env, PATH=f"{self.root}:{self.env['PATH']}")
        command = ["/bin/bash", str(REPO / "bin/tt")]
        piped = subprocess.check_output(command, env=env, stdin=subprocess.DEVNULL, timeout=5)
        self.assertTrue(piped.startswith(b"Cockpit recovery\n\n  Autosave"))
        self.assertNotIn(b"\r", piped)

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        for disabled in (0, termios.OPOST, termios.ONLCR):
            with self.subTest(disabled=disabled):
                attrs = termios.tcgetattr(slave)
                attrs[1] = (attrs[1] | termios.OPOST | termios.ONLCR) & ~disabled
                termios.tcsetattr(slave, termios.TCSANOW, attrs)
                before = termios.tcgetattr(slave)
                subprocess.run(command, env=env, stdin=subprocess.DEVNULL, stdout=slave,
                               check=True, timeout=5)
                output = bytearray()
                while select.select([master], [], [], 0)[0]:
                    output.extend(os.read(master, 4096))
                self.assertEqual(output, piped.replace(b"\n", b"\r\n"))
                self.assertEqual(termios.tcgetattr(slave), before)

    def test_status_reports_exits_separately_from_live_work(self):
        rows = [
            self.row() + ["exited", "137"],
            self.row(target="cockpit:1.2", sid=OTHER_SID) + ["running", ""],
        ]
        output = self.state / "tt/codex-cockpit.tsv"
        output.parent.mkdir(parents=True)
        output.write_text(self.document(rows))
        result = subprocess.run(
            ["/bin/bash", str(REPO / "bin/tt"), "status"],
            env=self.env, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("owner exits: 1 exited, 1 failed", result.stdout)
        self.assertIn("work state: 1 waiting, 0 spinning", result.stdout)

    def test_status_reads_full_binding_table_and_matches_exact_mouse_keys(self):
        stub = self.root / "tmux"
        stub.write_text('''#!/bin/sh
if [ "$*" = "list-keys -T root" ]; then
  cat "$TEST_BINDINGS"
fi
''')
        stub.chmod(0o700)
        bindings = self.root / "bindings"
        env = dict(self.env, TT_TMUX_BIN=str(stub), TEST_BINDINGS=str(bindings))
        for table, expected in (
            ('bind-key -T root MouseDown1StatusRight run-shell -b "tt codex-snapshot --quiet"\n'
             'bind-key -T root MouseDown3StatusRight display-menu -T "CX SAVE"\n',
             "menu: left=bound right=bound"),
            ('bind-key -T root M-MouseDown1StatusRight run-shell -b "tt codex-snapshot"\n'
             'bind-key -T root MouseDown3StatusRight display-message "display-menu"\n'
             'bind-key -T root F1 display-message "MouseDown1StatusRight codex-snapshot"\n',
             "menu: left=missing right=missing"),
        ):
            with self.subTest(expected=expected):
                bindings.write_text(table)
                result = subprocess.run(["/bin/bash", str(REPO / "bin/tt"), "status"],
                                        env=env, text=True, capture_output=True, timeout=5)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)
                self.assertIn("history: 0/unlimited", result.stdout)

    def test_exact_metadata_ignores_picker_handles_and_rejects_ambiguity(self):
        job = [writer.Process(100, 1, 100, 100, "S", "pts/1", "codex")]
        opens = {100: {"current", "subagent"}}
        metadata = {"current": {"id": SID, "source": "cli"},
                    "subagent": {"id": OTHER_SID, "source": {"subagent": {}}}}
        self.assertEqual(writer.exact_session(job, opens, metadata), SID)
        metadata["subagent"]["source"] = "cli"
        self.assertEqual(writer.exact_session(job, opens, metadata), "")
        with patch.object(writer, "run", return_value="p100\nf4\nar\nG0x0;0x0\nn/current.jsonl\n"):
            self.assertEqual(dict(writer.collect_open_rollouts({100})), {})

    def test_agent_publication_uses_one_lock_and_preserves_empty_fields(self):
        output = self.state / "tt/agent-cockpit.tsv"
        lock = writer.acquire_snapshot_lock()
        self.addCleanup(lock.close)
        shell = self.row(target="factory2:1.1", kind="shell", status="shell", sid="")
        with patch.object(writer, "build_rows", return_value=[shell]), patch.object(
            writer, "run", return_value=f"factory2\t1\t{self.cwd}\t\t\n"
        ) as run:
            writer.publish_agent_snapshot(output)
        self.assertEqual(run.call_args.args[0][-1], "snapshot-records")
        self.assertEqual(writer.parse_tsv(output.read_text(), (5,))[0][3:], ["", ""])
        self.assertIsNone(writer.acquire_snapshot_lock())
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        history = self.state / "tt/history/agent-cockpit"
        self.assertEqual(len(list(history.glob("*.tsv"))), 1)
        with patch.object(writer, "build_rows", return_value=[shell]), patch.object(
            writer, "run", return_value=f"factory2\t1\t{self.cwd}\t\t\n"
        ):
            writer.publish_agent_snapshot(output)
        self.assertEqual(len(list(history.glob("*.tsv"))), 1)

    def test_agent_publication_canonical_roundtrip_ignores_launch_wrappers(self):
        output = self.root / "agents.tsv"
        collector = (f"factory2\t1\t{self.cwd}\tworker\t/bin/sh -c 'touch /unsafe'\n"
                     f"factory2\t2\t{self.cwd}\t\t/bin/sh -c 'exec zsh -il'\n")
        live = [self.row(target="factory2:1.1"),
                self.row(target="factory2:1.2", kind="shell", status="shell", sid="")]
        with patch.object(writer, "run", return_value=collector), patch.object(
            writer, "build_rows", return_value=live
        ):
            writer.publish_agent_snapshot(output)
        rows = writer.validate_recovery(output.read_text(), "agents", cold=True)
        self.assertEqual(rows[0][4], f"codex resume --no-alt-screen {SID}")
        self.assertEqual(rows[1][3:], ["", ""])
        self.assertNotIn("/bin/sh", output.read_text())
        self.assertNotIn("unsafe", output.read_text())

    def test_snapshot_history_retention_modes(self):
        for value, retained in ((None, 4), ("-1", 4), ("invalid", 4), ("0", 3), ("2", 2)):
            with self.subTest(limit=value), tempfile.TemporaryDirectory(dir=self.root) as directory:
                root = pathlib.Path(directory)
                history = root / "history"
                history.mkdir()
                previous = {}
                for number in range(3):
                    path = history / f"old-{number}.tsv"
                    path.write_text(f"old snapshot {number}\n")
                    os.utime(path, (number + 1, number + 1))
                    previous[path] = path.read_bytes()
                output = root / "current.tsv"
                output.write_text("current snapshot\n")
                with patch.dict(os.environ):
                    os.environ.pop("TT_SNAPSHOT_HISTORY_MAX", None)
                    if value is not None:
                        os.environ["TT_SNAPSHOT_HISTORY_MAX"] = value
                    writer.record_snapshot_history(output, history)
                self.assertEqual(len(list(history.glob("*.tsv"))), retained)
                if retained >= 3:
                    self.assertEqual({path: path.read_bytes() for path in previous}, previous)
                else:
                    self.assertEqual((history / "old-2.tsv").read_bytes(), previous[history / "old-2.tsv"])
                    self.assertFalse((history / "old-0.tsv").exists())
                    self.assertFalse((history / "old-1.tsv").exists())

    def test_unresolved_agent_publication_preserves_prior_evidence(self):
        output = self.root / "agents.tsv"
        output.write_text("preserve me\n")
        with patch.object(writer, "run", return_value=f"factory2\t1\t{self.cwd}\tworker\t\n"), patch.object(
            writer, "build_rows",
            return_value=[self.row(target="factory2:1.1", status="unresolved", sid="")],
        ), self.assertRaisesRegex(writer.UnresolvedAgentEvidence, "unresolved"):
            writer.publish_agent_snapshot(output)
        self.assertEqual(output.read_text(), "preserve me\n")

    def test_combined_autosave_continues_across_persistent_unresolved_agent_cycles(self):
        agent = self.state / "tt/agent-cockpit.tsv"
        agent_history = self.state / "tt/history/agent-cockpit"
        agent_history.mkdir(parents=True)
        previous = agent_history / "previous.tsv"
        agent.write_text("preserve manifest\n")
        previous.write_text("preserve history\n")
        preserved = {path: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
                     for path in (agent, previous)}
        codex = self.state / "tt/codex-cockpit.tsv"
        codex_history = self.state / "tt/history/codex-cockpit"
        operation = patch.object(writer, "collect_markers", side_effect=lambda rows, identity:
                                 {row[0]: "default" for row in rows})
        operation.start()
        self.addCleanup(operation.stop)
        write_snapshot, record_history = writer.write_snapshot, writer.record_snapshot_history

        def publish(rows, output=codex, header=None):
            self.assertIsNone(writer.acquire_snapshot_lock())
            self.assertEqual(output, codex)
            write_snapshot(rows, output, header)

        def archive(output=codex, history_dir=codex_history):
            self.assertIsNone(writer.acquire_snapshot_lock())
            self.assertEqual((output, history_dir), (codex, codex_history))
            record_history(output, history_dir)

        unresolved = self.row(target="factory2:1.1", kind="claude", sid="", status="unresolved")
        with patch.object(writer, "AUTOSAVE", True), patch.object(
            writer, "AGENT_ONLY", False
        ), patch.object(writer, "OUTPUT", codex), patch.object(
            writer, "run", return_value=f"factory2\t1\t{self.cwd}\tworker\t\n"
        ), patch.object(writer, "restore_identity", return_value=self.identity), patch.object(
            writer, "collect_window_names", return_value={"factory2:1": "main", "cockpit:1": "ops"}
        ), patch.object(
            writer, "write_snapshot", side_effect=publish
        ), patch.object(writer, "record_snapshot_history", side_effect=archive), patch.object(
            writer.signal, "signal"
        ), patch.object(writer.signal, "setitimer"), contextlib.redirect_stderr(io.StringIO()) as errors:
            for cycle in range(2):
                rows = [unresolved + ["running", ""],
                        self.row(title=f"cycle-{cycle}") + ["running", ""]]
                with patch.object(writer, "build_rows", return_value=rows):
                    self.assertEqual(writer.main(), 0)
                self.assertEqual(writer.parse_tsv(codex.read_text(), (10,)), rows)
                history = list(codex_history.glob("*.tsv"))
                self.assertEqual(len(history), cycle + 1)
                self.assertTrue(any(path.read_bytes() == codex.read_bytes() for path in history))
                self.assertEqual(list(agent_history.iterdir()), [previous])
                self.assertEqual(
                    {path: (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
                     for path in preserved}, preserved,
                )
        self.assertEqual(errors.getvalue().count("prior manifest/history preserved"), 2)
        with writer.acquire_snapshot_lock():
            pass

    def test_combined_collection_failure_and_agent_only_ambiguity_still_fail(self):
        for agent_only, error in (
            (False, writer.SnapshotError("collector failed")),
            (True, writer.UnresolvedAgentEvidence("unresolved")),
        ):
            with self.subTest(agent_only=agent_only), patch.object(
                writer, "AUTOSAVE", not agent_only
            ), patch.object(writer, "AGENT_ONLY", agent_only), patch.object(
                writer, "publish_agent_snapshot", side_effect=error
            ), patch.object(writer, "restore_identity") as identity, patch.object(
                writer, "write_snapshot"
            ) as publish, patch.object(writer, "record_snapshot_history") as history, patch.object(
                writer.signal, "signal"
            ), patch.object(writer.signal, "setitimer"), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(writer.main(), 1)
            identity.assert_not_called()
            publish.assert_not_called()
            history.assert_not_called()

    def test_old_writer_new_tt_returns_busy_without_changing_evidence(self):
        output = self.state / "tt/agent-cockpit.tsv"
        lock = writer.acquire_snapshot_lock()
        self.addCleanup(lock.close)
        output.write_text("preserve me\n")
        inode = writer.LOCK_PATH.stat().st_ino
        started = time.monotonic()
        result = subprocess.run(
            ["/bin/bash", str(REPO / "bin/tt"), "snapshot-capture"],
            env=self.env, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 75, result.stderr)
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(output.read_text(), "preserve me\n")
        self.assertEqual(writer.LOCK_PATH.stat().st_ino, inode)

    def test_new_writer_old_tt_fails_without_publishing(self):
        staged = self.root / "old-tt"
        staged.mkdir()
        shutil.copy2(REPO / "bin/tt-codex-snapshot-writer", staged / "tt-codex-snapshot-writer")
        (staged / "tt").write_text("#!/bin/sh\nexit 2\n")
        (staged / "tt").chmod(0o700)
        output = self.state / "tt/codex-cockpit.tsv"
        output.parent.mkdir(parents=True)
        output.write_text("preserve me\n")
        result = subprocess.run(
            [sys.executable, str(staged / "tt-codex-snapshot-writer"), "--autosave", str(output)],
            env=self.env, capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 1)
        self.assertEqual(output.read_text(), "preserve me\n")

    def test_stale_flock_metadata_does_not_replace_lock_inode(self):
        writer.LOCK_PATH.parent.mkdir(parents=True)
        writer.LOCK_PATH.write_text("999999\t0\n")
        inode = writer.LOCK_PATH.stat().st_ino
        with writer.acquire_snapshot_lock():
            self.assertEqual(writer.LOCK_PATH.stat().st_ino, inode)

    def test_symlink_lock_is_rejected(self):
        writer.LOCK_PATH.parent.mkdir(parents=True)
        evidence = self.root / "evidence"
        evidence.write_text("unchanged\n")
        writer.LOCK_PATH.symlink_to(evidence)
        with self.assertRaises(OSError):
            writer.acquire_snapshot_lock()
        self.assertEqual(evidence.read_text(), "unchanged\n")

    def test_collection_timeout_preserves_output_and_reaps_owned_collector(self):
        output = self.root / "output"
        output.write_text("unchanged\n")
        self.patch("COMMAND_TIMEOUT_SECONDS", 0.05)
        self.patch("DEADLINE", time.monotonic() + 1)
        children = []
        original = subprocess.Popen
        def launch(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child
        diagnostic = io.StringIO()
        with patch.object(writer.subprocess, "Popen", side_effect=launch), contextlib.redirect_stderr(
            diagnostic
        ), self.assertRaisesRegex(writer.SnapshotError, "timed out collecting"):
            writer.run(["/bin/sh", "-c", "sleep 10 & wait"])
        self.assertEqual(len(children), 1)
        self.assertIsNotNone(children[0].returncode)
        self.assertTrue(children[0].stdout.closed)
        if diagnostic.getvalue():
            # macOS rejects a final group signal when only zombies remain;
            # retain that diagnostic, but always reap the direct child.
            self.assertEqual(sys.platform, "darwin")
            self.assertIn("collector cleanup incomplete: [Errno 1]", diagnostic.getvalue())
        self.assertEqual(output.read_text(), "unchanged\n")

    def test_failed_agent_collection_preserves_published_file(self):
        output = self.root / "agents.tsv"
        output.write_text("unchanged\n")
        with patch.object(writer, "run", side_effect=writer.SnapshotError("collector failed")):
            with self.assertRaises(writer.SnapshotError):
                writer.publish_agent_snapshot(output)
        self.assertEqual(output.read_text(), "unchanged\n")


class LinkedPaneTests(Fixture):
    def setUp(self):
        super().setUp()
        self.alias = "linked:2.1"
        self.identity["panes"][self.alias] = dict(
            self.identity["panes"]["cockpit:1.1"], session="$2")
        self.rows = [self.row(), self.row(target=self.alias)]
        self.patch("recovery_environment", lambda: [])

    def test_collector_retains_each_context_of_one_physical_pane(self):
        first = ["cockpit:1.1", "%3", "200", "/dev/pts/1", "worker",
                 "codex", str(self.cwd), "0", ""]
        second = [self.alias, *first[1:]]
        with patch.object(writer, "run", return_value="\n".join(
            "\t".join(row) for row in (first, second)
        ) + "\n"):
            panes = writer.collect_panes()
        self.assertEqual(set(panes), {"cockpit:1.1", self.alias})
        self.assertEqual({pane[1] for pane in panes.values()}, {"%3"})

    def test_collector_rejects_conflicting_record_or_duplicate_context(self):
        first = ["cockpit:1.1", "%3", "200", "/dev/pts/1", "worker",
                 "codex", str(self.cwd), "0", ""]
        for column, value in ((0, first[0]), (2, "201"), (3, "/dev/pts/2"),
                              (4, "changed"), (5, "claude"), (6, "/elsewhere"),
                              (7, "1")):
            second = [self.alias, *first[1:]]
            second[column] = value
            with self.subTest(column=column), patch.object(
                writer, "run", return_value="\t".join(first) + "\n" + "\t".join(second) + "\n"
            ), self.assertRaises(writer.SnapshotError):
                writer.collect_panes()

    def test_real_linked_window_is_collected_in_both_sessions(self):
        tmux = shutil.which("tmux")
        socket = str(self.root / "socket")

        def command(*args, check=True):
            return subprocess.run([tmux, "-u", "-S", socket, "-f", "/dev/null", *args],
                                  env=self.env, check=check, capture_output=True,
                                  text=True, timeout=5).stdout

        self.addCleanup(lambda: command("-N", "kill-session", "-t", "=linked", check=False))
        self.addCleanup(lambda: command("-N", "kill-session", "-t", "=cockpit", check=False))
        command("new-session", "-d", "-s", "cockpit", "sleep 60")
        command("-N", "new-session", "-d", "-s", "linked", "sleep 60")
        command("-N", "link-window", "-s", "cockpit:0", "-t", "linked:1")
        original_run = writer.run

        def isolated_run(args, **kwargs):
            if args[0] == writer.TMUX:
                return command("-N", *args[1:])
            return original_run(args, **kwargs)

        with patch.object(writer, "run", side_effect=isolated_run):
            panes = writer.collect_panes()
            identity = writer.restore_identity()
            # Exercise ps/lstart on Linux too; Darwin does not use /proc.
            with patch.object(writer.sys, "platform", "darwin"):
                portable_identity = writer.restore_identity()
        self.assertEqual(len(panes), 3)
        self.assertEqual(panes["cockpit:0.0"][1:], panes["linked:1.0"][1:])
        self.assertTrue(writer.same_physical_pane(
            identity["panes"]["cockpit:0.0"], identity["panes"]["linked:1.0"]))
        self.assertTrue(writer.same_physical_pane(
            portable_identity["panes"]["cockpit:0.0"], portable_identity["panes"]["linked:1.0"]))

    def test_existing_schema_retains_aliases_and_session_selection(self):
        for suffix in ([], ["running", ""]):
            text = self.document([row + suffix for row in self.rows])
            rows = writer.validate_recovery(text, "codex")
            self.assertEqual(len(rows), 2)
            self.assertEqual([row[0] for row in rows], ["cockpit:1.1", self.alias])
            self.assertTrue(all(row[7] == f"codex resume --no-alt-screen {SID}" for row in rows))
            selected = writer.validate_recovery(text, "codex", "session", "linked", cold=True)
            self.assertEqual([row[0] for row in selected], [self.alias])

    def test_legacy_duplicate_uuid_is_not_treated_as_a_link(self):
        with self.assertRaises(writer.SnapshotError):
            writer.validate_recovery(self.document(self.rows, identity=False), "codex")

    def test_conflicting_uuid_or_record_on_same_physical_pane_is_rejected(self):
        for field, value in (("sid", OTHER_SID), ("title", "different"),
                             ("cwd", str(self.root)), ("kind", "claude"),
                             ("command", "different command")):
            rows = [self.row(), self.row(target=self.alias, **{field: value})]
            with self.subTest(field=field), self.assertRaises(writer.SnapshotError):
                writer.validate_recovery(self.document(rows), "codex")

    def test_conflicting_physical_identity_is_rejected(self):
        for field, value in (("pane", "%4"), ("window", "@4"), ("pid", 201),
                             ("process", {"pid": 200, "uid": os.getuid(), "start": "other"}),
                             ("dead", "0")):
            with self.subTest(field=field):
                original = copy.deepcopy(self.identity["panes"][self.alias])
                self.identity["panes"][self.alias][field] = value
                with self.assertRaises(writer.SnapshotError):
                    writer.validate_recovery(self.document(self.rows), "codex")
                self.identity["panes"][self.alias] = original

    def restore(self, current=None, live=None, final=None):
        current = current or self.identity
        with patch.object(writer, "restore_identity", side_effect=[current, final or current]), \
             patch.object(writer, "build_rows", return_value=live or []), \
             patch.object(writer, "run", return_value="") as run, \
             contextlib.redirect_stdout(io.StringIO()):
            writer.restore_dead(self.source, "all", "")
        return run

    def test_dead_linked_agent_launches_once(self):
        self.document(self.rows)
        run = self.restore()
        self.assertEqual(run.call_count, 1)
        self.assertEqual(run.call_args.args[0][1:4], ["respawn-pane", "-t", "%3"])
        self.assertNotIn("-k", run.call_args.args[0])

    def live_identity(self):
        identity = copy.deepcopy(self.identity)
        for pane in identity["panes"].values():
            pane.update(dead="0", pid=201,
                        process={"pid": 201, "uid": os.getuid(), "start": "started"})
        return identity

    def test_live_aliases_skip_only_with_matching_physical_process(self):
        self.document(self.rows)
        run = self.restore(current=self.live_identity(), live=self.rows)
        run.assert_not_called()
        live = {row[0]: row for row in self.rows}
        for identity in (None, self.identity):
            with self.subTest(identity=identity), self.assertRaises(writer.SnapshotError):
                writer.running_session_target(live, self.rows[0], identity)
        for field, value in (("window", "@9"), ("pane", "%9"), ("pid", 999),
                             ("process", {"pid": 201, "uid": os.getuid(), "start": "changed"})):
            identity = self.live_identity()
            identity["panes"][self.alias][field] = value
            with self.subTest(field=field), self.assertRaises(writer.SnapshotError):
                writer.running_session_target(live, self.rows[0], identity)

    def test_alias_drift_after_preflight_refuses_every_launch(self):
        self.document(self.rows)
        changed = copy.deepcopy(self.identity)
        changed["panes"][self.alias]["pane"] = "%9"
        with patch.object(writer, "restore_identity", side_effect=[self.identity, changed]), \
             patch.object(writer, "build_rows", return_value=[]), \
             patch.object(writer, "run") as run, self.assertRaises(writer.SnapshotError):
            writer.restore_dead(self.source, "all", "")
        run.assert_not_called()

    def test_cold_link_within_same_session_refuses_before_creation_or_freeze(self):
        self.identity["panes"]["cockpit:2.1"] = dict(self.identity["panes"]["cockpit:1.1"])
        self.document([self.row(), self.row(target="cockpit:2.1")])
        for operation in (
            lambda: writer.recover_cold("codex", self.source, "cockpit", "0"),
            lambda: writer.freeze_recovery("codex", self.source, "cockpit"),
        ):
            with patch.object(writer, "run") as run, patch.object(
                writer, "private_disk_directory"
            ) as disk, self.assertRaisesRegex(writer.SnapshotError, "cannot reconstruct linked windows"):
                operation()
            run.assert_not_called()
            disk.assert_not_called()

    def test_conflict_preserves_published_snapshot_and_history(self):
        original = self.document(self.rows)
        history = self.state / "tt/history/codex-cockpit"
        history.mkdir(parents=True)
        previous = history / "previous.tsv"
        previous.write_text(original)
        rows = [self.row(), self.row(target=self.alias, sid=OTHER_SID)]
        with patch.object(writer, "AUTOSAVE", False), patch.object(writer, "AGENT_ONLY", False), \
             patch.object(writer, "restore_identity", return_value=self.identity), \
             patch.object(writer, "build_rows", return_value=rows), \
             patch.object(writer, "write_snapshot") as publish, \
             patch.object(writer, "record_snapshot_history") as archive, \
             patch.object(writer.signal, "setitimer"), \
             contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(writer.main(), 1)
        publish.assert_not_called()
        archive.assert_not_called()
        self.assertEqual(self.source.read_text(), original)
        self.assertEqual(previous.read_text(), original)

    def test_linked_snapshot_publishes_all_contexts_and_deduplicates_history(self):
        history = self.state / "tt/history/codex-cockpit"
        operation = patch.object(writer, "collect_markers", side_effect=lambda rows, identity:
                                 {row[0]: "default" for row in rows})
        operation.start()
        self.addCleanup(operation.stop)
        write_snapshot, record_history = writer.write_snapshot, writer.record_snapshot_history
        rows = [row + ["exited", ""] for row in self.rows]
        with patch.object(writer, "AUTOSAVE", False), patch.object(writer, "AGENT_ONLY", False), \
             patch.object(writer, "restore_identity", return_value=self.identity), \
             patch.object(writer, "build_rows", return_value=rows), \
             patch.object(writer, "run", return_value="cockpit:1\t@2\tops\nlinked:2\t@2\tops\n"), \
             patch.object(writer, "write_snapshot", side_effect=lambda rows, header:
                          write_snapshot(rows, self.source, header)), \
             patch.object(writer, "record_snapshot_history", side_effect=lambda:
                          record_history(self.source, history)), \
             patch.object(writer.signal, "setitimer"):
            self.assertEqual(writer.main(), 0)
            first = self.source.read_bytes()
            self.assertEqual(writer.parse_snapshot_rows(first.decode()), rows)
            self.assertEqual(writer.saved_window_names(first.decode()), {"cockpit:1": "ops", "linked:2": "ops"})
            self.assertEqual(writer.saved_restore_identity(first.decode()), self.identity)
            self.assertEqual(len(list(history.glob("*.tsv"))), 1)
            self.assertEqual(writer.main(), 0)
            self.assertEqual(self.source.read_bytes(), first)
            self.assertEqual(len(list(history.glob("*.tsv"))), 1)
            for row in rows:
                row[3] = "updated title"
            self.assertEqual(writer.main(), 0)
            self.assertEqual(len(list(history.glob("*.tsv"))), 2)
            self.assertEqual(writer.parse_snapshot_rows(self.source.read_text()), rows)


class CollectorCancellationTests(Fixture):
    def setUp(self):
        super().setUp()
        self.staged_writer = self.root / "tt-codex-snapshot-writer"
        shutil.copy2(REPO / "bin/tt-codex-snapshot-writer", self.staged_writer)
        self.collector = self.root / "tt"
        self.collector.write_text(f"#!{sys.executable}\n" + textwrap.dedent("""\
            import json, os, pathlib, signal, time
            root = pathlib.Path(__file__).parent
            def publish(name, value):
                temporary = root / (name + '.tmp')
                temporary.write_text(value)
                temporary.replace(root / name)
            publish('collector-pid', str(os.getpid()))
            child = os.fork()
            if child == 0:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                for fd in (0, 2):
                    os.close(fd)
                publish('grandchild-ready', str(os.getpid()))
                while True:
                    time.sleep(1)
            def terminate(signum, frame):
                publish('term-seen', 'ready')
                os._exit(0)
            signal.signal(signal.SIGTERM, terminate)
            while not (root / 'grandchild-ready').exists():
                time.sleep(.005)
            publish('collector-ready', json.dumps([os.getpid(), child]))
            while True:
                time.sleep(1)
            """))
        self.collector.chmod(0o700)
        self.launcher = self.root / 'launch-writer.py'
        self.launcher.write_text(textwrap.dedent("""\
            import importlib.machinery, importlib.util, json, os, pathlib
            import signal, subprocess, sys, time
            root = pathlib.Path(__file__).parent
            source = root / 'tt-codex-snapshot-writer'
            sys.argv = [str(source), *sys.argv[1:]]
            loader = importlib.machinery.SourceFileLoader('fixture_writer', str(source))
            spec = importlib.util.spec_from_loader(loader.name, loader)
            writer = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = writer
            loader.exec_module(writer)
            original = subprocess.Popen
            children = []
            original_defer = writer.defer_interrupts
            deferrals = 0
            def defer():
                global deferrals
                deferrals += 1
                if deferrals == 2 and os.environ.get('FIXTURE_CLEANUP_SIGNAL'):
                    os.kill(os.getpid(), int(os.environ['FIXTURE_CLEANUP_SIGNAL']))
                return original_defer()
            writer.defer_interrupts = defer
            original_deliver = writer.deliver_interrupt
            deliveries = 0
            def deliver():
                global deliveries
                deliveries += 1
                original_deliver()
                if deliveries == 2 and os.environ.get('FIXTURE_OPTIONAL_MISSING') == 'checkpoint':
                    os.kill(os.getpid(), signal.SIGTERM)
            writer.deliver_interrupt = deliver
            def ready():
                deadline = time.monotonic() + 3
                while not (root / 'test-admitted').exists():
                    if time.monotonic() >= deadline:
                        raise RuntimeError('fixture readiness timed out')
                    time.sleep(.005)
            def launch(*args, **kwargs):
                try:
                    process = original(*args, **kwargs)
                except OSError:
                    if os.environ.get('FIXTURE_OPTIONAL_MISSING') == 'pending':
                        os.kill(os.getpid(), signal.SIGTERM)
                    raise
                children.append(process)
                if os.environ.get('FIXTURE_LAUNCH_SIGNALS'):
                    ready()
                    for signum in os.environ['FIXTURE_LAUNCH_SIGNALS'].split(','):
                        os.kill(os.getpid(), int(signum))
                if os.environ.get('FIXTURE_EXCEPTION'):
                    def communicate(*args, **kwargs):
                        ready()
                        errors = {
                            'runtime': RuntimeError('fixture communication failed'),
                            'timeout': subprocess.TimeoutExpired('fixture', 1),
                            'unicode': UnicodeError('fixture decoder failed'),
                            'keyboard': KeyboardInterrupt(),
                            'system': SystemExit(23),
                        }
                        raise errors[os.environ['FIXTURE_EXCEPTION']]
                    process.communicate = communicate
                return process
            subprocess.Popen = launch
            if os.environ.get('FIXTURE_OPTIONAL_MISSING'):
                def optional():
                    writer.run([str(root / 'missing')], required=False)
                    (root / 'optional-returned').touch()
                    return 0
                writer.dispatch = optional
            if os.environ.get('FIXTURE_SWALLOWED_ERROR'):
                def swallowed():
                    try:
                        raise ValueError('fixture read error')
                    except ValueError:
                        os.kill(os.getpid(), signal.SIGTERM)
                    return 0
                writer.dispatch = swallowed
            try:
                raise SystemExit(writer.cli())
            finally:
                (root / 'wait-result').write_text(json.dumps([
                    {'pid': child.pid, 'returncode': child.returncode,
                     'pipes_closed': all(stream is None or stream.closed for stream in
                                         (child.stdin, child.stdout, child.stderr))}
                    for child in children
                ]))
            """))
        self.env['TT_TMUX_BIN'] = str(self.collector)
        self.source.write_text('previous snapshot\n')
        self.history = self.state / 'tt/history/agent-cockpit/previous.tsv'
        self.history.parent.mkdir(parents=True)
        self.history.write_text('previous history\n')
        with writer.acquire_snapshot_lock():
            self.lock_inode = writer.LOCK_PATH.stat().st_ino
        self.preserved = {p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                          for p in (self.source, self.history)}
        self.fixture_pids = []
        self.addCleanup(self.cleanup_collectors)
        self.sentinel = subprocess.Popen(
            [sys.executable, '-c', 'import time; time.sleep(60)'],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
        def finish_sentinel():
            if self.sentinel.poll() is None:
                self.sentinel.terminate()
            self.sentinel.wait(timeout=3)
        self.addCleanup(finish_sentinel)

    def wait_for(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(.01)
        self.fail('owned fixture did not reach its expected state')

    def running(self, pid):
        result = subprocess.run(['/bin/ps', '-p', str(pid), '-o', 'stat='],
                                capture_output=True, text=True, timeout=1)
        self.assertIn(result.returncode, (0, 1), result.stderr)
        return result.returncode == 0 and not result.stdout.strip().startswith('Z')

    def cleanup_collectors(self):
        grandchild = self.root / 'grandchild-ready'
        if grandchild.exists() and int(grandchild.read_text()) not in self.fixture_pids:
            self.fixture_pids.append(int(grandchild.read_text()))
        if self.fixture_pids and any(self.running(pid) for pid in self.fixture_pids):
            try:
                os.killpg(self.fixture_pids[0], signal.SIGKILL)
            except ProcessLookupError:
                pass
            for pid in self.fixture_pids:
                self.wait_for(lambda: not self.running(pid))

    def start_writer(self, arguments=None, **environment):
        process = subprocess.Popen(
            [sys.executable, '-B', str(self.launcher),
             *(arguments or ['--agent-snapshot', str(self.source)])],
            env={**self.env, **environment}, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            start_new_session=True,
        )
        def finish():
            if process.poll() is None:
                process.kill()
            process.communicate(timeout=3)
        self.addCleanup(finish)
        leader = self.root / 'collector-pid'
        self.wait_for(leader.exists)
        self.fixture_pids = [int(leader.read_text())]
        ready = self.root / 'collector-ready'
        self.wait_for(ready.exists)
        self.fixture_pids = json.loads(ready.read_text())
        self.assertEqual(os.getpgid(self.fixture_pids[0]), self.fixture_pids[0])
        self.assertEqual(os.getpgid(self.fixture_pids[1]), self.fixture_pids[0])
        (self.root / 'test-admitted').write_text('ready')
        return process

    def assert_preserved(self):
        self.assertEqual({p: (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
                          for p in self.preserved}, self.preserved)
        self.assertEqual(writer.LOCK_PATH.stat().st_ino, self.lock_inode)
        with writer.acquire_snapshot_lock():
            pass

    def assert_finished(self, process, status, diagnostic):
        stdout, stderr = process.communicate(timeout=6)
        self.assertEqual(stdout, '')
        observation = json.loads((self.root / 'wait-result').read_text())
        self.assertEqual(len(observation), 1)
        self.assertEqual(observation[0]['pid'], self.fixture_pids[0])
        self.assertIsNotNone(observation[0]['returncode'], observation)
        self.assertTrue(observation[0]['pipes_closed'], observation)
        for pid in self.fixture_pids:
            self.wait_for(lambda: not self.running(pid))
        self.assertEqual(process.returncode, status, stderr)
        self.assertIn(diagnostic, stderr)
        self.assertIsNone(self.sentinel.poll())
        self.assert_preserved()

    def test_sigterm_reaps_collector_and_stops_its_grandchild(self):
        process = self.start_writer()
        process.send_signal(signal.SIGTERM)
        self.assert_finished(process, 143, 'SIGTERM')

    def test_sigint_reaps_collector_and_stops_its_grandchild(self):
        process = self.start_writer()
        process.send_signal(signal.SIGINT)
        self.assert_finished(process, 130, 'SIGINT')

    def test_control_query_uses_the_same_cancellation_boundary(self):
        process = self.start_writer(['--control-query', 'server-pid'])
        process.send_signal(signal.SIGTERM)
        self.assert_finished(process, 143, 'SIGTERM')

    def test_recovery_query_uses_the_same_cancellation_boundary(self):
        proof = self.root / 'completion.json'
        proof.write_text('{}')
        process = self.start_writer(['--verify-cold-completion', str(proof)])
        process.send_signal(signal.SIGINT)
        self.assert_finished(process, 130, 'SIGINT')

    def test_repeated_signals_during_cleanup_keep_first_status(self):
        process = self.start_writer()
        process.send_signal(signal.SIGINT)
        self.wait_for((self.root / 'term-seen').exists)
        for signum in (signal.SIGTERM, signal.SIGALRM, signal.SIGINT):
            process.send_signal(signum)
        self.assert_finished(process, 130, 'SIGINT')

    def test_sigterm_during_constructor_handoff_waits_for_ownership(self):
        process = self.start_writer(FIXTURE_LAUNCH_SIGNALS=f'{signal.SIGTERM},{signal.SIGINT}')
        self.assert_finished(process, 143, 'SIGTERM')

    def test_sigint_during_constructor_handoff_waits_for_ownership(self):
        process = self.start_writer(FIXTURE_LAUNCH_SIGNALS=str(signal.SIGINT))
        self.assert_finished(process, 130, 'SIGINT')

    def test_alarm_during_constructor_handoff_waits_for_ownership(self):
        process = self.start_writer(FIXTURE_LAUNCH_SIGNALS=str(signal.SIGALRM))
        self.assert_finished(process, 1, 'timed out collecting')

    def test_total_deadline_stops_descendant_after_leader_exits(self):
        process = self.start_writer(TT_SNAPSHOT_TOTAL_TIMEOUT_SECONDS='1')
        self.assert_finished(process, 1, 'timed out collecting')

    def test_command_timeout_stops_descendant_after_leader_exits(self):
        process = self.start_writer(['--control-query', 'server-pid'],
                                    TT_SNAPSHOT_COMMAND_TIMEOUT_SECONDS='1')
        self.assert_finished(process, 2, 'timed out collecting')

    def test_signal_during_timeout_cleanup_keeps_timeout_diagnostic(self):
        process = self.start_writer(['--control-query', 'server-pid'],
                                    TT_SNAPSHOT_COMMAND_TIMEOUT_SECONDS='1')
        self.wait_for((self.root / 'term-seen').exists)
        process.send_signal(signal.SIGTERM)
        process.send_signal(signal.SIGALRM)
        self.assert_finished(process, 2, 'timed out collecting')

    def test_unexpected_communication_exception_cleans_up(self):
        process = self.start_writer(FIXTURE_EXCEPTION='runtime')
        self.assert_finished(process, 1, 'fixture communication failed')

    def test_signal_at_cleanup_entry_preserves_failure_and_reaps(self):
        process = self.start_writer(FIXTURE_EXCEPTION='runtime',
                                    FIXTURE_CLEANUP_SIGNAL=str(signal.SIGTERM))
        self.assert_finished(process, 1, 'fixture communication failed')

    def test_alarm_at_cleanup_entry_preserves_timeout_and_reaps(self):
        process = self.start_writer(FIXTURE_EXCEPTION='timeout',
                                    FIXTURE_CLEANUP_SIGNAL=str(signal.SIGALRM))
        self.assert_finished(process, 1, 'timed out collecting')

    def test_sigint_at_cleanup_entry_preserves_decoder_failure_and_reaps(self):
        process = self.start_writer(FIXTURE_EXCEPTION='unicode',
                                    FIXTURE_CLEANUP_SIGNAL=str(signal.SIGINT))
        self.assert_finished(process, 1, 'collector returned invalid UTF-8')

    def test_optional_launch_error_does_not_swallow_pending_cancellation(self):
        self.assert_cli_cancellation(FIXTURE_OPTIONAL_MISSING='pending')

    def test_optional_launch_return_is_outside_exception_handler(self):
        self.assert_cli_cancellation(FIXTURE_OPTIONAL_MISSING='checkpoint')

    def test_successful_dispatch_delivers_cancellation_after_swallowed_error(self):
        self.assert_cli_cancellation(FIXTURE_SWALLOWED_ERROR='1')

    def assert_cli_cancellation(self, **environment):
        result = subprocess.run(
            [sys.executable, '-B', str(self.launcher)],
            env={**self.env, **environment},
            capture_output=True, text=True, timeout=3,
        )
        self.assertEqual(result.returncode, 143, result.stderr)
        self.assertEqual(result.stdout, '')
        self.assertIn('SIGTERM', result.stderr)
        self.assertFalse((self.root / 'optional-returned').exists())
        self.assertEqual(json.loads((self.root / 'wait-result').read_text()), [])
        self.assert_preserved()

    def test_early_decoder_exception_cleans_up(self):
        process = self.start_writer(FIXTURE_EXCEPTION='unicode')
        self.assert_finished(process, 1, 'collector returned invalid UTF-8')

    def test_system_exit_during_communication_cleans_up(self):
        process = self.start_writer(FIXTURE_EXCEPTION='system')
        self.assert_finished(process, 23, '')

    def test_keyboard_interrupt_during_communication_cleans_up(self):
        process = self.start_writer(FIXTURE_EXCEPTION='keyboard')
        self.assert_finished(process, -signal.SIGINT, 'KeyboardInterrupt')

    def test_native_utf8_failure_does_not_signal_a_reaped_group(self):
        children = []
        original = subprocess.Popen
        def launch(*args, **kwargs):
            child = original(*args, **kwargs)
            children.append(child)
            return child
        with patch.object(writer.subprocess, 'Popen', side_effect=launch), patch.object(
            writer.os, 'killpg', wraps=os.killpg
        ) as killpg, self.assertRaisesRegex(writer.SnapshotError, 'invalid UTF-8'):
            writer.run([sys.executable, '-c', "import os; os.write(1, b'\\xff')"])
        self.assertEqual(children[0].returncode, 0)
        self.assertTrue(children[0].stdout.closed)
        killpg.assert_not_called()

    def test_normal_text_and_optional_collector_behavior_is_preserved(self):
        output = writer.run([sys.executable, '-c',
                             "import sys; data=sys.stdin.read(); "
                             "sys.stdout.write(data); sys.stdout.write('a\\r\\nb\\rc\\n')"],
                            input_text='hello\n')
        self.assertEqual(output, 'hello\na\nb\nc\n')
        self.assertEqual(writer.run([str(self.root / 'missing')], required=False), '')
        self.assertEqual(writer.run(['/usr/bin/false'], required=False), '')
        with self.assertRaisesRegex(writer.SnapshotError, 'missing collector'):
            writer.run([str(self.root / 'missing')])


class ShellRecordFeedTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = pathlib.Path(temporary.name)
        self.manifest = self.root / "manifest.tsv"
        self.manifest.write_text("")
        self.source = (REPO / "bin/tt").read_text()
        self.bash = os.environ.get("TMUX_CI_BASH") or shutil.which("bash") or "/bin/bash"

    def shell(self, names, script, **values):
        functions = []
        for name in names:
            prefix = f"{name}() {{\n"
            self.assertEqual(self.source.count("\n" + prefix), 1, name)
            functions.append(prefix + self.source.split("\n" + prefix, 1)[1].split("\n}\n", 1)[0] + "\n}\n")
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.root), "LC_ALL": "C",
               "MANIFEST": str(self.manifest), **values}
        code = "set -euo pipefail\n" + "\n".join(functions) + "\n" + script
        with subprocess.Popen(
            [self.bash, "--noprofile", "--norc", "-c", code], env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        ) as child:
            try:
                stdout, stderr = child.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(child.pid, signal.SIGKILL)
                child.communicate(timeout=1)
                self.fail("synthetic record reader timed out")
        return subprocess.CompletedProcess([], child.returncode, stdout, stderr)

    def assert_ok(self, result, expected):
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, expected)
        self.assertEqual(result.stderr, "")

    def collector(self, rows):
        return self.shell(
            ["tsv_records", "manifest_title_for", "fallback_title_for_path",
             "collect_agent_cockpit_state"],
            """
agent_cockpit_manifest() { printf '%s\\n' "$MANIFEST"; }
agent_cockpit_state_file() { printf '%s\\n' /fixture/unused; }
fake_tmux() { [[ "$1" == list-panes ]]; printf '%s' "$PANE_ROWS"; }
TMUX_BIN=fake_tmux
TMUX_PANE_TITLE_FORMAT=pane-title
collect_agent_cockpit_state
""", PANE_ROWS=rows,
        )

    def test_timer_preserves_history_policy(self):
        for value in (None, "-1", "0", "2"):
            with self.subTest(limit=value):
                env = {} if value is None else {"TT_SNAPSHOT_HISTORY_MAX": value}
                result = self.shell(["shell_quote", "codex_snapshot_timer_launch_command"], """
tt_self_command() { printf 'tt'; }
TMUX_BIN=/fixture/tmux
codex_snapshot_timer_launch_command token 123 456 789 300
""", **env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("TT_SNAPSHOT_HISTORY_MAX=" + (value or "-1"), result.stdout)

    def test_menu_exposes_supported_cyan_and_violet_markers(self):
        result = self.shell(["show_pane_menu"], """
tt_self_command() { printf 'tt'; }
shell_quote() { printf '%s' "$1"; }
fake_tmux() { printf '%s\\n' "$@"; }
TMUX_BIN=fake_tmux
show_pane_menu %7 P P fixture-client
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        menu = result.stdout.splitlines()
        for color, key in (("cyan", "5"), ("violet", "6")):
            offset = menu.index("Marker " + color)
            self.assertEqual(menu[offset + 1], key)
            self.assertIn("tt marker set #{pane_id} " + color, menu[offset + 2])
        result = self.shell(
            ["pane_marker_color", "pane_marker_window_style",
             "pane_marker_active_style", "apply_pane_marker_style"], """
fake_tmux() { printf '%s\\n' "$*"; }
TMUX_BIN=fake_tmux
apply_pane_marker_style %7 cyan
apply_pane_marker_style %7 violet
""")
        self.assertEqual(result.returncode, 0, result.stderr)
        for marker, color in (("cyan", "#7dcfff"), ("violet", "#bb9af7")):
            self.assertIn("set-option -pt %7 @tt_marker " + marker, result.stdout)
            self.assertIn("set-option -pt %7 @tt_marker_color " + color, result.stdout)

    def test_recovery_config_keeps_literal_shell_placeholders(self):
        result = subprocess.run(
            [self.bash, str(REPO / "bin/tt"), "recovery-config"],
            env={"PATH": "/usr/bin:/bin", "HOME": str(self.root), "TT_TMUX_BIN": "/usr/bin/true"},
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        self.assertIn(r"set -as terminal-overrides ',xterm*:Ms=\E]52;%?%p1%l%t%p1%s%ec%;;%p2%s\007'",
                      result.stdout)
        self.assertEqual(len(result.stdout.encode()), 3544)
        # This native recovery config must retain every quote and shell placeholder.
        self.assertEqual(hashlib.sha256(result.stdout.encode()).hexdigest(),
                         "a9151815a73462821c1f4dc87892749ae9eebec12543668901b55aaa1ebd4033")

    def test_collector_preserves_large_rows_empty_fields_and_filters(self):
        title = "worker " + "x" * 4096
        selected = ["fixture", "studio", "1", "1", "2", "/fixture/work dir", title]
        rows = [selected, ["empty", "", "1", "2", "6", "/fixture/empty", ""]]
        for field, value in ((0, "ttm-hidden"), (1, "ops"), (1, "mobile"), (2, "2")):
            excluded = selected.copy()
            excluded[field] = value
            rows.append(excluded)
        expected = "# session\tpane\tdir\ttitle\tcommand\n"
        expected += f"fixture\t1\t/fixture/work dir\t{title}\t\nempty\t2\t/fixture/empty\tempty\t\n"
        self.assert_ok(self.collector("".join("\t".join(row) + "\n" for row in rows)), expected)

    def test_collector_rejects_malformed_late_row_before_emitting_header(self):
        valid = "fixture\tstudio\t1\t1\t6\t/fixture\t" + "x" * 4096 + "\n"
        for invalid in ("bad\trow\n", "bad\rfield\tstudio\t1\t1\t6\t/fixture\t\n",
                        "bad\x1cfield\tstudio\t1\t1\t6\t/fixture\t\n"):
            with self.subTest(invalid=invalid):
                result = self.collector(valid + invalid)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertIn("invalid snapshot fields", result.stderr)

    def test_manifest_title_lookup_keeps_empty_fields_and_early_return(self):
        title = "seed " + "x" * 4096
        self.manifest.write_text(f"fixture\t1\t/fixture/work dir\t{title}\t\n" * 8)
        result = self.shell(
            ["tsv_records", "manifest_title_for"],
            'manifest_title_for "$MANIFEST" fixture 1\n',
        )
        self.assert_ok(result, title + "\n")

    def test_manifest_metadata_keeps_assignments_in_current_shell(self):
        rows = [f"fixture\t{i}\t/fixture/work dir\t{'x' * 100}\t" for i in range(1, 41)]
        self.manifest.write_text("\n".join(rows) + "\n")
        result = self.shell(["tsv_records", "apply_agent_manifest_metadata"], """
calls=0
agent_kind_for_command() { printf '%s\\n' shell; }
fake_tmux() { calls=$((calls + 1)); }
set_pane_git_label() { calls=$((calls + 1)); }
TMUX_BIN=fake_tmux
apply_agent_manifest_metadata "$MANIFEST"
printf '%s\\n' "$calls"
""")
        self.assert_ok(result, "160\n")

    def test_dry_restore_keeps_match_count_and_never_executes_saved_commands(self):
        rows = [f"fixture:1.{i}\tcodex\t/fixture\t{'x' * 100}\tsh\tid\texact\tnever execute"
                for i in range(1, 41)]
        self.manifest.write_text("\n".join(rows) + "\n")
        result = self.shell(["tsv_records", "snapshot_records", "check_omp_preview", "codex_restore_matches",
                             "show_codex_launch_references", "codex_restore_execute"],
                            'codex_restore_execute all "" "$MANIFEST"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(result.stdout.splitlines()), 40)
        self.assertEqual(result.stderr, "dry run; add --execute to respawn matching panes\n")

    def test_hint_only_recovery_reports_manual_review_without_changing_selection(self):
        target = "cockpit:1.1"
        identity = {"version": 1, "panes": {target: {"pane": "%1"}}}
        references = {target: {"pane": "%1", "session_id": SID, "preferences": {},
                               "cwd_sha256": hashlib.sha256(b"/fixture").hexdigest(),
                               "foreground": {"pid": 10, "start": "start"},
                               "writer": {"pid": 20, "start": "start"}, "provenance": "local-daemon"}}
        self.manifest.write_text(
            "# restore-identity\t" + json.dumps(identity) + "\n"
            + "# codex-launch\t" + json.dumps(references) + "\n"
            + f"{target}\tcodex\t/fixture\tworker\tcodex\t\tunresolved\t\n"
        )
        history = self.root / "history"
        history.mkdir()
        older = history / "20200101.tsv"
        older.write_text(f"{target}\tcodex\t/fixture\tworker\tcodex\t{SID}\texact\tcodex resume {SID}\n")
        functions = ["show_codex_launch_references", "snapshot_has_recoverable_session", "latest_cockpit_snapshot"]
        setup = '''
codex_cockpit_snapshot_file() { printf '%s\\n' "$MANIFEST"; }
snapshot_history_dir() { printf '%s\\n' "$HISTORY"; }
'''
        result = self.shell(functions, setup + "latest_cockpit_snapshot --default cockpit\n",
                            SCRIPT_DIR=str(REPO / "bin"), HISTORY=str(history))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, str(older) + "\n")
        self.assertIn("Searching older exact history", result.stderr)
        self.assertIn("tt restore-preview", result.stderr)
        result = self.shell(functions, setup + 'latest_cockpit_snapshot "$MANIFEST" cockpit\n',
                            SCRIPT_DIR=str(REPO / "bin"), HISTORY=str(history))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")
        self.assertIn("For manual launch review, use tt restore-preview", result.stderr)

    def test_snapshot_display_keeps_all_panes_with_compact_hint_notice(self):
        rows = [f"fixture:1.{i}\tshell\t/fixture\tworker\tsh\t\tshell\t" for i in range(1, 85)]
        self.manifest.write_text("# codex-launch\t" + "x" * 40000 + "\n" + "\n".join(rows) + "\n")
        result = self.shell(["show_codex_snapshot"], 'show_codex_snapshot "$MANIFEST"\n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines()[1:], rows)
        self.assertIn("tt restore-preview", result.stdout.splitlines()[0])

    def test_recovery_guards_deduplicate_and_stop_on_denial(self):
        sessions = ["first", "second", "third"]
        self.manifest.write_text("".join(
            f"{session}\t{i}\t/fixture\t{'x' * 100}\t\n"
            for session in sessions for i in range(1, 11)
        ))
        for name, dependency in (
            ("require_recovery_manifest_sessions_absent", "require_recovery_session_absent"),
            ("require_operator_manifest_scopes", "require_operator_topology_scope"),
        ):
            with self.subTest(name=name):
                result = self.shell(["tsv_records", name], f"""
{dependency}() {{ local session="${{@: -1}}"; printf '%s\\n' "$session"; [[ "$session" != second ]]; }}
{name} "$MANIFEST"
""")
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "first\nsecond\n")
                self.assertEqual(result.stderr, "")

    def test_recovery_completion_feeds_every_verified_window(self):
        fake_writer = self.root / "tt-codex-snapshot-writer"
        fake_writer.write_text(
            "#!/bin/sh\nif [ \"$#\" -eq 2 ]; then printf '1\\n'; else printf '%s' \"$WINDOWS\"; fi\n"
        )
        fake_writer.chmod(0o700)
        windows = "".join(f"@{i}\n" for i in range(1, 161))
        result = self.shell(["finish_recovery_setup"], """
TMUX_BIN=unused
count=0
apply_recovery_theme() { return 99; }
install_agent_autosave_hooks() { return 99; }
apply_studio_pane_titles() { count=$((count + 1)); }
finish_recovery_setup unused
printf '%s\\n' "$count"
""", SCRIPT_DIR=str(self.root), WINDOWS=windows)
        self.assert_ok(result, "160\n")

    def test_long_scope_list_keeps_exact_match(self):
        scopes = ",".join(f"recover:fixture-{i}" for i in range(100))
        result = self.shell(["topology_scope_matches"], """
topology_scope_matches recover:fixture-99
if topology_scope_matches recover:fixture; then exit 99; fi
printf 'matched\\n'
""", TT_OPERATOR_TMUX_SCOPE=scopes)
        self.assert_ok(result, "matched\n")

    def test_long_timer_identity_keeps_owner_checks_and_stop_order(self):
        token = "token-" + "x" * 4096
        identity = f"1\t2\t42\t{token}\t100\t30"
        names = [
            "codex_snapshot_timer_success_fresh", "codex_snapshot_timer_owner_alive",
            "codex_snapshot_timer_identity_valid", "codex_snapshot_timer_state_available",
            "stop_codex_snapshot_timer_locked", "codex_snapshot_timer_stop_identity",
            "codex_snapshot_timer_same_owner",
        ]
        result = self.shell(names, """
stopping=0
id() { printf '42\\n'; }
date() { printf '110\\n'; }
kill() { if [[ "$1" == -TERM ]]; then stopping=1; else (( stopping == 0 )); fi; }
codex_snapshot_timer_process_uid() { printf '42\\n'; }
codex_snapshot_timer_process_command() { printf 'bash tt codex-snapshot-loop %s 2 42\\n' "$TOKEN"; }
codex_snapshot_timer_has_server_ancestor() { [[ "$1 $2" == "1 2" ]]; }
codex_snapshot_timer_controls_match() { [[ "$1" == 2 && "$2" == "$TOKEN" ]]; }
codex_snapshot_timer_server_pid() { printf '2\\n'; }
codex_snapshot_timer_desired_token() { printf '%s\\n' "$TOKEN"; }
codex_snapshot_timer_read_state() { printf '%s\\n' "$IDENTITY"; }
codex_snapshot_timer_unset_token_if_matches() { [[ "$1" == "$TOKEN" ]]; }
codex_snapshot_timer_success_fresh "$IDENTITY"
[[ "$TT_TIMER_SUCCESS_AGE" == 10 ]]
codex_snapshot_timer_owner_alive "$IDENTITY"
codex_snapshot_timer_identity_valid "$IDENTITY"
codex_snapshot_timer_state_available
[[ "$(stop_codex_snapshot_timer_locked)" == "$IDENTITY" ]]
codex_snapshot_timer_same_owner "$IDENTITY" "$IDENTITY"
if codex_snapshot_timer_same_owner "$IDENTITY" "${IDENTITY/token-/different-}"; then exit 99; fi
codex_snapshot_timer_stop_identity "$IDENTITY"
[[ "$stopping" == 1 ]]
printf 'verified\\n'
""", IDENTITY=identity, TOKEN=token)
        self.assert_ok(result, "verified\n")


if __name__ == "__main__":
    unittest.main()

"""Menu safety on a disposable server, HOME and PTY; never use the default socket."""
import fcntl
import json
import os
from pathlib import Path
import pty
import re
import select
import shlex
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
TMUX = shutil.which("tmux")


class MenuTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="tt-menu-")
        self.root = Path(self.tmp.name)
        self.socket = str(self.root / "socket")
        self.env = {"HOME": str(self.root), "PATH": "/usr/bin:/bin",
                    "TERM": "xterm-256color",
                    "LC_ALL": "en_US.UTF-8" if sys.platform == "darwin" else "C.UTF-8",
                    "TT_TMUX_BIN": TMUX}
        self.children = []
        self.fds = []
        self.addCleanup(self.cleanup)
        self.pane = self.tmux("new-session", "-d", "-s", "fixture", "-x", "100",
                              "-y", "40", "-P", "-F", "#{pane_id}", "sleep 120",
                              create=True).strip()
        self.other = self.tmux("new-window", "-d", "-t", "fixture",
                               "-P", "-F", "#{pane_id}", "sleep 120").strip()
        self.tmux("bind-key", "-n", "F12", "set-option", "-g", "@fixture_ack", "1")
        self.master, slave = pty.openpty()
        self.fds.extend((self.master, slave))
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        self.children.append(subprocess.Popen(
            [TMUX, "-N", "-S", self.socket, "attach-session", "-t", "fixture"],
            env=self.env, stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True))
        self.client = self.wait(lambda: self.tmux("list-clients", "-F", "#{client_name}").strip())
        self.env["TMUX"] = self.socket + ",0,0"

    def cleanup(self):
        self.tmux("kill-session", "-t", "=fixture", check=False)
        for child in self.children:
            if child.poll() is None:
                child.terminate()
            try:
                child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait(timeout=3)
            if child.stdout:
                child.stdout.close()
            if child.stderr:
                child.stderr.close()
        for fd in self.fds:
            os.close(fd)
        self.tmp.cleanup()

    def tmux(self, *args, create=False, check=True):
        result = subprocess.run([TMUX, "-S", self.socket, "-f", "/dev/null",
                                 *([] if create else ["-N"]), *args],
                                env=self.env, text=True, capture_output=True, timeout=5)
        if check:
            self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def wait(self, predicate):
        end = time.monotonic() + 5
        while time.monotonic() < end:
            value = predicate()
            if value:
                return value
            time.sleep(0.02)
        self.fail("fixture condition timed out")

    def output(self, text):
        data = bytearray()
        def received():
            if select.select([self.master], [], [], 0.03)[0]:
                data.extend(os.read(self.master, 65536))
            return text.encode() in data
        try:
            self.wait(received)
        except AssertionError as exc:
            raise AssertionError(f"expected {text!r} in terminal output {bytes(data[-2000:])!r}") from exc

    def drain(self):
        while select.select([self.master], [], [], 0)[0]:
            os.read(self.master, 65536)

    def panes(self):
        return self.tmux("list-panes", "-a", "-F", "#{pane_id}:#{pane_pid}").splitlines()

    def test_launcher_explains_recovery_and_shows_saved_status_table(self):
        picker = self.root / "fzf"
        picker.write_text(
            '#!/bin/sh\nawk -v prefix="$TT_TEST_CHOICE" '
            "'{print > \"/dev/stderr\"} index($0,prefix) == 1 {print}'\n"
        )
        picker.chmod(0o700)
        snapshot = self.root / ".local/state/tt/codex-cockpit.tsv"
        snapshot.parent.mkdir(parents=True)
        saved = "fixture:1.1\tcodex\t/work\tNeeds review\tcodex\t\tunresolved\t\tsaved\t\n"
        snapshot.write_text(saved)

        def tt(choice, *args):
            result = subprocess.run(
                ["/bin/bash", str(ROOT / "bin/tt"), *args],
                env=dict(self.env, PATH=f"{self.root}:{self.env['PATH']}", TT_TEST_CHOICE=choice),
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return result

        status = tt("Recovery status  ·")
        self.assertIn("Save recovery snapshot  ·  Save window names", status.stderr)
        self.assertIn("Preview recovery snapshot  ·  See what can reopen (read-only)", status.stderr)
        self.assertIn("Detach from tmux  ·  Leave the session and agents running", status.stderr)
        self.assertIn("Close menu  ·  Dismiss the launcher", status.stderr)
        self.assertIn("Cockpit recovery", status.stdout)
        self.assertRegex(status.stdout, r"Resume plans\s+0 exact · 1 need review")
        self.assertNotIn(str(snapshot), status.stdout)
        plain = tt("", "status", "--plain")
        self.assertIn("restore: 0 exact, 1 unresolved", plain.stdout)
        self.assertIn(str(snapshot), plain.stdout)
        self.assertIn("Needs review", tt("Preview recovery snapshot  ·").stdout)
        self.assertEqual(tt("Close menu  ·").stdout, "")
        self.assertEqual(snapshot.read_text(), saved)

    def test_exit_detaches_only_the_interactive_client(self):
        self.tmux("respawn-pane", "-k", "-t", self.pane, "/bin/sh")
        before = self.panes()
        command = f"/bin/bash {shlex.quote(str(ROOT / 'bin/tt'))} exit"
        result = subprocess.run(["/bin/bash", str(ROOT / "bin/tt"), "exit"],
                                env=dict(self.env, TMUX_PANE=self.pane),
                                stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interactive tmux pane", result.stderr)

        second_master, second_slave = pty.openpty()
        self.fds.extend((second_master, second_slave))
        fcntl.ioctl(second_slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        client_env = {key: value for key, value in self.env.items() if key != "TMUX"}
        self.children.append(subprocess.Popen(
            [TMUX, "-N", "-S", self.socket, "attach-session", "-t", "fixture"],
            env=client_env, stdin=second_slave, stdout=second_slave, stderr=second_slave,
            start_new_session=True))
        second = self.wait(lambda: next((client for client in
                           self.tmux("list-clients", "-F", "#{client_name}").splitlines()
                           if client != self.client), ""))

        os.write(self.master, command.encode() + b"\r")
        self.output("cannot identify one client")
        self.assertCountEqual(self.tmux("list-clients", "-F", "#{client_name}").splitlines(),
                              [self.client, second])

        self.tmux("detach-client", "-t", second)
        os.write(self.master, command.encode() + b"\r")
        self.wait(lambda: not self.tmux("list-clients", "-F", "#{client_name}").strip())
        self.assertCountEqual(self.panes(), before)

    def test_window_tab_drag_and_picker(self):
        self.tmux("rename-window", "-t", self.pane, "OPS")
        self.tmux("rename-window", "-t", self.other, "L01")
        self.tmux("new-window", "-d", "-t", "fixture:", "-n", "L02", "sleep 120")
        for option, value in (
            ("mouse", "on"), ("status-position", "top"), ("status-left", " win "),
            ("status-right", ""), ("window-status-format", " [#W] "),
            ("window-status-current-format", " [#W] "), ("window-status-separator", ""),
        ):
            self.tmux("set-option", "-g", option, value)
        subprocess.run(
            [str(ROOT / "bin/tt"), "window-menu-bind", self.socket],
            env=self.env, capture_output=True, text=True, check=True, timeout=5,
        )
        self.tmux("refresh-client", "-t", self.client)
        self.output("[L02]")

        def mouse(button, x, y=1, release=False):
            os.write(self.master, f"\x1b[<{button};{x};{y}{'m' if release else 'M'}".encode())
            time.sleep(0.05)

        def order():
            return self.tmux("list-windows", "-t", "fixture", "-F", "#{window_name}").splitlines()

        def active_name():
            return self.tmux("display-message", "-p", "-t", "fixture:", "#{window_name}").strip()

        before = self.panes()
        mouse(0, 15)
        mouse(0, 15, release=True)
        self.wait(lambda: active_name() == "L01")
        self.assertEqual(order(), ["OPS", "L01", "L02"])

        time.sleep(0.35)
        mouse(0, 8)
        drag_client = "#{client_key_table}:#{@tt_tab_drag}"
        source = self.tmux("display-message", "-p", "-t", self.pane, "#{window_id}").strip()
        self.wait(lambda: self.tmux("display-message", "-p", "-c", self.client, drag_client)
                  .strip().endswith(f" 0.{source}"))
        self.tmux("select-window", "-t", self.other)
        mouse(32, 15)
        mouse(32, 22)
        mouse(0, 22, release=True)
        self.wait(lambda: order() == ["L02", "L01", "OPS"] and active_name() == "OPS")
        self.assertCountEqual(self.panes(), before)

        time.sleep(0.35)
        mouse(0, 8)
        mouse(32, 15)
        mouse(32, 15, y=4)
        mouse(0, 15, y=4, release=True)
        self.wait(lambda: active_name() == "L02")
        self.assertEqual(order(), ["L02", "L01", "OPS"])
        self.assertEqual(self.tmux("display-message", "-p", "#{pane_in_mode}").strip(), "0")

        mouse(0, 2)
        mouse(0, 2, release=True)
        self.wait(lambda: self.tmux("display-message", "-p", "#{pane_mode}").strip() == "tree-mode")
        os.write(self.master, b"q")
        self.wait(lambda: self.tmux("display-message", "-p", "#{pane_in_mode}").strip() == "0")

        self.tmux("link-window", "-s", "fixture:2", "-t", "fixture:10")
        self.tmux("refresh-client", "-t", self.client)
        self.wait(lambda: order() == ["L02", "L01", "OPS", "OPS"])
        time.sleep(0.35)
        mouse(0, 29)
        self.wait(lambda: self.tmux("display-message", "-p", "-t", "fixture:", "#{window_index}")
                  .strip() == "10")
        mouse(32, 22)
        mouse(32, 8)
        mouse(0, 8, release=True)
        self.wait(lambda: self.tmux("list-clients", "-F", "#{client_key_table}").strip() == "root")
        self.assertEqual(order(), ["L02", "L01", "OPS", "OPS"])

    def test_attention_inbox_badge_and_exact_pane_jump(self):
        self.tmux("set-environment", "-g", "PATH", f"{Path(TMUX).parent}:{self.env['PATH']}")
        subprocess.run(
            [str(ROOT / "bin/tt"), "window-menu-bind", self.socket],
            env=self.env, capture_output=True, text=True, check=True, timeout=5,
        )
        self.tmux("set-option", "-g", "mouse", "on")
        self.tmux("set-option", "-g", "status-position", "top")
        self.tmux("set-option", "-g", "status-interval", "1")
        self.tmux("set-option", "-g", "status-right", "#{E:@tt_inbox_badge} SAVE")
        self.tmux("bind-key", "-T", "root", "MouseDown1StatusRight",
                  "set-option", "-g", "@fixture_save_clicked", "1")
        self.tmux("refresh-client", "-t", self.client)

        def click(x, y=1):
            os.write(self.master, f"\x1b[<0;{x};{y}M\x1b[<0;{x};{y}m".encode())

        self.output("Inbox")
        click(91)
        self.output("Attention inbox is clear")
        self.assertEqual(self.tmux("display-message", "-p", "#{pane_in_mode}").strip(), "0")

        self.tmux("split-window", "-h", "-t", self.other, "sleep 120")
        self.tmux("select-window", "-t", self.pane)
        self.tmux("set-option", "-pt", self.other, "@tt_marker", "blue")
        self.tmux("set-option", "-pt", self.other, "window-style", "bg=blue")
        self.tmux(
            "respawn-pane", "-k", "-t", self.other, "/bin/sh", "-c",
            'PATH="$2:$PATH" /bin/bash "$1" waiting codex; exec sleep 120',
            "sh", str(ROOT / "bin/agent-attn-set"), str(Path(TMUX).parent),
        )
        pid = self.tmux("display-message", "-p", "-t", self.other, "#{pane_pid}").strip()
        self.wait(lambda: self.tmux("show-options", "-pt", self.other, "-qv", "@tt_attention_request")
                  .strip() == f"waiting/{pid}")
        self.assertEqual(self.tmux("show-options", "-pt", self.other, "-qv", "window-style").strip(), "bg=blue")
        self.tmux("set-option", "-pt", self.other, "@tt_base_title", "ready worker")
        self.tmux("set-option", "-pt", self.pane, "@tt_attention_request", "waiting/1")

        approval = self.tmux("new-window", "-d", "-t", "fixture:",
                             "-P", "-F", "#{pane_id}", "sleep 120").strip()
        self.tmux("set-option", "-pt", approval, "@tt_omp_state", "permission")
        self.tmux("set-option", "-pt", approval, "@tt_base_title", "approval worker")
        self.tmux("set-option", "-gw", "remain-on-exit", "on")
        exited = self.tmux("new-window", "-d", "-t", "fixture:",
                           "-P", "-F", "#{pane_id}", "exit 7").strip()
        self.wait(lambda: self.tmux("display-message", "-p", "-t", exited, "#{pane_dead}").strip() == "1")
        self.tmux("set-option", "-pt", exited, "@tt_agent_kind", "CODEX")
        self.tmux("set-option", "-pt", exited, "@tt_base_title", "exited worker")

        self.tmux("refresh-client", "-t", self.client)
        self.output("Inbox 3")
        click(89)
        self.wait(lambda: self.tmux("display-message", "-p", "#{pane_mode}").strip() == "tree-mode")
        screen = bytearray()

        def picker_rendered():
            if select.select([self.master], [], [], 0.03)[0]:
                screen.extend(os.read(self.master, 65536))
            return all(label in screen for label in (b"ready worker", b"approval worker", b"exited worker"))

        self.wait(picker_rendered)
        item = re.search(rb"\(([0-9A-Za-z])\)[^\n]*ready worker", screen)
        self.assertIsNotNone(item, bytes(screen))
        os.write(self.master, item.group(1))
        self.wait(lambda: self.tmux("display-message", "-p", "#{pane_id}").strip() == self.other)

        time.sleep(0.35)
        click(98)
        self.wait(lambda: self.tmux("show-options", "-gqv", "@fixture_save_clicked").strip() == "1")

    def test_review_and_handoff_inbox(self):
        self.tmux("rename-window", "-t", self.pane, "ops")
        self.tmux("rename-window", "-t", self.other, "l2")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "tt-inbox").symlink_to(ROOT / "bin/tt-inbox")
        path = os.pathsep.join(str(Path(shutil.which(tool)).parent) for tool in ("python3", "git", "tmux"))
        self.env["PATH"] = path + os.pathsep + self.env["PATH"]
        self.tmux("set-environment", "-g", "PATH", self.env["PATH"])
        self.tmux("set-environment", "-g", "TT_TMUX_BIN", TMUX)
        repo = self.root / "work tree"
        repo.mkdir()

        def git(*args):
            return subprocess.check_output(["git", "-C", str(repo), *args], env=self.env, text=True).strip()

        def commit(message):
            git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.com",
                "commit", "--allow-empty", "-qm", message)
            return git("rev-parse", "HEAD")

        git("init", "-q")
        old = commit("reviewed")
        head = commit("current")
        url = "https://github.com/example/project/pull/482"
        response = {"data": {"repository": {"pullRequest": {
            "title": "API cleanup", "state": "OPEN", "isDraft": False,
            "headRefOid": head, "baseRefOid": old, "reviewDecision": "REVIEW_REQUIRED",
            "mergeStateStatus": "BLOCKED", "comments": {"nodes": []},
            "reviews": {"nodes": [{"state": "APPROVED", "submittedAt": "2026-01-01",
                                   "url": url + "#pullrequestreview-1", "commit": {"oid": old}}]},
            "commits": {"nodes": [{"commit": {"oid": head, "statusCheckRollup": {"state": "SUCCESS"}}}]},
        }}}}
        payload = self.root / "response.json"
        payload.write_text(json.dumps(response))
        ghx = bin_dir / "ghx"
        ghx.write_text('#!/bin/sh\ncat "$HOME/response.json"\n')
        ghx.chmod(0o700)

        def tt(pane, *args, check=True):
            result = subprocess.run(["/bin/bash", str(ROOT / "bin/tt"), "inbox", "--pane", pane, *args],
                                    cwd=repo, env=self.env, capture_output=True, text=True, timeout=8)
            if check:
                self.assertEqual(result.returncode, 0, result.stderr)
            return result

        subprocess.run(["/bin/bash", str(ROOT / "bin/tt"), "window-menu-bind", self.socket],
                       env=self.env, capture_output=True, text=True, check=True, timeout=5)
        self.tmux("set-option", "-g", "status-position", "top")
        self.tmux("set-option", "-g", "mouse", "on")
        self.tmux("set-option", "-g", "status-right", "#{E:@tt_inbox_badge}")
        notes = self.root / "notes #1.txt"
        notes.write_text("targeted test log")
        handoff_args = ("handoff", "--to", "ops", "--title", "retry tests",
                        "--next", "integrate", "--evidence-note", "targeted checks passed",
                        "--evidence", str(notes))
        item_id = tt(self.other, *handoff_args).stdout.strip()
        self.assertIn("open Inbox from the ops window",
                      tt(self.other, "accept", item_id, head, check=False).stderr)
        review_id = tt(self.pane, "review", url).stdout.strip()
        self.assertEqual(json.loads(tt(self.pane, "list").stdout)[0]["review"]["GitHub"]["state"], "stale")
        self.tmux("refresh-client", "-t", self.client)
        self.output("Inbox 2")
        self.tmux("set-option", "-u", "-t", "fixture", "@tt_inbox_tasks")
        os.write(self.master, b"\x1b[<0;96;1M\x1b[<0;96;1m")
        self.output("stale")
        self.assertEqual(self.tmux("show-options", "-qv", "-t", "fixture", "@tt_inbox_tasks").strip(), "2")
        os.write(self.master, b"\r")
        self.output("review required")
        os.write(self.master, b"q")
        self.output("ready for ops")
        os.write(self.master, b"\x1b[B\r")
        self.output("Accept handoff")
        os.write(self.master, b"1")
        self.output("targeted test log")
        os.write(self.master, b"\r")
        self.tmux("display-message", "-c", self.client, "fixture popup closed")
        self.output("fixture popup closed")
        # Run the same callbacks from a real client and verify native menu actions.
        tt(self.pane, "--client", self.client, "details", item_id)
        self.output("Accept handoff")
        os.write(self.master, b"a")
        self.output("accepted by ops")
        self.assertEqual(json.loads(tt(self.pane, "list").stdout)[1]["head"], head)
        self.assertEqual(json.loads(tt(self.pane, "list").stdout)[1]["done"], "accepted")
        self.wait(lambda: self.tmux("display-message", "-p", "#{E:@tt_inbox_total}").strip() == "1")

        item_id = tt(self.other, *handoff_args).stdout.strip()
        commit("changed after handoff")
        self.assertIn("different revision", tt(self.pane, "accept", item_id, head, check=False).stderr)
        self.assertTrue(tt(self.pane, "accept", item_id, old, check=False).returncode)
        tt(self.pane, "dismiss", review_id)
        tt(self.other, "dismiss", item_id)
        self.tmux("set-option", "-pt", self.other, "@tt_omp_state", "permission")
        self.tmux("set-option", "-pt", self.other, "@tt_base_title", "new attention")
        self.drain()
        os.write(self.master, b"q")
        self.output("Approval needed")
        os.write(self.master, b"\r")
        self.wait(lambda: self.tmux("display-message", "-p", "#{pane_id}").strip() == self.other)

    def menu(self, target, key):
        self.drain()
        child = subprocess.Popen(
            [str(ROOT / "bin/tt"), "pane-menu", target, "P", "P", self.client],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.children.append(child)
        self.output("Respawn")
        os.write(self.master, key)
        action = {b"X": "Kill", b"R": "Respawn"}[key]
        self.output(f"{action} pane {target}? (y/n)")
        return child

    def test_pane_kill_and_respawn_cancel_leave_every_process(self):
        for key in (b"X", b"R"):
            before = self.panes()
            child = self.menu(self.pane, key)
            os.write(self.master, b"n")
            child.wait(timeout=3)
            self.assertEqual(self.panes(), before)

    def test_pane_confirmation_keeps_id_after_focus_change(self):
        before_other = [row for row in self.panes() if row.startswith(self.other + ":")]
        self.menu(self.pane, b"X")
        self.tmux("select-pane", "-t", self.other)
        os.write(self.master, b"y")
        self.wait(lambda: not any(row.startswith(self.pane + ":") for row in self.panes()))
        self.assertEqual(self.panes(), before_other)

    def test_stale_pane_never_kills_replacement(self):
        self.menu(self.pane, b"X")
        self.tmux("kill-pane", "-t", self.pane)
        replacement = self.tmux("split-window", "-d", "-t", self.other,
                                "-P", "-F", "#{pane_id}", "sleep 120").strip()
        before = self.panes()
        os.write(self.master, b"y\x1b[24~")
        self.wait(lambda: self.tmux("show-options", "-gqv", "@fixture_ack").strip() == "1")
        self.assertEqual(self.panes(), before)
        self.assertNotEqual(replacement, self.pane)

    def test_respawn_keeps_clicked_id_after_focus_change(self):
        before = self.panes()
        self.menu(self.pane, b"R")
        self.tmux("select-pane", "-t", self.other)
        os.write(self.master, b"y")
        self.wait(lambda: self.panes() != before)
        self.assertEqual([row for row in before if row.startswith(self.other + ":")],
                         [row for row in self.panes() if row.startswith(self.other + ":")])
        self.assertTrue(any(row.startswith(self.pane + ":") for row in self.panes()))

    def bindings(self, relative):
        text = (ROOT / relative).read_text()
        return [line for line in text.replace("\\\n", " ").splitlines()
                if re.match(r"bind -T root (?:M-)?MouseDown3(?:Pane|Status) ", line)]

    def test_owned_config_and_installer_target_mouse_socket_and_client(self):
        for relative in (".tmux.conf.local", "profiles/linux-server/tmux.conf.local"):
            bindings = self.bindings(relative)
            self.assertEqual(len(bindings), 4)
            for binding in bindings:
                parsed = subprocess.run([TMUX, "-N", "-S", self.socket, "source-file", "-"],
                                        input=binding + "\n", text=True, capture_output=True,
                                        env=self.env, timeout=5)
                self.assertEqual(parsed.returncode, 0, parsed.stderr)
            for key in ("MouseDown3Pane",):
                actual = self.tmux("list-keys", "-T", "root", key)
                self.assertIn("if-shell -F -t =", actual)
                self.assertIn("run-shell -b -t =", actual)
                self.assertIn("TMUX=#{q:socket_path},0,0", actual)
                self.assertIn("#{q:client_name}", actual)
                self.assertIn("mosh-client", actual)
                self.assertIn("ssh", actual)
                self.assertIn("send-keys -M", actual)
            alternate = self.tmux("list-keys", "-T", "root", "M-MouseDown3Pane")
            for retained in ("history-top", "history-bottom", "search-backward",
                             "copy-mode -q", "send-keys -l", "set-buffer",
                             "mouse_word", "mouse_line", "mouse_hyperlink"):
                self.assertIn(retained, alternate)
            self.assertEqual(alternate.count("confirm-before"), 2)
            if relative.startswith("profiles/"):
                for key in ("MouseDown3Status", "M-MouseDown3Status"):
                    actual = self.tmux("list-keys", "-T", "root", key)
                    self.assertIn('"New After" w { new-window -a }', actual)
                    self.assertIn('"New At End" W { new-window }', actual)
        for key in ("MouseDown1StatusRight", "MouseDown3StatusRight"):
            self.tmux("bind-key", "-T", "root", key, "display-message", "fixture CX SAVE")
        before = [self.tmux("list-keys", "-T", "root", key) for key in
                  ("MouseDown1StatusRight", "MouseDown3StatusRight")]
        result = subprocess.run([str(ROOT / "bin/tt"), "pane-menu-bind", self.socket],
                                env=self.env, capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        for key in ("MouseDown3Pane",):
            actual = self.tmux("list-keys", "-T", "root", key)
            self.assertIn("if-shell -F -t =", actual)
            self.assertIn("TMUX=#{q:socket_path},0,0", actual)
        self.assertEqual(alternate, self.tmux("list-keys", "-T", "root", "M-MouseDown3Pane"))
        self.assertEqual(before, [self.tmux("list-keys", "-T", "root", key) for key in
                                ("MouseDown1StatusRight", "MouseDown3StatusRight")])

    def test_config_pane_confirmations_display_literal_id(self):
        before = self.panes()
        for relative in (".tmux.conf.local", "profiles/linux-server/tmux.conf.local"):
            text = (ROOT / relative).read_text()
            commands = [cmd for cmd in re.findall(r'"(confirm-before [^"\n]+)"', text)
                        if " pane " in cmd]
            self.assertEqual(len(commands), 2)
            for command in commands:
                with self.subTest(config=relative, command=command):
                    args = shlex.split(command)
                    action = args[args.index("-p") + 1].split()[0]
                    key, target_command = {
                        "Kill": (b"X", ["kill-pane", "-t", "#{pane_id}"]),
                        "Respawn": (b"R", ["respawn-pane", "-k", "-t", "#{pane_id}"]),
                    }[action]
                    self.assertEqual(shlex.split(args[-1]), target_command)
                    self.drain()
                    # Use real menu expansion before confirm-before's strftime.
                    child = subprocess.Popen(
                        [TMUX, "-N", "-S", self.socket, "display-menu", "-c", self.client,
                         "-t", self.pane, "-T", "Confirmation fixture", "-x", "P", "-y", "P",
                         action, key.decode(), command],
                        env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                    self.children.append(child)
                    self.output("Confirmation fixture")
                    os.write(self.master, key)
                    self.output(f"{action} pane {self.pane}? (y/n)")
                    os.write(self.master, b"n")
                    self.assertEqual(child.wait(timeout=3), 0)
                    self.assertEqual(self.panes(), before)

    def test_mouse_click_on_inactive_pane_keeps_its_socket_and_id(self):
        for directory in (self.root / "bin", self.root / ".local/bin"):
            directory.mkdir(parents=True)
            (directory / "tt").symlink_to(ROOT / "bin/tt")
        self.tmux("set-option", "-g", "mouse", "on")
        self.tmux("select-window", "-t", self.pane)
        sibling = self.tmux("split-window", "-h", "-t", self.pane, "-P", "-F",
                            "#{pane_id}", "sleep 120").strip()
        before = self.panes()
        binding = next(line for line in self.bindings("profiles/linux-server/tmux.conf.local")
                       if line.startswith("bind -T root MouseDown3Pane "))
        result = subprocess.run([TMUX, "-N", "-S", self.socket, "source-file", "-"],
                                input=binding + "\n", env=self.env, text=True,
                                capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.drain()
        os.write(self.master, b"\x1b[<2;2;2M")
        self.output("Respawn")
        os.write(self.master, b"X")
        self.output("Kill pane " + self.pane)
        os.write(self.master, b"y")
        self.wait(lambda: not any(row.startswith(self.pane + ":") for row in self.panes()))
        self.assertEqual(self.panes(), [row for row in before if not row.startswith(self.pane + ":")])
        self.assertTrue(any(row.startswith(sibling + ":") for row in self.panes()))

    def test_missing_pane_is_refused_without_a_menu(self):
        result = subprocess.run(
            [str(ROOT / "bin/tt"), "pane-menu", "%99999", "P", "P", self.client],
            env=self.env, capture_output=True, text=True, timeout=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("can't find pane", result.stderr)

    def test_confirmation_stays_on_requested_client(self):
        other_master, other_slave = pty.openpty()
        self.fds.extend((other_master, other_slave))
        fcntl.ioctl(other_slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 100, 0, 0))
        self.children.append(subprocess.Popen(
            [TMUX, "-N", "-S", self.socket, "attach-session", "-t", "fixture"],
            env={key: value for key, value in self.env.items() if key != "TMUX"},
            stdin=other_slave, stdout=other_slave, stderr=other_slave,
            start_new_session=True))
        self.wait(lambda: len(self.tmux("list-clients", "-F", "#{client_name}").splitlines()) == 2)
        before = self.panes()
        child = self.menu(self.pane, b"R")
        os.write(self.master, b"n")
        child.wait(timeout=3)
        output = bytearray()
        while select.select([other_master], [], [], 0)[0]:
            output.extend(os.read(other_master, 65536))
        self.assertNotIn(b"Respawn pane", output)
        self.assertEqual(self.panes(), before)

    def test_window_actions_confirm_exact_id_on_the_requested_client(self):
        window = self.tmux("display-message", "-p", "-t", self.pane, "#{window_id}").strip()
        for relative in (".tmux.conf.local", "profiles/linux-server/tmux.conf.local"):
            text = (ROOT / relative).read_text()
            commands = [cmd for cmd in re.findall(r'"(confirm-before [^"\n]+)"', text)
                        if "window #{window_id}" in cmd]
            self.assertEqual(len(commands), 4)
            for command in commands:
                expanded = self.tmux("display-message", "-p", "-c", self.client,
                                     "-t", self.pane, command).strip()
                self.assertIn("-t " + window, expanded)
                self.assertIn(self.client, expanded)
                before = self.panes()
                self.drain()
                process = subprocess.Popen([TMUX, "-N", "-S", self.socket, *shlex.split(expanded)],
                                           env=self.env, stdout=subprocess.DEVNULL,
                                           stderr=subprocess.DEVNULL)
                self.children.append(process)
                self.output("? (y/n)")
                self.tmux("select-window", "-t", self.other)
                os.write(self.master, b"n")
                process.wait(timeout=3)
                self.assertEqual(self.panes(), before)

    def window_confirmation(self, action):
        text = (ROOT / ".tmux.conf.local").read_text()
        command = next(cmd for cmd in re.findall(r'"(confirm-before [^"\n]+)"', text)
                       if action in cmd)
        expanded = self.tmux("display-message", "-p", "-c", self.client,
                             "-t", self.pane, command).strip()
        self.drain()
        process = subprocess.Popen([TMUX, "-N", "-S", self.socket, *shlex.split(expanded)],
                                   env=self.env, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL)
        self.children.append(process)
        self.output("? (y/n)")
        return process

    def test_window_kill_keeps_id_after_focus_change(self):
        before = self.panes()
        process = self.window_confirmation("kill-window")
        self.tmux("select-window", "-t", self.other)
        os.write(self.master, b"y")
        process.wait(timeout=3)
        self.assertEqual(self.panes(), [row for row in before if row.startswith(self.other + ":")])

    def test_window_respawn_keeps_id_after_focus_change(self):
        before = self.panes()
        process = self.window_confirmation("respawn-window")
        self.tmux("select-window", "-t", self.other)
        os.write(self.master, b"y")
        process.wait(timeout=3)
        self.assertNotEqual(self.panes(), before)
        self.assertEqual([row for row in self.panes() if row.startswith(self.other + ":")],
                         [row for row in before if row.startswith(self.other + ":")])

    def test_stale_window_never_kills_replacement(self):
        process = self.window_confirmation("kill-window")
        self.tmux("kill-window", "-t", self.pane)
        self.tmux("new-window", "-d", "-t", "fixture", "sleep 120")
        before = self.panes()
        os.write(self.master, b"y\x1b[24~")
        self.wait(lambda: self.tmux("show-options", "-gqv", "@fixture_ack").strip() == "1")
        process.wait(timeout=3)
        self.assertEqual(self.panes(), before)


if __name__ == "__main__":
    unittest.main()

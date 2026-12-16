#!/usr/bin/env python3
"""Exercise display formats on a private socket without the base config worker."""

import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest


REPO = Path(__file__).resolve().parents[1]
LOCAL = (REPO / '.tmux.conf.local').read_text()
TT = (REPO / 'bin/tt').read_text()
HOST = '#{?@tt_host,#{@tt_host},#h}'
TITLE = HOST + ' ❐ #S ● #I #W'


def function(name):
    return re.search(r'^' + name + r'\(\) \{\n.*?^\}', TT, re.M | re.S)[0]


class HostLabelTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='tt-host-label-')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.home = self.root / 'home'
        (self.home / '.config/tt').mkdir(parents=True)
        self.socket = self.root / 'socket'
        self.tmux = shutil.which('tmux')
        self.assertIsNotNone(self.tmux, 'real tmux is required')
        self.env = {'HOME': str(self.home), 'PATH': os.environ['PATH'],
                    'XDG_CONFIG_HOME': str(self.home / '.config'),
                    'XDG_STATE_HOME': str(self.home / '.local/state'),
                    'SHELL': '/bin/sh', 'TERM': 'xterm-256color', 'LC_ALL': 'C.UTF-8'}
        wrapper = self.root / 'tmux'
        wrapper.write_text('#!/bin/sh\nexec ' + shlex.join(
            [self.tmux, '-S', str(self.socket), '-f', '/dev/null']) + ' "$@"\n')
        wrapper.chmod(0o700)
        self.env['TMUX_BIN'] = str(wrapper)
        self.run_tmux('new-session', '-d', '-s', 'fixture', '-n', 'first', '/bin/sleep 90')
        self.addCleanup(self.run_tmux, 'kill-session', '-t', '=fixture')
        self.run_tmux('set', '-gw', 'automatic-rename', 'off')
        self.native_host = self.run_tmux('display', '-p', '#h')

    def run_tmux(self, *args):
        return subprocess.run([self.tmux, '-S', str(self.socket), '-f', '/dev/null', *args],
                              env=self.env, check=True, capture_output=True, text=True,
                              timeout=5).stdout.rstrip('\n')

    def source(self, text):
        config = self.root / 'display.conf'
        config.write_text(text + '\n')
        self.run_tmux('source-file', str(config))

    def label(self, value='workstation'):
        (self.home / '.config/tt/host.conf').write_text(f'set -g @tt_host "{value}"\n')

    def local_display(self):
        # Never source the full configuration or its process-cleanup worker.
        self.source('\n'.join(line for line in LOCAL.splitlines() if
                              line.startswith(('source-file -q ~/.config/tt/host.conf',
                                               'set -g set-titles-string ',
                                               'set -g status-right '))))

    def worker_display(self):
        # The asynchronous theme owner consumes these variables, then normal
        # startup reapplies the local directives. Preserve that execution order.
        for variable, option in (('terminal_title', 'set-titles-string'),
                                 ('status_right', 'status-right')):
            value = re.search(r'^tmux_conf_theme_' + variable + r'="(.*)"$', LOCAL, re.M)[1]
            self.run_tmux('set', '-g', option, value)

    def recovery_theme(self):
        script = ('set -e\nagent_ready_format() { printf 0; }\n'
                  'ensure_tmux_rgb_terminfo() { :; }\n'
                  'set_agent_window_status_formats() { :; }\n' +
                  function('apply_recovery_theme') + '\napply_recovery_theme\n')
        subprocess.run(['/bin/bash', '-c', script], env=self.env, check=True,
                       capture_output=True, text=True, timeout=10)

    def assert_display(self, host):
        self.assertEqual(self.run_tmux('show', '-gv', 'set-titles-string'), TITLE)
        window = self.run_tmux('display', '-p', '#I #W')
        self.assertEqual(self.run_tmux('display', '-p', '#{E:set-titles-string}'),
                         f'{host} ❐ fixture ● {window}')
        raw = self.run_tmux('show', '-gv', 'status-right')
        self.assertIn('#{user}@' + HOST, raw)
        self.assertIn('%R %d %b', raw)
        self.assertNotIn('#(', raw)
        self.assertTrue(self.run_tmux('display', '-p', '#{E:status-right}').endswith('@' + host + ' '))

    def test_normal_and_asynchronous_reload(self):
        for label in (None, 'workstation', 'other-workstation'):
            with self.subTest(label=label):
                if label:
                    self.label(label)
                for _ in range(2):
                    self.local_display()
                    self.assert_display(label or self.native_host)  # worker may fail here
                    self.worker_display()
                    self.assert_display(label or self.native_host)
                    self.local_display()
                    self.assert_display(label or self.native_host)
                self.run_tmux('rename-window', '-t', 'fixture:', 'renamed')
                self.assert_display(label or self.native_host)
                self.run_tmux('rename-session', '-t', '=fixture', 'renamed-session')
                try:
                    self.assertIn(' ❐ renamed-session ● ', self.run_tmux(
                        'display', '-p', '#{E:set-titles-string}'))
                finally:
                    self.run_tmux('rename-session', '-t', '=renamed-session', 'fixture')

    def test_recovery_preserves_unconfigured_title(self):
        self.run_tmux('set', '-g', 'set-titles-string', 'custom #S #W')
        self.recovery_theme()
        self.assertEqual(self.run_tmux('show', '-gv', 'set-titles-string'), 'custom #S #W')
        self.label()
        for _ in range(2):
            self.recovery_theme()
            self.assert_display('workstation')

    def test_cold_recovery_then_theme(self):
        config = subprocess.run(['/bin/bash', '-c', function('recovery_server_config') +
                                 '\nrecovery_server_config'], env=self.env, check=True,
                                capture_output=True, text=True, timeout=5).stdout
        self.source(config)
        self.label()
        self.recovery_theme()
        self.assert_display('workstation')

    def test_linux_startup_and_final_worker_reload(self):
        linux = (REPO / 'profiles/linux-server/tmux.conf.local').read_text()
        for option in ('status-right', 'set-titles-string'):
            line = re.search(r'^set -g ' + option + r' .*$', linux, re.M)[0]
            decoded = re.sub(r'\\u([0-9A-Fa-f]{4})', lambda m: chr(int(m[1], 16)), line)
            desktop = re.search(r'^set -g ' + option + r' .*$', LOCAL, re.M)[0]
            self.assertEqual(decoded, desktop.removesuffix(' #!important'))
        # Source the real profile, including its optional host file, in order.
        # Its bindings stay deferred; the base configuration worker never runs.
        for label in (None, 'workstation', 'other-workstation'):
            with self.subTest(label=label):
                if label:
                    self.label(label)
                for _ in range(2):
                    self.source(linux)
                    self.assert_display(label or self.native_host)
                    # Model the base worker's default theme before its final
                    # local-profile reload, without running its cleanup hooks.
                    self.run_tmux('set', '-g', 'set-titles-string', '#h #S #W')
                    self.run_tmux('set', '-g', 'status-right', '#h')
                    self.source(linux)
                    self.assert_display(label or self.native_host)
                self.run_tmux('rename-window', '-t', 'fixture:', 'renamed')
                self.assert_display(label or self.native_host)


if __name__ == '__main__':
    unittest.main()

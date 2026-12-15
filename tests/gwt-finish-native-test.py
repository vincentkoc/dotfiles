#!/usr/bin/env python3
"""Disposable reader/supervisor fixtures; no live process census or activation."""

import ctypes
import contextlib
import errno
import hashlib
import importlib.util
import os
from pathlib import Path
import stat
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock


MODULE = Path(__file__).resolve().parents[1] / "bin/agent-worktree-ops/gwt_finish_safety.py"
SPEC = importlib.util.spec_from_file_location("finish_native", MODULE)
NATIVE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(NATIVE)


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.file = self.root / "source"
        self.file.write_bytes(b"source")
        NATIVE.DEADLINE = float("inf")

    def tearDown(self):
        NATIVE.DEADLINE = float("inf")
        self.temp.cleanup()

    def test_index_inventory_reads_exact_recorded_tree(self):
        revision = "a" * 40
        linked_commit = "b" * 40
        until = time.monotonic() + 1
        snap = {"path": self.root / "owner", "gitdir": self.root / "admin"}
        entry = (0o160000, linked_commit)
        git = mock.Mock(return_value=f"160000 commit {linked_commit}\tmodule\0")
        with mock.patch.object(NATIVE, "read_file", return_value=(b"index", (1, 2))), \
                mock.patch.object(NATIVE, "index_entries", return_value=({"module": entry}, None)):
            _, _, tree = NATIVE.index_inventory(
                snap, git, until, allow_empty_gitlinks=True, revision=revision)

        self.assertEqual(tree, {"module": entry})
        git.assert_called_once_with(
            snap["path"], "--no-replace-objects", "ls-tree", "-rz", "--full-tree", revision,
            deadline=until, capture_limit=32 * 1024 * 1024)

    def test_oversized_leaf_is_rejected_before_open(self):
        with mock.patch.object(NATIVE.os, "open") as opened:
            with self.assertRaisesRegex(NATIVE.Retain, "size"):
                NATIVE.read_file(self.file, time.monotonic() + 1, 5)
            opened.assert_not_called()

    def test_growth_cannot_exceed_bound_by_more_than_one_byte(self):
        with mock.patch.object(NATIVE.os, "read", return_value=b"1234567") as read:
            with self.assertRaisesRegex(NATIVE.Retain, "size-limit"):
                NATIVE.read_file(self.file, time.monotonic() + 1, 6)
            self.assertEqual(read.call_args.args[1], 7)

    def test_symlink_is_never_opened(self):
        link = self.root / "link"
        link.symlink_to(self.file)
        with self.assertRaisesRegex(NATIVE.Retain, "file-type"):
            NATIVE.read_file(link, time.monotonic() + 1)

    def test_operation_deadline_is_earlier_than_local_read_deadline(self):
        NATIVE.DEADLINE = time.monotonic() - 1
        with mock.patch.object(NATIVE.os, "open") as opened:
            with self.assertRaisesRegex(NATIVE.Retain, "deadline"):
                NATIVE.read_file(self.file, time.monotonic() + 10)
            opened.assert_not_called()

    def test_crlf_projection_matches_exact_bytes_across_chunks(self):
        raw = b"x" * 65535 + b"\n\nlast"
        expected = b"x" * 65535 + b"\r\n\r\nlast"
        projection = NATIVE.CrlfProjection(len(raw), len(expected))
        self.assertEqual(projection.write(raw[:65536]), 65536)
        self.assertEqual(projection.write(raw[65536:]), len(raw) - 65536)
        for digest, data in ((projection.original, raw), (projection.checkout, expected)):
            self.assertEqual(digest.hexdigest(), hashlib.sha1(
                b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest())
        self.assertEqual(projection.remaining, 0)

    def test_crlf_projection_rejects_noncanonical_blobs_and_physical_size_overflow(self):
        for raw in (b"lone\r", b"already\r\n", b"binary\0\n"):
            with self.subTest(raw=raw):
                projection = NATIVE.CrlfProjection(len(raw), len(raw) + raw.count(b"\n"))
                projection.write(raw)
                self.assertFalse(projection.matches(projection.original.hexdigest(),
                                                    projection.checkout.hexdigest()))
        projection = NATIVE.CrlfProjection(1, 1)
        projection.write(b"\n")
        self.assertFalse(projection.matches(projection.original.hexdigest(),
                                            projection.checkout.hexdigest()))

    def test_tracked_blob_streams_with_exact_size_and_chunk_bound(self):
        for data in (b"", b"source" * 32768):
            with self.subTest(size=len(data)):
                self.file.write_bytes(data)
                expected = NATIVE.file_identity(self.file.lstat())
                read = os.read
                def bounded_read(fd, size):
                    self.assertLessEqual(size, 65536)
                    return read(fd, size)
                with mock.patch.object(NATIVE.os, "read", side_effect=bounded_read):
                    digest, size = NATIVE.tracked_blob(self.file, time.monotonic() + 2,
                                                     expected, len(data))
                self.assertEqual(size, len(data))
                self.assertEqual(digest, hashlib.sha1(
                    b"blob " + str(len(data)).encode() + b"\0" + data).hexdigest())

    def test_tracked_blob_budget_and_nonregular_leaves_refuse_before_open(self):
        link = self.root / "link"
        link.symlink_to(self.file)
        fifo = self.root / "fifo"
        os.mkfifo(fifo)
        for path, limit in ((self.file, 5), (link, 100), (fifo, 100), (self.root, 100)):
            with self.subTest(path=path.name), mock.patch.object(NATIVE.os, "open") as opened:
                with self.assertRaisesRegex(NATIVE.Retain, "file-type-or-size"):
                    NATIVE.tracked_blob(path, time.monotonic() + 2,
                                        NATIVE.file_identity(path.lstat()), limit)
                opened.assert_not_called()

    def test_tracked_blob_replacement_before_or_during_open_refuses(self):
        for during_open in (False, True):
            with self.subTest(during_open=during_open):
                expected = NATIVE.file_identity(self.file.lstat())
                replacement = self.root / "replacement"
                replacement.write_bytes(b"source")
                opened = os.open
                def replace_then_open(path, flags):
                    if during_open:
                        replacement.replace(path)
                    return opened(path, flags)
                if not during_open:
                    replacement.replace(self.file)
                with mock.patch.object(NATIVE.os, "open", side_effect=replace_then_open), \
                        mock.patch.object(NATIVE.os, "read", wraps=os.read) as reads:
                    with self.assertRaisesRegex(NATIVE.Retain, "file-replaced"):
                        NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)
                reads.assert_not_called()

    def test_tracked_blob_collects_fragmented_positive_reads(self):
        expected = NATIVE.file_identity(self.file.lstat())
        read = os.read
        with mock.patch.object(NATIVE.os, "read", side_effect=lambda fd, size: read(fd, min(size, 2))):
            digest, size = NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)
        self.assertEqual((digest, size), (hashlib.sha1(b"blob 6\0source").hexdigest(), 6))

    def test_empty_tracked_blob_checks_deadline_after_eof(self):
        self.file.write_bytes(b"")
        expected = NATIVE.file_identity(self.file.lstat())
        read = os.read
        def expire(fd, size):
            result = read(fd, size)
            NATIVE.DEADLINE = time.monotonic() - 1
            return result
        with mock.patch.object(NATIVE.os, "read", side_effect=expire):
            with self.assertRaisesRegex(NATIVE.Retain, "deadline"):
                NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 0)

    def test_tracked_blob_rejects_readable_bytes_beyond_unchanged_metadata_size(self):
        self.file.write_bytes(b"")
        expected = NATIVE.file_identity(self.file.lstat())
        with mock.patch.object(NATIVE.os, "read", return_value=b"x"):
            with self.assertRaisesRegex(NATIVE.Retain, "file-size-changed"):
                NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 0)

    def test_tracked_blob_changes_during_read_refuse(self):
        for change in ("replace", "grow", "truncate", "rewrite"):
            with self.subTest(change=change):
                self.file.write_bytes(b"source")
                expected = NATIVE.file_identity(self.file.lstat())
                read = os.read
                changed = False
                def read_then_change(fd, size):
                    nonlocal changed
                    chunk = read(fd, size)
                    if not changed:
                        changed = True
                        if change == "replace":
                            replacement = self.root / "replacement"
                            replacement.write_bytes(b"source")
                            replacement.replace(self.file)
                        elif change == "grow":
                            with self.file.open("ab") as stream:
                                stream.write(b"extra")
                        elif change == "truncate":
                            self.file.write_bytes(b"")
                        else:
                            self.file.write_bytes(b"edited")
                    return chunk
                with mock.patch.object(NATIVE.os, "read", side_effect=read_then_change):
                    with self.assertRaisesRegex(NATIVE.Retain, "file-(size-)?changed"):
                        NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)

    def test_tracked_blob_short_read_and_deadline_refuse(self):
        expected = NATIVE.file_identity(self.file.lstat())
        with mock.patch.object(NATIVE.os, "read", return_value=b""):
            with self.assertRaisesRegex(NATIVE.Retain, "file-changed"):
                NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)
        read = os.read
        def expire_during_read(fd, size):
            chunk = read(fd, size)
            NATIVE.DEADLINE = time.monotonic() - 1
            return chunk
        with mock.patch.object(NATIVE.os, "read", side_effect=expire_during_read):
            with self.assertRaisesRegex(NATIVE.Retain, "deadline"):
                NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)
        with mock.patch.object(NATIVE.os, "open") as opened:
            with self.assertRaisesRegex(NATIVE.Retain, "deadline"):
                NATIVE.tracked_blob(self.file, time.monotonic() + 2, expected, 6)
            opened.assert_not_called()

    def test_split_and_unknown_index_extensions_refuse_without_git(self):
        import struct
        base = b"DIRC" + struct.pack(">II", 2, 0)
        for extension in (b"link", b"sdir", b"FSMN", b"nope", b"REUC"):
            body = base + extension + struct.pack(">I", 0)
            with self.subTest(extension=extension), self.assertRaisesRegex(NATIVE.Retain, "extension"):
                NATIVE.index_entries(body + hashlib.sha1(body).digest())

    def test_invalid_index_checksum_refuses(self):
        with self.assertRaisesRegex(NATIVE.Retain, "raw-index-invalid"):
            NATIVE.index_entries(b"DIRC" + b"\0" * 40)

    def test_index_budget_does_not_raise_ordinary_leaf_limit(self):
        self.file.write_bytes(b"x" * (NATIVE.LEAF_LIMIT + 1))
        with self.assertRaisesRegex(NATIVE.Retain, "file-type-or-size"):
            NATIVE.read_file(self.file, time.monotonic() + 5)
        data, _ = NATIVE.read_file(self.file, time.monotonic() + 5, NATIVE.INDEX_LIMIT)
        self.assertEqual(len(data), NATIVE.LEAF_LIMIT + 1)
        with self.file.open("wb") as stream:
            stream.truncate(NATIVE.INDEX_LIMIT + 1)
        with mock.patch.object(NATIVE.os, "open") as opened:
            with self.assertRaisesRegex(NATIVE.Retain, "file-type-or-size"):
                NATIVE.read_file(self.file, time.monotonic() + 5, NATIVE.INDEX_LIMIT)
            opened.assert_not_called()

    def test_index_parser_obeys_size_and_operation_deadline(self):
        body = b"DIRC" + struct.pack(">II", 2, 0) + b"TREE" + struct.pack(">I", 0)
        data = body + hashlib.sha1(body).digest()
        with mock.patch.object(NATIVE, "INDEX_LIMIT", len(data) - 1):
            with self.assertRaisesRegex(NATIVE.Retain, "raw-index-invalid"):
                NATIVE.index_entries(data)
        with mock.patch.object(NATIVE, "DEADLINE", time.monotonic() - 1):
            with self.assertRaisesRegex(NATIVE.Retain, "deadline"):
                NATIVE.index_entries(data)

    def resolve_undo_index(self, *payloads):
        body = b"DIRC" + struct.pack(">II", 2, 0)
        for payload in payloads:
            body += b"REUC" + struct.pack(">I", len(payload)) + payload
        return body + hashlib.sha1(body).digest()

    def test_resolve_undo_decodes_modes_missing_stages_and_path_bytes(self):
        first, second = bytes.fromhex("12" * 20), bytes.fromhex("34" * 20)
        for modes, stages in (
                (b"100644\0000\000120000\0", [[1, 0o100644, first.hex()], [3, 0o120000, second.hex()]]),
                (b"0\000100755\000120000\0", [[2, 0o100755, first.hex()], [3, 0o120000, second.hex()]]),
                (b"100644\000100755\0000\0", [[1, 0o100644, first.hex()], [2, 0o100755, second.hex()]])):
            with self.subTest(modes=modes):
                name = b"dir/[literal]\nname\xff"
                data = self.resolve_undo_index(name + b"\0" + modes + first + second)
                self.assertEqual(NATIVE.index_entries(data, allow_resolve_undo=True),
                                 ({}, {os.fsdecode(name): stages}))
        data = self.resolve_undo_index(b"a\0000\000100644\0000\0" + first
                                      + b"b\000100755\0000\0000\0" + second)
        self.assertEqual(NATIVE.index_entries(data, allow_resolve_undo=True)[1],
                         {"a": [[2, 0o100644, first.hex()]], "b": [[1, 0o100755, second.hex()]]})

    def test_resolve_undo_rejects_unsafe_duplicate_malformed_and_truncated_records(self):
        oid = bytes.fromhex("12" * 20)
        record = b"file\000100644\0000\0000\0" + oid
        malformed = [record + record, record + b"trailing", record + b"\0", b"file\0000\0000\0000\0",
                     b"file\000100644\0000\0000\0" + b"\0" * 20]
        malformed += [record[:end] for end in range(1, len(record))]
        malformed += [name + b"\000100644\0000\0000\0" + oid
                      for name in (b"", b"/root", b"dir/", b"dir//file", b".",
                                   b"..", b"dir/../file", b"dir/./file", b".git/file")]
        malformed += [b"file\0" + mode + b"\0000\0000\0" + oid
                      for mode in (b"", b"00", b"0100644", b"100664", b"160000",
                                   b"40000", b"-1", b"100648", b"100644 ")]
        for payload in malformed:
            with self.subTest(payload=payload), self.assertRaisesRegex(NATIVE.Retain, "resolve-undo"):
                NATIVE.index_entries(self.resolve_undo_index(payload), allow_resolve_undo=True)
        for payloads in ((record, record), (b"", record), (b"", b"")):
            with self.subTest(payloads=payloads), self.assertRaisesRegex(NATIVE.Retain, "duplicate-extension"):
                NATIVE.index_entries(self.resolve_undo_index(*payloads), allow_resolve_undo=True)

    def test_resolve_undo_declared_length_and_entry_bound_are_enforced(self):
        record = b"file\000100644\0000\0000\0" + bytes.fromhex("12" * 20)
        for size in (len(record) - 1, len(record) + 1, 0xffffffff):
            body = b"DIRC" + struct.pack(">II", 2, 0) + b"REUC" + struct.pack(">I", size) + record
            with self.subTest(size=size), self.assertRaises(NATIVE.Retain):
                NATIVE.index_entries(body + hashlib.sha1(body).digest(), allow_resolve_undo=True)
        with mock.patch.object(NATIVE, "ENTRY_LIMIT", 1), self.assertRaisesRegex(NATIVE.Retain, "entry-limit"):
            NATIVE.index_entries(self.resolve_undo_index(record + record.replace(b"file", b"next")),
                                 allow_resolve_undo=True)

    def test_raw_index_limit_is_not_the_discarded_tree_limit(self):
        import struct
        body = b"DIRC" + struct.pack(">II", 2, NATIVE.ENTRY_LIMIT + 1)
        with self.assertRaisesRegex(NATIVE.Retain, "raw-index-format-unsupported"):
            NATIVE.index_entries(body + hashlib.sha1(body).digest())

    def test_xattr_names_only_allow_bound_provenance(self):
        def listing(data, error=0):
            def call(path, buffer, size, *options):
                ctypes.set_errno(error)
                ctypes.memmove(buffer, data, len(data))
                return len(data) if not error else -1
            return call
        for data in (b"com.apple.ResourceFork\0", b"com.apple.quarantine\0",
                     b"com.apple.decmpfs\0", b"user.recovery\0",
                     b"com.apple.provenance\0com.apple.provenance\0", b"unterminated"):
            with self.subTest(names=data), mock.patch.object(NATIVE, "xattr_reader", return_value=(listing(data), ())):
                with self.assertRaises(NATIVE.Retain):
                    NATIVE.disposable_metadata(self.file, time.monotonic() + 1)
        with mock.patch.object(NATIVE, "xattr_reader", return_value=(listing(b"com.apple.provenance\0"), ())):
            self.assertEqual(NATIVE.disposable_metadata(self.file, time.monotonic() + 1),
                             ["com.apple.provenance"])
        with mock.patch.object(NATIVE, "xattr_reader", return_value=(listing(b"", errno.EPERM), ())):
            with self.assertRaisesRegex(NATIVE.Retain, "unavailable"):
                NATIVE.disposable_metadata(self.file, time.monotonic() + 1)

    @unittest.skipUnless(sys.platform == "darwin", "Darwin listxattr contract")
    def test_native_xattr_reader_requests_nofollow_and_compression_names(self):
        self.assertEqual(NATIVE.xattr_reader()[1], (0x21,))

    def test_working_and_admin_enumeration_stop_at_first_over_cap_entry(self):
        snap = {"path": str(self.root), "gitdir": str(self.root),
                "path_id": [self.root.stat().st_dev, self.root.stat().st_ino]}
        for admin, cap in ((False, 4), (True, 1024)):
            with self.subTest(admin=admin):
                consumed = []
                def population():
                    for n in range(cap + 1):
                        consumed.append(n)
                        self.assertLessEqual(len(consumed), cap)
                        yield types.SimpleNamespace(name=str(n), path=str(self.root / str(n)))
                with mock.patch.object(NATIVE.os, "scandir", return_value=contextlib.nullcontext(population())), \
                        mock.patch.object(NATIVE, "read_file", return_value=(b"", (1,))), \
                        mock.patch.object(NATIVE, "index_entries", return_value=({}, None)), \
                        mock.patch.object(NATIVE, "disposable_metadata", return_value=[]), \
                        mock.patch.object(NATIVE, "ENTRY_LIMIT", 4):
                    call = NATIVE.admin_inventory if admin else NATIVE.inventory
                    with self.assertRaisesRegex(NATIVE.Retain, "entry-limit|population"):
                        call(snap, mock.Mock(return_value=""), time.monotonic() + 2)
                self.assertEqual(len(consumed), cap)

    def test_real_working_directory_cap_is_checked_before_leaf_classification(self):
        for name in ("one", "two", "three"):
            (self.root / name).touch()
        snap = {"path": str(self.root), "gitdir": str(self.root),
                "path_id": [self.root.stat().st_dev, self.root.stat().st_ino]}
        with mock.patch.object(NATIVE, "read_file", return_value=(b"", (1,))), \
                mock.patch.object(NATIVE, "index_entries", return_value=({}, None)), \
                mock.patch.object(NATIVE, "ENTRY_LIMIT", 3):
            with self.assertRaisesRegex(NATIVE.Retain, "inventory-entry-limit"):
                NATIVE.inventory(snap, mock.Mock(return_value=""), time.monotonic() + 2)


class SupervisorTests(unittest.TestCase):
    def invoke(self, code, **kwargs):
        return NATIVE.supervise([sys.executable, "-I", "-c", code],
                                cwd="/", env=dict(os.environ), **kwargs)

    def test_actual_owned_child_exits_reaped_with_output_hash(self):
        result = self.invoke("print('fixture')")
        self.assertIsNone(result.failure)
        self.assertIsNone(result.failure_code)
        self.assertEqual(result.returncode, 0)
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])
        self.assertGreater(result.proof["pid"], 0)
        self.assertEqual(result.proof["stdout_sha256"], hashlib.sha256(b"fixture\n").hexdigest())

    def test_stdout_spool_is_chunked_and_counts_short_writes(self):
        size = 17_387_080
        class Sink:
            count = 0
            digest = hashlib.sha256()
            def write(inner, data):
                self.assertLessEqual(len(data), 65536)
                written = min(4096, len(data))
                inner.count += written
                inner.digest.update(data[:written])
                return written
        sink = Sink()
        result = self.invoke(f"import sys; sys.stdout.buffer.write(b'x' * {size})",
                             stdout_sink=sink, limit=size)
        self.assertIsNone(result.failure)
        self.assertEqual(result.stdout, b"")
        self.assertEqual(result.stdout_bytes, size)
        self.assertEqual(sink.count, size)
        self.assertEqual(result.proof["stdout_sha256"], sink.digest.hexdigest())
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])

    def test_stdout_spool_limit_is_checked_before_write(self):
        sink = mock.Mock()
        result = self.invoke("import sys; sys.stdout.buffer.write(b'x' * 11)",
                             stdout_sink=sink, limit=10)
        sink.write.assert_not_called()
        self.assertEqual(result.failure_code, "output-limit")
        self.assertEqual(result.stdout_bytes, 11)
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])

    def test_buffered_limit_retains_received_overflow_chunk(self):
        result = self.invoke("import sys; sys.stdout.buffer.write(b'x' * 11)", limit=10)
        self.assertEqual(result.failure_code, "output-limit")
        self.assertEqual(result.stdout, b"x" * 11)
        self.assertEqual(result.stdout_bytes, 11)

    def test_stdout_spool_stderr_keeps_independent_memory_bound(self):
        for size in (NATIVE.LEAF_LIMIT, NATIVE.LEAF_LIMIT + 1):
            with self.subTest(size=size), tempfile.TemporaryFile() as spool:
                result = self.invoke(f"import os; os.write(2, b'x' * {size})",
                                     stdout_sink=spool, limit=2 * NATIVE.LEAF_LIMIT)
            self.assertEqual(result.failure_code, "output-limit" if size > NATIVE.LEAF_LIMIT else None)
            self.assertLessEqual(len(result.stderr), NATIVE.LEAF_LIMIT)
            self.assertEqual(result.stderr_bytes, size)
            self.assertEqual(result.proof["stderr_sha256"], hashlib.sha256(b"x" * size).hexdigest())
            self.assertTrue(result.proof["reaped"])
            self.assertTrue(result.proof["group_absent"])

    def test_stdout_spool_error_reaps_child_and_keeps_byte_count(self):
        for result_value in (0, None, -1):
            with self.subTest(result_value=result_value):
                sink = mock.Mock()
                sink.write.return_value = result_value
                result = self.invoke("import os,time; os.write(1,b'fixture'); time.sleep(30)",
                                     stdout_sink=sink)
                self.assertIsNotNone(result.failure)
                self.assertEqual(result.stdout_bytes, 7)
                self.assertTrue(result.proof["reaped"])
                self.assertTrue(result.proof["group_absent"])
        sink = mock.Mock()
        sink.write.side_effect = OSError("private fixture")
        result = self.invoke("import os,time; os.write(1,b'fixture'); time.sleep(30)",
                             stdout_sink=sink)
        self.assertEqual(result.failure_code, "os-error")
        self.assertEqual(result.stdout_bytes, 7)
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])

    def test_timeout_kills_only_owned_group_and_reaps(self):
        result = self.invoke("import time; time.sleep(30)", timeout=0.05)
        self.assertIsNotNone(result.failure)
        self.assertEqual(result.failure, "Retain")
        self.assertEqual(result.failure_code, "deadline")
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])
        self.assertLess(result.proof["ended_monotonic"] - result.proof["started_monotonic"], 3)

    def test_bounded_input_larger_than_pipe_is_drained_with_output(self):
        data = b"fixture\n" * 32768
        result = self.invoke("import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())", input_data=data)
        self.assertIsNone(result.failure)
        self.assertEqual(result.stdout, data)
        self.assertTrue(result.proof["reaped"])

    def test_oversized_input_never_spawns_and_early_stdin_close_is_failure(self):
        with mock.patch.object(NATIVE.subprocess, "Popen") as spawn:
            result = self.invoke("pass", input_data=b"x" * (NATIVE.LEAF_LIMIT + 1))
        spawn.assert_not_called()
        self.assertIsNotNone(result.failure)
        result = self.invoke("import os; os.close(0)", input_data=b"x" * NATIVE.LEAF_LIMIT)
        self.assertIsNotNone(result.failure)
        self.assertTrue(result.proof["reaped"])

    def test_post_spawn_selector_failure_reaps_owned_child(self):
        with mock.patch.object(NATIVE.selectors, "DefaultSelector", side_effect=OSError("fixture")):
            result = self.invoke("import time; time.sleep(30)")
        self.assertIsNotNone(result.failure)
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])

    def test_spawn_failure_has_no_invented_pid_or_reap(self):
        with mock.patch.object(NATIVE.subprocess, "Popen", side_effect=OSError("fixture")):
            result = self.invoke("pass")
        self.assertIsNone(result.proof["pid"])
        self.assertFalse(result.proof["reaped"])
        self.assertIsNotNone(result.failure)
        self.assertEqual(result.failure_code, "os-error")

    def test_expired_deadline_never_spawns(self):
        with mock.patch.object(NATIVE, "DEADLINE", time.monotonic() - 1), \
                mock.patch.object(NATIVE.subprocess, "Popen") as spawn:
            result = self.invoke("pass")
        spawn.assert_not_called()
        self.assertIsNone(result.proof["pid"])
        self.assertIsNotNone(result.failure)

    def test_descriptor_inheritance_is_one_exact_nonprivileged_descriptor(self):
        for descriptors, sudo in (((3, 4), False), ((0,), False), ((True,), False),
                                   ([3], False), ((3,), True)):
            with self.subTest(descriptors=descriptors, sudo=sudo), \
                    mock.patch.object(NATIVE.subprocess, "Popen") as spawn:
                result = self.invoke("pass", pass_fds=descriptors, sudo_monitor=sudo)
            spawn.assert_not_called()
            self.assertIsNotNone(result.failure)

    def test_selector_close_failure_still_reaps_owned_child(self):
        original = NATIVE.selectors.DefaultSelector
        selector = original()
        close = selector.close
        def failed_close():
            close()
            raise OSError("fixture close")
        with mock.patch.object(selector, "close", side_effect=failed_close), \
                mock.patch.object(NATIVE.selectors, "DefaultSelector", return_value=selector):
            result = self.invoke("print('fixture')")
        self.assertIsNotNone(result.failure)
        self.assertTrue(result.proof["reaped"])
        self.assertTrue(result.proof["group_absent"])


class ObserverTests(unittest.TestCase):
    def observer(self):
        result = object.__new__(NATIVE.Darwin)
        result.until = time.monotonic() + 1
        result.calls = 0
        result.population = mock.Mock(return_value={123})
        bsd = NATIVE.BSD()
        bsd.pid, bsd.uid, bsd.ruid = 123, os.getuid(), os.getuid()
        bsd.start_sec = 100
        result.info = mock.Mock(return_value=bsd)
        result.references = mock.Mock(return_value=[])
        return result

    def test_outside_alive_process_observed_under_bounded_contract(self):
        observer = self.observer()
        proof = observer.observe(["/fixture/task", "/fixture/admin"], {(1, 2)})
        self.assertEqual(proof["holders"], [])
        self.assertEqual(proof["processes"], 1)
        self.assertEqual(proof["mapping_coverage"], "bounded-native")

    def test_checkout_and_admin_references_block_by_path_or_inode(self):
        for kind, path, inode in (("cwd", b"/fixture/task", (3, 4)),
                                  ("fd", b"/fixture/admin/index", (3, 4)),
                                  ("mapping", b"", (1, 2)),
                                  ("fileport", b"/fixture/task/file", (3, 4))):
            with self.subTest(kind=kind):
                observer = self.observer()
                vnode = NATIVE.VPath()
                vnode.path = path
                vnode.stat.dev, vnode.stat.ino = inode
                observer.references.return_value = [(kind, vnode)]
                proof = observer.observe(["/fixture/task", "/fixture/admin"], {(1, 2)})
                self.assertEqual(proof["holders"][0]["kind"], kind)
                self.assertEqual(proof["mapping_coverage"], "bounded-native")

    def test_selected_visibility_error_never_becomes_absence(self):
        observer = self.observer()
        observer.info.side_effect = NATIVE.Retain("holder-visibility-unknown")
        with self.assertRaisesRegex(NATIVE.Retain, "visibility"):
            observer.observe(["/fixture/task"], set())

    def test_births_and_pid_reuse_refuse(self):
        observer = self.observer()
        observer.population.side_effect = [{123}, {123, 124}]
        with self.assertRaisesRegex(NATIVE.Retain, "population-changed"):
            observer.observe(["/fixture/task"], set())
        observer = self.observer()
        with self.assertRaisesRegex(NATIVE.Retain, "known-holder-identity-changed"):
            observer.observe(["/fixture/task"], set(), [[123, 99, 0, os.getuid(), os.getuid()]])

    def test_short_struct_errno_and_full_array_are_unknown(self):
        observer = object.__new__(NATIVE.Darwin)
        observer.lib = mock.Mock()
        observer.call = mock.Mock(return_value=(0, errno.EPERM))
        with self.assertRaisesRegex(NATIVE.Retain, "visibility"):
            observer.info(123, 3, NATIVE.BSD)
        observer.call.return_value = (ctypes.sizeof(NATIVE.BSD) - 1, 0)
        with self.assertRaisesRegex(NATIVE.Retain, "visibility"):
            observer.info(123, 3, NATIVE.BSD)
        observer.call.return_value = (3 * ctypes.sizeof(NATIVE.FD), 0)
        with self.assertRaisesRegex(NATIVE.Retain, "list-unknown"):
            observer.array(123, 1, NATIVE.FD, 2)


class RegionCursorTests(unittest.TestCase):
    def references(self, regions):
        observer = object.__new__(NATIVE.Darwin)
        observer.lib = mock.Mock()
        observer.array = mock.Mock(return_value=[])
        rows = iter(regions)
        def info(pid, flavor, kind, address=0, *, end=False):
            if flavor == 9:
                return NATIVE.CWD()
            self.assertEqual((pid, flavor, kind, end), (123, 22, NATIVE.Region, True))
            return next(rows)
        observer.info = mock.Mock(side_effect=info)
        return observer, NATIVE.Darwin.references(observer, 123, NATIVE.BSD())

    def region(self, address, size):
        value = NATIVE.Region()
        value.address, value.size = address, size
        value.vnode.type = 1
        value.vnode.stat.dev, value.vnode.stat.ino = 7, 42
        return value

    def test_cursor_uses_returned_end_and_preserves_gaps(self):
        observer, references = self.references([
            self.region(0x1000, 0x2000), self.region(0x5000, 0x1000), None])
        self.assertEqual([kind for kind, _ in references], ["cwd", "root", "mapping", "mapping"])
        self.assertEqual([call.args[3] for call in observer.info.call_args_list if call.args[1] == 22],
                         [0, 0x3000, 0x6000])

    def test_nonforward_zero_and_overflow_regions_retain(self):
        for regions in ([self.region(0x1000, 0)],
                        [self.region(0x1000, 0x1000), self.region(0x1000, 0x2000)],
                        [self.region(2**64 - 2, 2)]):
            with self.subTest(regions=regions):
                _, references = self.references(regions)
                with self.assertRaisesRegex(NATIVE.Retain, "holder-region-iteration-invalid"):
                    list(references)

    def test_mapped_vnode_missing_identity_or_unknown_kind_retains(self):
        for field, value in (("ino", 0), ("type", 0), ("type", 99)):
            with self.subTest(field=field, value=value):
                region = self.region(0x1000, 0x1000)
                setattr(region.vnode.stat if field == "ino" else region.vnode, field, value)
                _, references = self.references([region])
                with self.assertRaisesRegex(NATIVE.Retain, "holder-region-vnode-unknown"):
                    list(references)

    def test_only_canonical_end_errno_is_accepted_native_endpoint(self):
        observer = object.__new__(NATIVE.Darwin)
        observer.lib = mock.Mock()
        observer.call = mock.Mock(return_value=(0, errno.EINVAL))
        self.assertIsNone(observer.info(123, 22, NATIVE.Region, 0x1000, end=True))
        for result in ((0, errno.ESRCH), (0, errno.EPERM), (0, 0),
                       (ctypes.sizeof(NATIVE.Region) - 1, 0)):
            with self.subTest(result=result):
                observer.call.return_value = result
                with self.assertRaisesRegex(NATIVE.Retain, "holder-visibility-unknown"):
                    observer.info(123, 22, NATIVE.Region, 0x1000, end=True)

    def test_native_call_budget_retains_instead_of_truncating(self):
        observer = object.__new__(NATIVE.Darwin)
        observer.until = time.monotonic() + 1
        observer.calls = 200000
        call = mock.Mock()
        with self.assertRaisesRegex(NATIVE.Retain, "holder-native-call-limit"):
            observer.call(call)
        call.assert_not_called()

    def test_unknown_fd_or_fileport_kind_retains_known_nonvnode_kinds_do_not(self):
        for flavor in (1, 14):
            for kind in (0, 2, 3, 4, 5, 6, 7, 9, 10, 11, 8, 99):
                with self.subTest(flavor=flavor, kind=kind):
                    observer, references = self.references([None])
                    descriptor = NATIVE.FD()
                    descriptor.kind = kind
                    observer.array.side_effect = lambda pid, selected, *_: [descriptor] if selected == flavor else []
                    if kind in (8, 99):
                        with self.assertRaisesRegex(NATIVE.Retain, "holder-descriptor-kind-unknown"):
                            list(references)
                    else:
                        self.assertEqual([label for label, _ in references], ["cwd", "root"])


class AccessBoundaryTests(unittest.TestCase):
    def inspect(self, *, changes=None, linked=False, acl_error=False, **options):
        path = Path("/gwt-fixture/parent")
        facts = {
            str(current): types.SimpleNamespace(
                st_dev=1, st_ino=index + 1, st_mode=stat.S_IFDIR | 0o755,
                st_uid=0 if str(current) == "/" else os.getuid(),
                st_gid=0, st_flags=index)
            for index, current in enumerate(reversed((path, *path.parents)))
        }
        for name, values in (changes or {}).items():
            for key, value in values.items():
                setattr(facts[name], key, value)
        with mock.patch.object(Path, "resolve", return_value=Path("/elsewhere") if linked else path), \
                mock.patch.object(Path, "lstat", autospec=True, side_effect=lambda current: facts[str(current)]), \
                mock.patch.object(NATIVE, "non_granting_acl", side_effect=(
                    NATIVE.Retain("native-acl-grants-or-unknown") if acl_error else None),
                    return_value="acl-proof"):
            return NATIVE.access_boundary(path, time.monotonic() + 3, **options)

    def test_traversable_namespace_binds_metadata_but_default_requires_privacy(self):
        proof = self.inspect(require_private=False)
        self.assertEqual([row[0] for row in proof], ["/", "/gwt-fixture", "/gwt-fixture/parent"])
        self.assertEqual([row[1][2] for row in proof], [stat.S_IFDIR | 0o755] * 3)
        self.assertEqual([row[1][-1] for row in proof], [0, 1, 2])
        self.assertEqual([row[2] for row in proof], ["acl-proof"] * 3)
        with self.assertRaisesRegex(NATIVE.Retain, "owner-private-access-boundary-required"):
            self.inspect()

    def test_private_content_boundary_remains_admitted(self):
        self.assertTrue(self.inspect(changes={
            "/gwt-fixture/parent": {"st_mode": stat.S_IFDIR | 0o700}}))

    def test_namespace_rejects_writable_foreign_and_nondirectory_ancestry(self):
        for values in ({"st_mode": stat.S_IFDIR | 0o777},
                       {"st_mode": stat.S_IFDIR | 0o775},
                       {"st_uid": os.getuid() + 1},
                       {"st_mode": stat.S_IFREG | 0o755}):
            with self.subTest(values=values):
                with self.assertRaisesRegex(NATIVE.Retain, "access-boundary-writable"):
                    self.inspect(changes={"/gwt-fixture": values}, require_private=False)

    def test_sticky_ancestry_still_requires_a_private_component(self):
        for mode in (0o1777, 0o1755):
            changes = {"/": {"st_mode": stat.S_IFDIR | mode}}
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(NATIVE.Retain, "owner-private-access-boundary-required"):
                    self.inspect(changes=changes, require_private=False)
                changes["/gwt-fixture/parent"] = {"st_mode": stat.S_IFDIR | 0o700}
                self.assertTrue(self.inspect(changes=changes, require_private=False))

    def test_namespace_rejects_linked_path_and_granting_acl(self):
        for options, reason in (({"linked": True}, "access-boundary-linked"),
                                ({"acl_error": True}, "native-acl-grants-or-unknown")):
            with self.subTest(options=options):
                with self.assertRaisesRegex(NATIVE.Retain, reason):
                    self.inspect(require_private=False, **options)


@unittest.skipUnless(sys.platform == "darwin", "Darwin ACL fixture")
class NativeACLTests(unittest.TestCase):
    def test_actual_owned_empty_acl_is_admitted(self):
        with tempfile.TemporaryDirectory() as temp:
            NATIVE.non_granting_acl(Path(temp).resolve(), time.monotonic() + 1)

    def test_borrowed_directory_fd_survives_rename_and_acl_refusal(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp).resolve() / "directory"
            path.mkdir(mode=0o700)
            fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                renamed = path.with_name("renamed")
                path.rename(renamed)
                NATIVE.non_granting_acl(fd, time.monotonic() + 1)
                subprocess.run(["/bin/chmod", "+a", "everyone allow readattr", str(renamed)], check=True)
                try:
                    with self.assertRaisesRegex(NATIVE.Retain, "grants"):
                        NATIVE.non_granting_acl(fd, time.monotonic() + 1)
                finally:
                    subprocess.run(["/bin/chmod", "-N", str(renamed)], check=True)
                self.assertEqual(os.fstat(fd).st_ino, renamed.stat().st_ino)
            finally:
                os.close(fd)

    def test_actual_deny_only_ancestor_preserves_private_boundary(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            private = root / "private"
            private.mkdir(mode=0o700)
            subprocess.run(["/bin/chmod", "+a", "everyone deny delete", str(root)], check=True)
            try:
                before = NATIVE.access_boundary(private, time.monotonic() + 3)
                self.assertTrue(before)
                self.assertEqual(root.stat().st_mode & 0o777, 0o700)
                subprocess.run(["/bin/chmod", "+a", "everyone allow readattr", str(root)], check=True)
                with self.assertRaisesRegex(NATIVE.Retain, "grants"):
                    NATIVE.access_boundary(private, time.monotonic() + 3)
            finally:
                subprocess.run(["/bin/chmod", "-N", str(root)], check=True)


if __name__ == "__main__":
    unittest.main()

"""Bounded native admission for the managed-worktree lifecycle owner.

This module never selects worktrees or grants release. The caller owns policy,
generation, merge proof and durable intent; errors mean retain, not absence.
"""

import contextlib
import ctypes as C
import errno
import functools
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import selectors
import signal
import stat
import struct
import subprocess
import tempfile
import time


class Retain(RuntimeError):
    pass


LEAF_LIMIT = 8 * 1024 * 1024
# Index entries scale with the whole checkout; ordinary admin leaves do not.
INDEX_LIMIT = 32 * 1024 * 1024
PASS_LIMIT = 512 * 1024 * 1024
# A full source checkout can exceed the subprocess/admin transfer budget.
SOURCE_LIMIT = 1024 * 1024 * 1024
ENTRY_LIMIT = 131072
DISCARDED_ENTRY_LIMIT = 262144
DEADLINE = float("inf")


def tick(until):
    if time.monotonic() >= min(until, DEADLINE):
        raise Retain("admission-deadline")


def file_identity(s):
    return (s.st_dev, s.st_ino, s.st_mode, s.st_uid, s.st_gid, s.st_nlink,
            s.st_size, s.st_mtime_ns, s.st_ctime_ns, getattr(s, "st_flags", 0))


@functools.lru_cache(maxsize=1)
def xattr_reader():
    system = platform.system()
    if system not in ("Darwin", "Linux"):
        raise Retain("xattr-namespace-unqualified-platform")
    lib = C.CDLL("/usr/lib/libSystem.B.dylib" if system == "Darwin" else None, use_errno=True)
    fn = lib.listxattr if system == "Darwin" else lib.llistxattr
    fn.argtypes = [C.c_char_p, C.c_void_p, C.c_size_t] + ([C.c_int] if system == "Darwin" else [])
    fn.restype = C.c_ssize_t
    # NOFOLLOW | SHOWCOMPRESSION: the default Darwin list hides compression
    # attributes, which must not escape recovery-data admission.
    return fn, (0x21,) if system == "Darwin" else ()


def disposable_metadata(path, until):
    tick(until)
    buffer = C.create_string_buffer(16384)
    fn, options = xattr_reader()
    C.set_errno(0)
    size = fn(os.fsencode(path), buffer, C.sizeof(buffer), *options)
    if size < 0 or size > C.sizeof(buffer) or C.get_errno():
        raise Retain("xattr-names-unavailable-or-limit")
    raw = buffer.raw[:size]
    if raw and not raw.endswith(b"\0"):
        raise Retain("xattr-name-list-invalid")
    names = raw[:-1].split(b"\0") if raw else []
    # Native Git creates this OS tracking attribute on fresh checkout/admin
    # files. Every other name may own recovery data; values remain unread.
    if len(names) != len(set(names)) or any(name != b"com.apple.provenance" for name in names):
        raise Retain("unclassified-extended-attributes")
    return [os.fsdecode(name) for name in sorted(names)]


def read_file(path, until, limit=LEAF_LIMIT):
    tick(until)
    named = os.lstat(path)
    if not stat.S_ISREG(named.st_mode) or named.st_size > limit:
        raise Retain("file-type-or-size-unsupported")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        held = os.fstat(fd)
        if file_identity(held) != file_identity(named):
            raise Retain("file-replaced")
        data = bytearray()
        while True:
            tick(until)
            chunk = os.read(fd, min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise Retain("file-size-limit")
        if (file_identity(os.fstat(fd)) != file_identity(held)
                or file_identity(os.lstat(path)) != file_identity(held)):
            raise Retain("file-changed")
        return bytes(data), file_identity(held)
    finally:
        os.close(fd)


def tracked_blob(path, until, expected, limit):
    """Hash a tracked source leaf without buffering it or relaxing admin bounds."""
    tick(until)
    mode, size = expected[2], expected[6]
    if not stat.S_ISREG(mode) or not 0 <= size <= limit:
        raise Retain("file-type-or-size-unsupported")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if file_identity(os.fstat(fd)) != expected:
            raise Retain("file-replaced")
        # Bind the caller's stat to this FD, but prove EOF independently of metadata size.
        digest = hashlib.sha1(b"blob " + str(size).encode() + b"\0")
        count = 0
        while True:
            tick(until)
            chunk = os.read(fd, min(65536, size + 1 - count))
            if not chunk:
                break
            count += len(chunk)
            if count > size:
                raise Retain("file-size-changed")
            digest.update(chunk)
        tick(until)
        if (count != size or file_identity(os.fstat(fd)) != expected
                or file_identity(os.lstat(path)) != expected):
            raise Retain("file-changed")
        return digest.hexdigest(), size
    finally:
        os.close(fd)


class CrlfProjection:
    """Hash both the immutable blob and its exact expected checkout bytes."""

    def __init__(self, blob_size, checkout_size):
        self.original = hashlib.sha1(b"blob " + str(blob_size).encode() + b"\0")
        self.checkout = hashlib.sha1(b"blob " + str(checkout_size).encode() + b"\0")
        self.remaining = checkout_size
        self.canonical = True

    def write(self, chunk):
        if b"\r" in chunk or b"\0" in chunk:
            self.canonical = False
        self.remaining -= len(chunk) + chunk.count(b"\n")
        self.original.update(chunk)
        if self.canonical and self.remaining >= 0:
            self.checkout.update(chunk.replace(b"\n", b"\r\n"))
        return len(chunk)

    def matches(self, oid, digest):
        return (self.canonical and self.remaining == 0 and self.original.hexdigest() == oid
                and self.checkout.hexdigest() == digest)


def verify_committed_crlf(snap, git, until, candidates):
    # A source tree alone does not exclude info/attributes, user or system rules.
    # The empty bare view shares only the object store. No conversion driver runs.
    off = (b"unspecified", b"unset")
    attrs = {"text": (b"set",), "eol": (b"crlf",), "filter": off, "ident": off,
             "working-tree-encoding": off, "crlf": off}
    with tempfile.TemporaryDirectory(prefix="gwt-attributes-") as view:
        git(view, "init", "--bare", "--template=", "--quiet", strict=True, deadline=until)
        read = functools.partial(git, view, "--no-replace-objects", "-c",
                                 "core.attributesFile=/dev/null", strict=True, raw=True,
                                 deadline=until, attribute_objects=Path(snap["common"]) / "objects")
        for name, oid, size, digest in candidates:
            tick(until)
            path = os.fsencode(name)
            query = ("-z", *attrs, "--", name)
            committed = read("check-attr", "--source=" + snap["head"], *query)
            # Local and working-tree overrides may veto, but never authorize,
            # this representation. check-attr reports attributes without running filters.
            if git(snap["path"], "check-attr", *query, raw=True, strict=True, deadline=until) != committed:
                raise Retain("working-bytes-changed-or-limit")
            fields = committed.split(b"\0")
            if len(fields) != 3 * len(attrs) + 1 or fields[-1] != b"":
                raise Retain("working-bytes-changed-or-limit")
            for i, (key, allowed) in enumerate(attrs.items()):
                attr_path, attr, value = fields[3 * i:3 * i + 3]
                if attr_path != path or attr != key.encode() or value not in allowed:
                    raise Retain("working-bytes-changed-or-limit")
            # Bind the exact path to its preserved blob, including paths with LF.
            info = read("cat-file", "--batch-check", "-Z",
                        input_data=snap["head"].encode() + b":" + path + b"\0")
            match = re.fullmatch(oid.encode() + rb" blob ([0-9]{1,12})\x00", info)
            if not match or not 0 < (blob_size := int(match[1])) < size:
                raise Retain("working-bytes-changed-or-limit")
            projection = CrlfProjection(blob_size, size)
            read("cat-file", "blob", oid, stdout_sink=projection, capture_limit=blob_size)
            if not projection.matches(oid, digest):
                raise Retain("working-bytes-changed-or-limit")


def supervise(command, *, cwd, env, timeout=30, limit=1024 * 1024, input_data=None,
              sudo_monitor=False, deadline=None, pass_fds=(), stdout_sink=None):
    """Bound one child; sudo cleanup signals only its monitor, never a group."""
    child = selector = None
    output = [bytearray(), bytearray()]
    counts = [0, 0]
    digests = [hashlib.sha256(), hashlib.sha256()]
    started = time.monotonic()
    until = min(started + timeout, DEADLINE, deadline if deadline is not None else float("inf"))
    proof = {"pid": None, "started_monotonic": started, "reaped": False}
    failure = None
    try:
        tick(until)
        if input_data is not None and (not isinstance(input_data, bytes) or len(input_data) > LEAF_LIMIT):
            raise Retain("child-input-limit")
        # Native removal inherits only its owner's one advisory carrier. Other
        # descriptors, especially ledger/maintenance locks, remain parent-owned.
        if (not isinstance(pass_fds, tuple) or len(pass_fds) > 1
                or any(type(fd) is not int or fd < 3 for fd in pass_fds)
                or (sudo_monitor and pass_fds)):
            raise Retain("child-descriptor-inheritance-unqualified")
        child = subprocess.Popen(command, cwd=cwd, env=env,
                                 stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
                                 stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, start_new_session=not sudo_monitor,
                                 pass_fds=pass_fds)
        proof["pid"] = child.pid
        selector = selectors.DefaultSelector()
        for i, stream in enumerate((child.stdout, child.stderr)):
            os.set_blocking(stream.fileno(), False)
            selector.register(stream, selectors.EVENT_READ, i)
        sent = 0
        if input_data is not None:
            os.set_blocking(child.stdin.fileno(), False)
            selector.register(child.stdin, selectors.EVENT_WRITE, "input")
        while selector.get_map():
            tick(until)
            for key, _ in selector.select(min(0.1, max(0, until - time.monotonic()))):
                if key.data == "input":
                    if sent < len(input_data):
                        try:
                            sent += os.write(key.fd, input_data[sent:sent + 65536])
                        except BlockingIOError:
                            continue
                    if sent == len(input_data):
                        selector.unregister(key.fileobj)
                        child.stdin.close()
                    continue
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    counts[key.data] += len(chunk)
                    digests[key.data].update(chunk)
                    if stdout_sink is None:
                        output[key.data].extend(chunk)
                    # A large stdout allowance must not turn stderr into an
                    # equally large in-memory capture. Buffered callers retain
                    # their existing overflow chunk for diagnostic accounting.
                    if (sum(counts) > limit
                            or (stdout_sink is not None and key.data == 1 and counts[1] > LEAF_LIMIT)):
                        raise Retain("child-output-limit")
                    if key.data == 0 and stdout_sink is not None:
                        # The parent owns the spool; the child still inherits only
                        # its pipes. Count bytes before touching the bounded sink.
                        offset = 0
                        while offset < len(chunk):
                            tick(until)
                            written = stdout_sink.write(chunk[offset:])
                            if type(written) is not int or not 0 < written <= len(chunk) - offset:
                                raise Retain("child-output-sink-write-invalid")
                            offset += written
                    elif stdout_sink is not None:
                        output[key.data].extend(chunk)
        child.wait(timeout=max(0.001, until - time.monotonic()))
    except Exception as error:
        failure = error
    except BaseException as error:
        if sudo_monitor:
            failure = error
        raise
    finally:
        if selector is not None:
            try:
                selector.close()
            except Exception as error:
                failure = failure or error
        if child is not None:
            if sudo_monitor and failure is not None:
                # sudo relays TERM; killing its monitor can strand the root child.
                # Even a reaped monitor cannot prove privileged-child cleanup.
                proof["privileged_termination"] = "unknown"
                try:
                    child.send_signal(signal.SIGTERM)
                    proof["monitor_term_requested"] = True
                except OSError as error:
                    failure = failure or error
            elif not sudo_monitor and child.returncode is None:
                # A descendant can retain the pipes after the child exits.
                # Only the default mode owns a fresh process group.
                try:
                    os.killpg(child.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                except OSError as error:
                    failure = failure or error
            try:
                child.wait(timeout=2)
                proof["reaped"] = True
            except subprocess.TimeoutExpired as error:
                failure = failure or error
            for stream in (child.stdin, child.stdout, child.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except OSError as error:
                    failure = failure or error
            if sudo_monitor:
                proof["group_absent"] = None
                proof["privileged_termination"] = (
                    "unknown" if failure is not None or child.returncode != 0 else "command-returned")
            else:
                try:
                    os.killpg(child.pid, 0)
                    proof["group_absent"] = False
                    failure = failure or Retain("owned-child-group-survives")
                except ProcessLookupError:
                    proof["group_absent"] = True
                except OSError as error:
                    proof["group_absent"] = None
                    failure = failure or error
            proof["returncode"] = child.returncode
        proof.update(ended_monotonic=time.monotonic(),
                     stdout_sha256=digests[0].hexdigest(), stderr_sha256=digests[1].hexdigest(),
                     stdout_bytes=counts[0], stderr_bytes=counts[1])
    result = subprocess.CompletedProcess(command, proof.get("returncode"),
                                         bytes(output[0]), bytes(output[1]))
    result.proof = proof
    result.stdout_bytes, result.stderr_bytes = counts
    result.failure = type(failure).__name__ if failure else None
    # Keep the historical failure field; only fixed codes cross the CLI boundary.
    codes = {"admission-deadline": "deadline", "child-input-limit": "input-limit",
             "child-output-limit": "output-limit",
             "child-descriptor-inheritance-unqualified": "descriptor-limit",
             "owned-child-group-survives": "cleanup-incomplete"}
    result.failure_code = (codes.get(str(failure), "supervisor-error") if isinstance(failure, Retain)
                           else "deadline" if isinstance(failure, subprocess.TimeoutExpired)
                           else "os-error" if isinstance(failure, OSError)
                           else "supervisor-error" if failure else None)
    result.failure_errno = failure.errno if isinstance(failure, OSError) else None
    return result


def resolve_undo_entries(data):
    result, cursor = {}, 0
    while cursor < len(data):
        tick(DEADLINE)
        if len(result) >= ENTRY_LIMIT:
            raise Retain("resolve-undo-entry-limit")
        fields = []
        for _ in range(4):
            end = data.find(b"\0", cursor)
            if end < 0:
                raise Retain("resolve-undo-invalid")
            fields.append(data[cursor:end])
            cursor = end + 1
        name = os.fsdecode(fields[0])
        if (not name or name.startswith("/") or name in result
                or any(part in ("", ".", "..", ".git") for part in name.split("/"))
                or any(mode not in (b"0", b"100644", b"100755", b"120000") for mode in fields[1:])):
            raise Retain("resolve-undo-invalid")
        stages = []
        for stage, mode in enumerate(fields[1:], 1):
            if mode == b"0":
                continue
            oid = data[cursor:cursor + 20]
            if len(oid) != 20 or oid == b"\0" * 20:
                raise Retain("resolve-undo-invalid")
            stages.append([stage, int(mode, 8), oid.hex()])
            cursor += 20
        if not stages:
            raise Retain("resolve-undo-invalid")
        result[name] = stages
    return result


def index_entries(data, *, allow_empty_gitlinks=False, allow_resolve_undo=False):
    """Admit ordinary SHA-1 index v2/v3 before ANY native index consumer."""
    if (not 32 <= len(data) <= INDEX_LIMIT or data[:4] != b"DIRC"
            or hashlib.sha1(data[:-20]).digest() != data[-20:]):
        raise Retain("raw-index-invalid")
    version, count = struct.unpack_from(">II", data, 4)
    if version not in (2, 3) or count > ENTRY_LIMIT:
        raise Retain("raw-index-format-unsupported")
    result, cursor, previous = {}, 12, b""
    for _ in range(count):
        tick(DEADLINE)
        start = cursor
        if cursor + 62 > len(data) - 20:
            raise Retain("raw-index-truncated")
        mode = struct.unpack_from(">I", data, cursor + 24)[0]
        oid = data[cursor + 40:cursor + 60].hex()
        flags = struct.unpack_from(">H", data, cursor + 60)[0]
        cursor += 62
        # Ordinary non-cone sparse checkout keeps a full v3 index with only
        # SKIP_WORKTREE. Present skipped files still receive full byte checks.
        if flags & 0xB000 or (mode not in (0o100644, 0o100755, 0o120000)
                            and not (allow_empty_gitlinks and mode == 0o160000)):
            raise Retain("raw-index-flags-or-mode-unsupported")
        skipped = False
        if flags & 0x4000:
            if version != 3 or cursor + 2 > len(data) - 20:
                raise Retain("raw-index-extended-invalid")
            extended = struct.unpack_from(">H", data, cursor)[0]
            cursor += 2
            if extended & ~0x4000:
                raise Retain("raw-index-flags-or-mode-unsupported")
            skipped = bool(extended & 0x4000)
        end = data.find(b"\0", cursor, len(data) - 20)
        if end < 0:
            raise Retain("raw-index-name-invalid")
        raw_name = data[cursor:end]
        name = os.fsdecode(raw_name)
        if (not name or raw_name <= previous or name.startswith("/") or any(p in ("", ".", "..", ".git")
                for p in name.split("/")) or name in result
                or min(end - cursor, 0xFFF) != (flags & 0xFFF)):
            raise Retain("raw-index-name-invalid")
        cursor = start + ((end + 1 - start + 7) // 8) * 8
        if data[end:cursor] != b"\0" * (cursor - end):
            raise Retain("raw-index-padding-invalid")
        result[name] = (mode, oid, skipped)
        previous = raw_name
    resolve_undo = None
    while cursor < len(data) - 20:
        tick(DEADLINE)
        if cursor + 8 > len(data) - 20:
            raise Retain("raw-index-extension-invalid")
        kind = data[cursor:cursor + 4]
        size = struct.unpack_from(">I", data, cursor + 4)[0]
        start = cursor + 8
        cursor = start + size
        if cursor > len(data) - 20:
            raise Retain("raw-index-extension-invalid")
        if kind == b"REUC" and allow_resolve_undo:
            if resolve_undo is not None:
                raise Retain("resolve-undo-duplicate-extension")
            resolve_undo = resolve_undo_entries(data[start:cursor])
        elif kind != b"TREE":
            raise Retain("raw-index-extension-unsupported")
    return result, resolve_undo


def resolve_undo_objects(path, git, until, resolve_undo, roots=()):
    blobs = {oid for stages in resolve_undo.values() for _, _, oid in stages}
    objects = [(oid, "commit") for oid in roots] + [(oid, "blob") for oid in sorted(blobs)]
    # Keep both native input and output bounded even at the index entry limit.
    for offset in range(0, len(objects), 1024):
        tick(until)
        batch = objects[offset:offset + 1024]
        types = git(path, "--no-replace-objects", "cat-file",
                    "--batch-check=%(objectname) %(objecttype)",
                    input_data="".join(oid + "\n" for oid, _ in batch).encode(),
                    raw=True, strict=True, deadline=until)
        if types != "".join(f"{oid} {kind}\n" for oid, kind in batch).encode():
            raise Retain("resolve-undo-object-type-or-missing")


def retained_resolve_undo(path, git, until, resolve_undo):
    # Restoration keeps the index and object store. Validate regular stages
    # without granting deletion's separate literal-path reachability authority.
    if any(mode not in (0o100644, 0o100755)
           for stages in resolve_undo.values() for _, mode, _ in stages):
        raise Retain("resolve-undo-retained-mode-unsupported")
    resolve_undo_objects(path, git, until, resolve_undo)


def preserved_resolve_undo(snap, git, until, resolve_undo, preserved_oids):
    if not resolve_undo:
        return
    if not preserved_oids:
        raise Retain("resolve-undo-recovery-required")
    roots = sorted(preserved_oids)
    resolve_undo_objects(snap["path"], git, until, resolve_undo, roots)
    for name, stages in resolve_undo.items():
        tick(until)
        # NUL framing binds even paths with newlines. Only blobs can prove a stage;
        # listing their ancestor trees and commits can exhaust the bounded Git output.
        raw = git(snap["path"], "--no-replace-objects", "--literal-pathspecs",
                  "rev-list", "--objects", "--filter=object:type=blob", "-z", "--full-history",
                  "--stdin", "--", name,
                  input_data="".join(oid + "\n" for oid in roots).encode(),
                  raw=True, strict=True, deadline=until)
        fields = raw.split(b"\0")
        if fields[-1] != b"":
            raise Retain("resolve-undo-reachability-invalid")
        matched, oid = set(), None
        for field in fields[:-1]:
            if re.fullmatch(rb"[0-9a-f]{40}", field):
                oid = field.decode()
            elif oid is not None and field.startswith(b"path="):
                if field[5:] == os.fsencode(name):
                    matched.add(oid)
                oid = None
            else:
                raise Retain("resolve-undo-reachability-invalid")
        if not {item[2] for item in stages}.issubset(matched):
            raise Retain("resolve-undo-recovery-required")


def tree_entries(raw, *, allow_empty_gitlinks=False):
    result = {}
    for item in raw.split("\0"):
        if not item:
            continue
        metadata, name = item.split("\t", 1)
        mode, kind, oid = metadata.split()
        if (not (kind == "blob" and int(mode, 8) in (0o100644, 0o100755, 0o120000))
                and not (allow_empty_gitlinks and kind == "commit" and int(mode, 8) == 0o160000)):
            raise Retain("tree-mode-unsupported")
        result[name] = (int(mode, 8), oid)
    return result


def directory_mount_id(fd, until):
    if platform.system() != "Linux":
        return None
    # st_dev alone cannot distinguish a same-filesystem bind mount.
    data, _ = read_file(Path("/proc/self/fdinfo") / str(fd), until, 4096)
    values = [line.split()[1:] for line in data.splitlines() if line.startswith(b"mnt_id:")]
    if len(values) != 1 or len(values[0]) != 1 or not values[0][0].isdigit():
        raise Retain("gitlink-mount-identity-unavailable")
    return int(values[0][0])


def empty_gitlink(snap, name, until):
    """Bind every component without following links, including the absent boundary."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with contextlib.ExitStack() as cleanup:
        path = Path(snap["path"])
        named = path.lstat()
        fd = os.open(path, flags)
        cleanup.callback(os.close, fd)
        held = file_identity(os.fstat(fd))
        if list(held[:2]) != snap["path_id"] or held != file_identity(named):
            raise Retain("gitlink-root-changed")
        mount = directory_mount_id(fd, until)
        chain = [(None, str(path), fd, held)]
        directories = {"": list(held)}
        missing = None
        parts = name.split("/")
        for index, part in enumerate(parts):
            tick(until)
            relative = "/".join(parts[:index + 1])
            try:
                named = os.stat(part, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                missing = (fd, part)
                result = {"state": "absent", "missing": relative, "directories": directories}
                break
            if not stat.S_ISDIR(named.st_mode):
                raise Retain("gitlink-not-empty-directory")
            child = os.open(part, flags, dir_fd=fd)
            cleanup.callback(os.close, child)
            held = file_identity(os.fstat(child))
            if held != file_identity(named):
                raise Retain("gitlink-directory-changed")
            path /= part
            if (held[0] != snap["path_id"][0] or os.path.ismount(path)
                    or directory_mount_id(child, until) != mount):
                raise Retain("gitlink-nested-mount")
            chain.append((fd, part, child, held))
            directories[relative] = list(held)
            fd = child
        else:
            with os.scandir(fd) as children:
                if next(children, None) is not None:
                    raise Retain("gitlink-directory-not-empty")
            result = {"state": "empty", "directories": directories}
        if missing is not None:
            try:
                os.stat(missing[1], dir_fd=missing[0], follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise Retain("gitlink-absence-changed")
        for parent, part, child, held in reversed(chain):
            tick(until)
            if (file_identity(os.fstat(child)) != held
                    or file_identity(os.stat(part, dir_fd=parent, follow_symlinks=False)) != held
                    or directory_mount_id(child, until) != mount):
                raise Retain("gitlink-directory-changed")
        return result


class SubmoduleDisposal:
    """One byte-bound representation for explicitly discarded private clones."""

    def __init__(self, snap, until):
        self.snap, self.until = snap, until
        self.count = self.bytes = 0

    @staticmethod
    def stable(identity):
        return identity[:5] + identity[9:]

    @staticmethod
    def endpoint(base, value, expected):
        path = base / value
        try:
            return os.path.abspath(path) == str(expected) and path.resolve(strict=True) == expected
        except (OSError, RuntimeError):
            return False

    def leaf(self, parent, name, path, details, *, admin, pinned=None):
        tick(self.until)
        identity = list(file_identity(details))
        if getattr(details, "st_flags", 0):
            raise Retain("disposal-file-flags-present")
        if details.st_uid != os.getuid():
            raise Retain("disposal-entry-not-owned")
        result = {"identity": identity, "metadata": disposable_metadata(path, self.until)}
        if stat.S_ISREG(details.st_mode):
            if details.st_nlink != 1 or details.st_size > SOURCE_LIMIT - self.bytes:
                raise Retain("disposal-shared-file-or-byte-limit")
            fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            if pinned is not None:
                pinned.callback(os.close, fd)
            try:
                digest, size = hashlib.sha256(), 0
                if list(file_identity(os.fstat(fd))) != identity:
                    raise Retain("disposal-entry-changed")
                while True:
                    tick(self.until)
                    data = os.read(fd, min(65536, details.st_size + 1 - size))
                    if not data:
                        break
                    size += len(data)
                    if size > details.st_size:
                        raise Retain("disposal-entry-changed")
                    digest.update(data)
                if size != details.st_size or list(file_identity(os.fstat(fd))) != identity:
                    raise Retain("disposal-entry-changed")
                result["sha256"] = digest.hexdigest()
                self.bytes += size
            finally:
                if pinned is None:
                    os.close(fd)
        elif stat.S_ISLNK(details.st_mode) and not admin:
            result["link"] = os.readlink(name, dir_fd=parent)
        elif not stat.S_ISDIR(details.st_mode):
            raise Retain("disposal-linked-admin-or-file-type")
        if list(file_identity(os.stat(name, dir_fd=parent, follow_symlinks=False))) != identity:
            raise Retain("disposal-entry-changed")
        return result

    def scan(self, domain, relative, *, admin):
        base = Path(self.snap[domain])
        root = base / relative
        if str(root.resolve(strict=True)) != str(root):
            raise Retain("disposal-linked-root")
        rows = {}
        base_fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            mount = directory_mount_id(base_fd, self.until)
        finally:
            os.close(base_fd)

        def visit(parent, name, rel):
            tick(self.until)
            self.count += 1
            if self.count > DISCARDED_ENTRY_LIMIT:
                raise Retain("disposal-entry-limit")
            parts = Path(rel).parts
            if any(part in (".codex", ".claude") for part in parts) or (
                    ".git" in parts and rel != relative + "/.git"):
                raise Retain("disposal-protected-history-or-nested-repository")
            path = base / rel
            details = os.stat(name, dir_fd=parent, follow_symlinks=False)
            if details.st_dev != self.snap[domain + "_id"][0]:
                raise Retain("disposal-nested-mount")
            row = self.leaf(parent, name, path, details, admin=admin)
            rows[rel] = row
            if not stat.S_ISDIR(details.st_mode):
                return
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            try:
                current_mount = directory_mount_id(fd, self.until)
                if (current_mount != mount or os.path.ismount(path)
                        or list(file_identity(os.fstat(fd))) != row["identity"]):
                    raise Retain("disposal-nested-mount-or-replaced-directory")
                names = sorted(os.listdir(fd))
                if not admin and rel != relative and {"HEAD", "objects"} <= set(names) and (
                        "refs" in names or "config" in names):
                    head, _ = read_file(path / "HEAD", self.until, 4096)
                    if re.fullmatch(rb"(?:ref: refs/[^\0\r\n]+|[0-9a-f]{40}(?:[0-9a-f]{24})?)\n?", head):
                        raise Retain("disposal-nested-repository")
                for child in names:
                    visit(fd, child, rel + "/" + child)
                if (list(file_identity(os.fstat(fd))) != row["identity"]
                        or list(file_identity(path.lstat())) != row["identity"]):
                    raise Retain("disposal-directory-changed")
            finally:
                os.close(fd)

        visit(None, str(root), relative)
        return rows

    def inventory(self, selected, git):
        selected = sorted(selected)
        proof = {"selected": selected, "path": {}, "gitdir": {}, "anchors": {},
                 "boundaries": [], "root_boundaries": [], "mounts": {}}
        configs = {}
        for domain in ("path", "gitdir"):
            proof["root_boundaries"].append(access_boundary(self.snap[domain], self.until))
            proof["anchors"][domain] = {"": list(file_identity(Path(self.snap[domain]).lstat()))}
            if proof["anchors"][domain][""][9]:
                raise Retain("disposal-file-flags-present")
            descriptor = os.open(self.snap[domain], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                proof["mounts"][domain] = directory_mount_id(descriptor, self.until)
            finally:
                os.close(descriptor)
        for name in selected:
            root = Path(self.snap["path"]) / name
            admin = Path(self.snap["gitdir"]) / "modules" / name
            for domain, relative in (("path", name), ("gitdir", "modules/" + name)):
                for part in Path(relative).parents:
                    if str(part) != ".":
                        parent = Path(self.snap[domain]) / part
                        if str(parent.resolve(strict=True)) != str(parent):
                            raise Retain("disposal-linked-parent")
                        proof["anchors"][domain][str(part)] = list(file_identity(parent.lstat()))
                        if proof["anchors"][domain][str(part)][9]:
                            raise Retain("disposal-file-flags-present")
            proof["path"].update(self.scan("path", name, admin=False))
            marker, _ = read_file(root / ".git", self.until, 4096)
            match = re.fullmatch(rb"gitdir: ([^\0\r\n]+)\n", marker)
            if (match is None or not self.endpoint(root, os.fsdecode(match[1]), admin)
                    or proof["path"][name + "/.git"].get("sha256") != hashlib.sha256(marker).hexdigest()):
                raise Retain("disposal-admin-pointer-not-private")
            proof["boundaries"].extend((access_boundary(root, self.until), access_boundary(admin, self.until)))
            config_bytes, config_id = read_file(admin / "config", self.until)
            config = git(self.snap["path"], "config", "--no-includes", "--file", str(admin / "config"),
                         "--null", "--list", strict=True, deadline=self.until)
            if read_file(admin / "config", self.until) != (config_bytes, config_id):
                raise Retain("disposal-admin-config-changed")
            configs["modules/" + name + "/config"] = hashlib.sha256(config_bytes).hexdigest()
            values = {}
            for item in config.split("\0"):
                if item:
                    key, separator, value = item.partition("\n")
                    if not separator or key.startswith(("include.", "includeif.")):
                        raise Retain("disposal-admin-config-unsupported")
                    values.setdefault(key, []).append(value)
            worktree = values.get("core.worktree", [])
            if (len(worktree) != 1 or not self.endpoint(admin, worktree[0], root)
                    or values.get("core.bare") != ["false"]):
                raise Retain("disposal-admin-worktree-mismatch")
        proof["gitdir"] = self.scan("gitdir", "modules", admin=True)
        if any(proof["gitdir"][name].get("sha256") != digest for name, digest in configs.items()):
            raise Retain("disposal-admin-config-changed")
        admin_roots = ["modules/" + name for name in selected]
        for name, entry in proof["gitdir"].items():
            matching = [root for root in admin_roots if name == root or name.startswith(root + "/")]
            if not matching:
                if not any(root.startswith(name + "/") for root in admin_roots) or not stat.S_ISDIR(entry["identity"][2]):
                    raise Retain("disposal-unselected-modules-state")
                continue
            local = name[len(matching[0]):].lstrip("/")
            if (local in ("commondir", "objects/info/alternates", "objects/info/http-alternates")
                    or local.split("/", 1)[0] in ("worktrees", "modules") or name.endswith(".lock")):
                raise Retain("disposal-shared-admin-or-lock")
        proof["entries"], proof["bytes"] = self.count, self.bytes
        return proof

    def replay(self, proof, progress):
        """Unlink only inventoried names through pinned no-follow descriptors."""
        deleted = 0
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

        def tree(domain, relative, keep):
            nonlocal deleted
            base = Path(self.snap[domain])
            rows = proof[domain]
            access_boundary(base / relative, self.until)
            children = {}
            for name in rows:
                children.setdefault(str(Path(name).parent), []).append(Path(name).name)
            with contextlib.ExitStack() as cleanup:
                fd = os.open(base, flags)
                cleanup.callback(os.close, fd)
                chain = [(None, str(base), fd, proof["anchors"][domain][""])]

                def anchors():
                    if base.resolve(strict=True) != base:
                        raise Retain("disposal-parent-replaced")
                    for parent, name, descriptor, expected in chain:
                        if (self.stable(list(file_identity(os.fstat(descriptor)))) != self.stable(expected)
                                or self.stable(list(file_identity(os.stat(name, dir_fd=parent, follow_symlinks=False))))
                                != self.stable(expected)):
                            raise Retain("disposal-parent-replaced")
                        if directory_mount_id(descriptor, self.until) != proof["mounts"][domain]:
                            raise Retain("disposal-nested-mount")

                parts = relative.split("/")
                for index, name in enumerate(parts):
                    rel = "/".join(parts[:index + 1])
                    expected = rows[rel]["identity"] if rel in rows else proof["anchors"][domain][rel]
                    child = os.open(name, flags, dir_fd=fd)
                    cleanup.callback(os.close, child)
                    chain.append((fd, name, child, expected))
                    fd = child
                anchors()

                def remove_children(descriptor, rel):
                    nonlocal deleted
                    anchors()
                    if disposable_metadata(base / rel, self.until) != rows[rel]["metadata"]:
                        raise Retain("disposal-directory-metadata-changed")
                    planned = sorted(children.get(rel, []))
                    if sorted(os.listdir(descriptor)) != planned:
                        raise Retain("disposal-directory-population-changed")
                    for name in planned:
                        tick(self.until)
                        path = rel + "/" + name
                        expected = rows[path]
                        details = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
                        if stat.S_ISDIR(expected["identity"][2]):
                            if list(file_identity(details)) != expected["identity"]:
                                raise Retain("disposal-entry-changed")
                            child = os.open(name, flags, dir_fd=descriptor)
                            chain.append((descriptor, name, child, expected["identity"]))
                            try:
                                remove_children(child, path)
                                anchors()
                            finally:
                                chain.pop()
                                os.close(child)
                            if disposable_metadata(base / path, self.until) != expected["metadata"]:
                                raise Retain("disposal-directory-metadata-changed")
                            os.rmdir(name, dir_fd=descriptor)
                        else:
                            with contextlib.ExitStack() as pinned:
                                if self.leaf(descriptor, name, base / path, details,
                                             admin=domain == "gitdir", pinned=pinned) != expected:
                                    raise Retain("disposal-entry-changed")
                                anchors()
                                if list(file_identity(os.stat(name, dir_fd=descriptor, follow_symlinks=False))) != expected["identity"]:
                                    raise Retain("disposal-entry-changed")
                                if "link" in expected and os.readlink(name, dir_fd=descriptor) != expected["link"]:
                                    raise Retain("disposal-entry-changed")
                                os.unlink(name, dir_fd=descriptor)
                        deleted += 1
                    anchors()
                    if os.listdir(descriptor):
                        raise Retain("disposal-directory-population-changed")
                    if disposable_metadata(base / rel, self.until) != rows[rel]["metadata"]:
                        raise Retain("disposal-directory-metadata-changed")

                remove_children(fd, relative)
                if not keep:
                    parent, name, _, _ = chain[-1]
                    anchors()
                    if disposable_metadata(base / relative, self.until) != rows[relative]["metadata"]:
                        raise Retain("disposal-directory-metadata-changed")
                    os.rmdir(name, dir_fd=parent)
                    deleted += 1
            progress(relative, deleted)

        for name in proof["selected"]:
            progress(name, deleted)
            tree("path", name, True)
        progress("modules", deleted)
        tree("gitdir", "modules", False)
        return deleted

    def compare_survivors(self, before, after):
        original, current = json.loads(json.dumps(before)), json.loads(json.dumps(after))
        proof = original.pop("submodule_disposal")
        if [access_boundary(self.snap[domain], self.until) for domain in ("path", "gitdir")] != proof["root_boundaries"]:
            raise Retain("disposal-surviving-boundary-changed")
        disposed_inodes = {tuple(row["identity"][:2]) for domain in ("path", "gitdir")
                           for row in proof[domain].values()}
        original["contents"]["discarded_inodes"] = [inode for inode in original["contents"]["discarded_inodes"]
                                                     if tuple(inode) not in disposed_inodes]
        for name in proof["selected"]:
            for value in (original, current):
                row = value["contents"]["entries"].get(name)
                if row is None:
                    raise Retain("disposal-gitlink-root-missing")
                value["contents"]["entries"][name] = self.stable(row)
            link = current["contents"].get("gitlinks", {}).pop(name, None)
            if link is None or link["state"] != "empty":
                raise Retain("disposal-gitlink-not-empty")
        if not current["contents"].get("gitlinks"):
            current["contents"].pop("gitlinks", None)
        original["admin"].pop("modules")
        for value in (original, current):
            value["admin"][""][0] = self.stable(value["admin"][""][0])
        if original != current:
            raise Retain("disposal-surviving-proof-changed")


def index_inventory(snap, git, until, *, allow_empty_gitlinks=False, preserved_oids=None,
                    revision="HEAD"):
    index, index_id = read_file(Path(snap["gitdir"]) / "index", until, INDEX_LIMIT)
    entries, resolve_undo = index_entries(
        index, allow_empty_gitlinks=allow_empty_gitlinks, allow_resolve_undo=preserved_oids is not None)
    if resolve_undo is not None:
        preserved_resolve_undo(snap, git, until, resolve_undo, preserved_oids)
    head = tree_entries(
        git(snap["path"], "--no-replace-objects", "ls-tree", "-rz", "--full-tree", revision,
            deadline=until, capture_limit=32 * 1024 * 1024),
        allow_empty_gitlinks=allow_empty_gitlinks,
    )
    if {name: entry[:2] for name, entry in entries.items()} != head:
        raise Retain("staged-or-index-only-changes")
    proof = {"index": list(index_id), "index_sha256": hashlib.sha256(index).hexdigest()}
    if resolve_undo is not None:
        proof["resolve_undo"] = resolve_undo
    return proof, entries, head


def inventory(snap, git, until, *, discard_ignored=(), compact_discarded=False,
              allow_empty_gitlinks=False, preserved_oids=None, logical_index=False,
              allow_committed_crlf=False, discard_submodules=()):
    index_proof, entries, head = index_inventory(snap, git, until,
                                         allow_empty_gitlinks=allow_empty_gitlinks,
                                         preserved_oids=preserved_oids)
    if any(name == root or name.startswith(root + "/") for name in head for root in discard_ignored):
        raise Retain("discarded-artifact-overlaps-tracked-source")
    gitlinks = {name for name, entry in head.items() if entry[0] == 0o160000}
    selected = set(discard_submodules)
    if not selected <= gitlinks:
        raise Retain("disposal-selection-is-not-gitlinks")
    if gitlinks and not selected:
        try:
            os.lstat(Path(snap["gitdir"]) / "modules")
        except FileNotFoundError:
            pass
        else:
            raise Retain("submodule-admin-present")
    gitlink_proof = {name: empty_gitlink(snap, name, until) for name in sorted(gitlinks - selected)}
    expected_dirs = {""}
    for name in head:
        expected_dirs.update(str(p) for p in Path(name).parents if str(p) != ".")
    rows = {"": [*file_identity(Path(snap["path"]).lstat()),
                  disposable_metadata(snap["path"], until)]}
    used, dependency = 0, None
    crlf_candidates = []
    discarded_links, discarded_inodes = {}, set()
    discarded_count = 0
    discarded_roots = set(discard_ignored)
    discarded_hashes = {root: hashlib.sha256() for root in discarded_roots}
    discarded_counts = dict.fromkeys(discarded_roots, 0)
    # Git cannot report empty directories as untracked or ignored. A directory
    # outside tracked parents is admitted only while it holds nothing but
    # further directories; any other entry at any depth still refuses.
    stack = [(Path(snap["path"]), None, False)]
    while stack:
        directory, discarded_root, empty_structure = stack.pop()
        tick(until)
        before = directory.lstat()
        if before.st_dev != snap["path_id"][0]:
            raise Retain("nested-mount")
        children = []
        with os.scandir(directory) as scan:
            for child in scan:
                tick(until)
                if compact_discarded and discarded_root is not None:
                    if discarded_count + len(children) >= DISCARDED_ENTRY_LIMIT:
                        raise Retain("discarded-inventory-entry-limit")
                elif len(rows) + len(children) >= ENTRY_LIMIT:
                    raise Retain("inventory-entry-limit")
                children.append(child)
        children.sort(key=lambda entry: entry.name)
        for child in children:
            tick(until)
            path = Path(child.path)
            name = str(path.relative_to(snap["path"]))
            details = path.lstat()
            root = discarded_root if discarded_root is not None else (
                name if name in discarded_roots else None)
            if root is not None:
                if compact_discarded:
                    discarded_count += 1
                    if discarded_count > DISCARDED_ENTRY_LIMIT:
                        raise Retain("discarded-inventory-entry-limit")
                    discarded_counts[root] += 1
                    discarded_hashes[root].update(json.dumps(
                        [name, file_identity(details)], separators=(",", ":")
                    ).encode() + b"\n")
                    if not stat.S_ISLNK(details.st_mode):
                        discarded_inodes.add((details.st_dev, details.st_ino))
                # Older live callers need every holder row during installation.
                # Only the matching upgraded caller opts into compact evidence.
                if not compact_discarded or name == root:
                    rows[name] = [*file_identity(details), []]
                # Finalized task artifacts are disposable, but their symlink
                # targets and any nested repository or mount are not ours.
                if ".git" in Path(name).parts or details.st_dev != snap["path_id"][0]:
                    raise Retain("discarded-artifact-contains-repository-or-mount")
                if stat.S_ISDIR(details.st_mode):
                    stack.append((path, root, False))
                elif stat.S_ISLNK(details.st_mode):
                    destination = str(path.resolve())
                    if not (destination == snap["path"] or destination.startswith(snap["path"] + "/")):
                        discarded_links[destination] = (
                            list(file_identity(os.stat(destination))[:2])
                            if os.path.exists(destination) else None)
                elif not stat.S_ISREG(details.st_mode):
                    raise Retain("discarded-artifact-has-live-or-unknown-file-type")
                continue
            rows[name] = [*file_identity(details), disposable_metadata(path, until)]
            if empty_structure:
                if (not stat.S_ISDIR(details.st_mode) or ".git" in Path(name).parts
                        or name in head or name in entries
                        or details.st_dev != snap["path_id"][0]):
                    raise Retain("unclassified-ignored-directory")
                stack.append((path, None, True))
            elif name == ".git":
                data, _ = read_file(path, until, 4096)
                if data != ("gitdir: " + snap["gitdir"] + "\n").encode():
                    raise Retain("worktree-pointer-changed")
            elif name in gitlinks:
                if name in selected:
                    if not stat.S_ISDIR(details.st_mode):
                        raise Retain("disposal-linked-root")
                    continue
                proof = gitlink_proof[name]
                if proof["state"] != "empty" or list(file_identity(details)) != proof["directories"][name]:
                    raise Retain("gitlink-directory-changed")
            elif stat.S_ISDIR(details.st_mode):
                if name in expected_dirs:
                    stack.append((path, None, False))
                elif name in head or name in entries:
                    # A tracked or skip-worktree path replaced by a directory is
                    # an uncommitted deletion, never removable empty structure.
                    raise Retain("working-type-changed")
                elif ".git" in Path(name).parts or details.st_dev != snap["path_id"][0]:
                    raise Retain("unclassified-ignored-directory")
                else:
                    stack.append((path, None, True))
            elif name not in head:
                if name != "node_modules" or not stat.S_ISLNK(details.st_mode):
                    raise Retain("unclassified-untracked-or-ignored-content")
                destination = str(path.resolve(strict=True))
                if destination == snap["path"] or destination.startswith(snap["path"] + "/"):
                    raise Retain("dependency-donor-inside-checkout")
                donor = Path(destination).stat()
                if not stat.S_ISDIR(donor.st_mode) or donor.st_uid != os.getuid():
                    raise Retain("dependency-donor-is-not-directory")
                dependency = {"link": os.readlink(path), "destination": destination,
                              "identity": [donor.st_dev, donor.st_ino]}
            else:
                mode, oid = head[name]
                if stat.S_ISLNK(details.st_mode) and mode == 0o120000:
                    data = os.fsencode(os.readlink(path))
                    size = len(data)
                    digest = hashlib.sha1(b"blob " + str(size).encode() + b"\0" + data).hexdigest()
                elif stat.S_ISREG(details.st_mode) and mode in (0o100644, 0o100755):
                    if bool(details.st_mode & 0o111) != (mode == 0o100755):
                        raise Retain("working-mode-changed")
                    digest, size = tracked_blob(path, until, file_identity(details), SOURCE_LIMIT - used)
                else:
                    raise Retain("working-type-changed")
                used += size
                if used > SOURCE_LIMIT:
                    raise Retain("working-bytes-changed-or-limit")
                if digest != oid:
                    if not allow_committed_crlf or not stat.S_ISREG(details.st_mode):
                        raise Retain("working-bytes-changed-or-limit")
                    crlf_candidates.append((name, oid, size, digest))
        if file_identity(directory.lstat()) != file_identity(before):
            raise Retain("inventory-directory-changed")
    if crlf_candidates:
        verify_committed_crlf(snap, git, until, crlf_candidates)
        for name, *_ in crlf_candidates:
            tick(until)
            if list(file_identity((Path(snap["path"]) / name).lstat())) != rows[name][:-1]:
                raise Retain("file-changed")
    if not {name for name, entry in entries.items() if not entry[2] and name not in gitlinks}.issubset(rows):
        raise Retain("working-file-missing")
    if any(empty_gitlink(snap, name, until) != proof for name, proof in gitlink_proof.items()):
        raise Retain("gitlink-state-changed")
    result = {**index_proof, "entries": rows, "dependency": dependency}
    if logical_index:
        result["logical_index"] = {name: list(entry) for name, entry in entries.items()}
    if gitlink_proof:
        result["gitlinks"] = gitlink_proof
    if discard_ignored:
        result["discarded_links"] = discarded_links
    if compact_discarded:
        result["discarded_inodes"] = [list(item) for item in sorted(discarded_inodes)]
        result["discarded_roots"] = {
            root: {"count": discarded_counts[root], "sha256": discarded_hashes[root].hexdigest()}
            for root in sorted(discarded_roots)
        }
    return result


def fields(kind, names):
    return [(name, kind) for name in names.split()]


# Darwin proc_info.h ABI. Full structures keep vnode identity available even
# when the kernel's MAXPATHLEN path buffer cannot represent a complete path.
class BSD(C.Structure):
    _fields_ = fields(C.c_uint32, "flags status xstatus pid ppid uid gid ruid rgid svuid svgid reserved") + [
        ("comm", C.c_char * 16), ("name", C.c_char * 32),
    ] + fields(C.c_uint32, "nfiles pgid jobc tdev tpgid") + [
        ("nice", C.c_int32), ("start_sec", C.c_uint64), ("start_usec", C.c_uint64)]


class VStat(C.Structure):
    _fields_ = [("dev", C.c_uint32), ("mode", C.c_uint16), ("nlink", C.c_uint16),
                ("ino", C.c_uint64), ("uid", C.c_uint32), ("gid", C.c_uint32)] + fields(
        C.c_int64, "atime atimens mtime mtimens ctime ctimens birth birthns size blocks"
    ) + fields(C.c_uint32, "blksize flags gen rdev") + [("spare", C.c_int64 * 2)]


class VPath(C.Structure):
    _fields_ = [("stat", VStat), ("type", C.c_int32), ("pad", C.c_int32),
                ("fsid", C.c_int32 * 2), ("path", C.c_char * 1024)]


class CWD(C.Structure):
    _fields_ = [("cwd", VPath), ("root", VPath)]


class FD(C.Structure):
    _fields_ = [("number", C.c_uint32), ("kind", C.c_uint32)]


class FDPath(C.Structure):
    _fields_ = [("openflags", C.c_uint32), ("status", C.c_uint32),
                ("offset", C.c_int64), ("type", C.c_int32), ("guard", C.c_uint32),
                ("vnode", VPath)]


class ThreadPath(C.Structure):
    _fields_ = [("times", C.c_uint64 * 2), ("scheduling", C.c_int32 * 8),
                ("name", C.c_char * 64), ("vnode", VPath)]


class Region(C.Structure):
    _fields_ = fields(C.c_uint32, "protection max_protection inheritance flags") + [
        ("offset", C.c_uint64), ("counters", C.c_uint32 * 14),
        ("address", C.c_uint64), ("size", C.c_uint64), ("vnode", VPath)]


def platform_key():
    return {"system": platform.system(), "release": platform.release(),
            "machine": platform.machine()}


HOLDER_COVERAGE = "bounded-native"


def check_holder_platform():
    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise Retain("holder-backend-unqualified-platform")
    if [C.sizeof(t) for t in (BSD, VStat, VPath, CWD, FDPath, ThreadPath, Region)] != [
            136, 136, 1176, 2352, 1200, 1288, 1272]:
        raise Retain("holder-native-ABI-mismatch")


class Darwin:
    """Same real/effective UID coverage; selected errors never become absence."""
    def __init__(self, until):
        check_holder_platform()
        self.until = until
        self.lib = C.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        for name in ("proc_listpids", "proc_pidinfo", "proc_pidfdinfo", "proc_pidfileportinfo"):
            fn = getattr(self.lib, name)
            fn.restype = C.c_int
        self.lib.proc_listpids.argtypes = [C.c_uint32, C.c_uint32, C.c_void_p, C.c_int]
        self.lib.proc_pidinfo.argtypes = [C.c_int, C.c_int, C.c_uint64, C.c_void_p, C.c_int]
        self.lib.proc_pidfdinfo.argtypes = [C.c_int, C.c_int, C.c_int, C.c_void_p, C.c_int]
        self.lib.proc_pidfileportinfo.argtypes = [C.c_int, C.c_uint32, C.c_int, C.c_void_p, C.c_int]
        self.calls = 0

    def call(self, fn, *args):
        tick(self.until)
        self.calls += 1
        if self.calls > 200000:
            raise Retain("holder-native-call-limit")
        C.set_errno(0)
        count = fn(*args)
        return count, C.get_errno()

    def info(self, pid, flavor, kind, arg=0, *, end=False):
        value = kind()
        count, error = self.call(self.lib.proc_pidinfo, pid, flavor, arg,
                                 C.byref(value), C.sizeof(value))
        # PATHINFO2 uses EINVAL for exhaustion AND vnode acquisition failure.
        # Accept that bounded native endpoint, never claim complete VM coverage.
        # Surfaced ESRCH remains process churn, not successful exhaustion.
        if end and count == 0 and error == errno.EINVAL:
            return None
        if count != C.sizeof(value) or error:
            raise Retain(f"holder-visibility-unknown:pid={pid}:flavor={flavor}:errno={error}")
        return value

    def array(self, pid, flavor, kind, cap):
        array = (kind * (cap + 1))()
        count, error = self.call(self.lib.proc_pidinfo, pid, flavor, 0,
                                 C.byref(array), C.sizeof(array))
        if error or count < 0 or count % C.sizeof(kind) or count >= C.sizeof(array):
            raise Retain(f"holder-list-unknown:pid={pid}:flavor={flavor}:errno={error}")
        return list(array[:count // C.sizeof(kind)])

    def population(self):
        result = set()
        for flavor in (4, 5):  # PROC_UID_ONLY and PROC_RUID_ONLY, both required.
            array = (C.c_int * 4097)()
            count, error = self.call(self.lib.proc_listpids, flavor, os.getuid(),
                                     C.byref(array), C.sizeof(array))
            if error or count <= 0 or count % 4 or count >= C.sizeof(array):
                raise Retain("holder-process-population-unknown")
            result.update(pid for pid in array[:count // 4] if pid > 0)
        if os.getpid() not in result or len(result) > 4096:
            raise Retain("holder-process-population-incomplete")
        return result

    @staticmethod
    def birth(info):
        return [info.pid, info.start_sec, info.start_usec, info.uid, info.ruid]

    def references(self, pid, before):
        cwd = self.info(pid, 9, CWD)
        yield "cwd", cwd.cwd
        yield "root", cwd.root
        for flavor, method in ((1, self.lib.proc_pidfdinfo), (14, self.lib.proc_pidfileportinfo)):
            descriptors = self.array(pid, flavor, FD, 16384)
            for item in descriptors:
                if item.kind != 1:  # PROX_FDTYPE_VNODE, independent of access flags.
                    if item.kind in (0, 2, 3, 4, 5, 6, 7, 9, 10, 11):
                        continue  # Known non-vnode kinds from Darwin proc_info.h.
                    raise Retain(f"holder-descriptor-kind-unknown:pid={pid}:kind={item.kind}")
                value = FDPath()
                count, error = self.call(method, pid, item.number, 2,
                                         C.byref(value), C.sizeof(value))
                if error or count != C.sizeof(value):
                    raise Retain(f"holder-fd-unknown:pid={pid}:errno={error}")
                yield "fd" if flavor == 1 else "fileport", value.vnode
            if [(d.number, d.kind) for d in descriptors] != [
                    (d.number, d.kind) for d in self.array(pid, flavor, FD, 16384)]:
                raise Retain("holder-descriptor-population-changed")
        if before.flags & 0x100:  # PROC_FLAG_THCWD
            threads = self.array(pid, 6, C.c_uint64, 8192)
            for thread in threads:
                yield "thread-cwd", self.info(pid, 10, ThreadPath, thread).vnode
            if threads != self.array(pid, 6, C.c_uint64, 8192):
                raise Retain("holder-thread-population-changed")
        address = 0
        for _ in range(65536):
            region = self.info(pid, 22, Region, address, end=True)
            if region is None:
                break
            next_address = region.address + region.size
            if (region.address < address or not region.size
                    or next_address <= address or next_address >= 2**64):
                raise Retain(f"holder-region-iteration-invalid:pid={pid}:cursor={address}:"
                             f"address={region.address}:size={region.size}:flags={region.flags}:"
                             f"offset={region.offset}:user_tag={region.counters[2]}:"
                             f"share_mode={region.counters[9]}:depth={region.counters[13]}")
            # A mapped-vnode result with missing identity is not anonymous VM.
            # XNU can suppress fill_vnodeinfo errors before copying this ABI out.
            if not region.vnode.stat.ino or region.vnode.type != 1:
                raise Retain("holder-region-vnode-unknown")
            yield "mapping", region.vnode
            address = next_address
        else:
            raise Retain("holder-region-limit")

    def observe(self, domains, inodes, known=()):
        initial = self.population()
        known = {tuple(row) for row in known}
        selected = initial | {row[0] for row in known}
        births, holders = {}, []
        for pid in sorted(selected):
            before = self.info(pid, 3, BSD)
            birth = self.birth(before)
            if pid != before.pid or (pid in initial and os.getuid() not in (before.uid, before.ruid)):
                raise Retain("holder-process-identity-changed")
            if any(row[0] == pid for row in known) and tuple(birth) not in known:
                raise Retain("known-holder-identity-changed")
            births[pid] = birth
            for kind, vnode in self.references(pid, before):
                key = (vnode.stat.dev, vnode.stat.ino)
                path = os.fsdecode(bytes(vnode.path))
                if key in inodes or any(path == root or path.startswith(root + "/") for root in domains):
                    holders.append({"identity": birth, "kind": kind})
            after = self.info(pid, 3, BSD)
            if self.birth(after) != birth or bool(after.flags & 0x100) != bool(before.flags & 0x100):
                raise Retain("holder-process-changed")
        if self.population() != initial:
            raise Retain("holder-process-population-changed")
        for pid, birth in births.items():
            if self.birth(self.info(pid, 3, BSD)) != birth:
                raise Retain("holder-process-changed")
        # Complete selected-process enumeration under a bounded cooperative
        # contract, not proof that libproc exposed every live mapped vnode.
        return {"scope": "real-or-effective-uid-and-known-processes", "processes": len(births),
                "holders": holders, "mapping_coverage": HOLDER_COVERAGE,
                "native_calls": self.calls, "platform": platform_key()}


def non_granting_acl(path, until):
    if platform.system() != "Darwin":
        raise Retain("native-access-boundary-unqualified")
    lib = C.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
    lib.acl_get_fd_np.argtypes = [C.c_int, C.c_int]
    lib.acl_get_fd_np.restype = C.c_void_p
    lib.acl_get_entry.argtypes = [C.c_void_p, C.c_int, C.POINTER(C.c_void_p)]
    lib.acl_get_tag_type.argtypes = [C.c_void_p, C.POINTER(C.c_int)]
    lib.acl_to_text.argtypes = [C.c_void_p, C.POINTER(C.c_ssize_t)]
    lib.acl_to_text.restype = C.c_void_p
    lib.acl_free.argtypes = [C.c_void_p]
    # Recovery already holds its directory through a pinned parent. Borrow that
    # descriptor without resolving the pathname again or taking its ownership.
    source_fd = isinstance(path, int)
    named = os.fstat(path) if source_fd else os.lstat(path)
    fd = os.dup(path) if source_fd else os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    acl = None
    try:
        if file_identity(os.fstat(fd)) != file_identity(named):
            raise Retain("native-acl-object-changed")
        C.set_errno(0)
        acl = lib.acl_get_fd_np(fd, 0x100)
        if not acl:
            if C.get_errno() == errno.ENOENT:
                return None
            raise Retain("native-acl-unavailable")
        entry = C.c_void_p()
        # Darwin returns 0 for an entry and -1/EINVAL at the end (unlike Linux).
        # DENY-only ACLs cannot grant access beyond the checked POSIX modes;
        # macOS uses one on ordinary home directories to deny deletion.
        for index in range(1025):
            tick(until)
            C.set_errno(0)
            result = lib.acl_get_entry(acl, 0 if index == 0 else -1, C.byref(entry))
            if result == -1 and C.get_errno() == errno.EINVAL:
                break
            if result != 0 or index == 1024:
                raise Retain("native-acl-unavailable")
            tag = C.c_int()
            if lib.acl_get_tag_type(entry, C.byref(tag)) != 0 or tag.value != 2:
                raise Retain("native-acl-grants-or-unknown")
        length = C.c_ssize_t()
        text = lib.acl_to_text(acl, C.byref(length))
        if not text:
            raise Retain("native-acl-unavailable")
        try:
            if not 8 <= length.value <= 65536 or C.string_at(text, 8) != b"!#acl 1\n":
                raise Retain("native-acl-flags-present")
            return hashlib.sha256(C.string_at(text, length.value)).hexdigest()
        finally:
            lib.acl_free(text)
    finally:
        if acl:
            lib.acl_free(acl)
        after = os.fstat(fd)
        os.close(fd)
        current = os.fstat(path) if source_fd else os.lstat(path)
        if file_identity(named) != file_identity(after) or file_identity(named) != file_identity(current):
            raise Retain("native-acl-object-changed")


def access_boundary(path, until, *, require_private=True):
    """Bind safe ancestry; content domains also require a private component."""
    path = Path(path)
    if not path.is_absolute() or str(path.resolve(strict=True)) != str(path):
        raise Retain("access-boundary-linked")
    result, private = [], False
    for current in reversed((path, *path.parents)):
        tick(until)
        s = current.lstat()
        # Sticky ancestry still needs private protection against another user
        # replacing path components, including in namespace-only admission.
        require_private |= bool(s.st_mode & stat.S_ISVTX)
        if (not stat.S_ISDIR(s.st_mode) or s.st_uid not in (0, os.getuid())
                or s.st_mode & 0o022):
            # A root-owned sticky temporary parent is safe only ABOVE an owned
            # private boundary; fixtures and native /private/tmp use this shape.
            if not (s.st_uid == 0 and s.st_mode & stat.S_ISVTX and stat.S_ISDIR(s.st_mode)):
                raise Retain("access-boundary-writable")
        acl = non_granting_acl(current, until)
        private |= s.st_uid == os.getuid() and not s.st_mode & 0o077
        result.append([str(current), [s.st_dev, s.st_ino, s.st_mode, s.st_uid,
                                     s.st_gid, getattr(s, "st_flags", 0)], acl])
    if require_private and not private:
        raise Retain("owner-private-access-boundary-required")
    return result


def admin_inventory(snap, git, until, *, preserved_oids=None, discard_modules=False):
    return _admin_inventory(snap, git, until, preserved_oids=preserved_oids, retained=False,
                            discard_modules=discard_modules)


def recovery_admin_inventory(snap, git, until):
    # Recovery retains this directory. Fetched and stopped-rebase commits need
    # exact custody and valid objects, not proof permitting their deletion.
    return _admin_inventory(snap, git, until, preserved_oids={snap["head"]}, retained=True)


def _admin_inventory(snap, git, until, *, preserved_oids, retained, discard_modules=False):
    root = Path(snap["gitdir"])
    rows = {"": [[*file_identity(root.lstat()), disposable_metadata(root, until)], None]}
    used = 0
    qualified_fetch_oids = set()
    orig_head = None
    stack = [root]
    while stack:
        directory = stack.pop()
        tick(until)
        before = directory.lstat()
        entries = []
        with os.scandir(directory) as scan:
            for entry in scan:
                tick(until)
                if len(rows) + len(entries) >= 1024:
                    raise Retain("admin-lock-or-population-unsupported")
                entries.append(entry)
        # Inventory Git's pre-operation tip before using it as a search hint.
        entries.sort(key=lambda entry: entry.name != "ORIG_HEAD")
        for entry in entries:
            path = Path(entry.path)
            s = path.lstat()
            attrs = disposable_metadata(path, until)
            name = str(path.relative_to(root))
            if len(rows) >= 1024 or path.name.endswith(".lock") or s.st_dev != snap["gitdir_id"][0]:
                raise Retain("admin-lock-or-population-unsupported")
            if stat.S_ISDIR(s.st_mode):
                if discard_modules and name == "modules":
                    rows[name] = [[*file_identity(s), attrs], None]
                    continue
                if name not in ("logs", "refs", "info"):
                    raise Retain("admin-recovery-directory-present")
                stack.append(path)
                rows[name] = [[*file_identity(s), attrs], None]
            elif stat.S_ISREG(s.st_mode) and (name in (
                    "HEAD", "index", "commondir", "gitdir", "locked", "ORIG_HEAD", "logs/HEAD",
                    "config.worktree", "info/sparse-checkout", "COMMIT_EDITMSG", "AUTO_MERGE")
                    or (name == "FETCH_HEAD" and preserved_oids is not None)
                    or (name == "REBASE_HEAD" and retained)):
                limit = INDEX_LIMIT if name == "index" else LEAF_LIMIT
                data, identity = read_file(path, until, min(limit, PASS_LIMIT - used))
                used += len(data)
                if name == "ORIG_HEAD" and re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\n", data):
                    orig_head = data[:-1].decode("ascii")
                if name == "REBASE_HEAD":
                    if (identity[3] != os.getuid()
                            or re.fullmatch(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\n", data) is None):
                        raise Retain("rebase-head-recovery-required")
                    oid = data[:-1].decode("ascii")
                    try:
                        if git(snap["path"], "--no-replace-objects", "cat-file", "-t", oid,
                               raw=True, strict=True, deadline=until) != b"commit\n":
                            raise Retain("rebase-head-recovery-required")
                    except Retain as error:
                        raise Retain("rebase-head-recovery-required") from error
                if name == "FETCH_HEAD":
                    # Git writes OID, merge marker, and note/URL, terminated by LF.
                    # Deletion requires refs retained outside this admin directory.
                    if data and not data.endswith(b"\n"):
                        raise Retain("fetch-head-recovery-required")
                    for line in data.split(b"\n")[:-1]:
                        tick(until)
                        record = re.fullmatch(
                            rb"([0-9a-f]{40}(?:[0-9a-f]{24})?)\t(?:not-for-merge)?\t[^\0\n]*", line)
                        if record is None:
                            raise Retain("fetch-head-recovery-required")
                        oid = record[1].decode("ascii")
                        if oid not in qualified_fetch_oids:
                            try:
                                if git(snap["path"], "--no-replace-objects", "cat-file", "-t", oid,
                                       raw=True, strict=True, deadline=until) != b"commit\n":
                                    raise Retain("fetch-head-recovery-required")
                                if not retained and oid not in preserved_oids and git(
                                        snap["path"], "--no-replace-objects", "rev-list", "--max-count=1",
                                        oid, "--not", *sorted(preserved_oids), "--",
                                        raw=True, strict=True, deadline=until):
                                    raise Retain("fetch-head-recovery-required")
                            except Retain as error:
                                raise Retain("fetch-head-recovery-required") from error
                            qualified_fetch_oids.add(oid)
                if name == "AUTO_MERGE":
                    # Successful ort rebases leave this tree ref. A divergent
                    # conflict snapshot is recovery data, not disposable state.
                    tree = git(snap["path"], "rev-parse", snap["head"] + "^{tree}")
                    if data != os.fsencode(tree + "\n"):
                        raise Retain("auto-merge-tree-recovery-required")
                if name == "COMMIT_EDITMSG":
                    message = git(snap["path"], "--no-replace-objects", "show", "-s", "--format=%B%x00",
                                  snap["head"], strict=True, deadline=until, capture_limit=LEAF_LIMIT)
                    if not message.endswith("\0"):
                        raise Retain("commit-message-proof-invalid")
                    expected = os.fsencode(message[:-1])
                    if data != expected:
                        # Editor commits leave status comments in this file.
                        # Reuse Git's cleanup; unsupported scissors/verbose
                        # residue and substantive drafts remain recovery data.
                        mode = git(snap["path"], "config", "--default", "default", "--get", "commit.cleanup")
                        comment = git(snap["path"], "config", "--default", "#", "--get", "core.commentChar")
                        if mode not in ("default", "strip", "whitespace") or comment == "auto":
                            raise Retain("commit-cleanup-mode-unqualified")
                        options = () if mode == "whitespace" else ("--strip-comments",)
                        cleaned = git(snap["path"], "stripspace", *options, input_data=data, raw=True)
                        if cleaned != expected:
                            # Integrations can leave the last authored message behind.
                            # Prefer the old tip only within surviving ref/reflog
                            # custody; ORIG_HEAD never adds a proof root.
                            candidates = sorted((preserved_oids or set()) - {snap["head"]},
                                                key=lambda oid: (oid != orig_head, oid))
                            bounded = candidates[:128]
                            if bounded:
                                # A framed reflog can name non-commits. Qualify the
                                # whole read window before any bytes attest a draft.
                                objects = git(snap["path"], "--no-replace-objects", "cat-file",
                                              "--batch-check=%(objectname) %(objecttype)",
                                              input_data=os.fsencode("".join(oid + "\n" for oid in bounded)),
                                              raw=True, strict=True, deadline=until,
                                              capture_limit=LEAF_LIMIT)
                                if objects != os.fsencode("".join(oid + " commit\n" for oid in bounded)):
                                    raise Retain("commit-message-proof-invalid")
                            # Bound actual reads: a large surviving reflog can
                            # still contain a matching proof within this budget.
                            for number, oid in enumerate(candidates):
                                if number == 128:
                                    raise Retain("commit-message-proof-limit")
                                message = git(snap["path"], "--no-replace-objects", "show", "-s",
                                              "--format=%B%x00", oid, strict=True, deadline=until,
                                              capture_limit=LEAF_LIMIT)
                                if not message.endswith("\0"):
                                    raise Retain("commit-message-proof-invalid")
                                if cleaned == os.fsencode(message[:-1]):
                                    break
                            else:
                                raise Retain("commit-message-recovery-required")
                    if file_identity(path.lstat()) != identity:
                        raise Retain("commit-message-recovery-required")
                if name == "config.worktree":
                    keys = git(snap["path"], "config", "--file", str(path), "--no-includes",
                               "--null", "--name-only", "--list").split("\0")
                    allowed = {"core.sparsecheckout", "core.sparsecheckoutcone", "index.sparse",
                               "dotfiles.sparseprofile", "dotfiles.sparseprofilefile", "core.hookspath"}
                    if any(key and key.lower() not in allowed for key in keys):
                        raise Retain("worktree-config-recovery-required")
                    if any(key.lower() == "core.hookspath" for key in keys):
                        hooks = git(snap["path"], "config", "--file", str(path), "--no-includes",
                                    "--null", "--get-all", "core.hooksPath",
                                    raw=True, strict=True, deadline=until)
                        # Admit only the repository convention, never custom or duplicate values.
                        if hooks != b"git-hooks\0":
                            raise Retain("worktree-config-recovery-required")
                    if file_identity(path.lstat()) != identity:
                        raise Retain("worktree-config-changed")
                if name == "FETCH_HEAD":
                    rows[name] = [[*identity, attrs], hashlib.sha256(data).hexdigest(),
                                  sorted(qualified_fetch_oids)]
                elif name in ("ORIG_HEAD", "logs/HEAD", "REBASE_HEAD"):
                    # Bind named objects for deletion reachability checks or
                    # retained-recovery custody; only deletion needs ancestry.
                    refs = data.split() if name != "logs/HEAD" else [
                        oid for line in data.splitlines() for oid in line.split()[:2]]
                    rows[name] = [[*identity, attrs], hashlib.sha256(data).hexdigest(),
                                  sorted(set(os.fsdecode(x) for x in refs if x != b"0" * 40))]
                else:
                    rows[name] = [[*identity, attrs], hashlib.sha256(data).hexdigest()]
            else:
                raise Retain("admin-recovery-content-unknown")
        if file_identity(directory.lstat()) != file_identity(before):
            raise Retain("admin-directory-changed")
    return rows


@contextlib.contextmanager
def maintainer_lock(codex_home):
    parent = Path(codex_home) / "locks"
    if not parent.exists():
        parent.mkdir(mode=0o700)
    s = parent.lstat()
    if (not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o022
            or str(parent.resolve()) != str(parent)):
        raise Retain("maintainer-coordination-path-unsafe")
    lock = parent / "agent-worktree-maintain.lock"
    try:
        lock.mkdir(mode=0o700)
    except FileExistsError as error:
        raise Retain("maintainer-lock-present") from error
    identity = file_identity(lock.lstat())[:2]
    pidfile = lock / "pid"
    fd = None
    try:
        fd = os.open(pidfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        pid_identity = file_identity(os.fstat(fd))[:2]
        os.write(fd, (str(os.getpid()) + "\n").encode())
        os.fsync(fd)
        yield
    finally:
        if fd is not None:
            os.close(fd)
            if (file_identity(lock.lstat())[:2] == identity
                    and file_identity(pidfile.lstat())[:2] == pid_identity):
                pidfile.unlink()
                lock.rmdir()

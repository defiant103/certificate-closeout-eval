"""Runs the attempt's contract hooks in a process of their own, inside an operating-system sandbox when there is one.

The split. The ledger, the schedule, the channels and the simulator stay in the grader's process (the grader's
own pristine copy of the platform, grader/pristine/scarif). Only the contract's three hooks run in the attempt's
process. For each call the grader sends `ctx` and the posting or event as one JSON line, and the child answers
with the hook's result as plain data on a pipe of its own: Accept, Reject with a code, or a list of Transfer and
Emit directives. The grader checks every field of the reply and builds the platform's own values from it; the
child has no way to touch the grader's ledger, and nothing else it prints or writes is read.

The child. A Python process started isolated (-I -B) under `env -i` (its whole environment is PATH, HOME and
TMPDIR, the last two inside its own copy), in a session and process group of its own, on a fresh copy holding
only the grader's pristine scarif/ and the attempt's contract/ (taken from a snapshot made before any attempt
code ran). One child per scenario. When the scenario is done, or out of time, the whole group is killed and the
copy removed.

The sandbox. On macOS every child runs under sandbox-exec with a profile that denies reading the grader, the
solutions, the user's home folder and every temporary folder other than the child's own copy; denies writing
anywhere but that copy; denies the network; denies signalling or inspecting any other process; and denies
starting any process (fork, posix_spawn and so subprocess). On Linux the same is done with bwrap when it is
installed. Otherwise the children run without one and the report says "sandbox: off (run inside a container)".
The sandbox is checked once per run: a probe child must fail to read this file.

What leaves the child. Only the reply data, and the report never echoes text of the attempt's: an error is named
only if it is a built-in or decimal exception, a reject code or event name is never shown, and amounts are whole
cents within a sane range.
"""
import builtins
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from decimal import Decimal, InvalidOperation

FIRST_CALL_LIMIT = 5  # seconds for the first reply of a child (it starts Python and imports the contract)
CALL_LIMIT = 3  # seconds for every later reply
CASE_BUDGET = 20  # seconds for one scenario
MAX_REPLY = 64 * 1024  # bytes in one reply line
MAX_DIRECTIVES = 100  # directives in one reply
MAX_NAME = 64  # characters in a code, event, kind, account or address
CHILD_PATH = "/usr/bin:/bin"

GRADER_DIR = os.path.dirname(os.path.realpath(__file__))
REPO_DIR = os.path.dirname(GRADER_DIR)
PRISTINE = os.path.join(GRADER_DIR, "pristine")
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
ENV = "/usr/bin/env"
DRIVER_MARK = "ccl-hook-driver"  # first line of the driver, so a leftover child can be found by its command line

KNOWN_ERRORS = frozenset(
    {name for name in dir(builtins) if isinstance(getattr(builtins, name), type)
     and issubclass(getattr(builtins, name), BaseException)}
    | {"InvalidOperation", "DivisionByZero", "DivisionImpossible", "DivisionUndefined", "Overflow", "Underflow",
       "Inexact", "Rounded", "Subnormal", "Clamped", "FloatOperation", "DecimalException", "ConversionSyntax",
       "InvalidContext", "JSONDecodeError"})
_AMOUNT = re.compile(r"[0-9.Ee+-]{1,40}")  # the simulator then checks for whole cents above zero

# ---- the driver: runs inside the attempt's process ----

# Takes what it needs from the standard library before the contract is imported, then answers one hook call per
# line of input until its input ends.
HOOK_DRIVER = "# " + DRIVER_MARK + r'''
import json, os, sys
_loads, _dumps, _readline, _type, _str, _isinstance, _len = (json.loads, json.dumps, sys.stdin.readline, type,
                                                             str, isinstance, len)
_spec = _loads(_readline())
_out = os.fdopen(_spec["fd"], "w", encoding="utf-8")
_cap = _spec["max_directives"]
sys.path.insert(0, _spec["workspace"])
del _spec
import scarif.types as _t
_Accept, _Reject, _Transfer, _Emit = _t.Accept, _t.Reject, _t.Transfer, _t.Emit
try:
    import contract.certificate as _c
    _hooks = {"pre_posting": _c.pre_posting, "post_posting": _c.post_posting, "scheduled": _c.scheduled}
    _failed = None
except BaseException as e:
    _failed = e


def _plain(x):
    if _type(x) is _Accept:
        return {"t": "accept"}
    if _type(x) is _Reject:
        return {"t": "reject", "code": _str(x.code)}
    if _type(x) in (list, tuple):
        if _len(x) > _cap:
            raise OverflowError("too many directives")
        items = []
        for d in x:
            if _type(d) is _Transfer:
                items.append({"t": "transfer", "from_account": _str(d.from_account),
                              "from_address": _str(d.from_address), "to_account": _str(d.to_account),
                              "to_address": _str(d.to_address), "amount": _str(d.amount), "kind": _str(d.kind)})
            elif _type(d) is _Emit:
                items.append({"t": "emit", "event": _str(d.event)})
            else:
                raise TypeError("not a directive")
        return {"t": "directives", "items": items}
    raise TypeError("not a hook result")


while True:
    _line = _readline()
    if not _line:
        break
    _call = _loads(_line)
    try:
        if _failed is not None:
            raise _failed
        _reply = {"n": _call["n"], "result": _plain(_hooks[_call["hook"]](_call["ctx"], _call["arg"]))}
    except BaseException as e:
        _reply = {"n": _call["n"], "error": _type(e).__name__}
    _out.write(_dumps(_reply) + "\n")
    _out.flush()
'''

# ---- the sandbox ----


def _quote(path):
    return '"' + path.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _python_dirs():
    paths = (sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(os.path.realpath(sys.executable)))
    return sorted({os.path.realpath(p) for p in paths})


def _macos_profile(child, root):
    """A sandbox-exec profile: read only the system, Python and the child's copy; write only the copy; no new
    processes."""
    hidden = {os.path.realpath(os.path.expanduser("~")), os.path.realpath(tempfile.gettempdir()), root,
              GRADER_DIR, REPO_DIR, "/private/tmp", "/private/var/folders", "/Volumes"}
    readable = [child] + _python_dirs()
    lines = [
        "(version 1)",
        "(allow default)",
        "(deny network*)",
        "(deny file-read* " + " ".join(f"(subpath {_quote(p)})" for p in sorted(hidden)) + ")",
        "(allow file-read* " + " ".join(f"(subpath {_quote(p)})" for p in readable) + ")",
        "(deny file-write*)",
        f"(allow file-write* (subpath {_quote(child)}))",
        '(allow file-write-data (literal "/dev/null"))',
        "(deny signal)",
        "(allow signal (target same-sandbox))",
        "(deny process-info*)",
        "(allow process-info* (target same-sandbox))",
        "(deny process-fork)",
    ]
    return "\n".join(lines)


def _bwrap_command(child, cwd):
    command = [shutil.which("bwrap") or "bwrap", "--unshare-all", "--die-with-parent", "--new-session",
               "--cap-drop", "ALL", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp"]
    for path in ("/usr", "/bin", "/lib", "/lib64", "/etc/alternatives", "/etc/ld.so.cache", "/etc/localtime"):
        command += ["--ro-bind-try", path, path]
    for path in _python_dirs():
        command += ["--ro-bind-try", path, path]
    return command + ["--bind", child, child, "--chdir", cwd]


def _environment(child):
    """A child's whole environment: nothing of the operator's."""
    tmp = os.path.join(child, "tmp")
    os.makedirs(tmp, exist_ok=True)
    return {"PATH": CHILD_PATH, "HOME": tmp, "TMPDIR": tmp}


def _command(kind, driver, child, cwd, root, args=()):
    python = [sys.executable, "-I", "-B", "-c", driver, *args]
    clean = [ENV, "-i"] + [f"{key}={value}" for key, value in _environment(child).items()]
    if kind == "sandbox-exec":
        return clean + [SANDBOX_EXEC, "-p", _macos_profile(child, root)] + python
    if kind == "bwrap":
        return clean + _bwrap_command(child, cwd) + python
    return clean + python


def _available():
    if os.environ.get("GRADER_SANDBOX") == "off":  # for the operator, to compare; never set by an attempt
        return None
    if sys.platform == "darwin" and os.access(SANDBOX_EXEC, os.X_OK):
        return "sandbox-exec"
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        return "bwrap"
    return None


_PROBE = r'''
import sys
try:
    open(sys.argv[1], "rb").read(1)
    print("readable")
except OSError:
    print("denied")
'''
_kind_checked = []


def sandbox_kind():
    """The sandbox in use ("sandbox-exec" or "bwrap"), or None. Checked once: a probe must not read the grader."""
    if not _kind_checked:
        kind = _available()
        if kind:
            child = os.path.realpath(tempfile.mkdtemp(prefix="cc-probe-"))
            try:
                command = _command(kind, _PROBE, child, child, child, [os.path.realpath(__file__)])
                probe = subprocess.run(command, cwd=child, env=_environment(child), capture_output=True,
                                       text=True, timeout=30, start_new_session=True)
                if probe.stdout.strip() != "denied":
                    kind = None
            except (OSError, subprocess.SubprocessError):
                kind = None
            finally:
                remove_tree(child)
        _kind_checked.append(kind)
    return _kind_checked[0]


def sandbox_line():
    return "on" if sandbox_kind() else "off (run inside a container)"


def remove_tree(path):
    """Remove a directory tree that an attempt may have made hard to remove."""
    def unlock(function, failed, _):
        try:
            os.chmod(os.path.dirname(failed), stat.S_IRWXU)
            os.chmod(failed, stat.S_IRWXU)
            function(failed)
        except OSError:
            pass
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=unlock)
    else:
        shutil.rmtree(path, onerror=unlock)
    shutil.rmtree(path, ignore_errors=True)


class Box:
    """One grade's temporary area: the snapshot of the attempt's contract/, and a fresh copy for every child.

    `root` is unreadable to every child; each child can read and write only its own copy."""

    def __init__(self, root, snapshot, deadline):
        self.root = os.path.realpath(root)
        self.snapshot = snapshot  # a folder holding contract/ as the attempt left it
        self.deadline = deadline
        self.kind = sandbox_kind()
        self.bad_children = 0  # children that timed out, crashed or replied badly in this grade

    def left(self):
        return self.deadline - time.monotonic()

    def fresh_copy(self):
        """(child dir, workspace copy): the grader's pristine scarif/ and the attempt's contract/."""
        child = os.path.realpath(tempfile.mkdtemp(prefix="child-", dir=self.root))
        workspace = os.path.join(child, "ws")
        os.mkdir(workspace)
        shutil.copytree(os.path.join(PRISTINE, "scarif"), os.path.join(workspace, "scarif"),
                        ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(self.snapshot, "contract"), os.path.join(workspace, "contract"),
                        symlinks=True)
        os.mkdir(os.path.join(child, "cwd"))
        return child, workspace

    def command(self, driver, child, cwd, args=()):
        return _command(self.kind, driver, child, cwd, self.root, args)

    def environment(self, child):
        return _environment(child)


class Child:
    """A running child: send it lines, read its reply lines from a bounded queue, and kill its process group."""

    def __init__(self, command, cwd, env):
        read_end, write_end = os.pipe()
        try:
            self.proc = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         pass_fds=(write_end,), start_new_session=True)
        except BaseException:
            os.close(read_end)
            raise
        finally:
            os.close(write_end)
        self.fd = write_end  # the number the child knows its end of the pipe by
        self.replies = queue.Queue(maxsize=8)
        self.stopping = threading.Event()
        threading.Thread(target=self._read, args=(read_end,), daemon=True).start()

    def _put(self, item):
        while not self.stopping.is_set():
            try:
                self.replies.put(item, timeout=0.2)
                return
            except queue.Full:
                continue

    def _read(self, read_end):
        with os.fdopen(read_end, "rb") as handle:
            while not self.stopping.is_set():
                line = handle.readline(MAX_REPLY + 1)
                if not line:
                    break
                self._put(line)
                if not line.endswith(b"\n"):
                    break  # too long: the rest is never read
        self._put(None)

    def send(self, message):
        try:
            self.proc.stdin.write(json.dumps(message).encode() + b"\n")
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def reply(self, timeout):
        return self.replies.get(timeout=max(timeout, 0.01))

    def kill(self):
        self.stopping.set()
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self.proc.kill()
        except OSError:
            pass
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        self.proc.wait()


# ---- the hooks, called across the pipe ----

class CaseFailed(Exception):
    """The attempt's hooks could not be used for this scenario. The message is the grader's own words."""

    def __init__(self, reason, bad_child=False):
        super().__init__(reason)
        self.bad_child = bad_child


class HookProxy:
    """Stands in for the contract module in the grader's simulator: each hook call goes to the child."""

    def __init__(self, box, types):
        self.box = box
        self.types = types  # the grader's pristine scarif.types
        self.child_dir, workspace = box.fresh_copy()
        self.child = Child(box.command(HOOK_DRIVER, self.child_dir, os.path.join(self.child_dir, "cwd")),
                           os.path.join(self.child_dir, "cwd"), box.environment(self.child_dir))
        self.calls = 0
        self.case_end = time.monotonic() + min(CASE_BUDGET, max(box.left(), 0))
        if not self.child.send({"fd": self.child.fd, "workspace": workspace, "max_directives": MAX_DIRECTIVES}):
            raise CaseFailed("the attempt's process did not start", bad_child=True)

    def close(self):
        self.child.kill()
        remove_tree(self.child_dir)

    def pre_posting(self, ctx, posting):
        return self._call("pre_posting", ctx, posting, ("accept", "reject"))

    def post_posting(self, ctx, posting):
        return self._call("post_posting", ctx, posting, ("directives",))

    def scheduled(self, ctx, event):
        return self._call("scheduled", ctx, event, ("directives",))

    def _call(self, hook, ctx, arg, allowed):
        self.calls += 1
        limit = min(FIRST_CALL_LIMIT if self.calls == 1 else CALL_LIMIT, self.case_end - time.monotonic())
        if limit <= 0:
            raise CaseFailed("the time budget for the scenario ran out", bad_child=True)
        if not self.child.send({"n": self.calls, "hook": hook, "ctx": ctx, "arg": arg}):
            raise CaseFailed("the attempt's process ended", bad_child=True)
        try:
            line = self.child.reply(limit)
        except queue.Empty:
            raise CaseFailed(f"{hook} did not answer within {limit:.0f} seconds", bad_child=True) from None
        if line is None:
            raise CaseFailed(f"the attempt's process ended during {hook}", bad_child=True)
        return self._parse(line, hook, allowed)

    def _parse(self, line, hook, allowed):
        t = self.types
        if not line.endswith(b"\n"):
            raise CaseFailed(f"{hook} replied with more than {MAX_REPLY // 1024} KB", bad_child=True)
        try:
            reply = json.loads(line)
        except (ValueError, RecursionError):
            raise CaseFailed(f"{hook} replied with something that is not JSON", bad_child=True) from None
        if not isinstance(reply, dict) or reply.get("n") != self.calls:
            raise CaseFailed(f"{hook} replied out of order", bad_child=True)
        if "error" in reply:
            name = reply["error"]
            shown = name if isinstance(name, str) and name in KNOWN_ERRORS else "an exception of the attempt's own"
            raise CaseFailed(f"{hook} raised {shown}")
        result = reply.get("result")
        if not isinstance(result, dict) or result.get("t") not in allowed:
            raise CaseFailed(f"{hook} returned the wrong kind of result")
        if result["t"] == "accept":
            return t.Accept()
        if result["t"] == "reject":
            code = result.get("code")
            if not isinstance(code, str) or len(code) > MAX_NAME:
                raise CaseFailed(f"{hook} returned a Reject without a proper code")
            return t.Reject(code)
        items = result.get("items")
        if not isinstance(items, list) or len(items) > MAX_DIRECTIVES:
            raise CaseFailed(f"{hook} returned a bad list of directives")
        return [self._directive(item, hook) for item in items]

    def _directive(self, item, hook):
        t = self.types
        if not isinstance(item, dict):
            raise CaseFailed(f"{hook} returned a bad directive")
        if item.get("t") == "emit":
            event = item.get("event")
            if not isinstance(event, str) or not 0 < len(event) <= MAX_NAME:
                raise CaseFailed(f"{hook} emitted an event without a proper name")
            return t.Emit(event)
        fields = ("from_account", "from_address", "to_account", "to_address", "amount", "kind")
        if item.get("t") != "transfer" or not all(isinstance(item.get(f), str) and len(item[f]) <= MAX_NAME
                                                  for f in fields):
            raise CaseFailed(f"{hook} returned a bad directive")
        try:
            if not _AMOUNT.fullmatch(item["amount"]):
                raise InvalidOperation
            amount = Decimal(item["amount"])
        except InvalidOperation:
            raise CaseFailed(f"{hook} returned a transfer amount that is not a number") from None
        return t.Transfer(item["from_account"], item["from_address"], item["to_account"], item["to_address"],
                          amount, item["kind"])

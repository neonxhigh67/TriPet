"""Run one short CLI request in a private Windows job."""

import os
import shutil
import subprocess
import threading
from concurrent.futures import CancelledError
from contextlib import suppress
from contextvars import ContextVar
from pathlib import Path

import pywintypes
import win32job

LOCAL = Path(os.environ["LOCALAPPDATA"])


_request = ContextVar("tripet_cli_request", default=None)


class CliExitError(ChildProcessError):
    """Non-zero CLI exit with bounded output kept strictly inside the worker."""

    def __init__(self, returncode, output=b""):
        super().__init__(returncode)
        self.output = (output or b"")[:8192]


class CliRequest:
    """Cancellation covers exactly the child jobs of one queued provider request."""

    def __init__(self, fn):
        self.fn = fn
        self.cancelled = False
        self.phase = "launch"
        self._lock = threading.Lock()
        self._stop = None

    def __call__(self):
        token = _request.set(self)
        try:
            self.check()
            return self.fn()
        finally:
            _request.reset(token)

    def check(self):
        if self.cancelled:
            raise CancelledError()

    def attach(self, stop):
        with self._lock:
            self._stop = stop
            if self.cancelled and stop:
                stop()

    def cancel(self):
        with self._lock:
            self.cancelled = True
            if self._stop:
                self._stop()


def cli_phase(phase):
    request = _request.get()
    if request is not None:
        request.check()
        request.phase = phase


def resolve(tool):
    if tool == "agy":
        candidates = [LOCAL / "agy/bin/agy.exe", Path.home() / ".agy/bin/agy.exe"]
    elif tool == "codex":
        wrapper = shutil.which("codex.cmd")
        base = Path(wrapper).parent if wrapper else Path(os.environ["APPDATA"]) / "npm"
        package = base / "node_modules/@openai/codex"
        native = "vendor/x86_64-pc-windows-msvc/bin/codex.exe"
        candidates = [package / "node_modules/@openai/codex-win32-x64" / native, package / native]
    else:
        raise ValueError(tool)
    for path in candidates:
        if path.is_file():
            return [str(path)]
    exe = shutil.which(tool + ".exe")
    if exe and Path(exe).parent.resolve() != Path.cwd().resolve():
        return [exe]
    if tool == "codex":
        script = package / "bin/codex.js"
        node = shutil.which("node.exe")
        if node and script.is_file():
            return [node, str(script)]
        if wrapper:
            return [os.environ["COMSPEC"], "/d", "/c", wrapper]
    raise FileNotFoundError(tool)


def run(argv, exchange=None, timeout=20, *, env_overrides=None, cwd=None, single_process=False):
    request = _request.get()
    if request:
        request.check()
    job = win32job.CreateJobObject(None, "")
    info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
    info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if single_process:
        # Only for native, read-only commands that do not need helper processes.
        # The job belongs exclusively to this request, never to the user's CLI.
        limits = info["BasicLimitInformation"]
        limits["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_ACTIVE_PROCESS
        limits["ActiveProcessLimit"] = 1
    win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    expired = threading.Event()
    terminated = threading.Event()
    lock = threading.Lock()

    def terminate_tree(exit_code=1):
        with lock:
            if terminated.is_set():
                return
            terminated.set()
            with suppress(pywintypes.error, OSError):
                win32job.TerminateJobObject(job, exit_code)

    def stop():
        expired.set()
        terminate_tree(1)

    timer = threading.Timer(timeout, stop)
    proc = None
    try:
        env = os.environ.copy()
        env.pop("DEEPSEEK_API_KEY", None)
        if env_overrides:
            env.update(env_overrides)
        proc = subprocess.Popen(
            argv,
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL if exchange else subprocess.PIPE,
            cwd=cwd or Path.home(),
            env=env,
        )
        try:
            win32job.AssignProcessToJobObject(job, int(proc._handle))
        except pywintypes.error:
            if proc.poll() is None:
                proc.kill()
                raise
        if request:
            request.attach(terminate_tree)
            request.check()
        timer.start()
        if exchange:
            return exchange(proc)
        out, err = proc.communicate()
        if proc.returncode:
            combined = (out or b"") + (b"\n" if out and err else b"") + (err or b"")
            raise CliExitError(proc.returncode, combined)
        return out
    finally:
        if request:
            request.attach(None)
        timer.cancel()
        if timer.ident is not None:
            timer.join()
        if proc:
            with suppress(OSError):
                proc.stdin.close()
            try:
                proc.wait(timeout=0.7)
            except subprocess.TimeoutExpired:
                terminate_tree(1)
                if proc.poll() is None:
                    with suppress(OSError):
                        proc.kill()
                with suppress(OSError, subprocess.TimeoutExpired):
                    proc.wait(timeout=2.0)
            with suppress(OSError):
                proc.stdout.close()
            if proc.stderr is not None:
                with suppress(OSError):
                    proc.stderr.close()
        # Reap any lingering grandchildren (e.g. CLI-spawned helpers) before closing the job.
        terminate_tree(0)
        with suppress(pywintypes.error, OSError):
            job.Close()
        if request:
            request.check()
        if expired.is_set():
            raise TimeoutError("查询超时")

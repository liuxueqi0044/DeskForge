"""A private JSON-lines child, no listening socket. WPF fixtures belong to this session only."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from queue import Empty, Queue
from threading import Lock, Thread

from .runtime import Halt

ROOT = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
BIN = ROOT / "bin"


def _process(name, args):
    path = BIN / name
    if not path.is_file():
        raise Halt("NOT_BUILT", str(path))
    return subprocess.Popen(
        [str(path), *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )


def _consume(stream, q):
    try:
        for line in stream:
            q.put(line)
    finally:
        q.put(None)


def _reader(p):
    q = Queue()
    Thread(target=_consume, args=(p.stdout, q), daemon=True).start()
    return q


def _close(proc):
    if proc.poll() is None:
        try:
            proc.stdin.close()
            proc.wait(timeout=0.65)
        except (OSError, subprocess.TimeoutExpired):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=3)
    proc.stdout.close()
    if not proc.stdin.closed:
        proc.stdin.close()


class Native:
    def __init__(self, allow=(), timeout=6, *, emergency=False):
        args = ["--emergency-stop"] if emergency else []
        args.extend(v for pid in allow for v in ("--allow-pid", str(pid)))
        self.p = _process("deskforge-native.exe", args)
        self.replies = _reader(self.p)
        self.lock, self.timeout = Lock(), timeout
        if emergency:
            try:
                self.call("ping")
            except BaseException:
                self.close()
                raise

    def call(self, op, **params):
        with self.lock:
            if self.p.poll() is not None:
                raise Halt("DISCONNECTED")
            request = json.dumps(dict(op=op, **params), ensure_ascii=False).encode() + b"\n"
            try:
                self.p.stdin.write(request)
                self.p.stdin.flush()
                line = self.replies.get(timeout=self.timeout)
                if line is None:
                    raise Halt("DISCONNECTED")
                answer = json.loads(line)
            except (Empty, OSError, ValueError) as exc:
                # Never consume a late answer as the next operation's reply.
                self.close()
                raise Halt("NATIVE_TIMEOUT" if isinstance(exc, Empty) else "DISCONNECTED") from exc
            if not answer.get("ok"):
                raise Halt(answer.get("error", "NATIVE_ERROR"), answer.get("detail", ""))
            return answer

    def close(self):
        _close(self.p)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Lab:
    """Each run owns two distinct local processes, never matches by window title."""

    def __init__(self, quiet=False):
        self.quiet, self.procs, self.windows, self.native = quiet, [], {}, None

    def __enter__(self):
        try:
            for role in ("chat", "orders"):
                p = _process("DeskForgeLab.exe", [role] + (["--quiet"] if self.quiet else []))
                self.procs.append(p)
                try:
                    hwnd = int(_reader(p).get(timeout=10) or 0)
                except (Empty, ValueError) as exc:
                    raise Halt("LAB_START_FAILED", role) from exc
                if not hwnd:
                    raise Halt("LAB_START_FAILED", role)
                self.windows[role] = {"pid": p.pid, "hwnd": hwnd}
            self.native = Native([p.pid for p in self.procs], emergency=not self.quiet)
            self.native.call("ping")
            return self
        except BaseException:
            self.__exit__()
            raise

    def alive(self):
        return all(p.poll() is None for p in self.procs)

    def __exit__(self, *args):
        if self.native:
            self.native.close()
        for proc in self.procs:
            _close(proc)

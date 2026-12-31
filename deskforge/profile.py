"""Minimal AppSpec for user-selected Windows applications. No raw input or invoke tool."""

from __future__ import annotations

import ctypes as ct
import json
import os
from ctypes import wintypes as wt
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from time import monotonic, monotonic_ns

from .runtime import Halt, digest
from .skills import extract


def exe_path(pid):
    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wt.DWORD, wt.BOOL, wt.DWORD)
    kernel.OpenProcess.restype = wt.HANDLE
    kernel.CloseHandle.argtypes = (wt.HANDLE,)
    kernel.QueryFullProcessImageNameW.argtypes = (wt.HANDLE, wt.DWORD, wt.LPWSTR, ct.POINTER(wt.DWORD))
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        raise Halt("DENIED", "无法读取指定应用的进程路径")
    try:
        buf = ct.create_unicode_buffer(32768)
        size = wt.DWORD(len(buf))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buf, ct.byref(size)):
            raise Halt("TARGET_CHANGED")
        return os.path.normcase(buf.value)
    finally:
        kernel.CloseHandle(handle)


def windows(pid):
    """Only return windows of the explicitly requested process."""
    user = ct.WinDLL("user32")
    callback = ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (wt.HWND, ct.POINTER(wt.DWORD))
    user.IsWindowVisible.argtypes = (wt.HWND,)
    user.GetWindowTextW.argtypes = (wt.HWND, wt.LPWSTR, ct.c_int)
    result = []

    @callback
    def add(hwnd, _):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(hwnd, ct.byref(owner))
        if owner.value == pid and user.IsWindowVisible(hwnd):
            title = ct.create_unicode_buffer(512)
            user.GetWindowTextW(hwnd, title, len(title))
            result.append({"hwnd": hwnd, "title": title.value})
        return True

    user.EnumWindows(add, 0)
    return result


def check_spec(spec):
    if not isinstance(spec, dict):
        raise Halt("INVALID_SPEC")
    fields = spec.get("fields")
    if (
        spec.get("revision") != 1
        or not isinstance(fields, dict)
        or not 1 <= len(fields) <= 32
        or not all(
            isinstance(x, str) and x.strip()
            for x in [*fields, *fields.values(), spec.get("title"), spec.get("exe")]
        )
        or len(set(fields.values())) != len(fields)
    ):
        raise Halt("INVALID_SPEC")
    target = spec.get("draft")
    if target is not None and (
        not isinstance(target, str) or not target.strip() or target in fields.values()
    ):
        raise Halt("INVALID_SPEC")
    return spec


def new_spec(native, target, mappings, draft=None):
    fields = {}
    for item in mappings:
        name, sep, key = item.partition("=")
        if not sep or name in fields:
            raise Halt("INVALID_SPEC", "字段应为 业务名=AutomationId")
        fields[name] = key
    snap = native.call("read", **target, ids=[*fields.values()] + ([draft] if draft else []))
    spec = check_spec(
        {
            "revision": 1,
            "exe": exe_path(target["pid"]),
            "title": snap["title"],
            "fields": fields,
            "draft": draft,
        }
    )
    select(snap, spec)
    return spec


def select(snap, spec):
    if snap["title"] != spec["title"]:
        raise Halt("TARGET_CHANGED", "窗口标题变化")
    ids = list(spec["fields"].values())
    if spec.get("draft"):
        ids.append(spec["draft"])
    values = extract(snap, ids)
    if (
        spec.get("draft")
        and next(n for n in snap["nodes"] if n.get("id") == spec["draft"])["role"] != "Edit"
    ):
        raise Halt("WRONG_ACTION", "草稿目标必须是 Edit")
    return values


@dataclass
class Bound:
    target: dict
    spec: dict


def bindings(items):
    result = {}
    for name, pid, hwnd, path in items:
        if name in result or not name.isidentifier():
            raise Halt("INVALID_BINDING", name)
        target = {"pid": int(pid), "hwnd": int(hwnd, 0)}
        spec = check_spec(json.loads(Path(path).read_text(encoding="utf-8-sig")))
        if exe_path(target["pid"]) != spec["exe"]:
            raise Halt("TARGET_CHANGED", "应用路径不匹配")
        result[name] = Bound(target, spec)
    return result


class Workspace:
    """One local owner for reads, short-lived observations, and draft-only writes."""

    def __init__(self, native, apps, allow=()):
        self.native, self.apps, self.allow = native, apps, set(allow)
        self.lock = Lock()
        self.last = {}
        for name in self.allow:
            if name not in apps or not apps[name].spec.get("draft"):
                raise Halt("DENIED", name)

    def _read(self, name):
        if name not in self.apps:
            raise Halt("DENIED", name)
        app = self.apps[name]
        if exe_path(app.target["pid"]) != app.spec["exe"]:
            raise Halt("TARGET_CHANGED")
        ids = list(app.spec["fields"].values())
        if app.spec.get("draft"):
            ids.append(app.spec["draft"])
        values = select(self.native.call("read", **app.target, ids=ids), app.spec)
        fields = {k: values[v] for k, v in app.spec["fields"].items()}
        return {"fields": fields, "empty_draft": values.get(app.spec.get("draft")) == ""}, values

    def _observe(self, name, compare):
        snap, values = self._read(name)
        previous = self.last.get(name)
        signature = digest(values)
        # A fresh observation supersedes the old ticket, even if the content changed back.
        version = digest(name, signature, monotonic_ns())
        self.last[name] = (version, monotonic(), signature)
        if compare:
            snap["changed"] = previous is None or previous[2] != signature
        return dict(version=version, **snap)

    def observe(self, name):
        with self.lock:
            return self._observe(name, False)

    def wait(self, name, timeout_ms):
        if name not in self.apps or not 50 <= timeout_ms <= 2000:
            raise Halt("INVALID_WAIT")
        with self.lock:
            self.native.call("wait_change", **self.apps[name].target, timeout_ms=timeout_ms)
            return self._observe(name, True)

    def draft(self, name, text, versions):
        with self.lock:
            if name not in self.allow or not text.strip() or len(text) > 4000 or "\0" in text:
                raise Halt("DENIED")
            if name not in versions or set(versions) != set(self.apps):
                raise Halt("MISSING_FACT", "需提交所有绑定窗口的最新版本")
            for source in [n for n in versions if n != name] + [name]:
                version, ts, signature = self.last.get(source, (None, 0, None))
                if version != versions[source] or monotonic() - ts > 30:
                    raise Halt("STALE", source)
                _, before = self._read(source)
                if digest(before) != signature:
                    self.last.pop(source, None)
                    raise Halt("STALE", source)
            app = self.apps[name]
            dest = app.spec["draft"]
            if before[dest]:
                raise Halt("USER_TAKEOVER")
            if any(not value.strip() for key, value in before.items() if key != dest):
                raise Halt("MISSING_FACT")
            observations, self.last = self.last, {}
            if any(monotonic() - v[1] > 30 for v in observations.values()):
                raise Halt("STALE")
            try:
                self.native.call("set_value", **app.target, id=dest, expect=before, value=text)
            except Halt as exc:
                if exc.code in ("STALE", "DENIED", "AMBIGUOUS", "UNAVAILABLE", "NOT_FOUND", "PAUSED"):
                    raise
                return {"state": "OUTCOME_UNKNOWN"}
            try:
                _, after = self._read(name)
                if after == {**before, dest: text}:
                    for other in versions:
                        if other != name and digest(self._read(other)[1]) != observations[other][2]:
                            return {"state": "REVIEW_REQUIRED"}
                    return {"state": "DRAFT_VERIFIED"}
            except Halt:
                # A failed verification after SetValue is not evidence that it never ran.
                return {"state": "OUTCOME_UNKNOWN"}
            return {"state": "OUTCOME_UNKNOWN"}

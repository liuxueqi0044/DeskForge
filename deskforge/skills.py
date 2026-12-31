"""Bounded UIA skills for the two isolated applications."""

from __future__ import annotations

import json
import re
from pathlib import Path
from time import monotonic

from .runtime import Halt, Journal, Plan, digest


def extract(snapshot, fields):
    if snapshot.get("truncated"):
        raise Halt("INCOMPLETE_VIEW")
    result = {}
    for key in fields:
        nodes = [n for n in snapshot["nodes"] if n.get("id") == key]
        if len(nodes) != 1:
            raise Halt("AMBIGUOUS" if nodes else "NOT_FOUND", key)
        if nodes[0].get("value") is None or not nodes[0]["enabled"]:
            raise Halt("UNAVAILABLE", key)
        result[key] = nodes[0]["value"]
    return result


class Window:
    def __init__(self, lab, app, spec):
        self.native, self.target = lab.native, lab.windows[app]
        self.spec = spec[app]

    def read(self):
        snapshot = self.native.call("read", **self.target, ids=self.spec["fields"])
        if snapshot["title"] != self.spec["title"]:
            raise Halt("TARGET_CHANGED")
        return extract(snapshot, self.spec["fields"])

    def act(self, key, before, value=None):
        fields = self.spec["actions"].get(key)
        if not fields or not all(x in before for x in fields):
            raise Halt("DENIED", key)
        expect = {x: before[x] for x in fields}
        if (key in self.spec["fields"]) != (value is not None):
            raise Halt("WRONG_ACTION", key)
        operation = "invoke" if value is None else "set_value"
        extra = {} if value is None else {"value": value}
        return self.native.call(operation, **self.target, id=key, expect=expect, **extra)

    def wait(self, condition, timeout=4):
        end = monotonic() + timeout
        while True:
            row = self.read()
            if condition(row):
                return row
            if monotonic() >= end:
                raise Halt("WAIT_TIMEOUT")
            self.native.call("wait_change", **self.target, timeout_ms=150)


def parse_request(text):
    """Small local demo rule. Unrecognized requests go back to the decision owner."""
    ids = re.findall(r"订单\s*([A-Z0-9-]+)", text)
    if len(ids) != 1 or not re.fullmatch(
        r"(?:改一下，)?请查订单\s*[A-Z0-9-]+\s*的物流[。？]?(?:，能否改址[？?]?)?", text
    ):
        raise Halt("DECISION_NEEDED", "演练仅解析一笔订单的物流或改址询问")
    return ids[0], "改址" in text


class Session:
    """A task has one decision owner and one set of immutable driver bindings."""

    def __init__(self, lab, journal: Journal, *, emit=print, ttl=30):
        spec = json.loads(Path(__file__).with_name("lab.json").read_text(encoding="utf-8"))
        self.chat, self.orders = (Window(lab, name, spec) for name in ("chat", "orders"))
        self.journal, self.emit, self.ttl = journal, emit, ttl
        self.clock = monotonic
        self.plan = Plan()
        self.plan.require("lookup", "order", "customer", "account")
        self.plan.require("reply", "lookup", "message")
        self.last_draft = ""
        self.last_key = None
        self.lookup_at = 0
        self.changes = 0
        self.issued = 0
        self.ignored = 0
        self.stop_requested = lambda: False

    def check(self):
        if self.plan.paused or self.stop_requested():
            self.plan.pause()
            raise Halt("PAUSED")

    def observe(self):
        self.check()
        s = self.chat.read()
        if s["account"] != "shop-demo" or s["customer"] != "C017":
            self.plan.pause()
            raise Halt("IDENTITY_CHANGED")
        if s["draft"] != self.last_draft:
            self.plan.pause()
            raise Halt("USER_TAKEOVER", "草稿已被手动修改")
        p = self.plan
        for name in ("account", "customer", "message"):
            p.observe(name, s[name])
        order, address = parse_request(s["message"])
        if self.last_key != order:
            if self.last_key:
                self.changes += 1
                self.emit(f"客户更正 {self.last_key} → {order}，撤销旧回复。")
            self.last_key = order
        p.observe("order", order)
        if address:
            p.require("address", "lookup")
            p.require("reply", "lookup", "message", "address")
        else:
            p.require("reply", "lookup", "message")
            p.drop("address")
        return s

    def show(self, text):
        # Status is advisory, never treated as proof of a successful business action.
        s = self.chat.read()
        if s["account"] != "shop-demo" or s["customer"] != "C017":
            raise Halt("IDENTITY_CHANGED")
        if s["status"] != text:
            self.chat.act("status", s, text)

    def lookup(self, s, during=None):
        p = self.plan
        order = p.values["order"]
        ticket = p.begin("lookup")
        row = self.orders.read()
        if row["account"] != s["account"]:
            raise Halt("IDENTITY_CHANGED")
        self.emit(f"查询订单 {order}。")
        self.show(f"正在查询订单 {order} …")
        self.check()
        self.orders.act("query", row, order)
        row["query"] = order
        self.check()
        self.orders.act("lookup", row)
        self.issued += 1
        if during:
            during(self)

        def ready(r):
            self.check()
            if r["account"] != s["account"] or r["query"] != order:
                raise Halt("TARGET_CHANGED")
            if r["count"] not in (row["count"], str(int(row["count"]) + 1)):
                raise Halt("USER_TAKEOVER")
            return r["count"] != row["count"] and r["result"] != "查询中"

        result = self.orders.wait(ready)["result"]
        # Re-read after the asynchronous operation, including when there was no notification.
        self.observe()
        if p.begin("lookup") != ticket:
            self.ignored += 1
            self.emit(f"忽略迟到的订单 {order} 结果。")
            return
        fields = result.split("|")
        if len(fields) != 4 or fields[:2] != [order, s["customer"]] or not all(fields):
            raise Halt("ORDER_MISMATCH", "找不到订单或归属不符")
        if p.finish(ticket, tuple(fields)):
            self.lookup_at = self.clock()

    def prepare(self, during=None):
        for attempt in range(4):
            s = self.observe()
            p = self.plan
            if "lookup" not in p.values or self.clock() - self.lookup_at >= self.ttl:
                self.lookup(s, during if attempt == 0 else None)
                if "lookup" not in p.values:
                    continue
                s = self.observe()
                if "lookup" not in p.values:
                    continue
            order, _, shipping, policy = p.values["lookup"]
            reply = f"您好，订单 {order} {shipping}。"
            if "address" in p.graph:
                if "address" not in p.values:
                    p.finish(p.begin("address"), policy)
                reply += f"该订单{p.values['address']}。"
            ticket = p.begin("reply")
            if reply != self.last_draft:
                self.check()
                self.chat.act("draft", s, reply)
                self.last_draft = reply
            current = self.observe()
            if current["message"] != s["message"] or not p.finish(ticket, reply):
                continue
            self.show("草稿已就绪，等待本地确认")
            return self.report()
        raise Halt("REPLAN_LIMIT")

    def report(self):
        return {
            "order": self.last_key,
            "draft": self.plan.values.get("reply"),
            "queries": self.issued,
            "stale_results": self.ignored,
            "corrections": self.changes,
            "address": "address" in self.plan.graph,
        }

    def submit(self, *, timeout=2):
        """Only the private lab button can be invoked. This cannot send to a real service."""
        s = self.observe()
        p = self.plan
        if not s["draft"] or p.values.get("reply") != s["draft"]:
            raise Halt("STALE", "必须根据最新消息重新准备草稿")
        intent = digest(*(s[k] for k in ("account", "customer", "message", "draft")))
        previous = self.journal.get(intent)
        approved = re.fullmatch(r"[0-9a-f]{32}", s["approval"]) is not None
        if previous:
            token, state = previous
            if state == "OUTCOME_UNKNOWN":
                if s["receipt"] == token and self.journal.confirm(intent, token):
                    state = "CONFIRMED_SUCCESS"
                return {"state": state, "replayed": False, "existing": True}
            if s["receipt"] == token and (not approved or token == s["approval"]):
                return {"state": state, "replayed": False, "existing": True}
        if self.clock() - self.lookup_at >= self.ttl:
            raise Halt("STALE", "订单结果过期")
        if not approved:
            raise Halt("APPROVAL_REQUIRED")
        self.check()
        if not self.journal.reserve(intent, s["approval"], approved_again=bool(previous)):
            raise Halt("DUPLICATE_OR_UNKNOWN")
        try:
            self.check()
            self.chat.act("send", s)
            seen = self.chat.wait(lambda row: row["receipt"] == s["approval"], timeout=timeout)
            if (
                seen["account"] == s["account"]
                and seen["customer"] == s["customer"]
                and self.journal.confirm(intent, seen["receipt"])
            ):
                return {"state": "CONFIRMED_SUCCESS", "existing": False}
        except Halt:
            # Never repeat an action after the commit boundary, even after a timeout.
            pass
        return {"state": "OUTCOME_UNKNOWN", "existing": False}

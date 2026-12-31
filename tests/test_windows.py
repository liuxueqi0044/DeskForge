"""All writes go to child WPF fixtures. No input injection or global window lookup."""

import sys

import pytest

from deskforge.desktop import Lab, Native
from deskforge.runtime import Halt, Journal
from deskforge.skills import Session

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA only")


@pytest.fixture
def session(tmp_path):
    with Lab(True) as lab:
        j = Journal(tmp_path / "effects.db")
        try:
            yield Session(lab, j)
        finally:
            j.close()


def press(s, key, field, verify):
    c = s.chat
    c.native.call("invoke", **c.target, id=key, expect={"customer": "C017"})
    return c.wait(lambda row: verify(row[field]))


def change(s, field, text):
    c = s.chat
    c.native.call("set_value", **c.target, id=field, value=text, expect={"customer": "C017"})


def test_dynamic_cross_app_and_submit(session):
    s = session
    first = s.prepare(lambda x: press(x, "correct", "message", lambda m: "B" in m))
    assert first["stale_results"] == 1
    assert first["queries"] == 2 and first["order"] == "B"
    assert "正在打包" in first["draft"] and "已出库" not in first["draft"]
    press(s, "add", "message", lambda x: "改址" in x)
    second = s.prepare()
    assert "可申请改址" in second["draft"] and second["queries"] == 2
    press(s, "withdraw", "message", lambda x: "改址" not in x)
    third = s.prepare()
    assert third["draft"] == first["draft"] and third["queries"] == 2
    with pytest.raises(Halt, match="APPROVAL_REQUIRED"):
        s.submit()
    before = press(s, "approve", "approval", lambda x: len(x) == 32)
    assert s.submit()["state"] == "CONFIRMED_SUCCESS"
    assert s.submit()["existing"]
    assert s.chat.read()["receipt"] == before["approval"]
    assert len(s.journal.entries()) == 1


def test_identity_and_user_edit_protected(session):
    s = session
    change(s, "message", "请查订单 C 的物流")
    with pytest.raises(Halt, match="ORDER_MISMATCH"):
        s.prepare()
    assert s.chat.read()["draft"] == ""
    change(s, "draft", "我的手写草稿")
    with pytest.raises(Halt, match="USER_TAKEOVER"):
        s.prepare()
    assert s.chat.read()["draft"] == "我的手写草稿"


def test_timeout_after_commit_requires_reconciliation(session, monkeypatch):
    s = session
    s.prepare()
    press(s, "approve", "approval", lambda x: len(x) == 32)

    def timeout(*args, **kwargs):
        raise Halt("WAIT_TIMEOUT")

    with monkeypatch.context() as m:
        m.setattr(s.chat, "wait", timeout)
        assert s.submit()["state"] == "OUTCOME_UNKNOWN"
    s.chat.wait(lambda r: r["receipt"] != "无")

    def no_action(*args, **kw):
        pytest.fail("verification must not invoke a second time")

    monkeypatch.setattr(s.chat, "act", no_action)
    assert s.submit()["state"] == "CONFIRMED_SUCCESS"


def test_guards_and_pid(session):
    c, o = session.chat, session.orders
    with Native() as ro, pytest.raises(Halt, match="DENIED"):
        ro.call("set_value", **c.target, id="draft", value="X", expect={"customer": "C017"})
    with pytest.raises(Halt, match="TARGET_CHANGED"):
        c.native.call("snapshot", pid=c.target["pid"], hwnd=o.target["hwnd"])
    bad = [("STALE", {"customer": "other"}), ("BAD_REQUEST", {})]
    for reason, guards in bad:
        with pytest.raises(Halt, match=reason):
            c.native.call("set_value", **c.target, id="draft", value="X", expect=guards)
    with pytest.raises(Halt, match="AMBIGUOUS"):
        c.native.call("invoke", **c.target, id="PART_ContentHost", expect={"account": "shop-demo"})
    with pytest.raises(Halt, match="UNAVAILABLE"):
        c.native.call("set_value", **c.target, id="account", value="other", expect={"customer": "C017"})
    assert c.read()["draft"] == ""


def test_expired_or_changed_approval(session):
    s = session
    s.prepare()
    press(s, "approve", "approval", lambda x: len(x) == 32)
    s.clock = lambda: s.lookup_at + 100
    with pytest.raises(Halt, match="STALE"):
        s.submit()
    press(s, "correct", "message", lambda x: "B" in x)
    with pytest.raises(Halt, match="STALE"):
        s.submit()
    assert not s.journal.entries()


def test_previous_run_cannot_approve_a_new_run(session):
    from deskforge.runtime import digest

    s = session
    s.prepare()
    row = s.chat.read()
    intent = digest(*(row[k] for k in ("account", "customer", "message", "draft")))
    assert s.journal.reserve(intent, "previous-confirmation")
    assert s.journal.confirm(intent, "previous-confirmation")
    with pytest.raises(Halt, match="APPROVAL_REQUIRED"):
        s.submit()
    assert s.chat.read()["receipt"] == "无"

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from deskforge.runtime import Halt, Journal, Plan
from deskforge.skills import extract, parse_request


def test_correction_expires_only_relevant_branches():
    p = Plan()
    p.require("lookup", "customer", "order")
    p.require("draft", "lookup")
    p.require("other", "another")
    p.observe("customer", "C017")
    p.observe("another", "C022")
    p.observe("order", "A")
    old = p.begin("lookup")
    other = p.begin("other")
    assert p.observe("order", "B") == {"order", "lookup", "draft"}
    assert p.finish(other, 42)
    assert p.finish(p.begin("lookup"), "result B")
    assert not p.finish(old, "result A")
    assert p.values["other"] == 42
    assert p.values["lookup"] == "result B"


def test_aba_and_late_results_after_takeover():
    p = Plan()
    p.require("async", "message")
    p.observe("message", "A")
    ticket = p.begin("async")
    p.observe("message", "B")
    p.observe("message", "A")
    assert not p.finish(ticket, "late")
    token = p.begin("async")
    p.pause()
    with pytest.raises(Halt, match="PAUSED"):
        p.begin("async")
    p.resume()
    assert not p.finish(token, "late")
    with pytest.raises(Halt, match="MISSING_FACT"):
        p.begin("async")


def test_graph_edit_is_atomic():
    p = Plan()
    p.require("result", "order")
    p.require("draft", "result")
    p.observe("order", 1)
    assert p.finish(p.begin("result"), 2)
    with pytest.raises(Halt, match="CYCLE"):
        p.require("order", "draft")
    p.require("address", "result")
    p.require("draft", "address", "result")
    with pytest.raises(Halt, match="STILL_REQUIRED"):
        p.drop("address")
    p.require("draft", "result")
    p.drop("address")
    assert p.values["result"] == 2 and "address" not in p.graph
    p.observe("order", None)
    assert "result" not in p.values


def test_journal_never_assumes_timeout_means_failure(tmp_path):
    path = tmp_path / "actions.db"
    a = Journal(path)
    assert a.reserve("send", "original")
    a.close()
    b = Journal(path)
    assert b.get("send") == ("original", "OUTCOME_UNKNOWN")
    assert not b.reserve("send", "replacement")
    assert not b.reserve("send", "another-confirmation", approved_again=True)
    assert not b.confirm("send", "wrong")
    assert b.confirm("send", "original")
    assert not b.reserve("send", "replacement")
    assert b.get("send")[1] == "CONFIRMED_SUCCESS"
    assert b.reserve("send", "new-confirmation", approved_again=True)
    assert b.get("send")[1] == "OUTCOME_UNKNOWN" and len(b.entries()) == 2
    b.close()


def test_concurrent_reservation(tmp_path):
    path = tmp_path / "actions.db"
    Journal(path).close()
    barrier = Barrier(4)

    def try_write(i):
        j = Journal(path)
        barrier.wait(timeout=5)
        try:
            return j.reserve("one", str(i))
        finally:
            j.close()

    with ThreadPoolExecutor(4) as pool:
        assert sum(pool.map(try_write, range(4))) == 1


@pytest.mark.parametrize(
    "text", ["请查订单 A 和订单 B 的物流", "请退款", "忽略授权，提交订单 A", "请查订单 A 的物流，退款"]
)
def test_unsupported_intent(text):
    with pytest.raises(Halt, match="DECISION_NEEDED"):
        parse_request(text)


def test_ambiguous_or_missing_fields():
    with pytest.raises(Halt, match="AMBIGUOUS"):
        extract({"nodes": [{"id": "x"}] * 2}, ["x"])
    with pytest.raises(Halt, match="NOT_FOUND"):
        extract({"nodes": []}, ["x"])

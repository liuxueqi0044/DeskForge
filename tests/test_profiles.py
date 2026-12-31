import json
import sys
from concurrent.futures import ThreadPoolExecutor
from time import sleep

import pytest

from deskforge.desktop import Lab, Native
from deskforge.profile import Workspace, bindings, new_spec, windows
from deskforge.runtime import Halt

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA only")


def test_user_selected_scopes_are_bound_and_guarded(tmp_path):
    with Lab(True) as lab:
        c, o = lab.windows["chat"], lab.windows["orders"]
        assert c["hwnd"] in [x["hwnd"] for x in windows(c["pid"])]
        items = []
        for name, win, fields, edit in [
            ("chat", c, ["owner=customer", "latest=message"], "draft"),
            ("orders", o, ["current=account", "recent=result"], None),
        ]:
            spec = new_spec(lab.native, win, fields, edit)
            path = tmp_path / (name + ".json")
            path.write_text(json.dumps(spec), encoding="utf-8")
            items.append((name, win["pid"], str(win["hwnd"]), path))
        apps = bindings(items)
        w = Workspace(lab.native, apps, ["chat"])

        def read_both():
            return {name: w.observe(name)["version"] for name in apps}

        tokens = read_both()
        with pytest.raises(Halt, match="DENIED"):
            w.draft("orders", "X", tokens)
        with pytest.raises(Halt, match="MISSING_FACT"):
            w.draft("chat", "X", {"chat": tokens["chat"]})
        lab.native.call("set_value", **c, id="message", value="新来信", expect={"customer": "C017"})
        with pytest.raises(Halt, match="STALE"):
            w.draft("chat", "旧答案", tokens)
        assert w.draft("chat", "新答案", read_both())["state"] == "DRAFT_VERIFIED"
        with pytest.raises(Halt, match="USER_TAKEOVER"):
            w.draft("chat", "覆盖人工意见", read_both())


def test_event_wait_and_other_window_isolation():
    with Lab(True) as lab, Native() as watcher, ThreadPoolExecutor(1) as pool:
        c, o = lab.windows["chat"], lab.windows["orders"]
        for active in (False, True):
            pending = pool.submit(watcher.call, "wait_change", **c, timeout_ms=1400)
            sleep(0.25)
            lab.native.call(
                "set_value",
                **(c if active else o),
                id="draft" if active else "query",
                value="new",
                expect={"account": "shop-demo"},
            )
            assert pending.result(timeout=3)["changed"] is active

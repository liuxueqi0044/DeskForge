"""Run the actual interactive loop offscreen, in a single isolated workspace."""

import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

from deskforge import cli
from deskforge.desktop import Lab, Native
from deskforge.skills import Window


@pytest.mark.skipif(sys.platform != "win32", reason="Windows UIA only")
def test_operator_changes_question_and_confirms(tmp_path, monkeypatch):
    monkeypatch.setenv("DESKFORGE_STATE", str(tmp_path))
    with (
        Lab(True) as lab,
        Native([lab.windows["chat"]["pid"]]) as driver,
        ThreadPoolExecutor(1) as pool,
    ):
        monkeypatch.setattr(cli, "Lab", lambda quiet: nullcontext(lab))
        target = lab.windows["chat"]
        schema = {
            "chat": {
                "title": "DeskForge · 客户会话",
                "fields": ["status", "message", "draft", "receipt"],
            }
        }
        chat = Window(lab, "chat", schema)
        chat.native = driver

        def press(button):
            driver.call("invoke", **target, id=button, expect={"account": "shop-demo"})

        job = pool.submit(cli.demo, SimpleNamespace(quiet=True, once=False))
        try:
            chat.wait(lambda row: "已出库" in row["draft"], timeout=10)
            press("correct")
            chat.wait(lambda row: "正在打包" in row["draft"], timeout=10)
            press("add")
            chat.wait(lambda row: "可申请改址" in row["draft"], timeout=10)
            press("approve")
            chat.wait(
                lambda row: "已在本机核对" in row["status"] and row["receipt"] != "无", timeout=10
            )
        finally:
            if lab.procs[0].poll() is None:
                press("stop")
            job.result(timeout=10)

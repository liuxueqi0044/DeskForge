"""Black-box MCP stdio calls, including the packaged program when configured."""

import asyncio
import json
import os
import sys

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from deskforge.desktop import ROOT, Lab
from deskforge.profile import new_spec

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


def run_server(tmp_path, args, checks):
    exe = os.getenv("DESKFORGE_EXE")
    params = StdioServerParameters(
        command=exe or sys.executable,
        args=([] if exe else ["-m", "deskforge"]) + ["serve", *args],
        env={
            **os.environ,
            "DESKFORGE_STATE": str(tmp_path),
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        cwd=str(ROOT),
    )

    async def run():
        async with stdio_client(params) as (read, write), ClientSession(read, write) as s:
            await s.initialize()
            await checks(s)

    asyncio.run(asyncio.wait_for(run(), timeout=45))


def test_mcp_local_lab(tmp_path):
    async def check(s):
        assert {t.name for t in (await s.list_tools()).tools} == {
            "observe_lab",
            "prepare_reply",
            "submit_simulation",
        }
        res = await s.call_tool("prepare_reply", {"correct_during_query": True})
        assert not res.isError, res.content
        assert res.structuredContent["stale_results"] == 1 and res.structuredContent["order"] == "B"
        denied = await s.call_tool("submit_simulation", {})
        assert denied.isError and "APPROVAL_REQUIRED" in denied.content[0].text

    run_server(tmp_path, ["--lab", "--quiet"], check)


def test_bound_mcp_and_default_read_only(tmp_path):
    with Lab(True) as lab:
        c = lab.windows["chat"]
        spec = new_spec(lab.native, c, ["client=customer", "question=message"], "draft")
        file = tmp_path / "deskforge.json"
        file.write_text(json.dumps(spec), encoding="utf-8")
        bound = ["--bind", "chat", str(c["pid"]), str(c["hwnd"]), str(file)]

        async def read_only(s):
            assert {t.name for t in (await s.list_tools()).tools} == {
                "observe",
                "list_apps",
                "wait_for_change",
            }
            result = await s.call_tool("observe", {"app": "chat"})
            assert result.structuredContent["fields"]["client"] == "C017"

        run_server(tmp_path, bound, read_only)

        async def prepare(s):
            obs = await s.call_tool("observe", {"app": "chat"})
            token = obs.structuredContent["version"]
            req = {"app": "chat", "text": "仅限测试草稿", "versions": {"chat": token}}
            res = await s.call_tool("prepare_draft", req)
            assert not res.isError, res.content
            assert res.structuredContent["state"] == "DRAFT_VERIFIED"
            assert (await s.call_tool("prepare_draft", req)).isError

        run_server(tmp_path, bound + ["--allow-draft", "chat"], prepare)

from __future__ import annotations

import subprocess
import sys

import anyio
import pytest
from mcp import Client

from retail_price_tracker_mcp.db import TrackerDB
from retail_price_tracker_mcp.service import TrackerService


def test_importing_server_creates_no_database(tmp_path):
    # Importing the module (inspectors, docs tools, test collection) must not
    # write a tracker.db wherever the process happens to be running.
    subprocess.run(
        [sys.executable, "-c", "import retail_price_tracker_mcp.server"],
        cwd=tmp_path,
        check=True,
    )
    assert not (tmp_path / "tracker.db").exists()


# In-process MCP round trips: they exercise the SDK's tool registration and
# error mapping, which unit tests on TrackerService cannot see.

EXPECTED_TOOLS = {
    "add_product",
    "list_products",
    "check_product",
    "check_all",
    "price_history",
    "remove_product",
    "resolve_product",
    "resolve_product_from_image",
}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server(monkeypatch, tmp_path):
    from retail_price_tracker_mcp import server as server_module

    monkeypatch.setattr(
        server_module, "_service", TrackerService(TrackerDB(tmp_path / "tracker.db"))
    )
    return server_module


@pytest.mark.anyio
async def test_server_registers_every_tool(server):
    async with Client(server.mcp, raise_exceptions=True) as client:
        tools = await client.list_tools()
    assert {tool.name for tool in tools.tools} == EXPECTED_TOOLS


@pytest.mark.anyio
async def test_server_returns_structured_tool_results(server):
    async with Client(server.mcp, raise_exceptions=True) as client:
        result = await client.call_tool("list_products", {})
    assert not result.is_error
    assert result.structured_content == {"products": []}


@pytest.mark.anyio
async def test_server_reports_expected_errors_to_the_model(server):
    # An unknown id is the caller's mistake, not a crash: the model must see
    # why the call failed so it can correct itself.
    async with Client(server.mcp) as client:
        result = await client.call_tool("check_product", {"product_id": 999})
    assert result.is_error
    text = result.content[0].text
    assert "Product not found: 999" in text


@pytest.mark.anyio
async def test_concurrent_first_calls_share_one_fresh_database(monkeypatch, tmp_path):
    # Sync tools run on worker threads, so the first calls after start-up can
    # race through the lazy service creation onto a database that does not
    # exist yet. Every one of them must succeed.
    from retail_price_tracker_mcp import server as server_module

    for round_no in range(10):
        monkeypatch.setattr(server_module, "_service", None)
        monkeypatch.setenv("PRICE_TRACKER_DB", str(tmp_path / f"r{round_no}" / "tracker.db"))
        results = []
        async with Client(server_module.mcp) as client:

            async def call(results=results, client=client):
                results.append(await client.call_tool("list_products", {}))

            async with anyio.create_task_group() as tg:
                for _ in range(4):
                    tg.start_soon(call)
        assert [r.is_error for r in results] == [False] * 4, results

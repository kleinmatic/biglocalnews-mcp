"""Regression test for the streamable-http session leak.

The MCP streamable-http session manager allocates and registers a transport
for every inbound request that lacks a session id *before* it inspects the
HTTP method, then 405s anything that isn't POST/GET/DELETE. Those orphaned
transports are never reaped, so a repeated probe such as ``HEAD /mcp`` (e.g. a
Docker HEALTHCHECK firing every 15s) leaks ~35 KB per request until the host
runs out of memory. This took down a production box for 26 hours.

``bln_mcp.server.build_app`` wraps the ASGI app in a guard that answers
unsupported methods with 405 *before* the session manager sees them, so no
transport is allocated. These tests assert that:

  * unsupported methods (HEAD, OPTIONS, PUT, …) get 405 and leak no sessions;
  * a real ``initialize`` POST still establishes exactly one session.
"""

from __future__ import annotations

import logging

import pytest
from mcp.server.fastmcp import FastMCP
from starlette.testclient import TestClient

from bln_mcp.server import build_app

# Silence the "Invalid Host header" / per-request transport logs during tests.
logging.disable(logging.CRITICAL)

HOST = "127.0.0.1:8599"


@pytest.fixture
def harness():
    """A FastMCP wrapped by build_app, plus a handle on its session table.

    We construct FastMCP directly (rather than via build_server) so the test
    needs no BLN_API_TOKEN; build_server's BLN wiring is orthogonal to the
    leak, which lives entirely in the transport layer.
    """
    mcp = FastMCP("LeakTest", host="127.0.0.1", port=8599)

    @mcp.tool()
    def ping() -> str:  # pragma: no cover - never invoked; presence only
        return "pong"

    app = build_app(mcp)
    # streamable_http_app() (called inside build_app) lazily creates the
    # session manager; its _server_instances dict is our leak gauge.
    session_manager = mcp._session_manager
    assert session_manager is not None
    with TestClient(app) as client:
        yield client, session_manager


def test_head_does_not_allocate_sessions(harness):
    client, sm = harness
    headers = {"Host": HOST}

    assert len(sm._server_instances) == 0

    for _ in range(200):
        resp = client.head("/mcp", headers=headers)
        assert resp.status_code == 405
        assert resp.headers.get("allow") == "GET, POST, DELETE"

    # The core assertion: no transports were created for any of the probes.
    assert len(sm._server_instances) == 0


@pytest.mark.parametrize("method", ["OPTIONS", "PUT", "PATCH"])
def test_other_unsupported_methods_do_not_allocate(harness, method):
    client, sm = harness
    resp = client.request(method, "/mcp", headers={"Host": HOST})
    assert resp.status_code == 405
    assert len(sm._server_instances) == 0


def test_initialize_still_creates_a_session(harness):
    client, sm = harness
    headers = {
        "Host": HOST,
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    init_body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "leaktest", "version": "0"},
        },
    }
    resp = client.post("/mcp", json=init_body, headers=headers)

    # Legitimate MCP traffic must still flow: 200, a session id, one session.
    assert resp.status_code == 200
    assert resp.headers.get("mcp-session-id")
    assert len(sm._server_instances) == 1

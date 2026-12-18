import json

import pytest
from django.test import Client

from django_mcp_admin import __version__

from .conftest import MCP_URL, post_mcp

pytestmark = pytest.mark.django_db


def test_initialize_negotiates_supported_version(super_client: Client) -> None:
    response = post_mcp(
        super_client,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
        headers={"MCP-Protocol-Version": "2025-06-18"},
    )
    body = response.json()
    assert response.status_code == 200
    assert body["id"] == 1
    assert body["result"]["protocolVersion"] == "2025-06-18"
    assert body["result"]["serverInfo"] == {"name": "django-mcp-admin", "version": __version__}
    assert body["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert response["MCP-Protocol-Version"] == "2025-06-18"


def test_initialize_falls_back_to_latest_session_version(super_client: Client) -> None:
    response = post_mcp(super_client, "initialize", {"protocolVersion": "2024-01-01"}, headers={})
    assert response.json()["result"]["protocolVersion"] == "2025-11-25"


def test_initialize_includes_instructions(super_client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"INSTRUCTIONS": "Be careful."}
    response = post_mcp(super_client, "initialize", {"protocolVersion": "2025-11-25"})
    assert response.json()["result"]["instructions"] == "Be careful."


def test_initialized_notification_is_accepted(super_client: Client) -> None:
    response = post_mcp(super_client, "notifications/initialized", request_id=None)
    assert response.status_code == 202
    assert response.content == b""


def test_client_response_is_accepted(super_client: Client) -> None:
    response = super_client.post(
        MCP_URL, data=json.dumps({"jsonrpc": "2.0", "id": 9, "result": {}}), content_type="application/json"
    )
    assert response.status_code == 202


def test_ping(super_client: Client) -> None:
    assert post_mcp(super_client, "ping").json()["result"] == {}


def test_unknown_method(super_client: Client) -> None:
    assert post_mcp(super_client, "resources/list").json()["error"]["code"] == -32601


def test_unsupported_protocol_header(super_client: Client) -> None:
    response = post_mcp(super_client, "ping", headers={"MCP-Protocol-Version": "1999-01-01"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32022
    assert "2025-11-25" in response.json()["error"]["data"]["supported"]


def test_missing_header_defaults_to_oldest_session_version(super_client: Client) -> None:
    response = super_client.post(
        MCP_URL,
        data=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "ping"}),
        content_type="application/json",
    )
    assert response.status_code == 200
    assert response["MCP-Protocol-Version"] == "2025-03-26"


def test_stateless_discover(super_client: Client) -> None:
    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    response = post_mcp(
        super_client, "server/discover", {"_meta": meta}, headers={"MCP-Protocol-Version": "2026-07-28"}
    )
    result = response.json()["result"]
    assert result["resultType"] == "complete"
    assert "2026-07-28" in result["supportedVersions"]
    assert result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"] == "django-mcp-admin"
    assert result["cacheScope"] == "private"


def test_stateless_tools_list(super_client: Client) -> None:
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    response = post_mcp(
        super_client, "tools/list", {"_meta": meta}, headers={"MCP-Protocol-Version": "2026-07-28"}
    )
    result = response.json()["result"]
    assert result["resultType"] == "complete"
    assert result["ttlMs"] == 0
    assert result["tools"]


def test_stateless_rejects_ping(super_client: Client) -> None:
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28"}
    response = post_mcp(super_client, "ping", {"_meta": meta}, headers={"MCP-Protocol-Version": "2026-07-28"})
    assert response.json()["error"]["code"] == -32601


@pytest.mark.parametrize(
    ("header", "meta_version", "code"),
    [
        ("2025-11-25", "2026-07-28", -32020),
        ("2026-07-28", None, -32022),
        ("2026-07-28", "2025-06-18", -32020),
        (None, "1999-01-01", -32022),
    ],
)
def test_stateless_version_mismatch(super_client: Client, header, meta_version, code) -> None:
    params = {"_meta": {"io.modelcontextprotocol/protocolVersion": meta_version}} if meta_version else {}
    headers = {"Accept": "application/json"}
    if header:
        headers["MCP-Protocol-Version"] = header

    message = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": params}
    response = super_client.post(
        MCP_URL, data=json.dumps(message), content_type="application/json", headers=headers
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == code


def test_parse_error(super_client: Client) -> None:
    response = super_client.post(MCP_URL, data="{not json", content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32700


@pytest.mark.parametrize(
    "payload",
    [
        [{"jsonrpc": "2.0", "id": 1, "method": "ping"}],
        {"jsonrpc": "1.0", "id": 1, "method": "ping"},
        {"jsonrpc": "2.0", "id": 1, "method": 3},
        "text",
    ],
)
def test_invalid_request(super_client: Client, payload) -> None:
    response = super_client.post(MCP_URL, data=json.dumps(payload), content_type="application/json")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == -32600


def test_invalid_params_type(super_client: Client) -> None:
    payload = {"jsonrpc": "2.0", "id": 1, "method": "ping", "params": [1]}
    response = super_client.post(MCP_URL, data=json.dumps(payload), content_type="application/json")
    assert response.json()["error"]["code"] == -32602


def test_wrong_content_type(super_client: Client) -> None:
    response = super_client.post(MCP_URL, data="x=1", content_type="text/plain")
    assert response.status_code == 415


def test_not_acceptable(super_client: Client) -> None:
    response = post_mcp(super_client, "ping", headers={"Accept": "text/html"})
    assert response.status_code == 406


@pytest.mark.parametrize("method", ["get", "delete"])
def test_no_sse_stream_or_sessions(super_client: Client, method: str) -> None:
    response = getattr(super_client, method)(MCP_URL)
    assert response.status_code == 405
    assert response["Allow"] == "POST"


def test_foreign_origin_is_forbidden(super_client: Client) -> None:
    response = post_mcp(super_client, "ping", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_same_origin_is_allowed(super_client: Client) -> None:
    assert post_mcp(super_client, "ping", headers={"Origin": "http://testserver"}).status_code == 200


def test_configured_origin_is_allowed(super_client: Client, settings) -> None:
    settings.DJANGO_MCP_ADMIN = {"ALLOWED_ORIGINS": ["https://tools.example"]}
    assert post_mcp(super_client, "ping", headers={"Origin": "https://tools.example"}).status_code == 200


def test_tool_call_invalid_params(super_client: Client) -> None:
    response = post_mcp(super_client, "tools/call", {"name": "list_models", "arguments": []})
    assert response.json()["error"]["code"] == -32602


def test_unknown_tool(super_client: Client) -> None:
    response = post_mcp(super_client, "tools/call", {"name": "drop_database"})
    assert response.json()["error"]["code"] == -32602

import base64
import binascii
from typing import Any

STATELESS_VERSION = "2026-07-28"
SESSION_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SUPPORTED_VERSIONS = (STATELESS_VERSION, *SESSION_VERSIONS)
DEFAULT_HEADERLESS_VERSION = "2025-03-26"

META_PROTOCOL_VERSION = "io.modelcontextprotocol/protocolVersion"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
UNAUTHORIZED = -32001
FORBIDDEN = -32003
HEADER_MISMATCH = -32020
UNSUPPORTED_PROTOCOL_VERSION = -32022


class ProtocolError(Exception):
    """A JSON-RPC error answered with an HTTP status code."""

    def __init__(
        self,
        code: int,
        message: str,
        status: int = 200,
        data: Any = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.headers = headers or {}
        self.code = code
        self.message = message
        self.status = status
        self.data = data


def error_body(request_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 error response."""
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data

    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def result_body(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    """Build a JSON-RPC 2.0 success response."""
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def negotiate_session_version(requested: Any) -> str:
    """Pick the protocol version answered to an ``initialize`` request."""
    if requested in SESSION_VERSIONS:
        return str(requested)

    return SESSION_VERSIONS[0]


def encode_cursor(offset: int) -> str:
    """Build the opaque pagination cursor of a list position."""
    return base64.urlsafe_b64encode(f"o:{offset}".encode()).decode().rstrip("=")


def decode_cursor(cursor: Any) -> int | None:
    """Return the list position of a pagination cursor, or ``None`` when it is not one of ours."""
    if not isinstance(cursor, str):
        return None

    try:
        prefix, _, offset = (
            base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode().partition(":")
        )
    except (binascii.Error, UnicodeDecodeError, ValueError):
        return None

    if prefix != "o" or not offset.isascii() or not offset.isdigit():
        return None

    return int(offset)

import contextlib
import json
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from django.contrib import admin
from django.contrib.admin import AdminSite
from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_not_required
from django.core.exceptions import DisallowedHost
from django.http import HttpRequest, HttpResponse, HttpResponseBase, JsonResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables

from . import __version__
from . import protocol as p
from .conf import get_setting
from .oauth import oauth_enabled, resource_metadata_url
from .serialization import dump_json
from .tools import AdminTools, ToolError, UnknownToolError

logger = logging.getLogger(__name__)
COMPACT_JSON: dict[str, Any] = {"separators": (",", ":"), "ensure_ascii": False}

JSON_TYPES = ("application/json", "application/*", "*/*")


def _csrf_get_response(request: HttpRequest) -> HttpResponse:
    return HttpResponse()


@method_decorator(csrf_exempt, name="dispatch")
class AdminMCPView(View):
    """MCP Streamable HTTP endpoint that exposes an admin site as tools.

    ``csrf_exempt`` only lets bearer-token requests through; session-authenticated
    requests are still checked by Django's CSRF middleware logic.
    """

    admin_site: AdminSite = admin.site
    mcp_path: str | None = None
    http_method_names = ("post", "get", "delete", "options")

    @classmethod
    def as_view(cls, **initkwargs: Any) -> Callable[..., HttpResponseBase]:
        """Return the view, exempt from ``LoginRequiredMiddleware`` since it handles authentication itself."""
        return login_not_required(super().as_view(**initkwargs))

    def get(self, request: HttpRequest) -> HttpResponse:
        """No server-initiated SSE stream is offered."""
        return self._method_not_allowed()

    def delete(self, request: HttpRequest) -> HttpResponse:
        """Sessions are not tracked, so there is nothing to terminate."""
        return self._method_not_allowed()

    def _method_not_allowed(self) -> HttpResponse:
        response = HttpResponse(status=405)
        response["Allow"] = "POST"
        return response

    def post(self, request: HttpRequest) -> HttpResponseBase:
        """Handle one JSON-RPC message; responses are never cacheable."""
        response = self._handle(request)
        response["Cache-Control"] = "no-store"
        return response

    @sensitive_variables()
    def _handle(self, request: HttpRequest) -> HttpResponseBase:
        request_id: Any = None
        try:
            self._check_origin(request)
            self._check_headers(request)
            message = self._parse(request)
            request_id = message.get("id")
            if "method" not in message:
                return HttpResponse(status=202)

            version, stateless = self._protocol_version(request, message)
            self._authenticate(request)
            if request_id is None:
                return HttpResponse(status=202)

            result = self._dispatch(request, message, version, stateless=stateless)
        except p.ProtocolError as exc:
            response = JsonResponse(
                p.error_body(request_id, exc.code, exc.message, exc.data),
                status=exc.status,
                json_dumps_params=COMPACT_JSON,
            )
            for header, value in exc.headers.items():
                response[header] = value

            return response

        if stateless:
            result.setdefault("resultType", "complete")
            result.setdefault("_meta", {})[p.META_SERVER_INFO] = self._server_info()

        response = JsonResponse(p.result_body(request_id, result), json_dumps_params=COMPACT_JSON)
        if not stateless:
            response["MCP-Protocol-Version"] = version

        return response

    def _check_origin(self, request: HttpRequest) -> None:
        origin = request.headers.get("Origin")
        if origin is None:
            return

        allowed = set(get_setting("ALLOWED_ORIGINS"))
        with contextlib.suppress(DisallowedHost):
            allowed.add(f"{request.scheme}://{request.get_host()}")

        if get_setting("BASE_URL"):
            base = urlsplit(str(get_setting("BASE_URL")))
            allowed.add(f"{base.scheme}://{base.netloc}")

        parts = urlsplit(origin)
        if f"{parts.scheme}://{parts.netloc}" not in allowed:
            raise p.ProtocolError(p.FORBIDDEN, "Origin not allowed.", status=403)

    def _check_headers(self, request: HttpRequest) -> None:
        content_type = request.content_type or ""
        if content_type != "application/json":
            raise p.ProtocolError(p.INVALID_REQUEST, "Content-Type must be application/json.", status=415)

        accept = request.headers.get("Accept")
        if accept and not any(media in accept for media in JSON_TYPES):
            raise p.ProtocolError(p.INVALID_REQUEST, "Client must accept application/json.", status=406)

    @sensitive_variables()
    def _parse(self, request: HttpRequest) -> dict[str, Any]:
        try:
            message = json.loads(request.body)
        except (ValueError, RecursionError) as exc:
            raise p.ProtocolError(p.PARSE_ERROR, "Parse error.", status=400) from exc

        if isinstance(message, list):
            raise p.ProtocolError(p.INVALID_REQUEST, "Batch requests are not supported.", status=400)

        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise p.ProtocolError(p.INVALID_REQUEST, "Invalid JSON-RPC message.", status=400)

        if "method" in message and not isinstance(message["method"], str):
            raise p.ProtocolError(p.INVALID_REQUEST, "Invalid JSON-RPC method.", status=400)

        if "params" in message and not isinstance(message["params"], dict):
            raise p.ProtocolError(p.INVALID_PARAMS, "Params must be an object.", status=400)

        return message

    @sensitive_variables()
    def _protocol_version(self, request: HttpRequest, message: dict[str, Any]) -> tuple[str, bool]:
        header = request.headers.get("MCP-Protocol-Version")
        meta = (message.get("params") or {}).get("_meta") or {}
        meta_version = meta.get(p.META_PROTOCOL_VERSION) if isinstance(meta, dict) else None
        if header is not None and header not in p.SUPPORTED_VERSIONS:
            raise p.ProtocolError(
                p.UNSUPPORTED_PROTOCOL_VERSION,
                f"Unsupported protocol version {header!r}.",
                status=400,
                data={"supported": list(p.SUPPORTED_VERSIONS)},
            )

        if meta_version is not None or header == p.STATELESS_VERSION:
            if meta_version not in p.SUPPORTED_VERSIONS:
                raise p.ProtocolError(
                    p.UNSUPPORTED_PROTOCOL_VERSION,
                    f"Unsupported protocol version {meta_version!r}.",
                    status=400,
                    data={"supported": list(p.SUPPORTED_VERSIONS)},
                )

            if header != meta_version:
                raise p.ProtocolError(
                    p.HEADER_MISMATCH,
                    "MCP-Protocol-Version header does not match the request _meta protocol version.",
                    status=400,
                )

            return str(meta_version), meta_version == p.STATELESS_VERSION

        if message.get("method") == "initialize":
            requested = (message.get("params") or {}).get("protocolVersion")
            return p.negotiate_session_version(requested), False

        return header or p.DEFAULT_HEADERLESS_VERSION, False

    def _resource(self, request: HttpRequest) -> str:
        return self.mcp_path if self.mcp_path is not None else request.path_info.strip("/")

    @sensitive_variables()
    def _authenticate(self, request: HttpRequest) -> None:
        authorization = request.headers.get("Authorization", "")
        scheme, _, credentials = authorization.partition(" ")
        if scheme.lower() == "bearer":
            user = authenticate(request, mcp_token=credentials.strip(), mcp_resource=self._resource(request))
            if user is None:
                raise p.ProtocolError(
                    p.UNAUTHORIZED,
                    "Invalid access token.",
                    status=401,
                    headers=self._challenge(request, 'error="invalid_token"'),
                )

            request.user = user
        else:
            if not request.user.is_authenticated:
                raise p.ProtocolError(
                    p.UNAUTHORIZED, "Authentication required.", status=401, headers=self._challenge(request)
                )

            csrf_failure = CsrfViewMiddleware(_csrf_get_response).process_view(request, None, (), {})  # type: ignore[arg-type]
            if csrf_failure is not None:
                raise p.ProtocolError(p.FORBIDDEN, "CSRF verification failed.", status=403)

        if not self.admin_site.has_permission(request):
            raise p.ProtocolError(p.FORBIDDEN, "Admin access required.", status=403)

    def _challenge(self, request: HttpRequest, extra: str = "") -> dict[str, str]:
        if self.mcp_path is None or not oauth_enabled():
            return {}

        parts = [f'resource_metadata="{resource_metadata_url(request, self.mcp_path)}"']
        if extra:
            parts.append(extra)

        return {"WWW-Authenticate": "Bearer " + ", ".join(parts)}

    def _server_info(self) -> dict[str, str]:
        return {"name": str(get_setting("SERVER_NAME")), "version": __version__}

    def _capabilities(self) -> dict[str, Any]:
        return {"tools": {"listChanged": False}}

    def _list_tools(self, request: HttpRequest, params: dict[str, Any]) -> dict[str, Any]:
        tools = AdminTools(self.admin_site, request).list_tools()
        page_size = get_setting("TOOLS_LIST_PAGE_SIZE")
        cursor = params.get("cursor")
        if not page_size:
            if cursor is not None:
                raise p.ProtocolError(p.INVALID_PARAMS, "Invalid cursor.")

            return {"tools": tools}

        start = 0 if cursor is None else p.decode_cursor(cursor)
        if start is None or start >= max(len(tools), 1):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid cursor.")

        end = start + int(page_size)
        result: dict[str, Any] = {"tools": tools[start:end]}
        if end < len(tools):
            result["nextCursor"] = p.encode_cursor(end)

        return result

    @sensitive_variables()
    def _dispatch(
        self, request: HttpRequest, message: dict[str, Any], version: str, *, stateless: bool
    ) -> dict[str, Any]:
        method = message["method"]
        params = message.get("params") or {}
        instructions = get_setting("INSTRUCTIONS")
        result: dict[str, Any]
        if method == "initialize" and not stateless:
            result = {
                "protocolVersion": version,
                "capabilities": self._capabilities(),
                "serverInfo": self._server_info(),
            }
            if instructions:
                result["instructions"] = instructions

        elif method == "ping" and not stateless:
            result = {}
        elif method == "server/discover":
            result = {
                "supportedVersions": list(p.SUPPORTED_VERSIONS),
                "capabilities": self._capabilities(),
                "ttlMs": 0,
                "cacheScope": "private",
            }
            if instructions:
                result["instructions"] = instructions

        elif method == "tools/list":
            result = self._list_tools(request, params)
            if stateless:
                result.update({"ttlMs": 0, "cacheScope": "private"})

        elif method == "tools/call":
            result = self._call_tool(request, params)
        else:
            raise p.ProtocolError(p.METHOD_NOT_FOUND, f"Method not found: {method}.")

        return result

    @sensitive_variables()
    def _call_tool(self, request: HttpRequest, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        arguments = params.get("arguments")
        if arguments is None:
            arguments = {}

        if not isinstance(name, str) or not isinstance(arguments, dict):
            raise p.ProtocolError(p.INVALID_PARAMS, "Invalid tool call parameters.")

        tools = AdminTools(self.admin_site, request)
        try:
            structured = tools.call(name, arguments)
        except UnknownToolError as exc:
            raise p.ProtocolError(p.INVALID_PARAMS, f"Unknown tool: {name}.") from exc
        except ToolError as exc:
            error: dict[str, Any] = {"error": exc.message}
            if exc.details is not None:
                error["details"] = exc.details

            return {
                "content": [{"type": "text", "text": dump_json(error)}],
                "structuredContent": error,
                "isError": True,
            }
        except Exception:
            logger.exception("MCP Admin tool %s failed", name)
            error = {"error": "Internal error while running the tool."}
            return {
                "content": [{"type": "text", "text": dump_json(error)}],
                "structuredContent": error,
                "isError": True,
            }

        return {
            "content": [{"type": "text", "text": dump_json(structured)}],
            "structuredContent": structured,
            "isError": False,
        }

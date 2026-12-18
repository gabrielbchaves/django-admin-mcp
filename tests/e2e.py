"""End-to-end MCP client used by ``test_e2e`` and runnable against a real server.

Usage: python -m tests.e2e http://127.0.0.1:8000 <username> <password> [<bearer token>]
"""

import base64
import hashlib
import json
import re
import secrets
import sys
from http.cookiejar import CookieJar
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPCookieProcessor, HTTPRedirectHandler, Request, build_opener

import jsonschema

PROTOCOL = "2025-11-25"
STATELESS = "2026-07-28"
REDIRECT_URI = "http://127.0.0.1:53682/callback"
CSRF_INPUT = re.compile(r'name="csrfmiddlewaretoken" value="([^"]+)"')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class Response:
    def __init__(self, status: int, headers: Any, body: bytes) -> None:
        self.status = status
        self.headers = headers
        self.body = body

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def text(self) -> str:
        return self.body.decode()


class E2EClient:
    def __init__(self, base: str) -> None:
        self.base = base.rstrip("/")
        self.cookies = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookies), NoRedirect)
        self.log: list[str] = []

    def request(
        self,
        method: str,
        path: str,
        *,
        data: dict[str, Any] | None = None,
        body: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        url = path if path.startswith("http") else self.base + path
        payload = None
        all_headers = dict(headers or {})
        if data is not None:
            payload = urlencode(data).encode()
            all_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        elif body is not None:
            payload = json.dumps(body).encode()
            all_headers.setdefault("Content-Type", "application/json")

        request = Request(url, data=payload, method=method, headers=all_headers)  # noqa: S310
        try:
            with self.opener.open(request) as response:
                result = Response(response.status, response.headers, response.read())
        except HTTPError as exc:
            result = Response(exc.code, exc.headers, exc.read())

        self.log.append(f"{method} {urlsplit(url).path} -> {result.status}")
        return result

    def cookie(self, name: str) -> str | None:
        return next((c.value for c in self.cookies if c.name == name), None)

    def admin_login(
        self, username: str, password: str, login_path: str = "/admin/login/", next_url: str = ""
    ) -> Response:
        page = self.request("GET", login_path + (f"?next={next_url}" if next_url else ""))
        token = CSRF_INPUT.search(page.text)
        assert token, "login page has no CSRF token"
        return self.request(
            "POST",
            login_path,
            data={
                "csrfmiddlewaretoken": token.group(1),
                "username": username,
                "password": password,
                "next": next_url or "/admin/",
            },
            headers={"Referer": self.base + login_path},
        )

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        headers: dict[str, str] | None = None,
        path: str = "/admin/mcp",
        request_id: int | None = 1,
    ) -> Response:
        message: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            message["params"] = params

        if request_id is not None:
            message["id"] = request_id

        return self.request(
            "POST",
            path,
            body=message,
            headers={
                "Accept": "application/json, text/event-stream",
                "MCP-Protocol-Version": PROTOCOL,
                **(headers or {}),
            },
        )

    def oauth_tokens(self, username: str, password: str, path: str = "/admin/mcp") -> dict[str, Any]:
        challenge = self.rpc("tools/list", path=path)
        assert challenge.status == 401, challenge.text
        metadata_url = re.search(r'resource_metadata="([^"]+)"', challenge.headers["WWW-Authenticate"]).group(
            1
        )  # type: ignore[union-attr]
        resource = self.request("GET", metadata_url).json()
        issuer = resource["authorization_servers"][0]
        issuer_parts = urlsplit(issuer)
        server = self.request(
            "GET",
            f"{issuer_parts.scheme}://{issuer_parts.netloc}/.well-known/oauth-authorization-server{issuer_parts.path}",
        ).json()
        assert server["issuer"] == issuer
        registered = self.request(
            "POST",
            server["registration_endpoint"],
            body={"client_name": "E2E fictitious agent", "redirect_uris": [REDIRECT_URI]},
        )
        assert registered.status == 201, registered.text
        client_id = registered.json()["client_id"]
        verifier = secrets.token_urlsafe(48)
        challenge_value = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "code_challenge": challenge_value,
                "code_challenge_method": "S256",
                "state": "e2e-state",
                "resource": resource["resource"],
            }
        )
        authorize_url = f"{server['authorization_endpoint']}?{query}"
        first = self.request("GET", authorize_url)
        assert first.status == 302, first.text
        login_location = urlsplit(first.headers["Location"])
        next_url = parse_qs(login_location.query)["next"][0]
        logged = self.admin_login(username, password, login_location.path, next_url)
        assert logged.status == 302, logged.text
        consent = self.request("GET", authorize_url)
        assert consent.status == 200, consent.text
        token = CSRF_INPUT.search(consent.text)
        assert token
        allowed = self.request(
            "POST",
            authorize_url,
            data={"csrfmiddlewaretoken": token.group(1), "allow": "Allow"},
            headers={"Referer": authorize_url},
        )
        assert allowed.status == 302, allowed.text
        callback = parse_qs(urlsplit(allowed.headers["Location"]).query)
        assert callback["state"] == ["e2e-state"]
        tokens = self.request(
            "POST",
            server["token_endpoint"],
            data={
                "grant_type": "authorization_code",
                "client_id": client_id,
                "code": callback["code"][0],
                "redirect_uri": REDIRECT_URI,
                "code_verifier": verifier,
                "resource": resource["resource"],
            },
        )
        assert tokens.status == 200, tokens.text
        refreshed = self.request(
            "POST",
            server["token_endpoint"],
            data={
                "grant_type": "refresh_token",
                "client_id": client_id,
                "refresh_token": tokens.json()["refresh_token"],
            },
        )
        assert refreshed.status == 200, refreshed.text
        return refreshed.json()


class ToolRunner:
    def __init__(self, client: E2EClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}
        self.called: list[str] = []
        tools = client.rpc("tools/list", headers=self.headers).json()["result"]["tools"]
        self.schemas = {tool["name"]: tool.get("outputSchema") for tool in tools}
        self.per_model = "list_library_book" in self.schemas

    def call(self, name: str, arguments: dict[str, Any], *, expect_error: bool = False) -> Any:
        response = self.client.rpc("tools/call", {"name": name, "arguments": arguments}, headers=self.headers)
        assert response.status == 200, response.text
        result = response.json()["result"]
        assert result["isError"] is expect_error, result
        if not expect_error and self.schemas[name] is not None:
            jsonschema.validate(result["structuredContent"], self.schemas[name])

        self.called.append(name)
        return result["structuredContent"]

    def model_call(self, kind: str, label: str, arguments: dict[str, Any]) -> Any:
        if not self.per_model:
            generic = {"list": "list_objects", "get": "get_object", "action": "run_action"}[kind]
            return self.call(generic, {"model": label, **arguments})

        fragment = label.replace(".", "_")
        name = f"run_{fragment}_action" if kind == "action" else f"{kind}_{fragment}"
        return self.call(name, arguments)


def session_scenario(client: E2EClient, username: str, password: str) -> None:
    assert client.rpc("tools/list").status == 401
    assert client.admin_login(username, password).status == 302
    without_csrf = client.rpc("tools/list")
    assert without_csrf.status == 403, without_csrf.text
    csrf = {"X-CSRFToken": client.cookie("csrftoken") or "", "Referer": client.base + "/admin/"}
    initialized = client.rpc(
        "initialize",
        {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": {"name": "e2e", "version": "1"}},
        headers=csrf,
    )
    assert initialized.json()["result"]["protocolVersion"] == PROTOCOL
    assert client.rpc("notifications/initialized", headers=csrf, request_id=None).status == 202
    assert client.rpc("ping", headers=csrf).json()["result"] == {}
    tools = client.rpc("tools/list", headers=csrf).json()["result"]["tools"]
    assert any(tool["name"] == "create_library_book" for tool in tools)


def bearer_scenario(client: E2EClient, token: str) -> None:
    meta = {
        "io.modelcontextprotocol/protocolVersion": STATELESS,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    headers = {"Authorization": f"Bearer {token}", "MCP-Protocol-Version": STATELESS}
    discovered = client.rpc("server/discover", {"_meta": meta}, headers=headers).json()["result"]
    assert STATELESS in discovered["supportedVersions"]
    listed = client.rpc("tools/list", {"_meta": meta}, headers=headers).json()["result"]
    assert listed["resultType"] == "complete"
    assert listed["tools"]


def tools_scenario(client: E2EClient, token: str) -> list[str]:
    run = ToolRunner(client, token)
    tools = client.rpc("tools/list", headers=run.headers).json()["result"]["tools"]
    names = {tool["name"] for tool in tools}
    assert {"create_library_book", "autocomplete", "change_password"} <= names
    run.call("list_models", {})
    if not run.per_model:
        run.call("describe_model", {"model": "library.book"})

    author = run.call("create_library_author", {"data": {"name": "E2E Author"}})
    tag = run.call("create_library_tag", {"data": {"name": "e2e"}})
    found = run.call("autocomplete", {"model": "library.book", "field": "author", "term": "E2E"})
    assert found["results"][0]["id"] == str(author["pk"])
    book = run.call(
        "create_library_book",
        {
            "data": {
                "title": "E2E Book",
                "author": author["pk"],
                "tags": [tag["pk"]],
                "price": "40.00",
                "cover": {"filename": "cover.txt", "content": base64.b64encode(b"e2e cover").decode()},
            },
            "inlines": {"chapters": [{"number": 1, "title": "Start"}]},
        },
    )
    other = run.call("create_library_book", {"data": {"title": "E2E Other", "author": author["pk"]}})
    fetched = run.model_call("get", "library.book", {"pk": book["pk"]})
    assert fetched["fields"]["slug"] == "e2e-book"
    assert fetched["fields"]["cover"].startswith("covers/cover")
    chapter_pk = fetched["inlines"]["chapters"]["rows"][0]["pk"]
    run.call(
        "update_library_book",
        {
            "pk": book["pk"],
            "data": {"status": "published"},
            "inlines": {"chapters": [{"pk": chapter_pk, "title": "Begin"}, {"number": 2, "title": "End"}]},
        },
    )
    copy = run.call(
        "update_library_book", {"pk": book["pk"], "save_as_new": True, "data": {"title": "E2E Copy"}}
    )
    assert copy["created"] is True
    listed = run.model_call("list", "library.book", {"search": "E2E", "ordering": ["title"]})
    assert [row["str"] for row in listed["results"]] == ["E2E Book", "E2E Copy", "E2E Other"]
    run.call("bulk_edit_library_book", {"rows": [{"pk": other["pk"], "price": "9.99"}]})
    page = run.model_call("action", "library.book", {"action": "apply_discount", "pks": [book["pk"]]})
    assert page["status"] == "page"
    done = run.model_call(
        "action",
        "library.book",
        {
            "action": "apply_discount",
            "pks": [book["pk"]],
            "confirm": True,
            "form_data": {"percent": 25},
        },
    )
    assert done["status"] == "done"
    exported = run.model_call("action", "library.book", {"action": "export_report", "pks": [book["pk"]]})
    assert base64.b64decode(exported["file"]["content_base64"]).startswith(b"id,title")
    preview = run.model_call("action", "library.book", {"action": "delete_selected", "pks": [copy["pk"]]})
    assert preview["status"] == "page"
    run.model_call(
        "action",
        "library.book",
        {"action": "delete_selected", "pks": [copy["pk"]], "confirm": True},
    )
    history = run.call("get_object_history", {"model": "library.book", "pk": book["pk"]})
    assert [entry["action"] for entry in history["history"]] == ["change", "addition"]
    run.call("delete_object", {"model": "library.book", "pk": other["pk"]})
    gadget = run.call(
        "create_library_gadget",
        {
            "data": {
                "name": "E2E Gadget",
                "code": "EEE-001",
                "slug": "e2e-gadget",
                "quantity": 2,
                "price": "1.50",
                "warranty": "02:00:00",
                "specs": {"e2e": True},
                "manual": {"filename": "m.txt", "content": base64.b64encode(b"manual").decode()},
            }
        },
    )
    run.call("update_library_gadget", {"pk": gadget["pk"], "data": {"quantity": 11}}, expect_error=True)
    user = run.call(
        "create_auth_user",
        {"data": {"username": "e2e-user", "password1": "E2e-fictitious-1", "password2": "E2e-fictitious-1"}},
    )
    run.call(
        "change_password",
        {
            "model": "auth.user",
            "pk": user["pk"],
            "password1": "E2e-fictitious-2",
            "password2": "E2e-fictitious-2",
        },
    )
    return sorted(set(run.called))


def main() -> None:
    base, username, password = sys.argv[1:4]
    client = E2EClient(base)
    session_scenario(client, username, password)
    if len(sys.argv) > 4:
        bearer_scenario(E2EClient(base), sys.argv[4])

    oauth_client = E2EClient(base)
    tokens = oauth_client.oauth_tokens(username, password)
    called = tools_scenario(oauth_client, tokens["access_token"])
    for line in client.log + oauth_client.log:
        print(line)  # noqa: T201

    print("tools called:", ", ".join(called))  # noqa: T201


if __name__ == "__main__":
    main()

from __future__ import annotations

import base64
import re
from html.parser import HTMLParser
from typing import TYPE_CHECKING, Any, cast

from django.http import HttpResponseBase, StreamingHttpResponse
from django.template.response import SimpleTemplateResponse

from .conf import get_setting

if TYPE_CHECKING:
    from collections.abc import Iterable

HIDDEN_FORM_FIELDS = {"csrfmiddlewaretoken", "action", "_selected_action", "index", "select_across"}
MAX_PAGE_TEXT = 8000
FILENAME_RE = re.compile(r"""filename\*?=(?:UTF-8'')?"?([^";]+)"?""", re.IGNORECASE)


class ResponseTooLargeError(ValueError):
    """Raised when an admin response exceeds ``MAX_RESPONSE_BYTES``."""


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.depth = 0
        self.text: list[str] = []
        self.fields: dict[str, dict[str, Any]] = {}
        self._select: str | None = None
        self._textarea: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if self.depth:
            self.depth += 1
        elif attributes.get("id") == "content":
            self.depth = 1

        name = attributes.get("name")
        if not name or name in HIDDEN_FORM_FIELDS:
            return

        if tag == "input":
            kind = attributes.get("type") or "text"
            if kind in {"submit", "button", "reset", "image"}:
                return

            entry = self.fields.setdefault(name, {"name": name, "type": kind, "value": None})
            if kind in {"checkbox", "radio"}:
                entry.setdefault("options", []).append(attributes.get("value") or "on")
            else:
                entry["value"] = attributes.get("value")

        elif tag == "select":
            self._select = name
            self.fields[name] = {"name": name, "type": "select", "options": [], "value": None}
        elif tag == "option" and self._select:
            self.fields[self._select]["options"].append(attributes.get("value"))
        elif tag == "textarea":
            self._textarea = name
            self.fields[name] = {"name": name, "type": "textarea", "value": ""}

    def handle_endtag(self, tag: str) -> None:
        if self.depth:
            self.depth -= 1

        if tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data: str) -> None:
        if self._textarea:
            self.fields[self._textarea]["value"] += data

        if self.depth and data.strip():
            self.text.append(data.strip())


def _content(response: HttpResponseBase) -> bytes:
    limit = int(get_setting("MAX_RESPONSE_BYTES"))
    if isinstance(response, SimpleTemplateResponse) and not response.is_rendered:
        response.render()

    if isinstance(response, StreamingHttpResponse):
        chunks = []
        size = 0
        for chunk in cast("Iterable[bytes]", response.streaming_content):
            data = bytes(chunk)
            size += len(data)
            if size > limit:
                msg = f"The response is larger than {limit} bytes."
                raise ResponseTooLargeError(msg)

            chunks.append(data)

        return b"".join(chunks)

    content: bytes = response.content  # type: ignore[attr-defined]
    if len(content) > limit:
        msg = f"The response is larger than {limit} bytes."
        raise ResponseTooLargeError(msg)

    return content


def describe_response(response: HttpResponseBase) -> dict[str, Any]:
    """Turn an admin action response into data an MCP client can act on."""
    content_type = response.get("Content-Type", "application/octet-stream")
    disposition = response.get("Content-Disposition", "")
    content = _content(response)
    if content_type.startswith("text/html") and "attachment" not in disposition:
        parser = _PageParser()
        parser.feed(content.decode(response.charset or "utf-8", errors="replace"))
        text = " ".join(parser.text)
        return {
            "status": "page",
            "page": {
                "status_code": response.status_code,
                "text": text[:MAX_PAGE_TEXT],
                "form_fields": list(parser.fields.values()),
            },
        }

    match = FILENAME_RE.search(disposition)
    return {
        "status": "file",
        "file": {
            "filename": match.group(1) if match else None,
            "content_type": content_type,
            "size": len(content),
            "content_base64": base64.b64encode(content).decode(),
        },
    }

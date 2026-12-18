import base64
import io
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.admin.models import CHANGE, LogEntry
from django.contrib.auth.models import User
from django.test import Client
from library.models import Book, Chapter, Gadget, Review
from PIL import Image

from .conftest import McpCall, make_staff

pytestmark = pytest.mark.django_db


def b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


def png_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (2, 2), "red").save(buffer, format="PNG")
    return buffer.getvalue()


def test_create_with_inlines(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    result = call_tool(
        super_client,
        "create_library_book",
        {
            "data": {"title": "Inline Book", "author": library_data["ana"].pk},
            "inlines": {"chapters": [{"number": 1, "title": "One"}, {"number": 2, "title": "Two"}]},
        },
    )
    assert result["isError"] is False, result
    book = Book.objects.get(title="Inline Book")
    assert list(book.chapters.values_list("title", flat=True)) == ["One", "Two"]
    assert "chapter" in str(result["structuredContent"]["change_message"])


def test_update_inlines_add_change_delete(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    first = book.chapters.create(number=1, title="Old")
    second = book.chapters.create(number=2, title="Gone")
    third = book.chapters.create(number=3, title="Same")
    result = call_tool(
        super_client,
        "update_library_book",
        {
            "pk": book.pk,
            "inlines": {
                "chapters": [
                    {"pk": first.pk, "title": "New"},
                    {"pk": second.pk, "DELETE": True},
                    {"number": 4, "title": "Added"},
                ]
            },
        },
    )
    assert result["isError"] is False, result
    assert list(book.chapters.values_list("number", "title")) == [(1, "New"), (3, "Same"), (4, "Added")]
    assert Chapter.objects.get(pk=third.pk).title == "Same"
    entry = LogEntry.objects.get(object_id=str(book.pk), action_flag=CHANGE)
    message = entry.get_change_message()
    assert "Added chapter" in message
    assert "Deleted chapter" in message


def test_inline_errors_and_unknown_rows(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    bad = call_tool(
        super_client, "update_library_book", {"pk": book.pk, "inlines": {"chapters": [{"title": "x"}]}}
    )
    assert bad["isError"] is True
    assert bad["structuredContent"]["details"]["inlines"]["chapters"]["rows"][0]["number"]
    for inlines in ({"chapters": [{"pk": 999, "title": "x"}]}, {"nope": []}, {"chapters": [{"bogus": 1}]}):
        result = call_tool(super_client, "update_library_book", {"pk": book.pk, "inlines": inlines})
        assert result["isError"] is True
    assert not book.chapters.exists()


def test_inline_permissions(client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    client.force_login(make_staff("editor", "change_book", "view_book", "view_chapter", "view_author"))
    book = library_data["cheap"]
    chapter = book.chapters.create(number=1, title="Locked")
    result = call_tool(
        client,
        "update_library_book",
        {
            "pk": book.pk,
            "inlines": {"chapters": [{"pk": chapter.pk, "title": "Changed"}, {"number": 2, "title": "N"}]},
        },
    )
    assert list(book.chapters.values_list("title", flat=True)) == ["Locked"]
    result = call_tool(
        client,
        "update_library_book",
        {"pk": book.pk, "inlines": {"chapters": [{"pk": chapter.pk, "DELETE": True}]}},
    )
    assert result["isError"] is True
    assert book.chapters.count() == 1


def test_file_upload_and_clear(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    book = library_data["cheap"]
    result = call_tool(
        super_client,
        "update_library_book",
        {"pk": book.pk, "data": {"cover": {"filename": "cover.txt", "content": b64(b"fictitious cover")}}},
    )
    assert result["isError"] is False, result
    book.refresh_from_db()
    assert book.cover.name.startswith("covers/cover")
    with book.cover.open("rb") as cover:
        assert cover.read() == b"fictitious cover"

    untouched = call_tool(super_client, "update_library_book", {"pk": book.pk, "data": {"price": "11"}})
    assert untouched["isError"] is False
    book.refresh_from_db()
    assert book.cover.name.startswith("covers/cover")
    cleared = call_tool(super_client, "update_library_book", {"pk": book.pk, "data": {"cover": None}})
    assert cleared["isError"] is False
    book.refresh_from_db()
    assert not book.cover


def test_invalid_upload(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    for value in ({"filename": "x.txt", "content": "***"}, "plain"):
        result = call_tool(
            super_client, "update_library_book", {"pk": library_data["cheap"].pk, "data": {"cover": value}}
        )
        assert result["isError"] is True


def gadget_data(library_data: dict[str, Any]) -> dict[str, Any]:
    return {
        "name": "Widget",
        "code": "ABC-123",
        "slug": "widget",
        "email": "widget@example.com",
        "website": "https://example.com/widget",
        "uuid": "12345678-1234-5678-1234-567812345678",
        "quantity": 3,
        "serial": 9_000_000_000,
        "weight": 1.5,
        "price": "12.34",
        "active": False,
        "certified": None,
        "release_date": "2026-02-03",
        "launched_at": "2026-02-03T04:05:06",
        "alarm": "07:30:00",
        "warranty": "P1DT2H",
        "specs": {"color": "blue", "ports": [1, 2]},
        "photo": {"filename": "photo.png", "content": b64(png_bytes())},
        "manual": {
            "filename": "manual.pdf",
            "content": b64(b"%PDF-fictitious"),
            "content_type": "application/pdf",
        },
        "ip_address": "10.0.0.1",
        "size": 2,
        "category": "toy",
        "maker": library_data["ana"].pk,
        "tags": [library_data["fiction"].pk],
    }


def test_create_gadget_with_every_field_type(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(super_client, "create_library_gadget", {"data": gadget_data(library_data)})
    assert result["isError"] is False, result
    gadget = Gadget.objects.get()
    assert str(gadget.uuid) == "12345678-1234-5678-1234-567812345678"
    assert gadget.price == Decimal("12.34")
    assert gadget.active is False
    assert gadget.certified is None
    assert gadget.warranty.total_seconds() == 26 * 3600
    assert gadget.specs == {"color": "blue", "ports": [1, 2]}
    assert gadget.photo.width == 2
    assert gadget.size == 2
    assert list(gadget.tags.all()) == [library_data["fiction"]]
    fetched = call_tool(super_client, "get_object", {"model": "library.gadget", "pk": gadget.pk})
    fields = fetched["structuredContent"]["fields"]
    assert fields["warranty"] == 26 * 3600
    assert fields["photo"].startswith("photos/photo")
    assert fields["specs"] == {"color": "blue", "ports": [1, 2]}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("code", "abc"),
        ("quantity", 11),
        ("price", "12345.6"),
        ("photo", {"filename": "x.png", "content": "eA=="}),
    ],
)
def test_gadget_validation(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], field: str, value: Any
) -> None:
    data = {**gadget_data(library_data), field: value}
    result = call_tool(super_client, "create_library_gadget", {"data": data})
    assert result["isError"] is True
    assert field in result["structuredContent"]["details"]["form"]


def test_action_intermediate_page_then_confirm(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    pks = [library_data["cheap"].pk]
    page = call_tool(
        super_client, "run_action", {"model": "library.book", "action": "apply_discount", "pks": pks}
    )
    data = page["structuredContent"]
    assert data["status"] == "page"
    assert "Apply a discount to 1 books" in data["page"]["text"]
    assert {"name": "percent", "type": "number", "value": "10"} in data["page"]["form_fields"]
    assert Book.objects.get(pk=pks[0]).price == Decimal("10.00")
    done = call_tool(
        super_client,
        "run_action",
        {
            "model": "library.book",
            "action": "apply_discount",
            "pks": pks,
            "confirm": True,
            "form_data": {"percent": 50},
        },
    )
    assert done["structuredContent"]["status"] == "done"
    assert done["structuredContent"]["messages"][0]["message"] == "Discount applied to 1 books."
    assert Book.objects.get(pk=pks[0]).price == Decimal("5.00")


def test_delete_selected_two_steps(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    args = {"model": "library.book", "action": "delete_selected", "pks": [library_data["cheap"].pk]}
    preview = call_tool(super_client, "run_action", args)
    assert preview["structuredContent"]["status"] == "page"
    assert "Alpha Book" in preview["structuredContent"]["page"]["text"]
    assert Book.objects.filter(pk=library_data["cheap"].pk).exists()
    done = call_tool(super_client, "run_action", {**args, "confirm": True})
    assert done["structuredContent"]["status"] == "done"
    assert not Book.objects.filter(pk=library_data["cheap"].pk).exists()


def test_delete_selected_protected(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    args = {
        "model": "library.book",
        "action": "delete_selected",
        "pks": [library_data["reviewed"].pk],
        "confirm": True,
    }
    result = call_tool(super_client, "run_action", args)
    assert result["structuredContent"]["status"] == "page"
    assert "protected" in result["structuredContent"]["page"]["text"].lower()
    assert Review.objects.exists()


def test_action_returning_a_file(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    pks = [library_data["cheap"].pk, library_data["pricey"].pk]
    result = call_tool(
        super_client, "run_action", {"model": "library.book", "action": "export_report", "pks": pks}
    )
    file = result["structuredContent"]["file"]
    assert result["structuredContent"]["status"] == "file"
    assert file["filename"] == "books.csv"
    assert file["content_type"] == "text/csv"
    assert base64.b64decode(file["content_base64"]).decode().startswith("id,title\n")


def test_action_response_size_limit(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], settings
) -> None:
    settings.DJANGO_ADMIN_MCP = {"MAX_RESPONSE_BYTES": 5}
    result = call_tool(
        super_client,
        "run_action",
        {"model": "library.book", "action": "export_report", "pks": [library_data["cheap"].pk]},
    )
    assert result["isError"] is True


def test_run_action_permissions_and_missing(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    client.force_login(make_staff("deleter", "view_book", "delete_book"))
    result = call_tool(
        client,
        "run_action",
        {"model": "library.book", "action": "mark_published", "pks": [library_data["cheap"].pk]},
    )
    assert "Unknown action" in result["structuredContent"]["error"]
    result = call_tool(
        client, "run_action", {"model": "library.book", "action": "delete_selected", "pks": [9999]}
    )
    assert result["isError"] is True


def test_run_action_messages(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    pks = [library_data["cheap"].pk, library_data["reviewed"].pk]
    result = call_tool(
        super_client, "run_action", {"model": "library.book", "action": "mark_published", "pks": pks}
    )
    assert result["structuredContent"]["messages"] == [{"level": "success", "message": "2 books published."}]
    assert Book.objects.filter(status="published").count() == 3


def test_autocomplete_uses_admin_autocomplete_view(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    result = call_tool(
        super_client, "autocomplete", {"model": "library.book", "field": "author", "term": "Bru"}
    )
    assert result["structuredContent"] == {
        "results": [{"id": str(library_data["bruno"].pk), "text": "Bruno Ficticio"}],
        "more": False,
    }


def test_autocomplete_other_relations(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    tags = call_tool(super_client, "autocomplete", {"model": "library.book", "field": "tags", "term": "fic"})
    assert tags["structuredContent"]["results"] == [
        {"id": str(library_data["fiction"].pk), "text": "fiction"}
    ]
    raw = call_tool(super_client, "autocomplete", {"model": "library.review", "field": "book"})
    assert len(raw["structuredContent"]["results"]) == 3
    bad = call_tool(super_client, "autocomplete", {"model": "library.book", "field": "title"})
    assert bad["isError"] is True


def test_autocomplete_requires_view_on_remote(
    client: Client, call_tool: McpCall, library_data: dict[str, Any]
) -> None:
    client.force_login(make_staff("adder", "add_book"))
    result = call_tool(client, "autocomplete", {"model": "library.book", "field": "author", "term": ""})
    assert result["isError"] is True


def test_bulk_edit(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    cheap, pricey = library_data["cheap"], library_data["pricey"]
    result = call_tool(
        super_client,
        "bulk_edit_library_book",
        {"rows": [{"pk": cheap.pk, "status": "published"}, {"pk": pricey.pk, "price": "150.00"}]},
    )
    assert result["isError"] is False, result
    assert result["structuredContent"]["changed"] == [cheap.pk]
    cheap.refresh_from_db()
    assert cheap.status == "published"
    assert cheap.price == Decimal("10.00")
    assert LogEntry.objects.filter(object_id=str(cheap.pk), action_flag=CHANGE).count() == 1


@pytest.mark.parametrize(
    "rows", [[{"pk": 9999, "status": "draft"}], [{"pk": 1, "title": "x"}], [{"pk": 1, "status": "nope"}]]
)
def test_bulk_edit_errors(
    super_client: Client, call_tool: McpCall, library_data: dict[str, Any], rows
) -> None:
    rows = [{**row, "pk": library_data["cheap"].pk if row["pk"] == 1 else row["pk"]} for row in rows]
    result = call_tool(super_client, "bulk_edit_library_book", {"rows": rows})
    assert result["isError"] is True


def test_save_as_new(super_client: Client, call_tool: McpCall, library_data: dict[str, Any]) -> None:
    book = library_data["cheap"]
    book.chapters.create(number=1, title="Copied")
    result = call_tool(
        super_client,
        "update_library_book",
        {"pk": book.pk, "save_as_new": True, "data": {"title": "Alpha Copy"}},
    )
    assert result["isError"] is False, result
    copy = Book.objects.get(pk=result["structuredContent"]["pk"])
    assert copy.pk != book.pk
    assert copy.title == "Alpha Copy"
    assert list(copy.tags.all()) == [library_data["fiction"]]
    assert list(copy.chapters.values_list("title", flat=True)) == ["Copied"]
    assert book.chapters.count() == 1
    assert result["structuredContent"]["created"] is True


def test_change_password(super_client: Client, call_tool: McpCall) -> None:
    user = User.objects.create_user("target", password="old-fictitious")  # noqa: S106
    new = "N3w-fictitious-pass"
    result = call_tool(
        super_client,
        "change_password",
        {"model": "auth.user", "pk": user.pk, "password1": new, "password2": new},
    )
    assert result["isError"] is False, result
    user.refresh_from_db()
    assert user.check_password(new)
    mismatch = call_tool(
        super_client,
        "change_password",
        {"model": "auth.user", "pk": user.pk, "password1": new, "password2": "x"},
    )
    assert mismatch["isError"] is True
    disabled = call_tool(
        super_client, "change_password", {"model": "auth.user", "pk": user.pk, "usable_password": False}
    )
    assert disabled["structuredContent"]["usable_password"] is False
    not_user = call_tool(super_client, "change_password", {"model": "library.book", "pk": 1})
    assert not_user["isError"] is True

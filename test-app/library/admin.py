from decimal import Decimal
from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from .models import Author, Book, Chapter, Gadget, Review, Tag

EXPENSIVE_PRICE = 100


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "email")
    search_fields = ("name",)
    ordering = ("name",)


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    search_fields = ("name",)


class ChapterInline(admin.TabularInline):  # type: ignore[type-arg]
    model = Chapter
    extra = 0


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("title", "author", "status", "price", "is_expensive")
    list_editable = ("status", "price")
    list_filter = ("status", "author")
    search_fields = ("title", "author__name")
    readonly_fields = ("internal_code",)
    ordering = ("title",)
    date_hierarchy = "published_at"
    autocomplete_fields = ("author",)
    prepopulated_fields = {"slug": ("title",)}  # noqa: RUF012
    save_as = True
    inlines = (ChapterInline,)
    actions = ("mark_published", "export_report", "apply_discount")

    @admin.display(boolean=True, description="Expensive")
    def is_expensive(self, obj: Book) -> bool:
        return obj.price >= EXPENSIVE_PRICE

    @admin.action(description="Mark selected books as published", permissions=["change"])
    def mark_published(self, request: HttpRequest, queryset: QuerySet[Book]) -> None:
        updated = queryset.update(status=Book.Status.PUBLISHED)
        self.message_user(request, f"{updated} books published.", messages.SUCCESS)

    @admin.action(description="Export report")
    def export_report(self, request: HttpRequest, queryset: QuerySet[Book]) -> HttpResponse:
        rows = "\n".join(f"{book.pk},{book.title}" for book in queryset.order_by("pk"))
        response = HttpResponse(f"id,title\n{rows}\n", content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="books.csv"'
        return response

    @admin.action(description="Apply a discount", permissions=["change"])
    def apply_discount(self, request: HttpRequest, queryset: QuerySet[Book]) -> HttpResponse | None:
        if request.POST.get("post"):
            factor = 1 - Decimal(request.POST.get("percent", "0")) / 100
            for book in queryset:
                book.price = (book.price * factor).quantize(Decimal("0.01"))
                book.save(update_fields=["price"])

            self.message_user(request, f"Discount applied to {queryset.count()} books.")
            return None

        return TemplateResponse(
            request, "library/discount.html", {**self.admin_site.each_context(request), "queryset": queryset}
        )

    def save_model(self, request: HttpRequest, obj: Book, form: Any, change: bool) -> None:  # noqa: FBT001
        if not change:
            obj.created_by = request.user  # type: ignore[assignment]

        super().save_model(request, obj, form, change)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("book", "rating")
    raw_id_fields = ("book",)


@admin.register(Gadget)
class GadgetAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "code", "quantity")


restricted_site = admin.AdminSite(name="restricted")
restricted_site.register(Author, AuthorAdmin)

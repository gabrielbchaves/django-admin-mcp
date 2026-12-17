from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse

from .models import Author, Book, Review, Tag

EXPENSIVE_PRICE = 100


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "email")
    search_fields = ("name",)


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    search_fields = ("name",)


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("title", "author", "status", "price", "is_expensive")
    list_filter = ("status", "author")
    search_fields = ("title", "author__name")
    readonly_fields = ("internal_code",)
    ordering = ("title",)
    actions = ("mark_published", "export_report")

    @admin.display(boolean=True, description="Expensive")
    def is_expensive(self, obj: Book) -> bool:
        return obj.price >= EXPENSIVE_PRICE

    @admin.action(description="Mark selected books as published", permissions=["change"])
    def mark_published(self, request: HttpRequest, queryset: QuerySet[Book]) -> None:
        updated = queryset.update(status=Book.Status.PUBLISHED)
        self.message_user(request, f"{updated} books published.", messages.SUCCESS)

    @admin.action(description="Export report")
    def export_report(self, request: HttpRequest, queryset: QuerySet[Book]) -> HttpResponse:
        return HttpResponse("report", content_type="text/plain")

    def save_model(self, request: HttpRequest, obj: Book, form: Any, change: bool) -> None:  # noqa: FBT001
        if not change:
            obj.created_by = request.user  # type: ignore[assignment]

        super().save_model(request, obj, form, change)


@admin.register(Review)
class ReviewAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("book", "rating")


restricted_site = admin.AdminSite(name="restricted")
restricted_site.register(Author, AuthorAdmin)

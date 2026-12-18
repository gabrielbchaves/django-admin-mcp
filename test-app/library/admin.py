from decimal import Decimal
from typing import Any

from django.contrib import admin, messages
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

from .models import AuditEvent, Author, Book, Chapter, Gadget, Note, Review, Tag

EXPENSIVE_PRICE = 100
GOOD_RATING = 4


class InitialFilter(admin.SimpleListFilter):
    title = "initial"
    parameter_name = "initial"
    mcp_static_choices = False

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        names = model_admin.get_queryset(request).values_list("name", flat=True)
        return [(letter, letter) for letter in sorted({name[:1].upper() for name in names if name})]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Author]) -> QuerySet[Author]:
        return queryset.filter(name__istartswith=self.value()) if self.value() else queryset


class RatingBandFilter(admin.SimpleListFilter):
    title = "rating band"
    parameter_name = "band"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("high", "4 or more"), ("low", "3 or less")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Review]) -> QuerySet[Review]:
        if self.value() == "high":
            return queryset.filter(rating__gte=GOOD_RATING)

        if self.value() == "low":
            return queryset.filter(rating__lt=GOOD_RATING)

        return queryset


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "email")
    list_filter = (InitialFilter,)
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
    list_display = ("title", "author", "status", "price", "is_expensive", "chapter_count")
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
    actions = ("mark_published", "export_report", "apply_discount", "archive")

    @admin.display(boolean=True, description="Expensive")
    def is_expensive(self, obj: Book) -> bool:
        return obj.price >= EXPENSIVE_PRICE

    @admin.action(description="Mark selected books as published", permissions=["change"])
    def mark_published(self, request: HttpRequest, queryset: QuerySet[Book]) -> None:
        updated = queryset.update(status=Book.Status.PUBLISHED)
        self.message_user(request, f"{updated} books published.", messages.SUCCESS)

    @admin.display(description="Chapters")
    def chapter_count(self, obj: Book) -> int:
        return obj.chapters.count()

    @admin.action(description="Archive selected %(verbose_name_plural)s", permissions=["change"])
    def archive(self, request: HttpRequest, queryset: QuerySet[Book]) -> None:
        self.message_user(request, f"{queryset.count()} books archived.")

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
    list_filter = (("rating", admin.AllValuesFieldListFilter), RatingBandFilter)
    raw_id_fields = ("book",)


@admin.register(Gadget)
class GadgetAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("name", "code", "quantity")


@admin.register(Note)
class NoteAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("__str__", "target", "priority", "is_urgent")
    list_filter = ("priority", ("content_type", admin.RelatedOnlyFieldListFilter))
    search_fields = ("text", "=object_id")

    @admin.display(boolean=True, description="Urgent?", ordering="priority")
    def is_urgent(self, obj: Note) -> bool:
        return obj.priority == Note.Priority.HIGH


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):  # type: ignore[type-arg]
    list_display = ("kind", "actor", "happened_at")
    list_filter = ("kind",)
    date_hierarchy = "happened_at"
    search_fields = ("actor__name",)
    search_help_text = "Search by the actor name."

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: AuditEvent | None = None) -> bool:
        return False


restricted_site = admin.AdminSite(name="restricted")
restricted_site.register(Author, AuthorAdmin)

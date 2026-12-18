import uuid

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models


class Author(models.Model):
    name = models.CharField(max_length=100)
    email = models.EmailField(blank=True)

    def __str__(self) -> str:
        return self.name


class Tag(models.Model):
    name = models.CharField(max_length=50, unique=True)

    def __str__(self) -> str:
        return self.name


class Book(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        PUBLISHED = "published", "Published"

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=50, blank=True)
    author = models.ForeignKey(Author, on_delete=models.CASCADE, related_name="books")
    tags = models.ManyToManyField(Tag, blank=True)
    status = models.CharField(max_length=20, choices=Status, default=Status.DRAFT)
    price = models.DecimalField(max_digits=8, decimal_places=2, default=0)
    published_at = models.DateTimeField(null=True, blank=True)
    cover = models.FileField(upload_to="covers/", blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, editable=False
    )
    internal_code = models.CharField(max_length=20, blank=True)

    def __str__(self) -> str:
        return self.title

    def get_absolute_url(self) -> str:
        return f"/books/{self.pk}/"


class Chapter(models.Model):
    book = models.ForeignKey(Book, on_delete=models.CASCADE, related_name="chapters")
    number = models.PositiveSmallIntegerField()
    title = models.CharField(max_length=100)

    class Meta:
        ordering = ("number",)
        unique_together = (("book", "number"),)

    def __str__(self) -> str:
        return f"{self.number}. {self.title}"


class Review(models.Model):
    book = models.ForeignKey(Book, on_delete=models.PROTECT, related_name="reviews")
    rating = models.PositiveSmallIntegerField()

    def __str__(self) -> str:
        return f"{self.book} ({self.rating})"


class Gadget(models.Model):
    class Category(models.TextChoices):
        TOOL = "tool", "Tool"
        TOY = "toy", "Toy"

    name = models.CharField(max_length=50, help_text="Display name.")
    code = models.CharField(max_length=7, validators=[RegexValidator(r"^[A-Z]{3}-\d{3}\Z")])
    description = models.TextField(blank=True)
    slug = models.SlugField()
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    uuid = models.UUIDField(default=uuid.uuid4)
    quantity = models.IntegerField(validators=[MinValueValidator(1), MaxValueValidator(10)])
    stock = models.PositiveIntegerField(default=0)
    serial = models.BigIntegerField(null=True, blank=True)
    weight = models.FloatField(null=True, blank=True)
    price = models.DecimalField(max_digits=6, decimal_places=2)
    active = models.BooleanField(default=True)
    certified = models.BooleanField(null=True, blank=True)
    release_date = models.DateField(null=True, blank=True)
    launched_at = models.DateTimeField(null=True, blank=True)
    alarm = models.TimeField(null=True, blank=True)
    warranty = models.DurationField(null=True, blank=True)
    specs = models.JSONField(default=dict, blank=True)
    manual = models.FileField(upload_to="manuals/", blank=True)
    photo = models.ImageField(upload_to="photos/", blank=True)
    ip_address = models.GenericIPAddressField(protocol="IPv4", null=True, blank=True)
    size = models.IntegerField(choices=[(1, "Small"), (2, "Large")], default=1)
    category = models.CharField(max_length=10, choices=Category, default=Category.TOOL)
    maker = models.ForeignKey(Author, on_delete=models.SET_NULL, null=True, blank=True)
    tags = models.ManyToManyField(Tag, blank=True)

    def __str__(self) -> str:
        return self.name


class Note(models.Model):
    """A free-form note attached to any object of the library."""

    class Priority(models.TextChoices):
        LOW = "low", "Low priority"
        HIGH = "high", "High priority"

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, verbose_name="attached to type")
    object_id = models.PositiveBigIntegerField(verbose_name="attached to id")
    target = GenericForeignKey("content_type", "object_id")
    text = models.TextField(help_text="Markdown is allowed.")
    priority = models.CharField(max_length=10, choices=Priority, help_text="How urgent the note is.")

    class Meta:
        verbose_name = "note"
        verbose_name_plural = "notes"
        ordering = ("-id",)

    def __str__(self) -> str:
        return self.text[:30]


class AuditEvent(models.Model):
    """An immutable audit trail entry, recorded by the application."""

    class Kind(models.TextChoices):
        LOGIN = "login", "Login"
        EXPORT = "export", "Data export"

    kind = models.CharField(max_length=10, choices=Kind, verbose_name="event kind")
    actor = models.ForeignKey(Author, on_delete=models.PROTECT, help_text="Who triggered the event.")
    happened_at = models.DateTimeField(verbose_name="happened at")
    details = models.JSONField(default=dict, blank=True)

    class Meta:
        verbose_name = "audit event"
        verbose_name_plural = "audit events"
        ordering = ("-happened_at",)
        constraints = (models.UniqueConstraint(fields=("actor", "happened_at"), name="unique_actor_moment"),)

    def __str__(self) -> str:
        return f"{self.get_kind_display()} by {self.actor}"

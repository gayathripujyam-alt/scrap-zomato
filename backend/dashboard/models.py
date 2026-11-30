import uuid
from django.db import models
from django.utils import timezone


class ExtractionStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    DISCOVERED_URLS = "discovered_urls", "Discovered URLs"
    SCRAPING = "scraping", "Scraping"
    SUCCESS = "success", "Success"
    FAILED = "failed", "Failed"


class ExtractionJob(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, unique=True, db_index=True)
    city = models.CharField(max_length=120, db_index=True)
    location = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.PENDING,
        db_index=True,
    )
    urls_discovered = models.PositiveIntegerField(default=0)
    urls_scraped = models.PositiveIntegerField(default=0)
    reviews_scraped = models.PositiveIntegerField(default=0)
    error_message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-id"]


class DiscoveredURL(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=120, db_index=True)
    url = models.URLField(max_length=1200, db_index=True)
    source = models.CharField(max_length=32, default="discovery")  # discovery | manual_input
    status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.DISCOVERED_URLS,
        db_index=True,
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        unique_together = ("request_id", "url")
        ordering = ["id"]


class QueueItem(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=120, db_index=True)
    page_url = models.URLField(max_length=1200, db_index=True)
    max_review_pages = models.IntegerField(default=0)  # 0 => all available review pages (100 to 50,000+)
    queue_status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.DISCOVERED_URLS,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=0)
    retry_attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(fields=["request_id", "queue_status"]),
            models.Index(fields=["queue_status", "id"]),
        ]


class FailedItem(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    city = models.CharField(max_length=120, db_index=True)
    page_url = models.URLField(max_length=1200, db_index=True)
    status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.FAILED,
        db_index=True,
    )
    attempts = models.PositiveIntegerField(default=1)
    retry_attempts = models.PositiveIntegerField(default=0)
    error_reason = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)


class Restaurant(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    zomato_restaurant_id = models.CharField(max_length=64, blank=True, default="", db_index=True)
    url = models.URLField(max_length=1200, db_index=True)
    name = models.CharField(max_length=255, blank=True, default="")
    city = models.CharField(max_length=120, db_index=True)
    location = models.CharField(max_length=255, blank=True, default="")
    address = models.TextField(blank=True, default="")
    phone_numbers = models.CharField(max_length=255, blank=True, default="")
    timing = models.CharField(max_length=255, blank=True, default="")
    cuisines = models.CharField(max_length=500, blank=True, default="")
    cost_for_two = models.CharField(max_length=100, blank=True, default="")
    aggregate_rating = models.CharField(max_length=32, blank=True, default="")
    rating = models.CharField(max_length=32, blank=True, default="")
    delivery_rating = models.CharField(max_length=32, blank=True, default="")
    votes = models.PositiveIntegerField(default=0)
    review_count = models.PositiveIntegerField(default=0)
    extraction_status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.SUCCESS,
        db_index=True,
    )
    scraped_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        unique_together = ("request_id", "url")
        ordering = ["-id"]


class RestaurantReview(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    restaurant = models.ForeignKey(Restaurant, on_delete=models.CASCADE, related_name="reviews")
    reviewer_name = models.CharField(max_length=255, blank=True, default="")
    rating = models.CharField(max_length=32, blank=True, default="")
    review_text = models.TextField(blank=True, default="")
    review_date = models.CharField(max_length=100, blank=True, default="")
    page_number = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        indexes = [
            models.Index(fields=["request_id", "restaurant"]),
        ]


class ExtractionLog(models.Model):
    uuid = models.UUIDField(default=uuid.uuid4, editable=False, unique=True, db_index=True)
    request_id = models.CharField(max_length=100, db_index=True)
    stage = models.CharField(max_length=64, db_index=True)  # discovery | detail_scrape | reviews | auth
    status = models.CharField(
        max_length=32,
        choices=ExtractionStatus.choices,
        default=ExtractionStatus.PENDING,
        db_index=True,
    )
    url = models.URLField(max_length=1200, blank=True, default="")
    message = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-id"]

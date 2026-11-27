from django.contrib import admin
from django.contrib.admin import AdminSite
from django.utils.html import format_html

from .models import (
    DiscoveredURL,
    ExtractionJob,
    ExtractionLog,
    FailedItem,
    QueueItem,
    Restaurant,
    RestaurantReview,
)


def _restaurant_str(self):
    name = (self.name or "").strip() or "Unnamed Restaurant"
    return f"{name} (ID: {self.pk})"


Restaurant.__str__ = _restaurant_str


class ScraperAdminSite(AdminSite):
    site_header = "Zomato Scraper Admin"
    site_title = "Zomato Scraper Admin"
    index_title = "DASHBOARD"

    _ALLOWED_ORDER = {
        "Restaurant": 1,
        "ExtractionLog": 2,
        "FailedItem": 3,
        "RestaurantReview": 4,
    }

    def get_app_list(self, request, app_label=None):
        app_list = super().get_app_list(request, app_label=app_label)
        filtered_apps = []
        for app in app_list:
            models = [
                m for m in app.get("models", [])
                if m.get("object_name") in self._ALLOWED_ORDER
            ]
            if models:
                models.sort(key=lambda m: self._ALLOWED_ORDER.get(m.get("object_name"), 99))
                app_copy = dict(app)
                app_copy["models"] = models
                filtered_apps.append(app_copy)
        return filtered_apps


scraper_admin_site = ScraperAdminSite(name="scraper_admin")


@admin.register(Restaurant, site=scraper_admin_site)
class RestaurantAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "request_id",
        "name",
        "city",
        "location",
        "aggregate_rating",
        "review_count",
        "extraction_status",
        "scraped_at",
    )
    search_fields = ("id", "request_id", "name", "city", "location", "address", "url")
    list_filter = ("request_id", "city", "extraction_status")


@admin.register(ExtractionLog, site=scraper_admin_site)
class ExtractionLogAdmin(admin.ModelAdmin):
    list_display = (
        "created_at",
        "request_id",
        "stage",
        "status_label",
        "scraping_data",
        "url",
    )
    search_fields = ("request_id", "stage", "status", "message", "url")
    list_filter = ("request_id", "status", "stage")

    @admin.display(description="Status", ordering="status")
    def status_label(self, obj):
        raw = (obj.status or "").strip().lower()
        if raw in ("success", "completed", "ok"):
            label = "Success"
            color = "#16a34a"
        elif raw in ("failed", "failure", "error"):
            label = "Failure"
            color = "#dc2626"
        else:
            label = "Pending"
            color = "#d97706"
        return format_html(
            '<span style="font-weight:700;color:{};">{}</span>',
            color,
            label,
        )

    @admin.display(description="Scraping Data", ordering="message")
    def scraping_data(self, obj):
        return obj.message


ExtractionLog._meta.verbose_name = "Log"
ExtractionLog._meta.verbose_name_plural = "Logs"


@admin.register(FailedItem, site=scraper_admin_site)
class FailedItemAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "request_id",
        "city",
        "page_url",
        "attempts",
        "retry_attempts",
        "error_reason",
        "updated_at",
    )
    search_fields = ("request_id", "city", "page_url", "error_reason")
    list_filter = ("request_id", "city", "status")


FailedItem._meta.verbose_name = "Failed"
FailedItem._meta.verbose_name_plural = "Failed"


@admin.register(RestaurantReview, site=scraper_admin_site)
class RestaurantReviewAdmin(admin.ModelAdmin):
    list_display = (
        "id",
        "request_id",
        "restaurant_details",
        "reviewer_name",
        "rating",
        "page_number",
        "review_text",
        "created_at",
    )
    search_fields = (
        "request_id",
        "restaurant__id",
        "restaurant__name",
        "reviewer_name",
        "review_text",
    )
    list_filter = ("request_id", "page_number", "rating")
    list_select_related = ("restaurant",)

    @admin.display(description="Restaurant", ordering="restaurant__name")
    def restaurant_details(self, obj):
        if not obj.restaurant:
            return "-"
        r_name = (obj.restaurant.name or "").strip() or "Unnamed Restaurant"
        return f"{r_name} (ID: {obj.restaurant.id})"


RestaurantReview._meta.verbose_name = "Review"
RestaurantReview._meta.verbose_name_plural = "Reviews"

for unused_model in (DiscoveredURL, ExtractionJob, QueueItem):
    if scraper_admin_site.is_registered(unused_model):
        scraper_admin_site.unregister(unused_model)

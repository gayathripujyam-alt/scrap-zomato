from django.urls import include, path
from dashboard.admin import scraper_admin_site

urlpatterns = [
    path("admin/", scraper_admin_site.urls),
    path("", include("dashboard.api_urls")),
]

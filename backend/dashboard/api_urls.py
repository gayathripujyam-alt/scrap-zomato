from django.urls import path
from . import api_views

urlpatterns = [
    path("api/health/", api_views.health_view, name="health"),
    path("api/locations/", api_views.locations_view, name="locations"),
    path("api/location-data/", api_views.location_data_view, name="location_data"),
    path("api/extract/", api_views.start_city_extract_view, name="start_city_extract"),
    path("api/extract-all/", api_views.start_all_cities_extract_view, name="start_all_cities_extract"),
    path("api/extract-urls/", api_views.start_urls_extract_view, name="start_urls_extract"),
    path("api/tables/<str:request_id>/", api_views.tables_by_request_view, name="tables_by_request"),
    path("api/auth/google/", api_views.google_login_view, name="google_login"),
    path("api/auth/logout/", api_views.logout_view, name="logout"),
    path("api/auth/session/", api_views.session_status_view, name="session_status"),
]

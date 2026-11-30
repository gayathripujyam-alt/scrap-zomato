from django.urls import path
from . import auth_views, views

urlpatterns = [
    path("api/health/", views.health_view, name="health"),
    path("api/locations/", views.locations_view, name="locations"),
    path("api/location-data/", views.location_data_view, name="location_data"),
    path("api/extract/", views.start_city_extract_view, name="start_city_extract"),
    path("api/extract-all/", views.start_all_cities_extract_view, name="start_all_cities_extract"),
    path("api/extract-urls/", views.start_urls_extract_view, name="start_urls_extract"),
    path("api/tables/<str:request_id>/", views.tables_by_request_view, name="tables_by_request"),
    path("api/auth/google/", auth_views.google_login_view, name="google_login"),
    path("api/auth/login/", auth_views.manual_login_view, name="manual_login"),
    path("api/auth/register/", auth_views.manual_register_view, name="manual_register"),
    path("api/auth/logout/", auth_views.logout_view, name="logout"),
    path("api/auth/session/", auth_views.session_status_view, name="session_status"),
]

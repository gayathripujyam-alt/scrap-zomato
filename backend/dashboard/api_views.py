import json
import os
import uuid
import requests
from datetime import datetime
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.models import User
from django.db.models import Q
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from .locations import CITY_SEARCH_ALIASES, ZOMATO_CITY_LOCATIONS, clean_city_name
from .models import (
    DiscoveredURL,
    ExtractionJob,
    ExtractionLog,
    ExtractionStatus,
    FailedItem,
    QueueItem,
    Restaurant,
    RestaurantReview,
)

# Import Celery tasks from worker package
from worker.tasks import discover_city_urls_task

GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")


def _new_request_id() -> str:
    return f"{datetime.utcnow().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"


def _verify_google_id_token(id_token: str) -> dict:
    resp = requests.get("https://oauth2.googleapis.com/tokeninfo", params={"id_token": id_token}, timeout=10)
    if resp.status_code != 200:
        raise ValueError("Invalid Google ID token")
    payload = resp.json()
    if GOOGLE_CLIENT_ID and payload.get("aud") != GOOGLE_CLIENT_ID:
        raise ValueError("Google token audience mismatch")
    if not payload.get("email"):
        raise ValueError("Google token missing email")
    return payload


@require_GET
def health_view(request):
    return JsonResponse(
        {
            "ok": True,
            "database": "scraper",
            "restaurants_count": Restaurant.objects.count(),
            "reviews_count": RestaurantReview.objects.count(),
            "logs_count": ExtractionLog.objects.count(),
        }
    )


@require_GET
def locations_view(request):
    items = []
    for label in ZOMATO_CITY_LOCATIONS:
        city_name = clean_city_name(label)
        aliases = CITY_SEARCH_ALIASES.get(city_name, [city_name])
        q_filter = Q()
        for a in aliases:
            q_filter |= Q(city__iexact=a)
        count = Restaurant.objects.filter(q_filter).count()
        items.append(
            {
                "label": label,
                "location": city_name,
                "city": city_name,
                "extracted_count": count,
            }
        )
    return JsonResponse({"database": "scraper", "locations": items})


@require_GET
def location_data_view(request):
    location_param = request.GET.get("location") or request.GET.get("city") or "Chennai"
    target_city = clean_city_name(location_param)
    aliases = CITY_SEARCH_ALIASES.get(target_city, [target_city])

    q_filter = Q()
    for a in aliases:
        q_filter |= Q(city__iexact=a) | Q(location__icontains=a) | Q(address__icontains=a)

    restaurants_qs = Restaurant.objects.filter(q_filter).order_by("-id")[:500]
    records = []
    for r in restaurants_qs:
        top_rev = RestaurantReview.objects.filter(restaurant=r).first()
        records.append(
            {
                "restaurant_id": r.zomato_restaurant_id or r.id,
                "request_id": r.request_id,
                "name": r.name,
                "city": r.city,
                "location": r.location,
                "address": r.address,
                "phone_numbers": r.phone_numbers,
                "timing": r.timing,
                "rating": r.rating or r.aggregate_rating,
                "aggregate_rating": r.aggregate_rating or r.rating,
                "votes": r.votes,
                "delivery_rating": r.delivery_rating,
                "reviewcount": r.review_count,
                "canonical_url": r.url,
                "reviews": (
                    [
                        {
                            "user_name": top_rev.reviewer_name or "Reviewer",
                            "rating": top_rev.rating,
                            "review_text": top_rev.review_text,
                        }
                    ]
                    if top_rev
                    else []
                ),
            }
        )

    return JsonResponse(
        {
            "database": "scraper",
            "location": target_city,
            "city": target_city,
            "count": len(records),
            "records": records,
        }
    )


@csrf_exempt
@require_POST
def start_city_extract_view(request):
    body = json.loads(request.body.decode("utf-8") or "{}")
    city = clean_city_name(body.get("city") or "Chennai")
    location = (body.get("location") or f"{city} Restaurants").strip()
    max_review_pages = int(body.get("max_review_pages", 0))
    request_id = _new_request_id()

    job = ExtractionJob.objects.create(
        request_id=request_id,
        city=city,
        location=location,
        status=ExtractionStatus.PENDING,
    )
    discover_city_urls_task.apply_async(args=[request_id, city, None, max_review_pages], queue="discovery_queue")
    return JsonResponse({"ok": True, "request_id": request_id, "uuid": str(job.uuid), "status": job.status})


@csrf_exempt
@require_POST
def start_all_cities_extract_view(request):
    body = json.loads(request.body.decode("utf-8") or "{}")
    max_review_pages = int(body.get("max_review_pages", 0))
    group_id = _new_request_id()
    queued = []

    for label in ZOMATO_CITY_LOCATIONS:
        city_name = clean_city_name(label)
        req_id = f"{group_id}-{city_name.lower().replace(' ', '-')[:24]}"
        ExtractionJob.objects.create(
            request_id=req_id,
            city=city_name,
            location=label,
            status=ExtractionStatus.PENDING,
        )
        discover_city_urls_task.apply_async(args=[req_id, city_name, None, max_review_pages], queue="discovery_queue")
        queued.append(req_id)

    return JsonResponse({"ok": True, "group_id": group_id, "total_queued": len(queued), "request_ids": queued})


@csrf_exempt
@require_POST
def start_urls_extract_view(request):
    body = json.loads(request.body.decode("utf-8") or "{}")
    city = clean_city_name(body.get("city") or "Custom")
    urls = body.get("urls") or []
    max_review_pages = int(body.get("max_review_pages", 0))
    if not urls:
        return JsonResponse({"ok": False, "error": "urls list is required"}, status=400)

    request_id = _new_request_id()
    job = ExtractionJob.objects.create(
        request_id=request_id,
        city=city,
        location=f"{city} Direct URLs",
        status=ExtractionStatus.PENDING,
    )
    discover_city_urls_task.apply_async(args=[request_id, city, urls, max_review_pages], queue="discovery_queue")
    return JsonResponse({"ok": True, "request_id": request_id, "uuid": str(job.uuid), "status": job.status})


@require_GET
def tables_by_request_view(request, request_id: str):
    return JsonResponse(
        {
            "request_id": request_id,
            "urls": list(DiscoveredURL.objects.filter(request_id=request_id).values()),
            "queues": list(QueueItem.objects.filter(request_id=request_id).values()),
            "logs": list(ExtractionLog.objects.filter(request_id=request_id).values()[:500]),
            "restaurants": list(Restaurant.objects.filter(request_id=request_id).values()),
            "reviews_count": RestaurantReview.objects.filter(request_id=request_id).count(),
            "failed": list(FailedItem.objects.filter(request_id=request_id).values()),
        }
    )


# GOOGLE AUTH ONLY
@csrf_exempt
@require_POST
def google_login_view(request):
    try:
        body = json.loads(request.body.decode("utf-8"))
        id_token = (body.get("id_token") or "").strip()
        if not id_token:
            return JsonResponse({"ok": False, "error": "id_token is required"}, status=400)

        profile = _verify_google_id_token(id_token)
        email = profile["email"].lower()
        base_username = email.split("@")[0][:140]
        username = (
            base_username
            if not User.objects.filter(username=base_username).exists()
            else f"{base_username}_{User.objects.count() + 1}"
        )

        user, created = User.objects.get_or_create(
            email=email,
            defaults={
                "username": username,
                "first_name": profile.get("given_name", ""),
                "last_name": profile.get("family_name", ""),
            },
        )
        login(request, user)
        return JsonResponse(
            {
                "ok": True,
                "auth_method": "google",
                "created": created,
                "user": {"id": user.id, "username": user.username, "email": user.email},
            }
        )
    except Exception as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)


@csrf_exempt
@require_POST
def logout_view(request):
    logout(request)
    return JsonResponse({"ok": True})


@require_GET
def session_status_view(request):
    if not request.user.is_authenticated:
        return JsonResponse({"authenticated": False, "user": None})
    return JsonResponse(
        {
            "authenticated": True,
            "user": {
                "id": request.user.id,
                "username": request.user.username,
                "email": request.user.email,
            },
        }
    )

import json
import re
import urllib.parse
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

from celery import shared_task
from django.db import transaction

from dashboard.models import (
    DiscoveredURL,
    ExtractionJob,
    ExtractionLog,
    ExtractionStatus,
    QueueItem,
)
from worker.scraper.zomato_client import (
    BASE_URL,
    LOCATION_GET_API_URL,
    LOCATION_SEARCH_API_URL,
    MAX_AUTO_RETRIES,
    OFFSET_INCREMENT,
    PAGE_INCREMENT,
    RESTAURANTS_API_URL,
    ZomatoSessionClient,
)


def log_event(request_id: str, stage: str, status: str, message: str, url: str = ""):
    ExtractionLog.objects.create(
        request_id=request_id,
        stage=stage,
        status=status,
        url=url[:1200],
        message=message,
    )


def _extract_latlums(suggestion: Dict[str, Any]) -> Tuple[Optional[float], Optional[float]]:
    lat = suggestion.get("entity_latitude")
    if lat is None or lat == 0:
        place = suggestion.get("place")
        if isinstance(place, dict):
            lat = place.get("latitude")
    lon = suggestion.get("entity_longitude")
    if lon is None or lon == 0:
        place = suggestion.get("place")
        if isinstance(place, dict):
            lon = place.get("longitude")
    try:
        return (
            float(lat) if lat is not None else None,
            float(lon) if lon is not None else None,
        )
    except (TypeError, ValueError):
        return None, None


def _score_suggestion(query: str, suggestion: Dict[str, Any]) -> float:
    q = query.strip().lower()
    title = str(suggestion.get("entity_title") or suggestion.get("display_title") or "").strip().lower()
    name = str(suggestion.get("entity_name") or "").strip().lower()
    etype = str(suggestion.get("entity_type") or "").strip().lower()
    ltype = str(suggestion.get("location_type") or "").strip().lower()

    name_parts = [p.strip().lower() for p in name.split(",") if p.strip()]
    admin_parts = name_parts[1:] if len(name_parts) > 1 else []

    score = max(SequenceMatcher(None, q, title).ratio(), SequenceMatcher(None, q, name).ratio())
    if title == q:
        score += 1.0
    elif any(p == q or p == f"new {q}" or p == f"{q} ncr" for p in admin_parts):
        score += 0.8
    elif title.startswith(q) or q.startswith(title):
        score += 0.3

    if etype == "city" or ltype == "geocode":
        score += 0.5
    elif etype == "delivery_subzone":
        score += 0.15

    street_words = [" rd", " road", " school", " hospital", " eye ", " expressway", " expy", " highway", " building"]
    if any(k in title for k in street_words):
        score -= 0.4
    return score


def _resolve_city_location(client: ZomatoSessionClient, city: str) -> Dict[str, Any]:
    data = client.request_json("GET", LOCATION_SEARCH_API_URL, params={"q": city}, referer=f"{BASE_URL}/")
    suggestions = data.get("locationSuggestions") if isinstance(data, dict) else []
    if not isinstance(suggestions, list) or not suggestions:
        raise ValueError(f"No locationSuggestions returned for '{city}'")

    valid = [s for s in suggestions if isinstance(s, dict) and _extract_latlums(s)[0] is not None]
    pool = valid if valid else [s for s in suggestions if isinstance(s, dict)]
    best = max(pool, key=lambda s: _score_suggestion(city, s))
    lat, lon = _extract_latlums(best)
    if lat is None or lon is None:
        raise ValueError(f"Could not extract lat/lon for '{city}'")

    loc_data: Dict[str, Any] = {}
    try:
        loc_resp = client.request_json("GET", LOCATION_GET_API_URL, params={"lat": lat, "lon": lon}, referer=f"{BASE_URL}/")
        if isinstance(loc_resp, dict) and isinstance(loc_resp.get("locationDetails"), dict):
            loc_data = loc_resp["locationDetails"]
    except Exception:
        pass

    city_name = str(loc_data.get("cityName") or best.get("entity_title") or city).strip()
    city_slug = re.sub(r"[^a-z0-9]+", "-", city_name.lower()).strip("-") or re.sub(r"[^a-z0-9]+", "-", city.lower()).strip("-")

    return {
        "entity_id": str(loc_data.get("entityId") or best.get("entity_id") or "0"),
        "entity_type": str(loc_data.get("entityType") or best.get("entity_type") or "city"),
        "city_id": str(loc_data.get("cityId") or "1"),
        "city_name": city_name,
        "latitude": float(loc_data.get("latitude") or lat),
        "longitude": float(loc_data.get("longitude") or lon),
        "user_defined_latitude": float(loc_data.get("userDefinedLatitude") or lat),
        "user_defined_longitude": float(loc_data.get("userDefinedLongitude") or lon),
        "country_id": str(loc_data.get("countryId") or "1"),
        "country_name": str(loc_data.get("countryName") or "India"),
        "place_id": str(loc_data.get("placeId") or "0"),
        "delivery_subzone_id": loc_data.get("deliverySubzoneId") or 0,
        "place_type": str(loc_data.get("placeType") or "CITY"),
        "cell_id": str(loc_data.get("cellId") or "0"),
        "exact_location_url": f"{BASE_URL}/{city_slug}/restaurants",
    }


def _extract_restaurant_url_from_item(item: Dict[str, Any]) -> Optional[str]:
    if not isinstance(item, dict):
        return None
    card_action = item.get("cardAction") if isinstance(item.get("cardAction"), dict) else {}
    order = item.get("order") if isinstance(item.get("order"), dict) else {}
    action_info = order.get("actionInfo") if isinstance(order.get("actionInfo"), dict) else {}
    info = item.get("info") if isinstance(item.get("info"), dict) else {}

    raw = card_action.get("clickUrl") or action_info.get("clickUrl") or info.get("o2Url") or ""
    if not raw or not isinstance(raw, str):
        return None
    raw = raw.strip()
    if raw.startswith("/"):
        raw = f"{BASE_URL}{raw}"
    parsed = urllib.parse.urlparse(raw)
    if "zomato.com" not in parsed.netloc.lower():
        return None
    path = (parsed.path or "").rstrip("/")
    if not path or path == "/":
        return None
    return f"{BASE_URL}{path}"


def _discover_restaurants_via_webroutes(client: ZomatoSessionClient, city: str, max_pages: int = 250) -> Tuple[List[str], Dict[str, Dict[str, Any]]]:
    loc = _resolve_city_location(client, city)
    csrf = client.ensure_csrf(referer=loc["exact_location_url"])

    discovered_urls: List[str] = []
    seen_urls: set = set()
    seen_res_ids: set = set()
    previews_by_url: Dict[str, Dict[str, Any]] = {}

    page = 1
    offset = 0
    search_metadata: Optional[Dict[str, Any]] = None

    while page <= max_pages:
        payload: Dict[str, Any] = {
            "context": "dineout",
            "entityId": loc["entity_id"],
            "entityType": loc["entity_type"],
            "cityId": loc["city_id"],
            "latitude": loc["latitude"],
            "longitude": loc["longitude"],
            "userDefinedLatitude": loc["user_defined_latitude"],
            "userDefinedLongitude": loc["user_defined_longitude"],
            "cityName": loc["city_name"],
            "countryId": loc["country_id"],
            "countryName": loc["country_name"],
            "placeId": loc["place_id"],
            "deliverySubzoneId": loc["delivery_subzone_id"],
            "placeType": loc["place_type"],
            "cellId": loc["cell_id"],
            "filters": json.dumps({"searchMetadata": search_metadata}) if search_metadata else "{}",
            "solr_offset": offset,
            "page": page,
            "total_restaurants_shown": offset,
            "total_results_shown": offset,
            "vg_set": True,
        }

        extra_hdrs = {"content-type": "application/json", "origin": BASE_URL}
        if csrf:
            extra_hdrs["x-zomato-csrft"] = csrf

        data = client.request_json(
            "POST",
            RESTAURANTS_API_URL,
            json_payload=payload,
            extra_headers=extra_hdrs,
            referer=loc["exact_location_url"],
        )
        csrf = client.csrf_token or csrf

        sections = data.get("sections") if isinstance(data, dict) else {}
        if not isinstance(sections, dict):
            sections = {}

        restaurants = sections.get("SECTION_SEARCH_RESULT")
        if not isinstance(restaurants, list) or len(restaurants) == 0:
            break

        meta_info = sections.get("SECTION_SEARCH_META_INFO") if isinstance(sections.get("SECTION_SEARCH_META_INFO"), dict) else {}
        if isinstance(meta_info.get("searchMetaData"), dict):
            search_metadata = meta_info["searchMetaData"]

        page_new_count = 0
        for item in restaurants:
            if not isinstance(item, dict):
                continue
            info = item.get("info") if isinstance(item.get("info"), dict) else {}
            res_id = info.get("resId")
            if res_id is not None and res_id in seen_res_ids:
                continue

            norm_url = _extract_restaurant_url_from_item(item)
            if not norm_url or norm_url in seen_urls:
                continue

            if res_id is not None:
                seen_res_ids.add(res_id)
            seen_urls.add(norm_url)
            discovered_urls.append(norm_url)
            page_new_count += 1

            rating_obj = info.get("rating") if isinstance(info.get("rating"), dict) else {}
            cft_obj = info.get("cft") if isinstance(info.get("cft"), dict) else {}
            loc_obj = info.get("locality") if isinstance(info.get("locality"), dict) else {}
            cuisines = [c.get("name") for c in info.get("cuisine", []) if isinstance(c, dict) and c.get("name")]

            previews_by_url[norm_url] = {
                "name": str(info.get("name") or "").strip(),
                "locality": str(loc_obj.get("name") or loc["city_name"]).strip(),
                "rating": str(rating_obj.get("aggregate_rating") or "").strip(),
                "votes": int(rating_obj.get("votes") or 0) if str(rating_obj.get("votes") or "").isdigit() else 0,
                "cost_for_two": str(cft_obj.get("text") or "").strip(),
                "cuisines": ", ".join(cuisines)[:500],
            }

        if page_new_count == 0:
            break

        page += PAGE_INCREMENT
        offset += OFFSET_INCREMENT

    return discovered_urls, previews_by_url


def register_discovered_urls(
    request_id: str,
    city: str,
    urls: List[str],
    source: str = "webroutes_search",
    max_review_pages: int = 0,
) -> List[str]:
    clean_urls: List[str] = []
    seen: set = set()
    for raw in urls:
        u = (raw or "").strip()
        if u and u not in seen:
            seen.add(u)
            clean_urls.append(u)

    status_val = ExtractionStatus.DISCOVERED_URLS if clean_urls else ExtractionStatus.FAILED
    with transaction.atomic():
        for u in clean_urls:
            DiscoveredURL.objects.get_or_create(
                request_id=request_id,
                url=u[:1200],
                defaults={"city": city, "source": source, "status": ExtractionStatus.DISCOVERED_URLS},
            )
            QueueItem.objects.get_or_create(
                request_id=request_id,
                page_url=u[:1200],
                defaults={
                    "city": city,
                    "max_review_pages": max_review_pages,
                    "queue_status": ExtractionStatus.DISCOVERED_URLS,
                },
            )
        job = ExtractionJob.objects.filter(request_id=request_id).first()
        if job:
            job.urls_discovered = DiscoveredURL.objects.filter(request_id=request_id).count()
            job.status = status_val
            if not clean_urls:
                job.error_message = "No restaurant URLs discovered from Zomato webroutes search."
            job.save(update_fields=["urls_discovered", "status", "error_message", "updated_at"])

    log_event(
        request_id=request_id,
        stage="discovery",
        status=status_val,
        message=f"Discovered {len(clean_urls)} restaurant URLs (source={source}) with status={status_val}.",
    )
    if not clean_urls:
        _finalize_job_if_complete(request_id)
    return clean_urls


def _finalize_job_if_complete(request_id: str):
    job = ExtractionJob.objects.filter(request_id=request_id).first()
    if not job:
        return
    total_q = QueueItem.objects.filter(request_id=request_id).count()
    finished_q = QueueItem.objects.filter(
        request_id=request_id,
        queue_status__in=[ExtractionStatus.SUCCESS, ExtractionStatus.FAILED],
    ).count()
    success_q = QueueItem.objects.filter(request_id=request_id, queue_status=ExtractionStatus.SUCCESS).count()
    from dashboard.models import RestaurantReview
    reviews_cnt = RestaurantReview.objects.filter(request_id=request_id).count()

    job.urls_scraped = success_q
    job.reviews_scraped = reviews_cnt

    if total_q == 0:
        already_completed = job.status in (ExtractionStatus.SUCCESS, ExtractionStatus.FAILED)
        job.status = ExtractionStatus.FAILED
        job.save(update_fields=["status", "urls_scraped", "reviews_scraped", "updated_at"])
        if not already_completed:
            log_event(
                request_id,
                "completion",
                ExtractionStatus.FAILED,
                f"City '{job.city}' discovered 0 restaurant URLs.",
            )
            from worker.notifications.slack_notifier import send_slack_city_alert
            send_slack_city_alert(job)
    elif finished_q >= total_q:
        already_completed = job.status in (ExtractionStatus.SUCCESS, ExtractionStatus.FAILED)
        job.status = ExtractionStatus.SUCCESS if success_q > 0 else ExtractionStatus.FAILED
        job.save(update_fields=["status", "urls_scraped", "reviews_scraped", "updated_at"])
        if not already_completed:
            log_event(
                request_id,
                "completion",
                job.status,
                f"City '{job.city}' finished: {success_q}/{total_q} URLs succeeded, {reviews_cnt} reviews saved.",
            )
            from worker.notifications.slack_notifier import send_slack_city_alert
            send_slack_city_alert(job)
    else:
        job.save(update_fields=["urls_scraped", "reviews_scraped", "updated_at"])


@shared_task(queue="discovery_queue")
def discover_city_urls_task(request_id: str, city: str, seed_urls: Optional[List[str]] = None, max_review_pages: int = 0):
    log_event(request_id, "discovery", ExtractionStatus.PENDING, f"Paginating webroutes URL discovery for {city} until no more data.")
    client = ZomatoSessionClient(timeout=15, max_attempts=MAX_AUTO_RETRIES)
    try:
        if seed_urls:
            registered = register_discovered_urls(
                request_id=request_id,
                city=city,
                urls=list(seed_urls),
                source="manual_input",
                max_review_pages=max_review_pages,
            )
        else:
            urls, _ = _discover_restaurants_via_webroutes(client, city=city, max_pages=250)
            registered = register_discovered_urls(
                request_id=request_id,
                city=city,
                urls=urls,
                source="webroutes_search",
                max_review_pages=max_review_pages,
            )
        for u in registered:
            from worker.tasks import scrape_restaurant_from_url_task
            scrape_restaurant_from_url_task.apply_async(args=[request_id, city, u, max_review_pages], queue="scrape_queue")
    except Exception as exc:
        err_msg = str(exc)
        log_event(request_id, "discovery", ExtractionStatus.FAILED, err_msg)
        job = ExtractionJob.objects.filter(request_id=request_id).first()
        if job:
            job.status = ExtractionStatus.FAILED
            job.error_message = err_msg[:1000]
            job.save(update_fields=["status", "error_message", "updated_at"])
        _finalize_job_if_complete(request_id)
    finally:
        client.close()

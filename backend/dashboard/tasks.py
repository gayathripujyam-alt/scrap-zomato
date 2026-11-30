import json
import os
import random
import re
import time
import urllib.parse
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

import requests
from celery import shared_task
from django.db import transaction
from django.utils import timezone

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

BASE_URL = "https://www.zomato.com"
CSRF_API_URL = f"{BASE_URL}/webroutes/auth/csrf"
LOCATION_SEARCH_API_URL = f"{BASE_URL}/webroutes/location/search"
LOCATION_GET_API_URL = f"{BASE_URL}/webroutes/location/get"
RESTAURANTS_API_URL = f"{BASE_URL}/webroutes/search/home"
RESTAURANT_DETAILS_API_URL = f"{BASE_URL}/webroutes/getPage"
REVIEWS_API_URL = f"{BASE_URL}/webroutes/reviews/loadMore"

OFFSET_INCREMENT = 12
PAGE_INCREMENT = 1
MAX_AUTO_RETRIES = 3
REFRESH_STATUS_CODES = {401, 403, 429, 500, 502, 503, 504}

DEFAULT_HEADERS = {
    "user-agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-IN,en;q=0.9",
    "origin": BASE_URL,
    "referer": f"{BASE_URL}/",
}


def log_event(request_id: str, stage: str, status: str, message: str, url: str = ""):
    ExtractionLog.objects.create(
        request_id=request_id,
        stage=stage,
        status=status,
        url=url[:1200],
        message=message,
    )


def send_slack_city_alert(job: ExtractionJob):
    webhook_url = (os.getenv("SLACK_WEBHOOK_URL") or "").strip()
    if not webhook_url:
        return
    text = (
        f"*Zomato Scraper City Completion*\n"
        f"• *City:* {job.city} ({job.location})\n"
        f"• *Request ID:* `{job.request_id}`\n"
        f"• *Status:* `{job.status}`\n"
        f"• *URLs Discovered:* {job.urls_discovered}\n"
        f"• *Restaurants Scraped:* {job.urls_scraped}\n"
        f"• *Reviews Scraped:* {job.reviews_scraped}"
    )
    try:
        requests.post(webhook_url, json={"text": text}, timeout=10)
    except Exception as exc:
        log_event(job.request_id, "slack_alert", ExtractionStatus.FAILED, f"Slack alert failed: {exc}")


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
            send_slack_city_alert(job)
    else:
        job.save(update_fields=["urls_scraped", "reviews_scraped", "updated_at"])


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
        return (float(lat) if lat is not None else None, float(lon) if lon is not None else None)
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


class ZomatoSessionClient:
    """
    HTTP client for Zomato webroutes APIs that automatically refreshes
    the requests.Session and CSRF token on 401, 403, 429, 500, 502, 503, 504.
    """

    def __init__(self, timeout: int = 15, max_attempts: int = MAX_AUTO_RETRIES) -> None:
        self.timeout = timeout
        self.max_attempts = max_attempts
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        self.csrf_token: Optional[str] = None

    def refresh_session(self, attempt: int = 1, referer: str = f"{BASE_URL}/") -> None:
        try:
            self.session.close()
        except Exception:
            pass
        self.session = requests.Session()
        self.session.headers.update(DEFAULT_HEADERS)
        self.session.headers["referer"] = referer
        self.csrf_token = None

        sleep_s = min(5.0, (1.5 ** max(1, attempt)) + random.uniform(0.15, 0.5))
        time.sleep(sleep_s)

        try:
            self.session.get(f"{BASE_URL}/", timeout=min(10, self.timeout))
        except Exception:
            pass

        cookie_csrf = self.session.cookies.get("csrf")
        if cookie_csrf:
            self.csrf_token = cookie_csrf
            self.session.headers["x-zomato-csrft"] = cookie_csrf
            return

        try:
            resp = self.session.get(CSRF_API_URL, timeout=min(10, self.timeout))
            if resp.status_code == 200:
                data = resp.json() if resp.text else {}
                token = data.get("csrf") or self.session.cookies.get("csrf")
                if token:
                    self.csrf_token = str(token)
                    self.session.headers["x-zomato-csrft"] = self.csrf_token
        except Exception:
            pass

    def ensure_csrf(self, referer: str = f"{BASE_URL}/") -> str:
        if self.csrf_token:
            return self.csrf_token
        cookie_csrf = self.session.cookies.get("csrf")
        if cookie_csrf:
            self.csrf_token = cookie_csrf
            self.session.headers["x-zomato-csrft"] = cookie_csrf
            return self.csrf_token
        self.refresh_session(attempt=1, referer=referer)
        return self.csrf_token or ""

    def request_json(
        self,
        method: str,
        url: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        json_payload: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        referer: str = f"{BASE_URL}/",
    ) -> Dict[str, Any]:
        last_err: Optional[Exception] = None
        for attempt in range(1, self.max_attempts + 1):
            headers = dict(self.session.headers)
            headers["referer"] = referer
            if extra_headers:
                headers.update(extra_headers)
            if self.csrf_token and "x-zomato-csrft" not in headers:
                headers["x-zomato-csrft"] = self.csrf_token

            try:
                resp = self.session.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    json=json_payload,
                    headers=headers,
                    timeout=self.timeout,
                )
                if resp.status_code in REFRESH_STATUS_CODES:
                    last_err = RuntimeError(f"HTTP {resp.status_code} on {url}")
                    self.refresh_session(attempt=attempt, referer=referer)
                    continue

                resp.raise_for_status()
                return resp.json()
            except Exception as exc:
                last_err = exc
                if attempt < self.max_attempts:
                    self.refresh_session(attempt=attempt, referer=referer)

        raise RuntimeError(f"Failed {method} {url} after {self.max_attempts} attempts: {last_err}")

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass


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


def _scrape_reviews_via_webroutes(
    client: ZomatoSessionClient,
    res_id: int,
    clean_path: str,
    max_review_pages: int = 0,
) -> List[Dict[str, Any]]:
    base_path = re.sub(r"/(?:info|order|photos|menu|reviews)/?$", "", clean_path)
    reviews_referer = f"{BASE_URL}{base_path}/reviews" if base_path else f"{BASE_URL}/reviews"

    first_data = client.request_json(
        "GET",
        REVIEWS_API_URL,
        params={"res_id": res_id, "page": 1, "sort": "dd", "filter": "reviews-dining"},
        referer=reviews_referer,
    )

    sec_reviews = (
        first_data.get("page_data", {}).get("sections", {}).get("SECTION_REVIEWS", {})
        if isinstance(first_data.get("page_data"), dict)
        else {}
    )
    total_pages = int(sec_reviews.get("numberOfPages") or 1) if isinstance(sec_reviews, dict) else 1
    pages_to_fetch = total_pages if max_review_pages <= 0 else min(total_pages, max_review_pages)

    pages_payloads = [first_data]
    for p_num in range(2, pages_to_fetch + 1):
        try:
            p_json = client.request_json(
                "GET",
                REVIEWS_API_URL,
                params={"res_id": res_id, "page": p_num, "sort": "dd", "filter": "reviews-dining"},
                referer=reviews_referer,
            )
            pages_payloads.append(p_json)
        except Exception:
            break

    extracted: List[Dict[str, Any]] = []
    seen_ids: set = set()

    for p_idx, p_json in enumerate(pages_payloads, 1):
        entities = p_json.get("entities") if isinstance(p_json, dict) else {}
        if not isinstance(entities, dict):
            continue
        ratings_map = entities.get("RATING") if isinstance(entities.get("RATING"), dict) else {}
        rev_map = entities.get("REVIEWS")
        items: List[Dict[str, Any]] = []
        if isinstance(rev_map, dict):
            items = [v for v in rev_map.values() if isinstance(v, dict)]
        elif isinstance(rev_map, list):
            items = [v for v in rev_map if isinstance(v, dict)]

        for item in items:
            rid = item.get("reviewId")
            if rid is not None and rid in seen_ids:
                continue
            if rid is not None:
                seen_ids.add(rid)

            rating_val = item.get("ratingV2")
            raw_r = item.get("rating")
            if not isinstance(rating_val, (int, float, str)) and isinstance(raw_r, (int, float, str)):
                rating_val = raw_r
            elif not isinstance(rating_val, (int, float, str)) and isinstance(raw_r, dict):
                for ent in raw_r.get("entities", []):
                    for eid in ent.get("entity_ids", []):
                        r_obj = ratings_map.get(str(eid)) or ratings_map.get(eid)
                        if isinstance(r_obj, dict) and r_obj.get("rating") is not None:
                            rating_val = r_obj.get("rating")
                            break

            extracted.append({
                "reviewer_name": str(item.get("userName") or "Zomato User")[:255],
                "rating": str(rating_val or "")[:32],
                "review_text": str(item.get("reviewText") or "").strip(),
                "page_number": p_idx,
            })

    return extracted


@shared_task(queue="scrape_queue")
def scrape_restaurant_from_url_task(request_id: str, city: str, page_url: str, max_review_pages: int = 0):
    q_item = QueueItem.objects.filter(request_id=request_id, page_url=page_url[:1200]).first()
    if q_item:
        q_item.attempts += 1
        q_item.queue_status = ExtractionStatus.SCRAPING
        q_item.save(update_fields=["attempts", "queue_status", "updated_at"])

    log_event(request_id, "detail_scrape", ExtractionStatus.PENDING, "Scraping restaurant details & reviews.", url=page_url)

    client = ZomatoSessionClient(timeout=15, max_attempts=MAX_AUTO_RETRIES)
    try:
        parsed = urllib.parse.urlparse(page_url)
        clean_path = parsed.path or "/"
        if not clean_path.startswith("/"):
            clean_path = f"/{clean_path}"

        detail_data = client.request_json(
            "GET",
            RESTAURANT_DETAILS_API_URL,
            params={"page_url": clean_path, "location": "", "isMobile": 0},
            referer=f"{BASE_URL}{clean_path}",
        )

        page_info = detail_data.get("page_info") if isinstance(detail_data.get("page_info"), dict) else {}
        sections = detail_data.get("page_data", {}).get("sections", {}) if isinstance(detail_data.get("page_data"), dict) else {}
        if not isinstance(sections, dict):
            sections = {}

        basic_info = sections.get("SECTION_BASIC_INFO") if isinstance(sections.get("SECTION_BASIC_INFO"), dict) else {}
        contact = sections.get("SECTION_RES_CONTACT") if isinstance(sections.get("SECTION_RES_CONTACT"), dict) else {}
        phone_details = contact.get("phoneDetails") if isinstance(contact.get("phoneDetails"), dict) else {}

        res_id = page_info.get("resId") or basic_info.get("res_id")
        name_val = str(
            basic_info.get("name")
            or page_info.get("name")
            or (page_info.get("pageTitle", "").split(",")[0].strip() if page_info.get("pageTitle") else "")
            or clean_path.strip("/").split("/")[-1].replace("-", " ").title()
        )[:255]

        rating_new = basic_info.get("rating_new") if isinstance(basic_info.get("rating_new"), dict) else {}
        ratings_map = rating_new.get("ratings") if isinstance(rating_new.get("ratings"), dict) else {}
        dining_obj = ratings_map.get("DINING") or ratings_map.get("dining") or {}
        delivery_obj = ratings_map.get("DELIVERY") or ratings_map.get("delivery") or {}
        basic_rating = basic_info.get("rating") if isinstance(basic_info.get("rating"), dict) else {}

        agg_rating = str(
            (dining_obj.get("rating") if isinstance(dining_obj, dict) else "")
            or basic_rating.get("aggregate_rating")
            or ""
        )[:32]
        votes_raw = (dining_obj.get("reviewCount") if isinstance(dining_obj, dict) else None) or basic_rating.get("votes") or 0
        votes_val = int(votes_raw) if str(votes_raw).isdigit() else 0

        review_rows: List[Dict[str, Any]] = []
        if res_id and str(res_id).isdigit():
            try:
                review_rows = _scrape_reviews_via_webroutes(
                    client=client,
                    res_id=int(res_id),
                    clean_path=clean_path,
                    max_review_pages=max_review_pages,
                )
            except Exception:
                review_rows = []

        with transaction.atomic():
            restaurant, _ = Restaurant.objects.update_or_create(
                request_id=request_id,
                url=page_url[:1200],
                defaults={
                    "city": city,
                    "name": name_val,
                    "location": str(contact.get("locality_verbose") or city)[:255],
                    "address": str(contact.get("address") or basic_info.get("address") or city),
                    "phone_numbers": str(phone_details.get("phoneStr") or "")[:255],
                    "cuisines": str(basic_info.get("cuisine_string") or "")[:500],
                    "cost_for_two": str(basic_info.get("costText", {}).get("text") if isinstance(basic_info.get("costText"), dict) else "")[:100],
                    "aggregate_rating": agg_rating,
                    "rating": agg_rating,
                    "votes": votes_val,
                    "extraction_status": ExtractionStatus.SUCCESS,
                    "scraped_at": timezone.now(),
                },
            )

            RestaurantReview.objects.filter(restaurant=restaurant).delete()
            if review_rows:
                RestaurantReview.objects.bulk_create(
                    [
                        RestaurantReview(
                            request_id=request_id,
                            restaurant=restaurant,
                            reviewer_name=r["reviewer_name"],
                            rating=r["rating"],
                            review_text=r["review_text"],
                            page_number=r["page_number"],
                        )
                        for r in review_rows
                        if r["review_text"]
                    ],
                    batch_size=500,
                )

            restaurant.review_count = restaurant.reviews.count()
            restaurant.save(update_fields=["review_count"])

            if q_item:
                q_item.queue_status = ExtractionStatus.SUCCESS
                q_item.last_error = ""
                q_item.save(update_fields=["queue_status", "last_error", "updated_at"])

            _finalize_job_if_complete(request_id)

        log_event(
            request_id,
            "detail_scrape",
            ExtractionStatus.SUCCESS,
            f"Saved restaurant '{restaurant.name}' and {restaurant.review_count} review(s).",
            url=page_url,
        )
    except Exception as exc:
        err_msg = str(exc)
        if q_item:
            q_item.queue_status = ExtractionStatus.FAILED
            q_item.last_error = err_msg
            q_item.save(update_fields=["queue_status", "last_error", "updated_at"])

        failed_obj, created = FailedItem.objects.get_or_create(
            request_id=request_id,
            page_url=page_url[:1200],
            defaults={
                "city": city,
                "status": ExtractionStatus.FAILED,
                "attempts": q_item.attempts if q_item else 1,
                "retry_attempts": 0,
                "error_reason": err_msg,
            },
        )
        if not created:
            failed_obj.attempts = q_item.attempts if q_item else failed_obj.attempts + 1
            failed_obj.error_reason = err_msg
            failed_obj.status = ExtractionStatus.FAILED
            failed_obj.save(update_fields=["attempts", "error_reason", "status", "updated_at"])

        log_event(request_id, "detail_scrape", ExtractionStatus.FAILED, err_msg, url=page_url)
        retry_failed_item_task.apply_async(args=[failed_obj.id], queue="retry_queue", countdown=3)
    finally:
        client.close()


@shared_task(queue="retry_queue")
def retry_failed_item_task(failed_item_id: int):
    failed_obj = FailedItem.objects.filter(id=failed_item_id).first()
    if not failed_obj:
        return
    if failed_obj.retry_attempts >= MAX_AUTO_RETRIES:
        log_event(
            failed_obj.request_id,
            "detail_scrape",
            ExtractionStatus.FAILED,
            f"Max auto-retries ({MAX_AUTO_RETRIES}) reached.",
            url=failed_obj.page_url,
        )
        _finalize_job_if_complete(failed_obj.request_id)
        return

    failed_obj.retry_attempts += 1
    failed_obj.save(update_fields=["retry_attempts", "updated_at"])
    scrape_restaurant_from_url_task.apply_async(
        args=[failed_obj.request_id, failed_obj.city, failed_obj.page_url, 0],
        queue="scrape_queue",
    )


@shared_task(queue="reconcile_queue")
def reconcile_jobs_task():
    for job in ExtractionJob.objects.exclude(status=ExtractionStatus.SUCCESS):
        _finalize_job_if_complete(job.request_id)

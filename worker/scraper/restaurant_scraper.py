import re
import urllib.parse
from typing import Any, Dict, List, Optional

from celery import shared_task
from django.db import transaction
from django.utils import timezone

from dashboard.models import (
    ExtractionStatus,
    FailedItem,
    QueueItem,
    Restaurant,
    RestaurantReview,
)
from worker.scraper.zomato_client import (
    BASE_URL,
    MAX_AUTO_RETRIES,
    REVIEWS_API_URL,
    RESTAURANT_DETAILS_API_URL,
    ZomatoSessionClient,
)
from worker.scraper.url_discovery import log_event, _finalize_job_if_complete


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
    from dashboard.models import ExtractionJob
    for job in ExtractionJob.objects.exclude(status=ExtractionStatus.SUCCESS):
        _finalize_job_if_complete(job.request_id)

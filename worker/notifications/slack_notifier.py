import os
import requests

from dashboard.models import ExtractionJob


def send_slack_city_alert(job: ExtractionJob):
    webhook_url = os.getenv("SLACK_WEBHOOK_URL", "").strip()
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
    except Exception:
        pass

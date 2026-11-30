from worker.scraper.url_discovery import discover_city_urls_task
from worker.scraper.restaurant_scraper import (
    scrape_restaurant_from_url_task,
    retry_failed_item_task,
    reconcile_jobs_task,
)
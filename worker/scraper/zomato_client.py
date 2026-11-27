import random
import time
import urllib.parse
from typing import Any, Dict, Optional

import requests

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


class ZomatoSessionClient:
    """
    HTTP client for Zomato webroutes APIs with automatic CSRF refresh
    and retry on 401, 403, 429, 500, 502, 503, 504.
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

const API_BASE = process.env.REACT_APP_API_URL || "http://localhost:8000";

async function request(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    credentials: "include",
    headers: {
      "Content-Type": "application/json",
      ...options.headers,
    },
    ...options,
  });
  let data;
  try {
    data = await res.json();
  } catch (e) {
    data = {};
  }
  return { ok: res.ok, status: res.status, data };
}

export const scraperApi = {
  checkSession() {
    return request("/api/auth/session/");
  },
  getHealth() {
    return request("/api/health/");
  },
  getLocations() {
    return request("/api/locations/");
  },
  getLocationData(location, city) {
    return request(
      `/api/location-data/?location=${encodeURIComponent(location)}&city=${encodeURIComponent(city)}`
    );
  },
  startExtract(city, location, maxReviewPages = 0) {
    return request("/api/extract/", {
      method: "POST",
      body: JSON.stringify({ city, location, max_review_pages: maxReviewPages }),
    });
  },
  startExtractAll(maxReviewPages = 0) {
    return request("/api/extract-all/", {
      method: "POST",
      body: JSON.stringify({ max_review_pages: maxReviewPages }),
    });
  },
  getTables(requestId) {
    return request(`/api/tables/${encodeURIComponent(requestId)}/`);
  },
  deleteRestaurant(restaurantId) {
    return request(`/api/restaurants/${encodeURIComponent(restaurantId)}/`, {
      method: "DELETE",
    });
  },
  logout() {
    return request("/api/auth/logout/", { method: "POST" });
  },
  googleLogin(idToken) {
    return request("/api/auth/google/", {
      method: "POST",
      body: JSON.stringify({ id_token: idToken }),
    });
  },
};

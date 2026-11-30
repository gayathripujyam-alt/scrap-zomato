import React, { useEffect, useState } from "react";
import AuthPanel from "./components/AuthPanel";

const API_BASE = process.env.REACT_APP_API_URL || "http://localhost:8000";

export default function App() {
  const [user, setUser] = useState(null);
  const [authChecked, setAuthChecked] = useState(false);
  const [locations, setLocations] = useState([]);
  const [selectedIdx, setSelectedIdx] = useState("");
  const [records, setRecords] = useState([]);
  const [filterText, setFilterText] = useState("");
  const [requestId, setRequestId] = useState("");
  const [logs, setLogs] = useState([]);
  const [statusBanner, setStatusBanner] = useState("");
  const [dbSummary, setDbSummary] = useState("DB: scraper");

  useEffect(() => {
    fetch(`${API_BASE}/api/auth/session/`, { credentials: "include" })
      .then((r) => r.json())
      .then((d) => {
        if (d.authenticated && d.user) setUser(d.user);
      })
      .catch(() => {})
      .finally(() => setAuthChecked(true));
  }, []);

  async function refreshHealthAndLocations() {
    try {
      const [hRes, lRes] = await Promise.all([
        fetch(`${API_BASE}/api/health/`),
        fetch(`${API_BASE}/api/locations/`),
      ]);
      const hData = await hRes.json();
      const lData = await lRes.json();
      setDbSummary(
        `DB: ${hData.database || "scraper"} (${hData.restaurants_count || 0} restaurants / ${hData.reviews_count || 0} reviews)`
      );
      setLocations(lData.locations || []);
    } catch (e) {}
  }

  useEffect(() => {
    if (user) {
      refreshHealthAndLocations();
    }
  }, [user]);

  async function fetchLocationRecords(locObj) {
    if (!locObj) return;
    const res = await fetch(
      `${API_BASE}/api/location-data/?location=${encodeURIComponent(locObj.location)}&city=${encodeURIComponent(locObj.city)}`
    );
    const data = await res.json();
    setRecords(data.records || []);
  }

  async function pollLogs(reqId) {
    if (!reqId) return;
    try {
      const res = await fetch(`${API_BASE}/api/tables/${encodeURIComponent(reqId)}/`);
      const data = await res.json();
      setLogs(data.logs || []);
      await refreshHealthAndLocations();
      const sel = selectedIdx !== "" ? locations[Number(selectedIdx)] : null;
      if (sel) await fetchLocationRecords(sel);
    } catch (e) {}
  }

  useEffect(() => {
    if (!requestId) return;
    pollLogs(requestId);
    const timer = setInterval(() => pollLogs(requestId), 3000);
    return () => clearInterval(timer);
  }, [requestId]);

  const selectedLoc = selectedIdx !== "" && locations[Number(selectedIdx)] ? locations[Number(selectedIdx)] : null;

  async function handleSelectChange(e) {
    const idx = e.target.value;
    setSelectedIdx(idx);
    if (idx !== "" && locations[Number(idx)]) {
      await fetchLocationRecords(locations[Number(idx)]);
    } else {
      setRecords([]);
    }
  }

  async function handleDeleteRecord(rec) {
    if (!rec || !rec.restaurant_id) return;
    await fetch(`${API_BASE}/api/restaurants/${rec.restaurant_id}/`, { method: "DELETE" });
    setRecords((prev) => prev.filter((item) => item.restaurant_id !== rec.restaurant_id));
    await refreshHealthAndLocations();
  }

  async function handleExtractSelected() {
    if (!selectedLoc) return;
    setStatusBanner(`Starting paginated discovery & scraping for ${selectedLoc.label}...`);
    const res = await fetch(`${API_BASE}/api/extract/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        city: selectedLoc.city,
        location: selectedLoc.label,
        max_review_pages: 0,
      }),
    });
    const data = await res.json();
    setRequestId(data.request_id || "");
    setStatusBanner(`Queued ${selectedLoc.label} (request_id: ${data.request_id}) in scraper DB.`);
    await refreshHealthAndLocations();
  }

  async function handleExtractAll85() {
    setStatusBanner("Queueing all 85 Zomato locations for paginated discovery & scraping...");
    const res = await fetch(`${API_BASE}/api/extract-all/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ max_review_pages: 0 }),
    });
    const data = await res.json();
    setStatusBanner(`Queued ${data.total_queued || 85} locations (group_id: ${data.group_id}).`);
    await refreshHealthAndLocations();
  }

  async function handleLogout() {
    await fetch(`${API_BASE}/api/auth/logout/`, { method: "POST", credentials: "include" });
    setUser(null);
  }

  if (!authChecked) {
    return <div className="p-8 text-slate-400">Checking session...</div>;
  }

  if (!user) {
    return <AuthPanel onAuthenticated={setUser} />;
  }

  const filteredRecords = records.filter((r) => {
    const q = filterText.trim().toLowerCase();
    if (!q) return true;
    return (
      (r.name || "").toLowerCase().includes(q) ||
      (r.address || "").toLowerCase().includes(q) ||
      (r.phone_numbers || "").toLowerCase().includes(q)
    );
  });

  const avgRating = (() => {
    const nums = records
      .map((r) => parseFloat(r.aggregate_rating || r.rating))
      .filter((n) => !isNaN(n) && n > 0);
    if (!nums.length) return "-";
    return (nums.reduce((a, b) => a + b, 0) / nums.length).toFixed(2);
  })();

  const totalCapturedReviews = records.reduce(
    (acc, r) => acc + (r.reviewcount || (r.reviews ? r.reviews.length : 0)),
    0
  );

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <header className="border-b border-slate-800 bg-slate-900/90 sticky top-0 z-20">
        <div className="max-w-7xl mx-auto px-6 py-4 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-xl font-bold text-rose-500">Zomato Location Intelligence Dashboard</h1>
            <p className="text-xs text-slate-400">
              85 India Cities • Django + 4 Celery Workers • PostgreSQL (scraper) • Signed in as {user.email || user.username}
            </p>
          </div>
          <div className="flex items-center gap-3 text-xs">
            <button
              onClick={refreshHealthAndLocations}
              className="px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-300 border border-slate-700"
            >
              Refresh DB
            </button>
            <span className="px-3 py-1.5 rounded-full bg-emerald-500/10 text-emerald-400 border border-emerald-500/30 font-mono">
              {dbSummary}
            </span>
            <button
              onClick={handleLogout}
              className="px-3 py-1.5 rounded-lg bg-rose-600/20 hover:bg-rose-600/30 text-rose-300 border border-rose-500/30"
            >
              Sign Out
            </button>
          </div>
        </div>
      </header>

      <main className="max-w-7xl mx-auto px-6 py-8 space-y-6">
        <section className="bg-slate-900 border border-slate-800 rounded-xl p-6 shadow-lg space-y-5">
          <div className="grid grid-cols-1 md:grid-cols-12 gap-4 items-end">
            <div className="md:col-span-6">
              <label className="block text-xs font-semibold uppercase tracking-wider text-slate-400 mb-2">
                Select Location ({locations.length || 85} Cities Available)
              </label>
              <select
                value={selectedIdx}
                onChange={handleSelectChange}
                className="w-full bg-slate-950 border border-slate-700 rounded-lg px-3.5 py-2.5 text-sm focus:outline-none focus:border-rose-500"
              >
                <option value="">-- Select a location ({locations.length || 85} available) --</option>
                {locations.map((loc, idx) => (
                  <option key={loc.label} value={idx}>
                    {loc.label} [{loc.extracted_count > 0 ? `${loc.extracted_count} in scraper DB` : "Available"}]
                  </option>
                ))}
              </select>
            </div>

            <div className="md:col-span-3">
              <button
                onClick={handleExtractSelected}
                disabled={!selectedLoc}
                className="w-full py-2.5 px-4 bg-rose-600 hover:bg-rose-500 disabled:bg-slate-800 disabled:text-slate-500 font-semibold text-sm rounded-lg transition"
              >
                Extract Selected
              </button>
            </div>

            <div className="md:col-span-3">
              <button
                onClick={handleExtractAll85}
                className="w-full py-2.5 px-4 bg-indigo-600 hover:bg-indigo-500 font-semibold text-sm rounded-lg transition"
              >
                Extract ALL 85 Locations
              </button>
            </div>
          </div>

          {statusBanner && (
            <div className="p-3.5 rounded-lg bg-slate-950 border border-indigo-500/40 text-xs text-indigo-300 font-mono">
              {statusBanner}
            </div>
          )}
        </section>

        <section className="grid grid-cols-2 md:grid-cols-4 gap-4">
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
            <p className="text-xs text-slate-400">Selected Location</p>
            <p className="text-lg font-bold text-white mt-1 truncate">{selectedLoc ? selectedLoc.label : "-"}</p>
          </div>
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
            <p className="text-xs text-slate-400">Stored in scraper DB</p>
            <p className="text-2xl font-bold text-rose-400 mt-1">{records.length}</p>
          </div>
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
            <p className="text-xs text-slate-400">Avg Rating</p>
            <p className="text-2xl font-bold text-emerald-400 mt-1">{avgRating}</p>
          </div>
          <div className="bg-slate-900 border border-slate-800 rounded-xl p-4">
            <p className="text-xs text-slate-400">Total Captured Reviews</p>
            <p className="text-2xl font-bold text-amber-400 mt-1">{totalCapturedReviews}</p>
          </div>
        </section>

        <section className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <input
              type="text"
              value={filterText}
              onChange={(e) => setFilterText(e.target.value)}
              placeholder="Filter extracted restaurants by name, address, or phone..."
              className="w-full md:w-96 bg-slate-900 border border-slate-800 rounded-lg px-3.5 py-2 text-sm focus:outline-none focus:border-rose-500"
            />
            <span className="text-xs text-slate-400">
              Showing {filteredRecords.length} of {records.length}
            </span>
          </div>

          {filteredRecords.length === 0 ? (
            <div className="text-center py-12 bg-slate-900/50 border border-dashed border-slate-800 rounded-xl text-slate-400 text-sm">
              Select any of the 85 locations or run an extraction to view restaurants stored in{" "}
              <code className="font-mono">scraper</code>.
            </div>
          ) : (
            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-5">
              {filteredRecords.map((r) => {
                const topReview = r.reviews && r.reviews.length > 0 ? r.reviews[0] : null;
                return (
                  <div
                    key={`${r.restaurant_id}-${r.canonical_url}`}
                    className="bg-slate-900 border border-slate-800 rounded-xl p-5 flex flex-col justify-between hover:border-slate-700 transition"
                  >
                    <div>
                      <div className="flex items-start justify-between gap-2">
                        <h3 className="font-bold text-base text-white leading-snug">{r.name || "Restaurant"}</h3>
                        <span className="shrink-0 px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-400 text-xs font-bold">
                          ★ {r.aggregate_rating || r.rating || "N/A"}
                        </span>
                      </div>
                      <p className="text-xs text-slate-400 mt-1">{r.address || r.location || r.city}</p>
                      <div className="mt-3 p-2.5 rounded-lg bg-slate-950 border border-slate-800/80 text-xs space-y-1">
                        <div>
                          <span className="text-slate-500">Request ID: </span>
                          <span className="font-mono text-slate-300">{r.request_id}</span>
                        </div>
                        <div>
                          <span className="text-slate-500">Reviews: </span>
                          <span className="text-amber-300 font-semibold">{r.reviewcount || 0}</span>
                        </div>
                      </div>
                      {topReview && (
                        <div className="mt-3 p-2.5 rounded bg-slate-800/40 border border-slate-800 text-xs">
                          <p className="text-slate-300 font-medium">{topReview.user_name}</p>
                          <p className="text-slate-400 italic mt-0.5 line-clamp-2">"{topReview.review_text}"</p>
                        </div>
                      )}
                    </div>
                    <div className="mt-4 pt-3 border-t border-slate-800 flex items-center justify-between text-xs">
                      <span className="text-slate-500">ID: {r.restaurant_id}</span>
                      <div className="flex items-center gap-3">
                        <button
                          type="button"
                          onClick={() => handleDeleteRecord(r)}
                          className="text-rose-400 hover:text-rose-300"
                        >
                          Remove
                        </button>
                        {r.canonical_url && (
                          <a href={r.canonical_url} target="_blank" rel="noreferrer" className="text-indigo-400 hover:underline">
                            Zomato →
                          </a>
                        )}
                      </div>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>

        {logs.length > 0 && (
          <section className="bg-slate-900 border border-slate-800 rounded-xl p-5 space-y-2">
            <h3 className="text-sm font-bold text-slate-200">Extraction Logs (request_id: {requestId})</h3>
            <div className="max-h-64 overflow-y-auto space-y-1.5 text-xs font-mono">
              {logs.map((lg) => (
                <div key={lg.id} className="p-2 rounded bg-slate-950 border border-slate-800 flex flex-wrap gap-2">
                  <span className="text-indigo-400">[{lg.status}]</span>
                  <span className="text-slate-400">{lg.stage}:</span>
                  <span className="text-slate-200">{lg.message}</span>
                </div>
              ))}
            </div>
          </section>
        )}
      </main>
    </div>
  );
}

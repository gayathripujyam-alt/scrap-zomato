import React, { useEffect, useRef, useState } from "react";
import { scraperApi } from "../api/scraper_api";

const GOOGLE_CLIENT_ID = process.env.REACT_APP_GOOGLE_CLIENT_ID || "";

export default function AuthPanel({ onAuthenticated }) {
  const googleBtnRef = useRef(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!GOOGLE_CLIENT_ID) {
      setError("Missing REACT_APP_GOOGLE_CLIENT_ID environment variable.");
      return;
    }
    if (!window.google || !googleBtnRef.current) return;

    window.google.accounts.id.initialize({
      client_id: GOOGLE_CLIENT_ID,
      callback: async (response) => {
        setError("");
        setLoading(true);
        try {
          const res = await scraperApi.googleLogin(response.credential);
          if (!res.ok || !res.data.ok) {
            throw new Error(res.data.error || "Google Sign-In failed");
          }
          onAuthenticated?.(res.data.user);
        } catch (err) {
          setError(err.message);
        } finally {
          setLoading(false);
        }
      },
    });

    window.google.accounts.id.renderButton(googleBtnRef.current, {
      theme: "outline",
      size: "large",
      text: "continue_with",
      width: 300,
    });
  }, [onAuthenticated]);

  return (
    <div className="min-h-screen flex items-center justify-center px-4">
      <div className="w-full max-w-md bg-slate-900 border border-slate-800 rounded-xl p-6 shadow-xl space-y-5">
        <div>
          <h2 className="text-xl font-bold text-rose-500">Zomato Location Intelligence</h2>
          <p className="text-xs text-slate-400 mt-1">
            Sign in with Google to access the scraper dashboard.
          </p>
        </div>

        <div className="flex justify-center">
          <div ref={googleBtnRef} />
        </div>

        {error && <p className="text-xs text-rose-400 bg-rose-500/10 border border-rose-500/30 rounded-lg p-2.5">{error}</p>}

        {GOOGLE_CLIENT_ID && !window.google && (
          <p className="text-xs text-amber-400 bg-amber-500/10 border border-amber-500/30 rounded-lg p-2.5">
            Loading Google Identity Services...
          </p>
        )}
      </div>
    </div>
  );
}

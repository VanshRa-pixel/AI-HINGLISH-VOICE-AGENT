/* Riley shared helpers: header, API wrapper, toast, drawer. Loaded on every page. */
(function () {
  const NAV = [["/", "Talk to Riley"], ["/bookings", "Bookings"], ["/people", "People"], ["/insights", "Insights"], ["/brain", "Brain"]];

  const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  async function api(path, options = {}) {
    const res = await fetch("/api" + path, {
      cache: "no-store",
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    });
    let data = null;
    try { data = await res.json(); } catch (_) { /* non-JSON body */ }
    if (!res.ok) throw new Error((data && (data.detail || data.message)) || `Request failed (${res.status})`);
    return data;
  }

  function fmtDate(v) {
    if (!v) return "";
    const d = new Date(v);
    if (isNaN(d)) return String(v);
    return d.toLocaleString([], { day: "numeric", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
  }

  function fmtDateOnly(v) {
    if (!v) return "";
    const d = new Date(v);
    if (isNaN(d)) return String(v);
    return d.toLocaleDateString([], { weekday: "short", day: "numeric", month: "short", year: "numeric" });
  }

  function prettySummary(s) {
    if (!s) return "";
    let raw = String(s).trim();
    if (raw.startsWith("```")) {
      raw = raw.replace(/^```[a-zA-Z]*\s*/, "").replace(/\s*```$/, "").trim();
    }
    try {
      const j = JSON.parse(raw);
      if (j && typeof j === "object" && !Array.isArray(j)) {
        return Object.entries(j).map(([k, v]) => {
          const label = k.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
          const val = (v && typeof v === "object")
            ? Object.entries(v).map(([sk, sv]) => `${sk.replace(/_/g, " ")}: ${sv ?? "Not stated"}`).join(", ")
            : (v ?? "Not stated");
          return `${label}: ${val}`;
        }).join("\n");
      }
    } catch (_) { /* plain text summary */ }
    return raw.replace(/\\n/g, "\n");
  }

  /* cross-tab live booking sync */
  const bc = ("BroadcastChannel" in window) ? new BroadcastChannel("riley-bookings") : null;
  function notifyBookingsChanged(bookingId) {
    const payload = { type: "bookings-changed", bookingId: bookingId || null, ts: Date.now() };
    try { if (bc) bc.postMessage(payload); } catch (_) {}
    try { localStorage.setItem("riley-bookings-sync", JSON.stringify(payload)); } catch (_) {}
  }
  function onBookingsChanged(handler) {
    if (bc) bc.addEventListener("message", e => { if (e.data && e.data.type === "bookings-changed") handler(e.data); });
    window.addEventListener("storage", e => { if (e.key === "riley-bookings-sync") handler(e.newValue); });
  }

  let toastTimer;
  function toast(msg, kind) {
    let t = document.getElementById("r-toast");
    if (!t) { t = document.createElement("div"); t.id = "r-toast"; t.className = "toast"; document.body.appendChild(t); }
    t.className = "toast show " + (kind || "");
    t.textContent = msg;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => t.classList.remove("show"), 3200);
  }

  /* ---- slide-in drawer ---- */
  function ensureDrawer() {
    if (document.getElementById("r-drawer")) return;
    document.body.insertAdjacentHTML("beforeend",
      '<div class="overlay" id="r-overlay"></div>' +
      '<aside class="drawer" id="r-drawer" aria-hidden="true"><div class="drawer-head"><h3 id="r-drawer-title"></h3>' +
      '<button class="icon-btn" id="r-drawer-close" aria-label="Close">✕</button></div><div class="drawer-body" id="r-drawer-body"></div></aside>');
    document.getElementById("r-overlay").addEventListener("click", closeDrawer);
    document.getElementById("r-drawer-close").addEventListener("click", closeDrawer);
    document.addEventListener("keydown", e => { if (e.key === "Escape") closeDrawer(); });
  }
  function openDrawer(title, html) {
    ensureDrawer();
    document.getElementById("r-drawer-title").textContent = title;
    document.getElementById("r-drawer-body").innerHTML = html;
    document.getElementById("r-overlay").classList.add("open");
    const d = document.getElementById("r-drawer");
    d.classList.add("open");
    d.setAttribute("aria-hidden", "false");
    return document.getElementById("r-drawer-body");
  }
  function closeDrawer() {
    document.getElementById("r-overlay")?.classList.remove("open");
    const d = document.getElementById("r-drawer");
    if (d) { d.classList.remove("open"); d.setAttribute("aria-hidden", "true"); }
  }

  /* ---- header (single source so every page matches) ---- */
  function renderHeader() {
    const host = document.getElementById("riley-header");
    if (!host) return;
    const path = location.pathname.replace(/\/+$/, "") || "/";
    host.outerHTML =
      '<header class="r-header"><a class="r-logo" href="/" aria-label="Riley home">riley<span>.</span></a>' +
      '<nav class="r-nav" aria-label="Main">' +
      NAV.map(([href, label]) => `<a href="${href}" class="${href === path ? "active" : ""}">${label}</a>`).join("") +
      '</nav><div class="r-status warn" id="r-status"><i></i><span>Checking…</span></div></header>';
    api("/system").then(s => {
      const el = document.getElementById("r-status");
      if (!el) return;
      const ok = s.ollama && s.ollama.available;
      el.className = "r-status" + (ok ? "" : " warn");
      el.querySelector("span").textContent = ok ? "Online" : "AI model offline";
      el.title = ok ? "Local AI model is running" : "Start Ollama: ollama serve";
    }).catch(() => {
      const el = document.getElementById("r-status");
      if (el) { el.className = "r-status bad"; el.querySelector("span").textContent = "Server error"; }
    });
  }

  document.addEventListener("DOMContentLoaded", renderHeader);
  /* only http(s) and same-site links are allowed from server data */
  const safeUrl = u => /^(https?:\/\/|\/api\/)/i.test(String(u || "")) ? String(u) : "";

  /* free Google Calendar "new event" link (no API key) */
  function gcalUrl({ title, start, end, details, location }) {
    const s = new Date(start); if (isNaN(s)) return "";
    let e = new Date(end); if (isNaN(e) || e <= s) e = new Date(s.getTime() + 30 * 60000);
    const z = d => d.toISOString().replace(/[-:]|\.\d{3}/g, "");
    return "https://calendar.google.com/calendar/render?action=TEMPLATE&text=" + encodeURIComponent(title || "Riley booking") +
      "&dates=" + z(s) + "/" + z(e) + "&details=" + encodeURIComponent(details || "Simulated booking saved in Riley's calendar. The provider has NOT been contacted.") +
      "&location=" + encodeURIComponent(location || "");
  }

  window.Riley = { esc, api, fmtDate, fmtDateOnly, prettySummary, toast, openDrawer, closeDrawer, safeUrl, gcalUrl, notifyBookingsChanged, onBookingsChanged };
})();

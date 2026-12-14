(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const form = $("trip-form");
  const startEl = $("start");
  const finishEl = $("finish");
  const fuelEl = $("fuel");
  const fuelOut = $("fuel-out");
  const btn = $("plan-btn");
  const statusEl = $("status");
  const itinerary = $("itinerary");
  const sign = document.querySelector(".sign");
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ---- Map --------------------------------------------------------------
  const map = L.map("map", { zoomControl: true }).setView([39.5, -98.35], 4);
  // Standard OpenStreetMap tiles: no API key. OSM requires the page's Referer on
  // tile requests, so send our origin explicitly.
  L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
    maxZoom: 19,
    referrerPolicy: "strict-origin-when-cross-origin",
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors | Routing: OSRM',
  }).addTo(map);
  const layer = L.layerGroup().addTo(map);
  const stopMarkers = new Map();

  const pin = (html, cls) =>
    L.divIcon({ className: "", html: `<div class="stop-pin ${cls || ""}">${html}</div>`, iconSize: [24, 24], iconAnchor: [12, 12] });

  const escapeHtml = (s) =>
    String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const money = (n) => n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

  // ---- Price sign -------------------------------------------------------
  function setSign(values) {
    sign.classList.toggle("idle", !values);
    const v = values || {};
    const targets = {
      total: [v.total, (n) => n.toFixed(2), "----.--"],
      avg: [v.avg, (n) => n.toFixed(3), "-.---"],
      gallons: [v.gallons, (n) => n.toFixed(1), "---.-"],
      miles: [v.miles, (n) => Math.round(n).toString(), "----"],
      stops: [v.stops, (n) => Math.round(n).toString(), "--"],
    };
    const start = performance.now();
    const duration = reduceMotion ? 0 : 700;
    function frame(now) {
      const t = duration ? Math.min(1, (now - start) / duration) : 1;
      const ease = 1 - Math.pow(1 - t, 3);
      for (const [id, [value, fmt, empty]] of Object.entries(targets)) {
        const el = $(id);
        const text = value == null ? empty : fmt(value * ease);
        el.textContent = text;
        // Unlit segments behind the digits, like a real price sign.
        el.dataset.ghost = (value == null ? empty : fmt(value)).replace(/[0-9-]/g, "8");
      }
      if (t < 1) requestAnimationFrame(frame);
    }
    requestAnimationFrame(frame);
  }
  setSign(null);

  // ---- Itinerary --------------------------------------------------------
  function renderItinerary(plan) {
    itinerary.innerHTML = "";
    const add = (html, cls, onClick) => {
      const li = document.createElement("li");
      li.className = `node ${cls}`;
      li.innerHTML = html;
      if (onClick) {
        li.tabIndex = 0;
        li.addEventListener("click", onClick);
        li.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); onClick(); } });
      }
      itinerary.appendChild(li);
    };

    add(`<span class="dot">A</span><div class="stop-head"><span class="stop-name">${escapeHtml(plan.start.label)}</span></div>
         <div class="stop-meta">Leave with ${plan.summary.starting_fuel_gallons} gal in the tank</div>`, "end");

    if (!plan.fuel_stops.length) {
      add(`<span class="dot">–</span><div class="stop-meta">No fuel stop needed: the tank covers the whole trip.</div>`, "note");
    }
    for (const s of plan.fuel_stops) {
      add(
        `<span class="dot">${s.stop_number}</span>
         <div class="stop-head"><span class="stop-name">${escapeHtml(s.name)}</span><span class="stop-cost">$${money(s.cost)}</span></div>
         <div class="stop-meta"><span class="marker-plate">Mile ${Math.round(s.route_mile)}</span>${escapeHtml(s.city)}, ${s.state}</div>
         <div class="stop-meta">${s.gallons_purchased} gal at $${s.price_per_gallon.toFixed(3)}</div>`,
        "stop",
        () => {
          map.setView([s.latitude, s.longitude], 11);
          stopMarkers.get(s.stop_number)?.openPopup();
        }
      );
    }

    add(`<span class="dot">B</span><div class="stop-head"><span class="stop-name">${escapeHtml(plan.finish.label)}</span></div>
         <div class="stop-meta">Arrive after ${plan.route.distance_miles.toLocaleString("en-US")} mi, about ${plan.route.duration_hours} h of driving</div>`, "end");
  }

  // ---- Map drawing ------------------------------------------------------
  function drawMap(plan) {
    layer.clearLayers();
    stopMarkers.clear();
    const route = L.geoJSON(plan.route.geometry, { style: { color: "#1b4f9c", weight: 5, opacity: .9 } }).addTo(layer);
    L.marker([plan.start.latitude, plan.start.longitude], { icon: pin("A", "end-pin"), title: "Start" })
      .bindPopup(`<b>Start</b><br>${escapeHtml(plan.start.label)}`).addTo(layer);
    L.marker([plan.finish.latitude, plan.finish.longitude], { icon: pin("B", "end-pin"), title: "Finish" })
      .bindPopup(`<b>Finish</b><br>${escapeHtml(plan.finish.label)}`).addTo(layer);
    for (const s of plan.fuel_stops) {
      const m = L.marker([s.latitude, s.longitude], { icon: pin(s.stop_number), title: s.name, zIndexOffset: 500 })
        .bindPopup(`<b>${escapeHtml(s.name)}</b><br>${escapeHtml(s.address)}<br>${escapeHtml(s.city)}, ${s.state}<br>
                    $${s.price_per_gallon.toFixed(3)}/gal, ${s.gallons_purchased} gal, <b>$${money(s.cost)}</b>`)
        .addTo(layer);
      stopMarkers.set(s.stop_number, m);
    }
    map.fitBounds(route.getBounds(), { padding: [40, 40] });
  }

  // ---- API panel --------------------------------------------------------
  function renderApi(url, plan, ms) {
    const panel = $("api");
    panel.hidden = false;
    $("api-request").textContent = `GET ${url}`;
    const facts = [
      `${ms} ms round trip`,
      `${plan.meta.routing_api_calls} routing API call${plan.meta.routing_api_calls === 1 ? "" : "s"}`,
      `${plan.meta.geocoding_api_calls} geocoding calls`,
      plan.meta.plan_cache_hit ? "whole plan served from cache" : plan.meta.route_cache_hit ? "route served from cache" : "fresh route",
      plan.meta.plan_cache_hit ? `${plan.meta.compute_ms} ms on the server`
        : `server: ${plan.meta.routing_ms ?? 0} ms routing API + ${plan.meta.planning_ms} ms planning`,
      `cheapest possible fuel: $${money(plan.summary.cheapest_possible_fuel_cost)}`,
      `${plan.meta.candidate_stations_on_route} stations near the route`,
    ];
    $("api-facts").innerHTML = facts.map((f) => `<li>${escapeHtml(f)}</li>`).join("");
    const preview = { ...plan, route: { ...plan.route, geometry: { type: "LineString", coordinates: `[${plan.route.geometry.coordinates.length} points]` } } };
    $("api-json").textContent = JSON.stringify(preview, null, 2);
  }

  // ---- Request ----------------------------------------------------------
  async function plan() {
    const start = startEl.value.trim();
    const finish = finishEl.value.trim();
    if (!start || !finish) {
      statusEl.className = "status error";
      statusEl.textContent = !start ? "Enter where the trip starts." : "Enter where the trip ends.";
      (!start ? startEl : finishEl).focus();
      return;
    }
    const params = new URLSearchParams({ start, finish, start_fuel_gallons: fuelEl.value });
    const url = `${window.API_URL}?${params}`;
    history.replaceState(null, "", `?${new URLSearchParams({ start, finish, fuel: fuelEl.value })}`);

    btn.disabled = true;
    btn.textContent = "Planning route…";
    statusEl.className = "status";
    statusEl.textContent = "Finding the route and the cheapest stations along it.";
    const t0 = performance.now();
    try {
      const res = await fetch(url, { headers: { Accept: "application/json" } });
      const body = await res.json().catch(() => ({}));
      const ms = Math.round(performance.now() - t0);
      if (!res.ok) {
        const msg = body.error || Object.entries(body).map(([k, v]) => `${k}: ${[].concat(v).join(" ")}`).join("; ");
        throw new Error(msg || `Request failed with status ${res.status}.`);
      }
      statusEl.textContent = `Planned in ${ms} ms.`;
      setSign({
        total: body.summary.total_fuel_cost,
        avg: body.summary.average_price_paid || 0,
        gallons: body.summary.total_gallons_purchased,
        miles: body.route.distance_miles,
        stops: body.summary.number_of_fuel_stops,
      });
      renderItinerary(body);
      drawMap(body);
      renderApi(url, body, ms);
    } catch (err) {
      statusEl.className = "status error";
      statusEl.textContent = err.message === "Failed to fetch" ? "Can't reach the server. Check your connection and try again." : err.message;
    } finally {
      btn.disabled = false;
      btn.textContent = "Plan route";
    }
  }

  // ---- Wiring -----------------------------------------------------------
  fuelEl.addEventListener("input", () => { fuelOut.textContent = `${fuelEl.value} gal`; });
  form.addEventListener("submit", (e) => { e.preventDefault(); plan(); });
  document.querySelectorAll(".presets button").forEach((b) =>
    b.addEventListener("click", () => {
      startEl.value = b.dataset.start;
      finishEl.value = b.dataset.finish;
      plan();
    })
  );

  const q = new URLSearchParams(location.search);
  if (q.get("fuel")) { fuelEl.value = q.get("fuel"); fuelOut.textContent = `${fuelEl.value} gal`; }
  if (q.get("start") && q.get("finish")) {
    startEl.value = q.get("start");
    finishEl.value = q.get("finish");
    plan();
  }
})();

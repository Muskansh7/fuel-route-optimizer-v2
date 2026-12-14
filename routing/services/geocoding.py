"""
Turn user-supplied locations into coordinates.

Resolution order (first match wins):
  1. "lat,lon"                -> used as-is, no lookup
  2. 5-digit ZIP code         -> offline US ZIP gazetteer
  3. "City, ST" / "City, State" -> offline US ZIP gazetteer (town centroid)
  4. anything else            -> one Nominatim (OpenStreetMap) request

Steps 1-3 cost zero external API calls, so a typical request only makes the
single routing call. The same offline gazetteer geocodes the fuel stations.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

import requests
import zipcodes
from django.conf import settings

STATE_NAMES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR",
    "california": "CA", "colorado": "CO", "connecticut": "CT", "delaware": "DE",
    "district of columbia": "DC", "florida": "FL", "georgia": "GA", "hawaii": "HI",
    "idaho": "ID", "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS",
    "kentucky": "KY", "louisiana": "LA", "maine": "ME", "maryland": "MD",
    "massachusetts": "MA", "michigan": "MI", "minnesota": "MN", "mississippi": "MS",
    "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY",
    "north carolina": "NC", "north dakota": "ND", "ohio": "OH", "oklahoma": "OK",
    "oregon": "OR", "pennsylvania": "PA", "rhode island": "RI",
    "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
    "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA",
    "west virginia": "WV", "wisconsin": "WI", "wyoming": "WY",
}
US_STATE_CODES = frozenset(STATE_NAMES.values())
logger = logging.getLogger(__name__)

# Rough bounding box covering the 50 states, used to reject non-US coordinates.
US_BOUNDS = {"min_lat": 18.0, "max_lat": 72.0, "min_lon": -180.0, "max_lon": -64.0}

LATLON_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*$")
ZIP_RE = re.compile(r"^\s*(\d{5})(?:-\d{4})?\s*$")


class GeocodingError(Exception):
    """Raised when a location cannot be resolved to a point in the USA."""


@dataclass(frozen=True)
class Location:
    query: str
    latitude: float
    longitude: float
    label: str
    source: str  # "coordinates" | "zip" | "gazetteer" | "nominatim"

    def as_dict(self) -> dict:
        return {
            "query": self.query,
            "label": self.label,
            "latitude": round(self.latitude, 6),
            "longitude": round(self.longitude, 6),
            "resolved_by": self.source,
        }


def normalize_city(name: str) -> str:
    """Normalise spelling variants: 'Saint Louis' == 'St. Louis' == 'st louis'."""
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    s = s.lower().strip()
    s = re.sub(r"\bsaint\b", "st", s)
    s = re.sub(r"\bsainte\b", "ste", s)
    s = re.sub(r"\bfort\b", "ft", s)
    s = re.sub(r"\bmount\b", "mt", s)
    return re.sub(r"[^a-z0-9]", "", s)


def normalize_state(state: str) -> str | None:
    s = state.strip().rstrip(".")
    if s.upper() in US_STATE_CODES:
        return s.upper()
    return STATE_NAMES.get(s.lower())


def in_usa(lat: float, lon: float) -> bool:
    b = US_BOUNDS
    return b["min_lat"] <= lat <= b["max_lat"] and b["min_lon"] <= lon <= b["max_lon"]


@lru_cache(maxsize=1)
def _gazetteer() -> tuple[dict, dict]:
    """Build {(city, ST): (lat, lon)} and {zip: (lat, lon, label)} once per process."""
    sums: dict[tuple[str, str], list[float]] = {}
    labels: dict[tuple[str, str], str] = {}
    by_zip: dict[str, tuple[float, float, str]] = {}
    for z in zipcodes.list_all():
        if not z.get("lat") or not z.get("long"):
            continue
        lat, lon = float(z["lat"]), float(z["long"])
        state = z["state"]
        by_zip[z["zip_code"]] = (lat, lon, f"{z['city'].title()}, {state} {z['zip_code']}")
        for city in [z["city"], *z.get("acceptable_cities", [])]:
            key = (normalize_city(city), state)
            acc = sums.setdefault(key, [0.0, 0.0, 0])
            acc[0] += lat
            acc[1] += lon
            acc[2] += 1
            labels.setdefault(key, f"{city.title()}, {state}")
    by_city = {k: (v[0] / v[2], v[1] / v[2], labels[k]) for k, v in sums.items()}
    return by_city, by_zip


def lookup_city(city: str, state: str) -> tuple[float, float, str] | None:
    code = normalize_state(state)
    if not code:
        return None
    by_city, _ = _gazetteer()
    return by_city.get((normalize_city(city), code))


def geocode(query: str, stats: dict | None = None) -> Location:
    """Resolve a location string. Increments stats['geocoding_api_calls'] on API use."""
    if not query or not query.strip():
        raise GeocodingError("Location is empty.")
    q = query.strip()

    if m := LATLON_RE.match(q):
        lat, lon = float(m.group(1)), float(m.group(2))
        if not in_usa(lat, lon):
            raise GeocodingError(f"'{q}' is not inside the USA (expected 'lat,lon').")
        return Location(q, lat, lon, f"{lat:.5f}, {lon:.5f}", "coordinates")

    if m := ZIP_RE.match(q):
        hit = _gazetteer()[1].get(m.group(1))
        if hit:
            return Location(q, hit[0], hit[1], hit[2], "zip")
        raise GeocodingError(f"Unknown US ZIP code '{m.group(1)}'.")

    parts = [p.strip() for p in q.split(",") if p.strip()]
    if parts and parts[-1].upper() in {"USA", "US", "UNITED STATES"}:
        parts = parts[:-1]
    if len(parts) >= 2:
        # Accept "City, ST" and also "City, ST 12345".
        state_part = re.sub(r"\s+\d{5}(-\d{4})?$", "", parts[-1])
        hit = lookup_city(parts[-2], state_part)
        if hit:
            return Location(q, hit[0], hit[1], hit[2], "gazetteer")
        if re.fullmatch(r"[A-Za-z]{2}", state_part) and not normalize_state(state_part):
            raise GeocodingError(
                f"'{state_part.upper()}' is not a US state code. Use a place inside the USA, like 'Dallas, TX'."
            )

    return _nominatim(q, stats)


def _nominatim(query: str, stats: dict | None) -> Location:
    """Nominatim first; Photon (also OpenStreetMap, no key) if Nominatim refuses us.

    Nominatim blocks many shared cloud IPs and then answers with an HTML page."""
    try:
        return _nominatim_only(query, stats)
    except GeocodingError as first_error:
        try:
            return _photon(query, stats)
        except GeocodingError:
            raise first_error


def _photon(query: str, stats: dict | None) -> Location:
    cfg = settings.FUEL_ROUTE
    if stats is not None:
        stats["geocoding_api_calls"] = stats.get("geocoding_api_calls", 0) + 1
    try:
        resp = requests.get(
            cfg["PHOTON_URL"],
            params={"q": query, "limit": 5, "lang": "en"},
            headers={"User-Agent": cfg["HTTP_USER_AGENT"]},
            timeout=cfg["HTTP_TIMEOUT_SECONDS"],
        )
        resp.raise_for_status()
        features = resp.json().get("features", [])
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Photon lookup failed for %r: %s", query, exc)
        raise GeocodingError(
            f"Couldn't look up '{query}' right now. Use 'City, ST', a ZIP code or 'lat,lon' instead."
        ) from exc
    for f in features:
        props = f.get("properties", {})
        lon, lat = f.get("geometry", {}).get("coordinates", [None, None])
        if props.get("countrycode", "").upper() == "US" and lat is not None and in_usa(lat, lon):
            label = ", ".join(x for x in (props.get("name"), props.get("city"), props.get("state")) if x)
            return Location(query, float(lat), float(lon), label or query, "photon")
    raise GeocodingError(
        f"Could not find '{query}' in the USA. Try 'City, ST', a ZIP code or 'lat,lon'."
    )


def _nominatim_only(query: str, stats: dict | None) -> Location:
    cfg = settings.FUEL_ROUTE
    if stats is not None:
        stats["geocoding_api_calls"] = stats.get("geocoding_api_calls", 0) + 1
    try:
        resp = requests.get(
            cfg["NOMINATIM_URL"],
            params={"q": query, "format": "jsonv2", "limit": 1, "countrycodes": "us"},
            headers={"User-Agent": cfg["HTTP_USER_AGENT"]},
            timeout=cfg["HTTP_TIMEOUT_SECONDS"],
        )
        resp.raise_for_status()
        results = resp.json()
    except (requests.RequestException, ValueError) as exc:
        logger.warning("Nominatim lookup failed for %r: %s", query, exc)
        raise GeocodingError(
            f"Couldn't look up '{query}' right now. Use 'City, ST', a ZIP code or 'lat,lon' instead."
        ) from exc
    if not results:
        raise GeocodingError(
            f"Could not find '{query}' in the USA. Try 'City, ST', a ZIP code or 'lat,lon'."
        )
    top = results[0]
    lat, lon = float(top["lat"]), float(top["lon"])
    if not in_usa(lat, lon):
        raise GeocodingError(f"'{query}' resolved outside the USA.")
    return Location(query, lat, lon, top.get("display_name", query), "nominatim")

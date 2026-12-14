"""Vectorised geometry helpers: route mileage, station-to-route projection, simplification."""

from __future__ import annotations

import numpy as np
from scipy.spatial import cKDTree

EARTH_RADIUS_MILES = 3958.7613
DENSIFY_STEP_MILES = 0.5
# Real OSRM routes carry a vertex every few metres (60k+ points coast to coast).
# Keeping one vertex per quarter mile loses nothing at a 5-mile corridor and makes
# every later step ~5x cheaper.
DECIMATE_STEP_MILES = 0.25
OUTPUT_STEP_MILES = 1.5


def haversine_miles(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (
        np.sin((lat2 - lat1) / 2) ** 2
        + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    )
    return 2 * EARTH_RADIUS_MILES * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _unit_vectors(lat, lon):
    lat, lon = np.radians(lat), np.radians(lon)
    c = np.cos(lat)
    return np.column_stack((c * np.cos(lon), c * np.sin(lon), np.sin(lat)))


def _miles_to_chord(miles: float) -> float:
    return 2.0 * np.sin(miles / (2.0 * EARTH_RADIUS_MILES))


def _chord_to_miles(chord):
    return 2.0 * EARTH_RADIUS_MILES * np.arcsin(np.clip(chord / 2.0, 0.0, 1.0))


class RouteLine:
    """A route polyline with cumulative mileage and a KD-tree for nearest-point queries."""

    def __init__(self, coordinates: list[list[float]], total_miles: float | None = None):
        pts = np.asarray(coordinates, dtype=np.float64)
        if pts.ndim != 2 or len(pts) < 2:
            raise ValueError("Route needs at least two coordinates.")
        lon, lat = pts[:, 0], pts[:, 1]

        seg = haversine_miles(lat[:-1], lon[:-1], lat[1:], lon[1:])
        cum = np.concatenate(([0.0], np.cumsum(seg)))
        # Align our mileage with the router's reported distance (they differ by <1%).
        if total_miles and cum[-1] > 0:
            scale = total_miles / cum[-1]
            seg, cum = seg * scale, cum * scale
        self.total_miles = float(cum[-1])

        # Thin the polyline, keeping the router's true along-road mileage.
        keep = _decimate_mask(cum, DECIMATE_STEP_MILES)
        lat, lon, cum = lat[keep], lon[keep], cum[keep]
        seg = np.diff(cum)
        self.lat, self.lon, self.cum = lat, lon, cum

        # Densify long straight segments so "nearest vertex" ≈ "nearest point on line".
        n_sub = np.maximum(1, np.ceil(seg / DENSIFY_STEP_MILES).astype(int))
        seg_idx = np.repeat(np.arange(len(seg)), n_sub)
        offsets = np.concatenate([np.arange(n) / n for n in n_sub]) if len(seg) else np.array([])
        d_lat = lat[seg_idx] + (lat[seg_idx + 1] - lat[seg_idx]) * offsets
        d_lon = lon[seg_idx] + (lon[seg_idx + 1] - lon[seg_idx]) * offsets
        d_mile = cum[seg_idx] + seg[seg_idx] * offsets
        self._d_lat = np.append(d_lat, lat[-1])
        self._d_lon = np.append(d_lon, lon[-1])
        self._d_mile = np.append(d_mile, cum[-1])
        self._tree = cKDTree(_unit_vectors(self._d_lat, self._d_lon))

        self.bbox = (lat.min(), lat.max(), lon.min(), lon.max())

    def project(self, lat: np.ndarray, lon: np.ndarray, corridor_miles: float):
        """
        For each point, return (mask, mile_marker, off_route_miles) for points
        lying within `corridor_miles` of the route.
        """
        lat, lon = np.asarray(lat), np.asarray(lon)
        if len(lat) == 0:
            return np.zeros(0, bool), np.zeros(0), np.zeros(0)
        # Cheap bounding-box prefilter before the KD-tree query.
        pad_lat = corridor_miles / 69.0 + 0.01
        pad_lon = corridor_miles / (69.0 * max(np.cos(np.radians(max(abs(self.bbox[0]), abs(self.bbox[1])))), 0.2)) + 0.01
        box = (
            (lat >= self.bbox[0] - pad_lat) & (lat <= self.bbox[1] + pad_lat)
            & (lon >= self.bbox[2] - pad_lon) & (lon <= self.bbox[3] + pad_lon)
        )
        mask = np.zeros(len(lat), dtype=bool)
        mile = np.full(len(lat), np.nan)
        off = np.full(len(lat), np.nan)
        cand = np.flatnonzero(box)
        if len(cand):
            dist, idx = self._tree.query(
                _unit_vectors(lat[cand], lon[cand]),
                distance_upper_bound=_miles_to_chord(corridor_miles),
            )
            ok = np.isfinite(dist)
            hit = cand[ok]
            mask[hit] = True
            mile[hit] = self._d_mile[idx[ok]]
            off[hit] = _chord_to_miles(dist[ok])
        return mask, mile, off

    def output_geometry(self, tolerance_deg: float = 0.002) -> list[list[float]]:
        """A light polyline for the response/map: ~1 vertex per mile, then simplified."""
        keep = _decimate_mask(self.cum, OUTPUT_STEP_MILES)
        return simplify(np.column_stack((self.lon[keep], self.lat[keep])), tolerance_deg)

    def point_at_mile(self, mile: float) -> tuple[float, float]:
        i = int(np.clip(np.searchsorted(self._d_mile, mile), 0, len(self._d_mile) - 1))
        return float(self._d_lat[i]), float(self._d_lon[i])


def _decimate_mask(cum: np.ndarray, step: float) -> np.ndarray:
    """Keep the first vertex in each `step`-mile bucket, plus both ends."""
    bucket = np.floor(cum / step)
    keep = np.empty(len(cum), dtype=bool)
    keep[0] = True
    keep[1:] = bucket[1:] != bucket[:-1]
    keep[-1] = True
    return keep


def simplify(coordinates, tolerance_deg: float = 0.002) -> list[list[float]]:
    """Ramer–Douglas–Peucker simplification to keep the response payload small."""
    pts = np.asarray(coordinates, dtype=np.float64)
    n = len(pts)
    if n < 3:
        return [[round(x, 5), round(y, 5)] for x, y in pts]
    keep = np.zeros(n, dtype=bool)
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        seg = pts[a + 1 : b]
        p, q = pts[a], pts[b]
        d = q - p
        norm = np.hypot(*d)
        if norm == 0:
            dist = np.hypot(*(seg - p).T)
        else:
            dist = np.abs(d[0] * (seg[:, 1] - p[1]) - d[1] * (seg[:, 0] - p[0])) / norm
        k = int(np.argmax(dist))
        if dist[k] > tolerance_deg:
            m = a + 1 + k
            keep[m] = True
            stack.append((a, m))
            stack.append((m, b))
    return [[round(x, 5), round(y, 5)] for x, y in pts[keep]]

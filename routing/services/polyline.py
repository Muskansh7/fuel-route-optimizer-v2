"""Vectorised decoder for Google/OSRM encoded polylines (precision 6 for OSRM `polyline6`).

A coast-to-coast route is ~60k points. As GeoJSON that is ~1.5 MB of JSON to download
and parse; as polyline6 it is ~0.3 MB and decodes here in a few milliseconds.
"""

import numpy as np


def decode(encoded: str, precision: int = 6) -> np.ndarray:
    """Return an (n, 2) array of [lon, lat] (GeoJSON order)."""
    if not encoded:
        return np.zeros((0, 2))
    b = np.frombuffer(encoded.encode("ascii"), dtype=np.uint8).astype(np.int64) - 63
    more = (b & 0x20) != 0
    value_id = np.concatenate(([0], np.cumsum(~more)[:-1]))
    starts = np.concatenate(([0], np.flatnonzero(~more)[:-1] + 1))
    pos_in_value = np.arange(len(b)) - starts[value_id]
    raw = np.add.reduceat((b & 0x1F) << (5 * pos_in_value), starts)
    deltas = np.where(raw & 1, ~(raw >> 1), raw >> 1)
    if len(deltas) % 2:
        raise ValueError("Malformed polyline")
    coords = np.cumsum(deltas.reshape(-1, 2), axis=0) / (10 ** precision)
    return coords[:, ::-1]  # (lat, lon) -> (lon, lat)


def encode(coords, precision: int = 6) -> str:
    """Encode [[lon, lat], ...]. Used by tests and the local fake router."""
    factor = 10 ** precision
    out, prev = [], (0, 0)
    for lon, lat in coords:
        cur = (int(round(lat * factor)), int(round(lon * factor)))
        for v in (cur[0] - prev[0], cur[1] - prev[1]):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1F)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        prev = cur
    return "".join(out)

"""
In-memory, numpy-backed copy of the fuel stations.

Loaded from the database once per process (≈7k rows, a few milliseconds), so a
route request never touches the database. Call `reset()` after reloading data.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass

import numpy as np

_lock = threading.Lock()
_index: "StationIndex | None" = None


@dataclass
class StationIndex:
    ids: np.ndarray
    lat: np.ndarray
    lon: np.ndarray
    price: np.ndarray
    records: list[dict]  # parallel to the arrays, for building the response

    def __len__(self) -> int:
        return len(self.ids)


def _build() -> StationIndex:
    from routing.models import FuelStation

    rows = list(
        FuelStation.objects.values(
            "id", "opis_id", "name", "address", "city", "state",
            "retail_price", "latitude", "longitude",
        )
    )
    return StationIndex(
        ids=np.array([r["id"] for r in rows], dtype=np.int64),
        lat=np.array([r["latitude"] for r in rows], dtype=np.float64),
        lon=np.array([r["longitude"] for r in rows], dtype=np.float64),
        price=np.array([float(r["retail_price"]) for r in rows], dtype=np.float64),
        records=rows,
    )


def get_index() -> StationIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = _build()
    return _index


def reset() -> None:
    global _index
    with _lock:
        _index = None

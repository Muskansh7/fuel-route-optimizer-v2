"""Builds OSRM-shaped responses offline so tests never hit the network."""

from unittest import mock

import numpy as np

from routing.services import polyline
from routing.services.geocoding import lookup_city
from routing.services.geometry import haversine_miles

# Waypoints roughly following I-78/I-76/I-70/I-44/I-40 from New York to Los Angeles.
NY_TO_LA = [
    ("New York", "NY"), ("Allentown", "PA"), ("Harrisburg", "PA"), ("Breezewood", "PA"),
    ("Washington", "PA"), ("Columbus", "OH"), ("Indianapolis", "IN"), ("Effingham", "IL"),
    ("Saint Louis", "MO"), ("Rolla", "MO"), ("Springfield", "MO"), ("Joplin", "MO"),
    ("Tulsa", "OK"), ("Oklahoma City", "OK"), ("Amarillo", "TX"), ("Tucumcari", "NM"),
    ("Albuquerque", "NM"), ("Gallup", "NM"), ("Flagstaff", "AZ"), ("Kingman", "AZ"),
    ("Needles", "CA"), ("Barstow", "CA"), ("Los Angeles", "CA"),
]


def synthetic_route(cities, step_miles=1.0):
    pts = [lookup_city(c, s)[:2] for c, s in cities]
    coords = []
    for (a_lat, a_lon), (b_lat, b_lon) in zip(pts, pts[1:]):
        d = float(haversine_miles(a_lat, a_lon, b_lat, b_lon))
        n = max(2, int(d / step_miles))
        for t in np.linspace(0, 1, n, endpoint=False):
            coords.append([a_lon + (b_lon - a_lon) * t, a_lat + (b_lat - a_lat) * t])
    coords.append([pts[-1][1], pts[-1][0]])
    arr = np.array(coords)
    miles = float(haversine_miles(arr[:-1, 1], arr[:-1, 0], arr[1:, 1], arr[1:, 0]).sum())
    return {
        "code": "Ok",
        "routes": [{
            "geometry": polyline.encode(coords, 6),
            "distance": miles * 1609.344,
            "duration": miles / 60 * 3600,
        }],
        "waypoints": [],
    }


def mock_osrm(payload):
    response = mock.Mock(status_code=200)
    response.json.return_value = payload
    return mock.patch("routing.services.routing_client.requests.get", return_value=response)

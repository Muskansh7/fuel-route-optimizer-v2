import time

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase
from rest_framework.test import APIClient

from routing.services import station_index
from routing.services.geocoding import geocode

from .helpers import NY_TO_LA, mock_osrm, synthetic_route


class TripPlanApiTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_fuel_stations", verbosity=0, stdout=open("/dev/null", "w"))
        cls.route = synthetic_route(NY_TO_LA)

    def setUp(self):
        cache.clear()
        station_index.reset()
        self.client = APIClient()

    def test_cross_country_plan(self):
        with mock_osrm(self.route) as get:
            t0 = time.perf_counter()
            resp = self.client.get("/api/route/", {"start": "New York, NY", "finish": "Los Angeles, CA"})
            elapsed = time.perf_counter() - t0
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()

        self.assertEqual(get.call_count, 1)  # exactly one routing call
        self.assertEqual(body["meta"]["routing_api_calls"], 1)
        self.assertEqual(body["meta"]["geocoding_api_calls"], 0)

        stops = body["fuel_stops"]
        self.assertGreaterEqual(len(stops), 5)  # ~2,500 mi on a 500 mi tank
        # Never drive more than the range between fuel points.
        marks = [0.0] + [s["route_mile"] for s in stops]
        for a, b in zip(marks, marks[1:]):
            self.assertLessEqual(b - a, 500.0 + 1e-6)
        # Cost adds up.
        self.assertAlmostEqual(sum(s["cost"] for s in stops), body["summary"]["total_fuel_cost"], delta=0.05)
        gallons = body["summary"]["total_gallons_purchased"] + body["summary"]["starting_fuel_gallons"]
        self.assertAlmostEqual(gallons - body["summary"]["fuel_left_at_arrival_gallons"],
                               body["summary"]["trip_fuel_used_gallons"], delta=0.05)
        self.assertIn("map_url", body)
        self.assertLess(elapsed, 2.0)

    def test_second_request_uses_cache(self):
        with mock_osrm(self.route) as get:
            self.client.get("/api/route/", {"start": "New York, NY", "finish": "Los Angeles, CA"})
            resp = self.client.post("/api/route/", {"start": "New York, NY", "finish": "Los Angeles, CA"},
                                    format="json")
        self.assertEqual(get.call_count, 1)
        self.assertEqual(resp.json()["meta"]["routing_api_calls"], 0)
        self.assertTrue(resp.json()["meta"]["route_cache_hit"])

    def test_empty_tank_costs_more(self):
        with mock_osrm(self.route):
            full = self.client.get("/api/route/", {"start": "New York, NY", "finish": "Los Angeles, CA"}).json()
            low = self.client.get("/api/route/", {"start": "New York, NY", "finish": "Los Angeles, CA",
                                                  "start_fuel_gallons": 5}).json()
        self.assertGreater(low["summary"]["total_fuel_cost"], full["summary"]["total_fuel_cost"])

    def test_geojson_output_and_map_page(self):
        with mock_osrm(self.route) as get:
            gj = self.client.get("/api/route/", {"start": "10001", "finish": "90012", "output": "geojson"})
            page = self.client.get("/api/route/map/", {"start": "10001", "finish": "90012"})
        self.assertEqual(gj.json()["type"], "FeatureCollection")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "leaflet")
        self.assertEqual(get.call_count, 1)  # map page reused the cached route

    def test_validation_errors(self):
        self.assertEqual(self.client.get("/api/route/", {"start": "New York, NY"}).status_code, 400)
        resp = self.client.get("/api/route/", {"start": "51.5,-0.12", "finish": "Dallas, TX"})
        self.assertEqual(resp.status_code, 400)
        self.assertIn("USA", resp.json()["error"])


class GeocodingTests(TestCase):
    def test_offline_formats(self):
        self.assertEqual(geocode("Chicago, IL").source, "gazetteer")
        self.assertEqual(geocode("St. Louis, Missouri").source, "gazetteer")
        self.assertEqual(geocode("Saint Louis, MO, USA").source, "gazetteer")
        self.assertEqual(geocode("73301").source, "zip")
        loc = geocode("40.7128, -74.0060")
        self.assertEqual((loc.source, round(loc.latitude, 2)), ("coordinates", 40.71))


class EdgeCaseTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("load_fuel_stations", verbosity=0, stdout=open("/dev/null", "w"))

    def setUp(self):
        cache.clear()
        station_index.reset()
        self.client = APIClient()

    def test_no_road_route_is_422(self):
        from unittest import mock

        resp_obj = mock.Mock(status_code=400)
        resp_obj.json.return_value = {"code": "NoRoute", "message": "Impossible route"}
        with mock.patch("routing.services.routing_client.requests.get", return_value=resp_obj):
            resp = self.client.get("/api/route/", {"start": "Honolulu, HI", "finish": "Los Angeles, CA"})
        self.assertEqual(resp.status_code, 422)
        self.assertIn("no drivable road route", resp.json()["error"])

    def test_routing_outage_is_502_without_internal_details(self):
        import requests
        from unittest import mock

        with mock.patch("routing.services.routing_client.requests.get",
                        side_effect=requests.ConnectionError("proxy 10.0.0.1 refused")):
            resp = self.client.get("/api/route/", {"start": "Dallas, TX", "finish": "Austin, TX"})
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn("10.0.0.1", resp.json()["error"])

    def test_unknown_state_code_fails_fast_without_api_call(self):
        from unittest import mock

        with mock.patch("routing.services.geocoding.requests.get") as get:
            resp = self.client.get("/api/route/", {"start": "Atlantis, ZZ", "finish": "Austin, TX"})
        self.assertEqual(resp.status_code, 400)
        get.assert_not_called()

    def test_gap_longer_than_range_reports_location(self):
        # A 700-mile line over open water: no station anywhere near it.
        route = synthetic_route([("Dallas", "TX"), ("Waco", "TX")])
        from routing.services import polyline
        route["routes"][0]["geometry"] = polyline.encode([[-140.0 + i * 0.01, 30.0] for i in range(1300)])
        route["routes"][0]["distance"] = 700 * 1609.344
        with mock_osrm(route):
            resp = self.client.get("/api/route/", {"start": "30,-140", "finish": "30,-127"})
        self.assertEqual(resp.status_code, 422)
        self.assertIn("gap_location", resp.json())

    def test_same_start_and_finish(self):
        route = synthetic_route([("Dallas", "TX"), ("Dallas", "TX")])
        with mock_osrm(route):
            resp = self.client.get("/api/route/", {"start": "Dallas, TX", "finish": "Dallas, TX"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["summary"]["total_fuel_cost"], 0)

    def test_frontend_and_healthcheck(self):
        page = self.client.get("/")
        self.assertContains(page, "Fuel Route Planner")
        # OpenStreetMap blocks tile requests that arrive without a Referer.
        self.assertEqual(page["Referrer-Policy"], "strict-origin-when-cross-origin")
        self.assertEqual(self.client.get("/healthz/").json()["stations_loaded"], 6626)


class PolylineAndFallbackTests(TestCase):
    def test_polyline6_roundtrip_matches_reference(self):
        import numpy as np
        from routing.services import polyline

        rnd = np.random.default_rng(3)
        pts = np.column_stack((rnd.uniform(-125, -66, 500), rnd.uniform(24, 49, 500))).round(6)
        decoded = polyline.decode(polyline.encode(pts.tolist(), 6), 6)
        self.assertTrue(np.allclose(decoded, pts, atol=1e-6))
        # Known value from the Google polyline spec (precision 5).
        ref = polyline.decode("_p~iF~ps|U_ulLnnqC_mqNvxq`@", 5)
        self.assertTrue(np.allclose(ref, [[-120.2, 38.5], [-120.95, 40.7], [-126.453, 43.252]]))

    def test_photon_used_when_nominatim_returns_html(self):
        from unittest import mock

        html = mock.Mock(status_code=200)
        html.raise_for_status.return_value = None
        html.json.side_effect = ValueError("Expecting value")
        photon = mock.Mock(status_code=200)
        photon.raise_for_status.return_value = None
        photon.json.return_value = {"features": [
            {"geometry": {"coordinates": [-0.12, 51.5]}, "properties": {"countrycode": "GB", "name": "London"}},
            {"geometry": {"coordinates": [-77.0365, 38.8977]},
             "properties": {"countrycode": "US", "name": "White House", "city": "Washington", "state": "DC"}},
        ]}
        stats = {}
        with mock.patch("routing.services.geocoding.requests.get", side_effect=[html, photon]):
            loc = geocode("1600 Pennsylvania Ave NW, Washington DC", stats)
        self.assertEqual(loc.source, "photon")
        self.assertAlmostEqual(loc.latitude, 38.8977)
        self.assertEqual(stats["geocoding_api_calls"], 2)


class RealOsrmFixtureTests(TestCase):
    """A real router.project-osrm.org response (Dallas -> Fort Worth, captured Dec 2026)."""

    def test_decodes_real_osrm_polyline6(self):
        from pathlib import Path

        from routing.services import polyline

        encoded = (Path(__file__).parent / "fixtures" / "osrm_dallas_fort_worth.polyline6").read_text().strip()
        coords = polyline.decode(encoded, 6)
        # Same route requested as GeoJSON: 588 points with these exact vertices.
        self.assertEqual(len(coords), 588)
        self.assertEqual(coords[0].round(6).tolist(), [-96.796754, 32.775944])
        self.assertEqual(coords[294].round(6).tolist(), [-97.042655, 32.759687])
        self.assertEqual(coords[-1].round(6).tolist(), [-97.330792, 32.755504])

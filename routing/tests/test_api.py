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

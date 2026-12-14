from urllib.parse import urlencode

from django.http import JsonResponse
from django.shortcuts import render
from django.urls import reverse
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import TripRequestSerializer
from .services.planner import PlanningError, build_trip_plan


def _plan_from(params):
    serializer = TripRequestSerializer(data=params)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data
    plan = build_trip_plan(
        data["start"],
        data["finish"],
        start_fuel_gallons=data.get("start_fuel_gallons"),
        corridor_miles=data.get("corridor_miles"),
        stop_penalty=data.get("stop_penalty"),
    )
    return data, plan


def to_geojson(plan: dict) -> dict:
    features = [
        {
            "type": "Feature",
            "geometry": plan["route"]["geometry"],
            "properties": {"kind": "route", **plan["summary"]},
        }
    ]
    for label, point in (("start", plan["start"]), ("finish", plan["finish"])):
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [point["longitude"], point["latitude"]]},
                "properties": {"kind": label, "label": point["label"], "marker-color": "#222222"},
            }
        )
    for stop in plan["fuel_stops"]:
        features.append(
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [stop["longitude"], stop["latitude"]]},
                "properties": {"kind": "fuel_stop", "marker-color": "#e8590c", **stop},
            }
        )
    return {"type": "FeatureCollection", "features": features}


class TripPlanView(APIView):
    """
    Plan a road trip inside the USA with the cheapest fuel stops.

    GET  /api/route/?start=New York, NY&finish=Los Angeles, CA
    POST /api/route/  {"start": "...", "finish": "..."}
    """

    def get(self, request):
        return self._handle(request, request.query_params)

    def post(self, request):
        return self._handle(request, request.data)

    def _handle(self, request, params):
        try:
            data, plan = _plan_from(params)
        except PlanningError as exc:
            return Response({"error": str(exc), **exc.extra}, status=exc.status)

        extra = {k: data[k] for k in ("start_fuel_gallons", "stop_penalty") if k in data}
        query = urlencode({"start": data["start"], "finish": data["finish"], **extra})
        plan["map_url"] = request.build_absolute_uri(f"{reverse('trip-map')}?{query}")
        if data.get("output") == "geojson":
            return Response(to_geojson(plan), status=status.HTTP_200_OK)
        return Response(plan, status=status.HTTP_200_OK)


def trip_map_view(request):
    """Interactive Leaflet map. Reuses the cached route, so it costs no extra routing call."""
    try:
        _, plan = _plan_from(request.GET)
    except PlanningError as exc:
        return render(request, "routing/map.html", {"error": str(exc)}, status=exc.status)
    except Exception as exc:  # validation errors etc.
        detail = getattr(exc, "detail", str(exc))
        return render(request, "routing/map.html", {"error": detail}, status=400)
    return render(request, "routing/map.html", {"plan": plan})


def index_view(request):
    """Demo frontend: a single page that calls the JSON API with fetch()."""
    return render(request, "routing/index.html")


def healthz_view(request):
    from .services.station_index import get_index

    return JsonResponse({"status": "ok", "stations_loaded": len(get_index())})

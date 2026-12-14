from django.conf import settings
from rest_framework import serializers


class TripRequestSerializer(serializers.Serializer):
    start = serializers.CharField(
        max_length=200,
        help_text="'City, ST', ZIP code, 'lat,lon' or any US address.",
    )
    finish = serializers.CharField(max_length=200)
    start_fuel_gallons = serializers.FloatField(
        required=False,
        min_value=0,
        help_text="Fuel in the tank at departure. Defaults to a full tank (50 gal).",
    )
    corridor_miles = serializers.FloatField(
        required=False,
        min_value=0.5,
        max_value=50,
        help_text="Max distance a station may be from the route. Default 5, widening automatically if needed.",
    )
    stop_penalty = serializers.FloatField(
        required=False,
        min_value=0,
        max_value=200,
        help_text="Dollars a stop must save to be worth making. Default 10; 0 gives the pure cheapest plan.",
    )
    output = serializers.ChoiceField(
        choices=["json", "geojson"], required=False, default="json"
    )

    def validate_start_fuel_gallons(self, value):
        cfg = settings.FUEL_ROUTE
        tank = cfg["VEHICLE_RANGE_MILES"] / cfg["VEHICLE_MPG"]
        if value > tank:
            raise serializers.ValidationError(f"Tank holds at most {tank:g} gallons.")
        return value

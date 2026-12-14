"""
Cheapest-refuelling plan along a fixed route (the classic "gas station problem").

Stations are reduced to (mile marker, price). The vehicle has a tank that holds
`range_miles` of fuel. The greedy rule below is provably optimal for a single
route where stations can be passed without stopping:

  At each station, look ahead as far as a full tank reaches.
  * If a cheaper station is within reach -> buy just enough to get there.
  * Else, if the destination is within reach -> buy just enough to finish.
  * Else -> fill the tank and go to the cheapest station within reach.

The start point is treated as a "station" where nothing can be bought, so the
vehicle sets off with `start_fuel_miles` of fuel.
"""

from __future__ import annotations

from dataclasses import dataclass, field

EPS = 1e-9


class InfeasibleRouteError(Exception):
    """A stretch of the route is longer than the vehicle's range with no station in it."""

    def __init__(self, message: str, gap_start_mile: float, gap_end_mile: float):
        super().__init__(message)
        self.gap_start_mile = gap_start_mile
        self.gap_end_mile = gap_end_mile


@dataclass
class Purchase:
    station_index: int  # index into the caller's candidate list
    mile: float
    price: float
    miles_of_fuel: float  # fuel bought, expressed in miles of driving


@dataclass
class FuelPlan:
    purchases: list[Purchase] = field(default_factory=list)
    fuel_at_arrival_miles: float = 0.0


def plan_fuel_stops(
    miles: list[float],
    prices: list[float],
    total_miles: float,
    range_miles: float,
    start_fuel_miles: float,
) -> FuelPlan:
    """
    miles/prices: candidate stations (any order). Returns the cheapest purchase plan.
    Station indexes in the result refer to positions in the input lists.
    """
    order = sorted(
        (i for i in range(len(miles)) if -EPS <= miles[i] <= total_miles + EPS),
        key=lambda i: (miles[i], prices[i]),
    )
    pos = [0.0] + [max(0.0, miles[i]) for i in order]
    cost = [float("inf")] + [prices[i] for i in order]
    ref = [-1] + order
    n = len(pos)

    plan = FuelPlan()
    i, fuel = 0, min(start_fuel_miles, range_miles)

    while True:
        at_start = i == 0
        reach = fuel if at_start else range_miles  # can't buy at the start point
        horizon = pos[i] + reach + EPS

        # Stations ahead that we could reach with a full (or current, at start) tank.
        j = i + 1
        cheaper = None
        best = None
        while j < n and pos[j] <= horizon:
            if cost[j] < cost[i] and cheaper is None:
                cheaper = j
            if best is None or cost[j] < cost[best] or (cost[j] == cost[best] and pos[j] > pos[best]):
                best = j
            j += 1

        dest_dist = total_miles - pos[i]

        if cheaper is not None:
            target, need = cheaper, pos[cheaper] - pos[i]
            buy = max(0.0, need - fuel)
        elif dest_dist <= reach + EPS:
            buy = max(0.0, dest_dist - fuel)
            if buy > EPS:
                plan.purchases.append(Purchase(ref[i], pos[i], cost[i], buy))
            plan.fuel_at_arrival_miles = fuel + buy - dest_dist
            return plan
        elif best is not None:
            target, need = best, pos[best] - pos[i]
            buy = range_miles - fuel if not at_start else 0.0
        else:
            raise InfeasibleRouteError(
                f"No fuel station within {reach:.0f} miles after mile {pos[i]:.0f}.",
                gap_start_mile=pos[i],
                gap_end_mile=pos[i + 1] if i + 1 < n else total_miles,
            )

        if buy > EPS:
            plan.purchases.append(Purchase(ref[i], pos[i], cost[i], buy))
        fuel = fuel + buy - need
        i = target

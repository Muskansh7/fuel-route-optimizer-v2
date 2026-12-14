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
    cheapest_possible_cost: float | None = None  # cost before stop-merging, per range unit

    @property
    def cost(self) -> float:
        """Cost in (price x miles-of-fuel) units; divide by mpg for dollars."""
        return sum(p.price * p.miles_of_fuel for p in self.purchases)


def plan_fuel_stops(
    miles: list[float],
    prices: list[float],
    total_miles: float,
    range_miles: float,
    start_fuel_miles: float,
    exclude: frozenset[int] = frozenset(),
) -> FuelPlan:
    """
    miles/prices: candidate stations (any order). Returns the cheapest purchase plan.
    Station indexes in the result refer to positions in the input lists.
    """
    order = sorted(
        (i for i in range(len(miles))
         if i not in exclude and -EPS <= miles[i] <= total_miles + EPS),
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


def plan_with_stop_penalty(
    miles: list[float],
    prices: list[float],
    total_miles: float,
    range_miles: float,
    start_fuel_miles: float,
    mpg: float,
    stop_penalty: float,
) -> FuelPlan:
    """
    The pure cheapest plan can include tiny top-up stops that save a few cents.
    Here every stop "costs" `stop_penalty` dollars (time, wear, hassle): we start
    from the cheapest plan and drop stations one at a time while
    fuel cost + penalty x stops keeps going down. `stop_penalty=0` returns the
    exact cheapest plan.
    """
    best = plan_fuel_stops(miles, prices, total_miles, range_miles, start_fuel_miles)
    cheapest = best.cost / mpg
    best.cheapest_possible_cost = cheapest
    if stop_penalty <= 0 or not best.purchases:
        return best

    def objective(plan: FuelPlan) -> float:
        return plan.cost / mpg + stop_penalty * len(plan.purchases)

    excluded: set[int] = set()
    best_obj = objective(best)
    for _ in range(len(best.purchases) * 3):  # bounded local search
        improved = None
        # Small purchases first: they are the ones most likely not worth a stop.
        for p in sorted(best.purchases, key=lambda p: p.miles_of_fuel):
            trial_excl = frozenset(excluded | {p.station_index})
            try:
                trial = plan_fuel_stops(
                    miles, prices, total_miles, range_miles, start_fuel_miles, trial_excl
                )
            except InfeasibleRouteError:
                continue
            obj = objective(trial)
            if obj < best_obj - 1e-6:
                improved = (obj, trial, p.station_index)
                break  # first improvement keeps this fast
        if not improved:
            break
        best_obj, best, idx = improved
        excluded.add(idx)

    best.cheapest_possible_cost = cheapest
    return best

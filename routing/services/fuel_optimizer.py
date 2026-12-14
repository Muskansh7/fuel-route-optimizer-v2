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

import numpy as np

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
    cheapest_possible_cost: float | None = None  # dollars, pure cheapest plan (no stop penalty)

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
    Cheapest plan when every stop also "costs" `stop_penalty` dollars (time, hassle).

    Minimises  fuel dollars + stop_penalty x number_of_stops  exactly.
    The pure cheapest plan (stop_penalty=0, the greedy above) can include
    2-gallon top-ups that save a few cents; this removes them only when it pays.

    Uses the structure proved by Khuller, Malekian & Mestre ("To fill or not to
    fill", 2011): between consecutive stops i -> j, an optimal plan either fills
    the tank at i (if i is no dearer than j) or buys just enough at i to arrive
    at j empty. So the fuel on arrival at a stop is 0, "full tank minus the drive
    from the previous stop", or what is left of the starting fuel: a small finite
    set of states, solved by dynamic programming vectorised with numpy.
    """
    greedy = plan_fuel_stops(miles, prices, total_miles, range_miles, start_fuel_miles)
    greedy.cheapest_possible_cost = greedy.cost / mpg
    if stop_penalty <= 0 or not greedy.purchases:
        return greedy

    order = sorted(
        (i for i in range(len(miles)) if -EPS <= miles[i] <= total_miles + EPS),
        key=lambda i: (miles[i], prices[i]),
    )
    pos = np.array([max(0.0, miles[i]) for i in order])
    unit = np.array([prices[i] for i in order]) / mpg  # dollars per mile of fuel
    n = len(pos)
    U, lam = range_miles, stop_penalty
    F0 = min(start_fuel_miles, range_miles)

    left = np.searchsorted(pos, pos - U - EPS, side="left")
    right = np.searchsorted(pos, pos + U + EPS, side="right")

    # Best "arrive empty" value per station, and where it came from.
    empty_val = np.full(n, np.inf)
    empty_from = np.full((n, 2), -1)
    # Best value of "fill up here", reused by every later station within range.
    fill_val = np.full(n, np.inf)
    fill_arg = np.full(n, -1)
    states: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray] | None] = [None] * n

    best_finish = 0.0 if total_miles <= F0 + EPS else np.inf
    finish_from: tuple[int, int] | None = None

    KIND_START, KIND_EMPTY, KIND_FILL = 0, 1, 2
    for k in range(n):
        g_parts, v_parts, kind_parts, pi_parts, pj_parts = [], [], [], [], []
        if np.isfinite(empty_val[k]):
            g_parts.append([0.0]); v_parts.append([empty_val[k]]); kind_parts.append([KIND_EMPTY])
            pi_parts.append([empty_from[k, 0]]); pj_parts.append([empty_from[k, 1]])
        if pos[k] <= F0 + EPS:
            g_parts.append([F0 - pos[k]]); v_parts.append([0.0]); kind_parts.append([KIND_START])
            pi_parts.append([-1]); pj_parts.append([-1])
        src = np.arange(left[k], k)
        if src.size:
            src = src[(unit[src] <= unit[k] + EPS) & np.isfinite(fill_val[src])]
            if src.size:
                g_parts.append(U - (pos[k] - pos[src])); v_parts.append(fill_val[src])
                kind_parts.append(np.full(src.size, KIND_FILL)); pi_parts.append(src)
                pj_parts.append(fill_arg[src])
        if not g_parts:
            continue  # this station can't be reached as a stop
        G = np.concatenate(g_parts).astype(float)
        V = np.concatenate(v_parts).astype(float)
        states[k] = (G, V, np.concatenate(kind_parts), np.concatenate(pi_parts), np.concatenate(pj_parts))

        A = V - G * unit[k]  # value of a state if we then buy fuel here

        # 1) Fill up here.
        j = int(np.argmin(A))
        fill_val[k] = A[j] + U * unit[k] + lam
        fill_arg[k] = j

        # 2) Buy just enough to reach a station that is no dearer, arriving empty.
        ks = np.arange(k + 1, right[k])
        if ks.size:
            ks = ks[unit[ks] <= unit[k] + EPS]
        if ks.size:
            srt = np.argsort(G, kind="stable")
            Gs, As = G[srt], A[srt]
            pref_idx = np.zeros(len(As), dtype=int)
            for t in range(1, len(As)):  # running argmin (states per station are few)
                pref_idx[t] = t if As[t] < As[pref_idx[t - 1]] else pref_idx[t - 1]
            d = pos[ks] - pos[k]
            at = np.searchsorted(Gs, d + EPS, side="right") - 1
            ok = at >= 0
            if ok.any():
                ks, d, at = ks[ok], d[ok], at[ok]
                state_idx = srt[pref_idx[at]]
                cand = A[state_idx] + d * unit[k] + lam
                better = cand < empty_val[ks] - 1e-12
                empty_val[ks[better]] = cand[better]
                empty_from[ks[better], 0] = k
                empty_from[ks[better], 1] = state_idx[better]

        # 3) Finish from here.
        need = total_miles - pos[k]
        if need <= U + EPS:
            buy = np.maximum(0.0, need - G)
            fin = V + buy * unit[k] + lam * (buy > EPS)
            j = int(np.argmin(fin))
            if fin[j] < best_finish - 1e-12:
                best_finish, finish_from = float(fin[j]), (k, j)

    if finish_from is None:  # tank alone reaches the destination
        return greedy

    # Walk back through the states to recover the purchases.
    purchases: list[Purchase] = []
    k, j = finish_from
    G, V, kind, pi, pj = states[k]
    need = total_miles - pos[k]
    buy = max(0.0, need - G[j])
    arrival = G[j] + buy - need
    if buy > EPS:
        purchases.append(Purchase(order[k], float(pos[k]), prices[order[k]], float(buy)))
    while kind[j] != KIND_START:
        prev_k, prev_j = int(pi[j]), int(pj[j])
        pG = states[prev_k][0]
        if kind[j] == KIND_FILL:
            buy = U - pG[prev_j]
        else:  # arrived empty: bought just enough at prev_k
            buy = (pos[k] - pos[prev_k]) - pG[prev_j]
        if buy > EPS:
            purchases.append(Purchase(order[prev_k], float(pos[prev_k]), prices[order[prev_k]], float(buy)))
        k, j = prev_k, prev_j
        G, V, kind, pi, pj = states[k]

    purchases.reverse()
    plan = FuelPlan(purchases=purchases, fuel_at_arrival_miles=float(arrival))
    plan.cheapest_possible_cost = greedy.cheapest_possible_cost
    # The DP can never be worse than the greedy under the same objective.
    if plan.cost / mpg + lam * len(plan.purchases) > greedy.cost / mpg + lam * len(greedy.purchases) + 1e-6:
        return greedy
    return plan

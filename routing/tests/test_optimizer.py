import random
from functools import lru_cache

from django.test import SimpleTestCase

from routing.services.fuel_optimizer import InfeasibleRouteError, plan_fuel_stops


def plan_cost(plan):
    return sum(p.miles_of_fuel * p.price for p in plan.purchases)


def brute_force_cost(miles, prices, total, rng, start_fuel):
    """Exact DP over integer fuel levels, used to check the greedy is optimal."""
    stations = sorted(zip(miles, prices))
    pos = [0] + [m for m, _ in stations] + [total]
    price = [None] + [p for _, p in stations] + [None]

    @lru_cache(maxsize=None)
    def best(i, fuel):
        if i == len(pos) - 1:
            return 0.0
        options = []
        buys = range(0, rng - fuel + 1) if price[i] is not None else [0]
        for b in buys:
            f = fuel + b
            d = pos[i + 1] - pos[i]
            if f >= d:
                options.append(b * price[i] if b else 0.0)
                options[-1] += best(i + 1, f - d)
        return min(options) if options else float("inf")

    return best(0, start_fuel)


class GreedyOptimizerTests(SimpleTestCase):
    def test_no_stop_needed_when_tank_covers_trip(self):
        plan = plan_fuel_stops([100], [3.0], total_miles=400, range_miles=500, start_fuel_miles=500)
        self.assertEqual(plan.purchases, [])

    def test_buys_only_enough_to_reach_cheaper_station(self):
        # Start full (500). Expensive at 450, cheap at 600, finish at 900.
        plan = plan_fuel_stops([450, 600], [5.0, 3.0], 900, 500, 500)
        self.assertEqual([(p.mile, round(p.miles_of_fuel)) for p in plan.purchases],
                         [(450.0, 100), (600.0, 300)])
        self.assertAlmostEqual(plan_cost(plan), 100 * 5 + 300 * 3)
        self.assertAlmostEqual(plan.fuel_at_arrival_miles, 0)

    def test_fills_up_at_cheap_station(self):
        plan = plan_fuel_stops([300, 700], [2.0, 6.0], 1100, 500, 500)
        # Fill to 500 at the cheap stop (buy 300), arrive at 700 with 100 left, buy 300 more.
        self.assertEqual([round(p.miles_of_fuel) for p in plan.purchases], [300, 300])

    def test_gap_longer_than_range_raises(self):
        with self.assertRaises(InfeasibleRouteError):
            plan_fuel_stops([100, 700], [3.0, 3.0], 1000, 500, 500)

    def test_matches_exact_dp_on_random_instances(self):
        rnd = random.Random(42)
        for _ in range(300):
            total = rnd.randint(15, 40)
            rng = rnd.randint(5, 10)
            k = rnd.randint(1, 8)
            miles = rnd.sample(range(1, total), min(k, total - 1))
            prices = [round(rnd.uniform(2.5, 5.0), 2) for _ in miles]
            start = rnd.randint(1, rng)
            expected = brute_force_cost(miles, prices, total, rng, start)
            try:
                got = plan_cost(plan_fuel_stops(miles, prices, total, rng, start))
            except InfeasibleRouteError:
                got = float("inf")
            self.assertAlmostEqual(got, expected, places=6,
                                   msg=f"miles={miles} prices={prices} total={total} rng={rng} start={start}")


def brute_force_with_penalty(miles, prices, total, rng, start_fuel, penalty):
    """Exact integer DP: fuel cost + penalty per stop (a stop = buying > 0)."""
    stations = sorted(zip(miles, prices))
    pos = [0] + [m for m, _ in stations] + [total]
    price = [None] + [p for _, p in stations] + [None]

    @lru_cache(maxsize=None)
    def best(i, fuel):
        if i == len(pos) - 1:
            return 0.0
        options = []
        buys = range(0, rng - fuel + 1) if price[i] is not None else [0]
        d = pos[i + 1] - pos[i]
        for b in buys:
            if fuel + b >= d:
                options.append((b * price[i] + penalty if b else 0.0) + best(i + 1, fuel + b - d))
        return min(options) if options else float("inf")

    return best(0, start_fuel)


class StopPenaltyTests(SimpleTestCase):
    def test_matches_exact_dp_with_stop_penalty(self):
        from routing.services.fuel_optimizer import plan_with_stop_penalty

        rnd = random.Random(11)
        checked = 0
        for _ in range(400):
            total = rnd.randint(15, 45)
            rng = rnd.randint(5, 12)
            miles = rnd.sample(range(1, total), min(rnd.randint(2, 10), total - 1))
            prices = [round(rnd.uniform(2.5, 5.0), 2) for _ in miles]
            start = rnd.randint(1, rng)
            penalty = rnd.choice([0.5, 2.0, 5.0, 12.0])
            expected = brute_force_with_penalty(miles, prices, total, rng, start, penalty)
            try:
                plan = plan_with_stop_penalty(miles, prices, total, rng, start, 1.0, penalty)
                got = plan.cost + penalty * len(plan.purchases)
            except InfeasibleRouteError:
                got = float("inf")
            self.assertAlmostEqual(got, expected, places=6, msg=(
                f"miles={miles} prices={prices} total={total} rng={rng} start={start} pen={penalty}"))
            checked += got != float("inf")
        self.assertGreater(checked, 100)

    def test_penalty_never_adds_stops_and_reports_cheapest(self):
        from routing.services.fuel_optimizer import plan_with_stop_penalty

        rnd = random.Random(7)
        for _ in range(100):
            miles = sorted(rnd.uniform(0, 2000) for _ in range(120))
            prices = [round(rnd.uniform(2.8, 3.6), 3) for _ in miles]
            try:
                pure = plan_with_stop_penalty(miles, prices, 2000, 500, 500, 10, 0)
            except InfeasibleRouteError:
                continue
            tuned = plan_with_stop_penalty(miles, prices, 2000, 500, 500, 10, 10)
            self.assertLessEqual(len(tuned.purchases), len(pure.purchases))
            self.assertGreaterEqual(tuned.cost / 10 + 1e-9, pure.cost / 10)
            self.assertLessEqual(tuned.cost / 10 + 10 * len(tuned.purchases),
                                 pure.cost / 10 + 10 * len(pure.purchases) + 1e-6)
            self.assertAlmostEqual(tuned.cheapest_possible_cost, pure.cost / 10)
            # Purchases are feasible: never more than a tank, never run dry.
            fuel, at = 500.0, 0.0
            for p in tuned.purchases:
                fuel -= p.mile - at
                self.assertGreaterEqual(fuel, -1e-6)
                fuel += p.miles_of_fuel
                self.assertLessEqual(fuel, 500 + 1e-6)
                at = p.mile
            self.assertGreaterEqual(fuel - (2000 - at), -1e-6)

from __future__ import annotations

import random
from dataclasses import dataclass

import numpy as np
import pytest
from scipy.optimize import linprog

from routing.services.optimizer import InfeasibleRoute, plan_fuel
from routing.services.stations import Station


@dataclass
class FakeStation:
    price: float

    def as_public_dict(self) -> dict:
        return {"name": "test", "price": self.price}


def candidate(mile: float, price: float) -> dict:
    return {
        "mile": mile,
        "station": FakeStation(price),
        "detour_miles": 0.0,
    }


def lp_optimum(
    candidates: list[dict],
    total_miles: float,
    *,
    mpg: float = 10.0,
    tank_gallons: float = 50.0,
    initial_fuel_gallons: float = 50.0,
) -> float | None:
    """Independent reference: exact linear program over purchase amounts."""
    points = sorted(candidates, key=lambda item: item["mile"])
    miles = [item["mile"] for item in points]
    prices = [item["station"].price for item in points]
    legs = []
    previous = 0.0
    for mile in miles:
        legs.append((mile - previous) / mpg)
        previous = mile
    legs.append((total_miles - previous) / mpg)

    count = len(points)
    if count == 0:
        return 0.0 if legs[0] <= initial_fuel_gallons + 1e-9 else None

    cumulative = np.cumsum(legs)  # cumulative[i] = fuel used through arrival at station i
    a_ub = []
    b_ub = []

    for index in range(count):
        row = np.zeros(count)
        if index > 0:
            row[:index] = -1.0
        a_ub.append(row)
        b_ub.append(initial_fuel_gallons - cumulative[index])

        row = np.zeros(count)
        row[: index + 1] = 1.0
        a_ub.append(row)
        b_ub.append(tank_gallons - initial_fuel_gallons + cumulative[index])

    row = np.ones(count)
    a_ub.append(-row)
    b_ub.append(initial_fuel_gallons - cumulative[-1])

    result = linprog(
        c=np.asarray(prices, dtype=float),
        A_ub=np.asarray(a_ub, dtype=float),
        b_ub=np.asarray(b_ub, dtype=float),
        bounds=[(0.0, None)] * count,
        method="highs",
    )
    if not result.success:
        return None
    return float(result.fun)


def test_single_cheap_station_midway():
    plan = plan_fuel(
        [candidate(250, 4.5), candidate(500, 3.0), candidate(750, 3.5)],
        1000,
        mpg=10,
        tank_gallons=50,
        initial_fuel_gallons=50,
    )
    assert len(plan.stops) == 1
    assert plan.stops[0]["mile"] == 500
    assert plan.stops[0]["cost"] == pytest.approx(150.0, abs=0.01)
    assert plan.total_purchases_cost == pytest.approx(150.0, abs=0.01)


def test_short_trip_with_full_tank_needs_no_purchase():
    plan = plan_fuel([candidate(100, 3.0)], 300, mpg=10, tank_gallons=50, initial_fuel_gallons=50)
    assert plan.stops == []
    assert plan.total_purchases_cost == 0.0
    assert plan.leftover_gallons == pytest.approx(20.0, abs=0.01)


def test_infeasible_gap_reports_miles():
    with pytest.raises(InfeasibleRoute) as excinfo:
        plan_fuel([candidate(10, 3.0)], 1000, mpg=10, tank_gallons=50, initial_fuel_gallons=50)
    assert excinfo.value.gap_miles == pytest.approx(990.0, abs=0.1)
    assert excinfo.value.range_miles == pytest.approx(500.0)


def test_zero_stations_feasible_only_within_range():
    plan = plan_fuel([], 400, mpg=10, tank_gallons=50, initial_fuel_gallons=50)
    assert plan.stops == []
    with pytest.raises(InfeasibleRoute):
        plan_fuel([], 600, mpg=10, tank_gallons=50, initial_fuel_gallons=50)


def test_greedy_matches_linear_program_reference():
    rng = random.Random(20260408)
    checked = 0
    for _ in range(250):
        gaps = [rng.uniform(20, 340) for _ in range(rng.randint(1, 6))]
        gaps.append(rng.uniform(20, 340))
        positions = []
        running = 0.0
        for gap in gaps[:-1]:
            running += gap
            positions.append(round(running, 2))
        total = round(running + gaps[-1], 2)
        candidates = [candidate(mile, round(rng.uniform(2.5, 5.5), 3)) for mile in positions]

        expected = lp_optimum(candidates, total)
        assert expected is not None
        plan = plan_fuel(
            candidates,
            total,
            mpg=10,
            tank_gallons=50,
            initial_fuel_gallons=50,
        )
        assert plan.total_purchases_cost == pytest.approx(expected, abs=0.02), (
            positions,
            total,
            expected,
            plan.total_purchases_cost,
        )
        checked += 1
    assert checked == 250


def test_greedy_never_beats_reference_on_tight_spacing():
    """Very dense stations and mixed prices stress the 'next cheaper' rule."""
    rng = random.Random(7)
    for _ in range(80):
        total = rng.uniform(500, 1500)
        count = rng.randint(3, 10)
        positions = sorted(rng.uniform(1, total - 1) for _ in range(count))
        candidates = [candidate(round(mile, 2), round(rng.uniform(2.5, 5.5), 3)) for mile in positions]
        expected = lp_optimum(candidates, total)
        if expected is None:
            continue  # random spacing produced a gap longer than the 500-mile range
        plan = plan_fuel(candidates, total, mpg=10, tank_gallons=50, initial_fuel_gallons=50)
        assert plan.total_purchases_cost == pytest.approx(expected, abs=0.05)

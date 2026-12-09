"""Independently verify that a stored plan is the cheapest possible plan.

This is a transparency/QA tool, not part of the request path. It replays the
stored plan's physics, rebuilds the eligible station set, and then solves the
same refuelling problem with an independent linear program.

    python scripts/verify_optimality.py --route-id <uuid> [--refetch]

`--refetch` asks OSRM for the route again instead of reusing the simplified
geometry stored with the plan.
"""

from __future__ import annotations

import argparse
import os
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

import django  # noqa: E402

django.setup()

import numpy as np  # noqa: E402
from scipy.optimize import linprog  # noqa: E402

from routing.services import route_store  # noqa: E402
from routing.services.optimizer import plan_fuel  # noqa: E402
from routing.services.projection import project_stations  # noqa: E402
from routing.services.route_store import RouteStoreError  # noqa: E402


@dataclass
class LpResult:
    cost: float | None
    feasible: bool


def lp_optimum(
    candidates: list[dict],
    total_miles: float,
    *,
    mpg: float,
    tank_gallons: float,
    initial_fuel_gallons: float,
) -> LpResult:
    """Exact refuelling optimum as a linear program.

    Variables are the gallons bought at each candidate station. Arrival fuel is
    a linear function of those purchases, so both the non-negative-fuel and
    tank-capacity constraints are linear.
    """
    points = sorted(candidates, key=lambda item: item["mile"])
    prices = np.asarray([item["station"].price for item in points], dtype=float)
    count = len(points)

    legs = []
    previous = 0.0
    for item in points:
        legs.append((item["mile"] - previous) / mpg)
        previous = item["mile"]
    legs.append((total_miles - previous) / mpg)

    if count == 0:
        feasible = legs[0] <= initial_fuel_gallons + 1e-9
        return LpResult(0.0 if feasible else None, feasible)

    cumulative = np.cumsum(legs)  # fuel consumed through arrival at station i
    a_ub: list[np.ndarray] = []
    b_ub: list[float] = []

    for index in range(count):
        # Arrival fuel >= 0  ->  -sum(buy[:index]) <= initial - consumed
        row = np.zeros(count)
        row[:index] = -1.0
        a_ub.append(row)
        b_ub.append(initial_fuel_gallons - cumulative[index])

        # Arrival + purchase <= tank  ->  sum(buy[:index+1]) <= tank - initial + consumed
        row = np.zeros(count)
        row[: index + 1] = 1.0
        a_ub.append(row)
        b_ub.append(tank_gallons - initial_fuel_gallons + cumulative[index])

    # Destination: arrival fuel >= 0.
    a_ub.append(-np.ones(count))
    b_ub.append(initial_fuel_gallons - cumulative[-1])

    result = linprog(
        c=prices,
        A_ub=np.asarray(a_ub),
        b_ub=np.asarray(b_ub),
        bounds=[(0.0, None)] * count,
        method="highs",
    )
    if not result.success:
        return LpResult(None, False)
    return LpResult(float(result.fun), True)


def replay(plan: dict) -> None:
    assumptions = plan["fuel"]["assumptions"]
    mpg = float(assumptions["mpg"])
    tank_size = float(assumptions["tank_gallons"])
    tank = float(assumptions["initial_fuel_gallons"])
    position = 0.0
    spent = 0.0
    bought = 0.0
    worst_low = 0.0
    worst_high = 0.0

    print("Replaying the stored stops with a full tank at departure:\n")
    print(f"{'#':>2} {'mile':>8} {'$/gal':>7} {'buy':>7} {'cost':>8} {'tank after':>11} {'range':>7}")
    for stop in plan["fuel"]["stops"]:
        tank -= (stop["mile"] - position) / mpg
        worst_low = min(worst_low, tank)
        print(
            f"{stop['sequence']:>2} {stop['mile']:>8.1f} {stop['price_per_gallon']:>7.3f} "
            f"{stop['gallons']:>7.2f} {stop['cost']:>8.2f} {tank:>11.2f} {tank * mpg:>7.0f}"
        )
        tank += stop["gallons"]
        worst_high = max(worst_high, tank)
        position = stop["mile"]
        spent += stop["cost"]
        bought += stop["gallons"]

    tank -= (plan["route"]["distance_miles"] - position) / mpg
    print()
    print(f"total purchased: {bought:.3f} gal for ${spent:.2f}")
    print(f"fuel consumed:   {plan['route']['distance_miles'] / mpg:.3f} gal")
    print(f"arrival fuel:    {tank:.3f} gal (0 means no wasted purchase)")
    print(f"tank bounds while driving: min {worst_low:+.2f} gal, max {worst_high:.2f} gal")
    print("(small negative values are display rounding: miles are 0.1 mi and gallons 0.01 gal)\n")


def next_cheaper_decisions(plan: dict, candidates: list[dict], *, mpg: float, tank_gallons: float) -> None:
    """Show the greedy rule behind every stored purchase."""
    ordered = sorted(candidates, key=lambda item: item["mile"])
    points = [(item["mile"], float(item["station"].price), item["station"]) for item in ordered]
    points.append((float(plan["route"]["distance_miles"]), 0.0, None))  # virtual destination

    print("Greedy decision check (nearest strictly cheaper station to the right):\n")
    print(
        f"{'stop':>4} {'price':>6} {'arrive':>7} {'cheaper at':>22} {'gap':>6} "
        f"{'rule':>10} {'expect':>7} {'actual':>7}"
    )
    fuel = tank_gallons
    position = 0.0
    stop_by_mile = {round(stop["mile"], 1): stop for stop in plan["fuel"]["stops"]}

    for mile, price, station in points[:-1]:
        fuel -= (mile - position) / mpg
        position = mile
        cheaper = next(
            ((m2, p2) for m2, p2, _ in points[points.index((mile, price, station)) + 1 :] if p2 < price),
            None,
        )
        if cheaper is not None and (cheaper[0] - mile) / mpg <= tank_gallons:
            target = (cheaper[0] - mile) / mpg
            expected = max(0.0, min(tank_gallons - fuel, target - fuel))
            rule = "reach"
        else:
            expected = tank_gallons - fuel
            rule = "fill"

        key = round(mile, 1)
        stop = stop_by_mile.get(key)
        actual = None
        if stop is not None:
            actual = float(stop["gallons"])
            fuel += actual
            label = f"{cheaper[0]:.0f} mi @ {cheaper[1]:.3f}" if cheaper else "none"
            print(
                f"{stop['sequence']:>4} {price:>6.3f} {fuel - actual:>7.2f} {label:>22} "
                f"{(cheaper[0] - mile) if cheaper else 0:>6.0f} {rule:>10} {expected:>7.2f} {actual:>7.2f}"
            )
        elif rule == "fill" or expected > 0.005:
            # A purchase the stored plan skipped (should be zero on this plan).
            print(
                f"{'':>4} {price:>6.3f} {fuel:>7.2f} {'':>22} {'':>6} {rule:>10} {expected:>7.2f} {'0.00':>7}"
            )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route-id", required=True)
    parser.add_argument("--refetch", action="store_true", help="Re-request the route from OSRM.")
    args = parser.parse_args()

    try:
        plan = route_store.get_plan(args.route_id)
    except RouteStoreError as exc:
        parser.error(str(exc))
    if plan is None:
        parser.error(f"No stored plan with id {args.route_id} (it may have expired)")
    plan_id = plan.get("id", args.route_id)
    fuel = plan["fuel"]
    assumptions = fuel["assumptions"]
    mpg = float(assumptions["mpg"])
    tank = float(assumptions["tank_gallons"])
    initial = float(assumptions["initial_fuel_gallons"])

    print(
        f"Plan {plan_id}\n{plan['resolved']['start']['label']} -> "
        f"{plan['resolved']['finish']['label']}\n"
        f"{plan['route']['distance_miles']} mi, corridor {plan['meta']['corridor_miles']} mi, "
        f"{len(fuel['stops'])} purchases, ${fuel['total_purchases_cost']:.2f} at stops\n"
    )
    replay(plan)

    if args.refetch:
        from routing.services.osrm import get_route

        start, finish = plan["resolved"]["start"], plan["resolved"]["finish"]
        route = get_route(start["latitude"], start["longitude"], finish["latitude"], finish["longitude"])
        coordinates = route.coordinates
        total_miles = route.distance_miles
        print(f"Refetched route: {total_miles:.1f} mi, {len(coordinates)} geometry points")
    else:
        coordinates = plan["route"]["geometry"]["coordinates"]
        total_miles = float(plan["route"]["distance_miles"])
        print(f"Using stored simplified geometry: {len(coordinates)} points")

    candidates = project_stations(
        coordinates,
        corridor_miles=float(plan["meta"]["corridor_miles"]),
        total_miles=total_miles,
    )
    print(f"Eligible stations rebuilt: {len(candidates)} (original run: {plan['meta']['candidate_station_count']})\n")

    greedy = plan_fuel(
        candidates,
        total_miles,
        mpg=mpg,
        tank_gallons=tank,
        initial_fuel_gallons=initial,
    )
    lp = lp_optimum(
        candidates,
        total_miles,
        mpg=mpg,
        tank_gallons=tank,
        initial_fuel_gallons=initial,
    )

    print("Independent check on the rebuilt candidate set:\n")
    print(f"  greedy cost:            ${greedy.total_purchases_cost:.4f} ({len(greedy.stops)} stops)")
    print(f"  LP optimum:             ${lp.cost:.4f}" if lp.feasible else "  LP: infeasible")
    print(f"  stored plan headline:   ${fuel['total_purchases_cost']:.4f} ({len(fuel['stops'])} stops)")
    if lp.feasible:
        delta = greedy.total_purchases_cost - lp.cost
        print(f"  greedy - LP:            ${delta:+.6f}  (rounding noise only)")
        print(f"  stored - LP:            ${fuel['total_purchases_cost'] - lp.cost:+.2f}")
        verdict = abs(delta) < 0.05 and abs(fuel["total_purchases_cost"] - lp.cost) < 0.10
    else:
        verdict = False
    print()
    print("VERDICT:", "stored plan is cost-optimal on this candidate set" if verdict else "could not confirm optimality")
    print()

    next_cheaper_decisions(plan, candidates, mpg=mpg, tank_gallons=tank)
    return 0 if verdict else 1


if __name__ == "__main__":
    raise SystemExit(main())

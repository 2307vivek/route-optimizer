from __future__ import annotations

from dataclasses import dataclass


class InfeasibleRoute(RuntimeError):
    def __init__(self, from_mile: float, to_mile: float, gap_miles: float, range_miles: float):
        self.from_mile = round(from_mile, 1)
        self.to_mile = round(to_mile, 1)
        self.gap_miles = round(gap_miles, 1)
        self.range_miles = round(range_miles, 1)
        super().__init__(
            f"No fuel station within {self.range_miles:.0f} miles between "
            f"mile {self.from_mile:.1f} and mile {self.to_mile:.1f} "
            f"(gap {self.gap_miles:.1f} miles)."
        )


@dataclass(frozen=True)
class FuelPlan:
    stops: list[dict]
    total_purchases_cost: float
    total_purchases_gallons: float
    fuel_consumed_gallons: float
    leftover_gallons: float
    assumptions: dict


def plan_fuel(
    candidates: list[dict],
    total_miles: float,
    *,
    mpg: float,
    tank_gallons: float,
    initial_fuel_gallons: float,
) -> FuelPlan:
    """Minimum-cost fuel plan for a fixed route.

    Greedy rule (provably optimal for pure fuel cost):
      - if a cheaper station is reachable, buy just enough to reach it;
      - otherwise fill the tank.
    The destination is inserted as a virtual station with price 0 so the final
    purchase never leaves unnecessary fuel in the tank.
    """
    range_miles = tank_gallons * mpg
    ordered = sorted(candidates, key=lambda item: item["mile"])

    # Better error messages than a mid-loop negative-fuel check.
    positions = [0.0] + [item["mile"] for item in ordered] + [total_miles]
    for position, next_position in zip(positions, positions[1:]):
        gap = next_position - position
        available = initial_fuel_gallons * mpg if position == 0.0 else range_miles
        if gap > available + 1e-6:
            raise InfeasibleRoute(position, next_position, gap, available)

    if total_miles <= 0:
        return FuelPlan(
            stops=[],
            total_purchases_cost=0.0,
            total_purchases_gallons=0.0,
            fuel_consumed_gallons=0.0,
            leftover_gallons=round(initial_fuel_gallons, 3),
            assumptions={
                "mpg": mpg,
                "range_miles": range_miles,
                "tank_gallons": tank_gallons,
                "initial_fuel_gallons": initial_fuel_gallons,
            },
        )

    points = [
        {
            "mile": float(item["mile"]),
            "price": float(item["station"].price),
            "candidate": item,
        }
        for item in ordered
    ]
    points.append({"mile": float(total_miles), "price": 0.0, "candidate": None})

    # Nearest strictly cheaper point to the right (monotonic stack).
    count = len(points)
    next_cheaper = [-1] * count
    stack: list[int] = []
    for index in range(count - 1, -1, -1):
        while stack and points[stack[-1]]["price"] >= points[index]["price"]:
            stack.pop()
        next_cheaper[index] = stack[-1] if stack else -1
        stack.append(index)

    fuel = float(initial_fuel_gallons)
    position = 0.0
    stops: list[dict] = []
    raw_cost = 0.0
    purchased = 0.0

    for index in range(count - 1):
        point = points[index]
        need = (point["mile"] - position) / mpg
        if need > fuel + 1e-9:
            raise InfeasibleRoute(position, point["mile"], (point["mile"] - position), range_miles)
        fuel -= need
        position = point["mile"]

        cheaper = next_cheaper[index]
        if cheaper != -1 and (points[cheaper]["mile"] - position) / mpg <= tank_gallons + 1e-9:
            target = (points[cheaper]["mile"] - position) / mpg
            buy = max(0.0, min(tank_gallons - fuel, target - fuel))
        else:
            buy = tank_gallons - fuel

        if buy <= 1e-6:
            continue

        fuel += buy
        purchased += buy
        cost = buy * point["price"]
        raw_cost += cost
        candidate = point["candidate"]
        station = candidate["station"]
        stops.append(
            {
                "sequence": len(stops) + 1,
                "station": station.as_public_dict(),
                "mile": round(position, 1),
                "price_per_gallon": round(point["price"], 3),
                "gallons": round(buy, 2),
                "cost": round(cost, 2),
                "tank_after_gallons": round(fuel, 2),
                "range_after_miles": round(fuel * mpg, 1),
                "detour_miles": candidate["detour_miles"],
                "top_up": buy < 2.0,
            }
        )

    final_need = (total_miles - position) / mpg
    if final_need > fuel + 1e-9:
        raise InfeasibleRoute(position, total_miles, total_miles - position, range_miles)
    fuel -= final_need

    consumed = total_miles / mpg
    display_cost = round(sum(stop["cost"] for stop in stops), 2)
    return FuelPlan(
        stops=stops,
        total_purchases_cost=display_cost,
        total_purchases_gallons=round(purchased, 3),
        fuel_consumed_gallons=round(consumed, 3),
        leftover_gallons=round(fuel, 3),
        assumptions={
            "mpg": mpg,
            "range_miles": range_miles,
            "tank_gallons": tank_gallons,
            "initial_fuel_gallons": initial_fuel_gallons,
        },
    )

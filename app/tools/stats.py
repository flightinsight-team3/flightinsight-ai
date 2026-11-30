"""Flight-weighted totals shared by the route and delay tools, so rates combine correctly
(a route with 400 flights counts more than one with 40)."""

from __future__ import annotations


class Sums:
    """Add up route or airline stats. Rates are weighted by completed flights."""

    def __init__(self):
        self.flights = self.cancelled = self.completed = 0
        self.on_time = self.delay_minutes = 0.0
        self.delay_weight = self.on_time_weight = 0

    def add(self, stats: dict) -> None:
        flights = stats.get("flights") or 0
        cancelled = stats.get("cancelled") or 0
        completed = stats.get("completed_flights")
        if completed is None:
            completed = flights - cancelled - (stats.get("diverted") or 0)
        self.flights += flights
        self.cancelled += cancelled
        self.completed += completed
        if stats.get("on_time_rate") is not None:
            self.on_time += stats["on_time_rate"] * completed
            self.on_time_weight += completed
        if stats.get("avg_arr_delay_min") is not None:
            self.delay_minutes += stats["avg_arr_delay_min"] * completed
            self.delay_weight += completed

    def stats(self) -> dict:
        return {
            "flights": self.flights,
            "on_time_rate": ratio(self.on_time, self.on_time_weight),
            "avg_arr_delay_min": ratio(self.delay_minutes, self.delay_weight, 1),
            "cancel_rate": ratio(self.cancelled, self.flights),
        }


def ratio(part: float, whole: float, digits: int = 4) -> float | None:
    return round(part / whole, digits) if whole else None

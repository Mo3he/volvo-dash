"""Totals over a set of trips and charges, and the same month by month.

Worked out when asked, so it is always in step with edits and rebuilds. A trip
or charge belongs to the month it started in, in local time, even when it ends
in the next one.
"""

from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from .db import DB

# The figures that are compared with the previous month and a year earlier.
COMPARED = (
    "trips", "distance_km", "drive_seconds", "used_kwh", "efficiency", "charges",
    "ac_kwh", "dc_kwh", "charged_kwh", "cost", "cost_per_100km", "temp_c",
)


def totals(trips: list[Any], charges: list[dict[str, Any]]) -> dict[str, Any]:
    """Sums and averages. `charges` carry `energy_billed_kwh` and `cost`."""
    measured = [t for t in trips if t["energy_kwh"] is not None and t["distance_km"]]
    measured_km = sum(t["distance_km"] for t in measured)
    measured_kwh = sum(t["energy_kwh"] for t in measured)
    charged = sum(c["energy_billed_kwh"] or 0 for c in charges)
    dc = sum(c["energy_billed_kwh"] or 0 for c in charges if c["charge_type"] == "DC")
    # Cost per 100 km is the price paid per kWh times the energy driving used per
    # 100 km. Dividing charge costs by distance would count a charge before the
    # distance it pays for has been driven.
    priced = [c for c in charges if c["cost"] is not None and c["energy_billed_kwh"]]
    priced_kwh = sum(c["energy_billed_kwh"] for c in priced)
    price = sum(c["cost"] for c in priced) / priced_kwh if priced_kwh else None
    per_100 = measured_kwh / measured_km * 100 if measured_km >= 20 else None
    return {
        "trips": len(trips),
        "distance_km": round(sum(t["distance_km"] or 0 for t in trips), 1),
        "used_kwh": round(sum(t["energy_kwh"] or 0 for t in trips), 1),
        # Total energy over total distance: whole-percent SoC makes single trips
        # jumpy, but the errors cancel over many.
        "efficiency": round(per_100, 1) if per_100 is not None else None,
        "drive_seconds": sum(t["ended_at"] - t["started_at"] for t in trips),
        "charges": len(charges),
        "charged_kwh": round(charged, 1),
        "ac_kwh": round(charged - dc, 1),
        "dc_kwh": round(dc, 1),
        "cost": round(sum(c["cost"] or 0 for c in charges), 2),
        "unpriced_charges": sum(1 for c in charges if c["cost"] is None),
        "price_per_kwh": round(price, 2) if price is not None else None,
        "cost_per_100km": round(price * per_100, 2) if price is not None and per_100 is not None else None,
    }


def _figures(trips: list[Any], charges: list[dict[str, Any]]) -> dict[str, Any]:
    """`totals`, but with nothing measured or priced as unknown instead of zero."""
    row = totals(trips, charges)
    if trips and all(t["energy_kwh"] is None for t in trips):
        row["used_kwh"] = None
    if charges and row["unpriced_charges"] == len(charges):
        row["cost"] = None
    temps = [t["temp_c"] for t in trips if t["temp_c"] is not None]
    row["temp_c"] = round(sum(temps) / len(temps), 1) if temps else None
    return row


def _same_point(month: date, now: datetime) -> float:
    """The same day and time in another month, or its end when it is shorter."""
    following = _next_month(month)
    end = datetime(following.year, following.month, 1, tzinfo=now.tzinfo)
    if now.day > (following - month).days:
        return end.timestamp()
    return now.replace(year=month.year, month=month.month).timestamp()


def _next_month(month: date) -> date:
    return date(month.year + month.month // 12, month.month % 12 + 1, 1)


def _odometer(db: DB, start: float, end: float) -> tuple[float | None, float | None]:
    """The car's last reading by the start and by the end of a month.

    Unknown for a month with nothing logged at all, rather than a figure carried
    over from before it.
    """
    if not db.one("SELECT 1 FROM observations WHERE t >= ? AND t < ? LIMIT 1", start, end):
        return None, None

    def last_before(ts: float) -> float | None:
        # By the car's own time; a reading can be fetched a while after it was taken.
        row = db.one(
            "SELECT odometer_km FROM observations WHERE odometer_km IS NOT NULL "
            "AND t < ? AND COALESCE(odometer_ts, t) < ? ORDER BY t DESC LIMIT 1", ts + 86400, ts)
        return row["odometer_km"] if row else None

    first = last_before(start)
    if first is None:  # logging began during this month
        row = db.one(
            "SELECT odometer_km FROM observations WHERE odometer_km IS NOT NULL "
            "AND t >= ? AND t < ? ORDER BY t LIMIT 1", start, end)
        first = row["odometer_km"] if row else None
    return first, last_before(end)


def _change(row: dict[str, Any], other: dict[str, Any] | None) -> dict[str, Any] | None:
    """`row` minus `other`, or None when either month has no trips or charges."""
    if other is None or not all(m["trips"] or m["charges"] for m in (row, other)):
        return None
    return {
        k: None if row[k] is None or other[k] is None else round(row[k] - other[k], 2)
        for k in COMPARED
    }


def monthly(db: DB, trips: list[Any], charges: list[dict[str, Any]], tz: ZoneInfo,
            now: float) -> list[dict[str, Any]]:
    """One row per calendar month from the first logged data to now, oldest first.

    The month so far is compared with the same days of the earlier months.
    """
    observed = db.one("SELECT MIN(t) t FROM observations")["t"]
    firsts = [r["started_at"] for r in [*trips, *charges]] + ([observed] if observed else [])
    if not firsts:
        return []
    since = min(firsts)

    def month_of(ts: float) -> date:
        return datetime.fromtimestamp(ts, tz).date().replace(day=1)

    by_month: dict[date, tuple[list[Any], list[dict[str, Any]]]] = {}
    for i, items in enumerate((trips, charges)):
        for item in items:
            by_month.setdefault(month_of(item["started_at"]), ([], []))[i].append(item)

    rows: dict[date, dict[str, Any]] = {}
    month, current = month_of(since), month_of(now)
    while month <= current:
        following = _next_month(month)
        start, end = (datetime(d.year, d.month, 1, tzinfo=tz).timestamp() for d in (month, following))
        t, c = by_month.get(month, ([], []))
        row = _figures(t, c)
        row["odo_start"], row["odo_end"] = _odometer(db, start, end)
        rows[month] = {
            "month": month.strftime("%Y-%m"),
            "to_date": month == current,
            # Set on the first month, which logging usually began part way through.
            "logged_from": since if not rows else None,
            **row,
        }
        month = following

    def compared(earlier: date, month: date) -> dict[str, Any] | None:
        """The earlier month; for the month so far, only up to the same day and time."""
        if month != current or earlier not in rows:
            return rows.get(earlier)
        until = _same_point(earlier, datetime.fromtimestamp(now, tz))
        t, c = ([x for x in items if x["started_at"] < until]
                for items in by_month.get(earlier, ([], [])))
        return _figures(t, c)

    for month, row in rows.items():
        previous = date(month.year - (month.month == 1), (month.month - 2) % 12 + 1, 1)
        row["vs_previous"] = _change(row, compared(previous, month))
        row["vs_last_year"] = _change(row, compared(month.replace(year=month.year - 1), month))
    return list(rows.values())

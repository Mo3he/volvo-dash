"""Month by month: boundaries, comparisons, gaps and the export."""

import asyncio
import csv
import io
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from volvodash import app as webapp
from volvodash import sim
from volvodash.clock import ManualClock
from volvodash.db import DB

TZ = ZoneInfo("Europe/Stockholm")


def at(*args):
    return datetime(*args, tzinfo=TZ).timestamp()


@pytest.fixture
def app(monkeypatch):
    """The web app on an empty database, at noon on 10 December 2026."""
    db = DB(":memory:")
    db.set("settings", {"timezone": "Europe/Stockholm"})
    clock = ManualClock(at(2026, 12, 10, 12))
    monkeypatch.setattr(webapp.ctx, "db", db, raising=False)
    monkeypatch.setattr(webapp.ctx, "clock", clock, raising=False)
    monkeypatch.setattr(webapp.ctx, "collector", SimpleNamespace(obs=SimpleNamespace(soc=None)), raising=False)

    def trip(start, minutes=30, km=50.0, energy=10.0, temp=None):
        db.insert("trips", {"started_at": start, "ended_at": start + minutes * 60,
                            "distance_km": km, "energy_kwh": energy, "temp_c": temp})

    def charge(start, hours=2, kwh=20.0, price=0.5, kind="AC"):
        db.insert("charges", {"started_at": start, "ended_at": start + hours * 3600,
                              "charge_type": kind, "energy_kwh": kwh, "price_per_kwh": price})

    def odometer(ts, km):
        db.insert("observations", {"t": ts, "odometer_km": km, "odometer_ts": ts})

    def months():
        return {m["month"]: m for m in asyncio.run(webapp.months())}

    return SimpleNamespace(db=db, clock=clock, trip=trip, charge=charge, odometer=odometer, months=months)


def test_no_data_no_months(app):
    assert app.months() == {}


def test_months_follow_local_time(app):
    # 00:30 on 1 November in Sweden is still October in UTC.
    app.trip(at(2026, 11, 1, 0, 30))
    assert list(app.months()) == ["2026-11", "2026-12"]
    app.db.set("settings", {"timezone": "UTC"})
    assert list(app.months()) == ["2026-10", "2026-11", "2026-12"]


def test_spanning_midnight_at_month_end_counts_where_it_started(app):
    app.trip(at(2026, 10, 31, 23, 45), minutes=40, km=30.0)
    app.charge(at(2026, 10, 31, 23, 30), hours=4, kwh=40.0)
    app.trip(at(2026, 11, 1, 0, 0), km=5.0, energy=1.0)  # on the stroke of midnight
    m = app.months()
    assert (m["2026-10"]["trips"], m["2026-10"]["distance_km"], m["2026-10"]["drive_seconds"]) == (1, 30.0, 2400)
    assert (m["2026-10"]["charges"], m["2026-10"]["charged_kwh"], m["2026-10"]["cost"]) == (1, 40.0, 20.0)
    assert (m["2026-11"]["trips"], m["2026-11"]["distance_km"], m["2026-11"]["charges"]) == (1, 5.0, 0)


def test_figures_for_a_month(app):
    app.trip(at(2026, 11, 2, 8), km=60.0, energy=12.0, temp=4.0)
    app.trip(at(2026, 11, 3, 8), km=40.0, energy=6.0, temp=8.0)
    app.charge(at(2026, 11, 2, 22), kwh=30.0, price=0.2)
    app.charge(at(2026, 11, 20, 12), kwh=10.0, price=0.6, kind="DC")
    m = app.months()["2026-11"]
    assert (m["ac_kwh"], m["dc_kwh"], m["charged_kwh"], m["charges"]) == (30.0, 10.0, 40.0, 2)
    assert (m["used_kwh"], m["efficiency"], m["temp_c"]) == (18.0, 18.0, 6.0)
    assert m["cost"] == 12.0 and m["unpriced_charges"] == 0
    assert m["cost_per_100km"] == pytest.approx(0.3 * 18.0)


def test_unknown_is_not_zero(app):
    app.trip(at(2026, 11, 2, 8), km=10.0, energy=None)
    app.charge(at(2026, 11, 2, 22), price=None)
    m = app.months()["2026-11"]
    assert m["used_kwh"] is None and m["efficiency"] is None and m["temp_c"] is None
    assert m["cost"] is None and m["cost_per_100km"] is None and m["unpriced_charges"] == 1


def test_changes_against_the_month_before_and_a_year_earlier(app):
    app.trip(at(2025, 12, 5, 8), km=100.0, energy=25.0, temp=-5.0)
    app.trip(at(2026, 11, 5, 8), km=80.0, energy=16.0)
    app.trip(at(2026, 12, 5, 8), km=130.0, energy=27.3, temp=1.0)
    app.charge(at(2026, 12, 5, 22), kwh=20.0, price=0.5)
    m = app.months()
    dec = m["2026-12"]
    assert dec["to_date"] and not m["2026-11"]["to_date"]
    assert dec["vs_previous"]["distance_km"] == 50.0
    assert dec["vs_previous"]["efficiency"] == 1.0
    assert dec["vs_previous"]["trips"] == 0
    assert dec["vs_previous"]["charged_kwh"] == 20.0  # no charges in November is a real zero
    assert dec["vs_previous"]["temp_c"] is None  # no temperature in November
    assert dec["vs_previous"]["cost_per_100km"] is None  # nothing paid for in November
    assert dec["vs_last_year"]["distance_km"] == 30.0
    assert dec["vs_last_year"]["efficiency"] == -4.0
    assert dec["vs_last_year"]["temp_c"] == 6.0
    # Nothing before the first month, and no year earlier for November.
    assert m["2025-12"]["vs_previous"] is None and m["2025-12"]["vs_last_year"] is None
    assert m["2026-11"]["vs_last_year"] is None


def test_empty_months_are_listed_and_not_compared(app):
    app.trip(at(2026, 9, 15, 8))
    app.trip(at(2026, 11, 15, 8))
    m = app.months()
    assert list(m) == ["2026-09", "2026-10", "2026-11", "2026-12"]
    october = m["2026-10"]
    assert (october["trips"], october["distance_km"], october["charges"], october["cost"]) == (0, 0, 0, 0)
    assert october["efficiency"] is None and october["odo_start"] is None and october["odo_end"] is None
    assert october["vs_previous"] is None and m["2026-11"]["vs_previous"] is None
    assert m["2026-12"]["to_date"] and m["2026-12"]["trips"] == 0
    assert m["2026-09"]["logged_from"] == at(2026, 9, 15, 8) and october["logged_from"] is None


def test_odometer_at_each_end_of_the_month(app):
    app.odometer(at(2026, 10, 20, 9), 1000)
    app.odometer(at(2026, 10, 31, 18), 1100)
    app.odometer(at(2026, 11, 1, 0, 20), 1130)  # switched off just after midnight
    app.odometer(at(2026, 11, 28, 9), 1500)
    # Measured in November but only fetched in December.
    app.db.insert("observations", {"t": at(2026, 12, 1, 0, 3), "odometer_km": 1510,
                                   "odometer_ts": at(2026, 11, 30, 23, 58)})
    m = app.months()
    assert (m["2026-10"]["odo_start"], m["2026-10"]["odo_end"]) == (1000, 1100)
    assert (m["2026-11"]["odo_start"], m["2026-11"]["odo_end"]) == (1100, 1510)
    assert (m["2026-12"]["odo_start"], m["2026-12"]["odo_end"]) == (1510, 1510)


def test_export_is_the_same_table(app):
    app.trip(at(2026, 11, 5, 8), km=80.0)
    app.trip(at(2026, 12, 5, 8), km=130.0)
    response = asyncio.run(webapp.export_months())
    assert response.headers["content-disposition"] == 'attachment; filename="months.csv"'
    nov, dec = csv.DictReader(io.StringIO(response.body.decode()))
    assert (nov["month"], nov["distance_km"], nov["distance_km_vs_previous"]) == ("2026-11", "80.0", "")
    assert (dec["month"], dec["to_date"], dec["distance_km_vs_previous"]) == ("2026-12", "True", "50.0")
    assert dec["distance_km_vs_last_year"] == ""


def test_months_add_up_to_the_stats_totals(app, rig):
    r = rig("ex40")
    r.run(14)
    app.db = webapp.ctx.db = r.db
    app.clock.t = r.clock.t
    stats = asyncio.run(webapp.stats(SimpleNamespace(query_params={})))["totals"]
    months = app.months().values()
    for key in ("trips", "distance_km", "used_kwh", "charges", "charged_kwh", "dc_kwh", "cost"):
        assert sum(m[key] or 0 for m in months) == pytest.approx(stats[key], abs=0.2), key


def test_simulator_backfill_gives_a_year_and_more(app):
    start = at(2025, 10, 1, 5)
    until = at(2026, 12, 1, 5)
    car = sim.SimCar(start, mode="ex40")
    app.db.insert("places", {"name": "Home", "lat": sim.SPOTS["home"][1], "lon": sim.SPOTS["home"][2],
                             "radius_m": 150, "price_per_kwh": 0.14})
    sim.backfill(app.db, car, until)
    m = app.months()
    full = [v for k, v in m.items() if "2025-10" <= k <= "2026-11"]
    assert len(full) == 14
    assert all(v["trips"] > 20 and v["charges"] > 3 and v["cost"] and v["efficiency"] for v in full)
    assert m["2026-11"]["vs_last_year"] is not None
    # One car throughout: each month picks up the odometer where the last left it.
    assert all(a["odo_end"] == b["odo_start"] for a, b in zip(full, full[1:]))
    assert full[-1]["odo_end"] == pytest.approx(car.odo, abs=1)

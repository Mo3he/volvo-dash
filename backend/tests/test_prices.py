"""Prices with start dates, typed prices, and what Rebuild keeps."""

import asyncio
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from volvodash import app as webapp
from volvodash import db as database
from volvodash import sim
from volvodash.db import DB
from volvodash.detect import rebuild

HOME = {"name": "Home", "lat": sim.SPOTS["home"][1], "lon": sim.SPOTS["home"][2]}


def body(**values):
    async def json():
        return values
    return SimpleNamespace(json=json)


def call(handler, *args):
    return asyncio.run(handler(*args))


@pytest.fixture
def car(rig, monkeypatch):
    """A week of driving, a saved Home at 0.14, and at least three charges there."""
    r = rig("live")
    r.db.set("settings", {"timezone": "Europe/Stockholm", "default_price_per_kwh": 0.55})
    for name in ("db", "clock", "client", "collector"):
        monkeypatch.setattr(webapp.ctx, name, getattr(r, name), raising=False)
    r.run(7)
    r.home = call(webapp.add_place, body(**HOME, price_per_kwh=0.14))
    r.at_home = lambda: [c for c in r.charges() if c["place_id"] == r.home["id"]]
    assert len(r.at_home()) >= 3
    return r


def prices(charges):
    return [c["price_per_kwh"] for c in charges]


def test_new_price_leaves_older_charges_alone(car):
    assert set(prices(car.at_home())) == {0.14}
    last = car.at_home()[-1]
    day = webapp.datetime.fromtimestamp(last["started_at"], webapp._tz()).strftime("%Y-%m-%d")
    place = call(webapp.edit_place, car.home["id"], body(**HOME, price_per_kwh="0.2", price_from=day))
    assert [p["price_per_kwh"] for p in place["prices"]] == [0.2, 0.14]
    midnight = webapp._day_start(day)
    assert all(c["price_per_kwh"] == (0.2 if c["started_at"] >= midnight else 0.14) for c in car.at_home())
    assert 0.14 in prices(car.at_home())

    # From today, when no date is given: nothing so far changes.
    before = prices(car.at_home())
    place = call(webapp.edit_place, car.home["id"], body(**HOME, price_per_kwh=0.3))
    assert place["price_per_kwh"] == 0.3 and prices(car.at_home())[:-1] == before[:-1]

    # A rebuild gives each charge the price of its own day, not today's.
    now = prices(car.at_home())
    rebuild(car.db, car.collector.capacity)
    assert prices(car.at_home()) == now


def test_renaming_a_place_changes_no_price(car):
    call(webapp.edit_place, car.home["id"], body(**{**HOME, "name": "House"}, price_per_kwh=0.14))
    assert {c["place_name"] for c in car.at_home()} == {"House"}
    assert len(car.db.q("SELECT * FROM place_prices")) == 1


def test_typed_price_and_place_survive_everything(car):
    first, second = car.at_home()[:2]
    call(webapp.edit_charge, first["id"], body(price_per_kwh="0.99", place_name="Garage", note=""))
    # Saving the form without touching the price does not make it a typed one.
    call(webapp.edit_charge, second["id"], body(price_per_kwh="0.14", place_name="Home", note="x"))
    call(webapp.edit_place, car.home["id"], body(**HOME, price_per_kwh=0.2, price_from="2020-01-01"))
    rebuild(car.db, car.collector.capacity)

    kept = next(c for c in car.charges() if c["started_at"] == first["started_at"])
    other = next(c for c in car.charges() if c["started_at"] == second["started_at"])
    assert (kept["price_per_kwh"], kept["place_name"]) == (0.99, "Garage")
    assert (other["price_per_kwh"], other["place_name"], other["note"]) == (0.2, "Home", "x")

    # Emptied fields go back to the automatic ones.
    call(webapp.edit_charge, kept["id"], body(price_per_kwh="", place_name=""))
    back = car.db.one("SELECT * FROM charges WHERE id = ?", kept["id"])
    assert (back["price_per_kwh"], back["place_name"], back["price_manual"], back["place_manual"]) == (0.2, "Home", 0, 0)


def test_typing_a_saved_place_brings_its_price(car):
    away = next(c for c in car.charges() if c["place_id"] is None) if any(
        c["place_id"] is None for c in car.charges()) else None
    if away is None:  # make one: a charge the car gave no position for
        away = car.at_home()[0]
        car.db.update("charges", away["id"], {"place_id": None, "place_name": None, "lat": None,
                                              "lon": None, "price_per_kwh": 0.55})
    call(webapp.edit_charge, away["id"], body(price_per_kwh="0.55", place_name="home"))
    c = car.db.one("SELECT * FROM charges WHERE id = ?", away["id"])
    assert (c["place_id"], c["price_per_kwh"]) == (car.home["id"], 0.14)


def test_away_charges_keep_the_price_they_had(car):
    call(webapp.delete_place, car.home["id"])
    before = prices(car.charges())
    settings = car.db.get("settings")
    car.db.set("settings", settings | {"default_price_per_kwh": 0.9})
    rebuild(car.db, car.collector.capacity)
    assert prices(car.charges()) == before


def test_removing_a_price(car):
    pid = car.home["id"]
    with pytest.raises(HTTPException):
        call(webapp.delete_price, pid, car.home["prices"][0]["id"])
    place = call(webapp.edit_place, pid, body(**HOME, price_per_kwh=0.2, price_from="2020-01-01"))
    place = call(webapp.delete_price, pid, place["prices"][-1]["id"])
    # The first one left covers everything before it.
    assert [(p["starts_at"], p["price_per_kwh"]) for p in place["prices"]] == [(0, 0.2)]
    assert set(prices(car.at_home())) == {0.2}
    with pytest.raises(HTTPException):
        call(webapp.edit_place, pid, body(**HOME, price_per_kwh=0.3, price_from="soon"))
    with pytest.raises(HTTPException):
        call(webapp.edit_place, pid, body(**HOME, price_per_kwh=0.3, price_from="0026-12-23"))


def test_updating_an_old_database_changes_no_cost(tmp_path, monkeypatch):
    path = tmp_path / "volvodash.db"
    with monkeypatch.context() as m:
        m.setattr(database, "MIGRATIONS", database.MIGRATIONS[:5])
        old = DB(path)
        old.set("settings", {"default_price_per_kwh": 0.55})
        old.insert("places", {"id": 1, "name": "Home", "lat": 1, "lon": 1, "price_per_kwh": 0.14})
        old.insert("geocache", {"key": "k", "name": "Main Street"})
        rows = [(1, "Home", 0.14), (1, "Home", 0.5), (None, "Main Street", 0.55), (None, "Hotel", 0),
                (None, "Home", 0.55), (None, None, None)]
        for i, (place, name, price) in enumerate(rows):
            old.insert("charges", {"started_at": i, "ended_at": i, "place_id": place, "place_name": name,
                                   "price_per_kwh": price, "lat": None if i == 4 else 1})
        old.insert("events", {"id": 41, "ts": 1, "type": "plugged", "detail": "{}"})
        old.conn.close()

    db = DB(path)
    got = [tuple(r) for r in db.q("SELECT place_id, place_name, price_per_kwh, price_manual, place_manual "
                                  "FROM charges ORDER BY id")]
    assert [g[2] for g in got] == [r[2] for r in rows]
    assert [g[3:] for g in got] == [(0, 0), (1, 0), (0, 0), (1, 1), (1, 1), (0, 0)]
    assert got[4][0] == 1  # typed "Home" is the saved place
    assert [tuple(r) for r in db.q("SELECT place_id, starts_at, price_per_kwh FROM place_prices")] == [(1, 0, 0.14)]
    assert db.insert("events", {"ts": 2, "type": "plugged"}) == 42

    [copy] = (tmp_path / "backups").glob("volvodash-before-update-from-5-*.db")
    assert copy.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(copy) as c:
        assert c.execute("SELECT price_per_kwh FROM places").fetchone() == (0.14,)
    assert len(list(copy.parent.iterdir())) == 1


def test_rebuild_keeps_the_cost_at_a_place_without_a_price(car):
    call(webapp.delete_place, car.home["id"])
    call(webapp.add_place, body(**HOME, price_per_kwh=None))
    before = prices(car.charges())
    car.db.set("settings", car.db.get("settings") | {"default_price_per_kwh": 0.9})
    rebuild(car.db, car.collector.capacity)
    assert [c["place_name"] for c in car.charges()].count("Home") >= 3
    assert prices(car.charges()) == before


def test_a_name_typed_during_the_address_lookup_stays(car):
    c = car.charges()[0]
    car.db.update("charges", c["id"], {"place_name": None, "place_id": None, "lat": 1.0, "lon": 1.0})

    class Slow:
        async def place(self, lat, lon):
            car.db.update("charges", c["id"], {"place_name": "Hotel", "place_manual": 1})
            return "Main Street"

        async def temperature(self, *_):
            return None

    car.collector.enricher.lookups = Slow()
    asyncio.run(car.collector.enricher.run(car.clock.t))
    assert car.db.one("SELECT place_name FROM charges WHERE id = ?", c["id"])["place_name"] == "Hotel"

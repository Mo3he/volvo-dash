"""Messages about what no single reading shows, and the numbers behind them."""

import asyncio
import json
import os
import sqlite3
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from volvodash import app as webapp
from volvodash import collector as collecting
from volvodash import mqtt, raw, unroot
from volvodash.db import DB, get_settings
from volvodash.detect import Detector, Obs, manual_meter_limit, rebuild
from volvodash.enrich import describe
from volvodash.months import monthly, totals
from volvodash.prices import add_place

HOME = (57.70, 11.97)
AWAY = (57.80, 12.10)
T = 1_790_000_000.0


def events(r, *types):
    return [dict(e) | json.loads(e["detail"] or "{}") for e in r.db.q("SELECT * FROM events ORDER BY id")
            if e["type"] in types]


@pytest.fixture
def told(monkeypatch):
    """Every message that would be sent."""
    sent = []

    async def send(url, title, message):
        sent.append((title, message))

    monkeypatch.setattr(collecting, "send_webhook", send)
    return sent


def watched(rig, **settings):
    r = rig("live")
    r.db.set("settings", {**r.db.get("settings", {}), "webhook_url": "https://ntfy.example/x", **settings})
    r.collector.live = True
    return r


def go(r, hours, step=300):
    """Like the server's loop: a poll, then the checks."""
    async def run():
        end = r.clock.t + hours * 3600
        while r.clock.t < end:
            r.clock.t += min(await r.collector.tick(), step)
            await r.collector._check_silence()
    if not hasattr(r, "loop"):
        r.loop = asyncio.new_event_loop()
    r.loop.run_until_complete(run())


# -- no data from Volvo ----------------------------------------------------

def test_silence_is_told_once_and_so_is_the_return(rig, told):
    r = watched(rig, webhook_events=["needs_reauth"])
    go(r, 1)
    request = r.client.http.request

    async def down(method, url, **kw):
        raise httpx.ConnectError("no route")

    r.client.http.request = down
    go(r, 2.5)
    assert not told
    go(r, 5)
    assert [t for t, _ in told] == ["Volvo: no data from Volvo"]
    assert r.db.get("no_data")["reason"]
    assert mqtt.state_payload(r.db, r.collector)["logging_problem"] is True
    r.client.http.request = request
    go(r, 1)
    assert [t for t, _ in told][1:] == ["Volvo: data is coming in again"]
    assert r.db.get("no_data") is None and len(events(r, "no_data", "data_back")) == 2
    assert mqtt.state_payload(r.db, r.collector)["logging_problem"] is False


def test_a_sleeping_car_is_not_silence(rig, told):
    r = watched(rig, webhook_events=["needs_reauth"])
    r.car.advance = lambda to: None  # it reports nothing new, but Volvo answers
    go(r, 12)
    assert not told


def test_an_expired_sign_in_has_its_own_message(rig, told):
    r = watched(rig, webhook_events=["needs_reauth"])
    go(r, 1)
    r.db.set("volvo_auth_error", {"at": r.clock.t, "message": "x"})
    go(r, 10)
    assert not told
    r.db.delete("volvo_auth_error")
    go(r, 1)
    assert not told


def test_a_long_stop_of_the_dashboard_is_not_blamed_on_volvo(rig, told):
    r = watched(rig, webhook_events=["needs_reauth"])
    go(r, 1)
    r.clock.t += 86400
    r.collector.watch._begun = None  # a new start

    async def down(method, url, **kw):
        raise httpx.ConnectError("network not up yet")

    request, r.client.http.request = r.client.http.request, down
    go(r, 0.1)
    r.client.http.request = request
    go(r, 1)
    assert not told


def test_a_failed_backup_is_told_once_a_day_and_retried(rig, told, tmp_path, monkeypatch):
    r = watched(rig, webhook_events=["needs_reauth"])
    go(r, 0.1)
    r.collector.backups = tmp_path / "backups"

    def full(*_):
        raise sqlite3.OperationalError("database or disk is full")

    real = collecting.backup
    monkeypatch.setattr(collecting, "backup", full)
    for _ in range(3):
        r.loop.run_until_complete(r.collector._daily_backup())
        r.clock.t += 3601
        r.collector._backup_told = None  # started again
        r.collector._backup_after = 0.0
    assert len(told) == 1 and "disk is full" in told[0][1]
    assert r.db.get("backup_failed")
    monkeypatch.setattr(collecting, "backup", real)
    r.loop.run_until_complete(r.collector._daily_backup())
    assert r.db.get("backup_failed") is None
    assert len(list((tmp_path / "backups").glob("*.db"))) == 1


def test_a_broken_backup_leaves_no_half_copy(tmp_path):
    class Full:
        def execute(self, sql, args):
            open(args[0], "w").write("half")
            raise sqlite3.OperationalError("database or disk is full")

    with pytest.raises(sqlite3.OperationalError):
        raw.backup(SimpleNamespace(conn=Full()), tmp_path, "daily")
    assert not list(tmp_path.iterdir())


# -- the manual trip meter -------------------------------------------------

def test_the_trip_meter_reminder_comes_once_until_a_reset(rig):
    w = rig("live").collector.watch
    high = manual_meter_limit(79)
    assert 700 < high < 800
    assert w.trip_meter(T, 100, 79) == [] and w.trip_meter(T, None, 79) == []
    assert [e["type"] for e in w.trip_meter(T, high * 0.9, 79)] == ["reset_meter"]
    assert w.trip_meter(T, high, 79) == []
    assert w.trip_meter(T, 3, 79) == [] and w.trip_meter(T, high, 79)


def test_messages_read_well():
    s = get_settings(DB(":memory:")) | {"timezone": "Europe/Stockholm"}
    noon = datetime(2026, 12, 23, 12, tzinfo=ZoneInfo("Europe/Stockholm")).timestamp()
    assert "since 23 Dec 12:00 (energy: 500)" in describe(
        {"ts": noon, "type": "no_data", "since": noon, "reason": "energy: 500"}, s)[1]
    assert "from 23 Dec 12:00 to 23 Dec 13:00" in describe(
        {"ts": noon + 3600, "type": "data_back", "since": noon}, s)[1]
    assert "650 km" in describe({"ts": noon, "type": "reset_meter", "km": 650}, s)[1]
    assert "404 mi" in describe({"ts": noon, "type": "reset_meter", "km": 650}, s | {"units": "mi"})[1]


# -- a charge that starts before the car says where it is ------------------

def charging_without_position(db, d):
    base = dict(engine="STOPPED", availability="AVAILABLE", odometer_km=100.0, connection="CONNECTED")
    d.feed(Obs(t=T, soc=50, charging_status="IDLE", **base))
    d.feed(Obs(t=T + 60, soc=50, charging_status="CHARGING", charge_ts=T + 50, power_w=11000, **base))
    return base


def test_a_late_position_gives_the_charge_its_place_and_price():
    db = DB(":memory:")
    db.set("settings", {"default_price_per_kwh": 0.55})
    home = add_place(db, "Home", *HOME, price=0.10)
    d = Detector(db, lambda: 79)
    base = charging_without_position(db, d)
    c = db.one("SELECT * FROM charges")
    assert c["lat"] is None and c["price_per_kwh"] == 0.55
    d.feed(Obs(t=T + 660, soc=52, charging_status="CHARGING", charge_ts=T + 650, power_w=11000,
               lat=HOME[0], lon=HOME[1], location_ts=T + 600, **base))
    c = db.one("SELECT * FROM charges")
    assert (c["place_id"], c["place_name"], c["price_per_kwh"]) == (home, "Home", 0.10)


def test_a_late_position_leaves_typed_things_alone_and_stays_with_its_charge():
    db = DB(":memory:")
    add_place(db, "Home", *HOME, price=0.10)
    d = Detector(db, lambda: 79)
    base = charging_without_position(db, d)
    db.x("UPDATE charges SET price_per_kwh = 0.33, price_manual = 1, place_name = 'Garage', place_manual = 1")
    d.feed(Obs(t=T + 660, soc=52, charging_status="CHARGING", charge_ts=T + 650, power_w=11000,
               lat=HOME[0], lon=HOME[1], location_ts=T + 600, **base))
    c = db.one("SELECT * FROM charges")
    assert (c["place_name"], c["price_per_kwh"], c["lat"]) == ("Garage", 0.33, HOME[0])

    # Driven away before any position came: the next one is somewhere else.
    db = DB(":memory:")
    add_place(db, "Away", *AWAY, price=0.9)
    d = Detector(db, lambda: 79)
    charging_without_position(db, d)
    gone = dict(connection="DISCONNECTED", charging_status="IDLE", charge_ts=T + 7200, soc=60)
    d.feed(Obs(t=T + 7200, engine="STOPPED", availability="AVAILABLE", odometer_km=100.0, **gone))
    d.feed(Obs(t=T + 7300, engine="RUNNING", engine_ts=T + 7290, availability="CAR_IN_USE",
               odometer_km=100.0, **gone))
    d.feed(Obs(t=T + 9000, engine="STOPPED", engine_ts=T + 8990, availability="AVAILABLE",
               odometer_km=120.0, odometer_ts=T + 8990, lat=AWAY[0], lon=AWAY[1], location_ts=T + 8990, **gone))
    assert len(db.q("SELECT 1 FROM trips")) == 1
    assert db.one("SELECT lat FROM charges")["lat"] is None


def test_a_parking_position_entered_by_hand_reaches_the_charge(rig, monkeypatch):
    db = DB(":memory:")
    home = add_place(db, "Home", *HOME, price=0.10)
    feed = Detector(db, lambda: 79)
    parked = dict(connection="DISCONNECTED", charging_status="IDLE", soc=60)
    readings = [
        Obs(t=T, engine="STOPPED", availability="AVAILABLE", odometer_km=100.0, **parked),
        Obs(t=T + 100, engine="RUNNING", engine_ts=T + 90, availability="CAR_IN_USE", odometer_km=100.0, **parked),
        Obs(t=T + 1900, engine="STOPPED", engine_ts=T + 1890, availability="AVAILABLE", odometer_km=120.0,
            odometer_ts=T + 1890, **parked),
        Obs(t=T + 2400, engine="STOPPED", engine_ts=T + 1890, availability="AVAILABLE", odometer_km=120.0,
            odometer_ts=T + 1890, connection="CONNECTED", charging_status="CHARGING", charge_ts=T + 2390,
            soc=60, power_w=11000),
        Obs(t=T + 6000, engine="STOPPED", engine_ts=T + 1890, availability="AVAILABLE", odometer_km=120.0,
            odometer_ts=T + 1890, connection="CONNECTED", charging_status="DONE", charge_ts=T + 5990, soc=74),
    ]
    for o in readings:
        db.insert("observations", {k: v for k, v in o.__dict__.items()})
        feed.feed(o)
    monkeypatch.setattr(webapp.ctx, "db", db, raising=False)
    monkeypatch.setattr(webapp.ctx, "collector", SimpleNamespace(detector=feed), raising=False)
    trip = db.one("SELECT * FROM trips")
    assert db.one("SELECT lat FROM charges")["lat"] is None

    def where():
        c = db.one("SELECT * FROM charges")
        return c["lat"], c["place_id"], c["price_per_kwh"]

    webapp._set_trip_position(trip, "end", {"lat": HOME[0], "lon": HOME[1]})
    assert where() == (HOME[0], home, 0.10)
    rebuild(db, lambda: 79)
    assert where() == (HOME[0], home, 0.10)
    feed.s = db.get("detector_state")
    webapp._set_trip_position(db.one("SELECT * FROM trips"), "end", None)
    assert where() == (None, None, None)


# -- numbers ---------------------------------------------------------------

def test_free_charging_costs_nothing_per_100_km():
    trips = [{"energy_kwh": 20.0, "distance_km": 100.0, "started_at": 0, "ended_at": 3600}]
    free = [{"energy_billed_kwh": 30.0, "cost": 0.0, "charge_type": "AC"}]
    assert totals(trips, free)["cost_per_100km"] == 0
    assert totals(trips, [free[0] | {"cost": None}])["cost_per_100km"] is None


def test_the_month_so_far_is_compared_with_the_same_days():
    tz = ZoneInfo("Europe/Stockholm")
    at = lambda *d: datetime(*d, tzinfo=tz).timestamp()
    trip = lambda *d: {"started_at": at(*d), "ended_at": at(*d) + 1800, "energy_kwh": 5.0,
                       "distance_km": 30.0, "temp_c": 5.0}
    trips = [trip(2026, 2, 27, 9), trip(2026, 3, 10, 9), trip(2026, 3, 20, 9), trip(2026, 3, 20, 15), trip(2026, 3, 30, 9)]
    db = DB(":memory:")

    def months(*now):
        rows = monthly(db, [t for t in trips if t["started_at"] < at(*now)], [], tz, at(*now))
        return {m["month"]: m for m in rows}

    m = months(2026, 3, 20, 12)
    assert m["2026-03"]["vs_previous"] is None  # February had nothing by the 20th
    trips.append(trip(2026, 4, 5, 9))
    m = months(2026, 4, 20, 12)
    assert m["2026-04"]["vs_previous"]["trips"] == 1 - 2  # not the 20th at 15:00, not the 30th
    assert m["2026-03"]["vs_previous"]["trips"] == 4 - 1  # whole months stay whole
    trips.append(trip(2026, 5, 31, 9))
    assert months(2026, 5, 31, 12)["2026-05"]["vs_previous"]["trips"] == 0  # April has no 31st


def test_total_charged_never_runs_back():
    db = DB(":memory:")
    charge = lambda kwh: db.insert("charges", {"started_at": T, "energy_kwh": kwh})
    first = charge(20.0)
    assert mqtt.total_charged(db) == 20.0
    db.update("charges", first, {"energy_kwh": 19.5})  # worked out more exactly at the end
    assert mqtt.total_charged(db) == 20.0
    charge(10.0)
    assert mqtt.total_charged(db) == 29.5
    db.update("charges", first, {"energy_kwh": 25.0})  # a rebuild finds more in old charges
    mqtt.rebase_total_charged(db)
    assert mqtt.total_charged(db) == 29.5
    charge(1.0)
    assert mqtt.total_charged(db) == 30.5


# -- the sign-in address anybody can call ----------------------------------

def callback(**query):
    request = SimpleNamespace(query_params=query, cookies={})
    return asyncio.run(webapp.volvo_callback(request)).headers["location"]


def test_strangers_cannot_put_text_in_settings(rig, monkeypatch):
    r = rig("live")
    for name in ("db", "client", "collector"):
        monkeypatch.setattr(webapp.ctx, name, getattr(r, name), raising=False)
    monkeypatch.setattr(webapp.ctx, "no_auth", False)
    for pending in (None, {"verifier": "v", "state": "right"}):
        r.db.set("volvo_oauth_pending", pending)
        for query in ({"error": "invalid_scope"}, {"error": "x", "error_description": "Call 555", "state": "wrong"},
                      {"code": "c", "state": "wrong"}, {"code": "c"}, {}):
            assert callback(**query) == "/settings?volvo=unknown"
    assert not r.db.get("volvo_sign_in_failed") and not r.db.get("volvo_without_optional_scopes")

    assert callback(error="invalid_scope", state="right") == "/settings"
    assert "optional scopes" in r.db.get("volvo_sign_in_failed")
    assert r.db.get("volvo_without_optional_scopes")
    # Volvo leaves the state out: being signed in to the dashboard will do.
    monkeypatch.setattr(webapp.ctx, "no_auth", True)
    callback(error="access_denied", error_description="You said no")
    assert r.db.get("volvo_sign_in_failed") == "You said no"


# -- not running as root ---------------------------------------------------

@pytest.mark.skipif(os.geteuid() == 0, reason="would really switch user")
def test_an_ordinary_user_is_left_alone(tmp_path, monkeypatch):
    monkeypatch.setenv("VOLVODASH_DROP_ROOT", "1")
    unroot.drop_root(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_data_folder_decides_which_user(tmp_path, monkeypatch):
    monkeypatch.delenv("VOLVODASH_UID", raising=False)
    monkeypatch.delenv("VOLVODASH_GID", raising=False)
    stat = lambda uid, gid: SimpleNamespace(stat=lambda: SimpleNamespace(st_uid=uid, st_gid=gid))
    assert unroot._target(stat(1000, 1001)) == (1000, 1001)
    assert unroot._target(stat(0, 0)) == (1000, 1000)
    monkeypatch.setenv("VOLVODASH_UID", "0")
    assert unroot._target(stat(1000, 1000))[0] == 0


def test_every_home_assistant_entity_gets_a_value(rig):
    r = rig("live")
    r.run(0.1)
    payload = mqtt.state_payload(r.db, r.collector)
    keys = {s[0] for s in mqtt.SENSORS} | {s[0] for s in mqtt.BINARY_SENSORS}
    assert keys <= set(payload)
    meter = mqtt.discovery(r.db, "volvodash", "homeassistant")[
        f"homeassistant/sensor/{mqtt.device_id(r.db)}/total_energy_charged/config"]
    assert (meter["state_class"], meter["device_class"], meter["unit_of_measurement"]) == (
        "total_increasing", "energy", "kWh")

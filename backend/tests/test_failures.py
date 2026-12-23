"""Things that go wrong outside the app must not stop it, or go unsaid."""

import asyncio
import json
from types import SimpleNamespace

import aiomqtt
import httpx
import pytest
from fastapi import HTTPException

from volvodash import app as webapp
from volvodash import enrich, mqtt
from volvodash.db import DB
from volvodash.detect import Detector, Obs, rebuild
from volvodash.mqtt import MqttBridge, discovery, state_payload


def readings(r):
    return r.db.one("SELECT COUNT(*) c FROM observations")["c"]


# -- Volvo -----------------------------------------------------------------

def test_one_refused_request_does_not_end_the_sign_in(rig):
    r = rig("live")
    r.run(0.5)
    send, refused = r.client.http.request, []

    async def once(method, url, **kw):
        if not refused:
            refused.append(url)
            return httpx.Response(401, json={"error": {"message": "UNAUTHORIZED"}})
        return await send(method, url, **kw)

    r.client.http.request = once
    before = readings(r)
    r.run(1)
    assert refused and not r.db.get("volvo_auth_error")
    assert readings(r) > before + 20


def test_logging_resumes_by_itself_when_volvo_id_recovers(rig):
    r = rig("live")
    r.run(0.5)
    post, asked = r.client.http.post, []

    async def blocked(url, **kw):
        asked.append(r.clock.t)
        return httpx.Response(403, text="<html>blocked</html>")

    r.client.http.post = blocked
    r.run(0.2)
    assert not r.db.get("volvo_auth_error")
    assert "403" in r.collector.status["last_error"]
    assert len(asked) == len(set(asked))  # once a poll, not once a request
    r.client.http.post = post
    before = readings(r)
    r.run(1)
    assert readings(r) > before + 20 and not r.collector.status["last_error"]


def test_requests_refused_together_refresh_once(rig):
    r = rig("live")
    r.run(0.1)
    sent, post = [], r.client.http.post

    async def count(url, **kw):
        sent.append(url)
        return await post(url, **kw)

    r.client.http.post = count
    old = r.client.tokens["access_token"]

    async def go():
        return await asyncio.gather(*(r.client._access_token(refused=old) for _ in range(4)))

    assert len(set(r.loop.run_until_complete(go()))) == 1 and len(sent) == 1


def test_stopping_waits_for_a_token_refresh(rig):
    r = rig("live")
    r.run(0.1)
    post = r.client.http.post

    async def slow(url, **kw):
        await asyncio.sleep(0.05)
        return await post(url, **kw)

    async def go():
        r.client.http.post = slow
        old = r.client.tokens["access_token"]
        refresh = asyncio.ensure_future(r.client._access_token(refused=old))
        await asyncio.sleep(0.01)
        async with r.client.no_refresh():
            assert r.client.tokens["access_token"] != old
        await refresh

    r.loop.run_until_complete(go())


def test_rebuild_with_nothing_logged_keeps_polling(rig, monkeypatch):
    r = rig("live")
    for name in ("db", "collector"):
        monkeypatch.setattr(webapp.ctx, name, getattr(r, name), raising=False)
    monkeypatch.setattr(webapp.ctx, "backups", None)
    monkeypatch.setattr(webapp.ctx, "mqtt", SimpleNamespace(skip_events=lambda: None), raising=False)
    asyncio.run(webapp.rebuild_all())
    r.run(0.1)
    assert readings(r)


# -- the webhook -----------------------------------------------------------

@pytest.fixture
def hook(monkeypatch):
    real, got = httpx.AsyncClient, SimpleNamespace(status=200, requests=[])

    def handler(request):
        got.requests.append(request)
        if got.status is None:
            raise httpx.ConnectError("down")
        return httpx.Response(got.status)

    monkeypatch.setattr(enrich.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    return got


def test_any_car_name_can_be_sent(rig, request):
    from email.header import decode_header, make_header
    r = rig("live")
    hook = request.getfixturevalue("hook")  # after the car has its own connection
    r.db.set("settings", {"vehicle_name": "Blåbär 🚗", "webhook_url": "https://ntfy.example/x"})
    r.collector.live = True
    r.run(2)
    ended = r.db.one("SELECT COUNT(*) c FROM events WHERE type IN ('trip_ended', 'charge_started', 'charge_ended')")
    assert len(hook.requests) >= ended["c"] > 0
    assert str(make_header(decode_header(hook.requests[0].headers["title"]))).startswith("Blåbär 🚗: ")


@pytest.mark.parametrize("status", [404, 500, None])
def test_send_test_says_when_it_failed(hook, monkeypatch, status):
    db = DB(":memory:")
    db.set("settings", {"webhook_url": "https://ntfy.example/x"})
    monkeypatch.setattr(webapp.ctx, "db", db, raising=False)
    assert asyncio.run(webapp.test_webhook()) == {"ok": True}
    hook.status = status
    with pytest.raises(HTTPException) as e:
        asyncio.run(webapp.test_webhook())
    assert e.value.status_code == 502


def test_messages_leave_out_what_is_unknown():
    settings = {"vehicle_name": "", "units": "km"}
    assert enrich.describe({"type": "trip_ended", "distance_km": None}, settings)[1] == "distance not reported yet"
    assert enrich.describe({"type": "charge_started", "soc": None}, settings)[1] == ""


# -- MQTT ------------------------------------------------------------------

class Broker:
    """Stands in for aiomqtt.Client: records what is published, plays what is put in."""

    def __init__(self):
        self.sent, self.inbox, self.connects = [], None, 0

    def __call__(self, **kw):
        return self

    async def __aenter__(self):
        self.connects += 1
        self.inbox = asyncio.Queue()
        return self

    async def __aexit__(self, *exc):
        pass

    async def publish(self, topic, payload, **kw):
        self.sent.append((topic, payload))

    async def subscribe(self, *a, **kw):
        pass

    @property
    async def messages(self):
        while True:
            item = await self.inbox.get()
            if isinstance(item, Exception):
                raise item
            yield item

    def events(self):
        return [json.loads(p)["type"] for t, p in self.sent if t.endswith("/event")]


async def until(condition):
    for _ in range(300):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("timed out")


@pytest.fixture
def bridge(rig, monkeypatch):
    r = rig("live")
    r.db.set("settings", {"mqtt_enabled": True, "mqtt_host": "broker.example"})
    broker = Broker()
    monkeypatch.setattr(mqtt.aiomqtt, "Client", broker)
    commands = []

    async def run_command(name):
        commands.append(name)

    return SimpleNamespace(rig=r, broker=broker, commands=commands,
                           bridge=MqttBridge(r.db, r.collector, run_command),
                           base="volvodash/volvodash_d00001")


def play(b, scenario):
    async def go():
        task = asyncio.create_task(b.bridge.run())
        await until(lambda: b.bridge.status["state"] == "connected" and b.rig.collector.listeners)
        try:
            await scenario()
        finally:
            task.cancel()
            await asyncio.wait({task})
    asyncio.run(go())


def message(b, payload, retain=False):
    return SimpleNamespace(topic=f"{b.base}/command", payload=payload, retain=retain)


def test_only_fresh_commands_reach_the_car(bridge):
    async def scenario():
        for m in (message(bridge, b"lock", retain=True), message(bridge, b"\xff\xfe"), message(bridge, b"refresh")):
            bridge.broker.inbox.put_nowait(m)
        await until(lambda: bridge.commands)
    play(bridge, scenario)
    assert bridge.commands == ["refresh"] and bridge.broker.connects == 1
    assert bridge.broker.sent[-1] == (f"{bridge.base}/status", "offline")


@pytest.mark.parametrize("error", [aiomqtt.MqttError("gone"), RuntimeError("anything")])
def test_mqtt_comes_back_after_any_error(bridge, monkeypatch, error):
    async def scenario():
        bridge.broker.inbox.put_nowait(error)
        await until(lambda: bridge.bridge.status["state"] == "error")
        assert bridge.bridge.status["error"] == str(error)
        bridge.bridge.reconfigure()  # instead of waiting out the pause
        await until(lambda: bridge.bridge.status["state"] == "connected")
    play(bridge, scenario)
    assert bridge.broker.connects == 2


@pytest.mark.parametrize("away, sent", [(60, ["trip_ended", "locked"]), (7200, ["locked"])])
def test_events_from_a_short_break_are_sent_afterwards(bridge, away, sent):
    event = lambda kind: bridge.rig.db.insert("events", {"ts": 1, "type": kind, "detail": "{}"})

    async def scenario():
        bridge.broker.inbox.put_nowait(aiomqtt.MqttError("gone"))
        await until(lambda: bridge.bridge.status["state"] == "error")
        event("trip_ended")
        bridge.bridge._up -= away
        bridge.bridge.reconfigure()
        await until(lambda: bridge.bridge.status["state"] == "connected" and bridge.rig.collector.listeners)
        await asyncio.sleep(0.02)
        event("locked")
        bridge.rig.collector.broadcast()
        await until(lambda: "locked" in bridge.broker.events())
    play(bridge, scenario)
    assert bridge.broker.events() == sent


def test_the_end_of_a_trip_with_a_short_stop_is_sent(bridge):
    db = bridge.rig.db
    detector = Detector(db, lambda: 75.0)

    async def scenario():
        t = 1_800_000_000.0
        for wait, engine, km in ((0, "STOPPED", 1000), (60, "RUNNING", 1000), (600, "STOPPED", 1010),
                                 (120, "RUNNING", 1010), (600, "STOPPED", 1020)):
            t += wait
            made = detector.feed(Obs(t=t, soc=60, soc_ts=t, engine=engine, engine_ts=t, odometer_km=km,
                                     odometer_ts=t, connection="DISCONNECTED", charging_status="IDLE"))
            count = len(bridge.broker.events()) + len(made)
            bridge.rig.collector.broadcast()
            await until(lambda: len(bridge.broker.events()) >= count)
    play(bridge, scenario)
    assert bridge.broker.events() == ["trip_started", "trip_ended", "trip_ended"]


def test_rebuild_sends_no_old_events_and_misses_no_new_ones(bridge):
    r = bridge.rig
    r.run(2)
    bridge.bridge.skip_events()  # sent long ago

    async def scenario():
        rebuild(r.db, r.collector.capacity)
        bridge.bridge.skip_events()
        r.db.insert("events", {"ts": 1, "type": "locked", "detail": "{}"})
        r.collector.broadcast()
        await until(bridge.broker.events)
    play(bridge, scenario)
    assert bridge.broker.events() == ["locked"]


def test_unknown_is_not_locked_or_closed(rig):
    r = rig("live")
    r.run(0.1)
    for key in ("unlocked", "door_open", "window_open"):
        assert state_payload(r.db, r.collector)[key] is False
    r.db.x("DELETE FROM state")
    state = state_payload(r.db, r.collector)
    configs = discovery(r.db, "volvodash", "homeassistant")
    for key in ("unlocked", "door_open", "window_open"):
        assert state[key] is None
        template = configs[f"homeassistant/binary_sensor/volvodash_d00001/{key}/config"]["value_template"]
        assert template.startswith(f"{{{{ 'None' if value_json.{key} is none")

"""Things worth a message that no single reading shows: logging has stopped,
or the manual trip meter needs a reset.

What was already said is kept in the database, so a restart does not repeat it.
Every method returns the events to record and send.
"""

from typing import Any

from .db import DB
from .detect import manual_meter_limit

# Volvo answers every few minutes, also while the car sleeps.
SILENCE_S = 3 * 3600
# After a start the network may need a moment: do not judge an old silence at once.
SETTLE_S = 900
# Remind before the meter is so high that trips fall back to battery percent.
METER_REMIND_AT = 0.8

Event = dict[str, Any]


class Watch:
    def __init__(self, db: DB) -> None:
        self.db = db
        self._begun: float | None = None

    # -- is Volvo still answering ------------------------------------------

    def answered(self, now: float) -> list[Event]:
        silence = self.db.get("no_data")
        self.db.set("last_answer", now)
        if not silence:
            return []
        self.db.delete("no_data")
        return [{"ts": now, "type": "data_back", "since": silence["since"]}]

    def not_expected(self, now: float) -> None:
        """No car connected, or a new sign-in is needed: that has its own message."""
        self.db.set("last_answer", now)
        self.db.delete("no_data")

    def check_silence(self, now: float, idle_s: float, reason: str | None) -> list[Event]:
        if self._begun is None:
            self._begun = now
        last = self.db.get("last_answer")
        if last is None:
            self.db.set("last_answer", now)
            return []
        if (self.db.get("no_data") or now - last < max(SILENCE_S, 3 * idle_s)
                or now - self._begun < SETTLE_S):
            return []
        self.db.set("no_data", {"since": last, "reason": reason})
        return [{"ts": now, "type": "no_data", "since": last, "reason": reason}]

    # -- the manual trip meter ---------------------------------------------

    def trip_meter(self, now: float, km: float | None, capacity_kwh: float) -> list[Event]:
        if km is None:
            return []
        due = km >= METER_REMIND_AT * manual_meter_limit(capacity_kwh)
        reminded = bool(self.db.get("meter_reminded"))
        if due and not reminded:
            self.db.set("meter_reminded", True)
            return [{"ts": now, "type": "reset_meter", "km": round(km)}]
        if reminded and not due:
            self.db.delete("meter_reminded")
        return []

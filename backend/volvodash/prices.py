"""What electricity costs at a saved place, and since when.

Each place has a list of prices with start dates. A charge gets the price that
was valid when it started, so a new price never changes what an old charge cost.
A price typed on a charge (`price_manual`) is never replaced.
"""

from .db import DB, get_settings


def place_price(db: DB, place_id: int | None, ts: float) -> float | None:
    """The place's own price at that time."""
    row = db.one("SELECT price_per_kwh FROM place_prices WHERE place_id = ? AND starts_at <= ? "
                 "ORDER BY starts_at DESC LIMIT 1", place_id, ts)
    return row["price_per_kwh"] if row else None


def charge_price(db: DB, place_id: int | None, ts: float) -> float | None:
    """What a charge there and then costs: the place's price, else the one for everywhere else."""
    price = place_price(db, place_id, ts)
    return price if price is not None else get_settings(db)["default_price_per_kwh"]


def add_place(db: DB, name: str, lat: float, lon: float, radius_m: float = 150,
              price: float | None = None) -> int:
    """A new place. Its first price has no start date: it also covers past charges."""
    place_id = db.insert("places", {"name": name, "lat": lat, "lon": lon, "radius_m": radius_m})
    set_price(db, place_id, 0, price)
    return place_id


def set_price(db: DB, place_id: int, starts_at: float, price: float | None) -> None:
    """The price from `starts_at` until the next one in the list."""
    db.x("INSERT INTO place_prices (place_id, starts_at, price_per_kwh) VALUES (?, ?, ?) "
         "ON CONFLICT (place_id, starts_at) DO UPDATE SET price_per_kwh = excluded.price_per_kwh",
         place_id, starts_at, price)


def remove_price(db: DB, place_id: int, price_id: int) -> bool:
    """Take one price off the list. The first one left covers everything before it."""
    if db.one("SELECT COUNT(*) c FROM place_prices WHERE place_id = ?", place_id)["c"] < 2:
        return False
    db.x("DELETE FROM place_prices WHERE id = ? AND place_id = ?", price_id, place_id)
    db.x("UPDATE place_prices SET starts_at = 0 WHERE id = "
         "(SELECT id FROM place_prices WHERE place_id = ? ORDER BY starts_at LIMIT 1)", place_id)
    return True


def reprice(db: DB, place_id: int) -> None:
    """Give every charge at the place the price valid on its day, except typed ones."""
    for c in db.q("SELECT id, started_at FROM charges WHERE place_id = ? AND price_manual = 0", place_id):
        price = place_price(db, place_id, c["started_at"])
        if price is not None:
            db.update("charges", c["id"], {"price_per_kwh": price})

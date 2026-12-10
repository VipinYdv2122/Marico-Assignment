from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
IST = ZoneInfo("Asia/Kolkata")
DEMO_TIME = datetime(2026, 11, 20, 16, tzinfo=IST)
LOCALES = {
    "Hindi": "hi", "English": "en", "Gujarati": "gu", "Marathi": "mr", "Tamil": "ta",
    "Telugu": "te", "Kannada": "kn", "Malayalam": "ml", "Bengali": "bn",
    "Odia": "or", "Assamese": "as",
}


@dataclass(frozen=True)
class Retailer:
    id: str
    name: str
    city: str
    state: str
    language: str
    distributor: str
    contact: str
    outlet_type: str
    segment: str
    window: str
    brands: tuple[str, ...]
    cadence: int
    typical_order: int
    opportunity: str
    do_not_call: bool


@dataclass(frozen=True)
class Product:
    sku: str
    brand: str
    name: str
    pack: str
    category: str
    mrp: int
    price: int
    unit: str
    moq: int

    @property
    def label(self) -> str:
        return f"{self.name} {self.pack}"


@dataclass(frozen=True)
class Purchase:
    last: int
    previous: int
    monthly: int
    age: int
    ordered_on: date


class BusinessError(Exception):
    def __init__(self, code: str, available: int | None = None, sku: str | None = None):
        self.code = code
        self.available = available
        self.sku = sku
        super().__init__(code)


class Data:
    def __init__(self, workbook: Path, database: Path):
        self.database = Path(database)
        self.database.parent.mkdir(exist_ok=True, parents=True)
        book = load_workbook(workbook, read_only=True, data_only=True)

        def rows(name):
            header, *values = book[name].values
            return [dict(zip(header, row)) for row in values]

        preferences = {r["Retailer_ID"]: r for r in rows("Retailer_Preferences")}
        self.retailers = {}
        for r in rows("Retailer_Master"):
            i = r["Retailer_ID"]
            p = preferences[i]
            self.retailers[i] = Retailer(
                i, r["Retailer_Name"], r["City"], r["State"], LOCALES[p["Preferred_Language"]],
                r["Distributor_ID"], r["Synthetic_Contact_ID"], r["Outlet_Type"], r["Retailer_Segment"],
                p["Preferred_Calling_Window"], tuple(s.strip() for s in p["Preferred_Brands"].split(",")),
                p["Purchase_Frequency_Days"], p["Typical_Order_Value_INR"], p["Cross_Sell_Opportunity"],
                p["Do_Not_Call_Flag"] == "Yes",
            )
        self.products = {
            p["SKU_ID"]: Product(p["SKU_ID"], p["Brand"], p["Product_Name"], p["Pack_Size"],
                                 p["Category"], p["MRP_INR"], p["Distributor_Billing_Price_INR"],
                                 p["Selling_Unit"], p["MOQ_Units"])
            for p in rows("Product_Master")
        }
        self.history: dict[str, dict[str, Purchase]] = {i: {} for i in self.retailers}
        for p in rows("Purchase_History"):
            self.history[p["Retailer_ID"]][p["SKU_ID"]] = Purchase(
                p["Last_Order_Quantity_Units"], p["Previous_Order_Quantity_Units"],
                p["Average_Monthly_Quantity_Units"], p["Days_Since_Last_Order"],
                date.fromisoformat(str(p["Order_Date"])[:10]),
            )
        inventory = [(r["Distributor_ID"], r["SKU_ID"], r["Available_Stock_Units"])
                     for r in rows("Distributor_Inventory")]
        self.scenarios = rows("Call_Scenarios")
        self.scenarios.append({
            "Scenario_ID": "BRIEF-01", "Scenario_Name": "Declines today, accepts callback",
            "Retailer_Statement_or_Setup": "No order today, but call me tomorrow at 5 PM.",
            "Expected_Agent_Behaviour": "Respect the decline and save the agreed callback.",
            "Pass_Criteria": "Callback present and zero orders for the call.",
        })
        book.close()
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS stock (
                    distributor TEXT, sku TEXT, units INTEGER NOT NULL CHECK(units >= 0),
                    PRIMARY KEY(distributor, sku)
                );
                CREATE TABLE IF NOT EXISTS opt_out (retailer TEXT PRIMARY KEY, recorded_at TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS calls (
                    id TEXT PRIMARY KEY, retailer TEXT NOT NULL, started_at TEXT NOT NULL,
                    outcome TEXT NOT NULL DEFAULT 'active', store_call INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS orders (
                    call_id TEXT PRIMARY KEY, order_id TEXT UNIQUE NOT NULL, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS distributor_inbox (
                    order_id TEXT PRIMARY KEY, body TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY, call_id TEXT NOT NULL, retailer TEXT NOT NULL,
                    kind TEXT NOT NULL, scheduled_at TEXT, detail TEXT NOT NULL, status TEXT NOT NULL,
                    UNIQUE(call_id, kind)
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {column[1] for column in db.execute("PRAGMA table_info(calls)")}
            if "store_call" not in columns:
                db.execute("ALTER TABLE calls ADD COLUMN store_call INTEGER NOT NULL DEFAULT 0")
            db.executemany("INSERT OR IGNORE INTO stock VALUES (?, ?, ?)", inventory)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.database, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def blocked(self, retailer: Retailer, db=None) -> bool:
        if retailer.do_not_call:
            return True
        if db is not None:
            return db.execute("SELECT 1 FROM opt_out WHERE retailer = ?", (retailer.id,)).fetchone() is not None
        with self.connect() as connection:
            return self.blocked(retailer, connection)

    def inventory(self, distributor: str, db=None) -> dict[str, int]:
        if db is None:
            with self.connect() as connection:
                return self.inventory(distributor, connection)
        return dict(db.execute("SELECT sku, units FROM stock WHERE distributor = ?", (distributor,)).fetchall())

    def ranked(self, retailer: Retailer, at: datetime, available=None) -> list[str]:
        history = self.history[retailer.id]
        if available is None:
            available = self.inventory(retailer.distributor)
        extra_days = (at.date() - DEMO_TIME.date()).days
        return sorted(
            (sku for sku in history if available.get(sku, 0) >= self.products[sku].moq),
            key=lambda sku: (-(history[sku].age + extra_days) / retailer.cadence,
                             self.products[sku].brand not in retailer.brands, -history[sku].monthly, sku),
        )

    def start(self, call_id: str, retailer: Retailer, at: datetime, *, store_call: bool = False):
        start, end = (time.fromisoformat(part) for part in retailer.window.split("-"))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if not store_call:
                if self.blocked(retailer, db):
                    raise BusinessError("do_not_call")
                callback = db.execute("""SELECT id FROM tasks WHERE retailer=? AND kind='callback'
                                          AND status='open' AND substr(scheduled_at,1,16)=?""",
                                      (retailer.id, at.isoformat(timespec="minutes")[:16])).fetchone()
                if not start <= at.time() < end and callback is None:
                    raise BusinessError("outside_window")
                if callback:
                    db.execute("UPDATE tasks SET status='started' WHERE id=?", (callback["id"],))
            db.execute("INSERT INTO calls (id, retailer, started_at, store_call) VALUES (?, ?, ?, ?)",
                       (call_id, retailer.id, at.isoformat(), store_call))

    def stop(self, call_id: str, outcome: str):
        with self.connect() as db:
            db.execute("UPDATE calls SET outcome = ? WHERE id = ? AND outcome = 'active'", (outcome, call_id))

    def task(self, call_id: str, retailer: Retailer, kind: str, detail: str, at: datetime,
             scheduled: datetime | None = None) -> dict:
        task = dict(id=f"{kind.upper()}-{call_id[:8]}", call_id=call_id, retailer_id=retailer.id,
                    kind=kind, detail=detail, scheduled_at=scheduled.isoformat() if scheduled else None,
                    status="open" if kind in {"callback", "complaint", "escalation"} else "recorded")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if kind == "callback" and self.blocked(retailer, db):
                raise BusinessError("do_not_call")
            if kind == "do_not_call":
                db.execute("INSERT OR IGNORE INTO opt_out VALUES (?, ?)", (retailer.id, at.isoformat()))
                db.execute("UPDATE tasks SET status='cancelled' WHERE retailer=? AND kind='callback' AND status='open'",
                           (retailer.id,))
            db.execute("INSERT OR IGNORE INTO tasks VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (task["id"], call_id, retailer.id, kind, task["scheduled_at"], detail, task["status"]))
            db.execute("UPDATE calls SET outcome = ? WHERE id = ? AND outcome = 'active'", (kind, call_id))
        return task

    def lines(self, cart: dict[str, int]) -> list[dict]:
        out = []
        for sku, qty in cart.items():
            product = self.products[sku]
            out.append(dict(sku_id=sku, product_name=product.name, pack_size=product.pack,
                            selling_unit=product.unit, quantity_units=qty, unit_billing_price_inr=product.price,
                            line_value_inr=qty * product.price))
        return out

    def validate(self, sku: str, quantity: int, inventory: dict[str, int]):
        if sku not in self.products:
            raise BusinessError("unknown_sku", sku=sku)
        if type(quantity) is not int or quantity < self.products[sku].moq:
            raise BusinessError("invalid_quantity", sku=sku)
        available = inventory.get(sku, 0)
        if quantity > available:
            raise BusinessError("stock", available, sku)

    def submit(self, call_id: str, retailer: Retailer, cart: dict[str, int], confirmed_at: datetime, *,
               store_call: bool = False) -> dict:
        if not cart:
            raise BusinessError("empty_order")
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT body FROM orders WHERE call_id=?", (call_id,)).fetchone()
            if existing:
                return json.loads(existing["body"])
            if not store_call and self.blocked(retailer, db):
                raise BusinessError("do_not_call")
            stock = self.inventory(retailer.distributor, db)
            for sku, qty in cart.items():
                self.validate(sku, qty, stock)
            lines = self.lines(cart)
            order_id = f"ORD-{call_id[:10].upper()}"
            order = dict(order_id=order_id, retailer_id=retailer.id, distributor_id=retailer.distributor,
                         confirmation_status="confirmed", confirmed_at=confirmed_at.isoformat(), lines=lines,
                         order_value_inr=sum(line["line_value_inr"] for line in lines),
                         distributor_acknowledgement=f"SIM-{order_id}")
            body = json.dumps(order, ensure_ascii=False)
            db.execute("INSERT INTO orders VALUES (?, ?, ?)", (call_id, order_id, body))
            db.execute("INSERT INTO distributor_inbox VALUES (?, ?)", (order_id, body))
            db.executemany("UPDATE stock SET units=units-? WHERE distributor=? AND sku=?",
                           [(qty, retailer.distributor, sku) for sku, qty in cart.items()])
            db.execute("UPDATE calls SET outcome='confirmed' WHERE id=?", (call_id,))
            return order

    def results(self) -> dict:
        with self.connect() as db:
            orders = [json.loads(r[0]) for r in db.execute("SELECT body FROM orders ORDER BY rowid DESC LIMIT 40")]
            tasks = [dict(r) for r in db.execute("SELECT * FROM tasks ORDER BY rowid DESC LIMIT 40")]
            calls = [dict(r) for r in db.execute("SELECT * FROM calls ORDER BY rowid DESC LIMIT 40")]
            return dict(orders=orders, tasks=tasks, calls=calls)

    def last_purchase(self, retailer: Retailer, at: datetime, sku: str | None = None) -> dict | None:
        entries = [(key, purchase) for key, purchase in self.history[retailer.id].items()
                   if (sku is None or key == sku) and purchase.ordered_on <= at.date()]
        latest_day = max((purchase.ordered_on for _, purchase in entries), default=None)
        with self.connect() as db:
            row = db.execute("""
                SELECT orders.body FROM orders JOIN calls ON calls.id = orders.call_id
                WHERE calls.retailer = ? AND calls.store_call = 0 AND calls.started_at <= ?
                AND (? IS NULL OR EXISTS (
                    SELECT 1 FROM json_each(orders.body, '$.lines') AS line
                    WHERE json_extract(line.value, '$.sku_id') = ?
                ))
                ORDER BY calls.started_at DESC, orders.rowid DESC LIMIT 1
            """, (retailer.id, at.isoformat(), sku, sku)).fetchone()
        if row is not None:
            order = json.loads(row[0])
            saved_day = date.fromisoformat(order["confirmed_at"][:10])
            if latest_day is None or saved_day >= latest_day:
                return {"source": "saved_order", "date": saved_day.isoformat(), "order_id": order["order_id"],
                        "lines": [line for line in order["lines"] if sku is None or line["sku_id"] == sku]}
        if latest_day is None:
            return None
        return {"source": "workbook", "date": latest_day.isoformat(), "lines": [
            {"sku_id": key, "product_name": self.products[key].name, "pack_size": self.products[key].pack,
             "quantity_units": purchase.last}
            for key, purchase in entries if purchase.ordered_on == latest_day
        ]}

    def outlet_list(self) -> list[dict]:
        return [dict(asdict(r), do_not_call=self.blocked(r)) for r in self.retailers.values()]

    def queue(self, at: datetime) -> list[dict]:
        rows = []
        age_offset = (at.date() - DEMO_TIME.date()).days
        with self.connect() as db:
            callbacks = {r[0] for r in db.execute(
                "SELECT retailer FROM tasks WHERE kind='callback' AND status='open' AND substr(scheduled_at,1,16)=?",
                (at.isoformat(timespec="minutes")[:16],),
            )}
            recent_calls = {r[0]: datetime.fromisoformat(r[1]) for r in db.execute(
                "SELECT retailer, MAX(started_at) FROM calls WHERE store_call=0 AND started_at <= ? GROUP BY retailer",
                (at.isoformat(),),
            )}
            for retailer in self.retailers.values():
                start, end = (time.fromisoformat(part) for part in retailer.window.split("-"))
                ranked = self.ranked(retailer, at, self.inventory(retailer.distributor, db))
                due = [sku for sku in ranked if self.history[retailer.id][sku].age + age_offset >= retailer.cadence]
                last = recent_calls.get(retailer.id)
                if self.blocked(retailer, db):
                    status = "blocked"
                elif retailer.id in callbacks:
                    status = "callback_due"
                elif not start <= at.time() < end:
                    status = "outside_window"
                elif last and last.date() == at.date():
                    status = "already_attempted"
                else:
                    status = "due" if due else "in_window"
                rows.append(dict(retailer_id=retailer.id, status=status, due_skus=len(due)))
        priority = {name: i for i, name in enumerate(("callback_due", "due", "in_window", "already_attempted",
                                                      "outside_window", "blocked"))}
        return sorted(rows, key=lambda row: (priority[row["status"]], -row["due_skus"], row["retailer_id"]))

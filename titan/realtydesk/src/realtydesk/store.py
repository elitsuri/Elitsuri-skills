"""SQLite-backed local store. One file, no network, no telemetry."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .domain import Client, Property
from .errors import NotFoundError

_SCHEMA = """
CREATE TABLE IF NOT EXISTS clients (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, phone TEXT NOT NULL, kind TEXT NOT NULL,
  budget_min INTEGER NOT NULL DEFAULT 0, budget_max INTEGER NOT NULL,
  areas TEXT NOT NULL DEFAULT '[]', rooms_min REAL NOT NULL DEFAULT 0,
  rooms_max REAL NOT NULL DEFAULT 0, requirements TEXT NOT NULL DEFAULT '[]',
  status TEXT NOT NULL DEFAULT 'new', follow_up_date TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  address TEXT NOT NULL, area TEXT NOT NULL DEFAULT '',
  city TEXT NOT NULL DEFAULT '', listing_type TEXT NOT NULL,
  price INTEGER NOT NULL, rooms REAL NOT NULL,
  floor INTEGER NOT NULL DEFAULT 0, total_floors INTEGER NOT NULL DEFAULT 0,
  owner_name TEXT NOT NULL DEFAULT '', owner_phone TEXT NOT NULL DEFAULT '',
  features TEXT NOT NULL DEFAULT '[]', status TEXT NOT NULL DEFAULT 'active',
  notes TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_clients_status ON clients(status);
CREATE INDEX IF NOT EXISTS idx_clients_follow ON clients(follow_up_date);
CREATE INDEX IF NOT EXISTS idx_props_status ON properties(status);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _client_from_row(row):
    return Client(
        id=row["id"], name=row["name"], phone=row["phone"], kind=row["kind"],
        budget_min=row["budget_min"], budget_max=row["budget_max"],
        areas=json.loads(row["areas"]), rooms_min=row["rooms_min"],
        rooms_max=row["rooms_max"], requirements=json.loads(row["requirements"]),
        status=row["status"],
        follow_up_date=row["follow_up_date"] or None,
        notes=row["notes"], created_at=row["created_at"])


def _property_from_row(row):
    return Property(
        id=row["id"], address=row["address"], area=row["area"],
        city=row["city"], listing_type=row["listing_type"],
        price=row["price"], rooms=row["rooms"], floor=row["floor"],
        total_floors=row["total_floors"], owner_name=row["owner_name"],
        owner_phone=row["owner_phone"], features=json.loads(row["features"]),
        status=row["status"], notes=row["notes"],
        created_at=row["created_at"])


class Store:
    def __init__(self, path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).expanduser().parent.mkdir(parents=True, exist_ok=True)
            self.path = str(Path(self.path).expanduser())
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(_SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # -- clients ---------------------------------------------------------
    def add_client(self, client):
        client.created_at = client.created_at or _now()
        cur = self.conn.execute(
            "INSERT INTO clients (name,phone,kind,budget_min,budget_max,areas,"
            "rooms_min,rooms_max,requirements,status,follow_up_date,notes,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (client.name, client.phone, client.kind, client.budget_min,
             client.budget_max, json.dumps(client.areas, ensure_ascii=False),
             client.rooms_min, client.rooms_max,
             json.dumps(client.requirements), client.status,
             client.follow_up_date.isoformat() if client.follow_up_date else "",
             client.notes, client.created_at))
        self.conn.commit()
        client.id = cur.lastrowid
        return client

    def get_client(self, client_id):
        row = self.conn.execute(
            "SELECT * FROM clients WHERE id=?", (client_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"client {client_id} not found")
        return _client_from_row(row)

    def list_clients(self, status=None, kind=None):
        sql, args = "SELECT * FROM clients WHERE 1=1", []
        if status:
            sql += " AND status=?"; args.append(status)
        if kind:
            sql += " AND kind=?"; args.append(kind)
        sql += " ORDER BY id"
        return [_client_from_row(r) for r in self.conn.execute(sql, args)]

    def update_client(self, client):
        if client.id is None:
            raise NotFoundError("client has no id")
        self.get_client(client.id)
        self.conn.execute(
            "UPDATE clients SET name=?,phone=?,kind=?,budget_min=?,"
            "budget_max=?,areas=?,rooms_min=?,rooms_max=?,requirements=?,"
            "status=?,follow_up_date=?,notes=? WHERE id=?",
            (client.name, client.phone, client.kind, client.budget_min,
             client.budget_max, json.dumps(client.areas, ensure_ascii=False),
             client.rooms_min, client.rooms_max,
             json.dumps(client.requirements), client.status,
             client.follow_up_date.isoformat() if client.follow_up_date else "",
             client.notes, client.id))
        self.conn.commit()
        return client

    def delete_client(self, client_id):
        self.get_client(client_id)
        self.conn.execute("DELETE FROM clients WHERE id=?", (client_id,))
        self.conn.commit()

    # -- properties ------------------------------------------------------
    def add_property(self, prop):
        prop.created_at = prop.created_at or _now()
        cur = self.conn.execute(
            "INSERT INTO properties (address,area,city,listing_type,price,"
            "rooms,floor,total_floors,owner_name,owner_phone,features,status,"
            "notes,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (prop.address, prop.area, prop.city, prop.listing_type,
             prop.price, prop.rooms, prop.floor, prop.total_floors,
             prop.owner_name, prop.owner_phone, json.dumps(prop.features),
             prop.status, prop.notes, prop.created_at))
        self.conn.commit()
        prop.id = cur.lastrowid
        return prop

    def get_property(self, property_id):
        row = self.conn.execute(
            "SELECT * FROM properties WHERE id=?", (property_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"property {property_id} not found")
        return _property_from_row(row)

    def list_properties(self, status=None, listing_type=None):
        sql, args = "SELECT * FROM properties WHERE 1=1", []
        if status:
            sql += " AND status=?"; args.append(status)
        if listing_type:
            sql += " AND listing_type=?"; args.append(listing_type)
        sql += " ORDER BY id"
        return [_property_from_row(r) for r in self.conn.execute(sql, args)]

    def update_property(self, prop):
        if prop.id is None:
            raise NotFoundError("property has no id")
        self.get_property(prop.id)
        self.conn.execute(
            "UPDATE properties SET address=?,area=?,city=?,listing_type=?,"
            "price=?,rooms=?,floor=?,total_floors=?,owner_name=?,"
            "owner_phone=?,features=?,status=?,notes=? WHERE id=?",
            (prop.address, prop.area, prop.city, prop.listing_type,
             prop.price, prop.rooms, prop.floor, prop.total_floors,
             prop.owner_name, prop.owner_phone, json.dumps(prop.features),
             prop.status, prop.notes, prop.id))
        self.conn.commit()
        return prop

    def delete_property(self, property_id):
        self.get_property(property_id)
        self.conn.execute("DELETE FROM properties WHERE id=?", (property_id,))
        self.conn.commit()

    def counts(self):
        clients = self.conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]
        props = self.conn.execute(
            "SELECT COUNT(*) FROM properties").fetchone()[0]
        return {"clients": clients, "properties": props}

    def is_empty(self):
        return sum(self.counts().values()) == 0


def demo_data(today=None):
    """Clearly fictional demo records (invented names and 050-000 numbers)."""
    today = today or date.today()
    clients = [
        Client(name="דנה לדוגמה", phone="050-0000001", kind="buyer",
               budget_max=2_400_000, areas=["רמת גן", "גבעתיים"], rooms_min=4,
               requirements=["parking", "elevator"], status="in_talks",
               follow_up_date=today, notes="לקוחת דמו — נתונים בדויים"),
        Client(name="יוסי לדוגמה", phone="050-0000002", kind="buyer",
               budget_max=1_800_000, areas=["חולון"], rooms_min=3,
               requirements=["balcony"], status="new",
               follow_up_date=today - timedelta(days=2),
               notes="לקוח דמו — נתונים בדויים"),
        Client(name="מיכל לדוגמה", phone="050-0000003", kind="renter",
               budget_max=6_500, areas=["תל אביב"], rooms_min=3,
               requirements=["aircon"], status="viewed",
               follow_up_date=today + timedelta(days=1),
               notes="לקוחת דמו — נתונים בדויים"),
        Client(name="אבי לדוגמה", phone="050-0000004", kind="buyer",
               budget_max=3_200_000, areas=["רמת גן"], rooms_min=5,
               requirements=["parking", "mamad"], status="negotiating",
               follow_up_date=today, notes="לקוח דמו — נתונים בדויים"),
        Client(name="נועה לדוגמה", phone="050-0000005", kind="renter",
               budget_max=4_800, areas=["חולון", "בת ים"], rooms_min=2.5,
               requirements=[], status="closed",
               follow_up_date=today - timedelta(days=5),
               notes="לקוחת דמו שנסגרה — נתונים בדויים"),
    ]
    properties = [
        Property(address="רחוב הדוגמה 10", area="רמת גן", city="רמת גן",
                 listing_type="sale", price=2_290_000, rooms=4, floor=3,
                 total_floors=8, owner_name="בעלים לדוגמה א",
                 owner_phone="050-0000101",
                 features=["parking", "elevator", "balcony", "mamad"],
                 notes="נכס דמו — נתונים בדויים"),
        Property(address="שדרות הדמיון 5", area="גבעתיים", city="גבעתיים",
                 listing_type="sale", price=2_450_000, rooms=4.5, floor=6,
                 total_floors=9, owner_name="בעלים לדוגמה ב",
                 owner_phone="050-0000102",
                 features=["parking", "elevator", "renovated"],
                 notes="נכס דמו — נתונים בדויים"),
        Property(address="רחוב הבדיה 22", area="חולון", city="חולון",
                 listing_type="sale", price=1_690_000, rooms=3, floor=2,
                 total_floors=4, owner_name="בעלים לדוגמה ג",
                 owner_phone="050-0000103",
                 features=["balcony", "aircon", "quiet"],
                 notes="נכס דמו — נתונים בדויים"),
        Property(address="רחוב הסיפור 3", area="תל אביב", city="תל אביב",
                 listing_type="rent", price=6_200, rooms=3, floor=4,
                 total_floors=5, owner_name="בעלים לדוגמה ד",
                 owner_phone="050-0000104",
                 features=["aircon", "balcony", "furnished"],
                 notes="נכס דמו — נתונים בדויים"),
        Property(address="רחוב המופת 17", area="רמת גן", city="רמת גן",
                 listing_type="sale", price=3_050_000, rooms=5, floor=9,
                 total_floors=12, owner_name="בעלים לדוגמה ה",
                 owner_phone="050-0000105",
                 features=["parking", "elevator", "mamad", "balcony"],
                 notes="נכס דמו — נתונים בדויים"),
        Property(address="רחוב התרגיל 8", area="בת ים", city="בת ים",
                 listing_type="rent", price=4_500, rooms=2.5, floor=1,
                 total_floors=3, owner_name="בעלים לדוגמה ו",
                 owner_phone="050-0000106", features=["aircon"],
                 notes="נכס דמו — נתונים בדויים"),
    ]
    return clients, properties


def seed_demo(store, today=None):
    clients, properties = demo_data(today)
    for client in clients:
        store.add_client(client)
    for prop in properties:
        store.add_property(prop)
    return {"clients": len(clients), "properties": len(properties)}

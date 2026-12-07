"""SQLite 台账与严格追加的日线数据。"""
import csv
import io
import re
import sqlite3
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

SCHEMA = """
CREATE TABLE IF NOT EXISTS receivables (
    reference TEXT PRIMARY KEY, description TEXT NOT NULL,
    target INTEGER NOT NULL, deadline TEXT NOT NULL, reading TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS outcomes (
    reference TEXT PRIMARY KEY REFERENCES receivables(reference),
    received INTEGER NOT NULL, recorded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prices (day TEXT PRIMARY KEY, close TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS market (
    day TEXT PRIMARY KEY REFERENCES prices(day), close TEXT NOT NULL,
    sma TEXT NOT NULL, trend TEXT NOT NULL, signal TEXT NOT NULL,
    protocol TEXT NOT NULL, reading TEXT NOT NULL
);
"""


def configure(path):
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        for table in ("receivables", "outcomes", "prices", "market"):
            for action in ("UPDATE", "DELETE"):
                conn.execute(f"""
                    CREATE TRIGGER IF NOT EXISTS {table}_no_{action.lower()}
                    BEFORE {action} ON {table}
                    BEGIN SELECT RAISE(ABORT, '记录只允许追加'); END;
                """)


@contextmanager
def connect(path, write=False):
    db = sqlite3.connect(path, timeout=10)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys = ON")
        with db:
            if write:
                db.execute("BEGIN IMMEDIATE")
            else:
                db.execute("BEGIN")
            yield db
    finally:
        db.close()


def parse_amount(value):
    if not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,2})?", value):
        raise ValueError("金额须为非负数字，最多两位小数。")
    return int(Decimal(value) * 100)


def parse_prices(payload, now, confirmed):
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
    if reader.fieldnames != ["date", "close"]:
        raise ValueError("CSV 表头必须是 date,close。")
    rows = {}
    for item in reader:
        day, value = item["date"], item["close"]
        if None in item or day is None or value is None:
            raise ValueError("每行必须有日期和收盘价。")
        parsed = date.fromisoformat(day)
        if parsed.isoformat() != day or parsed.weekday() >= 5:
            raise ValueError("请使用 YYYY-MM-DD 格式的交易日。")
        if parsed > now.date() or (parsed == now.date() and now.hour < 15):
            raise ValueError("请仅导入已经收盘的日线。")
        if not re.fullmatch(r"[0-9]{1,10}(?:\.[0-9]{1,8})?", value) or Decimal(value) <= 0:
            raise ValueError("收盘价须为正数。")
        if day in rows:
            raise ValueError("同一文件中日期重复。")
        rows[day] = value
    if not rows or not confirmed:
        raise ValueError("请确认数据为中证 500 官方收盘价，并连续覆盖全部实际交易日。")
    return sorted(rows.items())


def import_prices(db, rows):
    existing = {row["day"]: row["close"] for row in db.execute("SELECT * FROM prices")}
    latest = max(existing, default="")
    for day, close in rows:
        if day in existing:
            if Decimal(existing[day]) != Decimal(close):
                raise ValueError(f"{day} 与已留档收盘价冲突。")
        elif day <= latest:
            raise ValueError(f"{day} 早于已导入的最新行情。请在启动实验前准备完整的初始日线。")
        else:
            db.execute("INSERT INTO prices VALUES (?, ?)", (day, close))


def window(db, day):
    return db.execute(
        "SELECT * FROM prices WHERE day <= ? ORDER BY day DESC LIMIT 20", (day,)
    ).fetchall()


def market_results(db):
    observations = []
    for record in db.execute("SELECT * FROM market ORDER BY day DESC"):
        prices = db.execute(
            "SELECT * FROM prices WHERE day > ? ORDER BY day LIMIT 5", (record["day"],)
        ).fetchall()
        item = dict(record)
        item.update(settle_day=None, settle_close=None, actual=None)
        if len(prices) == 5:
            end = Decimal(prices[-1]["close"])
            start = Decimal(record["close"])
            item.update(settle_day=prices[-1]["day"], settle_close=prices[-1]["close"],
                        actual="涨" if end > start else "跌" if end < start else "平")
        observations.append(item)
    return observations


def market_summary(rows):
    settled = [row for row in rows if row["actual"] is not None]
    binary = [row for row in settled if row["actual"] != "平"]
    directional = [row for row in binary if row["signal"] != "弃判" and row["trend"] != "弃判"]
    groups = []
    for title, group in (
        ("全部有方向结果", binary),
        ("卦象与均线同向", [row for row in directional if row["signal"] == row["trend"]]),
        ("卦象与均线反向", [row for row in directional if row["signal"] != row["trend"]]),
    ):
        groups.append((title, len(group),
                       sum(row["trend"] == row["actual"] for row in group),
                       sum(row["signal"] == row["actual"] for row in group),
                       sum(row["actual"] == "涨" for row in group)))
    return groups, len(rows) - len(settled), len(settled) - len(binary), len(binary) - len(directional)

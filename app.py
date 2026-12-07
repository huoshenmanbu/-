import csv
import io
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from flask import Flask, Response, abort, redirect, render_template, request, session, url_for

from reading import MARKET_VERSION, experimental_signal, read_hexagram
from records import (configure, connect, import_prices, market_results,
                     market_summary, parse_amount, parse_prices, window)

BEIJING = timezone(timedelta(hours=8))
NOTICE = "传统规则只给出一般求财倾向，无法判定是否按期足额到账。"


def clock():
    return datetime.now(BEIJING).replace(tzinfo=None, microsecond=0)


def stamp(moment):
    return moment.isoformat(timespec="seconds") + "+08:00"


def create_app(database=None, now=clock):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32), MAX_CONTENT_LENGTH=2 * 1024 * 1024,
        TRUSTED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
        SESSION_COOKIE_SAMESITE="Strict",
    )
    path = Path(database or os.environ.get("YANSUAN_DB", "data/yansuan.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    configure(path)

    @app.before_request
    def require_form_token():
        if request.method == "POST":
            expected = session.get("form_token")
            provided = request.form.get("token", "")
            if not expected or not secrets.compare_digest(expected.encode("ascii"), provided.encode("utf-8")):
                abort(400, "表单已失效，请刷新页面后重试。")

    @app.context_processor
    def context():
        if "form_token" not in session:
            session["form_token"] = secrets.token_hex(24)
        return {"token": session["form_token"], "today": now().date().isoformat(),
                "notice": NOTICE}

    @app.template_filter("yuan")
    def yuan(value):
        return f"{Decimal(value) / 100:,.2f}"

    @app.errorhandler(ValueError)
    def invalid(error):
        return render_template("error.html", message=str(error)), 400

    @app.get("/")
    def home():
        with connect(path) as db:
            rows = db.execute("""
                SELECT r.reference, r.description, r.target, r.deadline, o.received
                FROM receivables r LEFT JOIN outcomes o USING (reference)
                ORDER BY r.rowid DESC
            """).fetchall()
        counts = {"未到期": 0, "待反馈": 0, "全额": 0, "部分": 0, "未到账": 0}
        items = []
        for row in rows:
            item = dict(row)
            item["status"] = outcome_label(item, now())
            counts[item["status"]] += 1
            items.append(item)
        return render_template("home.html", items=items, counts=counts)

    @app.post("/receivables")
    def cast_receivable():
        reference = request.form.get("reference", "").strip().upper()
        if not re.fullmatch(r"[A-Z0-9_-]{1,50}", reference):
            raise ValueError("回款编号限 1–50 个英文字母、数字、连字符或下划线。")
        with connect(path, write=True) as db:
            exists = db.execute("SELECT 1 FROM receivables WHERE reference=?", (reference,)).fetchone()
            if not exists:
                moment = now()
                deadline = date.fromisoformat(request.form.get("deadline", ""))
                target = parse_amount(request.form.get("target", ""))
                description = request.form.get("description", "").strip()
                if not description or len(description) > 200 or target <= 0:
                    raise ValueError("请填写 1–200 字的事项和大于零的考核金额。")
                if deadline < moment.date():
                    raise ValueError("截止日须为北京时间今天或以后。")
                reading = read_hexagram(moment)
                reading.update(forecast="弃判", forecast_reason=NOTICE)
                db.execute("INSERT INTO receivables VALUES (?, ?, ?, ?, ?)",
                           (reference, description, target, deadline.isoformat(),
                            json.dumps(reading, ensure_ascii=False)))
        return redirect(url_for("detail", reference=reference), code=303)

    def lookup(db, reference):
        row = db.execute("""
            SELECT r.*, o.received, o.recorded_at FROM receivables r
            LEFT JOIN outcomes o USING (reference) WHERE r.reference=?
        """, (reference,)).fetchone()
        if row is None:
            abort(404)
        return dict(row)

    @app.get("/receivables/<reference>")
    def detail(reference):
        with connect(path) as db:
            item = lookup(db, reference)
        return render_template("detail.html", item=item, reading=json.loads(item["reading"]),
                               status=outcome_label(item, now()))

    @app.post("/receivables/<reference>/outcome")
    def record_outcome(reference):
        with connect(path, write=True) as db:
            item = lookup(db, reference)
            if item["received"] is None:
                moment = now()
                if item["deadline"] >= moment.date().isoformat():
                    raise ValueError("请在截止日结束后填写截至当日的累计到账金额。")
                received = parse_amount(request.form.get("received", ""))
                db.execute("INSERT INTO outcomes VALUES (?, ?, ?)",
                           (reference, received, stamp(moment)))
        return redirect(url_for("detail", reference=reference), code=303)

    @app.get("/market")
    def market_page():
        with connect(path) as db:
            rows = market_results(db)
            prices = [row["day"] for row in db.execute("SELECT day FROM prices ORDER BY day")]
        missed = []
        if rows:
            scheduled = prices[prices.index(rows[-1]["day"])::5]
            recorded = {row["day"] for row in rows}
            missed = [day for day in scheduled if day < prices[-1] and day not in recorded]
        return render_template("market.html", rows=rows, summary=market_summary(rows),
                               latest=prices[-1] if prices else None, missed=missed)

    @app.post("/market/prices")
    def prices_upload():
        file = request.files.get("prices")
        if file is None:
            raise ValueError("请选择 CSV 文件。")
        rows = parse_prices(file.read(), now(), request.form.get("confirmed") == "yes")
        with connect(path, write=True) as db:
            import_prices(db, rows)
        return redirect(url_for("market_page"), code=303)

    @app.post("/market/observe")
    def observe():
        with connect(path, write=True) as db:
            moment = now()
            day = moment.date().isoformat()
            if db.execute("SELECT 1 FROM market WHERE day=?", (day,)).fetchone():
                return redirect(url_for("market_page"), code=303)
            prices = window(db, day)
            if moment.hour < 15 or len(prices) != 20 or prices[0]["day"] != day:
                raise ValueError("请在北京时间交易日 15:00 后，导入当天以及至少前 19 个交易日的收盘价。")
            anchor = db.execute("SELECT min(day) FROM market").fetchone()[0]
            if anchor:
                offset = db.execute("SELECT count(*) FROM prices WHERE day>? AND day<=?",
                                    (anchor, day)).fetchone()[0]
                if offset % 5:
                    raise ValueError("今天不在固定取样日。首次观察后，每隔 5 个交易日取样一次。")
            close = Decimal(prices[0]["close"])
            sma = sum(Decimal(row["close"]) for row in prices) / 20
            trend = "涨" if close > sma else "跌" if close < sma else "弃判"
            reading = read_hexagram(moment)
            db.execute("INSERT INTO market VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (day, str(close), str(sma), trend, experimental_signal(reading),
                        MARKET_VERSION, json.dumps(reading, ensure_ascii=False)))
        return redirect(url_for("market_page"), code=303)

    @app.get("/market.csv")
    def market_export():
        fields = ["day", "close", "sma", "trend", "signal", "protocol",
                  "settle_day", "settle_close", "actual"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        with connect(path) as db:
            writer.writerows(market_results(db))
        return attachment("\ufeff" + output.getvalue(), "market.csv", "text/csv")

    @app.get("/records.json")
    def export():
        with connect(path) as db:
            data = {}
            for table in ("receivables", "outcomes", "prices", "market"):
                data[table] = [dict(row) for row in db.execute(f"SELECT * FROM {table}")]
                for row in data[table]:
                    if "reading" in row:
                        row["reading"] = json.loads(row["reading"])
        return attachment(json.dumps(data, ensure_ascii=False, indent=2),
                          "records.json", "application/json")

    return app


def outcome_label(item, moment):
    amount = item["received"]
    if amount is None:
        return "待反馈" if item["deadline"] < moment.date().isoformat() else "未到期"
    if amount == 0:
        return "未到账"
    return "全额" if amount >= item["target"] else "部分"


def attachment(body, name, mimetype):
    return Response(body, mimetype=mimetype,
                    headers={"Content-Disposition": f'attachment; filename="{name}"'})


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5050)

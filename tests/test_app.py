import io
import json
import sqlite3
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from app import create_app
from reading import read_hexagram
from records import connect
from upstream.ganzhi import solar_term_datetime


class TestReading(unittest.TestCase):
    def test_rules(self):
        moment = datetime(2000, 1, 1, 12)
        qian = read_hexagram(moment, [7] * 6)
        hidden = read_hexagram(moment, [8, 7, 7, 7, 7, 7])
        moving = read_hexagram(moment, [9, 7, 7, 7, 7, 7])
        self.assertEqual(qian["yong"]["position"], 2)
        self.assertEqual(hidden["yong"]["source"], "fu_shen")
        self.assertEqual(hidden["yong"]["na_jia"], "甲寅")
        self.assertEqual(moving["chart"]["moving_lines"], [1])
        self.assertEqual(moving["chart"]["bian"]["name"], "天风姤")

    def test_calendar_boundary(self):
        boundary = solar_term_datetime(2025, "立春")
        before = read_hexagram(boundary - timedelta(minutes=10), [7] * 6)
        after = read_hexagram(boundary + timedelta(minutes=10), [7] * 6)
        self.assertTrue(before["boundary"] and after["boundary"])
        self.assertNotEqual(before["chart"]["month_branch"], after["chart"]["month_branch"])
        late = read_hexagram(datetime(2025, 1, 1, 23), [7] * 6)
        next_day = read_hexagram(datetime(2025, 1, 2, 0), [7] * 6)
        self.assertEqual(late["chart"]["day"], next_day["chart"]["day"])


class TestRoutes(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "data.db"
        self.moment = datetime(2025, 1, 20, 16)
        self.client = create_app(self.path, lambda: self.moment).test_client()
        self.client.get("/")
        with self.client.session_transaction() as session:
            self.token = session["form_token"]

    def post(self, path, **fields):
        return self.client.post(path, data={"token": self.token, **fields})

    def export(self):
        return json.loads(self.client.get("/records.json").data)

    def test_receivable_lifecycle(self):
        first = self.post("/receivables", reference="p-1", description="尾款",
                          deadline="2025-01-20", target="100.00")
        self.assertEqual(first.status_code, 303)
        original = self.export()["receivables"][0]
        self.assertEqual(original["reading"]["forecast"], "弃判")
        self.assertEqual(len(original["reading"]["values"]), 6)
        self.assertIn("白话解卦", self.client.get(first.location).get_data(as_text=True))
        self.assertEqual(self.post("/receivables", reference="P-1").status_code, 303)
        self.assertEqual(self.export()["receivables"], [original])
        outcome_url = first.location + "/outcome"
        self.assertEqual(self.post(outcome_url, received="42.50").status_code, 400)
        self.moment += timedelta(days=1)
        self.assertEqual(self.post(outcome_url, received="42.50").status_code, 303)
        self.assertEqual(self.post(outcome_url, received="100").status_code, 303)
        self.assertIn("部分 · 截至期限累计到账 ¥42.50",
                      self.client.get(first.location).get_data(as_text=True))
        with self.assertRaises(sqlite3.IntegrityError):
            with connect(self.path, write=True) as db:
                db.execute("UPDATE receivables SET target=100000")
        self.assertEqual(self.client.post(outcome_url).status_code, 400)

    def upload(self, data):
        payload = io.BytesIO(("date,close\n" + data).encode())
        return self.post("/market/prices", prices=(payload, "prices.csv"), confirmed="yes")

    def test_market_schedule_settlement_and_exports(self):
        days = []
        day = date(2025, 1, 6)
        # 合成交易日和价格只用于验证应用逻辑。
        while len(days) < 30:
            if day.weekday() < 5:
                days.append(day)
            day += timedelta(days=1)

        def advance(index):
            self.moment = datetime.combine(days[index], datetime.min.time()).replace(hour=16)

        advance(19)
        self.assertEqual(self.upload("".join(f"{d},{100 + i}\n" for i, d in enumerate(days[:20]))).status_code, 303)
        with patch("app.experimental_signal", return_value="跌"):
            self.assertEqual(self.post("/market/observe").status_code, 303)
        self.assertEqual(self.post("/market/observe").status_code, 303)
        original = self.export()["market"][0]
        self.assertEqual((original["signal"], original["trend"], original["sma"]), ("跌", "涨", "109.5"))
        advance(20)
        self.assertEqual(self.upload(f"{days[20]},120\n").status_code, 303)
        self.assertEqual(self.post("/market/observe").status_code, 400)
        advance(24)
        self.assertEqual(self.upload("".join(f"{days[i]},{100 + i}\n" for i in range(21, 25))).status_code, 303)
        self.assertEqual(self.post("/market/observe").status_code, 303)
        self.assertEqual(self.export()["market"][0], original)
        self.assertEqual(self.upload(f"{days[19]},999\n").status_code, 400)
        csv = self.client.get("/market.csv").get_data(as_text=True)
        self.assertIn(f"{days[24]},124,涨", csv)
        self.assertIn("卦象与均线反向", self.client.get("/market").get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()

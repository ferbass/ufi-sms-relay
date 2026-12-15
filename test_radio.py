import sqlite3
import unittest

from db import init_db
from messages import balance_label, clean_radio, device_names, parse_balance, radio_from_dump, radio_label, store_messages, upsert_device

HSPA = ("  mServiceState=0 0 home VIVO VIVO 72410  UMTS HSPA CSS not supported -1 -1\n"
        "  mSignalStrength=SignalStrength: 20 0 -120 -160 -120 -1 -1 99 2147483647 2147483647 gsm|lte\n")
LTE = ("mServiceState=0 0 home\n"
       "mSignalStrength=SignalStrength: 99 0 -120 -160 -120 -1 -1 20 -108 -9 30 2147483647 gsm|lte\n")


class RadioTest(unittest.TestCase):
    def test_dump(self):
        self.assertEqual(radio_from_dump(HSPA, "HSPA"), {"registered": True, "network": "HSPA", "bars": 5, "dbm": -73})
        self.assertEqual(radio_from_dump(LTE, "LTE"), {"registered": True, "network": "LTE", "bars": 2, "dbm": -108})
        self.assertEqual(radio_from_dump("", ""), {"registered": False, "network": None, "bars": None, "dbm": None})

    def test_clean(self):
        self.assertIsNone(clean_radio("x"))
        self.assertEqual(clean_radio({"registered": True, "network": "LTE", "bars": 9, "dbm": "<b>"}),
                         {"network": "LTE", "registered": 1, "bars": None, "dbm": None})

    def test_stored_and_shown(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        upsert_device(conn, "a", "serial1", None, "VIVO", radio_from_dump(LTE, "LTE"))
        row = conn.execute("SELECT *, 0 AS radio_age FROM devices").fetchone()
        self.assertEqual(radio_label(row), {"lit": "▁▃", "dim": "▅▆█", "short": "4G", "detail": "4G · -108 dBm", "ok": True})
        row = conn.execute("SELECT *, 3600 AS radio_age FROM devices").fetchone()
        self.assertEqual(radio_label(row)["short"], "offline")
        upsert_device(conn, "a", "serial1", None, None, {"registered": False})
        row = conn.execute("SELECT *, 0 AS radio_age FROM devices").fetchone()
        self.assertEqual(radio_label(row)["short"], "No service")
        upsert_device(conn, "b", "serial2", None, None)
        row = conn.execute("SELECT *, 0 AS radio_age FROM devices WHERE device_id = 'b'").fetchone()
        self.assertIsNone(radio_label(row))


VIVO = ("Vc esta sem saldo disponivel. Recarregue no App Vivo e ganhe ate 2GB de bonus de internet:  "
        "https://app.vivo/recarga1Internet: 4861 MB disponivel de 5120 MB SMS: ilimitadoLigacoes: ilimitado")


class BalanceTest(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_balance(VIVO), {"credit": 0.0, "internet_left_mb": 4861, "internet_total_mb": 5120})
        self.assertEqual(balance_label(parse_balance(VIVO)), "Internet 4.7 GB of 5.0 GB · no credit")
        self.assertEqual(parse_balance("Seu saldo e de R$ 12,50. Internet: 1,5 GB disponivel de 3 GB"),
                         {"credit": 12.5, "internet_left_mb": 1536, "internet_total_mb": 3072})
        self.assertIsNone(parse_balance("Promocoes Ativas:\nVivo Pre"))
        self.assertIsNone(parse_balance("Seu codigo de verificacao e 123456"))

    def test_stored_on_arrival(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        init_db(conn)
        upsert_device(conn, "a", "serial1", None, "VIVO")
        store_messages(conn, [{"id": "m1", "sender": "Vivo", "body": VIVO, "date": "2026-12-10 11:13", "source": "INBOX", "device_id": "a"}])
        row = conn.execute("SELECT balance, balance_at FROM devices").fetchone()
        self.assertIn('"internet_left_mb": 4861', row["balance"])
        self.assertIsNotNone(row["balance_at"])


class SimReadTest(unittest.TestCase):
    def test_sim_is_read_once_an_hour(self):
        import sms_collector as c
        calls = []
        real, c.get_adb_output = c.get_adb_output, lambda serial, query: calls.append(query) or "rows"
        try:
            c._sim_read.clear()
            self.assertEqual(c.read_sim("s1", now=1000), "rows")
            self.assertEqual(c.read_sim("s1", now=1010), "rows")
            self.assertEqual(c.read_sim("s1", now=1000 + 3599), "rows")
            self.assertEqual(len(calls), 1)
            c.read_sim("s1", now=1000 + 3600)
            c.read_sim("s2", now=1010)
            self.assertEqual(len(calls), 3)
        finally:
            c.get_adb_output = real



class DeviceNames(unittest.TestCase):
    def test_parses_pairs_and_skips_broken_ones(self):
        self.assertEqual(device_names("abc123=Home, def456 = Office ,broken,=x,y="), {"abc123": "Home", "def456": "Office"})
        self.assertEqual(device_names(""), {})
        self.assertEqual(device_names(None), {})

if __name__ == "__main__":
    unittest.main()

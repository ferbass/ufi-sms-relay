import os
import subprocess
import time
import urllib.request
import sqlite3
import sys
import re
import datetime
import json

import db
from mailer import send_email, smtp_configured
from messages import (BALANCE_NUMBER, BALANCE_TEXT, DEVICE_NAMES, HEALTH_TEXT, balance_label, parse_balance,
                      parse_sms, radio_from_dump, store_messages, upsert_device)

# --- CONFIGURATION ---
DB_NAME = "sms.db"
CHECK_INTERVAL = 5

def init_db():
    with sqlite3.connect(DB_NAME) as conn:
        db.init_db(conn)

def get_connected_devices():
    try:
        result = subprocess.run(['adb', 'devices'], capture_output=True, text=True)
        lines = result.stdout.strip().split('\n')[1:]
        devices = [line.split()[0] for line in lines if 'device' in line]
        return devices
    except:
        return []

def get_adb_output(device_id, query_cmd):
    try:
        full_cmd = ['adb', '-s', device_id, 'shell', f"{query_cmd}"]
        result = subprocess.run(full_cmd, capture_output=True, text=True)
        return result.stdout.strip()
    except:
        return ""

# --- ROOT ACCESS ---
_rooted = set()

def ensure_root(device_id):
    """Return True if adbd on the stick runs as root; otherwise restart it as root."""
    if device_id in _rooted:
        return True
    if get_adb_output(device_id, "id").startswith("uid=0"):
        _rooted.add(device_id)
        return True
    print(f"   🔑 Rooting {device_id}...")
    subprocess.run(['adb', '-s', device_id, 'shell', 'setprop service.adb.root 1; busybox killall adbd'])
    return False  # adbd restarts; the stick is picked up on a later cycle

# --- SIM INFO (phone number + operator of each stick) ---
SIM_INFO_REFRESH = 300  # seconds between re-reading the SIM info of a stick
_sim_info_checked = {}

def parse_parcel_string(raw):
    """Decode the text column of an adb 'service call' Parcel dump."""
    return "".join(re.findall(r"'([^']*)'", raw)).replace(".", "").strip()

def get_phone_number(device_id):
    # iphonesubinfo 6 = getLine1Number, 8 = getMsisdn (Android 4.4 sticks)
    for code in ("6", "8"):
        text = parse_parcel_string(get_adb_output(device_id, f"service call iphonesubinfo {code}"))
        if re.fullmatch(r"\+?\d{6,15}", text):
            return text
    return None

RADIO_REFRESH = 60  # seconds between signal readings of a stick
_radio_checked = {}

def read_radio(serial_id):
    return radio_from_dump(get_adb_output(serial_id, "dumpsys telephony.registry"),
                           get_adb_output(serial_id, "getprop gsm.network.type"))

def update_radio(serial_id, friendly_name):
    now = time.time()
    if now - _radio_checked.get(serial_id, 0) < RADIO_REFRESH:
        return
    _radio_checked[serial_id] = now
    with sqlite3.connect(DB_NAME) as conn:
        upsert_device(conn, friendly_name, serial_id, None, None, read_radio(serial_id))

def update_sim_info(serial_id, friendly_name):
    now = time.time()
    if now - _sim_info_checked.get(serial_id, 0) < SIM_INFO_REFRESH:
        return
    _sim_info_checked[serial_id] = now

    number = get_phone_number(serial_id)
    operator = get_adb_output(serial_id, "getprop gsm.sim.operator.alpha") or None
    with sqlite3.connect(DB_NAME) as conn:
        upsert_device(conn, friendly_name, serial_id, number, operator, read_radio(serial_id))
    print(f"📱 [{friendly_name}] SIM number: {number or 'unknown'} ({operator or 'unknown operator'})")

# --- SENDING ---
def shell_quote(text):
    return "'" + text.replace("'", "'\\''") + "'"

def send_sms(device_id, recipient, body):
    """Send one SMS through the stick's messaging app. Returns (ok, error_text)."""
    # The telephony service refuses direct calls from root ("can't get calling app
    # package name"), so ask the stock Mms app to send it with its no-UI service.
    cmd = ("am startservice --user 0 -n com.android.mms/.ui.NoConfirmationSendService "
           "-a android.intent.action.RESPOND_VIA_MESSAGE "
           f"-d sms:{recipient} --es android.intent.extra.TEXT {shell_quote(body)}")
    out = get_adb_output(device_id, cmd)
    if "Starting service" not in out or "Error" in out:
        return False, (out or "no response from device")[:300]

    # The app records the message in the stick's own SMS store: type 2 = sent, 5 = failed
    query = ("content query --uri content://sms --projection address:body:type "
             "--where \"type!=1\" --sort \"_id DESC LIMIT 5\"")
    for _ in range(10):
        time.sleep(2)
        for row in get_adb_output(device_id, query).split("Row: ")[1:]:
            if f"address={recipient}," in row and f"body={body}, type=" in row:
                if row.rstrip().endswith("type=2"):
                    return True, None
                if row.rstrip().endswith("type=5"):
                    return False, "the network rejected the message (no credit or no signal?)"
    return False, "the stick did not confirm sending within 20 seconds"

def process_outbox(serial_id, friendly_name):
    with sqlite3.connect(DB_NAME) as conn:
        pending = conn.execute(
            "SELECT id, recipient, body FROM outbox WHERE device_id = ? AND status = 'pending' ORDER BY id",
            (friendly_name,)).fetchall()
    for msg_id, recipient, body in pending:
        ok, error = send_sms(serial_id, recipient, body)
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute(
                "UPDATE outbox SET status = ?, error = ?, sent_at = CURRENT_TIMESTAMP WHERE id = ?",
                ("sent" if ok else "failed", error, msg_id))
        print(f"{'📤' if ok else '❌'} [{friendly_name}] SMS to {recipient}: {'sent' if ok else error}")

# --- EMAIL FORWARDING ---
FORWARD_WINDOW_HOURS = 24   # never forward messages older than this (e.g. a bulk import)
EMAIL_RETRY_SECONDS = 60    # wait this long after an email failure before trying again
_email_retry_at = 0

def forward_new_messages():
    """Email new incoming SMS to the address configured for their stick."""
    global _email_retry_at
    if time.time() < _email_retry_at:
        return
    cutoff = (datetime.datetime.now() - datetime.timedelta(hours=FORWARD_WINDOW_HOURS)).strftime('%Y-%m-%d %H:%M:%S')
    with sqlite3.connect(DB_NAME) as conn:
        settings = db.get_settings(conn)
        if not smtp_configured(settings):
            return
        pending = conn.execute('''
            SELECT m.id, m.sender, m.body, m.date, m.device_id, d.phone_number, d.forward_email
            FROM messages m JOIN devices d ON d.device_id = m.device_id
            WHERE d.forward_email IS NOT NULL AND d.forward_email != ''
              AND m.date >= ?
              AND m.body != ?
              AND m.id NOT IN (SELECT id FROM forwarded_ids)
            ORDER BY m.date
        ''', (cutoff, HEALTH_TEXT)).fetchall()

    for msg_id, sender, body, date, device_id, number, to_address in pending:
        subject = f"SMS from {sender} to {device_id}" + (f" ({number})" if number else "")
        text = f"{body}\n\n--\nFrom: {sender}\nTo: {device_id}" + (f" ({number})" if number else "") + f"\nDate: {date}\n"
        try:
            send_email(settings, to_address, subject, text)
        except Exception as exc:
            print(f"❌ Email to {to_address} failed: {exc}")
            _email_retry_at = time.time() + EMAIL_RETRY_SECONDS
            return
        with sqlite3.connect(DB_NAME) as conn:
            conn.execute("INSERT OR IGNORE INTO forwarded_ids (id) VALUES (?)", (msg_id,))
        print(f"📧 [{device_id}] Forwarded SMS from {sender} to {to_address}")

# --- PARSER ---
# 'content query' on these sticks prints big numbers truncated to 32 bits (which showed
# up as 1970 dates), so timestamps are requested as text and arrive complete.
INBOX_QUERY = ("content query --uri content://sms/inbox "
               "--projection \"address:body:date||'' AS date:date_sent||'' AS date_sent\" "
               "--sort \"date DESC\"")
SIM_QUERY = ("content query --uri content://sms/icc "
             "--projection \"address:body:date_sent||'' AS date_sent\"")

# Reading the SIM makes the modem read every record of the card's SMS file, which
# is slow and keeps the card busy. Incoming SMS land in the inbox, so the SIM is
# read when a stick appears and then once an hour.
SIM_READ_EVERY = 3600
_sim_read = {}

def read_sim(serial_id, now=None):
    now = time.time() if now is None else now
    at, text = _sim_read.get(serial_id, (None, ""))
    if at is None or now - at >= SIM_READ_EVERY:
        text = get_adb_output(serial_id, SIM_QUERY)
        _sim_read[serial_id] = (now, text)
    return text

# --- WEEKLY BALANCE CHECK ---
# Once a week each stick asks the operator for its balance. An answer proves the SIM
# still sends and receives SMS, and shows its credit and internet allowance.
HEALTH_EVERY_DAYS = 7
HEALTH_WAIT_MINUTES = 30    # how long an answer may take to arrive
LOW_INTERNET_MB = 500       # warn when less than this is left
_health_looked_at = 0

def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row[0] if row and row[0] is not None else default

def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

def balance_warnings(balance):
    warnings = []
    if balance.get("credit") == 0:
        warnings.append("no credit")
    left = balance.get("internet_left_mb")
    if left is not None and left < LOW_INTERNET_MB:
        warnings.append(f"only {left} MB of internet left")
    return warnings

def health_check():
    global _health_looked_at
    if time.time() - _health_looked_at < 30:
        return
    _health_looked_at = now = time.time()
    with sqlite3.connect(DB_NAME) as conn:
        pending = json.loads(get_setting(conn, "health_pending", "null"))

        if pending is None:
            if now < float(get_setting(conn, "health_next", "0")):
                return
            sticks = [row[0] for row in conn.execute("SELECT device_id FROM devices ORDER BY device_id")]
            if not sticks:
                return
            asked = []
            for name in sticks:
                cur = conn.execute("INSERT INTO outbox (device_id, recipient, body) VALUES (?, ?, ?)",
                                   (name, BALANCE_NUMBER, BALANCE_TEXT))
                asked.append({"device": name, "outbox_id": cur.lastrowid})
            started_utc = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S')
            set_setting(conn, "health_pending", json.dumps({"started": now, "started_utc": started_utc, "sticks": asked}))
            print("🩺 Weekly balance check started: " + ", ".join(sticks))
            return

        results = []
        for stick in pending.get("sticks", []):
            balance = None
            for (body,) in conn.execute("SELECT body FROM messages WHERE device_id = ? AND received_at >= ? "
                                        "ORDER BY received_at DESC", (stick["device"], pending["started_utc"])):
                balance = parse_balance(body)
                if balance:
                    break
            sent = conn.execute("SELECT status, error FROM outbox WHERE id = ?", (stick["outbox_id"],)).fetchone() or ("missing", None)
            results.append({"device": stick["device"], "answered": balance is not None,
                            "balance": balance_label(balance), "warnings": balance_warnings(balance) if balance else [],
                            "send_status": sent[0], "error": sent[1]})
        ok = bool(results) and all(r["answered"] for r in results)
        if not ok and now - pending["started"] < HEALTH_WAIT_MINUTES * 60:
            return

        # Finished: record the outcome
        for stick in pending.get("sticks", []):
            conn.execute("UPDATE outbox SET status = 'failed', error = 'not sent before the balance check ended' "
                         "WHERE id = ? AND status IN ('pending', 'sending')", (stick["outbox_id"],))
        set_setting(conn, "health_result", json.dumps({
            "checked_at": datetime.datetime.now().strftime('%Y-%m-%d %H:%M'), "ok": ok, "results": results}))
        set_setting(conn, "health_next", str(pending["started"] + HEALTH_EVERY_DAYS * 86400))
        conn.execute("DELETE FROM settings WHERE key = 'health_pending'")
        settings = db.get_settings(conn)
        addresses = [row[0] for row in conn.execute(
            "SELECT DISTINCT forward_email FROM devices WHERE forward_email IS NOT NULL AND forward_email != ''")]

    lines = []
    for r in results:
        if r["answered"]:
            lines.append(f"{r['device']}: {r['balance'] or 'answered'}" + (f" (attention: {', '.join(r['warnings'])})" if r["warnings"] else ""))
        else:
            lines.append(f"{r['device']}: NO ANSWER (sending: {r['send_status']})")
    attention = not ok or any(r["warnings"] for r in results)
    print(f"🩺 Weekly balance check {'passed' if ok else 'FAILED'}: " + "; ".join(lines))
    if attention:
        notify("SMS sticks need attention" if ok else "SMS balance check failed", lines, settings, addresses)

def notify(title, lines, settings, addresses):
    """Tell the owner by email (to the forwarding addresses) and, if ALERT_WEBHOOK is set, by Discord."""
    if smtp_configured(settings):
        for address in addresses:
            try:
                send_email(settings, address, title, "\n".join(lines) + "\n")
            except Exception as exc:
                print(f"❌ Alert email to {address} failed: {exc}")
    webhook = os.environ.get("ALERT_WEBHOOK", "")
    if webhook.startswith("https://"):
        try:
            request = urllib.request.Request(
                webhook, data=json.dumps({"content": f"**{title}**\n" + "\n".join(lines)}).encode(),
                headers={"Content-Type": "application/json", "User-Agent": "sms-relay"})
            urllib.request.urlopen(request, timeout=20).close()
        except Exception as exc:
            print(f"❌ Alert webhook failed: {exc}")

def main():
    print("--- 📥 SMS Collector Started (Regex Fixed) ---")
    init_db()

    print(f"🔌 Found {len(get_connected_devices())} devices.")

    while True:
        current_devices = get_connected_devices()
        total_new = 0

        # Forget sticks that were unplugged so they get rooted again when they return
        for serial_id in list(_rooted):
            if serial_id not in current_devices:
                _rooted.discard(serial_id)
                _sim_info_checked.pop(serial_id, None)
                _radio_checked.pop(serial_id, None)
                _sim_read.pop(serial_id, None)

        for serial_id in current_devices:
            # Get the Friendly Name
            friendly_name = DEVICE_NAMES.get(serial_id, serial_id)

            # SMS and SIM info need adbd running as root; sticks can appear at any time
            if not ensure_root(serial_id):
                continue

            update_sim_info(serial_id, friendly_name)
            update_radio(serial_id, friendly_name)
            process_outbox(serial_id, friendly_name)

            # Fetch & Parse
            inbox = get_adb_output(serial_id, INBOX_QUERY)
            sim = read_sim(serial_id)

            all_msgs = parse_sms(inbox, "INBOX", friendly_name) + parse_sms(sim, "SIM", friendly_name)

            # Save
            with sqlite3.connect(DB_NAME) as conn:
                for msg in store_messages(conn, all_msgs):
                    print(f"✅ [{friendly_name}] New SMS from {msg['sender']}")
                    total_new += 1

        forward_new_messages()
        health_check()

        if total_new == 0:
            sys.stdout.write(".")
            sys.stdout.flush()

        time.sleep(CHECK_INTERVAL)

if __name__ == "__main__":
    main()

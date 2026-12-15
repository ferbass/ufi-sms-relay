"""What the adb collector and the stick-sync route share: stick names, the parser for
the sticks' 'content query' output, and storing messages and stick details."""
import datetime
import json
import os
import re

# Text of the former stick-to-stick check; still kept out of email forwarding
HEALTH_TEXT = "This is a sms health check!"


def device_names(text):
    """Parse DEVICE_NAMES ("serial=Name,serial=Name") into adb serial -> name shown in the inbox."""
    names = {}
    for pair in (text or "").split(","):
        serial, sep, name = pair.partition("=")
        if sep and serial.strip() and name.strip():
            names[serial.strip()] = name.strip()
    return names


# Cabled sticks without an entry are shown under their adb serial.
DEVICE_NAMES = device_names(os.environ.get("DEVICE_NAMES", ""))


def parse_sms(raw_data, source_name, device_label):
    messages = []
    if "No result found" in raw_data or not raw_data:
        return messages
    # adb prints CRLF line ends, a stick reporting by itself prints LF: same text, same ids
    raw_data = raw_data.replace("\r\n", "\n")

    # Regex to capture content between "Row: ..." lines
    row_pattern = re.compile(r'Row: \d+ (.*?)(?=Row: \d+ address=|$)', re.DOTALL)
    matches = row_pattern.findall(raw_data)

    for row_content in matches:
        sender = "Unknown"
        body = "Unknown"

        # Extract Address (Sender)
        address_match = re.search(r'address=(.*?)(, \w+=|$)', row_content)
        if address_match:
            sender = address_match.group(1).strip()

        # Extract Body (Message); the timestamps always follow it
        body_match = re.search(r'body=(.*?)(, date(?:_sent)?=-?\d*\s*(?:,|$))', row_content, re.DOTALL)
        if body_match:
            body = body_match.group(1).strip()

        # Timestamps in milliseconds: when the stick received it / when the network sent it
        stamps = {k: int(v) for k, v in re.findall(r', (date|date_sent)=(-?\d+)', row_content)}
        received_ms = stamps.get("date", 0)
        sent_ms = stamps.get("date_sent", 0)
        # Prefer the network's time; fall back to the stick's clock
        best_ms = sent_ms if sent_ms > 0 else received_ms
        if best_ms > 0:
            date = datetime.datetime.fromtimestamp(best_ms / 1000).strftime('%Y-%m-%d %H:%M:%S')
        else:
            date = "Unknown"

        # Unique ID (uses the raw timestamp so it does not depend on the timezone)
        msg_id = f"{device_label}|{source_name}|{received_ms or sent_ms}|{sender}|{body[:10]}"

        messages.append({
            "id": msg_id,
            "sender": sender,
            "body": body,
            "date": date,
            "source": source_name,
            "device_id": device_label
        })
    return messages


def store_messages(conn, messages):
    """Insert messages not seen before (and not deleted by the user). Returns the new ones."""
    new = []
    for msg in messages:
        if conn.execute("SELECT 1 FROM deleted_ids WHERE id = ?", (msg['id'],)).fetchone():
            continue
        cursor = conn.execute(
            "INSERT OR IGNORE INTO messages (id, sender, body, date, source, device_id) VALUES (?, ?, ?, ?, ?, ?)",
            (msg['id'], msg['sender'], msg['body'], msg['date'], msg['source'], msg['device_id']))
        if cursor.rowcount > 0:
            new.append(msg)
            balance = parse_balance(msg['body'])
            if balance:
                conn.execute("UPDATE devices SET balance = ?, balance_at = CURRENT_TIMESTAMP WHERE device_id = ?",
                             (json.dumps(balance), msg['device_id']))
    return new


def upsert_device(conn, friendly_name, serial_id, number, operator, radio=None):
    """Record that a stick was seen, keeping the last known number/operator if the SIM did not answer."""
    conn.execute('''
        INSERT INTO devices (device_id, serial, phone_number, operator, last_seen)
        VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(device_id) DO UPDATE SET
            serial = excluded.serial,
            phone_number = COALESCE(excluded.phone_number, devices.phone_number),
            operator = COALESCE(excluded.operator, devices.operator),
            last_seen = excluded.last_seen
    ''', (friendly_name, serial_id, number or None, operator or None))
    radio = clean_radio(radio)
    if radio:
        conn.execute("UPDATE devices SET network = ?, registered = ?, signal_bars = ?, signal_dbm = ?, "
                     "radio_at = CURRENT_TIMESTAMP WHERE device_id = ?",
                     (radio["network"], radio["registered"], radio["bars"], radio["dbm"], friendly_name))


# --- BALANCE (prepaid credit of a SIM) ---
# Vivo answers a free SMS with the word "Saldo" to 8000 with the balance, by SMS.
BALANCE_NUMBER = "8000"
BALANCE_TEXT = "Saldo"


def parse_balance(body):
    """Read the operator's answer to a balance request. None if the text is not one.

    Vivo's answer looks like: "Vc esta sem saldo disponivel. ... Internet: 4861 MB disponivel de 5120 MB ..."
    or names the credit in reais. Returns credit in reais (0.0 for none, None if not stated) and megabytes.
    """
    text = body or ""
    internet = re.search(r"Internet:\s*([\d.,]+)\s*(MB|GB)\s+dispon[ií]vel\s+de\s+([\d.,]+)\s*(MB|GB)", text, re.I)
    no_credit = re.search(r"sem\s+saldo", text, re.I)
    credit = re.search(r"saldo[^.\n]{0,60}?R\$\s*([\d.]+,\d{2}|\d+)", text, re.I)
    if not (internet or no_credit or credit):
        return None

    def megabytes(number, unit):
        value = float(number.replace(".", "").replace(",", ".")) if "," in number else float(number)
        return int(value * 1024) if unit.upper() == "GB" else int(value)

    result = {"credit": None, "internet_left_mb": None, "internet_total_mb": None}
    if no_credit:
        result["credit"] = 0.0
    elif credit:
        result["credit"] = float(credit.group(1).replace(".", "").replace(",", "."))
    if internet:
        result["internet_left_mb"] = megabytes(internet.group(1), internet.group(2))
        result["internet_total_mb"] = megabytes(internet.group(3), internet.group(4))
    return result


def balance_label(balance):
    """One line for a parsed balance, e.g. 'Internet 4.7 GB of 5.0 GB · no credit'."""
    if not balance:
        return None
    parts = []
    if balance.get("internet_left_mb") is not None:
        parts.append(f"Internet {balance['internet_left_mb'] / 1024:.1f} GB of {balance['internet_total_mb'] / 1024:.1f} GB")
    if balance.get("credit") is not None:
        parts.append("no credit" if balance["credit"] == 0 else f"credit R$ {balance['credit']:.2f}".replace(".", ","))
    return " · ".join(parts) or None


# --- RADIO STATE (registration and signal strength of each stick) ---
GENERATIONS = {
    "GPRS": "2G", "EDGE": "2G", "GSM": "2G",
    "UMTS": "3G", "HSDPA": "3G", "HSUPA": "3G", "HSPA": "3G", "TD-SCDMA": "3G", "HSPAP": "3G+", "HSPA+": "3G+",
    "LTE": "4G", "LTE_CA": "4G+", "LTE-CA": "4G+", "NR": "5G",
}
LTE_STEPS = (-125, -115, -105, -95, -85)   # RSRP in dBm: one bar for each step reached
UMTS_STEPS = (-111, -105, -95, -85, -75)   # 2G/3G level in dBm


def clean_radio(radio):
    """Keep only well-formed values from a radio report; None if there is nothing usable."""
    if not isinstance(radio, dict):
        return None

    def number(key, low, high):
        value = radio.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and low <= value <= high else None

    network = radio.get("network")
    network = network.strip()[:16] if isinstance(network, str) and network.strip() else None
    return {"network": network, "registered": 1 if radio.get("registered") else 0,
            "bars": number("bars", 0, 5), "dbm": number("dbm", -150, 0)}


def radio_from_dump(dump, network):
    """Read registration and signal from Android 4.4's 'dumpsys telephony.registry'.

    In the SignalStrength line, field 0 is the 2G/3G level (0-31, 99 unknown; dBm = 2*level - 113)
    and field 8 the LTE RSRP in dBm.
    """
    values = dict(line.strip().split("=", 1) for line in dump.splitlines() if "=" in line)
    state = values.get("mServiceState", "").split()
    fields = values.get("mSignalStrength", "").replace("SignalStrength:", "").split()
    dbm, steps = None, UMTS_STEPS
    try:
        if len(fields) > 8 and -141 < int(fields[8]) < 0:
            dbm, steps = int(fields[8]), LTE_STEPS
        elif fields and 0 <= int(fields[0]) <= 31:
            dbm = 2 * int(fields[0]) - 113
    except ValueError:
        pass
    return {"registered": bool(state) and state[0] == "0", "network": network or None,
            "bars": None if dbm is None else sum(dbm >= step for step in steps), "dbm": dbm}


def radio_label(device, stale_after=900):
    """How to show a stick's radio state: lit and dimmed bars, a short and a long text. None if never reported."""
    if not device or device["radio_at"] is None:
        return None
    if device["radio_age"] is not None and device["radio_age"] > stale_after:
        minutes = int(device["radio_age"] // 60)
        age = f"{minutes} min" if minutes < 120 else f"{minutes // 60} h"
        return {"lit": "", "dim": "", "short": "offline", "detail": f"not reporting, last seen {age} ago", "ok": False}
    if not device["registered"]:
        return {"lit": "", "dim": "", "short": "No service", "detail": "No service", "ok": False}
    bars = device["signal_bars"]
    glyphs = "▁▃▅▆█"
    lit, dim = ("", "") if bars is None else (glyphs[:bars], glyphs[bars:])
    short = GENERATIONS.get((device["network"] or "").upper(), device["network"] or "")
    detail = short if device["signal_dbm"] is None else f"{short} · {device['signal_dbm']} dBm".strip(" ·")
    return {"lit": lit, "dim": dim, "short": short, "detail": detail, "ok": True}

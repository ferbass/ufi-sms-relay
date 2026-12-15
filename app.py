from datetime import timedelta
from functools import wraps
import hmac
import json
import os
import re
import secrets
import sqlite3
import time

from flask import Flask, render_template, g, redirect, url_for, request, session, abort
from werkzeug.security import generate_password_hash, check_password_hash

from db import DB_NAME, init_db, get_settings
from messages import (BALANCE_NUMBER, BALANCE_TEXT, DEVICE_NAMES, balance_label, parse_sms, radio_label,
                      store_messages, upsert_device)
from mailer import send_email

app = Flask(__name__)

SECRET_KEY_FILE = "secret_key"


def load_secret_key():
    # Kept next to the database so logins survive restarts
    if not os.path.exists(SECRET_KEY_FILE):
        with open(os.open(SECRET_KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    with open(SECRET_KEY_FILE) as f:
        return f.read().strip()


def bootstrap():
    """Create the tables and, on first run, the admin account."""
    with sqlite3.connect(DB_NAME) as conn:
        init_db(conn)
        if not conn.execute("SELECT 1 FROM users WHERE role = 'admin'").fetchone():
            password = os.environ.get("ADMIN_PASSWORD")
            if not password:
                password = secrets.token_urlsafe(12)
                print(f"Created login 'admin' with password: {password}", flush=True)
            conn.execute("INSERT INTO users (username, password_hash, role) VALUES ('admin', ?, 'admin')",
                         (generate_password_hash(password),))


def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DB_NAME)
        db.row_factory = sqlite3.Row
    return db


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()


# --- LOGIN ---
def current_user():
    if 'user' not in g:
        g.user = None
        username = session.get('username')
        if username:
            g.user = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    return g.user


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            return redirect(url_for('login'))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if user is None:
            return redirect(url_for('login'))
        if user['role'] != 'admin':
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def can_access(device_id):
    """Admins see every stick; a stick login only its own."""
    user = current_user()
    return user['role'] == 'admin' or user['device_id'] == device_id


@app.context_processor
def inject_user():
    return {'user': current_user(), 'radio_label': radio_label, 'balance_text': balance_text}


def balance_text(device):
    """Last known balance of a stick with the day it was read, or None."""
    if not device or not device['balance']:
        return None
    label = balance_label(json.loads(device['balance']))
    return f"{label} · checked {device['balance_at'][:10]}" if label else None


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = None
    if request.method == 'POST':
        username = request.form.get('username', '').strip().lower()
        row = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
        if row and check_password_hash(row['password_hash'], request.form.get('password', '')):
            session.clear()
            session['username'] = row['username']
            session.permanent = True
            return redirect(url_for('index'))
        time.sleep(1)  # slow down password guessing
        error = "Wrong username or password."
    return render_template('login.html', error=error)


@app.route('/logout', methods=['POST'])
def logout():
    session.clear()
    return redirect(url_for('login'))


@app.route('/account', methods=['GET', 'POST'])
@login_required
def account():
    """Every user can change their own password, after confirming the current one."""
    notice = error = None
    if request.method == 'POST':
        user = current_user()
        password = request.form.get('password', '')
        if not check_password_hash(user['password_hash'], request.form.get('current', '')):
            time.sleep(1)
            error = "The current password is wrong."
        elif len(password) < 8:
            error = "Use a password of at least 8 characters."
        elif password != request.form.get('confirm', ''):
            error = "The two new passwords do not match."
        else:
            db = get_db()
            db.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                       (generate_password_hash(password), user['username']))
            db.commit()
            notice = "Password changed."
    return render_template('account.html', notice=notice, error=error)


# --- INBOX ---
def max_sms_length(body):
    # A single SMS holds 160 plain characters, or 70 if it has accents/emoji.
    return 160 if all(ord(ch) < 128 for ch in body) else 70


def visible_devices(cur):
    # One tab per device (each USB stick / SIM), with its number and message count.
    # Sticks known to the collector get a tab even before their first message.
    cur.execute("""
        SELECT ids.device_id AS device_id, d.phone_number AS phone_number,
               d.operator AS operator, d.forward_email AS forward_email,
               d.network AS network, d.registered AS registered, d.signal_bars AS signal_bars,
               d.signal_dbm AS signal_dbm, d.radio_at AS radio_at,
               d.balance AS balance, d.balance_at AS balance_at,
               (julianday('now') - julianday(d.radio_at)) * 86400 AS radio_age,
               (SELECT COUNT(*) FROM messages m WHERE m.device_id = ids.device_id) AS total
        FROM (SELECT device_id FROM messages UNION SELECT device_id FROM devices) ids
        LEFT JOIN devices d ON d.device_id = ids.device_id
        ORDER BY ids.device_id
    """)
    return [d for d in cur.fetchall() if can_access(d['device_id'])]


@app.route('/')
@login_required
def index():
    cur = get_db().cursor()
    devices = visible_devices(cur)
    total = sum(d['total'] for d in devices)
    numbers = {d['device_id']: d['phone_number'] for d in devices}

    if current_user()['role'] == 'admin':
        selected = request.args.get('device')
    else:
        selected = current_user()['device_id']

    if selected:
        cur.execute("SELECT * FROM messages WHERE device_id = ? ORDER BY date DESC, received_at DESC", (selected,))
    else:
        cur.execute("SELECT * FROM messages ORDER BY date DESC, received_at DESC")
    messages = cur.fetchall()

    # Recent outgoing messages for this view
    if selected:
        cur.execute("SELECT * FROM outbox WHERE device_id = ? ORDER BY id DESC LIMIT 10", (selected,))
    else:
        cur.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT 10")
    outbox = cur.fetchall()

    tab = 'send' if request.args.get('tab') == 'send' else 'inbox'
    return render_template('index.html', messages=messages, devices=devices,
                           selected=selected, total=total, numbers=numbers,
                           outbox=outbox, tab=tab, country_code=COUNTRY_CODE,
                           error=request.args.get('error'))


COUNTRY_CODE = "55"  # every message goes to a Brazilian number for now


def normalize_recipient(raw):
    """Turn what was typed into +55 followed by area code and number, or None if invalid."""
    digits = re.sub(r'\D', '', raw)
    # Accept a pasted number that already carries the country code
    if digits.startswith(COUNTRY_CODE) and len(digits) in (12, 13):
        digits = digits[len(COUNTRY_CODE):]
    # Area code (2 digits) + landline (8) or mobile (9)
    if len(digits) not in (10, 11):
        return None
    return f"+{COUNTRY_CODE}{digits}"


@app.route('/send', methods=['POST'])
@login_required
def send_sms():
    device = request.form.get('device', '').strip()
    recipient = normalize_recipient(request.form.get('recipient', ''))
    body = request.form.get('body', '').strip()

    db = get_db()
    cur = db.cursor()

    error = None
    if not can_access(device) or not cur.execute("SELECT 1 FROM devices WHERE device_id = ?", (device,)).fetchone():
        error = "Choose which SIM to send from."
    elif recipient is None:
        error = "Enter the number as area code + number, for example 11 91234 5678."
    elif not body:
        error = "The message is empty."
    elif len(body) > max_sms_length(body):
        error = f"Message too long: {len(body)} characters, limit is {max_sms_length(body)} for this text."

    if error:
        return redirect(url_for('index', device=request.form.get('view') or None, tab='send', error=error))

    # The collector owns the USB sticks; it picks this up within a few seconds.
    cur.execute("INSERT INTO outbox (device_id, recipient, body) VALUES (?, ?, ?)", (device, recipient, body))
    db.commit()
    return redirect(url_for('index', device=request.form.get('view') or None, tab='send'))


@app.route('/balance', methods=['POST'])
@login_required
def ask_balance():
    """Queue the operator's balance request for a SIM; the answer arrives in its inbox as an SMS."""
    device = request.form.get('device', '').strip()
    db = get_db()
    if not can_access(device) or not db.execute("SELECT 1 FROM devices WHERE device_id = ?", (device,)).fetchone():
        abort(404)
    waiting = db.execute("SELECT 1 FROM outbox WHERE device_id = ? AND recipient = ? AND status IN ('pending', 'sending')",
                         (device, BALANCE_NUMBER)).fetchone()
    if not waiting:
        db.execute("INSERT INTO outbox (device_id, recipient, body) VALUES (?, ?, ?)", (device, BALANCE_NUMBER, BALANCE_TEXT))
        db.commit()
    return redirect(url_for('index', device=request.form.get('view') or None, tab='send'))


@app.route('/delete', methods=['POST'])
@login_required
def delete_msg():
    msg_id = request.form.get('id', '')
    db = get_db()
    row = db.execute("SELECT device_id FROM messages WHERE id = ?", (msg_id,)).fetchone()
    if row is None or not can_access(row['device_id']):
        abort(404)

    # 1. Add to Blocklist (Trash Can) so collector ignores it
    db.execute("INSERT OR IGNORE INTO deleted_ids (id) VALUES (?)", (msg_id,))

    # 2. Delete from View
    db.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
    db.commit()

    # Stay on the inbox the message was deleted from
    return redirect(url_for('index', device=request.form.get('view') or None))


@app.route('/delete-many', methods=['POST'])
@login_required
def delete_many():
    db = get_db()
    deleted = 0
    for msg_id in request.form.getlist('ids')[:500]:
        row = db.execute("SELECT device_id FROM messages WHERE id = ?", (msg_id,)).fetchone()
        if row is None or not can_access(row['device_id']):
            continue
        db.execute("INSERT OR IGNORE INTO deleted_ids (id) VALUES (?)", (msg_id,))
        db.execute("DELETE FROM messages WHERE id = ?", (msg_id,))
        deleted += 1
    db.commit()
    return redirect(url_for('index', device=request.form.get('view') or None))


EMAIL_PATTERN = r'[^@\s,;]+@[^@\s,;]+\.[^@\s,;]+'


@app.route('/forward', methods=['POST'])
@login_required
def set_forward():
    """Each stick's login (or the admin) chooses where that stick's SMS are emailed."""
    device = request.form.get('device', '')
    view = request.form.get('view') or None
    db = get_db()
    if not can_access(device) or not db.execute("SELECT 1 FROM devices WHERE device_id = ?", (device,)).fetchone():
        abort(404)
    forward_email = request.form.get('forward_email', '').strip()
    if forward_email and not re.fullmatch(EMAIL_PATTERN, forward_email):
        return redirect(url_for('index', device=view, error=f"'{forward_email}' is not a valid email address."))
    db.execute("UPDATE devices SET forward_email = ? WHERE device_id = ?", (forward_email or None, device))
    db.commit()
    return redirect(url_for('index', device=view))


# --- ADMIN ---
SMTP_KEYS = ("smtp_host", "smtp_port", "smtp_user", "smtp_password", "smtp_from")


def stick_username(device_id):
    return re.sub(r'[^a-z0-9_.-]', '', device_id.lower())


@app.route('/admin')
@admin_required
def admin():
    db = get_db()
    cur = db.cursor()
    devices = visible_devices(cur)
    logins = {row['device_id']: row['username']
              for row in db.execute("SELECT device_id, username FROM users WHERE role = 'device'")}
    sticks = [{'device_id': d['device_id'], 'phone_number': d['phone_number'], 'radio': radio_label(d), 'balance': balance_text(d),
               'forward_email': d['forward_email'] or '',
               'username': logins.get(d['device_id']) or d['forward_email'] or stick_username(d['device_id']),
               'has_login': d['device_id'] in logins} for d in devices]
    settings = get_settings(db)
    health = {'result': json.loads(settings.get('health_result') or 'null'),
              'running': bool(settings.get('health_pending')),
              'next': time.strftime('%Y-%m-%d %H:%M', time.localtime(float(settings.get('health_next') or 0)))
                      if settings.get('health_next') else None}
    return render_template('admin.html', sticks=sticks, settings=settings, health=health,
                           notice=request.args.get('notice'), error=request.args.get('error'))


@app.route('/admin/health-check', methods=['POST'])
@admin_required
def admin_health_check():
    """Make the collector start the balance check on its next pass."""
    db = get_db()
    db.execute("INSERT INTO settings (key, value) VALUES ('health_next', '0') "
               "ON CONFLICT(key) DO UPDATE SET value = '0'")
    db.commit()
    return redirect(url_for('admin', notice="Balance check started; the result appears here in a few minutes."))


def check_username(db, username, current=None):
    """Return an error message if the login name cannot be used, else None."""
    # Either an email address (which doubles as the forwarding address) or a short name
    is_name = re.fullmatch(r'[a-z0-9][a-z0-9_.-]{2,31}', username)
    is_email = len(username) <= 100 and re.fullmatch(EMAIL_PATTERN, username)
    if not (is_name or is_email):
        return "Use an email address, or 3 to 32 lowercase letters, digits, dots, dashes or underscores."
    if username != current and db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        return f"The username '{username}' is already taken."
    return None


@app.route('/admin/stick', methods=['POST'])
@admin_required
def admin_stick():
    db = get_db()
    device_id = request.form.get('device_id', '')
    if not db.execute("SELECT 1 FROM devices WHERE device_id = ?", (device_id,)).fetchone():
        abort(404)

    forward_email = request.form.get('forward_email', '').strip()
    if forward_email and not re.fullmatch(EMAIL_PATTERN, forward_email):
        return redirect(url_for('admin', error=f"'{forward_email}' is not a valid email address."))

    row = db.execute("SELECT username FROM users WHERE role = 'device' AND device_id = ?", (device_id,)).fetchone()
    current = row['username'] if row else None
    username = request.form.get('username', '').strip().lower() or current or stick_username(device_id)
    password = request.form.get('password', '')

    # Validate everything before changing anything
    if current or password:
        error = check_username(db, username, current)
        if error:
            return redirect(url_for('admin', error=error))
    if password and len(password) < 8:
        return redirect(url_for('admin', error="Use a password of at least 8 characters."))

    # A new or renamed email login is also where this stick's SMS get forwarded,
    # unless a different forwarding address was typed in
    login_changed = (current and username != current) or (password and not current)
    if login_changed and not forward_email and re.fullmatch(EMAIL_PATTERN, username):
        forward_email = username

    db.execute("UPDATE devices SET forward_email = ? WHERE device_id = ?", (forward_email or None, device_id))
    notice = f"Saved {device_id}."
    if current and username != current:
        db.execute("UPDATE users SET username = ? WHERE username = ?", (username, current))
        notice = f"Saved {device_id}. Its login was renamed from '{current}' to '{username}'."
    if password:
        if current:
            db.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                       (generate_password_hash(password), username))
            notice = f"Saved {device_id}. Login '{username}' has the new password."
        else:
            db.execute("INSERT INTO users (username, password_hash, role, device_id) VALUES (?, ?, 'device', ?)",
                       (username, generate_password_hash(password), device_id))
            notice = f"Saved {device_id}. Created the login '{username}'."
    db.commit()
    return redirect(url_for('admin', notice=notice))


@app.route('/admin/stick/remove-login', methods=['POST'])
@admin_required
def admin_remove_login():
    db = get_db()
    db.execute("DELETE FROM users WHERE role = 'device' AND device_id = ?", (request.form.get('device_id', ''),))
    db.commit()
    return redirect(url_for('admin', notice="Login removed."))


@app.route('/admin/account', methods=['POST'])
@admin_required
def admin_account():
    db = get_db()
    current = current_user()['username']
    username = request.form.get('username', '').strip().lower() or current
    password = request.form.get('password', '')

    error = check_username(db, username, current)
    if not error and password and len(password) < 8:
        error = "Use a password of at least 8 characters."
    if error:
        return redirect(url_for('admin', error=error))

    changes = []
    if username != current:
        db.execute("UPDATE users SET username = ? WHERE username = ?", (username, current))
        session['username'] = username  # stay signed in under the new name
        changes.append(f"username is now '{username}'")
    if password:
        db.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                   (generate_password_hash(password), username))
        changes.append("password changed")
    db.commit()
    return redirect(url_for('admin', notice=("Admin account: " + ", ".join(changes) + ".") if changes else "Nothing to change."))


@app.route('/admin/smtp', methods=['POST'])
@admin_required
def admin_smtp():
    db = get_db()
    old = get_settings(db)
    for key in SMTP_KEYS:
        value = request.form.get(key, '').strip()
        # An empty password field keeps the saved password
        if key == 'smtp_password' and not value:
            value = old.get(key, '')
        db.execute("INSERT INTO settings (key, value) VALUES (?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    db.commit()

    test_to = request.form.get('test_to', '').strip()
    if request.form.get('action') == 'test':
        if not test_to:
            return redirect(url_for('admin', error="Enter an address to send the test email to."))
        try:
            send_email(get_settings(db), test_to, "SMS Relay test email",
                       "Email forwarding from SMS Relay is working.")
        except Exception as exc:
            return redirect(url_for('admin', error=f"Settings saved, but the test email failed: {exc}"))
        return redirect(url_for('admin', notice=f"Settings saved and test email sent to {test_to}."))
    return redirect(url_for('admin', notice="Email settings saved."))


bootstrap()
app.secret_key = load_secret_key()
# --- STANDALONE STICKS ---
# A stick running the 'smsstick' program (see stick/) reports here over the tailnet
# instead of being read over a USB cable. Disabled unless STICK_TOKEN is set.
@app.route('/stick/sync', methods=['POST'])
def stick_sync():
    token = os.environ.get("STICK_TOKEN", "")
    sent = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not token or not hmac.compare_digest(sent.encode(), token.encode()):
        abort(404)
    data = request.get_json(silent=True) or {}
    serial = str(data.get("serial") or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9]{4,32}", serial):
        abort(400)
    name = DEVICE_NAMES.get(serial, serial)
    db = get_db()

    messages = (parse_sms(str(data.get("inbox") or ""), "INBOX", name)
                + parse_sms(str(data.get("sim") or ""), "SIM", name))
    new = store_messages(db, messages)
    upsert_device(db, name, serial, data.get("number"), data.get("operator"), data.get("radio"))

    # Outcomes of messages this stick was asked to send
    for result in data.get("results") or []:
        db.execute("UPDATE outbox SET status = ?, error = ?, sent_at = CURRENT_TIMESTAMP "
                   "WHERE id = ? AND device_id = ? AND status = 'sending'",
                   ("sent" if result.get("ok") else "failed", result.get("error") or None,
                    result.get("id"), name))

    # Hand over what is queued; 'sending' keeps the cable collector from sending it too
    pending = db.execute("SELECT id, recipient, body FROM outbox WHERE device_id = ? AND status = 'pending' ORDER BY id",
                         (name,)).fetchall()
    for row in pending:
        db.execute("UPDATE outbox SET status = 'sending' WHERE id = ?", (row['id'],))
    db.commit()
    if new:
        print(f"Stick {name}: {len(new)} new SMS by sync", flush=True)
    return {"outbox": [dict(row) for row in pending]}



app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    # Lax: the login cookie is not sent on cross-site POSTs, which is the CSRF protection here
    SESSION_COOKIE_SAMESITE='Lax',
    PERMANENT_SESSION_LIFETIME=timedelta(days=30),
)

if __name__ == '__main__':
    # Debug mode exposes an interactive console to the network; opt in with FLASK_DEBUG=1.
    app.run(host='0.0.0.0', port=5000, debug=os.environ.get('FLASK_DEBUG') == '1')

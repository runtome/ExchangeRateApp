import sqlite3
import threading
import traceback
import json
import os
from datetime import datetime, date
from flask import (Flask, request, session, redirect, url_for,
                   flash, g, jsonify, get_flashed_messages)
from werkzeug.security import generate_password_hash, check_password_hash
import requests as req_lib

app = Flask(__name__)
app.secret_key = 'b9f2a1c8e4d7f3a0b5c2e9d6f1a4b7c0'
DATABASE = 'exchange_rate_system.db'
BOT_API_BASE = 'https://apigw1.bot.or.th/bot/public/stat-exchange-rate/v2/daily_avg_exg_rate/'

_last_sync_date = None
_scheduler_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Database initialisation
# ---------------------------------------------------------------------------

def init_db():
    conn = sqlite3.connect(DATABASE)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            created_at TEXT DEFAULT (datetime('now'))
        );
        CREATE TABLE IF NOT EXISTS exchange_rates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            period TEXT NOT NULL,
            currency_id TEXT NOT NULL,
            currency_name_th TEXT,
            currency_name_en TEXT,
            buying_sight REAL,
            buying_transfer REAL,
            selling REAL,
            mid_rate REAL,
            sync_type TEXT,
            created_at TEXT DEFAULT (datetime('now')),
            UNIQUE(period, currency_id) ON CONFLICT REPLACE
        );
        CREATE TABLE IF NOT EXISTS sync_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT DEFAULT (datetime('now')),
            target_date TEXT NOT NULL,
            sync_mode TEXT NOT NULL,
            status TEXT NOT NULL,
            message TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
    """)
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Request-scoped DB connection (NOT for use in background threads)
# ---------------------------------------------------------------------------

def get_db():
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE)
        db.row_factory = sqlite3.Row
    return db


@app.teardown_appcontext
def close_db(exception):
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------------------
# Settings helpers — use direct connections (safe from any thread)
# ---------------------------------------------------------------------------

def get_setting(key, default=None):
    conn = sqlite3.connect(DATABASE)
    row = conn.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    conn.close()
    return row[0] if row else default


def set_setting(key, value):
    conn = sqlite3.connect(DATABASE)
    conn.execute('INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)', (key, value))
    conn.commit()
    conn.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _safe_float(value):
    try:
        return float(value) if value not in (None, '', '-', 'N/A') else None
    except (TypeError, ValueError):
        return None


def _write_sync_log(target_date, sync_mode, status, message):
    conn = sqlite3.connect(DATABASE)
    conn.execute(
        "INSERT INTO sync_logs (timestamp, target_date, sync_mode, status, message) "
        "VALUES (datetime('now'), ?, ?, ?, ?)",
        (target_date, sync_mode, status, message)
    )
    conn.commit()
    conn.close()


def render_template_str(template, **kwargs):
    for key, value in kwargs.items():
        template = template.replace('{{' + key + '}}', str(value) if value is not None else '')
    return template


# ---------------------------------------------------------------------------
# Core sync function
# ---------------------------------------------------------------------------

def perform_sync(date_str: str, sync_mode: str):
    client_id = get_setting('client_id', '')
    if not client_id:
        msg = 'X-IBM-Client-Id is not configured. Please save it in the Control Panel.'
        _write_sync_log(date_str, sync_mode, 'ERROR', msg)
        return False, msg

    url = f"{BOT_API_BASE}?start_period={date_str}&end_period={date_str}"
    headers = {'X-IBM-Client-Id': client_id, 'accept': 'application/json'}

    try:
        resp = req_lib.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        data = resp.json()

        try:
            detail_list = data['result']['data']['data_detail']
        except KeyError:
            msg = f"Unexpected API response format for {date_str}. Keys: {list(data.keys())}"
            _write_sync_log(date_str, sync_mode, 'ERROR', msg)
            return False, msg

        if not detail_list:
            msg = f"No exchange rate data returned for {date_str} (holiday, weekend, or future date)."
            _write_sync_log(date_str, sync_mode, 'ERROR', msg)
            return False, msg

        conn = sqlite3.connect(DATABASE)
        count = 0
        for item in detail_list:
            buying_transfer = _safe_float(item.get('buying_transfer'))
            selling = _safe_float(item.get('selling'))
            mid_rate = None
            if buying_transfer is not None and selling is not None:
                mid_rate = (buying_transfer + selling) / 2

            conn.execute(
                """INSERT OR REPLACE INTO exchange_rates
                   (period, currency_id, currency_name_th, currency_name_en,
                    buying_sight, buying_transfer, selling, mid_rate, sync_type)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item.get('period'),
                    item.get('currency_id'),
                    item.get('currency_name_th'),
                    item.get('currency_name_en'),
                    _safe_float(item.get('buying_sight')),
                    buying_transfer,
                    selling,
                    mid_rate,
                    'REAL',
                )
            )
            count += 1
        conn.commit()
        conn.close()

        msg = f"Successfully synced {count} records for {date_str}."
        _write_sync_log(date_str, sync_mode, 'SUCCESS', msg)
        return True, msg

    except Exception:
        tb = traceback.format_exc()
        msg = f"Sync failed for {date_str}:\n{tb}"
        _write_sync_log(date_str, sync_mode, 'ERROR', msg)
        return False, msg


# ---------------------------------------------------------------------------
# Background scheduler
# ---------------------------------------------------------------------------

def _scheduler_thread():
    global _last_sync_date
    while True:
        try:
            now = datetime.now()
            today_str = now.strftime('%Y-%m-%d')
            if now.hour == 6 and now.minute < 1:
                with _scheduler_lock:
                    if _last_sync_date != today_str:
                        _last_sync_date = today_str
                        set_setting('last_sync_date', today_str)
                        perform_sync(today_str, 'AUTO_SCHEDULER')
        except Exception:
            pass
        threading.Event().wait(30)


# ---------------------------------------------------------------------------
# Auth guard
# ---------------------------------------------------------------------------

UNPROTECTED = {'login', 'register', 'static'}


@app.before_request
def require_login():
    if request.endpoint in UNPROTECTED:
        return
    if 'user_id' not in session:
        return redirect(url_for('login'))


# ---------------------------------------------------------------------------
# Auth routes
# ---------------------------------------------------------------------------

@app.route('/register', methods=['GET', 'POST'])
def register():
    error = ''
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        if not username:
            error = 'Username is required.'
        elif len(password) < 6:
            error = 'Password must be at least 6 characters.'
        else:
            try:
                db = get_db()
                db.execute(
                    'INSERT INTO users (username, password_hash) VALUES (?, ?)',
                    (username, generate_password_hash(password))
                )
                db.commit()
                flash('Account created successfully. Please log in.', 'success')
                return redirect(url_for('login'))
            except sqlite3.IntegrityError:
                error = 'That username is already taken.'

    error_block = (
        f'<div class="bg-red-50 border border-red-300 text-red-700 rounded-lg px-4 py-3 mb-4 text-sm">'
        f'<i class="fas fa-exclamation-circle mr-2"></i>{error}</div>'
    ) if error else ''
    return render_template_str(REGISTER_TEMPLATE, error_block=error_block)


@app.route('/login', methods=['GET', 'POST'])
def login():
    error = ''
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '')
        db = get_db()
        user = db.execute(
            'SELECT * FROM users WHERE username=?', (username,)
        ).fetchone()
        if user and check_password_hash(user['password_hash'], password):
            session['user_id'] = user['id']
            session['username'] = user['username']
            return redirect(url_for('dashboard'))
        error = 'Invalid username or password.'

    error_block = (
        f'<div class="bg-red-50 border border-red-300 text-red-700 rounded-lg px-4 py-3 mb-4 text-sm">'
        f'<i class="fas fa-exclamation-circle mr-2"></i>{error}</div>'
    ) if error else ''
    return render_template_str(LOGIN_TEMPLATE, error_block=error_block)


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('login'))


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------

@app.route('/')
def dashboard():
    db = get_db()
    total_records = db.execute('SELECT COUNT(*) FROM exchange_rates').fetchone()[0]
    real_records = db.execute(
        "SELECT COUNT(*) FROM exchange_rates WHERE sync_type='REAL'"
    ).fetchone()[0]
    last_log = db.execute('SELECT * FROM sync_logs ORDER BY id DESC LIMIT 1').fetchone()
    sync_logs = db.execute('SELECT * FROM sync_logs ORDER BY id DESC LIMIT 20').fetchall()
    currencies = db.execute(
        'SELECT DISTINCT currency_id, currency_name_en FROM exchange_rates ORDER BY currency_id'
    ).fetchall()
    client_id = get_setting('client_id', '')

    last_log_dict = dict(last_log) if last_log else {}
    last_status = last_log_dict.get('status', 'N/A')
    last_date = last_log_dict.get('target_date', '-')

    if last_status == 'SUCCESS':
        last_badge = (
            '<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium '
            'bg-green-100 text-green-800"><i class="fas fa-check-circle mr-1"></i>SUCCESS</span>'
        )
    elif last_status == 'ERROR':
        last_badge = (
            '<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium '
            'bg-red-100 text-red-800"><i class="fas fa-times-circle mr-1"></i>ERROR</span>'
        )
    else:
        last_badge = (
            '<span class="inline-flex items-center px-2.5 py-0.5 rounded-full text-xs font-medium '
            'bg-gray-100 text-gray-600">N/A</span>'
        )

    flash_msgs = get_flashed_messages(with_categories=True)
    flash_html = ''
    for category, message in flash_msgs:
        if category == 'success':
            flash_html += (
                f'<div class="bg-green-50 border border-green-300 text-green-800 rounded-lg px-4 py-3 mb-3 text-sm flex items-start gap-2">'
                f'<i class="fas fa-check-circle mt-0.5 text-green-600"></i><span>{message}</span></div>'
            )
        else:
            flash_html += (
                f'<div class="bg-red-50 border border-red-300 text-red-800 rounded-lg px-4 py-3 mb-3 text-sm flex items-start gap-2">'
                f'<i class="fas fa-exclamation-circle mt-0.5 text-red-600"></i><span>{message}</span></div>'
            )

    today_str = date.today().strftime('%Y-%m-%d')

    return render_template_str(
        DASHBOARD_TEMPLATE,
        total_records=total_records,
        real_records=real_records,
        last_badge=last_badge,
        last_date=last_date,
        client_id=client_id,
        logs_json=json.dumps([dict(r) for r in sync_logs]),
        currencies_json=json.dumps([dict(r) for r in currencies]),
        flash_messages=flash_html,
        username=session.get('username', ''),
        today=today_str,
    )


# ---------------------------------------------------------------------------
# Settings & manual sync
# ---------------------------------------------------------------------------

@app.route('/settings/client-id', methods=['POST'])
def save_client_id():
    client_id = request.form.get('client_id', '').strip()
    set_setting('client_id', client_id)
    flash('X-IBM-Client-Id saved successfully.', 'success')
    return redirect(url_for('dashboard'))


@app.route('/sync/manual', methods=['POST'])
def manual_sync():
    target_date = request.form.get('target_date', '').strip()
    if not target_date:
        target_date = date.today().strftime('%Y-%m-%d')
    success, message = perform_sync(target_date, 'MANUAL')
    flash(message, 'success' if success else 'danger')
    return redirect(url_for('dashboard'))


# ---------------------------------------------------------------------------
# JSON API endpoints
# ---------------------------------------------------------------------------

@app.route('/api/chart-data')
def api_chart_data():
    currency_id = request.args.get('currency_id', 'USD')
    rows = get_db().execute(
        """SELECT period, mid_rate FROM exchange_rates
           WHERE currency_id=? AND mid_rate IS NOT NULL
           ORDER BY period ASC LIMIT 90""",
        (currency_id,)
    ).fetchall()
    return jsonify({
        'labels': [r['period'] for r in rows],
        'values': [r['mid_rate'] for r in rows],
        'currency_id': currency_id,
    })


@app.route('/api/rates')
def api_rates():
    start_date = request.args.get('start_date', '')
    end_date = request.args.get('end_date', '')
    query = request.args.get('q', '').strip()
    page = max(1, int(request.args.get('page', 1)))
    per_page = 50

    conditions = []
    params = []
    if start_date:
        conditions.append('period >= ?')
        params.append(start_date)
    if end_date:
        conditions.append('period <= ?')
        params.append(end_date)
    if query:
        conditions.append('(currency_id LIKE ? OR currency_name_en LIKE ? OR currency_name_th LIKE ?)')
        params.extend([f'%{query}%', f'%{query}%', f'%{query}%'])

    where = ('WHERE ' + ' AND '.join(conditions)) if conditions else ''
    offset = (page - 1) * per_page

    db = get_db()
    rows = db.execute(
        f"""SELECT period, currency_id, currency_name_en, currency_name_th,
                   buying_sight, buying_transfer, selling, mid_rate, sync_type
            FROM exchange_rates {where}
            ORDER BY period DESC, currency_id ASC
            LIMIT ? OFFSET ?""",
        params + [per_page, offset]
    ).fetchall()
    total = db.execute(
        f'SELECT COUNT(*) FROM exchange_rates {where}', params
    ).fetchone()[0]

    return jsonify({
        'data': [dict(r) for r in rows],
        'total': total,
        'page': page,
        'per_page': per_page,
    })


# ---------------------------------------------------------------------------
# HTML Templates
# ---------------------------------------------------------------------------

LOGIN_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Login — BOT Exchange Rate</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.0/css/all.min.css">
</head>
<body class="bg-gradient-to-br from-indigo-100 via-purple-50 to-indigo-200 min-h-screen flex items-center justify-center p-4">
  <div class="bg-white rounded-2xl shadow-2xl p-8 w-full max-w-md">
    <div class="text-center mb-8">
      <div class="inline-flex items-center justify-center w-16 h-16 rounded-full bg-indigo-100 mb-4">
        <i class="fas fa-chart-line text-indigo-600 text-2xl"></i>
      </div>
      <h1 class="text-2xl font-bold text-gray-800">BOT Exchange Rate</h1>
      <p class="text-gray-500 text-sm mt-1">Sign in to your account</p>
    </div>
    {{error_block}}
    <form method="POST" action="/login" class="space-y-4">
      <div>
        <label class="block text-sm font-medium text-gray-700 mb-1">
          <i class="fas fa-user text-indigo-500 mr-1"></i>Username
        </label>
        <input type="text" name="username" required autocomplete="username"
          class="w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition">
      </div>
      <div>
        <label class="block text-sm font-medium text-gray-700 mb-1">
          <i class="fas fa-lock text-indigo-500 mr-1"></i>Password
        </label>
        <input type="password" name="password" required autocomplete="current-password"
          class="w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition">
      </div>
      <button type="submit"
        class="w-full bg-indigo-600 hover:bg-indigo-700 active:bg-indigo-800 text-white font-semibold py-2.5 rounded-lg transition-colors mt-2">
        <i class="fas fa-sign-in-alt mr-2"></i>Sign In
      </button>
    </form>
    <p class="text-center text-sm text-gray-500 mt-6">
      Don't have an account?
      <a href="/register" class="text-indigo-600 hover:text-indigo-800 font-medium hover:underline">Register here</a>
    </p>
  </div>
</body>
</html>"""


REGISTER_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Register — BOT Exchange Rate</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.0/css/all.min.css">
</head>
<body class="bg-gradient-to-br from-indigo-100 via-purple-50 to-indigo-200 min-h-screen flex items-center justify-center p-4">
  <div class="bg-white rounded-2xl shadow-2xl p-8 w-full max-w-md">
    <div class="text-center mb-8">
      <div class="inline-flex items-center justify-center w-16 h-16 rounded-full bg-indigo-100 mb-4">
        <i class="fas fa-user-plus text-indigo-600 text-2xl"></i>
      </div>
      <h1 class="text-2xl font-bold text-gray-800">Create Account</h1>
      <p class="text-gray-500 text-sm mt-1">BOT Exchange Rate System</p>
    </div>
    {{error_block}}
    <form method="POST" action="/register" class="space-y-4" onsubmit="return checkPasswords()">
      <div>
        <label class="block text-sm font-medium text-gray-700 mb-1">
          <i class="fas fa-user text-indigo-500 mr-1"></i>Username
        </label>
        <input type="text" name="username" required autocomplete="username"
          class="w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition">
      </div>
      <div>
        <label class="block text-sm font-medium text-gray-700 mb-1">
          <i class="fas fa-lock text-indigo-500 mr-1"></i>Password
          <span class="text-gray-400 font-normal">(min. 6 characters)</span>
        </label>
        <input type="password" id="password" name="password" required autocomplete="new-password"
          class="w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition">
      </div>
      <div>
        <label class="block text-sm font-medium text-gray-700 mb-1">
          <i class="fas fa-lock text-indigo-500 mr-1"></i>Confirm Password
        </label>
        <input type="password" id="confirm_password" required autocomplete="new-password"
          class="w-full border border-gray-300 rounded-lg px-3 py-2.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 focus:border-transparent transition">
        <p id="matchError" class="text-red-600 text-xs mt-1 hidden">Passwords do not match.</p>
      </div>
      <button type="submit"
        class="w-full bg-indigo-600 hover:bg-indigo-700 active:bg-indigo-800 text-white font-semibold py-2.5 rounded-lg transition-colors mt-2">
        <i class="fas fa-user-plus mr-2"></i>Create Account
      </button>
    </form>
    <p class="text-center text-sm text-gray-500 mt-6">
      Already have an account?
      <a href="/login" class="text-indigo-600 hover:text-indigo-800 font-medium hover:underline">Sign in</a>
    </p>
  </div>
  <script>
    function checkPasswords() {
      const p = document.getElementById('password').value;
      const c = document.getElementById('confirm_password').value;
      if (p !== c) {
        document.getElementById('matchError').classList.remove('hidden');
        return false;
      }
      return true;
    }
  </script>
</body>
</html>"""


DASHBOARD_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Dashboard — BOT Exchange Rate</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/font-awesome/6.5.0/css/all.min.css">
  <script src="https://cdn.jsdelivr.net/npm/chart.js@4.4.0/dist/chart.umd.min.js"></script>
</head>
<body class="bg-gray-50 min-h-screen">

  <!-- Navbar -->
  <nav class="bg-indigo-700 shadow-lg">
    <div class="max-w-7xl mx-auto px-4 py-3 flex items-center justify-between">
      <div class="flex items-center gap-3">
        <div class="bg-indigo-500 rounded-lg p-2">
          <i class="fas fa-chart-line text-white text-lg"></i>
        </div>
        <div>
          <h1 class="text-white font-bold text-lg leading-tight">BOT Exchange Rate</h1>
          <p class="text-indigo-200 text-xs">Bank of Thailand — Daily Average</p>
        </div>
      </div>
      <div class="flex items-center gap-3">
        <span class="text-indigo-200 text-sm hidden sm:block">
          <i class="fas fa-user-circle mr-1"></i>{{username}}
        </span>
        <a href="/logout"
          class="bg-indigo-600 hover:bg-indigo-500 border border-indigo-400 text-white text-sm px-3 py-1.5 rounded-lg transition-colors">
          <i class="fas fa-sign-out-alt mr-1"></i>Logout
        </a>
      </div>
    </div>
  </nav>

  <main class="max-w-7xl mx-auto px-4 py-6 space-y-6">

    <!-- Stats Row -->
    <div class="grid grid-cols-1 sm:grid-cols-3 gap-4">
      <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-5 flex items-center gap-4">
        <div class="bg-indigo-100 rounded-xl p-3">
          <i class="fas fa-database text-indigo-600 text-xl"></i>
        </div>
        <div>
          <p class="text-xs text-gray-500 font-medium uppercase tracking-wide">Total Records</p>
          <p class="text-2xl font-bold text-gray-800">{{total_records}}</p>
        </div>
      </div>
      <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-5 flex items-center gap-4">
        <div class="bg-green-100 rounded-xl p-3">
          <i class="fas fa-check-double text-green-600 text-xl"></i>
        </div>
        <div>
          <p class="text-xs text-gray-500 font-medium uppercase tracking-wide">Real Rate Records</p>
          <p class="text-2xl font-bold text-gray-800">{{real_records}}</p>
        </div>
      </div>
      <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-5 flex items-center gap-4">
        <div class="bg-purple-100 rounded-xl p-3">
          <i class="fas fa-sync-alt text-purple-600 text-xl"></i>
        </div>
        <div>
          <p class="text-xs text-gray-500 font-medium uppercase tracking-wide">Last Sync</p>
          <div class="flex items-center gap-2 mt-0.5">
            {{last_badge}}
            <span class="text-xs text-gray-500">{{last_date}}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Control Card -->
    <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-6">
      <h2 class="text-base font-semibold text-gray-700 mb-4 flex items-center gap-2">
        <i class="fas fa-sliders-h text-indigo-500"></i> Control Panel
      </h2>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-6">
        <!-- Client ID -->
        <form method="POST" action="/settings/client-id" class="space-y-2">
          <label class="block text-sm font-medium text-gray-700">
            <i class="fas fa-key text-indigo-400 mr-1"></i>X-IBM-Client-Id
          </label>
          <div class="flex gap-2">
            <input type="text" name="client_id" value="{{client_id}}" placeholder="Paste your BOT API Client ID"
              class="flex-1 border border-gray-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500 font-mono">
            <button type="submit"
              class="bg-indigo-600 hover:bg-indigo-700 text-white text-sm px-4 py-2 rounded-lg transition-colors whitespace-nowrap">
              <i class="fas fa-save mr-1"></i>Save
            </button>
          </div>
          <p class="text-xs text-gray-400">Get your Client ID from the BOT Open API developer portal.</p>
        </form>
        <!-- Manual Sync -->
        <form method="POST" action="/sync/manual" class="space-y-2">
          <label class="block text-sm font-medium text-gray-700">
            <i class="fas fa-calendar-alt text-indigo-400 mr-1"></i>Manual Sync Date
          </label>
          <div class="flex gap-2">
            <input type="date" name="target_date" value="{{today}}" max="{{today}}"
              class="flex-1 border border-gray-300 rounded-lg px-3 py-2 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500">
            <button type="submit"
              class="bg-green-600 hover:bg-green-700 text-white text-sm px-4 py-2 rounded-lg transition-colors whitespace-nowrap">
              <i class="fas fa-cloud-download-alt mr-1"></i>Sync Now
            </button>
          </div>
          <p class="text-xs text-gray-400">Fetch exchange rates for a specific date from BOT API.</p>
        </form>
      </div>
    </div>

    <!-- Flash Messages -->
    <div id="flashMessages">{{flash_messages}}</div>

    <!-- Analytics Card -->
    <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-6">
      <div class="flex items-center justify-between mb-4 flex-wrap gap-3">
        <h2 class="text-base font-semibold text-gray-700 flex items-center gap-2">
          <i class="fas fa-chart-area text-indigo-500"></i> Mid Rate Trend
        </h2>
        <div class="flex items-center gap-2">
          <label class="text-sm text-gray-600">Currency:</label>
          <select id="currencySelect"
            class="border border-gray-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500">
          </select>
        </div>
      </div>
      <div id="chartPlaceholder" class="text-center py-12 text-gray-400">
        <i class="fas fa-chart-line text-4xl mb-3"></i>
        <p class="text-sm">No data available. Sync exchange rates to view the chart.</p>
      </div>
      <canvas id="rateChart" class="hidden" style="max-height: 320px;"></canvas>
    </div>

    <!-- Sync Logs -->
    <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-6">
      <h2 class="text-base font-semibold text-gray-700 mb-4 flex items-center gap-2">
        <i class="fas fa-history text-indigo-500"></i> Recent Sync Logs
        <span class="text-xs text-gray-400 font-normal">(last 20)</span>
      </h2>
      <div class="overflow-x-auto">
        <table class="w-full text-sm">
          <thead>
            <tr class="bg-gray-50 text-gray-600 text-xs uppercase tracking-wide">
              <th class="px-4 py-2 text-left rounded-l-lg">Timestamp</th>
              <th class="px-4 py-2 text-left">Target Date</th>
              <th class="px-4 py-2 text-left">Mode</th>
              <th class="px-4 py-2 text-left">Status</th>
              <th class="px-4 py-2 text-left rounded-r-lg">Message</th>
            </tr>
          </thead>
          <tbody id="syncLogsBody" class="divide-y divide-gray-100">
            <tr><td colspan="5" class="px-4 py-8 text-center text-gray-400 text-sm">Loading...</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Rates Table -->
    <div class="bg-white rounded-xl shadow-sm border border-gray-100 p-6">
      <h2 class="text-base font-semibold text-gray-700 mb-4 flex items-center gap-2">
        <i class="fas fa-table text-indigo-500"></i> Exchange Rates
      </h2>
      <!-- Filters -->
      <div class="flex flex-wrap gap-3 mb-4">
        <div>
          <label class="block text-xs text-gray-500 mb-1">Start Date</label>
          <input type="date" id="filterStart"
            class="border border-gray-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500">
        </div>
        <div>
          <label class="block text-xs text-gray-500 mb-1">End Date</label>
          <input type="date" id="filterEnd"
            class="border border-gray-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500">
        </div>
        <div class="flex-1 min-w-48">
          <label class="block text-xs text-gray-500 mb-1">Search Currency</label>
          <input type="text" id="filterQ" placeholder="e.g. USD, Dollar..."
            class="w-full border border-gray-300 rounded-lg px-3 py-1.5 text-sm focus:outline-none focus:ring-2 focus:ring-indigo-500">
        </div>
        <div class="flex items-end gap-2">
          <button onclick="loadRates(1)"
            class="bg-indigo-600 hover:bg-indigo-700 text-white text-sm px-4 py-1.5 rounded-lg transition-colors">
            <i class="fas fa-search mr-1"></i>Search
          </button>
          <button onclick="clearFilters()"
            class="bg-gray-100 hover:bg-gray-200 text-gray-700 text-sm px-3 py-1.5 rounded-lg transition-colors">
            Clear
          </button>
        </div>
      </div>
      <div class="overflow-x-auto">
        <table class="w-full text-sm">
          <thead>
            <tr class="bg-gray-50 text-gray-600 text-xs uppercase tracking-wide">
              <th class="px-4 py-2 text-left rounded-l-lg">Period</th>
              <th class="px-4 py-2 text-left">Code</th>
              <th class="px-4 py-2 text-left">Currency</th>
              <th class="px-4 py-2 text-right">Buying Sight</th>
              <th class="px-4 py-2 text-right">Buying Transfer</th>
              <th class="px-4 py-2 text-right">Selling</th>
              <th class="px-4 py-2 text-right">Mid Rate</th>
              <th class="px-4 py-2 text-left rounded-r-lg">Type</th>
            </tr>
          </thead>
          <tbody id="ratesBody" class="divide-y divide-gray-100">
            <tr><td colspan="8" class="px-4 py-8 text-center text-gray-400 text-sm">Loading...</td></tr>
          </tbody>
        </table>
      </div>
      <div class="flex items-center justify-between mt-4">
        <span id="pageInfo" class="text-xs text-gray-500"></span>
        <div class="flex gap-2">
          <button id="prevBtn" onclick="changePage(-1)"
            class="px-3 py-1.5 text-sm border border-gray-300 rounded-lg hover:bg-gray-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors">
            <i class="fas fa-chevron-left mr-1"></i>Previous
          </button>
          <button id="nextBtn" onclick="changePage(1)"
            class="px-3 py-1.5 text-sm border border-gray-300 rounded-lg hover:bg-gray-50 disabled:opacity-40 disabled:cursor-not-allowed transition-colors">
            Next<i class="fas fa-chevron-right ml-1"></i>
          </button>
        </div>
      </div>
    </div>

  </main>

  <footer class="text-center text-xs text-gray-400 py-6 mt-4">
    BOT Exchange Rate System &mdash; Data sourced from Bank of Thailand Open API v2
  </footer>

  <script>
    // -----------------------------------------------------------------------
    // Server-injected data (safe JSON — never raw user strings)
    // -----------------------------------------------------------------------
    const SYNC_LOGS = {{logs_json}};
    const CURRENCIES = {{currencies_json}};

    // -----------------------------------------------------------------------
    // Sync Logs Table
    // -----------------------------------------------------------------------
    function renderSyncLogs(logs) {
      const tbody = document.getElementById('syncLogsBody');
      if (!logs.length) {
        tbody.innerHTML = '<tr><td colspan="5" class="px-4 py-8 text-center text-gray-400 text-sm">No sync logs yet.</td></tr>';
        return;
      }
      tbody.innerHTML = logs.map(log => {
        const badge = log.status === 'SUCCESS'
          ? '<span class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-green-100 text-green-800"><i class="fas fa-check-circle mr-1"></i>SUCCESS</span>'
          : '<span class="inline-flex items-center px-2 py-0.5 rounded-full text-xs font-medium bg-red-100 text-red-800"><i class="fas fa-times-circle mr-1"></i>ERROR</span>';
        const modeBadge = log.sync_mode === 'AUTO_SCHEDULER'
          ? '<span class="text-xs bg-purple-100 text-purple-700 px-2 py-0.5 rounded-full">AUTO</span>'
          : '<span class="text-xs bg-blue-100 text-blue-700 px-2 py-0.5 rounded-full">MANUAL</span>';
        const msg = log.message ? log.message.substring(0, 120) + (log.message.length > 120 ? '...' : '') : '-';
        return `<tr class="hover:bg-gray-50">
          <td class="px-4 py-2.5 text-xs text-gray-500 whitespace-nowrap">${log.timestamp || '-'}</td>
          <td class="px-4 py-2.5 text-xs font-mono">${log.target_date || '-'}</td>
          <td class="px-4 py-2.5">${modeBadge}</td>
          <td class="px-4 py-2.5">${badge}</td>
          <td class="px-4 py-2.5 text-xs text-gray-600 max-w-xs truncate" title="${escapeHtml(log.message || '')}">${escapeHtml(msg)}</td>
        </tr>`;
      }).join('');
    }

    // -----------------------------------------------------------------------
    // Rates Table
    // -----------------------------------------------------------------------
    let currentPage = 1;
    let totalPages = 1;

    async function loadRates(page = 1) {
      currentPage = page;
      const start = document.getElementById('filterStart').value;
      const end   = document.getElementById('filterEnd').value;
      const q     = document.getElementById('filterQ').value;

      const params = new URLSearchParams({ page });
      if (start) params.set('start_date', start);
      if (end)   params.set('end_date', end);
      if (q)     params.set('q', q);

      const tbody = document.getElementById('ratesBody');
      tbody.innerHTML = '<tr><td colspan="8" class="px-4 py-8 text-center text-gray-400 text-sm"><i class="fas fa-spinner fa-spin mr-2"></i>Loading...</td></tr>';

      try {
        const resp = await fetch('/api/rates?' + params);
        const result = await resp.json();
        totalPages = Math.ceil(result.total / result.per_page) || 1;

        if (!result.data.length) {
          tbody.innerHTML = '<tr><td colspan="8" class="px-4 py-8 text-center text-gray-400 text-sm">No records found.</td></tr>';
        } else {
          tbody.innerHTML = result.data.map(r => `<tr class="hover:bg-gray-50">
            <td class="px-4 py-2.5 text-sm font-mono">${r.period || '-'}</td>
            <td class="px-4 py-2.5 text-sm font-bold text-indigo-700">${r.currency_id || '-'}</td>
            <td class="px-4 py-2.5 text-sm text-gray-700">${r.currency_name_en || '-'}</td>
            <td class="px-4 py-2.5 text-sm text-right text-gray-600">${r.buying_sight != null ? r.buying_sight.toFixed(4) : '-'}</td>
            <td class="px-4 py-2.5 text-sm text-right text-gray-600">${r.buying_transfer != null ? r.buying_transfer.toFixed(4) : '-'}</td>
            <td class="px-4 py-2.5 text-sm text-right text-gray-600">${r.selling != null ? r.selling.toFixed(4) : '-'}</td>
            <td class="px-4 py-2.5 text-sm text-right font-semibold text-indigo-700">${r.mid_rate != null ? r.mid_rate.toFixed(4) : '-'}</td>
            <td class="px-4 py-2.5 text-xs"><span class="bg-indigo-50 text-indigo-600 px-2 py-0.5 rounded-full">${r.sync_type || '-'}</span></td>
          </tr>`).join('');
        }

        document.getElementById('pageInfo').textContent =
          `Page ${result.page} of ${totalPages} (${result.total.toLocaleString()} records)`;
        document.getElementById('prevBtn').disabled = currentPage <= 1;
        document.getElementById('nextBtn').disabled = currentPage >= totalPages;
      } catch(e) {
        tbody.innerHTML = '<tr><td colspan="8" class="px-4 py-8 text-center text-red-400 text-sm">Error loading data.</td></tr>';
      }
    }

    function changePage(delta) {
      const next = currentPage + delta;
      if (next >= 1 && next <= totalPages) loadRates(next);
    }

    function clearFilters() {
      document.getElementById('filterStart').value = '';
      document.getElementById('filterEnd').value = '';
      document.getElementById('filterQ').value = '';
      loadRates(1);
    }

    // -----------------------------------------------------------------------
    // Chart.js
    // -----------------------------------------------------------------------
    let rateChart = null;

    async function loadChart(currencyId) {
      try {
        const resp = await fetch('/api/chart-data?currency_id=' + encodeURIComponent(currencyId));
        const data = await resp.json();

        const canvas = document.getElementById('rateChart');
        const placeholder = document.getElementById('chartPlaceholder');

        if (!data.labels.length) {
          canvas.classList.add('hidden');
          placeholder.classList.remove('hidden');
          return;
        }

        placeholder.classList.add('hidden');
        canvas.classList.remove('hidden');

        if (rateChart) { rateChart.destroy(); rateChart = null; }

        rateChart = new Chart(canvas, {
          type: 'line',
          data: {
            labels: data.labels,
            datasets: [{
              label: currencyId + ' Mid Rate (THB)',
              data: data.values,
              borderColor: '#4f46e5',
              backgroundColor: 'rgba(79,70,229,0.08)',
              borderWidth: 2,
              pointRadius: 3,
              pointHoverRadius: 5,
              tension: 0.3,
              fill: true,
            }]
          },
          options: {
            responsive: true,
            maintainAspectRatio: true,
            plugins: {
              legend: { display: true, position: 'top' },
              tooltip: { mode: 'index', intersect: false }
            },
            scales: {
              y: { beginAtZero: false, grid: { color: 'rgba(0,0,0,0.05)' } },
              x: { ticks: { maxRotation: 45, maxTicksLimit: 15 } }
            }
          }
        });
      } catch(e) {
        console.error('Chart error:', e);
      }
    }

    // -----------------------------------------------------------------------
    // Utilities
    // -----------------------------------------------------------------------
    function escapeHtml(str) {
      return String(str)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }

    // -----------------------------------------------------------------------
    // Initialise
    // -----------------------------------------------------------------------
    renderSyncLogs(SYNC_LOGS);
    loadRates(1);

    // Populate currency selector
    const sel = document.getElementById('currencySelect');
    if (CURRENCIES.length) {
      CURRENCIES.forEach(c => {
        const opt = document.createElement('option');
        opt.value = c.currency_id;
        opt.textContent = c.currency_id + (c.currency_name_en ? ' — ' + c.currency_name_en : '');
        sel.appendChild(opt);
      });
      sel.addEventListener('change', () => loadChart(sel.value));
      loadChart(CURRENCIES[0].currency_id);
    }

    // Enter key in search
    document.getElementById('filterQ').addEventListener('keydown', e => {
      if (e.key === 'Enter') loadRates(1);
    });
  </script>
</body>
</html>"""


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == '__main__':
    init_db()
    _last_sync_date = get_setting('last_sync_date')

    scheduler = threading.Thread(target=_scheduler_thread, daemon=True)
    scheduler.start()

    app.run(debug=True, host='0.0.0.0', port=5000)

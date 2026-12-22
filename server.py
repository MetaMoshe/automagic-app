"""Automagic portfolio server.

Serves the built static site in public/, gates it behind the access form,
stores access emails, Book a Call leads and page visits, and provides a
password-protected admin dashboard at /admin.

Environment:
  ADMIN_PASSWORD  password for /admin (admin is disabled when unset)
  STRIPE_SECRET_KEY  optional; shows Stripe invoices in the client portal and admin
  SECRET_KEY      signs the access and admin cookies (set a long random value)
  DATABASE_URL    Postgres URL; when unset, SQLite at $DATA_DIR/portfolio.db
  DATA_DIR        folder for the SQLite file (default ./data)
  TURNSTILE_SITE_KEY, TURNSTILE_SECRET_KEY  optional; Cloudflare Turnstile CAPTCHA on the portfolio email gate
"""
import csv, gzip, hashlib, hmac, io, json, os, re, secrets, shutil, sqlite3, threading, time, urllib.parse, urllib.request
from functools import lru_cache
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse, quote

from flask import (Flask, Response, abort, g, jsonify, redirect, render_template_string,
                   request, send_file, session)
from itsdangerous import BadSignature, SignatureExpired, URLSafeSerializer, URLSafeTimedSerializer
from werkzeug.middleware.proxy_fix import ProxyFix

ROOT = os.path.dirname(os.path.abspath(__file__))
PUBLIC = os.path.join(ROOT, "public")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")


def _secret_key():
    """SECRET_KEY from the environment, else one stored on the data disk.

    A key generated per process would differ between gunicorn workers and change on every
    deploy, signing people out at random. The stored key is shared and survives deploys."""
    k = os.environ.get("SECRET_KEY", "").strip()
    if k:
        return k
    path = os.path.join(DATA_DIR, ".secret_key")
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    except FileExistsError:
        pass
    except OSError:
        return secrets.token_hex(32)
    for _ in range(20):  # another worker may be mid-write
        with open(path) as f:
            k = f.read().strip()
        if k:
            return k
        time.sleep(0.05)
    return secrets.token_hex(32)


SECRET_KEY = _secret_key()

app = Flask(__name__, static_folder=None)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)
app.config.update(SECRET_KEY=SECRET_KEY, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_NAME="am_admin", PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
                  MAX_CONTENT_LENGTH=27 * 1024 * 1024)  # uploads; other routes are capped at 64 KB in portal.guards
signer = URLSafeSerializer(SECRET_KEY, salt="am-access")
gate_signer = URLSafeTimedSerializer(SECRET_KEY, salt="am-gate")
TURNSTILE_SITE_KEY = os.environ.get("TURNSTILE_SITE_KEY", "").strip()
TURNSTILE_SECRET_KEY = os.environ.get("TURNSTILE_SECRET_KEY", "").strip()

EMAIL_RE = re.compile(r"^[^\s@]{1,64}@[^\s@]{1,190}\.[^\s@]{2,}$")
BOT_RE = re.compile(r"bot|crawl|spider|slurp|preview|monitor|headless|curl|wget|python-requests", re.I)
OPEN_PAGES = ("/", "/welcome/", "/terms/", "/login/")
INDEXED_PAGES = ("/",)  # everything else stays out of search engines
TYPES = ["AI Transformation", "AI Strategy", "AI Product Build", "Not sure yet"]


# ---------------------------------------------------------------- database
def db():
    if "db" not in g:
        if DATABASE_URL:
            import psycopg
            g.db = psycopg.connect(DATABASE_URL, autocommit=True)
        else:
            os.makedirs(DATA_DIR, exist_ok=True)
            g.db = sqlite3.connect(os.path.join(DATA_DIR, "portfolio.db"))
            g.db.execute("PRAGMA journal_mode=WAL")
    return g.db


@app.teardown_appcontext
def _close(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        if not DATABASE_URL:
            conn.commit()
        conn.close()


def q(sql, args=(), one=False):
    """Run SQL written with ? placeholders on either SQLite or Postgres."""
    if DATABASE_URL:
        sql = sql.replace("?", "%s")
    cur = db().execute(sql, args)
    rows = cur.fetchall() if cur.description else []
    return (rows[0] if rows else None) if one else rows


def init_db():
    pk = "SERIAL PRIMARY KEY" if DATABASE_URL else "INTEGER PRIMARY KEY AUTOINCREMENT"
    with app.app_context():
        for sql in (
            f"CREATE TABLE IF NOT EXISTS access (id {pk}, at TEXT NOT NULL, email TEXT NOT NULL, page TEXT, ua TEXT, ip_hash TEXT)",
            f"CREATE TABLE IF NOT EXISTS leads (id {pk}, at TEXT NOT NULL, name TEXT NOT NULL, company TEXT, website TEXT, email TEXT NOT NULL, engagement TEXT, notes TEXT, page TEXT, access_email TEXT)",
            f"CREATE TABLE IF NOT EXISTS visits (id {pk}, at TEXT NOT NULL, path TEXT NOT NULL, ref TEXT, vid TEXT, device TEXT, email TEXT)",
            "CREATE INDEX IF NOT EXISTS visits_at ON visits (at)",
        ):
            q(sql)
        for table in ("access", "visits"):
            for col in ("country", "city"):
                try:
                    q(f"ALTER TABLE {table} ADD COLUMN {'IF NOT EXISTS ' if DATABASE_URL else ''}{col} TEXT")
                except sqlite3.OperationalError:
                    pass  # column already there
        # Engagement tracking: page-view id, session id, active seconds, scroll %, sections read, UTM tag.
        for col, typ in (("pv", "TEXT"), ("sid", "TEXT"), ("active", "INTEGER"), ("scroll", "INTEGER"),
                         ("sections", "TEXT"), ("utm", "TEXT"), ("actions", "TEXT")):
            try:
                q(f"ALTER TABLE visits ADD COLUMN {'IF NOT EXISTS ' if DATABASE_URL else ''}{col} {typ}")
            except sqlite3.OperationalError:
                pass  # column already there
        q("CREATE INDEX IF NOT EXISTS visits_pv ON visits (pv)")
        if not DATABASE_URL:
            db().commit()


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------- geolocation
# Country and city come from the free DB-IP City Lite database (CC BY 4.0), downloaded
# once a month to DATA_DIR. Only the place name is stored, never the IP address.
GEO_FILE = os.path.join(DATA_DIR, "dbip-city-lite.mmdb")
_geo = {"reader": None, "mtime": 0}
_geo_lock = threading.Lock()


def _geo_download():
    lock = GEO_FILE + ".lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if time.time() - os.path.getmtime(lock) < 900:
                return  # another worker is downloading
            os.remove(lock)  # left behind by a worker that was stopped mid-download (e.g. a deploy)
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return
    try:
        today = datetime.now(timezone.utc)
        months = [today.strftime("%Y-%m"), (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")]
        for m in months:
            url = f"https://download.db-ip.com/free/dbip-city-lite-{m}.mmdb.gz"
            try:
                tmp = GEO_FILE + ".part"
                req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; AutomagicSite/1.0)"})
                with urllib.request.urlopen(req, timeout=300) as r, gzip.GzipFile(fileobj=r) as gz, open(tmp, "wb") as out:
                    shutil.copyfileobj(gz, out, 1 << 20)
                os.replace(tmp, GEO_FILE)
                app.logger.info("Geo database updated from %s", url)
                _geo_status("")
                return
            except Exception as e:  # try last month's file
                app.logger.warning("Geo download failed for %s: %s", url, e)
                _geo_status(f"{url.rsplit('/', 1)[-1]}: {e}")
    finally:
        os.close(fd)
        os.remove(lock)


def _geo_status(err):
    """Remember the last download error (shared by all workers) so the admin can show it."""
    try:
        with open(GEO_FILE + ".err", "w") as f:
            f.write(f"{now()} {err}"[:300] if err else "")
    except OSError:
        pass


def geo_status():
    """For the admin: whether city lookup works, and why not if it doesn't."""
    if _geo_reader():
        return True, datetime.fromtimestamp(_geo["mtime"], timezone.utc).strftime("%Y-%m-%d")
    try:
        with open(GEO_FILE + ".err") as f:
            err = f.read().strip()
    except OSError:
        err = ""
    if os.path.exists(GEO_FILE + ".lock"):
        return False, "downloading the city database now"
    return False, err or "city database not downloaded yet"


def _geo_reader():
    try:
        mtime = os.path.getmtime(GEO_FILE)
    except OSError:
        mtime = 0
    if not mtime or time.time() - mtime > 32 * 86400:
        threading.Thread(target=_geo_download, daemon=True).start() if not os.path.exists(GEO_FILE + ".lock") else None
    if mtime and mtime != _geo["mtime"]:
        with _geo_lock:
            try:
                import maxminddb
                _geo["reader"], _geo["mtime"] = maxminddb.open_database(GEO_FILE), mtime
                geo_lookup.cache_clear()
            except Exception as e:
                app.logger.warning("Geo database not readable: %s", e)
    return _geo["reader"]


@lru_cache(maxsize=4096)
def geo_lookup(ip):
    reader = _geo["reader"]
    if not reader or not ip:
        return None, None
    try:
        rec = reader.get(ip) or {}
    except ValueError:
        return None, None
    name = lambda k: ((rec.get(k) or {}).get("names") or {}).get("en")
    return name("country"), name("city")


def client_ip():
    for h in ("CF-Connecting-IP", "True-Client-IP"):
        if request.headers.get(h):
            return request.headers[h].strip()
    xff = request.headers.get("X-Forwarded-For", "")
    return xff.split(",")[0].strip() if xff else (request.remote_addr or "")


def where():
    _geo_reader()
    country, city = geo_lookup(client_ip())
    if not country:
        cc = request.headers.get("CF-IPCountry", "")
        country = cc if re.fullmatch(r"[A-Z]{2}", cc) and cc not in ("XX", "T1") else None
    return country, city


def ip_hash():
    ip = request.remote_addr or ""
    return hashlib.sha256((SECRET_KEY + ip).encode()).hexdigest()[:16]


def clip(v, n):
    return str(v or "").strip()[:n]


def access_email():
    try:
        return signer.loads(request.cookies.get("am_access", ""))
    except BadSignature:
        return None


# ---------------------------------------------------------------- spam protection for the email gate
# Four layers: a signed form token the page must fetch first (bots posting straight to the API fail),
# a minimum time on the form, a hidden honeypot field, a per-IP hourly cap, and Cloudflare Turnstile
# (a CAPTCHA, usually invisible) when TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY are set.
GATE_MIN_SECONDS = 2
GATE_MAX_PER_HOUR = 5


@app.get("/api/access/challenge")
def api_access_challenge():
    resp = jsonify(token=gate_signer.dumps({"n": secrets.token_hex(8)}), turnstile=TURNSTILE_SITE_KEY or None)
    resp.headers["Cache-Control"] = "no-store"
    return resp


def turnstile_ok(token):
    if not TURNSTILE_SECRET_KEY:
        return True
    if not token:
        return False
    try:
        body = urllib.parse.urlencode({"secret": TURNSTILE_SECRET_KEY, "response": token[:2048],
                                       "remoteip": client_ip() or ""}).encode()
        req = urllib.request.Request("https://challenges.cloudflare.com/turnstile/v0/siteverify", data=body)
        with urllib.request.urlopen(req, timeout=8) as r:
            return bool(json.loads(r.read().decode()).get("success"))
    except Exception:
        app.logger.warning("Turnstile verification failed to run", exc_info=True)
        return False


def gate_check(d):
    """None when the sign-up looks human, else the error to show."""
    retry = "We couldn't verify the form. Please reload the page and try again."
    if d.get("website"):  # honeypot, hidden from people
        return retry
    try:
        gate_signer.loads(str(d.get("token") or ""), max_age=2 * 3600)
    except SignatureExpired:
        return "This page has been open a long time. Please reload it and try again."
    except BadSignature:
        return retry
    try:
        _, ts = gate_signer.loads(str(d.get("token")), return_timestamp=True)
        if (datetime.now(timezone.utc) - ts).total_seconds() < GATE_MIN_SECONDS:
            return retry
    except Exception:
        return retry
    hour_ago = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    if q("SELECT COUNT(*) FROM access WHERE ip_hash = ? AND at >= ?", (ip_hash(), hour_ago), one=True)[0] >= GATE_MAX_PER_HOUR:
        return "Too many sign-ups from your network. Please try again in an hour."
    if not turnstile_ok(str(d.get("captcha") or "")):
        return "Please complete the verification check and try again."
    return None


# ---------------------------------------------------------------- public API
@app.post("/api/access")
def api_access():
    d = request.get_json(silent=True) or {}
    email = clip(d.get("email"), 254).lower()
    if not EMAIL_RE.match(email):
        return jsonify(ok=False, error="Please enter a valid email address."), 400
    if d.get("agreedTerms") is not True:
        return jsonify(ok=False, error="Please accept the terms to continue."), 400
    err = gate_check(d)
    if err:
        return jsonify(ok=False, error=err), 400
    page = clip(d.get("page"), 300)
    country, city = where()
    q("INSERT INTO access (at, email, page, ua, ip_hash, country, city) VALUES (?, ?, ?, ?, ?, ?, ?)",
      (now(), email, page, clip(request.user_agent.string, 300), ip_hash(), country, city))
    resp = jsonify(ok=True)
    resp.set_cookie("am_access", signer.dumps(email), max_age=180 * 86400, httponly=True,
                    secure=request.is_secure, samesite="Lax")
    return resp


@app.post("/api/lead")
def api_lead():
    d = request.get_json(silent=True) or {}
    if d.get("hp"):  # honeypot field, hidden from people
        return jsonify(ok=True)
    name, email = clip(d.get("name"), 120), clip(d.get("email"), 254).lower()
    if not name:
        return jsonify(ok=False, error="Please enter your full name."), 400
    if not EMAIL_RE.match(email):
        return jsonify(ok=False, error="Please enter a valid email address."), 400
    eng = clip(d.get("engagement"), 40)
    if eng and eng not in TYPES:
        eng = ""
    q("INSERT INTO leads (at, name, company, website, email, engagement, notes, page, access_email) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
      (now(), name, clip(d.get("company"), 160), clip(d.get("website"), 300), email, eng,
       clip(d.get("notes"), 4000), clip(d.get("page"), 300), access_email()))
    return jsonify(ok=True)


@app.post("/api/event")
def api_event():
    ua = request.user_agent.string or ""
    if BOT_RE.search(ua) or session.get("admin"):
        return "", 204
    try:
        d = json.loads(request.get_data(as_text=True) or "{}")
    except ValueError:
        return "", 204
    if d.get("t") == "ping":
        # Engagement update for a page view already recorded. The beacon sends running totals.
        pv, vid = clip(d.get("pv"), 40), clip(d.get("vid"), 40)
        if pv:
            try:
                active = max(0, min(int(d.get("active") or 0), 4 * 3600))
                scroll = max(0, min(int(d.get("scroll") or 0), 100))
            except (TypeError, ValueError):
                return "", 204
            secs = [clip(x, 60) for x in (d.get("sections") or []) if isinstance(x, str)][:40]
            acts = [clip(x, 60) for x in (d.get("actions") or []) if isinstance(x, str)][:30]
            q("UPDATE visits SET active = ?, scroll = ?, sections = ?, actions = ? WHERE pv = ? AND COALESCE(vid, '') = ?",
              (active, scroll, json.dumps(secs), json.dumps(acts) if acts else None, pv, vid))
        return "", 204
    path = clip(d.get("path"), 300)
    if not path.startswith("/"):
        return "", 204
    ref = urlparse(clip(d.get("ref"), 500)).hostname or ""
    if ref == request.host.split(":")[0]:
        ref = ""
    device = "Phone" if re.search(r"Mobi|iPhone|Android", ua) else "Tablet" if re.search(r"iPad|Tablet", ua) else "Desktop"
    country, city = where()
    utm = clip(d.get("utm"), 200).strip("|") or None
    q("INSERT INTO visits (at, path, ref, vid, device, email, country, city, pv, sid, utm) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
      (now(), path, ref, clip(d.get("vid"), 40), device, access_email(), country, city,
       clip(d.get("pv"), 40) or None, clip(d.get("sid"), 40) or None, utm))
    return "", 204


@app.get("/healthz")
def healthz():
    return "ok"


# ---------------------------------------------------------------- admin
_fails = defaultdict(list)


def admin_required():
    if not ADMIN_PASSWORD:
        abort(503, "Admin is disabled: set ADMIN_PASSWORD.")
    if not session.get("admin"):
        return redirect("/admin/login")
    return None


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    if not ADMIN_PASSWORD:
        abort(503, "Admin is disabled: set ADMIN_PASSWORD.")
    err = ""
    if request.method == "POST":
        key = ip_hash()
        _fails[key] = [t for t in _fails[key] if t > time.time() - 900]
        if len(_fails[key]) >= 8:
            err = "Too many attempts. Try again in 15 minutes."
        elif hmac.compare_digest(request.form.get("password", "").encode(), ADMIN_PASSWORD.encode()):
            session.clear()
            session.permanent = True
            session["admin"] = True
            return redirect("/admin")
        else:
            _fails[key].append(time.time())
            err = "That password is not right."
    return render_template_string(LOGIN_HTML, err=err)


@app.post("/admin/logout")
def admin_logout():
    session.clear()
    return redirect("/admin/login")


@app.get("/admin/export/<name>.csv")
def admin_export(name):
    r = admin_required()
    if r:
        return r
    cols = {"access": "at, email, page, country, city", "leads": "at, name, company, website, email, engagement, notes, page, access_email, status, admin_notes",
            "visits": "at, path, ref, vid, device, email, country, city, sid, active, scroll, sections, actions, utm"}
    if name not in cols:
        abort(404)
    rows = q(f"SELECT {cols[name]} FROM {name} ORDER BY at DESC")
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c.strip() for c in cols[name].split(",")])
    for row in rows:
        w.writerow(["'" + str(c) if str(c or "")[:1] in "=+-@" else c for c in row])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=automagic-{name}.csv"})


# ---------------------------------------------------------------- static site + gate
@app.get("/revscale")
@app.get("/revscale/")
def removed_case_study():
    # The Revscale case study was taken down; old shared links go to the portfolio.
    return redirect("/work/", code=301)


@app.get("/", defaults={"path": ""})
@app.get("/<path:path>")
def site(path):
    full = os.path.normpath(os.path.join(PUBLIC, path))
    if not full.startswith(PUBLIC):
        abort(404)
    if os.path.isdir(full):
        if path and not path.endswith("/"):
            return redirect("/" + path + "/" + (("?" + request.query_string.decode()) if request.query_string else ""))
        full = os.path.join(full, "index.html")
    if not os.path.isfile(full):
        abort(404)
    if full.endswith(".html"):
        page = "/" + path
        if page not in OPEN_PAGES and not access_email() and not session.get("admin") and not portal.current_client():
            return redirect("/welcome/?next=" + quote(page))
        resp = send_file(full, max_age=0)
        resp.headers["Cache-Control"] = "no-store"
        return resp
    return send_file(full, max_age=3600)


@app.after_request
def headers(resp):
    if request.path not in INDEXED_PAGES:
        resp.headers.setdefault("X-Robots-Tag", "noindex")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    resp.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    if request.path.startswith(("/admin", "/portal")):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- admin pages
from admin_ui import BASE_CSS, FONTS  # noqa: E402

LOGIN_HTML = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Automagic Admin</title><meta name="robots" content="noindex"><link rel="icon" href="/favicon.ico" sizes="any"><link rel="icon" type="image/svg+xml" href="/brand/favicon.svg"><link rel="apple-touch-icon" href="/apple-touch-icon.png"><meta name="theme-color" content="#051715">""" + FONTS + """<style>""" + BASE_CSS + """
main{min-height:100vh;display:grid;place-items:center;padding:16px}
form{width:min(100%,380px);background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:28px}
label{display:block;margin:18px 0 8px}input{width:100%;font:16px Inter,sans-serif;color:var(--ink);background:var(--bg);border:1.5px solid var(--line);border-radius:10px;padding:12px}
input:focus{outline:none;border-color:var(--cyan)}button{width:100%;margin-top:16px;padding:13px}.err{color:#F2B8B5;font-size:14px;min-height:20px;margin:10px 0 0}
</style></head><body><main><form method="post"><p class="mono">Automagic</p><h1 style="margin:4px 0 0">Admin sign in</h1>
<label for="pw" class="mono">Password</label><input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
<p class="err" role="alert">{{ err }}</p><button type="submit">Sign in</button></form></main></body></html>"""

init_db()

import portal  # noqa: E402  (client portal + CRM; imports this module)
portal.init()
app.register_blueprint(portal.bp)
import admin  # noqa: E402  (left-menu admin: inbox, analytics, lead CRM, visitors)
admin.init()
app.register_blueprint(admin.bp)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), debug=False)

import os, re, sqlite3, secrets, time
from datetime import datetime, timedelta
from functools import wraps
from zoneinfo import ZoneInfo
from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, g, abort)
from werkzeug.middleware.proxy_fix import ProxyFix
from mailer import send_email          # also loads .env, so keep this import first
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
os.makedirs(app.instance_path, exist_ok=True)

# On PythonAnywhere (or any host behind a proxy) use the real visitor IP.
if os.environ.get("PYTHONANYWHERE_DOMAIN") or os.environ.get("TRUST_PROXY") == "1":
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)


def _secret_key():
    """SECRET_KEY from the environment, else a random key saved in instance/ (never a guessable default)."""
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    path = os.path.join(app.instance_path, "secret_key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    return open(path).read().strip()


app.secret_key = _secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  SESSION_COOKIE_SECURE=True,          # switched off below for local `python app.py`
                  PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
                  MAX_CONTENT_LENGTH=16 * 1024)
DB = os.path.join(app.instance_path, "shop.db")
TZ = ZoneInfo("Europe/London")            # servers are usually UTC; the shop is not
SLOT_MINUTES = 15                         # bookings start on the quarter hour
DEFAULT_MINUTES = 30                      # used if a booked service was later deleted

SCHEMA = """
create table if not exists users(id integer primary key, username text unique, password_hash text);
create table if not exists services(id integer primary key, name text, description text, price real, minutes integer);
create table if not exists hours(id integer primary key, day text, times text);
create table if not exists bookings(id integer primary key, name text, phone text, email text, service_id integer,
  when_at text, status text default 'pending', created text default current_timestamp);
create table if not exists login_attempts(id integer primary key, ip text, at real);
"""

SHOP = {
    "name": "Harbour & Co.",
    "phone": os.environ.get("SHOP_PHONE", "01234 567890"),
    "address": os.environ.get("SHOP_ADDRESS", "12 The Quay, Barnstaple"),
    "builder": os.environ.get("BUILDER_NAME", ""),          # shown in the footer if set
    "builder_contact": os.environ.get("BUILDER_CONTACT", ""),
}


def now():
    """Current UK local time as a naive datetime (matches what the booking form sends)."""
    return datetime.now(TZ).replace(tzinfo=None)


def init_db():
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    cols = lambda t: [r[1] for r in c.execute(f"pragma table_info({t})")]
    if "email" not in cols("bookings"):
        c.execute("alter table bookings add column email text")
    if "role" not in cols("users"):
        c.execute("alter table users add column role text default 'admin'")
    if not c.execute("select 1 from users").fetchone():
        pw = os.environ.get("ADMIN_PASSWORD")
        if not pw:                                  # never fall back to a known password
            pw = secrets.token_urlsafe(12)
            with open(os.path.join(app.instance_path, "ADMIN_PASSWORD.txt"), "w") as f:
                f.write(f"username: admin\npassword: {pw}\nChange it with: python manage.py set-password admin\n")
        c.execute("insert into users(username,password_hash,role) values('admin',?, 'admin')",
                  (generate_password_hash(pw),))
        c.executemany("insert into services(name,description,price,minutes) values(?,?,?,?)", [
            ("Classic haircut", "Scissor or clipper cut, finished with a style", 18, 30),
            ("Skin fade", "Sharp fade blended to your length", 20, 40),
            ("Hot towel shave", "Straight razor shave with hot towels", 22, 30),
            ("Beard trim", "Shaped and tidied with a razor edge", 12, 20)])
        c.executemany("insert into hours(day,times) values(?,?)", [
            ("Monday", "Closed"), ("Tuesday", "9:00 – 17:30"), ("Wednesday", "9:00 – 17:30"),
            ("Thursday", "9:00 – 19:00"), ("Friday", "9:00 – 19:00"),
            ("Saturday", "8:30 – 16:00"), ("Sunday", "Closed")])
    # Optional read-only demo login for showing prospects: set DEMO_PASSWORD (username: demo)
    demo_pw = os.environ.get("DEMO_PASSWORD")
    if demo_pw:
        h = generate_password_hash(demo_pw)
        if c.execute("select 1 from users where username='demo'").fetchone():
            c.execute("update users set password_hash=?, role='demo' where username='demo'", (h,))
        else:
            c.execute("insert into users(username,password_hash,role) values('demo',?, 'demo')", (h,))
    c.commit(); c.close()


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB, timeout=10)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d:
        d.close()


@app.before_request
def csrf_check():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and not secrets.compare_digest(
            request.form.get("csrf", ""), session["csrf"]):
        abort(400)


@app.after_request
def headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    if request.path.startswith("/admin"):
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
        resp.headers["Cache-Control"] = "no-store"
    return resp


@app.context_processor
def inject():
    return {"csrf": session.get("csrf", ""), "shop": SHOP["name"], "info": SHOP,
            "is_demo": session.get("role") == "demo"}


def admin_required(f):
    @wraps(f)
    def wrap(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return f(*a, **k)
    return wrap


def writer_required(f):
    """Admin only. The demo account can look around but every change is refused."""
    @wraps(f)
    def wrap(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("login"))
        if session.get("role") == "demo":
            flash("This is a read-only demo account, so changes are switched off.", "error")
            return redirect(url_for("admin"))
        return f(*a, **k)
    return wrap


NAME_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ' .’-]{1,59}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^(?:\+44|0)\d{9,10}$")
TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})\s*$")
FMT = "%Y-%m-%dT%H:%M"


def render_home(form=None):
    n = now()
    return render_template("index.html", form=form or {},
        services=db().execute("select * from services order by id").fetchall(),
        hours=db().execute("select * from hours order by id").fetchall(),
        min_dt=n.strftime(FMT), max_dt=(n + timedelta(days=90)).strftime(FMT),
        slot_seconds=SLOT_MINUTES * 60)


@app.route("/")
def index():
    return render_home()


def validate_booking(f):
    errors = []
    name = " ".join(f.get("name", "").split())
    phone = re.sub(r"[\s()-]", "", f.get("phone", ""))
    email = f.get("email", "").strip().lower()
    sid = f.get("service", type=int)

    if not NAME_RE.match(name):
        errors.append("Enter your name (2–60 letters; spaces, hyphens and apostrophes are fine).")
    if not PHONE_RE.match(phone):
        errors.append("Enter a valid UK phone number, e.g. 07123 456789 or +44 7123 456789.")
    if len(email) > 120 or not EMAIL_RE.match(email):
        errors.append("Enter a valid email address, e.g. name@example.com.")
    svc = db().execute("select * from services where id=?", (sid,)).fetchone()
    if not svc:
        errors.append("Choose a service from the list.")

    when = None
    try:
        when = datetime.strptime(f.get("when", ""), FMT)
    except ValueError:
        errors.append("Choose a valid date and time.")
    if when:
        n = now()
        day = when.strftime("%A")
        row = db().execute("select times from hours where day=?", (day,)).fetchone()
        minutes = svc["minutes"] if svc else DEFAULT_MINUTES
        end = when + timedelta(minutes=minutes)
        if when <= n:
            errors.append("Please choose a time in the future.")
        elif when > n + timedelta(days=90):
            errors.append("Bookings can be made up to 90 days ahead.")
        elif when.minute % SLOT_MINUTES:
            errors.append(f"Appointments start on the quarter hour, e.g. {when.strftime('%H')}:00 or {when.strftime('%H')}:30.")
        elif row and row["times"].strip().lower() == "closed":
            errors.append(f"We're closed on {day}s. Please pick another day.")
        elif row and (m := TIME_RE.match(row["times"])):
            opens, closes = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
            start_m = when.hour * 60 + when.minute
            if not opens <= start_m < closes:
                errors.append(f"On {day}s we're open {row['times']}.")
            elif end.date() != when.date() or end.hour * 60 + end.minute > closes:
                errors.append(f"That appointment would finish after closing time ({row['times']}). Please pick an earlier slot.")
        if not errors:
            # Overlap check: the new appointment must not run into any existing booking.
            day_start = when.replace(hour=0, minute=0).strftime(FMT)
            day_end = when.replace(hour=23, minute=59).strftime(FMT)
            for b in db().execute(
                    "select b.when_at, coalesce(s.minutes, ?) as mins from bookings b "
                    "left join services s on s.id=b.service_id "
                    "where b.status!='cancelled' and b.when_at between ? and ?",
                    (DEFAULT_MINUTES, day_start, day_end)):
                b_start = datetime.strptime(b["when_at"], FMT)
                if when < b_start + timedelta(minutes=b["mins"]) and b_start < end:
                    errors.append("Sorry, that time overlaps another booking. Please choose another.")
                    break
    return errors, (name, phone, email, sid, when.strftime(FMT) if when else "")


def notify(kind, b):
    """Email a customer about their booking. kind: 'received' or 'confirmed'."""
    when = datetime.strptime(b["when_at"], FMT).strftime("%A %d %B %Y at %H:%M")
    subject, line = {
        "received": ("We've received your booking request",
                     "Thanks for booking with Harbour & Co. We've got your request and will confirm it shortly."),
        "confirmed": ("Your booking is confirmed",
                      "Good news - your appointment is confirmed. We look forward to seeing you."),
    }[kind]
    price = f" (£{b['price']:.2f})" if b["price"] is not None else ""
    body = (f"Hi {b['name']},\n\n{line}\n\n"
            f"Service: {b['sname'] or 'Appointment'}{price}\nWhen: {when}\n\n"
            f"Need to change or cancel? Call us on {SHOP['phone']}.\n\nHarbour & Co. Barbers\n")
    send_email(b["email"], f"{subject} - Harbour & Co.", body)


@app.post("/book")
def book():
    if request.form.get("website"):  # honeypot: real visitors never fill this in
        return redirect(url_for("index"))
    d = db()
    d.execute("begin immediate")      # lock so two people can't grab the same slot at once
    try:
        errors, (name, phone, email, sid, when) = validate_booking(request.form)
        if not errors:
            d.execute("insert into bookings(name,phone,email,service_id,when_at) values(?,?,?,?,?)",
                      (name, phone, email, sid, when))
            d.commit()
        else:
            d.rollback()
    except Exception:
        d.rollback()
        raise
    if errors:
        for e in errors:
            flash(e, "error")
        return render_home(request.form), 400
    svc = d.execute("select name, price from services where id=?", (sid,)).fetchone()
    notify("received", {"name": name, "email": email, "sname": svc["name"],
                        "price": svc["price"], "when_at": when})
    flash(f"Thanks {name}! A confirmation email is on its way to {email}.", "ok")
    return redirect(url_for("index"))


# ---- login, with a simple brute-force limit (5 failures per 15 minutes per IP) ----
MAX_FAILS, WINDOW = 5, 15 * 60


def too_many_attempts(ip):
    d = db()
    d.execute("delete from login_attempts where at < ?", (time.time() - WINDOW,))
    n = d.execute("select count(*) from login_attempts where ip=?", (ip,)).fetchone()[0]
    d.commit()
    return n >= MAX_FAILS


@app.route("/admin/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = request.remote_addr or "?"
        if too_many_attempts(ip):
            flash("Too many failed attempts. Please wait 15 minutes and try again.", "error")
            return render_template("login.html"), 429
        u = db().execute("select * from users where username=?", (request.form.get("username", ""),)).fetchone()
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear()
            session.permanent = True
            session["admin"] = True
            session["role"] = u["role"] or "admin"
            return redirect(url_for("admin"))
        db().execute("insert into login_attempts(ip, at) values(?,?)", (ip, time.time()))
        db().commit()
        flash("Incorrect username or password.", "error")
    return render_template("login.html")


@app.post("/admin/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/admin")
@admin_required
def admin():
    return render_template("admin.html",
        bookings=db().execute("select b.*, s.name as sname from bookings b left join services s on s.id=b.service_id order by when_at").fetchall(),
        services=db().execute("select * from services order by id").fetchall(),
        hours=db().execute("select * from hours order by id").fetchall())


@app.post("/admin/service/<sid>")
@writer_required
def service(sid):
    f = request.form
    if f.get("action") == "delete":
        db().execute("delete from services where id=?", (sid,))
    else:
        try:
            vals = (f["name"].strip(), f["description"].strip(), float(f["price"]), int(f["minutes"]))
            if not vals[0] or vals[2] < 0 or not 5 <= vals[3] <= 240:
                raise ValueError
        except (KeyError, ValueError):
            flash("Give the service a name, a price of 0 or more, and 5–240 minutes.", "error")
            return redirect(url_for("admin") + "#services")
        if sid == "new":
            db().execute("insert into services(name,description,price,minutes) values(?,?,?,?)", vals)
        else:
            db().execute("update services set name=?,description=?,price=?,minutes=? where id=?", vals + (sid,))
    db().commit()
    flash("Services updated.", "ok")
    return redirect(url_for("admin") + "#services")


@app.post("/admin/hours")
@writer_required
def hours():
    rows = db().execute("select id, day from hours").fetchall()
    new = {h["id"]: request.form.get(f"h{h['id']}", "").strip() for h in rows}
    for h in rows:
        t = new[h["id"]]
        m = TIME_RE.match(t)
        if t.lower() != "closed" and not (m and int(m[1]) * 60 + int(m[2]) < int(m[3]) * 60 + int(m[4])):
            flash(f"{h['day']}: write the hours like 9:00 – 17:30, or Closed.", "error")
            return redirect(url_for("admin") + "#hours")
    for h in rows:
        db().execute("update hours set times=? where id=?", (new[h["id"]], h["id"]))
    db().commit()
    flash("Opening hours updated.", "ok")
    return redirect(url_for("admin") + "#hours")


@app.post("/admin/booking/<int:bid>")
@writer_required
def booking(bid):
    a = request.form.get("action")
    b = db().execute("select b.*, s.name as sname, s.price from bookings b "
                     "left join services s on s.id=b.service_id where b.id=?", (bid,)).fetchone()
    if b and a == "delete":
        db().execute("delete from bookings where id=?", (bid,))
    elif b and a in ("confirmed", "cancelled"):
        db().execute("update bookings set status=? where id=?", (a, bid))
        if a == "confirmed" and b["status"] != "confirmed" and b["email"]:
            notify("confirmed", b)
            flash(f"Booking confirmed and an email was sent to {b['email']}.", "ok")
    db().commit()
    return redirect(url_for("admin"))


init_db()
if __name__ == "__main__":
    app.config["SESSION_COOKIE_SECURE"] = False       # local http://127.0.0.1 has no HTTPS
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
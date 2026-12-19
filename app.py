import os, re, sqlite3, secrets
from datetime import datetime, timedelta
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for,
                   session, flash, g, abort)
from mailer import send_email
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-only-change-me")
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  MAX_CONTENT_LENGTH=16 * 1024)
DB = os.path.join(app.instance_path, "shop.db")

SCHEMA = """
create table if not exists users(id integer primary key, username text unique, password_hash text);
create table if not exists services(id integer primary key, name text, description text, price real, minutes integer);
create table if not exists hours(id integer primary key, day text, times text);
create table if not exists bookings(id integer primary key, name text, phone text, email text, service_id integer,
  when_at text, status text default 'pending', created text default current_timestamp);
"""

def init_db():
    os.makedirs(app.instance_path, exist_ok=True)
    c = sqlite3.connect(DB)
    c.executescript(SCHEMA)
    if "email" not in [r[1] for r in c.execute("pragma table_info(bookings)")]:
        c.execute("alter table bookings add column email text")
    if not c.execute("select 1 from users").fetchone():
        pw = os.environ.get("ADMIN_PASSWORD", "admin")
        c.execute("insert into users(username,password_hash) values('admin',?)", (generate_password_hash(pw),))
        c.executemany("insert into services(name,description,price,minutes) values(?,?,?,?)", [
            ("Classic haircut", "Scissor or clipper cut, finished with a style", 18, 30),
            ("Skin fade", "Sharp fade blended to your length", 20, 40),
            ("Hot towel shave", "Straight razor shave with hot towels", 22, 30),
            ("Beard trim", "Shaped and tidied with a razor edge", 12, 20)])
        c.executemany("insert into hours(day,times) values(?,?)", [
            ("Monday", "Closed"), ("Tuesday", "9:00 – 17:30"), ("Wednesday", "9:00 – 17:30"),
            ("Thursday", "9:00 – 19:00"), ("Friday", "9:00 – 19:00"),
            ("Saturday", "8:30 – 16:00"), ("Sunday", "Closed")])
    c.commit(); c.close()

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
    return g.db

@app.teardown_appcontext
def close_db(_):
    d = g.pop("db", None)
    if d: d.close()

@app.before_request
def csrf_check():
    session.setdefault("csrf", secrets.token_hex(16))
    if request.method == "POST" and request.form.get("csrf") != session["csrf"]:
        abort(400)

@app.context_processor
def inject():
    return {"csrf": session.get("csrf", ""), "shop": "Harbour & Co."}

def admin_required(f):
    @wraps(f)
    def wrap(*a, **k):
        if not session.get("admin"):
            return redirect(url_for("login"))
        return f(*a, **k)
    return wrap

NAME_RE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ' .’-]{1,59}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
PHONE_RE = re.compile(r"^(?:\+44|0)\d{9,10}$")
TIME_RE = re.compile(r"(\d{1,2}):(\d{2})\s*[–-]\s*(\d{1,2}):(\d{2})")
FMT = "%Y-%m-%dT%H:%M"

def render_home(form=None):
    now = datetime.now()
    return render_template("index.html", form=form or {},
        services=db().execute("select * from services order by id").fetchall(),
        hours=db().execute("select * from hours order by id").fetchall(),
        min_dt=now.strftime(FMT), max_dt=(now + timedelta(days=90)).strftime(FMT))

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
    if not db().execute("select 1 from services where id=?", (sid,)).fetchone():
        errors.append("Choose a service from the list.")

    when = None
    try:
        when = datetime.strptime(f.get("when", ""), FMT)
    except ValueError:
        errors.append("Choose a valid date and time.")
    if when:
        now = datetime.now()
        day = when.strftime("%A")
        row = db().execute("select times from hours where day=?", (day,)).fetchone()
        if when <= now:
            errors.append("Please choose a time in the future.")
        elif when > now + timedelta(days=90):
            errors.append("Bookings can be made up to 90 days ahead.")
        elif row and row["times"].strip().lower() == "closed":
            errors.append(f"We're closed on {day}s. Please pick another day.")
        elif row and (m := TIME_RE.search(row["times"])):
            opens, closes = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
            if not opens <= when.hour * 60 + when.minute < closes:
                errors.append(f"On {day}s we're open {row['times']}.")
    if not errors and db().execute(
            "select 1 from bookings where when_at=? and status!='cancelled'",
            (when.strftime(FMT),)).fetchone():
        errors.append("Sorry, that time is already booked. Please choose another.")
    return errors, (name, phone, email, sid, when.strftime(FMT) if when else "")

SHOP_PHONE = os.environ.get("SHOP_PHONE", "01234 567890")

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
            f"Need to change or cancel? Call us on {SHOP_PHONE}.\n\nHarbour & Co. Barbers\n")
    send_email(b["email"], f"{subject} - Harbour & Co.", body)

@app.post("/book")
def book():
    if request.form.get("website"):  # honeypot: real visitors never fill this in
        return redirect(url_for("index"))
    errors, (name, phone, email, sid, when) = validate_booking(request.form)
    if errors:
        for e in errors:
            flash(e, "error")
        return render_home(request.form), 400
    db().execute("insert into bookings(name,phone,email,service_id,when_at) values(?,?,?,?,?)",
                 (name, phone, email, sid, when))
    db().commit()
    svc = db().execute("select name, price from services where id=?", (sid,)).fetchone()
    notify("received", {"name": name, "email": email, "sname": svc["name"],
                        "price": svc["price"], "when_at": when})
    flash(f"Thanks {name}! A confirmation email is on its way to {email}.", "ok")
    return redirect(url_for("index"))

@app.route("/admin/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = db().execute("select * from users where username=?", (request.form.get("username", ""),)).fetchone()
        if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
            session.clear(); session["admin"] = True
            return redirect(url_for("admin"))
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
@admin_required
def service(sid):
    f = request.form
    if f.get("action") == "delete":
        db().execute("delete from services where id=?", (sid,))
    else:
        try:
            vals = (f["name"].strip(), f["description"].strip(), float(f["price"]), int(f["minutes"]))
        except (KeyError, ValueError):
            flash("Check the price and minutes are numbers.", "error")
            return redirect(url_for("admin") + "#services")
        if sid == "new":
            db().execute("insert into services(name,description,price,minutes) values(?,?,?,?)", vals)
        else:
            db().execute("update services set name=?,description=?,price=?,minutes=? where id=?", vals + (sid,))
    db().commit()
    flash("Services updated.", "ok")
    return redirect(url_for("admin") + "#services")

@app.post("/admin/hours")
@admin_required
def hours():
    for h in db().execute("select id from hours").fetchall():
        db().execute("update hours set times=? where id=?", (request.form.get(f"h{h['id']}", "").strip(), h["id"]))
    db().commit()
    flash("Opening hours updated.", "ok")
    return redirect(url_for("admin") + "#hours")

@app.post("/admin/booking/<int:bid>")
@admin_required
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
    app.run(debug=True)
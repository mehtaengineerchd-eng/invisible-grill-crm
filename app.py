import csv
import io
import json
import os
import re
import sqlite3

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:
    psycopg = None
    dict_row = None
import webbrowser
from datetime import datetime, timedelta
from threading import Timer
from urllib.parse import quote

from flask import Flask, Response, flash, redirect, render_template, request, url_for, session

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(APP_DIR, "customers.db")
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
IS_POSTGRES = DATABASE_URL.startswith("postgres://") or DATABASE_URL.startswith("postgresql://")

app = Flask(__name__)
app.secret_key = os.environ.get("APP_SECRET", "change-this-secret-before-deployment")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "123456")

STATUSES = ["New Lead", "Contacted", "Quotation Pending", "Quotation Sent", "Site Visit", "Follow-up", "Negotiation", "Order Confirmed", "Closed", "Lost"]


class PgConnection:
    def __init__(self, url):
        if psycopg is None:
            raise RuntimeError("psycopg is required for PostgreSQL")
        self.con = psycopg.connect(url, row_factory=dict_row)

    @staticmethod
    def _sql(sql):
        return sql.replace("?", "%s")

    def execute(self, sql, params=()):
        return self.con.execute(self._sql(sql), params)

    def commit(self):
        self.con.commit()

    def close(self):
        self.con.close()


def db():
    if IS_POSTGRES:
        return PgConnection(DATABASE_URL)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    return con


def add_column_if_missing(con, table, column, definition):
    if IS_POSTGRES:
        con.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
        return
    cols = {r["name"] for r in con.execute(f"PRAGMA table_info({table})").fetchall()}
    if column not in cols:
        con.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_db():
    con = db()
    if IS_POSTGRES:
        statements = [
            """CREATE TABLE IF NOT EXISTS customers (
                id BIGSERIAL PRIMARY KEY, name TEXT NOT NULL, phone TEXT, platform TEXT,
                status TEXT DEFAULT 'New Lead', requirement TEXT, location TEXT, budget TEXT,
                last_contact TEXT, next_followup TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT
            )""",
            """CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)""",
            """CREATE TABLE IF NOT EXISTS timeline (
                id BIGSERIAL PRIMARY KEY, customer_id BIGINT NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL, title TEXT NOT NULL, details TEXT, created_at TEXT NOT NULL
            )""",
            "CREATE INDEX IF NOT EXISTS idx_customers_followup ON customers(next_followup)",
            "CREATE INDEX IF NOT EXISTS idx_timeline_customer ON timeline(customer_id)"
        ]
        for stmt in statements:
            con.execute(stmt)
    else:
        con.con.executescript(
            """
            CREATE TABLE IF NOT EXISTS customers (
                id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, phone TEXT, platform TEXT,
                status TEXT DEFAULT 'New Lead', requirement TEXT, location TEXT, budget TEXT,
                last_contact TEXT, next_followup TEXT, notes TEXT, created_at TEXT NOT NULL, updated_at TEXT
            );
            CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS timeline (
                id INTEGER PRIMARY KEY AUTOINCREMENT, customer_id INTEGER NOT NULL, event_type TEXT NOT NULL,
                title TEXT NOT NULL, details TEXT, created_at TEXT NOT NULL,
                FOREIGN KEY(customer_id) REFERENCES customers(id)
            );
            """
        )
    for col, definition in [("location", "TEXT"), ("budget", "TEXT"), ("updated_at", "TEXT")]:
        add_column_if_missing(con, "customers", col, definition)
    defaults = {
        "business_name": "Parvesh Kumar Invisible Grill",
        "reminder_number_1": "9465702447",
        "reminder_number_2": "7508523367",
        "daily_summary_time": "09:00"
    }
    for key, value in defaults.items():
        if IS_POSTGRES:
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO NOTHING", (key, value))
        else:
            con.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (key, value))
    con.commit()
    con.close()


def get_settings():
    con = db()
    rows = con.execute("SELECT key,value FROM settings").fetchall()
    con.close()
    return {r["key"]: r["value"] for r in rows}


@app.before_request
def require_login():
    allowed = {"login", "health", "static"}
    if request.endpoint not in allowed and not session.get("logged_in"):
        return redirect(url_for("login", next=request.path))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        if request.form.get("password", "") == ADMIN_PASSWORD:
            session["logged_in"] = True
            return redirect(request.args.get("next") or url_for("index"))
        flash("Password galat hai.")
    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/health")
def health():
    return {"status": "ok"}


def parse_followup(text):
    low = text.lower()
    today = datetime.now().date()
    weekdays = {"monday": 0, "somvar": 0, "tuesday": 1, "mangalvar": 1, "wednesday": 2, "budhvar": 2,
                "thursday": 3, "guruvar": 3, "friday": 4, "shukravar": 4, "saturday": 5, "shanivar": 5,
                "sunday": 6, "ravivar": 6}
    if "tomorrow" in low or "kal" in low:
        return (today + timedelta(days=1)).isoformat()
    m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?\b", low)
    if m:
        day, month = int(m.group(1)), int(m.group(2))
        year = int(m.group(3)) if m.group(3) else today.year
        if year < 100:
            year += 2000
        try:
            return datetime(year, month, day).date().isoformat()
        except ValueError:
            pass
    for name, wd in weekdays.items():
        if name in low:
            delta = (wd - today.weekday()) % 7
            if delta == 0:
                delta = 7
            return (today + timedelta(days=delta)).isoformat()
    return ""


def parse_call_note(text):
    low = text.lower()
    result = {"name": "", "location": "", "budget": "", "requirement": "", "status": "Follow-up", "next_followup": parse_followup(text)}
    name = re.search(r"(?:customer(?: ka)? naam|name)\s+(?:is|hai|:)??\s*([A-Za-z][A-Za-z ]{1,35}?)(?=\s+(?:hai|address|location|budget|requirement|balcony|site|quotation)|[,.]|$)", text, re.I)
    if name:
        result["name"] = name.group(1).strip().title()
    loc = re.search(r"(?:address|location|city)\s+(?:is|hai|:)??\s*([A-Za-z][A-Za-z ]{1,45}?)(?=\s+(?:hai|budget|requirement|balcony|site|quotation)|[,.]|$)", text, re.I)
    if loc:
        result["location"] = loc.group(1).strip().title()
    budget = re.search(r"(?:budget|amount)\s*(?:is|hai|:)??\s*(?:rs\.?|₹)?\s*([\d,]+(?:\s*(?:thousand|hazar|lakh))?)", low, re.I)
    if budget:
        result["budget"] = "₹" + budget.group(1).strip().rstrip(",.")
    size = re.search(r"\b(\d+(?:\.\d+)?)\s*[xX×]\s*(\d+(?:\.\d+)?)\s*(?:ft|feet|foot)?\b", text)
    req_words = []
    if size:
        req_words.append(f"{size.group(1)} x {size.group(2)} ft")
    for word in ["balcony", "window", "staircase", "terrace", "invisible grill", "mosquito net"]:
        if word in low:
            req_words.append(word.title())
    result["requirement"] = " - ".join(dict.fromkeys(req_words))
    if "site visit" in low or "measurement" in low:
        result["status"] = "Site Visit"
    elif "quotation sent" in low or "quotation bhej" in low:
        result["status"] = "Quotation Sent"
    elif "quotation" in low:
        result["status"] = "Quotation Pending"
    elif "confirm" in low or "order" in low:
        result["status"] = "Order Confirmed"
    elif "not interested" in low:
        result["status"] = "Lost"
    return result


def clean_chat_line(line):
    line = line.strip()
    # WhatsApp exports often start with date/time and sender.
    line = re.sub(r"^\[?\d{1,2}[/-]\d{1,2}[/-]\d{2,4},?\s+\d{1,2}:\d{2}(?:\s*[ap]m)?\]?\s*[-–]?\s*", "", line, flags=re.I)
    line = re.sub(r"^(customer|client|lead|buyer|me|you|आप|ग्राहक)\s*:\s*", "", line, flags=re.I)
    return line.strip()


def extract_customer_messages(chat_text):
    raw_lines = [x.strip() for x in chat_text.replace("\r", "").split("\n") if x.strip()]
    messages = []
    for line in raw_lines:
        cleaned = clean_chat_line(line)
        # Ignore obvious outgoing lines where exported sender is business/self.
        if re.match(r"^(m-grill|mehta engineers|parvesh|admin|sales team)\s*:", cleaned, re.I):
            continue
        # Remove an arbitrary sender prefix from exports: "Rahul: text".
        if ": " in cleaned and len(cleaned.split(": ", 1)[0]) <= 40:
            sender, body = cleaned.split(": ", 1)
            if body.strip():
                cleaned = body.strip()
        if cleaned:
            messages.append(cleaned)
    return messages


def analyse_whatsapp_chat(chat_text):
    messages = extract_customer_messages(chat_text)
    combined = " ".join(messages)
    parsed = parse_call_note(combined)
    low = combined.lower()

    # Better location extraction for natural chat such as "location Mohali".
    if not parsed["location"]:
        loc = re.search(r"(?:location|address|site|city|jagah)\s*(?:is|hai|:|-)?\s*([A-Za-z][A-Za-z ]{2,40}?)(?=\s+(?:hai|mein|me|budget|size|balcony|window|rate|price)|[,.]|$)", combined, re.I)
        if loc:
            parsed["location"] = loc.group(1).strip().title()

    intent = "general"
    if any(x in low for x in ["price", "rate", "cost", "quotation", "kitna", "charges"]):
        intent = "price"
        parsed["status"] = "Quotation Pending"
    elif any(x in low for x in ["visit", "measurement", "site dekh", "kab aa"]):
        intent = "visit"
        parsed["status"] = "Site Visit"
    elif any(x in low for x in ["interested", "confirm", "final", "book", "order"]):
        intent = "interested"
        parsed["status"] = "Negotiation"
    elif any(x in low for x in ["not interested", "cancel", "nahi chahiye"]):
        intent = "decline"
        parsed["status"] = "Lost"
    elif any(x in low for x in ["photo", "image", "design"]):
        intent = "photo"

    latest = messages[-1] if messages else combined.strip()
    name = parsed["name"]
    location = parsed["location"]
    requirement = parsed["requirement"] or "Invisible Grill"
    suggestions = []

    if intent == "price":
        if parsed["requirement"] and location:
            suggestions = [
                f"Thank you Sir/Ma'am. Aapki {requirement} requirement {location} ke liye note kar li hai. Accurate quotation ke liye balcony/window ki photos aur total measurements share kar dijiye.",
                f"Namaste. Rate size, wire spacing aur site condition par depend karta hai. Kripya clear photos, location aur approximate width × height bhej dein; hum best quotation share karenge.",
                "Thank you for your enquiry. Aap convenient time batayein, hum measurement/site visit arrange karke exact rate confirm kar denge."
            ]
        else:
            suggestions = [
                "Thank you for contacting M-Grill. Exact quotation ke liye apni location, balcony/window size aur clear photos share kar dijiye.",
                "Namaste Sir/Ma'am. Invisible Grill ka rate measurement aur site condition ke hisaab se hota hai. Kripya width × height aur location bhej dein.",
                "Aap apni site ki photos aur approximate measurements WhatsApp par share kar dein; hum aapko suitable specification aur best price suggest karenge."
            ]
    elif intent == "visit":
        suggestions = [
            "Ji bilkul. Site visit/measurement ke liye apna complete address aur convenient date-time share kar dijiye.",
            "Thank you. Hamari team measurement ke liye visit kar sakti hai. Kripya location pin aur preferred timing bhej dein.",
            "Site visit arrange kar dete hain. Contact person ka naam, address aur available time confirm kar dijiye."
        ]
    elif intent == "interested":
        suggestions = [
            "Thank you Sir/Ma'am. Aapki requirement priority par note kar li hai. Installation proceed karne ke liye final measurement aur schedule confirm kar lete hain.",
            "Bahut dhanyavaad. Kripya site address aur suitable installation date share kar dein; hum next process coordinate karenge.",
            "Order confirmation ke liye thanks. Main quotation/specification ek baar confirm karke installation plan share karta hoon."
        ]
    elif intent == "decline":
        suggestions = [
            "Thank you for the update. Future mein Invisible Grill ya Mosquito Net ki requirement ho to humein zaroor contact karein.",
            "No problem Sir/Ma'am, update share karne ke liye dhanyavaad. Hum aapki enquiry close kar rahe hain.",
            "Thank you. Aage kisi bhi safety grill requirement mein hum aapki assistance ke liye available hain."
        ]
    else:
        suggestions = [
            "Thank you for your message. Kripya apni exact requirement, location, approximate size aur site photos share kar dijiye, hum aapko proper solution suggest karenge.",
            "Namaste Sir/Ma'am. Aapki enquiry receive ho gayi hai. Thodi aur details share kar dein, taaki hum accurate quotation aur next action bata saken.",
            "Thank you for contacting M-Grill. Kya aap balcony/window ki clear photos aur location share kar sakte hain?"
        ]

    return {
        "messages": messages,
        "latest": latest,
        "parsed": parsed,
        "intent": intent,
        "suggestions": suggestions,
    }


@app.route("/")
def index():
    con = db()
    q = request.args.get("q", "").strip()
    status = request.args.get("status", "").strip()
    sql = "SELECT * FROM customers WHERE 1=1"
    params = []
    if q:
        sql += " AND (name LIKE ? OR phone LIKE ? OR requirement LIKE ? OR notes LIKE ? OR location LIKE ?)"
        like = f"%{q}%"
        params += [like] * 5
    if status:
        sql += " AND status=?"
        params.append(status)
    sql += " ORDER BY CASE WHEN next_followup IS NULL OR next_followup='' THEN 1 ELSE 0 END, next_followup, id DESC"
    customers = con.execute(sql, params).fetchall()
    today = datetime.now().date().isoformat()
    due = con.execute("SELECT COUNT(*) c FROM customers WHERE next_followup!='' AND date(next_followup)<=date(?) AND status NOT IN ('Closed','Lost')", (today,)).fetchone()["c"]
    total = con.execute("SELECT COUNT(*) c FROM customers").fetchone()["c"]
    hot = con.execute("SELECT COUNT(*) c FROM customers WHERE status IN ('Quotation Sent','Site Visit','Negotiation')").fetchone()["c"]
    con.close()
    return render_template("index.html", customers=customers, due=due, total=total, hot=hot, q=q, selected_status=status, today=today, statuses=STATUSES)


@app.route("/customer/new", methods=["GET", "POST"])
def new_customer():
    if request.method == "POST":
        now = datetime.now().isoformat(timespec="seconds")
        con = db()
        insert_sql = """INSERT INTO customers(name,phone,platform,status,requirement,location,budget,last_contact,next_followup,notes,created_at,updated_at)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?)"""
        values = (request.form["name"].strip(), request.form.get("phone", "").strip(), request.form.get("platform", "WhatsApp"),
                  request.form.get("status", "New Lead"), request.form.get("requirement", "").strip(), request.form.get("location", "").strip(),
                  request.form.get("budget", "").strip(), request.form.get("last_contact", ""), request.form.get("next_followup", ""),
                  request.form.get("notes", "").strip(), now, now)
        if IS_POSTGRES:
            cid = con.execute(insert_sql + " RETURNING id", values).fetchone()["id"]
        else:
            cid = con.execute(insert_sql, values).lastrowid
        con.execute("INSERT INTO timeline(customer_id,event_type,title,details,created_at) VALUES(?,?,?,?,?)", (cid, "lead", "Lead created", "Customer added to CRM", now))
        con.commit(); con.close()
        return redirect(url_for("customer", cid=cid))
    return render_template("customer_form.html", customer=None, statuses=STATUSES)


@app.route("/customer/<int:cid>")
def customer(cid):
    con = db()
    c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    events = con.execute("SELECT * FROM timeline WHERE customer_id=? ORDER BY id DESC", (cid,)).fetchall()
    con.close()
    if not c:
        return redirect(url_for("index"))
    return render_template("customer.html", customer=c, events=events, statuses=STATUSES)


@app.route("/customer/<int:cid>/edit", methods=["GET", "POST"])
def edit_customer(cid):
    con = db(); c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if request.method == "POST":
        con.execute("""UPDATE customers SET name=?,phone=?,platform=?,status=?,requirement=?,location=?,budget=?,last_contact=?,next_followup=?,notes=?,updated_at=? WHERE id=?""",
                    (request.form["name"].strip(), request.form.get("phone", "").strip(), request.form.get("platform", "WhatsApp"), request.form.get("status", "New Lead"),
                     request.form.get("requirement", "").strip(), request.form.get("location", "").strip(), request.form.get("budget", "").strip(), request.form.get("last_contact", ""),
                     request.form.get("next_followup", ""), request.form.get("notes", "").strip(), datetime.now().isoformat(timespec="seconds"), cid))
        con.commit(); con.close(); return redirect(url_for("customer", cid=cid))
    con.close(); return render_template("customer_form.html", customer=c, statuses=STATUSES)


@app.route("/customer/<int:cid>/import-chat", methods=["POST"])
def import_chat(cid):
    chat_text = request.form.get("chat_text", "").strip()
    if not chat_text:
        flash("WhatsApp chat blank hai. Customer ka message paste karein.")
        return redirect(url_for("customer", cid=cid))

    analysis = analyse_whatsapp_chat(chat_text)
    parsed = analysis["parsed"]
    con = db()
    c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    if not c:
        con.close()
        return redirect(url_for("index"))

    name = parsed["name"] or c["name"]
    location = parsed["location"] or c["location"]
    budget = parsed["budget"] or c["budget"]
    requirement = parsed["requirement"] or c["requirement"]
    status = parsed["status"] or c["status"]
    next_followup = parsed["next_followup"] or c["next_followup"]
    now = datetime.now().isoformat(timespec="seconds")

    con.execute(
        "UPDATE customers SET name=?,location=?,budget=?,requirement=?,status=?,next_followup=?,last_contact=?,updated_at=? WHERE id=?",
        (name, location, budget, requirement, status, next_followup, datetime.now().date().isoformat(), now, cid),
    )
    con.execute(
        "INSERT INTO timeline(customer_id,event_type,title,details,created_at) VALUES(?,?,?,?,?)",
        (cid, "whatsapp", "WhatsApp chat imported", chat_text, now),
    )
    con.commit()
    con.close()

    return render_template(
        "ai_result.html",
        customer={**dict(c), "name": name, "location": location, "budget": budget, "requirement": requirement, "status": status, "next_followup": next_followup},
        analysis=analysis,
    )


@app.route("/customer/<int:cid>/save-reply", methods=["POST"])
def save_reply(cid):
    reply = request.form.get("reply", "").strip()
    if reply:
        now = datetime.now().isoformat(timespec="seconds")
        con = db()
        con.execute(
            "INSERT INTO timeline(customer_id,event_type,title,details,created_at) VALUES(?,?,?,?,?)",
            (cid, "reply", "AI reply prepared", reply, now),
        )
        con.commit()
        con.close()
    return redirect(url_for("whatsapp", cid=cid, message=reply))


@app.route("/customer/<int:cid>/call-note", methods=["POST"])
def call_note(cid):
    transcript = request.form.get("transcript", "").strip()
    if not transcript:
        flash("Call note blank hai.")
        return redirect(url_for("customer", cid=cid))
    parsed = parse_call_note(transcript)
    con = db(); c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
    name = parsed["name"] or c["name"]
    location = parsed["location"] or c["location"]
    budget = parsed["budget"] or c["budget"]
    requirement = parsed["requirement"] or c["requirement"]
    status = request.form.get("status") or parsed["status"] or c["status"]
    next_followup = request.form.get("next_followup") or parsed["next_followup"] or c["next_followup"]
    now = datetime.now().isoformat(timespec="seconds")
    con.execute("UPDATE customers SET name=?,location=?,budget=?,requirement=?,status=?,next_followup=?,last_contact=?,updated_at=? WHERE id=?",
                (name, location, budget, requirement, status, next_followup, datetime.now().date().isoformat(), now, cid))
    con.execute("INSERT INTO timeline(customer_id,event_type,title,details,created_at) VALUES(?,?,?,?,?)",
                (cid, "call", "Call discussion", transcript, now))
    con.commit(); con.close()
    flash("Call note save ho gaya aur CRM fields update ho gayi.")
    return redirect(url_for("customer", cid=cid))


@app.route("/customer/<int:cid>/timeline", methods=["POST"])
def add_timeline(cid):
    details = request.form.get("details", "").strip()
    if details:
        now = datetime.now().isoformat(timespec="seconds")
        con = db()
        con.execute("INSERT INTO timeline(customer_id,event_type,title,details,created_at) VALUES(?,?,?,?,?)",
                    (cid, request.form.get("event_type", "note"), request.form.get("title", "Customer update"), details, now))
        con.execute("UPDATE customers SET last_contact=?,updated_at=? WHERE id=?", (datetime.now().date().isoformat(), now, cid))
        con.commit(); con.close()
    return redirect(url_for("customer", cid=cid))


@app.route("/customer/<int:cid>/whatsapp")
def whatsapp(cid):
    con = db(); c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone(); con.close()
    phone = "".join(ch for ch in (c["phone"] or "") if ch.isdigit())
    if len(phone) == 10:
        phone = "91" + phone
    message = request.args.get("message", "") or f"Namaste {c['name']}, aapki {c['requirement'] or 'enquiry'} ke regarding follow-up kar raha hoon. Kripya update share karein. Dhanyavaad."
    return redirect(f"https://wa.me/{phone}?text={quote(message)}")



@app.route("/followups")
def followups():
    con = db()
    today = datetime.now().date().isoformat()
    rows = con.execute("""SELECT * FROM customers WHERE next_followup!='' AND status NOT IN ('Closed','Lost')
                        ORDER BY date(next_followup), name""").fetchall()
    con.close()
    return render_template("followups.html", customers=rows, today=today, settings=get_settings())


@app.route("/settings", methods=["GET", "POST"])
def settings_page():
    if request.method == "POST":
        con = db()
        for key in ["business_name", "reminder_number_1", "reminder_number_2", "daily_summary_time"]:
            con.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (key, request.form.get(key, "").strip()))
        con.commit(); con.close()
        flash("Settings save ho gayi.")
        return redirect(url_for("settings_page"))
    return render_template("settings.html", settings=get_settings())


@app.route("/reminder-preview")
def reminder_preview():
    con = db()
    today = datetime.now().date().isoformat()
    rows = con.execute("SELECT * FROM customers WHERE next_followup!='' AND date(next_followup)<=date(?) AND status NOT IN ('Closed','Lost') ORDER BY next_followup", (today,)).fetchall()
    con.close()
    lines = ["🔔 Today's Follow-up List"]
    for i, c in enumerate(rows, 1):
        lines.append(f"{i}. {c['name']} | {c['phone'] or '-'} | {c['status']} | {c['next_followup']}")
    if not rows:
        lines.append("Aaj koi due follow-up nahi hai.")
    return Response("\n".join(lines), mimetype="text/plain; charset=utf-8")

@app.route("/export")
def export_csv():
    con = db(); rows = con.execute("SELECT * FROM customers ORDER BY id").fetchall(); con.close()
    output = io.StringIO(); writer = csv.writer(output)
    headers = list(rows[0].keys()) if rows else ["id", "name", "phone", "platform", "status", "requirement", "location", "budget", "next_followup"]
    writer.writerow(headers)
    for row in rows:
        writer.writerow([row[h] for h in headers])
    return Response("\ufeff" + output.getvalue(), mimetype="text/csv", headers={"Content-Disposition": "attachment; filename=crm_customers.csv"})


init_db()

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    if os.environ.get("OPEN_BROWSER", "0") == "1":
        Timer(1.5, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    app.run(host="0.0.0.0", port=port, debug=False)

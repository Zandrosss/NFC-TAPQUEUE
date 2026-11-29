import os
import re
import sqlite3
from datetime import datetime, UTC

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    from twilio.rest import Client
except ImportError:  # pragma: no cover - Twilio is optional for local testing
    Client = None


# --------------------------------------------------
# App configuration
# --------------------------------------------------
TWILIO_ACCOUNT_SID = os.environ["TWILIO_ACCOUNT_SID"]
TWILIO_AUTH_TOKEN = os.environ["TWILIO_AUTH_TOKEN"]
TWILIO_PHONE_NUMBER = os.environ["TWILIO_PHONE_NUMBER"]

app = Flask(__name__)
app.config["DATABASE"] = os.path.join(os.path.dirname(__file__), "queue.db")
app.secret_key = os.environ["SECRET_KEY"]


# --------------------------------------------------
# Database helpers
# --------------------------------------------------
def get_db():
    """Create a database connection with row access enabled."""
    conn = sqlite3.connect(app.config["DATABASE"])
    conn.row_factory = sqlite3.Row
    return conn


def add_column_if_missing(conn, table_name, column_name, definition):
    """Safely add a column to older databases without losing data."""
    columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table_name})")}
    if column_name not in columns:
        conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}")


def slugify(value):
    """Create a simple URL-safe slug from a business name."""
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "business"


def init_db():
    """Create the tables required for businesses, users, subscriptions, NFC links, staff, and queues."""
    conn = get_db()

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS businesses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            owner_email TEXT,
            created_at TIMESTAMP,
            subscription_status TEXT DEFAULT 'trial',
            stripe_customer_id TEXT,
            plan TEXT DEFAULT 'starter'
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            role TEXT DEFAULT 'owner',
            created_at TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS subscriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            stripe_customer_id TEXT,
            plan TEXT DEFAULT 'starter',
            status TEXT DEFAULT 'active',
            renewal_date TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS nfc_tags (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            created_at TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS employees (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            created_at TIMESTAMP
        )
        """
    )

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS queue (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_id INTEGER,
            name TEXT,
            phone TEXT,
            joined_at TIMESTAMP,
            status TEXT DEFAULT 'waiting',
            called_at TIMESTAMP,
            completed_at TIMESTAMP
        )
        """
    )

    # Migration support for older databases that were created before the SaaS tables and columns.
    add_column_if_missing(conn, "businesses", "owner_email", "TEXT")
    add_column_if_missing(conn, "businesses", "subscription_status", "TEXT DEFAULT 'trial'")
    add_column_if_missing(conn, "businesses", "stripe_customer_id", "TEXT")
    add_column_if_missing(conn, "businesses", "plan", "TEXT DEFAULT 'starter'")
    add_column_if_missing(conn, "queue", "business_id", "INTEGER")
    add_column_if_missing(conn, "queue", "status", "TEXT DEFAULT 'waiting'")
    add_column_if_missing(conn, "queue", "called_at", "TIMESTAMP")
    add_column_if_missing(conn, "queue", "completed_at", "TIMESTAMP")

    business = conn.execute(
        "SELECT id FROM businesses WHERE slug = ?",
        (DEFAULT_BUSINESS_SLUG,),
    ).fetchone()

    if business is None:
        cursor = conn.execute(
            "INSERT INTO businesses (name, slug, owner_email, created_at, subscription_status, plan) VALUES (?, ?, ?, ?, ?, ?)",
            (
                "Demo Business",
                DEFAULT_BUSINESS_SLUG,
                "manager@demo-business.com",
                datetime.now(UTC).isoformat(),
                "active",
                "starter",
            ),
        )
        business_id = cursor.lastrowid
    else:
        business_id = business["id"]

    conn.execute(
        "UPDATE queue SET business_id = ? WHERE business_id IS NULL",
        (business_id,),
    )
    conn.execute(
        "UPDATE queue SET status = 'waiting' WHERE status IS NULL OR status = ''",
    )

    nfc = conn.execute("SELECT id FROM nfc_tags WHERE business_id = ?", (business_id,)).fetchone()
    if nfc is None:
        conn.execute(
            "INSERT INTO nfc_tags (business_id, slug, created_at) VALUES (?, ?, ?)",
            (business_id, DEFAULT_BUSINESS_SLUG, datetime.now(UTC).isoformat()),
        )


    DEMO_PASSWORD = os.environ.get("DEMO_PASSWORD")

owner = conn.execute(
    "SELECT id FROM users WHERE email = ?",
    ("manager@demo-business.com",)
).fetchone()

if owner is None and DEMO_PASSWORD:
    conn.execute(
        """
        INSERT INTO users (business_id, email, password_hash, role, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (
            business_id,
            "manager@demo-business.com",
            generate_password_hash(DEMO_PASSWORD),
            "owner",
            datetime.now(UTC).isoformat(),
        ),
    )

    subscription = conn.execute("SELECT id FROM subscriptions WHERE business_id = ?", (business_id,)).fetchone()
    if subscription is None:
        conn.execute(
            """
            INSERT INTO subscriptions (business_id, stripe_customer_id, plan, status, renewal_date)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                business_id,
                "cus_demo_123",
                "starter",
                "active",
                (datetime.now(UTC).replace(months=1) if False else None),
            ),
        )

    employee = conn.execute("SELECT id FROM employees WHERE email = ?", ("manager@demo-business.com",)).fetchone()
    if employee is None and DEMO_PASSWORD:
        conn.execute(
            """
            INSERT INTO employees (business_id, email, password_hash, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (
                business_id,
                "manager@demo-business.com",
                generate_password_hash(DEMO_PASSWORD),
                datetime.now(UTC).isoformat(),
            ),
        )

    conn.commit()
    conn.close()


# --------------------------------------------------
# Queue helpers
# --------------------------------------------------
def get_business_by_slug(slug):
    """Return a business row by its public slug."""
    conn = get_db()
    business = conn.execute("SELECT * FROM businesses WHERE slug = ?", (slug,)).fetchone()
    conn.close()
    return business


def get_default_business_id():
    """Fetch the default business id used by the public join form."""
    conn = get_db()
    business = conn.execute(
        "SELECT id FROM businesses WHERE slug = ?",
        (DEFAULT_BUSINESS_SLUG,),
    ).fetchone()
    conn.close()
    return business["id"] if business else None


def normalize_phone(phone):
    """Accept numbers such as 012-345-6789 or 0123456789 and normalize them."""
    if not phone:
        return ""

    digits = re.sub(r"\D", "", phone)

    if not digits:
        return ""

    if len(digits) == 10:
        return f"+1{digits}"

    if len(digits) == 11 and digits.startswith("1"):
        return f"+{digits}"

    if phone.startswith("+"):
        return phone.strip()

    return f"+{digits}" if digits else phone.strip()


def format_wait_text(minutes):
    """Convert a minute count into an easy-to-read hours/minutes value."""
    total_minutes = max(0, int(minutes))
    hours, remainder_minutes = divmod(total_minutes, 60)

    if hours and remainder_minutes:
        return f"{hours}h {remainder_minutes}m"
    if hours:
        return f"{hours}h"
    return f"{remainder_minutes}m"


def get_customer_position(conn, business_id, customer_id):
    """Return the current queue position for a customer in a business queue."""
    customer = conn.execute(
        "SELECT status FROM queue WHERE id = ? AND business_id = ?",
        (customer_id, business_id),
    ).fetchone()

    if customer is None or customer["status"] == "completed":
        return None

    return conn.execute(
        """
        SELECT COUNT(*) AS count
        FROM queue
        WHERE business_id = ? AND id <= ? AND status != 'completed'
        """,
        (business_id, customer_id),
    ).fetchone()["count"]


def build_customer_status_view(customer, position):
    """Create the customer-facing status state for waiting, called, and completed customers."""
    status = (customer["status"] if "status" in customer.keys() else "waiting") or "waiting"
    status = str(status).lower()

    if status == "completed":
        return {
            "state": "completed",
            "badge": "Finished",
            "title": "You’re all set",
            "message": "Your service is complete. Thanks for visiting.",
            "show_position": False,
            "estimated_wait_text": None,
        }

    if status == "called":
        return {
            "state": "called",
            "badge": "Now serving",
            "title": "You’re up!",
            "message": "Please head to the front desk or counter now.",
            "show_position": False,
            "estimated_wait_text": None,
        }

    position_value = max(1, int(position or 1))
    estimated_wait_text = format_wait_text(max(0, (position_value - 1) * 10))

    return {
        "state": "waiting",
        "badge": "Waiting",
        "title": "You’re still in line",
        "message": "We’ll keep updating your status automatically.",
        "show_position": True,
        "estimated_wait_text": estimated_wait_text,
    }


def send_text(phone, message):
    """Send a confirmation SMS when Twilio is configured."""
    if not phone or Client is None:
        return

    try:
        client = Client(TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN)
        client.messages.create(
            body=message,
            from_=TWILIO_PHONE_NUMBER,
            to=normalize_phone(phone),
        )
    except Exception as exc:  # pragma: no cover - network/Twilio issues are not part of the UI flow
        print(f"SMS send failed: {exc}")


# --------------------------------------------------
# Business account routes
# --------------------------------------------------
@app.route("/signup", methods=["GET", "POST"])
def signup():
    """Let a business create a TapQueue account and get a login-ready dashboard."""
    if request.method == "POST":
        business_name = request.form.get("business_name", "").strip()
        owner_name = request.form.get("owner_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")

        if not business_name or not email or not password:
            flash("Please provide a business name, email, and password.")
            return redirect(url_for("signup"))

        conn = get_db()
        slug = slugify(business_name)
        slug_counter = 1
        base_slug = slug
        while conn.execute("SELECT id FROM businesses WHERE slug = ?", (slug,)).fetchone():
            slug = f"{base_slug}-{slug_counter}"
            slug_counter += 1

        business_id = conn.execute(
            """
            INSERT INTO businesses (name, slug, owner_email, created_at, subscription_status, plan)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                business_name,
                slug,
                email,
                datetime.now(UTC).isoformat(),
                "active",
                "starter",
            ),
        ).lastrowid

        conn.execute(
            """
            INSERT INTO users (business_id, email, password_hash, role, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                business_id,
                email,
                generate_password_hash(password),
                "owner",
                datetime.now(UTC).isoformat(),
            ),
        )

        conn.execute(
            """
            INSERT INTO subscriptions (business_id, stripe_customer_id, plan, status, renewal_date)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                business_id,
                None,
                "starter",
                "active",
                None,
            ),
        )

        conn.execute(
            """
            INSERT INTO nfc_tags (business_id, slug, created_at)
            VALUES (?, ?, ?)
            """,
            (business_id, slug, datetime.now(UTC).isoformat()),
        )

        conn.commit()
        conn.close()

        session["user_id"] = business_id
        session["business_id"] = business_id
        session["user_role"] = "owner"
        flash(f"Welcome to TapQueue, {business_name}!")
        return redirect(url_for("dashboard"))

    return render_template("signup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    """Authenticate a business owner or staff member and open the dashboard."""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "").strip()

        conn = get_db()
        user = conn.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        conn.close()

        if user and check_password_hash(user["password_hash"], password):
            session["user_id"] = user["id"]
            session["business_id"] = user["business_id"]
            session["user_role"] = user["role"]
            flash("You are signed in.")
            return redirect(url_for("dashboard"))

        flash("Invalid email or password.")

    return render_template("login.html")


@app.route("/logout")
def logout():
    """Clear the current session and return to the login page."""
    session.pop("user_id", None)
    session.pop("business_id", None)
    session.pop("user_role", None)
    flash("You have been logged out.")
    return redirect(url_for("login"))


@app.route("/dashboard")
def dashboard():
    """Show the business owner dashboard with queue status and account details."""
    if not session.get("user_id"):
        return redirect(url_for("login"))

    conn = get_db()
    business = conn.execute("SELECT * FROM businesses WHERE id = ?", (session["business_id"],)).fetchone()
    subscription = conn.execute(
        "SELECT * FROM subscriptions WHERE business_id = ?",
        (session["business_id"],),
    ).fetchone()
    queue_rows = conn.execute(
        """
        SELECT *
        FROM queue
        WHERE business_id = ? AND status IN ('waiting', 'called')
        ORDER BY joined_at ASC, id ASC
        """,
        (session["business_id"],),
    ).fetchall()
    conn.close()

    queue = []
    for index, item in enumerate(queue_rows, start=1):
        entry = dict(item)
        entry["position"] = index
        queue.append(entry)

    return render_template(
        "dashboard.html",
        business=business,
        subscription=subscription,
        queue=queue,
    )


@app.route("/billing", methods=["GET", "POST"])
def billing():
    """Show plan options and store a billing preference for the business account."""
    if not session.get("user_id"):
        return redirect(url_for("login"))

    if request.method == "POST":
        plan = request.form.get("plan", "starter")
        conn = get_db()
        conn.execute(
            "UPDATE subscriptions SET plan = ?, status = 'active' WHERE business_id = ?",
            (plan, session["business_id"]),
        )
        conn.commit()
        conn.close()
        flash("Your plan selection was updated.")
        return redirect(url_for("billing"))

    conn = get_db()
    subscription = conn.execute(
        "SELECT * FROM subscriptions WHERE business_id = ?",
        (session["business_id"],),
    ).fetchone()
    conn.close()
    return render_template("billing.html", subscription=subscription)


# --------------------------------------------------
# Public queue routes
# --------------------------------------------------
@app.route("/")
def join_page():
    """Render the public join page for the default business."""
    conn = get_db()
    business = conn.execute(
        "SELECT * FROM businesses WHERE slug = ?",
        (DEFAULT_BUSINESS_SLUG,),
    ).fetchone()
    conn.close()
    return render_template("join.html", business=business)


@app.route("/join/<slug>", methods=["GET"])
def public_join_page(slug):
    """Render the public queue join form for a specific business slug."""
    business = get_business_by_slug(slug)
    if business is None:
        abort(404)
    return render_template("queue_join.html", business=business)


@app.route("/join", methods=["POST"])
@app.route("/business/<slug>/join", methods=["POST"])
@app.route("/join/<slug>", methods=["POST"])
def join_queue(slug=None):
    """Add a customer to a queue from either the public form or a business page."""
    if slug:
        business = get_business_by_slug(slug)
        if business is None:
            abort(404)
        business_id = business["id"]
    else:
        business_id = get_default_business_id()
        if business_id is None:
            abort(404)

    name = request.form.get("name", "").strip()
    phone = normalize_phone(
        request.form.get("phone", "").strip()
        or request.form.get("phone_number", "").strip()
    )

    if not name or not phone:
        flash("Please enter both your name and phone number.")
        if slug:
            return redirect(url_for("public_join_page", slug=slug))
        return redirect(url_for("join_page"))

    conn = get_db()
    business_row = conn.execute("SELECT name FROM businesses WHERE id = ?", (business_id,)).fetchone()
    cursor = conn.execute(
        """
        INSERT INTO queue (business_id, name, phone, joined_at, status)
        VALUES (?, ?, ?, ?, ?)
        """,
        (business_id, name, phone, datetime.now(UTC).isoformat(), "waiting"),
    )
    customer_id = cursor.lastrowid
    conn.commit()
    conn.close()

    business_name = business_row["name"] if business_row else "the business"
    status_url = url_for("customer_status", customer_id=customer_id, _external=True)
    send_text(
        phone,
        f"Welcome to {business_name}! You joined the queue. Your live status is here: {status_url}",
    )

    if slug:
        return redirect(url_for("queue_confirmation", slug=slug, entry_id=customer_id))
    return redirect(url_for("confirmation", customer_id=customer_id))


@app.route("/confirmation/<int:customer_id>")
def confirmation(customer_id):
    """Show the confirmation page for a customer added from the basic join form."""
    conn = get_db()
    customer = conn.execute("SELECT * FROM queue WHERE id = ?", (customer_id,)).fetchone()

    if customer is None:
        conn.close()
        abort(404)

    position = get_customer_position(conn, customer["business_id"], customer_id)
    conn.close()

    estimated_wait_text = format_wait_text(max(0, (position - 1) * 10))

    return render_template(
        "confirmation.html",
        customer=customer,
        position=position,
        estimated_wait=estimated_wait_text,
    )


@app.route("/business/<slug>")
def queue_page(slug):
    """Render the public page that lets a customer join a specific business queue."""
    business = get_business_by_slug(slug)
    if business is None:
        abort(404)
    return render_template("queue_join.html", business=business)


@app.route("/business/<slug>/confirmation/<int:entry_id>")
def queue_confirmation(slug, entry_id):
    """Show the queue confirmation page for a customer joined from a business page."""
    business = get_business_by_slug(slug)
    if business is None:
        abort(404)

    conn = get_db()
    entry = conn.execute(
        "SELECT * FROM queue WHERE id = ? AND business_id = ?",
        (entry_id, business["id"]),
    ).fetchone()

    if entry is None:
        conn.close()
        abort(404)

    position = get_customer_position(conn, business["id"], entry_id)
    conn.close()

    entry_data = dict(entry)
    entry_data["business_name"] = business["name"]
    entry_data["slug"] = business["slug"]
    entry_data["position"] = position
    entry_data["estimated_wait_minutes"] = format_wait_text(max(0, (position - 1) * 10))

    return render_template("queue_confirm.html", entry=entry_data)


@app.route("/status/<int:customer_id>")
def customer_status(customer_id):
    """Show a customer their current position and wait time if they reopen the app."""
    conn = get_db()
    customer = conn.execute("SELECT * FROM queue WHERE id = ?", (customer_id,)).fetchone()

    if customer is None:
        conn.close()
        abort(404)

    position = get_customer_position(conn, customer["business_id"], customer_id)
    status_view = build_customer_status_view(customer, position)
    conn.close()

    return render_template(
        "customer_status.html",
        customer=customer,
        position=position,
        estimated_wait=status_view["estimated_wait_text"],
        status_view=status_view,
    )


# --------------------------------------------------
# Employee dashboard routes
# --------------------------------------------------
@app.route("/employee/login", methods=["GET", "POST"])
def employee_login():
    """Allow a business employee to sign in and access queue management."""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "").strip()

        conn = get_db()
        employee = conn.execute("SELECT * FROM employees WHERE email = ?", (email,)).fetchone()
        conn.close()

        if employee and check_password_hash(employee["password_hash"], password):
            session["employee_id"] = employee["id"]
            session["business_id"] = employee["business_id"]
            flash("Welcome back. Your queue is ready.")
            return redirect(url_for("employee_dashboard"))

        flash("Invalid email or password.")

    return render_template("employee_login.html")


@app.route("/employee/logout")
def employee_logout():
    """Clear the staff session and redirect back to the login page."""
    session.pop("employee_id", None)
    session.pop("business_id", None)
    flash("You have been logged out.")
    return redirect(url_for("employee_login"))


@app.route("/employee/dashboard")
def employee_dashboard():
    """Show the active queue for the logged-in business and provide management actions."""
    if not session.get("employee_id"):
        return redirect(url_for("employee_login"))

    conn = get_db()
    business = conn.execute(
        "SELECT * FROM businesses WHERE id = ?",
        (session["business_id"],),
    ).fetchone()

    queue_rows = conn.execute(
        """
        SELECT *
        FROM queue
        WHERE business_id = ? AND status IN ('waiting', 'called')
        ORDER BY joined_at ASC, id ASC
        """,
        (session["business_id"],),
    ).fetchall()
    conn.close()

    queue = []
    for index, item in enumerate(queue_rows, start=1):
        entry = dict(item)
        entry["position"] = index
        queue.append(entry)

    return render_template("employee_dashboard.html", business=business, queue=queue)


@app.route("/employee/add", methods=["POST"])
def add_customer():
    """Let a staff member manually add a customer to the current business queue."""
    if not session.get("employee_id"):
        abort(403)

    name = request.form.get("name", "").strip()
    phone = normalize_phone(request.form.get("phone", "").strip())

    if not name or not phone:
        flash("Please enter a name and a phone number.")
        return redirect(url_for("employee_dashboard"))

    conn = get_db()
    conn.execute(
        """
        INSERT INTO queue (business_id, name, phone, joined_at, status)
        VALUES (?, ?, ?, ?, ?)
        """,
        (session["business_id"], name, phone, datetime.now(UTC).isoformat(), "waiting"),
    )
    conn.commit()
    conn.close()

    flash(f"{name} was added to the queue.")
    return redirect(url_for("employee_dashboard"))


@app.route("/employee/call-next", methods=["POST"])
def call_next_customer():
    """Mark the next waiting customer as the one currently being called."""
    if not session.get("employee_id"):
        abort(403)

    conn = get_db()
    next_customer = conn.execute(
        """
        SELECT *
        FROM queue
        WHERE business_id = ? AND status = 'waiting'
        ORDER BY joined_at ASC, id ASC
        LIMIT 1
        """,
        (session["business_id"],),
    ).fetchone()

    if next_customer is None:
        flash("There is nobody waiting right now.")
    else:
        conn.execute(
            "UPDATE queue SET status = 'called', called_at = ? WHERE id = ?",
            (datetime.now(UTC).isoformat(), next_customer["id"]),
        )
        flash(f"Called {next_customer['name']}.")

    conn.commit()
    conn.close()
    return redirect(url_for("employee_dashboard"))


@app.route("/employee/remove/<int:entry_id>", methods=["POST"])
def remove_customer(entry_id):
    """Remove a customer from the current business queue."""
    if not session.get("employee_id"):
        abort(403)

    conn = get_db()
    conn.execute(
        "DELETE FROM queue WHERE id = ? AND business_id = ?",
        (entry_id, session["business_id"]),
    )
    conn.commit()
    conn.close()
    flash("Customer removed from the queue.")
    return redirect(url_for("employee_dashboard"))


@app.route("/employee/complete/<int:entry_id>", methods=["POST"])
def complete_service(entry_id):
    """Mark a queued customer as completed so they are no longer active."""
    if not session.get("employee_id"):
        abort(403)

    conn = get_db()
    conn.execute(
        "UPDATE queue SET status = 'completed', completed_at = ? WHERE id = ? AND business_id = ?",
        (datetime.now(UTC).isoformat(), entry_id, session["business_id"]),
    )
    conn.commit()
    conn.close()
    flash("Service marked complete.")
    return redirect(url_for("employee_dashboard"))


# --------------------------------------------------
# Run the app
# --------------------------------------------------
if __name__ == "__main__":
    init_db()
    app.run(debug=True, host="0.0.0.0", port=5000)

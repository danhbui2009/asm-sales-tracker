import os
import sqlite3
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from cs50 import SQL
from cachelib import FileSystemCache
from flask import Flask, flash, redirect, render_template, request, session, url_for
from flask_session import Session
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import check_password_hash, generate_password_hash
from dotenv import load_dotenv

from helpers import login_required, vnd

load_dotenv()


def create_app(test_config=None):
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATABASE_PATH=os.environ.get("DATABASE_PATH", "project.db"),
        SESSION_PERMANENT=False,
        SESSION_TYPE="cachelib",
        SESSION_FILE_DIR=os.environ.get("SESSION_FILE_DIR", "flask_session"),
        WTF_CSRF_TIME_LIMIT=None,
    )
    if test_config:
        app.config.update(test_config)
    if not app.config.get("SECRET_KEY"):
        raise RuntimeError("Set SECRET_KEY in the environment before starting the app.")

    app.config["SESSION_CACHELIB"] = FileSystemCache(app.config["SESSION_FILE_DIR"], threshold=500)
    Session(app)
    CSRFProtect(app)
    app.jinja_env.filters["vnd"] = vnd
    database_path = Path(app.config["DATABASE_PATH"]).resolve()
    database_path.parent.mkdir(parents=True, exist_ok=True)
    database_path.touch(exist_ok=True)  # CS50 SQL requires the SQLite file to exist; an empty file is safe for seed-demo.
    db = SQL("sqlite:///" + str(database_path).replace("\\", "/"))
    app.extensions["sales_db"] = db

    @app.after_request
    def no_cache(response):
        response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        response.headers["Expires"] = "0"
        response.headers["Pragma"] = "no-cache"
        return response

    def current_user():
        rows = db.execute("SELECT * FROM users WHERE id = ?", session.get("user_id"))
        return rows[0] if rows else None

    def role_guard(*roles):
        user = current_user()
        if not user or user["role_level"] not in roles:
            return None
        return user

    def parse_money(raw, allow_zero=False):
        try:
            value = Decimal(str(raw).strip())
        except (InvalidOperation, ValueError, AttributeError):
            return None
        if not value.is_finite() or value < 0 or (value == 0 and not allow_zero):
            return None
        if value > Decimal("999999999999.99") or value.as_tuple().exponent < -2:
            return None
        return float(value)

    @app.get("/")
    @login_required
    def index():
        user = current_user()
        if not user:
            session.clear()
            return redirect(url_for("login"))
        level, user_id = user["role_level"], user["id"]
        now = datetime.now()
        month, year = now.month, now.year
        scope, params = "1=1", []
        if level == 2:
            scope, params = "(u.id = ? OR u.manager_id = ?)", [user_id, user_id]
        elif level == 3:
            scope, params = "u.id = ?", [user_id]
        sales_data = db.execute("""
            WITH eligible AS (
                SELECT u.id AS user_id, u.full_name, u.role_level
                FROM users u WHERE """ + scope + """
            ), monthly_sales AS (
                SELECT user_id, SUM(amount) AS actual FROM sales
                WHERE strftime('%m', timestamp) = ? AND strftime('%Y', timestamp) = ?
                GROUP BY user_id
            ), monthly_targets AS (
                SELECT user_id, SUM(amount) AS target FROM targets
                WHERE month = ? AND year = ? GROUP BY user_id
            )
            SELECT e.user_id, e.full_name, e.role_level,
                   COALESCE(t.target, 0) AS target, COALESCE(s.actual, 0) AS actual,
                   CASE WHEN COALESCE(t.target, 0) > 0
                        THEN COALESCE(s.actual, 0) * 100.0 / t.target ELSE 0 END AS percentage
            FROM eligible e LEFT JOIN monthly_targets t ON t.user_id = e.user_id
            LEFT JOIN monthly_sales s ON s.user_id = e.user_id ORDER BY e.role_level, e.full_name
        """, *params, f"{month:02}", str(year), month, year)
        summary = None
        group_data = None
        if level == 1:
            summary = db.execute("""
                SELECT COALESCE(SUM(target), 0) AS total_target,
                       COALESCE(SUM(actual), 0) AS total_actual FROM (
                    SELECT u.id, COALESCE(t.amount, 0) target, COALESCE(s.amount, 0) actual
                    FROM users u LEFT JOIN (
                        SELECT user_id, SUM(amount) amount FROM targets WHERE month=? AND year=? GROUP BY user_id
                    ) t ON t.user_id=u.id LEFT JOIN (
                        SELECT user_id, SUM(amount) amount FROM sales
                        WHERE strftime('%m',timestamp)=? AND strftime('%Y',timestamp)=? GROUP BY user_id
                    ) s ON s.user_id=u.id
                )
            """, month, year, f"{month:02}", str(year))[0]
        elif level == 2:
            group_data = {"target": sum(r["target"] for r in sales_data),
                          "actual": sum(r["actual"] for r in sales_data)}
            group_data["percentage"] = group_data["actual"] * 100 / group_data["target"] if group_data["target"] else 0
        return render_template("index.html", sales=sales_data, summary=summary,
                               group_data=group_data, level=level, month=month)

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            rows = db.execute("SELECT * FROM users WHERE username = ?", request.form.get("username", "").strip())
            if not rows or not check_password_hash(rows[0]["hash"], request.form.get("password", "")):
                flash("Invalid username or password.")
                return render_template("login.html"), 403
            session.clear()
            session["user_id"] = rows[0]["id"]
            session["full_name"] = rows[0]["full_name"]
            session["role_level"] = rows[0]["role_level"]  # Display hint only; all authorization reads SQLite.
            flash(f"Welcome back, {rows[0]['full_name']}!")
            return redirect(url_for("index"))
        return render_template("login.html")

    @app.route("/register", methods=["GET", "POST"])
    def register():
        # Public registration is limited to agent accounts. Privileged accounts are provisioned by CLI.
        if request.method == "POST":
            username = request.form.get("username", "").strip()
            full_name = request.form.get("full_name", "").strip()
            password = request.form.get("password", "")
            if not username or not full_name or len(password) < 8 or password != request.form.get("confirmation"):
                flash("Enter a name and username; use a password of at least 8 characters and confirm it.")
                return render_template("register.html"), 400
            try:
                db.execute("INSERT INTO users (username, hash, full_name, role_level) VALUES (?, ?, ?, 3)",
                           username, generate_password_hash(password), full_name)
            except Exception:
                flash("That username is unavailable.")
                return render_template("register.html"), 400
            flash("Agent account created. Ask an ASM to assign your manager if needed.")
            return redirect(url_for("login"))
        return render_template("register.html")

    @app.route("/team", methods=["GET", "POST"])
    @login_required
    def team():
        if not role_guard(1):
            return "ASM access required", 403
        if request.method == "POST":
            try:
                staff_id, manager_id = int(request.form["staff_id"]), int(request.form["manager_id"])
            except (ValueError, KeyError):
                flash("Choose a valid staff member and manager.")
                return redirect(url_for("team"))
            staff = db.execute("SELECT id, role_level FROM users WHERE id=?", staff_id)
            manager = db.execute("SELECT id, role_level FROM users WHERE id=?", manager_id)
            if not staff or not manager or staff_id == manager_id or staff[0]["role_level"] == 1 or manager[0]["role_level"] not in (1, 2):
                flash("That manager assignment is not valid.")
                return redirect(url_for("team"))
            if staff[0]["role_level"] == 2 and manager[0]["role_level"] != 1:
                flash("Team managers must report to an ASM.")
                return redirect(url_for("team"))
            if staff[0]["role_level"] == 3 and manager[0]["role_level"] == 2:
                # Each manager is a leaf in this hierarchy; cycles cannot be formed by these role rules.
                pass
            db.execute("UPDATE users SET manager_id=? WHERE id=?", manager_id, staff_id)
            flash("Team assignment updated.")
            return redirect(url_for("team"))
        members = db.execute("SELECT u.id,u.full_name,u.role_level,u.manager_id,m.full_name manager_name FROM users u LEFT JOIN users m ON m.id=u.manager_id ORDER BY u.role_level,u.full_name")
        managers = db.execute("SELECT id,full_name,role_level FROM users WHERE role_level IN (1,2) ORDER BY role_level,full_name")
        return render_template("team.html", team=members, managers=managers)

    @app.get("/logout")
    def logout_get():
        return "Use the logout button to sign out.", 405

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/update", methods=["GET", "POST"])
    @login_required
    def update():
        if request.method == "POST":
            amount = parse_money(request.form.get("amount"))
            if amount is None:
                flash("Sale amount must be a positive VND amount with at most two decimal places.")
                return render_template("update.html"), 400
            db.execute("INSERT INTO sales (user_id,amount,customer_name,note) VALUES (?,?,?,?)",
                       session["user_id"], amount, request.form.get("customer_name", "").strip(), request.form.get("note", "").strip())
            flash(f"Sale recorded: {vnd(amount)}")
            return redirect(url_for("index"))
        return render_template("update.html")

    @app.route("/set_targets", methods=["GET", "POST"])
    @login_required
    def set_targets():
        if not role_guard(1):
            return "ASM access required", 403
        if request.method == "POST":
            try:
                staff_id = int(request.form.get("staff_id", ""))
            except ValueError:
                staff_id = 0
            amount = parse_money(request.form.get("amount"), allow_zero=True)
            staff = db.execute("SELECT id FROM users WHERE id=? AND role_level IN (2,3)", staff_id)
            if not staff or amount is None:
                flash("Select eligible staff and enter a valid non-negative VND target.")
                return redirect(url_for("set_targets"))
            now = datetime.now()
            db.execute("INSERT INTO targets(user_id,month,year,amount) VALUES(?,?,?,?) ON CONFLICT(user_id,month,year) DO UPDATE SET amount=excluded.amount",
                       staff_id, now.month, now.year, amount)
            flash("Monthly target saved.")
            return redirect(url_for("index"))
        staff = db.execute("SELECT id,full_name FROM users WHERE role_level IN (2,3) ORDER BY full_name")
        return render_template("set_targets.html", staff_list=staff, now_month=datetime.now().month)

    @app.get("/history")
    @login_required
    def history():
        user = current_user()
        if not user:
            session.clear()
            return redirect(url_for("login"))
        if user["role_level"] == 1:
            sales = db.execute("SELECT s.*,u.full_name FROM sales s JOIN users u ON u.id=s.user_id ORDER BY s.timestamp DESC,s.id DESC")
        elif user["role_level"] == 2:
            sales = db.execute("SELECT s.*,u.full_name FROM sales s JOIN users u ON u.id=s.user_id WHERE s.user_id=? OR u.manager_id=? ORDER BY s.timestamp DESC,s.id DESC", user["id"], user["id"])
        else:
            sales = db.execute("SELECT s.*,u.full_name FROM sales s JOIN users u ON u.id=s.user_id WHERE s.user_id=? ORDER BY s.timestamp DESC,s.id DESC", user["id"])
        return render_template("history.html", sales=sales, role_level=user["role_level"], user_id=user["id"])

    @app.post("/reset_target")
    @login_required
    def reset_target():
        if not role_guard(1):
            return "ASM access required", 403
        try:
            staff_id = int(request.form.get("staff_id", ""))
        except ValueError:
            return "Invalid staff id", 400
        now = datetime.now()
        db.execute("UPDATE targets SET amount=0 WHERE user_id=? AND month=? AND year=?", staff_id, now.month, now.year)
        return redirect(url_for("index"))

    @app.post("/reset_all_targets")
    @login_required
    def reset_all_targets():
        if not role_guard(1):
            return "ASM access required", 403
        now = datetime.now()
        db.execute("UPDATE targets SET amount=0 WHERE month=? AND year=?", now.month, now.year)
        return redirect(url_for("index"))

    @app.post("/delete_sale")
    @login_required
    def delete_sale():
        user = current_user()
        try:
            sale_id = int(request.form.get("sale_id", ""))
        except ValueError:
            return "Invalid sale id", 400
        if user["role_level"] == 1:
            db.execute("DELETE FROM sales WHERE id=?", sale_id)
        elif user["role_level"] == 2:
            db.execute("DELETE FROM sales WHERE id=? AND (user_id=? OR user_id IN (SELECT id FROM users WHERE manager_id=?))", sale_id, user["id"], user["id"])
        else:
            db.execute("DELETE FROM sales WHERE id=? AND user_id=?", sale_id, user["id"])
        return redirect(url_for("history"))

    @app.cli.command("migrate-db")
    def migrate_db():
        """Add target uniqueness only when legacy data has no ambiguous duplicates."""
        path = Path(app.config["DATABASE_PATH"])
        connection = sqlite3.connect(path)
        try:
            connection.execute("BEGIN IMMEDIATE")
            duplicate_groups = connection.execute("SELECT COUNT(*) FROM (SELECT 1 FROM targets GROUP BY user_id,month,year HAVING COUNT(*)>1)").fetchone()[0]
            if duplicate_groups:
                raise SystemExit(f"Migration stopped: {duplicate_groups} duplicate monthly target group(s) need manual review. No data was changed.")
            connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_targets_user_month_year ON targets(user_id,month,year)")
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
        print("Database migration complete.")

    @app.cli.command("create-user")
    def create_user():
        """Provision a privileged account interactively from the local terminal."""
        import getpass
        username = input("Username: ").strip()
        full_name = input("Full name: ").strip()
        role_level = input("Role (1 ASM, 2 manager, 3 agent): ").strip()
        if role_level not in {"1", "2", "3"} or not username or not full_name:
            raise SystemExit("Invalid account details.")
        password = getpass.getpass("Password (8+ characters): ")
        if len(password) < 8:
            raise SystemExit("Password must be at least 8 characters.")
        db.execute("INSERT INTO users(username,hash,full_name,role_level) VALUES(?,?,?,?)", username, generate_password_hash(password), full_name, int(role_level))
        print("Account provisioned.")

    @app.cli.command("seed-demo")
    def seed_demo():
        """Create synthetic demo data in a new, empty database only."""
        path = Path(app.config["DATABASE_PATH"])
        if path.exists() and path.stat().st_size:
            raise SystemExit("Refusing to overwrite an existing database. Choose a new DATABASE_PATH.")
        path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(path) as connection:
            connection.executescript(Path("schema.sql").read_text(encoding="utf-8"))
            connection.execute("CREATE UNIQUE INDEX uq_targets_user_month_year ON targets(user_id,month,year)")
            users = [("asm_demo", "Demo ASM", 1, None), ("manager_demo", "Demo Manager", 2, 1), ("agent_demo", "Demo Agent", 3, 2), ("agent2_demo", "Demo Agent Two", 3, 2)]
            for username, name, role, manager in users:
                connection.execute("INSERT INTO users(username,hash,full_name,role_level,manager_id) VALUES(?,?,?,?,?)", (username, generate_password_hash("demo-pass-2026"), name, role, manager))
            now = datetime.now()
            for uid, target, amount in [(2, 100000000, 35000000), (3, 50000000, 12000000)]:
                connection.execute("INSERT INTO targets(user_id,month,year,amount) VALUES(?,?,?,?)", (uid, now.month, now.year, target))
                connection.execute("INSERT INTO sales(user_id,amount,customer_name,note) VALUES(?,?,?,?)", (uid, amount, "Synthetic demo customer", "Synthetic demo transaction"))
        print("Synthetic demo database created. Demo passwords: demo-pass-2026")

    return app


app = create_app()

if __name__ == "__main__":
    app.run()

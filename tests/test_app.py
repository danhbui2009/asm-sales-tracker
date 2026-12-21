import re
import sqlite3
import os
from datetime import datetime

import pytest
from werkzeug.security import generate_password_hash

os.environ.setdefault("SECRET_KEY", "pytest-import-secret")
from app import create_app


@pytest.fixture
def app(tmp_path):
    path = tmp_path / "test.db"
    with sqlite3.connect(path) as connection:
        connection.executescript(open("schema.sql", encoding="utf-8").read())
        connection.execute("CREATE UNIQUE INDEX uq_targets_user_month_year ON targets(user_id,month,year)")
        users = [("asm", "ASM", 1, None), ("mgr", "Manager", 2, 1), ("agent", "Agent", 3, 2), ("other", "Other agent", 3, None)]
        for username, name, level, manager in users:
            connection.execute("INSERT INTO users(username,hash,full_name,role_level,manager_id) VALUES(?,?,?,?,?)",
                               (username, generate_password_hash("password123"), name, level, manager))
    app = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "DATABASE_PATH": str(path),
                      "SESSION_FILE_DIR": str(tmp_path / "sessions"), "WTF_CSRF_ENABLED": True})
    app.db_path = path
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def csrf(client, url):
    response = client.get(url)
    token = re.search(rb'name="csrf_token" value="([^"]+)', response.data)
    assert token
    return token.group(1).decode()


def login(client, username):
    token = csrf(client, "/login")
    return client.post("/login", data={"csrf_token": token, "username": username, "password": "password123"})


def test_login_and_unauthorized_access(client):
    assert client.get("/").status_code == 302
    assert client.get("/set_targets").status_code == 302
    assert login(client, "agent").status_code == 302
    assert client.get("/").status_code == 200


def test_public_registration_cannot_escalate(client, app):
    token = csrf(client, "/register")
    response = client.post("/register", data={"csrf_token": token, "username": "attacker", "full_name": "Attacker",
                                               "password": "password123", "confirmation": "password123", "role_level": "1"})
    assert response.status_code == 302
    with sqlite3.connect(app.db_path) as connection:
        assert connection.execute("SELECT role_level FROM users WHERE username='attacker'").fetchone()[0] == 3


def test_privileged_routes_and_role_are_database_authoritative(client):
    login(client, "agent")
    assert client.get("/team").status_code == 403
    assert client.get("/set_targets").status_code == 403
    with client.session_transaction() as sess:
        sess["role_level"] = 1
    assert client.get("/team").status_code == 403


def test_manager_scope_and_reject_invalid_hierarchy(client, app):
    login(client, "mgr")
    response = client.get("/")
    assert b"Agent" in response.data and b"Other agent" not in response.data
    login(client, "asm")
    token = csrf(client, "/team")
    response = client.post("/team", data={"csrf_token": token, "staff_id": "2", "manager_id": "3"})
    assert response.status_code == 302
    with sqlite3.connect(app.db_path) as connection:
        assert connection.execute("SELECT manager_id FROM users WHERE id=2").fetchone()[0] == 1


def test_multiple_sales_do_not_multiply_target_and_missing_target_included(client, app):
    login(client, "asm")
    now = datetime.now()
    with sqlite3.connect(app.db_path) as connection:
        connection.execute("INSERT INTO targets(user_id,month,year,amount) VALUES(3,?,?,100)", (now.month, now.year))
        connection.executemany("INSERT INTO sales(user_id,amount) VALUES(3,?)", [(20,), (30,)])
    response = client.get("/")
    assert b"Agent" in response.data and b"Other agent" in response.data
    assert b"\xe2\x82\xab100" in response.data
    assert b"\xe2\x82\xab50" in response.data


def test_zero_target_and_empty_dataset_are_safe(client):
    login(client, "asm")
    response = client.get("/")
    assert response.status_code == 200
    assert b"\xe2\x82\xab0" in response.data


@pytest.mark.parametrize("amount", ["0", "-1", "nan", "inf", "abc", "1.999", "1e100"])
def test_invalid_sale_amounts_rejected(client, amount):
    login(client, "agent")
    token = csrf(client, "/update")
    assert client.post("/update", data={"csrf_token": token, "amount": amount}).status_code == 400


def test_csrf_enforcement(client):
    assert client.post("/register", data={"username": "x"}).status_code == 400
    login(client, "agent")
    assert client.post("/delete_sale", data={"sale_id": "1"}).status_code == 400


def test_target_assignment_and_sales_history(client, app):
    login(client, "asm")
    token = csrf(client, "/set_targets")
    assert client.post("/set_targets", data={"csrf_token": token, "staff_id": "3", "amount": "0"}).status_code == 302
    login(client, "agent")
    token = csrf(client, "/update")
    assert client.post("/update", data={"csrf_token": token, "amount": "250000", "customer_name": "Test", "note": "Demo"}).status_code == 302
    response = client.get("/history")
    assert b"Test" in response.data and b"\xe2\x82\xab250,000" in response.data
    with sqlite3.connect(app.db_path) as connection:
        assert connection.execute("SELECT amount FROM targets WHERE user_id=3").fetchone()[0] == 0


def test_legacy_migration_refuses_ambiguous_targets_without_data_loss(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE targets(id INTEGER PRIMARY KEY,user_id INTEGER,month INTEGER,year INTEGER,amount REAL)")
        connection.executemany("INSERT INTO targets(user_id,month,year,amount) VALUES(1,1,2026,?)", [(10,), (20,)])
    legacy_app = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "DATABASE_PATH": str(path),
                             "SESSION_FILE_DIR": str(tmp_path / "legacy-sessions")})
    result = legacy_app.test_cli_runner().invoke(args=["migrate-db"])
    assert isinstance(result.exception, SystemExit)
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT amount FROM targets ORDER BY id").fetchall() == [(10.0,), (20.0,)]
        assert not any(row[2] for row in connection.execute("PRAGMA index_list('targets')"))


def test_legacy_migration_adds_unique_index_when_keys_are_clean(tmp_path):
    path = tmp_path / "clean-legacy.db"
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE targets(id INTEGER PRIMARY KEY,user_id INTEGER,month INTEGER,year INTEGER,amount REAL)")
        connection.execute("INSERT INTO targets(user_id,month,year,amount) VALUES(1,1,2026,10)")
    legacy_app = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "DATABASE_PATH": str(path),
                             "SESSION_FILE_DIR": str(tmp_path / "clean-legacy-sessions")})
    result = legacy_app.test_cli_runner().invoke(args=["migrate-db"])
    assert result.exit_code == 0
    with sqlite3.connect(path) as connection:
        assert any(row[2] for row in connection.execute("PRAGMA index_list('targets')"))

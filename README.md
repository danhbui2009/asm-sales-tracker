# ASM Sales Tracker

ASM Sales Tracker is a local sales operations portfolio demo for recording sales, assigning monthly VND targets, and reviewing performance across an Area Sales Manager (ASM), unit managers, and sales agents. It retains the original CS50 Final Project lineage and attribution.

**Author:** Bui Huu Danh  
**Original course:** CS50 Final Project

## Architecture

- Flask routes and server-side permission checks
- SQLite relational storage through the CS50 SQL library
- Jinja templates with Bootstrap for the web interface
- Flask-Session filesystem sessions and Flask-WTF CSRF tokens
- Werkzeug password hashing

The `users` table stores accounts and manager relationships. `sales` stores individual transactions. `targets` stores monthly targets and enforces one target per user, month, and year.

## Roles and access

| Role | Dashboard and history | Management actions |
| --- | --- | --- |
| ASM | All staff and sales | Provision users locally, assign targets, reassign team, reset targets, delete sales |
| Unit manager | Own and directly assigned team data | Record sales and delete sales in own manager scope |
| Agent | Own data | Record and delete own sales |

Public registration can only create an agent. Every request resolves the account role from SQLite; a role value stored in a browser session does not grant permissions. Team hierarchy rules require managers to report to an ASM and agents to report to a manager or ASM.

## Setup

Use Python 3.10 or newer. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Set a private random `SECRET_KEY` in `.env` and choose `DATABASE_PATH`. The app loads these settings from `.env`.

```powershell
notepad .env  # set DATABASE_PATH=demo.db before proceeding
flask --app app seed-demo
flask --app app run
```

The explicit `seed-demo` command creates a new database and refuses to use an existing non-empty file. Synthetic demo usernames are `asm_demo`, `manager_demo`, `agent_demo`, and `agent2_demo`; their shared password is `demo-pass-2026`. Change or discard these credentials after the demo.

For a new database without sample data, initialize from `schema.sql`, then provision an account from the terminal:

```powershell
python -c "import sqlite3; c=sqlite3.connect('local.db'); c.executescript(open('schema.sql', encoding='utf-8').read()); c.close()"
$env:DATABASE_PATH = "local.db"
flask --app app create-user
flask --app app run
```

The provisioning command prompts for username, name, role, and password. To migrate an existing local database, back it up first, point `DATABASE_PATH` to it, and run `flask --app app migrate-db`. The migration adds a unique index when target keys are unambiguous. If duplicate user/month/year targets exist, it stops without changing data so their correct business meaning can be reviewed before reconciliation. It does not change sales or users.

## Demo workflow

1. Sign in as `asm_demo` and review the dashboard.
2. Open Team to reassign an agent or manager.
3. Open Set targets to add or change a monthly target (zero is allowed).
4. Sign in as `agent_demo`, record a sale, then inspect Sales history.
5. Sign back in as ASM to review team totals and delete or reset demo records.

## Verification

```powershell
pytest -q
```

Tests use temporary SQLite databases. Run a smoke demo with a fresh path:

```powershell
$env:SECRET_KEY = "local-smoke-only-secret"
$env:DATABASE_PATH = "$env:TEMP\asm-sales-smoke.db"
flask --app app seed-demo
flask --app app run
```

## Limitations and next steps

This is a single-process local portfolio demo. It has no audit log, password reset, invitation workflow, rate limiting, automated backup, or configurable reporting period. SQLite is suitable for the demo's local use but should be reviewed before multi-user hosted use. Demo credentials are intentionally shared synthetic values.

## CS50 attribution

This repository began as the author's CS50 Final Project. The project preserves its CS50 course attribution and the Flask, SQLite, and Bootstrap foundation while hardening the sales tracker workflows.

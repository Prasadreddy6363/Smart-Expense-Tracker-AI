"""SQLite persistence, account records, and expense-related repositories."""
from __future__ import annotations

import calendar
import json
import os
import sqlite3
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Optional

from .models import Expense, ExpenseCreate
from .storage import DATA_DIR, sanitize_username

DB_PATH = os.getenv("EXPENSE_DB_PATH", os.path.join(DATA_DIR, "expenses.sqlite3"))


class _ManagedConnection(sqlite3.Connection):
    """Commit/rollback and close when used with a connection context manager."""

    def __exit__(self, exc_type, exc, traceback):
        try:
            return super().__exit__(exc_type, exc, traceback)
        finally:
            self.close()


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15, factory=_ManagedConnection)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 15000")
    return conn


def _to_cents(amount) -> int:
    try:
        value = Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except InvalidOperation as exc:
        raise ValueError("Invalid currency amount") from exc
    if value <= 0:
        raise ValueError("Amount must be greater than zero")
    return int(value * 100)


def _expense(row: sqlite3.Row) -> Expense:
    return Expense(
        id=row["id"], title=row["title"], amount=row["amount_cents"] / 100,
        category=row["category"], date=row["date"],
    )


def init_db() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_salt TEXT,
            password_hash TEXT,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
            category TEXT NOT NULL,
            date TEXT NOT NULL,
            recurring_id INTEGER,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_expenses_user_date ON expenses(user_id, date);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_recurring_occurrence
            ON expenses(recurring_id, date) WHERE recurring_id IS NOT NULL;
        CREATE TABLE IF NOT EXISTS budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            category TEXT NOT NULL,
            month TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
            UNIQUE(user_id, category COLLATE NOCASE, month)
        );
        CREATE TABLE IF NOT EXISTS recurring (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL,
            amount_cents INTEGER NOT NULL CHECK(amount_cents > 0),
            category TEXT NOT NULL,
            cadence TEXT NOT NULL CHECK(cadence IN ('weekly','monthly','yearly')),
            next_date TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS legacy_imports (
            filename TEXT PRIMARY KEY,
            imported_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        """)
        _import_legacy_json(conn)


def _import_legacy_json(conn: sqlite3.Connection) -> None:
    """Import old per-user JSON once, retaining the original files as backups."""
    for path in Path(DATA_DIR).glob("expenses_*.json"):
        if path.name in {"expenses.json"}:
            continue
        if conn.execute("SELECT 1 FROM legacy_imports WHERE filename=?", (path.name,)).fetchone():
            continue
        username = path.stem[len("expenses_"):]
        try:
            username = sanitize_username(username)
            rows = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(rows, list):
                continue
        except (ValueError, json.JSONDecodeError, OSError):
            continue
        conn.execute("INSERT OR IGNORE INTO users(username) VALUES (?)", (username,))
        user = conn.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
        for item in rows:
            try:
                payload = ExpenseCreate(**{k: item[k] for k in ("title", "amount", "category", "date")})
                cents = _to_cents(payload.amount)
                conn.execute(
                    "INSERT INTO expenses(user_id,title,amount_cents,category,date) VALUES(?,?,?,?,?)",
                    (user["id"], payload.title, cents, payload.category, payload.date.isoformat()),
                )
            except (KeyError, TypeError, ValueError):
                continue
        conn.execute("INSERT INTO legacy_imports(filename) VALUES (?)", (path.name,))


def user_by_name(username: str) -> Optional[sqlite3.Row]:
    with connect() as conn:
        return conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()


def create_or_claim_user(username: str, salt: str, password_hash: str) -> tuple[int, str]:
    username = sanitize_username(username)
    with connect() as conn:
        row = conn.execute("SELECT id,password_hash FROM users WHERE username=?", (username,)).fetchone()
        if row:
            if row["password_hash"]:
                raise ValueError("That username is already registered")
            conn.execute("UPDATE users SET password_salt=?,password_hash=? WHERE id=?", (salt, password_hash, row["id"]))
            return row["id"], username
        cur = conn.execute("INSERT INTO users(username,password_salt,password_hash) VALUES(?,?,?)", (username, salt, password_hash))
        return cur.lastrowid, username


def _next_date(value: date, cadence: str) -> date:
    if cadence == "weekly":
        return value + timedelta(days=7)
    if cadence == "monthly":
        year = value.year + (value.month == 12)
        month = 1 if value.month == 12 else value.month + 1
        return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))
    year = value.year + 1
    return date(year, value.month, min(value.day, calendar.monthrange(year, value.month)[1]))


class SQLiteExpenseStore:
    """User-scoped adapter compatible with the assistant's tool functions."""

    def __init__(self, user_id: int):
        self.user_id = user_id

    def add(self, payload: ExpenseCreate) -> Expense:
        cents = _to_cents(payload.amount)
        with connect() as conn:
            cur = conn.execute(
                "INSERT INTO expenses(user_id,title,amount_cents,category,date) VALUES(?,?,?,?,?)",
                (self.user_id, payload.title, cents, payload.category, payload.date.isoformat()),
            )
            row = conn.execute("SELECT * FROM expenses WHERE id=? AND user_id=?", (cur.lastrowid, self.user_id)).fetchone()
            return _expense(row)

    def list(self, category: Optional[str] = None, search: Optional[str] = None):
        sql = "SELECT * FROM expenses WHERE user_id=?"
        params: list = [self.user_id]
        if category:
            sql += " AND lower(category)=lower(?)"; params.append(category)
        if search:
            sql += " AND lower(title) LIKE ?"; params.append(f"%{search.lower()}%")
        sql += " ORDER BY id"
        with connect() as conn:
            return [_expense(row) for row in conn.execute(sql, params).fetchall()]

    def get(self, expense_id: int) -> Optional[Expense]:
        with connect() as conn:
            row = conn.execute("SELECT * FROM expenses WHERE id=? AND user_id=?", (expense_id, self.user_id)).fetchone()
            return _expense(row) if row else None

    def update(self, expense_id: int, payload: ExpenseCreate) -> Optional[Expense]:
        with connect() as conn:
            cur = conn.execute(
                "UPDATE expenses SET title=?,amount_cents=?,category=?,date=? WHERE id=? AND user_id=? AND recurring_id IS NULL",
                (payload.title, _to_cents(payload.amount), payload.category, payload.date.isoformat(), expense_id, self.user_id),
            )
            if not cur.rowcount:
                return None
        return self.get(expense_id)

    def add_many(self, payloads: list[ExpenseCreate]) -> None:
        with connect() as conn:
            conn.executemany(
                "INSERT INTO expenses(user_id,title,amount_cents,category,date) VALUES(?,?,?,?,?)",
                [(self.user_id, p.title, _to_cents(p.amount), p.category, p.date.isoformat()) for p in payloads],
            )

    def delete(self, expense_id: int) -> bool:
        with connect() as conn:
            cur = conn.execute("DELETE FROM expenses WHERE id=? AND user_id=? AND recurring_id IS NULL", (expense_id, self.user_id))
            return bool(cur.rowcount)

    def total(self, category: Optional[str] = None) -> float:
        sql = "SELECT COALESCE(SUM(amount_cents),0) FROM expenses WHERE user_id=?"
        params: list = [self.user_id]
        if category:
            sql += " AND lower(category)=lower(?)"; params.append(category)
        with connect() as conn:
            return conn.execute(sql, params).fetchone()[0] / 100

    def total_by_category(self) -> dict[str, float]:
        with connect() as conn:
            rows = conn.execute(
                "SELECT category,SUM(amount_cents) total FROM expenses WHERE user_id=? GROUP BY category ORDER BY total DESC",
                (self.user_id,),
            ).fetchall()
            return {row["category"]: row["total"] / 100 for row in rows}

    def clear(self) -> None:
        with connect() as conn:
            conn.execute("DELETE FROM expenses WHERE user_id=?", (self.user_id,))

    def materialize_recurring(self, today: Optional[date] = None) -> None:
        today = today or date.today()
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            rules = conn.execute("SELECT * FROM recurring WHERE user_id=? AND active=1", (self.user_id,)).fetchall()
            for rule in rules:
                scheduled = date.fromisoformat(rule["next_date"])
                count = 0
                while scheduled <= today and count < 120:
                    conn.execute(
                        "INSERT OR IGNORE INTO expenses(user_id,title,amount_cents,category,date,recurring_id) VALUES(?,?,?,?,?,?)",
                        (self.user_id, rule["title"], rule["amount_cents"], rule["category"], scheduled.isoformat(), rule["id"]),
                    )
                    scheduled = _next_date(scheduled, rule["cadence"])
                    count += 1
                if count:
                    conn.execute("UPDATE recurring SET next_date=? WHERE id=?", (scheduled.isoformat(), rule["id"]))


def create_budget(user_id: int, category: str, month: str, amount) -> dict:
    cents = _to_cents(amount)
    with connect() as conn:
        conn.execute(
            "INSERT INTO budgets(user_id,category,month,amount_cents) VALUES(?,?,?,?) "
            "ON CONFLICT(user_id,category,month) DO UPDATE SET amount_cents=excluded.amount_cents",
            (user_id, category.strip(), month, cents),
        )
    return next(b for b in list_budgets(user_id, month) if b["category"].lower() == category.strip().lower())


def list_budgets(user_id: int, month: str) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("""
            SELECT b.id,b.category,b.month,b.amount_cents,COALESCE(SUM(e.amount_cents),0) spent_cents
            FROM budgets b LEFT JOIN expenses e ON e.user_id=b.user_id AND lower(e.category)=lower(b.category)
              AND substr(e.date,1,7)=b.month
            WHERE b.user_id=? AND b.month=? GROUP BY b.id ORDER BY b.category
        """, (user_id, month)).fetchall()
    return [{"id":r["id"],"category":r["category"],"month":r["month"],"amount":r["amount_cents"]/100,
             "spent":r["spent_cents"]/100,"remaining":(r["amount_cents"]-r["spent_cents"])/100,
             "percent":round(r["spent_cents"] / r["amount_cents"] * 100, 1)} for r in rows]


def delete_budget(user_id: int, budget_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM budgets WHERE id=? AND user_id=?", (budget_id, user_id))
        return bool(cur.rowcount)


def create_recurring(user_id: int, title: str, amount, category: str, cadence: str, start: date) -> dict:
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO recurring(user_id,title,amount_cents,category,cadence,next_date) VALUES(?,?,?,?,?,?)",
            (user_id, title.strip(), _to_cents(amount), category.strip(), cadence, start.isoformat()),
        )
        return {"id":cur.lastrowid,"title":title.strip(),"amount":_to_cents(amount)/100,"category":category.strip(),"cadence":cadence,"next_date":start.isoformat()}


def list_recurring(user_id: int) -> list[dict]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM recurring WHERE user_id=? ORDER BY next_date", (user_id,)).fetchall()
        return [{"id":r["id"],"title":r["title"],"amount":r["amount_cents"]/100,"category":r["category"],
                 "cadence":r["cadence"],"next_date":r["next_date"],"active":bool(r["active"])} for r in rows]


def delete_recurring(user_id: int, rule_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute("DELETE FROM recurring WHERE id=? AND user_id=?", (rule_id, user_id))
        return bool(cur.rowcount)


def monthly_trends(user_id: int, months: int = 12) -> list[dict]:
    today = date.today().replace(day=1)
    labels=[]
    year, month = today.year, today.month
    for _ in range(months):
        labels.append(f"{year:04d}-{month:02d}")
        year, month = (year-1,12) if month == 1 else (year,month-1)
    labels.reverse()
    with connect() as conn:
        rows = conn.execute("SELECT substr(date,1,7) month,SUM(amount_cents) total FROM expenses WHERE user_id=? GROUP BY substr(date,1,7)", (user_id,)).fetchall()
    values={r["month"]:r["total"]/100 for r in rows}
    return [{"month":m,"total":values.get(m,0)} for m in labels]


def spending_metrics(user_id: int) -> dict:
    now = date.today()
    current_month = now.strftime("%Y-%m")
    previous_month = (now.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")
    with connect() as conn:
        cats = conn.execute("SELECT category,SUM(amount_cents) total FROM expenses WHERE user_id=? AND substr(date,1,7)=? GROUP BY category ORDER BY total DESC", (user_id,current_month)).fetchall()
        totals = conn.execute("SELECT substr(date,1,7) month,SUM(amount_cents) total FROM expenses WHERE user_id=? AND substr(date,1,7) IN (?,?) GROUP BY substr(date,1,7)", (user_id,current_month,previous_month)).fetchall()
        largest = conn.execute("SELECT title,amount_cents,category,date FROM expenses WHERE user_id=? AND substr(date,1,7)=? ORDER BY amount_cents DESC LIMIT 1", (user_id,current_month)).fetchone()
    by_month={r["month"]:r["total"]/100 for r in totals}
    current=by_month.get(current_month,0); previous=by_month.get(previous_month,0)
    return {"month":current_month,"spent":current,"previous_month":previous,
            "change_percent":round((current-previous)/previous*100,1) if previous else None,
            "categories":[{"category":r["category"],"amount":r["total"]/100} for r in cats],
            "largest_expense":({"title":largest["title"],"amount":largest["amount_cents"]/100,"category":largest["category"],"date":largest["date"]} if largest else None)}

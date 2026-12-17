"""Secure, user-scoped expense tracker API."""
import csv
import io
import os
import re
import shutil
from datetime import date, datetime
from typing import List, Optional

import httpx
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import assistant
from .auth import SESSION_COOKIE, SESSION_SECONDS, hash_password, issue_session, read_session, verify_password
from .database import (
    DB_PATH, SQLiteExpenseStore, create_budget, create_or_claim_user, create_recurring,
    delete_budget, delete_recurring, init_db, list_budgets, list_recurring,
    monthly_trends, spending_metrics, user_by_name,
)
from .models import AccountRequest, BudgetRequest, Expense, ExpenseCreate, RecurringRequest
from .storage import sanitize_username

init_db()

app = FastAPI(
    title="Smart Expense Tracker API",
    description="Expense management with accounts, SQLite storage, budgets, recurrence, and AI assistance.",
    version="3.0.0",
)
_origins = [o.strip() for o in os.getenv("FRONTEND_ORIGINS", "http://127.0.0.1:8000,http://localhost:8000").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=_origins, allow_credentials=True,
                   allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Content-Type", "X-Filename"])

_frontend_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
if os.path.isdir(_frontend_dir):
    app.mount("/static", StaticFiles(directory=_frontend_dir), name="static")


@app.get("/", tags=["web"], include_in_schema=False)
def root():
    index = os.path.join(_frontend_dir, "index.html")
    return FileResponse(index) if os.path.isfile(index) else {"status": "ok", "docs": "/docs"}


def _set_session(response: Response, user_id: int, username: str):
    response.set_cookie(SESSION_COOKIE, issue_session(user_id, username), max_age=SESSION_SECONDS,
                        httponly=True, secure=os.getenv("COOKIE_SECURE", "0").lower() in {"1", "true", "yes"},
                        samesite="lax", path="/")


def current_identity(request: Request) -> dict:
    identity = read_session(request.cookies.get(SESSION_COOKIE))
    if not identity:
        raise HTTPException(status_code=401, detail="Please sign in to continue")
    return identity


def current_store(identity: dict = Depends(current_identity)) -> SQLiteExpenseStore:
    return SQLiteExpenseStore(identity["uid"])


def _get_store(username: str) -> SQLiteExpenseStore:
    """Compatibility helper; live requests always use signed-in accounts."""
    username = sanitize_username(username)
    row = user_by_name(username)
    if row:
        user_id = row["id"]
    else:
        user_id, _ = create_or_claim_user(username, "", "")
    return SQLiteExpenseStore(user_id)


store = _get_store("default")


@app.post("/auth/register", tags=["accounts"])
def register(payload: AccountRequest, response: Response):
    try:
        username = sanitize_username(payload.username)
        salt, digest = hash_password(payload.password)
        user_id, username = create_or_claim_user(username, salt, digest)
    except ValueError as exc:
        raise HTTPException(status_code=409 if "already registered" in str(exc) else 400, detail=str(exc))
    _set_session(response, user_id, username)
    return {"username": username}


@app.post("/auth/login", tags=["accounts"])
def login(payload: AccountRequest, response: Response):
    try:
        username = sanitize_username(payload.username)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    account = user_by_name(username)
    if not account or not verify_password(payload.password, account["password_salt"], account["password_hash"]):
        raise HTTPException(status_code=401, detail="Username or password is incorrect")
    _set_session(response, account["id"], username)
    return {"username": username}


@app.post("/auth/logout", status_code=204, tags=["accounts"])
def logout(response: Response):
    response.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax")


@app.get("/auth/me", tags=["accounts"])
def who_am_i(identity: dict = Depends(current_identity)):
    return {"username": identity["username"]}


@app.get("/users", tags=["accounts"])
def list_users(identity: dict = Depends(current_identity)):
    return [identity["username"]]


@app.post("/expenses", response_model=Expense, status_code=201, tags=["expenses"])
def add_expense(payload: ExpenseCreate, store: SQLiteExpenseStore = Depends(current_store)):
    return store.add(payload)


@app.get("/expenses", response_model=List[Expense], tags=["expenses"])
def list_expenses(category: Optional[str] = Query(None), search: Optional[str] = Query(None),
                  store: SQLiteExpenseStore = Depends(current_store)):
    store.materialize_recurring()
    return store.list(category=category, search=search)


@app.get("/expenses/totals/summary", tags=["expenses"])
def totals_summary(store: SQLiteExpenseStore = Depends(current_store)):
    store.materialize_recurring()
    return {"overall_total": store.total(), "by_category": store.total_by_category()}


@app.get("/expenses/trends", tags=["reports"])
def expense_trends(identity: dict = Depends(current_identity)):
    store = SQLiteExpenseStore(identity["uid"])
    store.materialize_recurring()
    return {"monthly": monthly_trends(identity["uid"]), "by_category": store.total_by_category()}


@app.get("/expenses/export.csv", tags=["import-export"])
def export_expenses(store: SQLiteExpenseStore = Depends(current_store)):
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["title", "amount", "category", "date"])
    for expense in store.list():
        safe_title = "'" + expense.title if expense.title.lstrip().startswith(("=", "+", "-", "@")) else expense.title
        safe_category = "'" + expense.category if expense.category.lstrip().startswith(("=", "+", "-", "@")) else expense.category
        writer.writerow([safe_title, f"{expense.amount:.2f}", safe_category, expense.date.isoformat()])
    body = io.BytesIO(output.getvalue().encode("utf-8-sig"))
    return StreamingResponse(body, media_type="text/csv", headers={"Content-Disposition": "attachment; filename=expenses.csv"})


@app.post("/expenses/import.csv", tags=["import-export"])
async def import_expenses(request: Request, store: SQLiteExpenseStore = Depends(current_store)):
    raw = await request.body()
    if len(raw) > 5 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="CSV must be 5 MB or smaller")
    try:
        reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
        if not reader.fieldnames or not {"title", "amount", "category", "date"}.issubset({h.strip().lower() for h in reader.fieldnames}):
            raise ValueError("CSV needs title, amount, category, and date columns")
        rows = []
        for row_number, row in enumerate(reader, start=2):
            normalized = {key.strip().lower(): value for key, value in row.items() if key}
            try:
                rows.append(ExpenseCreate(**normalized))
            except Exception as exc:
                raise ValueError(f"row {row_number}: {exc}") from exc
            if len(rows) > 2000:
                raise ValueError("CSV is limited to 2,000 expenses at a time")
    except (UnicodeDecodeError, csv.Error, ValueError) as exc:
        raise HTTPException(status_code=422, detail=f"CSV import failed: {exc}")
    store.add_many(rows)
    return {"imported": len(rows)}


@app.put("/expenses/{expense_id}", response_model=Expense, tags=["expenses"])
def update_expense(expense_id: int, payload: ExpenseCreate, store: SQLiteExpenseStore = Depends(current_store)):
    updated = store.update(expense_id, payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="Expense not found or generated by a recurring rule")
    return updated


@app.get("/expenses/{expense_id}", response_model=Expense, tags=["expenses"])
def get_expense(expense_id: int, store: SQLiteExpenseStore = Depends(current_store)):
    expense = store.get(expense_id)
    if expense is None:
        raise HTTPException(status_code=404, detail=f"Expense {expense_id} not found")
    return expense


@app.delete("/expenses/{expense_id}", status_code=204, tags=["expenses"])
def delete_expense(expense_id: int, store: SQLiteExpenseStore = Depends(current_store)):
    if not store.delete(expense_id):
        raise HTTPException(status_code=404, detail="Expense not found or generated by a recurring rule")


@app.get("/budgets", tags=["budgets"])
def budgets(month: Optional[str] = None, identity: dict = Depends(current_identity)):
    month = month or date.today().strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise HTTPException(status_code=422, detail="Month must use YYYY-MM format")
    return list_budgets(identity["uid"], month)


@app.post("/budgets", tags=["budgets"])
def save_budget(payload: BudgetRequest, identity: dict = Depends(current_identity)):
    try:
        return create_budget(identity["uid"], payload.category, payload.month, payload.amount)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@app.delete("/budgets/{budget_id}", status_code=204, tags=["budgets"])
def remove_budget(budget_id: int, identity: dict = Depends(current_identity)):
    if not delete_budget(identity["uid"], budget_id):
        raise HTTPException(status_code=404, detail="Budget not found")


@app.get("/recurring", tags=["recurring"])
def recurring_rules(identity: dict = Depends(current_identity)):
    return list_recurring(identity["uid"])


@app.post("/recurring", status_code=201, tags=["recurring"])
def add_recurring(payload: RecurringRequest, identity: dict = Depends(current_identity)):
    return create_recurring(identity["uid"], payload.title, payload.amount, payload.category, payload.cadence, payload.start_date)


@app.delete("/recurring/{rule_id}", status_code=204, tags=["recurring"])
def remove_recurring(rule_id: int, identity: dict = Depends(current_identity)):
    if not delete_recurring(identity["uid"], rule_id):
        raise HTTPException(status_code=404, detail="Recurring rule not found")


def _fallback_insight(metrics: dict) -> str:
    if not metrics["spent"]:
        return "No expenses are recorded this month yet. Add expenses to get a personalized summary."
    text = f"You have spent ₹{metrics['spent']:.2f} this month."
    if metrics["categories"]:
        top = metrics["categories"][0]
        text += f" Your highest category is {top['category']} at ₹{top['amount']:.2f}."
    if metrics["change_percent"] is not None:
        text += f" Spending is {abs(metrics['change_percent']):.1f}% {'higher' if metrics['change_percent'] >= 0 else 'lower'} than last month."
    return text


@app.get("/insights", tags=["reports"])
def insights(identity: dict = Depends(current_identity)):
    metrics = spending_metrics(identity["uid"])
    try:
        summary = assistant.summarize_insights(metrics)
        source = "ai"
    except (httpx.HTTPError, KeyError, ValueError):
        summary = _fallback_insight(metrics)
        source = "calculated"
    return {"metrics": metrics, "summary": summary, "summary_source": source}


@app.post("/receipts/scan", tags=["receipts"])
async def scan_receipt(request: Request, _identity: dict = Depends(current_identity)):
    if not request.headers.get("content-type", "").startswith("image/"):
        raise HTTPException(status_code=415, detail="Upload a PNG or JPEG receipt image")
    image_bytes = await request.body()
    if not image_bytes or len(image_bytes) > 8 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="Image must be present and 8 MB or smaller")
    try:
        from PIL import Image, ImageEnhance, ImageOps
        import pytesseract
        tesseract_cmd = os.getenv("TESSERACT_CMD") or shutil.which("tesseract")
        if not tesseract_cmd and os.name == "nt":
            tesseract_cmd = next((path for path in (
                r"C:\Program Files\Tesseract-OCR\tesseract.exe",
                r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            ) if os.path.isfile(path)), None)
        if tesseract_cmd:
            pytesseract.pytesseract.tesseract_cmd = tesseract_cmd
        else:
            raise HTTPException(status_code=503, detail="Receipt scanning needs the Tesseract OCR engine")
        image = ImageOps.exif_transpose(Image.open(io.BytesIO(image_bytes))).convert("L")
        if image.width < 1600:
            scale = min(3, 1600 / image.width)
            image = image.resize((int(image.width * scale), int(image.height * scale)))
        image = ImageOps.autocontrast(ImageEnhance.Contrast(image).enhance(1.6))
        # Receipts often have sparse columns; compare block and sparse-text layouts.
        candidates = [
            pytesseract.image_to_string(image, config="--psm 6", timeout=20),
            pytesseract.image_to_string(image, config="--psm 11", timeout=20),
        ]
        text = max(candidates, key=lambda candidate: len(candidate.strip()))
    except HTTPException:
        raise
    except ImportError:
        raise HTTPException(status_code=503, detail="Receipt scanning needs Pillow, pytesseract, and the Tesseract OCR engine")
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Could not read this receipt image: {exc}")
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines() if line.strip()]
    amount = None
    money_pattern = r"(?<!\d)(\d{1,7}(?:,\d{3})*(?:\.\d{1,2})?)(?!\d)"
    # Prefer invoice-level totals, then tax-inclusive item totals. These avoid
    # accidentally reading the quantity from a table's TOTAL row as the amount.
    total_labels = (
        r"net\s+invoice\s+(?:amt|amount)", r"total\s+invoice\s+amount",
        r"net\s+invoice\s+amt\.?", r"grand\s+total", r"total\s+(?:due|payable)",
        r"amount\s+due", r"amount\s+payable", r"(?:amount|amt)\s+incl\.?\s*gst",
        r"net\s+total", r"total",
    )
    for label in total_labels:
        for line in lines:
            if re.match(r"^\s*" + label + r"\b", line, re.I):
                values = re.findall(money_pattern, line)
                if values:
                    amount = float(values[-1].replace(",", ""))
                    break
        if amount is not None:
            break
    if amount is None:
        # Some OCR output puts the label and amount on separate lines or inline.
        inline_total_labels = (
            r"net\s+invoice\s+(?:amt|amount)", r"total\s+invoice\s+amount",
            r"(?:amount|amt)\s+incl\.?\s*gst", r"grand\s+total",
            r"total\s+(?:due|payable)", r"amount\s+(?:due|payable)", r"net\s+total",
        )
        for label in inline_total_labels:
            match = re.search(
                r"(?<![\w])" + label + r"(?![\w])\s*[:\-]?\s*(?:₹|INR|Rs\.?|\$)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
                text, re.I,
            )
            if match:
                amount = float(match.group(1).replace(",", ""))
                break
    if amount is None:
        values = re.findall(money_pattern, text)
        amount = max((float(value.replace(",", "")) for value in values), default=0)
    receipt_date = None
    for pattern, formats in (
        (r"\b(\d{4}-\d{1,2}-\d{1,2})\b", ("%Y-%m-%d",)),
        (r"\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b", ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%m/%d/%Y", "%m-%d-%Y")),
        (r"\b(\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4})\b", ("%d %b %Y", "%d %B %Y")),
    ):
        match = re.search(pattern, text)
        if not match:
            continue
        for fmt in formats:
            try:
                receipt_date = datetime.strptime(match.group(1), fmt).date().isoformat()
                break
            except ValueError:
                pass
        if receipt_date:
            break
    receipt_date = receipt_date or date.today().isoformat()
    # Prefer a merchant's legal/brand line. OCR can also see browser tabs or the
    # tracker footer in screenshots, so never treat our own UI as the merchant.
    brand = re.search(
        r"^\s*([A-Z][A-Z0-9&'-]{1,})\s+(?:APPAREL|CLOTHING|FASHION|STORES?|RETAIL)\b",
        text, re.I | re.M,
    )
    ignored_merchant = re.compile(
        r"receipt|invoice|tax|bill|date|time|phone|www|https?|gst|cashier|thank you|github|search|browser|\bchat\b|"
        r"smart\s+expense\s+tracker|dashboard|overview|transactions|reports|ai\s+assistant|copyright|"
        r"token|bill_no|invoice_no|[?&=]|[A-Za-z0-9_-]{18,}",
        re.I,
    )
    merchant = brand.group(1).strip() if brand else next((
        re.sub(r"^[©®™\s]+", "", line).strip() for line in lines[:80]
        if len(line) >= 4 and len(re.findall(r"[A-Za-z]", line)) >= 3 and not ignored_merchant.search(line)
        and not re.search(r"\d{4,}|^\d|https?://", line, re.I)
    ), "Receipt")
    searchable = " ".join(lines).lower()
    categories = (
        ("Shirt", ("shirt", "t-shirt", "tshirt", "tee")),
        ("Groceries", ("grocery", "supermarket", "mart", "vegetable", "milk", "bakery")),
        ("Food", ("restaurant", "cafe", "coffee", "pizza", "food", "diner")),
        ("Transport", ("fuel", "petrol", "diesel", "uber", "ola", "taxi", "metro")),
        ("Shopping", ("clothing", "apparel", "fashion", "retail", "store")),
        ("Healthcare", ("pharmacy", "medical", "clinic", "hospital")),
        ("Utilities", ("electricity", "water bill", "broadband", "internet")),
    )
    category = next((name for name, words in categories if any(word in searchable for word in words)), "Other")
    return {"title": merchant[:200], "amount": amount, "category": category, "date": receipt_date,
            "extracted_text": text[:3000], "needs_review": True}


@app.get("/assistant/status", tags=["assistant"])
def assistant_status():
    groq_configured = bool(assistant.GROQ_API_KEY)
    ollama_configured = False
    if not groq_configured:
        try:
            response = httpx.get(f"{assistant.OLLAMA_HOST}/api/tags", timeout=1.5)
            response.raise_for_status()
            installed = response.json().get("models", [])
            requested = assistant.OLLAMA_MODEL.split(":", 1)[0]
            ollama_configured = any(model.get("name", "").split(":", 1)[0] == requested for model in installed)
        except (httpx.HTTPError, ValueError):
            pass
    return {"groq_configured": groq_configured, "ollama_configured": ollama_configured,
            "assistant_available": groq_configured or ollama_configured}


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=500)


@app.post("/assistant/chat", tags=["assistant"])
def assistant_chat(payload: ChatRequest, store: SQLiteExpenseStore = Depends(current_store)):
    try:
        return assistant.chat(store, payload.message.strip())
    except (httpx.ConnectError, httpx.TimeoutException):
        raise HTTPException(status_code=503, detail="LLM not reachable. Start Ollama and ensure the configured model is installed.")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(status_code=502, detail=f"LLM error: {exc.response.status_code}")


@app.get("/docs-info", include_in_schema=False)
def app_info():
    return {"database": os.path.basename(DB_PATH), "storage": "SQLite"}

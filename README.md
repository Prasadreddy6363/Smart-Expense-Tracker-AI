# Smart Expense Tracker

A personal finance app with password accounts, a FastAPI REST API, SQLite persistence, an HTML/CSS/JavaScript interface, reports, and an optional local/cloud LLM assistant.

## Features

- Password-based registration and sign-in with PBKDF2 password hashes and signed HttpOnly sessions.
- User-scoped expenses with create, edit, search, filter, totals, and delete operations.
- SQLite persistence with amounts stored as integer paise. Existing `data/expenses_<username>.json` files are imported once on first startup and retained as backups. Legacy accounts can claim their existing username when setting a password for the first time.
- Monthly category budgets with actual spend, remaining balance, and overspending indicators.
- Weekly, monthly, and yearly recurring expense rules. Due entries are materialized automatically when the user's expense list, totals, or report is requested.
- Monthly spending chart, category totals, month-over-month comparison, largest expense, and an AI written spending summary when a model is available. A deterministic summary remains available without an LLM.
- CSV expense export and validated CSV import (up to 2,000 records per upload).
- Receipt image scanning that extracts likely merchant, total, and date into the expense form for review before saving.
- Natural-language expense entry and questions using Groq or local Ollama tool calling.
- OpenAPI docs at `/docs` and `/redoc`.

## Run locally

Python 3.10 or newer is required.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
python -m uvicorn src.main:app --host 127.0.0.1 --port 8000 --reload
```

Open <http://127.0.0.1:8000> and either create an account or sign in. API documentation is at <http://127.0.0.1:8000/docs>.

The app creates `data/expenses.sqlite3` automatically. Set `EXPENSE_DB_PATH` to choose another SQLite path. The first boot imports old per-user JSON files without deleting or modifying them.

## Optional AI assistant

For a local model, install Ollama, then run:

```powershell
ollama pull llama3.2
ollama serve
```

The app uses `OLLAMA_HOST` (default `http://localhost:11434`) and `OLLAMA_MODEL` (default `llama3.2`). Alternatively, set `GROQ_API_KEY` and optionally `GROQ_MODEL`. The LLM selects tools; Python validates inputs and computes totals.

## Optional receipt scanning

Install the Python dependencies from `requirements.txt` and install the Tesseract OCR engine on the host. On Windows, the app detects the default install folder; set `TESSERACT_CMD` if Tesseract is installed elsewhere. The service accepts PNG/JPEG images up to 8 MB. OCR results can be inaccurate, so the interface fills the expense form for the user to review before saving.

## Configuration

- `SESSION_SECRET`: stable, high-entropy secret used to sign login sessions. Set this in deployments so restarts do not invalidate sessions and tokens cannot be forged.
- `COOKIE_SECURE=1`: marks the session cookie secure when served over HTTPS. Set this on HTTPS deployments; leave unset for local HTTP development.
- `FRONTEND_ORIGINS`: comma-separated allowed cross-origin frontend URLs. The local defaults are `http://127.0.0.1:8000,http://localhost:8000`.
- `EXPENSE_DB_PATH`: optional path to the SQLite database. Put it on persistent storage for hosted deployments.
- `TESSERACT_CMD`: optional full path to the Tesseract executable when it is not on `PATH` or in the default Windows folder.
- `GROQ_API_KEY`, `GROQ_MODEL`, `OLLAMA_HOST`, `OLLAMA_MODEL`: optional assistant configuration.

## API overview

All account and data APIs require the session cookie created by registration or login.

| Method | Endpoint | Purpose |
|---|---|---|
| `POST` | `/auth/register` | Create account and sign in |
| `POST` | `/auth/login` | Sign in |
| `POST` | `/auth/logout` | End the browser session |
| `GET` | `/auth/me` | Current account |
| `GET`, `POST` | `/expenses` | List, filter, search, or add expenses |
| `GET`, `PUT`, `DELETE` | `/expenses/{id}` | Read, edit, or delete an expense |
| `GET` | `/expenses/totals/summary` | Overall and category totals |
| `GET` | `/expenses/trends` | Monthly report data |
| `GET`, `POST`, `DELETE` | `/budgets` | Manage monthly category limits |
| `GET`, `POST`, `DELETE` | `/recurring` | Manage recurring expense rules |
| `GET` | `/insights` | Metrics and AI/calculated insight |
| `GET` | `/expenses/export.csv` | Download expense CSV |
| `POST` | `/expenses/import.csv` | Import expense CSV |
| `POST` | `/receipts/scan` | Extract fields from a receipt image |
| `POST` | `/assistant/chat` | Natural language assistant |

## Production notes

Use HTTPS, set `SESSION_SECRET` and `COOKIE_SECURE=1`, keep secrets in the hosting provider's secret manager, configure `FRONTEND_ORIGINS` narrowly, and mount the database on persistent storage. The receipt scanner needs the operating-system Tesseract executable in addition to its Python packages. Recurring entries are generated lazily when data is requested; deployments that need exact scheduled delivery should use a background scheduler.

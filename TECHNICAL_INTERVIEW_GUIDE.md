# Smart Expense Tracker: Technical Interview Guide

This guide reflects the current implementation: password accounts, signed browser sessions, SQLite storage, budgets, recurring expenses, reports, CSV import/export, receipt OCR, and optional LLM features.

## Project summary

“I built a personal finance web app with a FastAPI backend and a lightweight HTML/CSS/JavaScript frontend. Users can manage expenses, budgets, and recurring items; import or export CSV; scan receipts into a reviewable form; and ask natural-language questions about spending. Passwords are hashed, sessions use signed HttpOnly cookies, and each database query is scoped to the signed-in user. SQLite stores currency as integer paise.”

## Topics to prepare

### API and Python

- FastAPI routes, dependency injection, request models, response models, OpenAPI docs, and HTTP status codes.
- Pydantic constraints and custom field validators.
- Cookie sessions, signed tokens, password hashing, and user-scoped authorization.
- SQLite connections, foreign keys, transactions, parameterized SQL, indexes, and schema initialization.
- CSV parsing and export, file-size limits, OCR inputs, async request bodies, and error handling.
- LLM tool calling, deterministic application-side validation, provider fallbacks, and prompt boundaries.

### Data model

`users` stores a normalized username and PBKDF2 salt/hash. `expenses` stores the user ID, title, `amount_cents`, category, date, and optional recurring-rule ID. `budgets` are unique per user/category/month. `recurring` stores a rule and next due date. Foreign keys cascade when a user is removed; an index supports user/date queries.

### Security

The browser receives a signed, seven-day session in an HttpOnly, SameSite=Lax cookie. Each private endpoint gets the user identity from the verified cookie and uses its internal ID in SQL predicates. The frontend does not select a user by an arbitrary header. Passwords use PBKDF2-HMAC-SHA256 with a random salt and constant-time comparison. Set a stable `SESSION_SECRET` in deployment and use `COOKIE_SECURE=1` over HTTPS.

Legacy JSON files are imported once and left in place as backups. Since the old username-only app had no proof of ownership, the first person to register a matching legacy username can set its initial password. Explain that this is a one-time migration limitation; do not describe legacy records as having been protected by the new password flow before migration.

### Persistence and money

Amounts are converted to integer paise for SQLite writes and summed as integers. API responses convert them back to rupee amounts. SQLite gives transactions and persistent storage on a single host; the Render configuration mounts a persistent disk at `/data`. For a multi-host service, PostgreSQL would be a better fit.

### Recurrence and budgets

Budget rows track a monthly limit by category. The budget query joins expenses from the same category and month to calculate spent, remaining, and percentage used. Recurring rules support weekly, monthly, and yearly cadence. When a user's expenses, totals, or report are requested, due entries are generated up to today. A unique index and a write transaction prevent duplicate generated occurrences.

### Reporting and AI

The trends endpoint returns month totals and category totals. Spending metrics are computed in SQL, including current and previous month comparison and the largest current-month expense. If Groq or Ollama is configured, the LLM summarizes these precomputed values; otherwise the API returns a deterministic summary. The chat assistant can call an allowlisted Python tool; it does not execute arbitrary code or calculate trusted totals by itself.

### CSV and receipts

CSV import checks for required columns, validates all rows with Pydantic, and limits uploads to 5 MB / 2,000 expenses. Export is scoped to the signed-in account. Receipt scanning accepts PNG/JPEG images up to 8 MB, uses Pillow and Tesseract OCR, and returns suggested values for the user to review before saving. OCR needs the Tesseract system engine and can misread amounts or dates.

## Common interview questions and answers

**1. Walk me through a request to add an expense.**

“The browser sends JSON with the expense fields and the session cookie is sent automatically. A FastAPI dependency verifies the signed session and returns the internal user ID. Pydantic validates the payload. The repository converts rupees to integer paise and inserts the row with that user ID. The response model returns the created expense.”

**2. How do you authenticate users?**

“Registration hashes a password with PBKDF2-HMAC-SHA256 and a random salt. On login, I recompute the hash and compare it in constant time. A successful login gets a signed, expiring session cookie marked HttpOnly and SameSite=Lax.”

**3. How do you isolate accounts?**

“The user ID comes from a verified session, not from a caller-provided username. Every query that reads or changes private data includes that user ID. Foreign keys associate expenses, budgets, and recurring rules with the owner.”

**4. Why SQLite?**

“It provides transactions, constraints, and indexes without requiring a separate database service. It works well for this single-instance project. For horizontally scaled application instances, I would move to PostgreSQL and use managed connection pooling.”

**5. Why store currency as integer paise?**

“Binary floating point cannot represent many decimal fractions exactly. Integer paise keeps addition and comparison exact for two-decimal currency. I convert to rupees only at the API boundary.”

**6. How do you handle existing JSON data?**

“On database initialization, each legacy per-user file is validated and imported once. A migration table records completed imports, and the original JSON files remain as backups. Legacy usernames have to set their first password during account registration.”

**7. How do you prevent duplicate recurring expenses?**

“Materialization uses a write transaction and a unique partial index on recurring rule plus scheduled date. Multiple requests therefore cannot insert the same due occurrence twice.”

**8. Are recurring charges created by a background job?**

“In this implementation they are materialized lazily when the user's expenses, totals, or trends are requested. That avoids a scheduler for this app, but it means a due item is recorded when the app is next used. For exact scheduled processing or notifications, I would add a background worker.”

**9. How are budgets calculated?**

“Each budget is unique per account, category, and month. A SQL join sums matching category expenses for that calendar month, then returns used amount, remaining amount, and percent of the limit.”

**10. What does the chart display?**

“The trends endpoint returns monthly totals for the recent 12 months. The browser draws those totals on a canvas and displays category totals separately. Reports are based on stored expense dates, not the date a record was entered.”

**11. How does the AI insight avoid invented totals?**

“The API computes metrics first and supplies those values to the model only for wording. If the model is unavailable, the same metrics are summarized with deterministic Python text. The model is not trusted to do arithmetic.”

**12. What does tool calling mean here?**

“The model can select a named operation and arguments from an allowlist. Python validates the arguments and calls the corresponding function using the current user's store. The model never receives direct database or shell access.”

**13. How does CSV import avoid partial bad data?**

“I parse the file, check the required headers, validate every row before inserting, and enforce size and row limits. The batch insert runs inside a SQLite transaction, so an insertion failure rolls the batch back.”

**14. What are the limits of receipt scanning?**

“Tesseract extracts text, and regular expressions estimate a total and ISO date. Receipts have varied layouts, so these guesses are not authoritative. I return `needs_review` and fill the form instead of automatically saving an expense.”

**15. How would you test this system?**

“I would cover account registration/login/logout, cookie rejection, cross-user access, expense validation and CRUD, budget calculations, recurring idempotency, migration behavior, CSV rollback, OCR error handling, and assistant tool validation. LLM calls should use scripted fakes so the tests remain deterministic.”

**16. What is your security posture?**

“Private endpoints require a signed cookie and SQL scopes every record by user ID. I configure explicit CORS origins, keep the session key in deployment secrets, and enable Secure cookies under HTTPS. I would add rate limiting, password reset flows, stronger audit logging, and CSRF protection as the app expands.”

**17. What would you improve next?**

“I would add a password reset flow, account recovery, a migration review screen for legacy JSON owners, and scheduled recurrence processing. For a larger deployment, I would migrate to PostgreSQL and add rate limits and audit events.”

## Short walkthrough

```text
Browser UI
  └─ signed HttpOnly session cookie
      └─ FastAPI dependency verifies session and resolves user ID
          ├─ SQLite repositories for expenses, budgets, recurring rules
          ├─ CSV import/export and receipt OCR
          └─ precomputed report metrics → optional LLM wording
```

## Key trade-offs to state clearly

- Legacy data from the username-only version had no established account ownership; first registration claims that username and assigns its password.
- Recurring expenses materialize on request, not on a background schedule.
- Receipt OCR needs both Python packages and the Tesseract engine, and its output requires human review.
- AI summaries fall back to calculated text when no provider is available.
- SQLite is appropriate for a single-host project; a multi-instance deployment should use a network database.
- Set a stable deployment session key or restarts will invalidate signed sessions.

# 🪙 Coinbook Core

[![CI](https://github.com/robertruben98/coinbook-core/actions/workflows/ci.yml/badge.svg)](https://github.com/robertruben98/coinbook-core/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.13%2B-blue)
![Django](https://img.shields.io/badge/Django-6.0-092E20?logo=django&logoColor=white)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

A high-integrity, multi-asset double-entry cryptocurrency transaction ledger and asynchronous blockchain reconciliation engine built with **Django 6.0**, **Django Ninja**, **PostgreSQL**, **Redis**, and **Celery**.

This project demonstrates senior-level backend architectural patterns in Python/Django applied to the cryptocurrency domain: handling high-precision decimals (up to 18 decimal places), concurrency safety, database locking, request idempotency, and asynchronous job scheduling.

> **90 tests · 98% branch coverage · Zero production secrets in codebase**

---

## 🚀 Key Features

| Feature | Implementation |
|---------|---------------|
| **Multi-Asset Double-Entry Bookkeeping** | Strict ledger (`Wallet` → `JournalEntry` → `Posting`). For every token symbol, debits must equal credits — no tokens created or destroyed. |
| **High-Precision Decimals** | `max_digits=36, decimal_places=18` — supports Wei-level granularity without floating-point drift. |
| **Concurrency Safety** | `select_for_update()` row-level locking with sorted wallet ID acquisition to prevent deadlocks. |
| **Idempotency Middleware** | Redis-backed distributed locking with UUIDv4 validation, response caching, and **fail-closed** safety for crypto transactions. |
| **Blockchain Reconciliation** | Celery Beat-scheduled tasks compare explorer transaction histories against local records, flagging amount mismatches, missing entries, and network discrepancies. |
| **Production-Ready API** | Django Ninja with OpenAPI docs, exception handlers, paginated list endpoints, and conditional docs URL (disabled in production). |
| **Docker Orchestration** | Multi-stage Dockerfile with Gunicorn, separate dev/prod compose files, healthchecks on all services, and Celery Beat scheduler. |

---

## 🏛️ Architecture

```mermaid
classDiagram
    class Wallet {
        +UUID id
        +String address
        +String network (Ethereum, Solana, etc.)
        +String symbol (ETH, USDC, SOL, etc.)
        +Decimal current_balance
    }
    class JournalEntry {
        +UUID id
        +DateTime timestamp
        +String description
        +String idempotency_key
        +Boolean reconciled
    }
    class Posting {
        +UUID id
        +JournalEntry journal_entry
        +Wallet wallet
        +Decimal amount
        +String entry_type (DEBIT, CREDIT)
    }
    JournalEntry "1" *-- "2..*" Posting : contains
    Wallet "1" *-- "*" Posting : records
```

### Multi-Asset Swap Example (1 ETH → 3000 USDC)

| # | Wallet | Amount | Type | Token |
|---|--------|--------|------|-------|
| 1 | User A (ETH) | 1.0 | CREDIT | ETH |
| 2 | Liquidity Pool (ETH) | 1.0 | DEBIT | ETH |
| 3 | Liquidity Pool (USDC) | 3000.0 | CREDIT | USDC |
| 4 | User A (USDC) | 3000.0 | DEBIT | USDC |

*Sum of ETH debits/credits = 0. Sum of USDC debits/credits = 0. Balance holds.*

---

## 🛠️ Getting Started

### Prerequisites

- Python 3.13+ with [uv](https://github.com/astral-sh/uv) installed
- Docker with Compose (for full stack)

### Quick Start (Development)

```bash
# Clone and install
git clone https://github.com/robertruben98/coinbook-core.git
cd coinbook-core
cp .env.example .env
uv sync

# Run tests (no Docker needed — uses SQLite in-memory)
make test

# Run with coverage
make coverage

# Start full stack (PostgreSQL + Redis + Django + Celery + Celery Beat)
make up
```

The API docs will be available at `http://localhost:8000/api/docs/`.

### Production Deployment

```bash
# Generate a secure secret key
make secret-key

# Configure .env with production values
cp .env.example .env
# Edit .env: set DEBUG=False, SECRET_KEY=<generated>, ALLOWED_HOSTS=yourdomain.com, etc.

# Deploy
make prod
```

---

## 📡 API Endpoints

| Method | Endpoint | Description |
|--------|----------|-------------|
| `POST` | `/api/wallets` | Create a new wallet |
| `GET` | `/api/wallets` | List all wallets (paginated) |
| `GET` | `/api/wallets/{id}` | Get wallet details |
| `POST` | `/api/transactions` | Create a double-entry transaction |
| `GET` | `/api/transactions` | List journal entries (paginated) |
| `GET` | `/api/health` | Health check |

All mutation endpoints support an optional `Idempotency-Key` header (UUIDv4) for safe retries.

---

## 📂 Project Structure

```
coinbook-core/
├── config/
│   ├── settings.py          # Django settings with env validation & Celery config
│   ├── celery.py            # Celery app configuration
│   ├── urls.py              # URL routing
│   └── wsgi.py              # WSGI entrypoint (Gunicorn)
├── vault/
│   ├── models.py            # Wallet, JournalEntry, Posting — with managers & constraints
│   ├── api.py               # Django Ninja endpoints, schemas, exception handlers
│   ├── middleware.py         # Redis-backed idempotency middleware (fail-closed)
│   ├── tasks.py             # Celery tasks: reconciliation, mock explorer, scheduler
│   ├── test_vault.py        # Core model & double-entry tests
│   ├── test_middleware.py   # Idempotency middleware tests
│   ├── test_reconciliation.py # Blockchain reconciliation tests
│   ├── test_api_docs.py     # API documentation & endpoint tests
│   ├── test_health_and_env.py # Health check & environment validation tests
│   └── test_coverage.py     # Edge case coverage suite
├── compose.yaml             # Development Docker Compose
├── compose.prod.yaml        # Production Docker Compose (env_file, Gunicorn)
├── Dockerfile               # Multi-stage build with non-root user & Gunicorn
├── Makefile                 # Developer convenience commands
├── .env.example             # Environment variable template
├── pyproject.toml           # Package config (uv)
└── pytest.ini               # Pytest configuration
```

---

## 🧪 Testing

```bash
# Run full suite (88 tests)
make test

# Run with branch coverage report
make coverage
# Output: 98% branch coverage across vault/ and config/
```

Tests run in-memory using SQLite — no Docker, PostgreSQL, or Redis needed.

---

## ⚙️ Advanced Django Patterns Demonstrated

- **`transaction.atomic()` + `select_for_update()`** — row-level locking with deadlock prevention via sorted wallet acquisition
- **Custom Model Managers** — `WalletManager.get_and_lock()`, `JournalEntryManager.create_entry()` with multi-asset double-entry validation
- **Database Constraints** — `CheckConstraint`, `UniqueConstraint` at the DB level for data integrity
- **Custom Middleware** — Redis-backed distributed idempotency with fail-closed semantics
- **Celery Beat Scheduling** — periodic blockchain reconciliation with configurable retry behavior
- **Django Ninja** — type-safe APIs with Pydantic schemas, OpenAPI docs, and global exception handlers
- **Environment Validation** — startup checks that prevent insecure configurations in production

---

## 📜 License

MIT License — see [LICENSE](LICENSE) for details.

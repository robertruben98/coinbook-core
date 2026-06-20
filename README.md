# 🪙 Coinbook Core & Blockchain Reconciliation Engine

A high-integrity, multi-asset double-entry cryptocurrency transaction ledger and asynchronous blockchain reconciliation engine built with **Django 6.0**, **PostgreSQL**, **Redis**, and **Celery**.

This project demonstrates senior-level backend architectural patterns in Python/Django applied to the cryptocurrency domain: handling high-precision decimals (up to 18 decimal places), concurrency safety, database locking, request idempotency, and asynchronous tasks.

---

## 🚀 Key Features Demonstrated

1.  **Multi-Asset Double-Entry Bookkeeping:** Implements a strict ledger structure (`Wallet`, `JournalEntry`, `Posting`). Enforces that for every token symbol (`ETH`, `USDC`, `BTC`, etc.) involved in a `JournalEntry` (e.g. transfer, multi-token swap/trade), the sum of debits (token deposits) must exactly equal the sum of credits (token withdrawals), guaranteeing no tokens are created or destroyed.
2.  **High-Precision Token Balances:** Uses PostgreSQL decimal structures (`max_digits=36`, `decimal_places=18`) to natively and accurately support token decimal granularities (such as ETH Wei values) without floating-point inaccuracies.
3.  **Concurrency & Lock Safety (`select_for_update`):** Enforces row-level locking on wallets during transaction execution. Locks are acquired on wallets sorted by ID to prevent deadlocks under heavy concurrent API loads.
4.  **Atomic Updates (`F` Expressions):** Updates balances directly in the database to prevent write-skew and race conditions.
5.  **Distributed Request Idempotency (Redis Middleware):** Custom middleware locks request paths in Redis during transaction writes, preventing double spending or duplicate postings during client/network retries.
6.  **Modern Type-Safe APIs (Django Ninja):** Exposes clean, tipado-driven endpoints via Django Ninja using Pydantic schemas.
7.  **Asynchronous Blockchain Reconciliation (Celery):** An asynchronous job processes block explorer transaction batches (e.g. Etherscan/Solscan history) and reconciles them against Coinbook's internal database record (matching blockchain `tx_hash` against `idempotency_key`), flagging discrepancies.

---

## 🏛️ System Architecture & Models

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

### Multi-Asset Swap Example (1 ETH for 3000 USDC):
*   **Posting 1:** Billetera Usuario A (ETH): -1.0 ETH (CREDIT)
*   **Posting 2:** Billetera Liquidity Pool (ETH): +1.0 ETH (DEBIT)
*   **Posting 3:** Billetera Liquidity Pool (USDC): -3000.0 USDC (CREDIT)
*   **Posting 4:** Billetera Usuario A (USDC): +3000.0 USDC (DEBIT)

*Result: Sum of ETH debits/credits is 0. Sum of USDC debits/credits is 0. Balance holds.*

---

## 🛠️ Getting Started

### Prerequisites

*   Python 3.12+ (with [uv](https://github.com/astral-sh/uv) installed)
*   Docker with Compose

### Local Development

1.  Clone the repository and sync virtual environment using `uv`:
    ```bash
    uv sync
    ```
2.  Start the Docker container suite (PostgreSQL, Redis, Web App, Celery worker):
    ```bash
    docker compose up --build
    ```
    The web API OpenAPI docs will be available at `http://localhost:8000/api/docs`.

### Running Tests

Tests run in-memory using an automatic SQLite database fallback, allowing you to run the test suite instantly without starting PostgreSQL or Redis:

```bash
uv run pytest
```

---

## 📂 Project Structure

```
coinbook-core/
├── config/                  # Django project settings, urls, celery worker config
├── vault/
│   ├── migrations/          # Database schema migrations
│   ├── api.py               # Django Ninja API schemas and endpoint views
│   ├── middleware.py        # Redis-backed idempotency middleware
│   ├── models.py            # Wallet, JournalEntry, and Posting database models & validations
│   ├── tasks.py             # Celery tasks (Blockchain reconciliation jobs)
│   └── test_vault.py        # Comprehensive pytest suite
├── compose.yaml             # Docker Compose configuration
├── Dockerfile               # Multi-stage production-ready Dockerfile
├── pytest.ini               # Pytest configuration
└── pyproject.toml           # Package and dependency configuration via uv
```

from typing import List, Optional
from uuid import UUID
from decimal import Decimal
from math import ceil

from ninja import NinjaAPI, Schema, Header, Query
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError, connection
from django.shortcuts import get_object_or_404
from django.http import Http404

from .models import Wallet, JournalEntry, Posting, EntryType

# --- API Initialization with OpenAPI customization ---

api = NinjaAPI(
    title="Coinbook API",
    version="1.0.0",
    description=(
        "Double-entry multi-asset crypto wallet and transaction engine.\n\n"
        "## Authentication\n"
        "All endpoints currently operate without authentication (development mode).\n\n"
        "## Idempotency\n"
        "Mutation endpoints (`POST`, `PUT`, `PATCH`) support an optional `Idempotency-Key` "
        "header (UUIDv4 format) for safe retries. When provided, the server guarantees "
        "at-most-once processing via Redis-backed locking.\n\n"
        "## Double-Entry Accounting\n"
        "Transactions follow strict double-entry bookkeeping rules: for each token symbol, "
        "total debits must equal total credits."
    ),
    docs_url="/docs/" if getattr(settings, "DEBUG", False) else None,
)


# --- Schemas ---

class WalletIn(Schema):
    address: str
    network: str
    symbol: str


class WalletOut(Schema):
    id: UUID
    address: str
    network: str
    symbol: str
    current_balance: Decimal


class PostingIn(Schema):
    wallet_id: UUID
    amount: Decimal
    entry_type: EntryType


class PostingOut(Schema):
    id: UUID
    wallet_id: UUID
    amount: Decimal
    entry_type: EntryType


class JournalEntryIn(Schema):
    description: str
    postings: List[PostingIn]


class JournalEntryOut(Schema):
    id: UUID
    timestamp: str
    description: str
    postings: List[PostingOut]


class ErrorMessage(Schema):
    error: str


class PaginatedWalletOut(Schema):
    count: int
    page: int
    page_size: int
    total_pages: int
    results: List[WalletOut]


class PaginatedJournalEntryOut(Schema):
    count: int
    page: int
    page_size: int
    total_pages: int
    results: List[JournalEntryOut]


# --- Exception Handlers ---

@api.exception_handler(ValidationError)
def handle_validation_error(request, exc):
    message = exc.message if hasattr(exc, "message") else str(exc)
    return api.create_response(request, {"error": message}, status=400)


@api.exception_handler(IntegrityError)
def handle_integrity_error(request, exc):
    error_str = str(exc)
    if "idempotency_key" in error_str:
        return api.create_response(
            request,
            {"error": "A transaction with this idempotency key already exists."},
            status=409,
        )
    return api.create_response(
        request, {"error": f"Integrity error: {error_str}"}, status=400
    )


@api.exception_handler(Wallet.DoesNotExist)
def handle_wallet_not_found(request, exc):
    return api.create_response(
        request,
        {"error": "One or more wallets in the postings do not exist."},
        status=404,
    )


# --- Endpoints ---

@api.post("/wallets", response={201: WalletOut}, tags=["Wallets"],
          summary="Create a new wallet",
          description="Register a new wallet for a given address, network, and token symbol.")
def create_wallet(request, data: WalletIn):
    wallet = Wallet.objects.create(
        address=data.address,
        network=data.network,
        symbol=data.symbol,
    )
    return 201, wallet


@api.get("/wallets", response=PaginatedWalletOut, tags=["Wallets"],
         summary="List all wallets",
         description="Retrieve a paginated list of all registered wallets.")
def list_wallets(request, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    qs = Wallet.objects.all().order_by("created_at")
    total = qs.count()
    total_pages = max(1, ceil(total / page_size))
    offset = (page - 1) * page_size
    wallets = list(qs[offset : offset + page_size])
    return PaginatedWalletOut(
        count=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        results=wallets,
    )


@api.get("/wallets/{wallet_id}", response={200: WalletOut, 404: ErrorMessage}, tags=["Wallets"],
         summary="Get a wallet by ID",
         description="Retrieve details and current balance for a specific wallet.")
def get_wallet(request, wallet_id: UUID):
    wallet = get_object_or_404(Wallet, id=wallet_id)
    return 200, wallet


@api.post(
    "/transactions",
    response={201: JournalEntryOut},
    tags=["Transactions"],
    summary="Create a double-entry transaction",
    description=(
        "Create a new journal entry with balanced postings. "
        "Supports an optional `Idempotency-Key` header (UUIDv4) for safe retries."
    ),
    openapi_extra={
        "parameters": [
            {
                "name": "Idempotency-Key",
                "in": "header",
                "required": False,
                "description": (
                    "Optional UUIDv4 idempotency key for safe request retries. "
                    "When provided, the server guarantees at-most-once processing."
                ),
                "schema": {
                    "type": "string",
                    "format": "uuid",
                    "example": "550e8400-e29b-41d4-a716-446655440000",
                },
            }
        ]
    },
)
def create_transaction(request, data: JournalEntryIn):
    idempotency_key = request.headers.get("Idempotency-Key")

    postings_data = [
        {
            "wallet_id": p.wallet_id,
            "amount": p.amount,
            "entry_type": p.entry_type,
        }
        for p in data.postings
    ]

    entry = JournalEntry.objects.create_entry(
        description=data.description,
        postings_data=postings_data,
        idempotency_key=idempotency_key,
    )

    response_postings = [
        PostingOut(
            id=p.id,
            wallet_id=p.wallet_id,
            amount=p.amount,
            entry_type=p.entry_type,
        )
        for p in entry.postings.all()
    ]

    return 201, JournalEntryOut(
        id=entry.id,
        timestamp=entry.timestamp.isoformat(),
        description=entry.description,
        postings=response_postings,
    )


@api.get("/transactions", response=PaginatedJournalEntryOut, tags=["Transactions"],
         summary="List journal entries",
         description="Retrieve a paginated list of all journal entries with their postings.")
def list_transactions(request, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100)):
    qs = JournalEntry.objects.all().order_by("-timestamp")
    total = qs.count()
    total_pages = max(1, ceil(total / page_size))
    offset = (page - 1) * page_size
    entries = list(qs.prefetch_related("postings")[offset : offset + page_size])

    results = []
    for entry in entries:
        postings = [
            PostingOut(
                id=p.id,
                wallet_id=p.wallet_id,
                amount=p.amount,
                entry_type=p.entry_type,
            )
            for p in entry.postings.all()
        ]
        results.append(
            JournalEntryOut(
                id=entry.id,
                timestamp=entry.timestamp.isoformat(),
                description=entry.description,
                postings=postings,
            )
        )

    return PaginatedJournalEntryOut(
        count=total,
        page=page,
        page_size=page_size,
        total_pages=total_pages,
        results=results,
    )


@api.get("/health", response={200: dict, 500: dict}, tags=["Operations"],
         summary="Health check",
         description="Returns the health status of the API and its database connection.")
def health_check(request):
    try:
        connection.ensure_connection()
    except Exception as e:
        return 500, {"status": "unhealthy", "error": str(e)}
    return 200, {"status": "ok"}

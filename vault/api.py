from typing import List
from uuid import UUID
from decimal import Decimal
from ninja import NinjaAPI, Schema
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError, connection
from django.shortcuts import get_object_or_404
from .models import Wallet, JournalEntry, Posting, EntryType

api = NinjaAPI(
    title="Coinbook API",
    version="1.0.0",
    description="Double-entry multi-asset crypto wallet and transaction engine."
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

# --- Endpoints ---

@api.post("/wallets", response={201: WalletOut, 400: ErrorMessage})
def create_wallet(request, data: WalletIn):
    try:
        wallet = Wallet.objects.create(
            address=data.address,
            network=data.network,
            symbol=data.symbol
        )
        return 201, wallet
    except IntegrityError:
        return 400, {"error": "A wallet with this address, network, and symbol already exists."}
    except Exception as e:
        return 400, {"error": str(e)}

@api.get("/wallets/{wallet_id}", response={200: WalletOut, 404: ErrorMessage})
def get_wallet(request, wallet_id: UUID):
    wallet = get_object_or_404(Wallet, id=wallet_id)
    return 200, wallet

@api.post("/transactions", response={201: JournalEntryOut, 400: ErrorMessage, 409: ErrorMessage})
def create_transaction(request, data: JournalEntryIn):
    idempotency_key = request.headers.get('Idempotency-Key')

    postings_data = [
        {
            'wallet_id': p.wallet_id,
            'amount': p.amount,
            'entry_type': p.entry_type
        }
        for p in data.postings
    ]

    try:
        entry = JournalEntry.objects.create_entry(
            description=data.description,
            postings_data=postings_data,
            idempotency_key=idempotency_key
        )
        
        response_postings = [
            PostingOut(
                id=p.id,
                wallet_id=p.wallet_id,
                amount=p.amount,
                entry_type=p.entry_type
            )
            for p in entry.postings.all()
        ]
        
        return 201, JournalEntryOut(
            id=entry.id,
            timestamp=entry.timestamp.isoformat(),
            description=entry.description,
            postings=response_postings
        )

    except ValidationError as e:
        return 400, {"error": e.message if hasattr(e, 'message') else str(e)}
    except IntegrityError as e:
        if 'idempotency_key' in str(e):
            return 409, {"error": "A transaction with this idempotency key already exists."}
        return 400, {"error": f"Integrity error: {str(e)}"}
    except Wallet.DoesNotExist:
        return 400, {"error": "One or more wallets in the postings do not exist."}
    except Exception as e:
        return 400, {"error": f"Unexpected error: {str(e)}"}

@api.get("/health", response={200: dict, 500: dict})
def health_check(request):
    try:
        connection.ensure_connection()
    except Exception as e:
        return 500, {"status": "unhealthy", "error": str(e)}
    return 200, {"status": "ok"}

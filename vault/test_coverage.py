"""
ISSUE-6: Comprehensive test coverage suite.

Targets all previously uncovered lines across:
  - vault/models.py  (lines 78, 85-90, 102, 122, 124, 147, 214, 240)
  - vault/middleware.py  (lines 94-97, 135-145)
  - vault/tasks.py  (lines 28, 136-138, 153-154, 164-166, 174-176)
  - vault/api.py  (lines 109, 121, 164-165)
  - config/settings.py  (line 27)
"""

import json
import uuid
import pytest
from decimal import Decimal
from unittest.mock import patch, MagicMock, PropertyMock

import redis
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory

from vault.models import Wallet, JournalEntry, Posting, EntryType
from vault.middleware import IdempotencyMiddleware
from vault.tasks import (
    reconcile_blockchain_transactions,
    reconcile_wallet_task,
    perform_reconciliation,
    mock_fetch_explorer_transactions,
    MOCK_EXPLORER_REGISTRY,
    TransientExplorerError,
)
from config.settings import check_environment


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class MockRedis:
    """In-memory Redis mock reused from test_middleware.py pattern."""

    def __init__(self):
        self.store = {}
        self.set_fail = False
        self.delete_fail = False

    def set(self, name, value, ex=None, px=None, nx=False, xx=False, keepttl=False):
        if self.set_fail:
            raise redis.RedisError("set failed")
        if nx and name in self.store:
            return False
        self.store[name] = str(value)
        return True

    def get(self, name):
        return self.store.get(name)

    def delete(self, *names):
        if self.delete_fail:
            raise redis.RedisError("delete failed")
        count = 0
        for name in names:
            if name in self.store:
                del self.store[name]
                count += 1
        return count


@pytest.fixture
def mock_redis_client(mocker):
    client = MockRedis()
    mocker.patch('redis.Redis.from_url', return_value=client)
    return client


@pytest.fixture(autouse=True)
def _clean_registry():
    MOCK_EXPLORER_REGISTRY.clear()
    yield
    MOCK_EXPLORER_REGISTRY.clear()


# ===========================================================================
# 1. Models — __str__ methods
# ===========================================================================

@pytest.mark.django_db
class TestModelStrMethods:
    """Cover Wallet.__str__ (line 78), JournalEntry.__str__ (214), Posting.__str__ (240)."""

    def test_wallet_str(self):
        w = Wallet.objects.create(address="0xAbcdef1234", network="Ethereum", symbol="ETH")
        s = str(w)
        assert "Ethereum" in s
        assert "0xAbcdef12" in s  # first 10 chars
        assert "ETH" in s
        assert "Balance:" in s

    def test_journal_entry_str(self):
        je = JournalEntry.objects.create(description="Test entry")
        s = str(je)
        assert str(je.id) in s
        assert "Test entry" in s
        assert "Entry" in s

    def test_posting_str(self):
        w = Wallet.objects.create(address="0xAliceAddr", network="Ethereum", symbol="ETH")
        je = JournalEntry.objects.create(description="Posting str test")
        p = Posting.objects.create(
            journal_entry=je, wallet=w,
            amount=Decimal("1.5"), entry_type=EntryType.DEBIT,
        )
        s = str(p)
        assert "DEBIT" in s
        assert "1.5" in s
        assert "0xAliceA" in s  # first 8 chars
        assert "ETH" in s


# ===========================================================================
# 2. Models — update_balance_from_postings (lines 85-90)
# ===========================================================================

@pytest.mark.django_db
class TestUpdateBalanceFromPostings:
    def test_recalculates_from_postings(self):
        w1 = Wallet.objects.create(address="0xRecalc1", network="Ethereum", symbol="ETH")
        w2 = Wallet.objects.create(address="0xRecalc2", network="Ethereum", symbol="ETH")

        JournalEntry.objects.create_entry(
            description="Transfer 5 ETH",
            postings_data=[
                {"wallet_id": w1.id, "amount": Decimal("5"), "entry_type": EntryType.DEBIT},
                {"wallet_id": w2.id, "amount": Decimal("5"), "entry_type": EntryType.CREDIT},
            ],
        )

        # Manually corrupt the balance
        w1.current_balance = Decimal("999")
        w1.save(update_fields=["current_balance"])

        result = w1.update_balance_from_postings()
        assert result == Decimal("5")
        w1.refresh_from_db()
        assert w1.current_balance == Decimal("5")


# ===========================================================================
# 3. Models — validation edge cases (lines 102, 122, 124, 147)
# ===========================================================================

@pytest.mark.django_db
class TestModelValidationEdgeCases:
    def test_empty_postings_data_raises(self):
        """Line 102: empty postings_data list."""
        with pytest.raises(ValidationError, match="at least one posting"):
            JournalEntry.objects.create_entry(
                description="No postings", postings_data=[]
            )

    def test_single_posting_raises(self):
        """Line 147: single posting validation ('at least two postings')."""
        w = Wallet.objects.create(address="0xSingle", network="Ethereum", symbol="ETH")
        with pytest.raises(ValidationError, match="at least two postings"):
            JournalEntry.objects.create_entry(
                description="Single posting",
                postings_data=[
                    {"wallet_id": w.id, "amount": Decimal("1"), "entry_type": EntryType.DEBIT},
                ],
            )

    @pytest.mark.django_db
    def test_unsupported_symbol_in_create_entry(self, settings):
        """Lines 121-122: wallet with unsupported symbol bypassing Wallet.clean
        (directly in JournalEntryManager validation).

        We create the wallet with FAKE in SUPPORTED_SYMBOLS so Wallet.clean() passes,
        then remove it from SUPPORTED_SYMBOLS before calling create_entry so the
        JournalEntryManager validation catches it.
        """
        settings.SUPPORTED_SYMBOLS = {'ETH', 'USDC', 'BTC', 'SOL', 'USDT', 'DAI', 'WBTC', 'FAKE'}
        settings.SUPPORTED_NETWORKS = {'Ethereum', 'Solana', 'Bitcoin', 'Tron', 'Arbitrum', 'Polygon', 'Optimism'}
        w = Wallet.objects.create(address="0xBadSym", network="Ethereum", symbol="FAKE")

        # Now remove FAKE from supported symbols so create_entry rejects it
        settings.SUPPORTED_SYMBOLS = {'ETH', 'USDC', 'BTC', 'SOL', 'USDT', 'DAI', 'WBTC'}

        with pytest.raises(ValidationError, match="Symbol 'FAKE' is not supported"):
            JournalEntry.objects.create_entry(
                description="Bad symbol",
                postings_data=[
                    {"wallet_id": w.id, "amount": Decimal("1"), "entry_type": EntryType.DEBIT},
                    {"wallet_id": w.id, "amount": Decimal("1"), "entry_type": EntryType.CREDIT},
                ],
            )

    @pytest.mark.django_db
    def test_unsupported_network_in_create_entry(self, settings):
        """Lines 123-124: wallet with unsupported network in JournalEntryManager."""
        settings.SUPPORTED_SYMBOLS = {'ETH', 'USDC', 'BTC', 'SOL', 'USDT', 'DAI', 'WBTC'}
        settings.SUPPORTED_NETWORKS = {'Ethereum', 'Solana', 'Bitcoin', 'Tron', 'Arbitrum', 'Polygon', 'Optimism', 'FakeNet'}
        w = Wallet.objects.create(address="0xBadNet", network="FakeNet", symbol="ETH")

        # Now remove FakeNet
        settings.SUPPORTED_NETWORKS = {'Ethereum', 'Solana', 'Bitcoin', 'Tron', 'Arbitrum', 'Polygon', 'Optimism'}

        with pytest.raises(ValidationError, match="Network 'FakeNet' is not supported"):
            JournalEntry.objects.create_entry(
                description="Bad network",
                postings_data=[
                    {"wallet_id": w.id, "amount": Decimal("1"), "entry_type": EntryType.DEBIT},
                    {"wallet_id": w.id, "amount": Decimal("1"), "entry_type": EntryType.CREDIT},
                ],
            )


# ===========================================================================
# 4. Middleware — corrupted cached response (lines 94-97)
# ===========================================================================

class TestMiddlewareCorruptedCache:
    def test_corrupted_json_in_cache_fallthrough(self, mock_redis_client):
        """Lines 94-97: JSONDecodeError when parsing cached response."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        # Store garbage JSON in cache key
        key = "idempotency:vault:/wallets:9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
        mock_redis_client.store[key] = "NOT VALID JSON {{{{"

        request = rf.post("/wallets", HTTP_IDEMPOTENCY_KEY="9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d")
        response = middleware.process_request(request)

        # Should fall through (return None) after deleting the corrupt key
        assert response is None
        assert key not in mock_redis_client.store

    def test_missing_key_in_cached_data(self, mock_redis_client):
        """Lines 94-97: KeyError when cached dict is missing 'content' or 'status'."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        key = "idempotency:vault:/wallets:9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
        mock_redis_client.store[key] = json.dumps({"wrong_key": "oops"})

        request = rf.post("/wallets", HTTP_IDEMPOTENCY_KEY="9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d")
        response = middleware.process_request(request)

        assert response is None
        assert key not in mock_redis_client.store

    def test_none_cached_value_causes_type_error(self, mock_redis_client):
        """Lines 94-97: TypeError when stored_value is None (key expired between check and load)."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        key = "idempotency:vault:/wallets:9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
        # Simulate: nx returns False (key exists), but get returns None (expired/race)
        mock_redis_client.store[key] = None  # json.loads(None) raises TypeError

        request = rf.post("/wallets", HTTP_IDEMPOTENCY_KEY="9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d")
        response = middleware.process_request(request)

        assert response is None


# ===========================================================================
# 5. Middleware — Redis error in process_response (lines 135-140)
# ===========================================================================

class TestMiddlewareProcessResponseRedisError:
    def test_redis_error_during_cache_write(self, mock_redis_client):
        """Lines 135-140: RedisError when caching the response body."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        request.idempotency_key = "idempotency:vault:/wallets:test-key"

        # Make set fail (cache write) but delete succeed (cleanup)
        mock_redis_client.set_fail = True
        response = HttpResponse("OK", status=200, content_type="application/json")

        result = middleware.process_response(request, response)
        assert result.status_code == 200
        # Key should have been cleaned up
        assert "idempotency:vault:/wallets:test-key" not in mock_redis_client.store

    def test_redis_error_during_cache_write_and_delete(self, mock_redis_client):
        """Lines 135-140: RedisError on both set AND delete (inner except passes)."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        request.idempotency_key = "idempotency:vault:/wallets:test-key"

        # Both set and delete fail
        mock_redis_client.set_fail = True
        mock_redis_client.delete_fail = True
        response = HttpResponse("OK", status=200, content_type="application/json")

        result = middleware.process_response(request, response)
        # Should still return the original response
        assert result.status_code == 200


# ===========================================================================
# 6. Middleware — non-cacheable status codes (lines 141-145)
# ===========================================================================

class TestMiddlewareNonCacheableStatus:
    def test_409_status_deletes_lock(self, mock_redis_client):
        """Lines 141-145: 409 response triggers lock deletion instead of caching."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        redis_key = "idempotency:vault:/wallets:test-key-409"
        request.idempotency_key = redis_key
        mock_redis_client.store[redis_key] = "IN_PROGRESS"

        response = HttpResponse("Conflict", status=409)
        result = middleware.process_response(request, response)

        assert result.status_code == 409
        assert redis_key not in mock_redis_client.store

    def test_429_status_deletes_lock(self, mock_redis_client):
        """Lines 141-145: 429 response triggers lock deletion."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        redis_key = "idempotency:vault:/wallets:test-key-429"
        request.idempotency_key = redis_key
        mock_redis_client.store[redis_key] = "IN_PROGRESS"

        response = HttpResponse("Too Many Requests", status=429)
        result = middleware.process_response(request, response)

        assert result.status_code == 429
        assert redis_key not in mock_redis_client.store

    def test_5xx_status_deletes_lock(self, mock_redis_client):
        """Lines 141-145: 500 response triggers lock deletion."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        redis_key = "idempotency:vault:/wallets:test-key-500"
        request.idempotency_key = redis_key
        mock_redis_client.store[redis_key] = "IN_PROGRESS"

        response = HttpResponse("Server Error", status=500)
        result = middleware.process_response(request, response)

        assert result.status_code == 500
        assert redis_key not in mock_redis_client.store

    def test_5xx_status_redis_error_on_delete(self, mock_redis_client):
        """Lines 144-145: RedisError when deleting lock for failed request."""
        middleware = IdempotencyMiddleware(lambda r: HttpResponse())
        rf = RequestFactory()

        request = rf.post("/wallets")
        redis_key = "idempotency:vault:/wallets:test-key-5xx-fail"
        request.idempotency_key = redis_key
        mock_redis_client.store[redis_key] = "IN_PROGRESS"
        mock_redis_client.delete_fail = True

        response = HttpResponse("Server Error", status=500)
        result = middleware.process_response(request, response)

        # Should still return the original response despite delete failure
        assert result.status_code == 500


# ===========================================================================
# 7. Tasks — MOCK_EXPLORER_REGISTRY raising exception (line 28)
# ===========================================================================

def test_mock_registry_raises_custom_exception():
    """Line 28: registry entry is an Exception instance -> raises it."""
    custom_exc = TransientExplorerError("Custom registry error")
    MOCK_EXPLORER_REGISTRY[("Ethereum", "0xCustom")] = custom_exc

    with pytest.raises(TransientExplorerError, match="Custom registry error"):
        mock_fetch_explorer_transactions("Ethereum", "0xCustom")


# ===========================================================================
# 8. Tasks — perform_reconciliation exception re-raise (lines 136-138)
# ===========================================================================

@pytest.mark.django_db
def test_perform_reconciliation_reraises_exception():
    """Lines 136-138: unexpected exception in perform_reconciliation is re-raised."""
    batch = [
        {
            "tx_hash": "tx_reraise",
            "amount": 1.0,
            "symbol": "ETH",
            "network": "Ethereum",
            "address": "0xAlice",
        }
    ]

    # Patch select_for_update().get() to raise an unexpected error
    with patch.object(
        JournalEntry.objects, "select_for_update",
        side_effect=RuntimeError("Unexpected DB error"),
    ):
        with pytest.raises(RuntimeError, match="Unexpected DB error"):
            perform_reconciliation(batch)


# ===========================================================================
# 9. Tasks — reconcile_blockchain_transactions retry (lines 153-154)
# ===========================================================================

@pytest.mark.django_db
def test_reconcile_blockchain_transactions_retry(mocker):
    """Lines 153-154: exception triggers self.retry."""
    mocker.patch(
        "vault.tasks.perform_reconciliation",
        side_effect=RuntimeError("DB failure"),
    )
    mock_retry = mocker.patch("vault.tasks.reconcile_blockchain_transactions.retry")
    mock_retry.side_effect = RuntimeError("Retry invoked")

    with pytest.raises(RuntimeError, match="Retry invoked"):
        reconcile_blockchain_transactions([{"tx_hash": "x"}])

    mock_retry.assert_called_once()


# ===========================================================================
# 10. Tasks — reconcile_wallet_task Wallet.DoesNotExist (lines 164-166)
# ===========================================================================

@pytest.mark.django_db
def test_reconcile_wallet_task_wallet_does_not_exist():
    """Lines 164-166: returns early when wallet ID doesn't exist."""
    fake_id = uuid.uuid4()
    result = reconcile_wallet_task(str(fake_id))
    assert result is None


# ===========================================================================
# 11. Tasks — reconcile_wallet_task generic Exception retry (lines 174-176)
# ===========================================================================

@pytest.mark.django_db
def test_reconcile_wallet_task_generic_exception_retry(mocker):
    """Lines 174-176: non-transient exception triggers self.retry."""
    wallet = Wallet.objects.create(address="0xGenericFail", network="Ethereum", symbol="ETH")

    MOCK_EXPLORER_REGISTRY[("Ethereum", "0xGenericFail")] = []
    mocker.patch(
        "vault.tasks.perform_reconciliation",
        side_effect=RuntimeError("Unexpected error"),
    )
    mock_retry = mocker.patch("vault.tasks.reconcile_wallet_task.retry")
    mock_retry.side_effect = RuntimeError("Retry invoked")

    with pytest.raises(RuntimeError, match="Retry invoked"):
        reconcile_wallet_task(str(wallet.id))

    mock_retry.assert_called_once()


# ===========================================================================
# 12. API — IntegrityError with idempotency_key (lines 108-113, 109)
# ===========================================================================

@pytest.mark.django_db
def test_api_integrity_error_idempotency_key_409():
    """Lines 108-113: IntegrityError containing 'idempotency_key' returns 409."""
    from ninja.testing import TestClient
    from vault.api import api

    client = TestClient(api)

    w1 = Wallet.objects.create(address="0xIdem1", network="Ethereum", symbol="ETH")
    w2 = Wallet.objects.create(address="0xIdem2", network="Ethereum", symbol="ETH")

    payload = {
        "description": "First tx",
        "postings": [
            {"wallet_id": str(w1.id), "amount": "1.0", "entry_type": "DEBIT"},
            {"wallet_id": str(w2.id), "amount": "1.0", "entry_type": "CREDIT"},
        ],
    }

    # First request succeeds
    resp1 = client.post(
        "/transactions",
        json=payload,
        headers={"Idempotency-Key": "550e8400-e29b-41d4-a716-446655440000"},
    )
    assert resp1.status_code == 201

    # Second request with same idempotency key triggers IntegrityError -> 409
    # We patch create_entry to raise IntegrityError with idempotency_key in the message
    with patch.object(
        JournalEntry.objects, "create_entry",
        side_effect=IntegrityError("UNIQUE constraint failed: vault_journalentry.idempotency_key"),
    ):
        resp2 = client.post(
            "/transactions",
            json=payload,
            headers={"Idempotency-Key": "550e8400-e29b-41d4-a716-446655440000"},
        )
        assert resp2.status_code == 409
        body = resp2.json()
        assert "idempotency key already exists" in body["error"]


# ===========================================================================
# 13. API — Wallet.DoesNotExist exception handler (lines 119-125)
# ===========================================================================

@pytest.mark.django_db
def test_api_wallet_does_not_exist_handler_404():
    """Lines 119-125: Wallet.DoesNotExist raised during transaction creation -> 404."""
    from ninja.testing import TestClient
    from vault.api import api

    client = TestClient(api)

    fake_id = str(uuid.uuid4())

    # Patch create_entry to raise Wallet.DoesNotExist directly
    with patch.object(
        JournalEntry.objects, "create_entry",
        side_effect=Wallet.DoesNotExist("Wallet not found"),
    ):
        resp = client.post(
            "/transactions",
            json={
                "description": "Ghost wallet",
                "postings": [
                    {"wallet_id": fake_id, "amount": "1.0", "entry_type": "DEBIT"},
                    {"wallet_id": fake_id, "amount": "1.0", "entry_type": "CREDIT"},
                ],
            },
        )
        assert resp.status_code == 404
        body = resp.json()
        assert "do not exist" in body["error"]


# ===========================================================================
# 14. API — get_wallet 404 (lines 164-165)
# ===========================================================================

@pytest.mark.django_db
def test_api_get_wallet_not_found_404():
    """Lines 164-165: GET /wallets/{id} with non-existent wallet returns 404."""
    from ninja.testing import TestClient
    from vault.api import api

    client = TestClient(api)
    fake_id = str(uuid.uuid4())

    resp = client.get(f"/wallets/{fake_id}")
    assert resp.status_code == 404


# ===========================================================================
# 15. config/settings.py — check_environment default path (line 27)
# ===========================================================================

def test_check_environment_defaults_to_os_environ():
    """Line 27: env_dict is None -> defaults to os.environ."""
    env = {
        "DATABASE_URL": "sqlite:///test.db",
        "REDIS_URL": "redis://localhost:6379/0",
        "SECRET_KEY": "test-secret-key",
        "DEBUG": "True",
    }
    with patch.dict("os.environ", env, clear=True):
        # Should not raise; exercises the `if env_dict is None: env_dict = os.environ` branch
        check_environment(None)

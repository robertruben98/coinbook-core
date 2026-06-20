import pytest
from decimal import Decimal
from django.core.exceptions import ValidationError
from vault.models import Wallet, JournalEntry, EntryType, Posting
from vault.tasks import (
    reconcile_blockchain_transactions,
    reconcile_wallet_task,
    scheduled_reconciliation_job,
    mock_fetch_explorer_transactions,
    TransientExplorerError,
    MOCK_EXPLORER_REGISTRY
)

@pytest.fixture(autouse=True)
def clean_registry():
    MOCK_EXPLORER_REGISTRY.clear()
    yield
    MOCK_EXPLORER_REGISTRY.clear()

@pytest.fixture
def eager_celery(settings):
    settings.CELERY_TASK_ALWAYS_EAGER = True
    settings.CELERY_TASK_EAGER_PROPAGATES = True

def test_mock_fetch_explorer_transactions():
    # Default mock data
    eth_txs = mock_fetch_explorer_transactions("Ethereum", "0xAlice")
    assert len(eth_txs) == 1
    assert eth_txs[0]['tx_hash'] == '0xunique_tx_hash_001'
    assert eth_txs[0]['amount'] == 2.5
    assert eth_txs[0]['symbol'] == 'ETH'

    # Non-existent/empty defaults
    sol_txs = mock_fetch_explorer_transactions("Solana", "SolAliceNonExistent")
    assert sol_txs == []

    # Custom registry mocked data
    MOCK_EXPLORER_REGISTRY[("Solana", "SolAlice")] = [
        {
            'tx_hash': 'sol_tx_custom',
            'amount': 15.0,
            'symbol': 'SOL',
            'network': 'Solana',
            'address': 'SolAlice'
        }
    ]
    sol_txs_custom = mock_fetch_explorer_transactions("Solana", "SolAlice")
    assert len(sol_txs_custom) == 1
    assert sol_txs_custom[0]['tx_hash'] == 'sol_tx_custom'
    assert sol_txs_custom[0]['amount'] == 15.0

    # Transient error trigger
    with pytest.raises(TransientExplorerError):
        mock_fetch_explorer_transactions("Ethereum", "0xFAIL_TRANSIENT")

@pytest.mark.django_db
def test_reconciliation_network_mismatch():
    alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
    bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

    # Local transaction on Ethereum
    entry = JournalEntry.objects.create_entry(
        description="Transfer 2.5 ETH",
        postings_data=[
            {'wallet_id': alice_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.DEBIT},
        ],
        idempotency_key="tx_net_mismatch"
    )

    # Explorer reports transaction on Solana
    batch = [
        {
            'tx_hash': 'tx_net_mismatch',
            'amount': 2.5,
            'symbol': 'ETH',
            'network': 'Solana',  # Mismatch (Local is on Ethereum)
            'address': '0xAlice'
        }
    ]

    result = reconcile_blockchain_transactions(batch)
    assert result['reconciled_count'] == 0
    assert len(result['discrepancies']) == 1
    assert "Network mismatch" in result['discrepancies'][0]['reason']

    entry.refresh_from_db()
    assert not entry.reconciled

@pytest.mark.django_db
def test_reconciliation_amount_mismatch():
    alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
    bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

    # Local transaction for 2.5 ETH
    entry = JournalEntry.objects.create_entry(
        description="Transfer 2.5 ETH",
        postings_data=[
            {'wallet_id': alice_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.DEBIT},
        ],
        idempotency_key="tx_amount_mismatch"
    )

    # Explorer reports different amount (3.5 ETH)
    batch = [
        {
            'tx_hash': 'tx_amount_mismatch',
            'amount': 3.5,
            'symbol': 'ETH',
            'network': 'Ethereum',
            'address': '0xBob'
        }
    ]

    result = reconcile_blockchain_transactions(batch)
    assert result['reconciled_count'] == 0
    assert len(result['discrepancies']) == 1
    assert "Amount mismatch" in result['discrepancies'][0]['reason']

    entry.refresh_from_db()
    assert not entry.reconciled

@pytest.mark.django_db
def test_reconciliation_missing_local_transaction():
    batch = [
        {
            'tx_hash': 'tx_missing_locally',
            'amount': 1.0,
            'symbol': 'ETH',
            'network': 'Ethereum',
            'address': '0xAlice'
        }
    ]

    result = reconcile_blockchain_transactions(batch)
    assert result['reconciled_count'] == 0
    assert len(result['discrepancies']) == 1
    assert "Transaction not found in Coinbook DB" in result['discrepancies'][0]['reason']

@pytest.mark.django_db
def test_scheduled_reconciliation_job(eager_celery):
    # Setup test wallets
    alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
    bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")
    sol_wallet = Wallet.objects.create(address="SolAlice", network="Solana", symbol="SOL")
    sol_bob_wallet = Wallet.objects.create(address="SolBob", network="Solana", symbol="SOL")

    # Local ETH entry
    eth_entry = JournalEntry.objects.create_entry(
        description="Transfer 2.5 ETH",
        postings_data=[
            {'wallet_id': alice_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.DEBIT},
        ],
        idempotency_key="tx_eth_sched"
    )

    # Local SOL entry
    sol_entry = JournalEntry.objects.create_entry(
        description="Transfer 10 SOL",
        postings_data=[
            {'wallet_id': sol_wallet.id, 'amount': Decimal('10.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': sol_bob_wallet.id, 'amount': Decimal('10.0'), 'entry_type': EntryType.DEBIT},
        ],
        idempotency_key="tx_sol_sched"
    )

    # Mock explorer data in registry
    MOCK_EXPLORER_REGISTRY[("Ethereum", "0xAlice")] = [
        {
            'tx_hash': 'tx_eth_sched',
            'amount': 2.5,
            'symbol': 'ETH',
            'network': 'Ethereum',
            'address': '0xAlice'
        }
    ]
    MOCK_EXPLORER_REGISTRY[("Ethereum", "0xBob")] = [
        {
            'tx_hash': 'tx_eth_sched',
            'amount': 2.5,
            'symbol': 'ETH',
            'network': 'Ethereum',
            'address': '0xBob'
        }
    ]
    MOCK_EXPLORER_REGISTRY[("Solana", "SolAlice")] = [
        {
            'tx_hash': 'tx_sol_sched',
            'amount': 10.0,
            'symbol': 'SOL',
            'network': 'Solana',
            'address': 'SolAlice'
        }
    ]
    MOCK_EXPLORER_REGISTRY[("Solana", "SolBob")] = []

    # Run the scheduled job
    msg = scheduled_reconciliation_job()
    assert "Triggered reconciliation for 4 wallets" in msg

    # Verify matching entries are reconciled
    eth_entry.refresh_from_db()
    sol_entry.refresh_from_db()
    assert eth_entry.reconciled
    assert sol_entry.reconciled

@pytest.mark.django_db
def test_reconcile_wallet_task_retry(mocker):
    wallet = Wallet.objects.create(address="0xFAIL_TRANSIENT", network="Ethereum", symbol="ETH")

    # Patch reconcile_wallet_task's retry method
    mock_retry = mocker.patch('vault.tasks.reconcile_wallet_task.retry')
    mock_retry.side_effect = Exception("Retry invoked")

    with pytest.raises(Exception, match="Retry invoked"):
        reconcile_wallet_task(wallet.id)

    mock_retry.assert_called_once()

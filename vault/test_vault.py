import pytest
import uuid
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import transaction, IntegrityError
from vault.models import Wallet, JournalEntry, Posting, EntryType
from vault.tasks import reconcile_blockchain_transactions

@pytest.mark.django_db
class TestCoinbookModels:
    def test_wallet_creation(self):
        wallet = Wallet.objects.create(
            address="0x71C7656EC7ab88b098defB751B7401B5f6d8976F",
            network="Ethereum",
            symbol="ETH"
        )
        assert wallet.current_balance == Decimal('0')
        assert wallet.symbol == "ETH"

    def test_wallet_uniqueness(self):
        Wallet.objects.create(
            address="0x71C7656EC7ab88b098defB751B7401B5f6d8976F",
            network="Ethereum",
            symbol="ETH"
        )
        with pytest.raises(IntegrityError):
            Wallet.objects.create(
                address="0x71C7656EC7ab88b098defB751B7401B5f6d8976F",
                network="Ethereum",
                symbol="ETH"
            )

    def test_valid_double_entry_transfer(self):
        alice_wallet = Wallet.objects.create(
            address="0xAliceAddress", network="Ethereum", symbol="ETH"
        )
        bob_wallet = Wallet.objects.create(
            address="0xBobAddress", network="Ethereum", symbol="ETH"
        )

        postings = [
            {'wallet_id': alice_wallet.id, 'amount': Decimal('1.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('1.5'), 'entry_type': EntryType.DEBIT},
        ]

        entry = JournalEntry.objects.create_entry(
            description="Alice transfer 1.5 ETH to Bob",
            postings_data=postings
        )

        assert JournalEntry.objects.count() == 1
        assert Posting.objects.count() == 2

        alice_wallet.refresh_from_db()
        bob_wallet.refresh_from_db()

        # Alice balance goes down (Credit decreases wallet balance)
        assert alice_wallet.current_balance == Decimal('-1.500000000000000000')
        # Bob balance goes up (Debit increases wallet balance)
        assert bob_wallet.current_balance == Decimal('1.500000000000000000')

    def test_valid_double_entry_swap(self):
        user_wallet_eth = Wallet.objects.create(address="0xUser", network="Ethereum", symbol="ETH")
        user_wallet_usdc = Wallet.objects.create(address="0xUser", network="Ethereum", symbol="USDC")
        pool_wallet_eth = Wallet.objects.create(address="0xPool", network="Ethereum", symbol="ETH")
        pool_wallet_usdc = Wallet.objects.create(address="0xPool", network="Ethereum", symbol="USDC")

        # Swap: User sells 1 ETH to get 3000 USDC
        postings = [
            # ETH part (balanced: 1 ETH)
            {'wallet_id': user_wallet_eth.id, 'amount': Decimal('1.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': pool_wallet_eth.id, 'amount': Decimal('1.0'), 'entry_type': EntryType.DEBIT},
            # USDC part (balanced: 3000 USDC)
            {'wallet_id': pool_wallet_usdc.id, 'amount': Decimal('3000.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': user_wallet_usdc.id, 'amount': Decimal('3000.0'), 'entry_type': EntryType.DEBIT},
        ]

        entry = JournalEntry.objects.create_entry(
            description="Swap 1 ETH for 3000 USDC",
            postings_data=postings
        )

        assert JournalEntry.objects.count() == 1
        assert Posting.objects.count() == 4

        user_wallet_eth.refresh_from_db()
        user_wallet_usdc.refresh_from_db()
        pool_wallet_eth.refresh_from_db()
        pool_wallet_usdc.refresh_from_db()

        assert user_wallet_eth.current_balance == Decimal('-1.000000000000000000')
        assert pool_wallet_eth.current_balance == Decimal('1.000000000000000000')
        assert pool_wallet_usdc.current_balance == Decimal('-3000.000000000000000000')
        assert user_wallet_usdc.current_balance == Decimal('3000.000000000000000000')

    def test_unbalanced_symbol_raises_validation_error(self):
        alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
        bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

        postings = [
            {'wallet_id': alice_wallet.id, 'amount': Decimal('1.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('1.4'), 'entry_type': EntryType.DEBIT},
        ]

        with pytest.raises(ValidationError) as exc_info:
            JournalEntry.objects.create_entry(
                description="Unbalanced transfer",
                postings_data=postings
            )
        assert "Double-entry bookkeeping mismatch for token 'ETH'" in str(exc_info.value)

    def test_negative_posting_amount_raises_validation_error(self):
        alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
        bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

        postings = [
            {'wallet_id': alice_wallet.id, 'amount': Decimal('-1.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('-1.0'), 'entry_type': EntryType.DEBIT},
        ]

        with pytest.raises(ValidationError) as exc_info:
            JournalEntry.objects.create_entry(
                description="Negative transfer",
                postings_data=postings
            )
        assert "Posting amount must be greater than zero." in str(exc_info.value)



    def test_get_and_lock_calls_select_for_update(self, mocker):
        wallet = Wallet.objects.create(address="0x123", network="Ethereum", symbol="ETH")
        spy = mocker.spy(Wallet.objects, 'select_for_update')
        with transaction.atomic():
            locked_wallet = Wallet.objects.get_and_lock(wallet.id)
        spy.assert_called_once()
        assert locked_wallet == wallet

    def test_create_entry_sorts_postings_to_prevent_deadlocks(self, mocker):
        w1 = Wallet.objects.create(address="0x1", network="Ethereum", symbol="ETH")
        w2 = Wallet.objects.create(address="0x2", network="Ethereum", symbol="ETH")
        w3 = Wallet.objects.create(address="0x3", network="Ethereum", symbol="ETH")
        
        sorted_wallets = sorted([w1, w2, w3], key=lambda w: str(w.id))
        
        postings_data = [
            {'wallet_id': sorted_wallets[2].id, 'amount': Decimal('1.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': sorted_wallets[0].id, 'amount': Decimal('2.0'), 'entry_type': EntryType.DEBIT},
            {'wallet_id': sorted_wallets[1].id, 'amount': Decimal('1.0'), 'entry_type': EntryType.CREDIT},
        ]
        
        spy = mocker.spy(Wallet.objects, 'get_and_lock')
        
        JournalEntry.objects.create_entry(
            description="Multi-wallet balanced transfer",
            postings_data=postings_data
        )
        
        called_ids = [call.args[0] for call in spy.call_args_list]
        expected_ids = [w.id for w in sorted_wallets]
        assert called_ids == expected_ids

    def test_create_entry_non_existent_wallet_raises_validation_error(self):
        non_existent_id = uuid.uuid4()
        postings = [
            {'wallet_id': non_existent_id, 'amount': Decimal('1.0'), 'entry_type': EntryType.CREDIT},
        ]
        with pytest.raises(ValidationError) as exc_info:
            JournalEntry.objects.create_entry(
                description="Non-existent wallet",
                postings_data=postings
            )
        assert f"Wallet with ID {non_existent_id} does not exist." in str(exc_info.value)

    def test_create_entry_invalid_entry_type_raises_validation_error(self):
        w = Wallet.objects.create(address="0x1", network="Ethereum", symbol="ETH")
        postings = [
            {'wallet_id': w.id, 'amount': Decimal('1.0'), 'entry_type': 'INVALID'},
        ]
        with pytest.raises(ValidationError) as exc_info:
            JournalEntry.objects.create_entry(
                description="Invalid entry type",
                postings_data=postings
            )
        assert "Invalid entry type: INVALID" in str(exc_info.value)

    def test_posting_amount_positive_constraint(self):
        w = Wallet.objects.create(address="0x1", network="Ethereum", symbol="ETH")
        je = JournalEntry.objects.create(description="Test Entry")
        with pytest.raises(IntegrityError):
            Posting.objects.create(
                journal_entry=je,
                wallet=w,
                amount=Decimal('-1.0'),
                entry_type=EntryType.DEBIT
            )

    def test_posting_entry_type_valid_constraint(self):
        w = Wallet.objects.create(address="0x1", network="Ethereum", symbol="ETH")
        je = JournalEntry.objects.create(description="Test Entry")
        with pytest.raises(IntegrityError):
            Posting.objects.create(
                journal_entry=je,
                wallet=w,
                amount=Decimal('1.0'),
                entry_type="INVALID"
            )

    def test_wallet_address_not_empty_constraint(self):
        with pytest.raises(IntegrityError):
            Wallet.objects.create(address="", network="Ethereum", symbol="ETH")

    def test_wallet_network_not_empty_constraint(self):
        with pytest.raises(IntegrityError):
            Wallet.objects.create(address="0x1", network="", symbol="ETH")

    def test_wallet_symbol_not_empty_constraint(self):
        with pytest.raises(IntegrityError):
            Wallet.objects.create(address="0x1", network="Ethereum", symbol="")

    def test_journalentry_description_not_empty_constraint(self):
        with pytest.raises(IntegrityError):
            JournalEntry.objects.create(description="")

@pytest.mark.django_db
class TestBlockchainReconciliation:
    def test_reconciliation_success(self):
        alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
        bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

        postings = [
            {'wallet_id': alice_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('2.5'), 'entry_type': EntryType.DEBIT},
        ]

        entry = JournalEntry.objects.create_entry(
            description="Alice transfer 2.5 ETH to Bob",
            postings_data=postings,
            idempotency_key="0xunique_tx_hash_001"
        )
        assert not entry.reconciled

        # Mock explore event matching local
        batch = [
            {
                'tx_hash': '0xunique_tx_hash_001',
                'amount': 2.5,
                'symbol': 'ETH'
            }
        ]

        result = reconcile_blockchain_transactions(batch)

        assert result['reconciled_count'] == 1
        assert len(result['discrepancies']) == 0

        entry.refresh_from_db()
        assert entry.reconciled

    def test_reconciliation_discrepancies(self):
        alice_wallet = Wallet.objects.create(address="0xAlice", network="Ethereum", symbol="ETH")
        bob_wallet = Wallet.objects.create(address="0xBob", network="Ethereum", symbol="ETH")

        postings = [
            {'wallet_id': alice_wallet.id, 'amount': Decimal('10.0'), 'entry_type': EntryType.CREDIT},
            {'wallet_id': bob_wallet.id, 'amount': Decimal('10.0'), 'entry_type': EntryType.DEBIT},
        ]

        entry = JournalEntry.objects.create_entry(
            description="Alice transfer 10 ETH to Bob",
            postings_data=postings,
            idempotency_key="0xunique_tx_hash_002"
        )

        batch = [
            # Wrong amount discrepancy
            {
                'tx_hash': '0xunique_tx_hash_002',
                'amount': 9.99,
                'symbol': 'ETH'
            },
            # Missing transaction discrepancy
            {
                'tx_hash': '0xnon_existent_tx_hash',
                'amount': 50.0,
                'symbol': 'ETH'
            }
        ]

        result = reconcile_blockchain_transactions(batch)

        assert result['reconciled_count'] == 0
        assert len(result['discrepancies']) == 2

        entry.refresh_from_db()
        assert not entry.reconciled


@pytest.mark.django_db(transaction=True)
class TestWalletGetAndLockOutsideTransaction:
    def test_get_and_lock_raises_runtime_error_outside_transaction(self):
        wallet = Wallet.objects.create(address="0x123", network="Ethereum", symbol="ETH")
        with pytest.raises(RuntimeError) as exc_info:
            Wallet.objects.get_and_lock(wallet.id)
        assert "get_and_lock must be called within transaction.atomic()" in str(exc_info.value)

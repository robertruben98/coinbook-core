import uuid
from django.db import models, transaction
from django.core.exceptions import ValidationError
from decimal import Decimal
from collections import defaultdict

class EntryType(models.TextChoices):
    DEBIT = 'DEBIT', 'Debit'
    CREDIT = 'CREDIT', 'Credit'

class WalletManager(models.Manager):
    def get_and_lock(self, wallet_id):
        """
        Retrieves a wallet and locks its row in the database using SELECT FOR UPDATE.
        Must be called within an active transaction.atomic() block.
        """
        if not transaction.get_connection().in_atomic_block:
            raise RuntimeError("get_and_lock must be called within transaction.atomic()")
        return self.select_for_update().get(id=wallet_id)

class Wallet(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    address = models.CharField(max_length=255)
    network = models.CharField(max_length=50)  # e.g., Ethereum, Solana, Bitcoin
    symbol = models.CharField(max_length=20)   # e.g., ETH, USDC, BTC
    current_balance = models.DecimalField(max_digits=36, decimal_places=18, default=Decimal('0.000000000000000000'))
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = WalletManager()

    def clean(self):
        super().clean()
        if not self.symbol or not self.network:
            return  # Let database constraints/fields handle empty/blank validation

        from django.conf import settings
        supported_symbols = getattr(settings, 'SUPPORTED_SYMBOLS', {'ETH', 'USDC', 'BTC', 'SOL', 'USDT', 'DAI', 'WBTC'})
        supported_networks = getattr(settings, 'SUPPORTED_NETWORKS', {'Ethereum', 'Solana', 'Bitcoin', 'Tron', 'Arbitrum', 'Polygon', 'Optimism'})

        if not self.symbol.isupper() or not self.symbol.replace('.', '').replace('-', '').isalnum():
            raise ValidationError(f"Symbol '{self.symbol}' is invalid. Must be uppercase alphanumeric (optionally with dot or hyphen).")

        if self.symbol not in supported_symbols:
            raise ValidationError(f"Symbol '{self.symbol}' is not supported.")

        if self.network not in supported_networks:
            raise ValidationError(f"Network '{self.network}' is not supported.")

    def save(self, *args, **kwargs):
        self.clean()
        super().save(*args, **kwargs)

    class Meta:
        indexes = [
            models.Index(fields=['address', 'network', 'symbol'], name='wallet_addr_net_sym_idx'),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['address', 'network', 'symbol'],
                name='unique_wallet_token'
            ),
            models.CheckConstraint(
                condition=~models.Q(address=''),
                name='wallet_address_not_empty'
            ),
            models.CheckConstraint(
                condition=~models.Q(network=''),
                name='wallet_network_not_empty'
            ),
            models.CheckConstraint(
                condition=~models.Q(symbol=''),
                name='wallet_symbol_not_empty'
            ),
        ]

    def __str__(self):
        return f"{self.network} - {self.address:.10s}... ({self.symbol}) Balance: {self.current_balance}"

    def update_balance_from_postings(self):
        """
        Recalculates balance from scratch based on postings.
        Useful for audits/reconciliation checks.
        """
        debits = self.postings.filter(entry_type=EntryType.DEBIT).aggregate(models.Sum('amount'))['amount__sum'] or Decimal('0')
        credits = self.postings.filter(entry_type=EntryType.CREDIT).aggregate(models.Sum('amount'))['amount__sum'] or Decimal('0')

        self.current_balance = debits - credits
        self.save(update_fields=['current_balance', 'updated_at'])
        return self.current_balance

class JournalEntryManager(models.Manager):
    @transaction.atomic
    def create_entry(self, description, postings_data, idempotency_key=None):
        """
        Creates a JournalEntry and its postings in a single transaction.
        Enforces multi-asset double-entry balance: for each token symbol,
        total debits must equal total credits.
        Updates affected wallets' current balances using select_for_update row locks.
        """
        if not postings_data:
            raise ValidationError("A journal entry must have at least one posting.")

        from django.conf import settings
        supported_symbols = getattr(settings, 'SUPPORTED_SYMBOLS', {'ETH', 'USDC', 'BTC', 'SOL', 'USDT', 'DAI', 'WBTC'})
        supported_networks = getattr(settings, 'SUPPORTED_NETWORKS', {'Ethereum', 'Solana', 'Bitcoin', 'Tron', 'Arbitrum', 'Polygon', 'Optimism'})

        token_balances = defaultdict(lambda: {'debits': Decimal('0'), 'credits': Decimal('0')})
        wallet_ids = [post['wallet_id'] for post in postings_data]

        # Fetch wallet symbols first to validate groupings without locking yet
        wallets_map = {w.id: w for w in Wallet.objects.filter(id__in=wallet_ids)}
        
        for post in postings_data:
            wallet_id = post['wallet_id']
            if wallet_id not in wallets_map:
                raise ValidationError(f"Wallet with ID {wallet_id} does not exist.")
            
            wallet = wallets_map[wallet_id]

            if wallet.symbol not in supported_symbols:
                raise ValidationError(f"Symbol '{wallet.symbol}' is not supported.")
            if wallet.network not in supported_networks:
                raise ValidationError(f"Network '{wallet.network}' is not supported.")

            entry_type = post.get('entry_type')
            if entry_type not in [EntryType.DEBIT, EntryType.CREDIT]:
                raise ValidationError(f"Invalid entry type: {entry_type}")

            amount = Decimal(str(post['amount']))
            if amount <= 0:
                raise ValidationError("Posting amount must be greater than zero.")

            if amount.normalize().as_tuple().exponent < -18:
                raise ValidationError(
                    f"Posting amount {amount} has too many decimal places. "
                    f"Maximum allowed is 18 decimal places."
                )

            if entry_type == EntryType.DEBIT:
                token_balances[wallet.symbol]['debits'] += amount
            elif entry_type == EntryType.CREDIT:
                token_balances[wallet.symbol]['credits'] += amount

        # Basic validation passed; now verify that there are at least two postings to make a balanced double entry
        if len(postings_data) < 2:
            raise ValidationError("A journal entry must have at least two postings to be balanced.")

        # Validate double-entry constraint per token symbol
        for symbol, balances in token_balances.items():
            if balances['debits'] != balances['credits']:
                raise ValidationError(
                    f"Double-entry bookkeeping mismatch for token '{symbol}': "
                    f"Debits ({balances['debits']}) must equal Credits ({balances['credits']})."
                )

        # Create JournalEntry
        entry = self.create(
            description=description,
            idempotency_key=idempotency_key
        )

        # Sort wallet postings to prevent deadlocks when acquiring locks on multiple rows
        sorted_postings = sorted(postings_data, key=lambda x: str(x['wallet_id']))

        for post in sorted_postings:
            wallet_id = post['wallet_id']
            # Lock the wallet row
            wallet = Wallet.objects.get_and_lock(wallet_id)
            amount = Decimal(str(post['amount']))
            entry_type = post['entry_type']

            # Create the posting line
            Posting.objects.create(
                journal_entry=entry,
                wallet=wallet,
                amount=amount,
                entry_type=entry_type
            )

            # Update balance atomically using locked wallet in Python to preserve exact decimal precision on SQLite
            if entry_type == EntryType.DEBIT:
                wallet.current_balance += amount
            else:
                # Debit represents money coming in, Credit represents money going out
                wallet.current_balance -= amount
            
            wallet.save(update_fields=['current_balance', 'updated_at'])

        return entry

class JournalEntry(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    description = models.CharField(max_length=255)
    idempotency_key = models.CharField(max_length=255, unique=True, null=True, blank=True, db_index=True)
    reconciled = models.BooleanField(default=False, db_index=True)

    objects = JournalEntryManager()

    class Meta:
        verbose_name_plural = "Journal entries"
        indexes = [
            models.Index(fields=['reconciled', 'timestamp'], name='journal_rec_timestamp_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(description=''),
                name='journalentry_description_not_empty'
            )
        ]

    def __str__(self):
        return f"Entry {self.id} on {self.timestamp} - {self.description}"

class Posting(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    journal_entry = models.ForeignKey(JournalEntry, related_name='postings', on_delete=models.CASCADE)
    wallet = models.ForeignKey(Wallet, related_name='postings', on_delete=models.PROTECT)
    amount = models.DecimalField(max_digits=36, decimal_places=18)
    entry_type = models.CharField(max_length=10, choices=EntryType.choices)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=['wallet', 'entry_type'], name='posting_wallet_entry_type_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=Decimal('0.000000000000000000')),
                name='posting_amount_positive'
            ),
            models.CheckConstraint(
                condition=models.Q(entry_type__in=['DEBIT', 'CREDIT']),
                name='posting_entry_type_valid'
            ),
        ]

    def __str__(self):
        return f"{self.entry_type} {self.amount} -> {self.wallet.address:.8s}... ({self.wallet.symbol})"

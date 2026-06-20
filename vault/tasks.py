from celery import shared_task
from decimal import Decimal
import logging
from django.db import transaction, models
from .models import JournalEntry, EntryType

logger = logging.getLogger(__name__)

class TransientExplorerError(Exception):
    """Exception raised for transient explorer API errors to trigger task retry."""
    pass

# Mock explorer registry to allow tests to dynamically mock responses/exceptions
MOCK_EXPLORER_REGISTRY = {}

def mock_fetch_explorer_transactions(network: str, address: str) -> list[dict]:
    """
    Mock blockchain explorer API calls to fetch external transaction histories for different chains.
    Supports configuring custom mock responses or raising errors using MOCK_EXPLORER_REGISTRY.
    """
    if address == "0xFAIL_TRANSIENT" or network == "FAIL_TRANSIENT":
        raise TransientExplorerError("Rate limit exceeded or network timeout.")

    registry_key = (network, address)
    if registry_key in MOCK_EXPLORER_REGISTRY:
        val = MOCK_EXPLORER_REGISTRY[registry_key]
        if isinstance(val, Exception):
            raise val
        return val

    # Default mock data for basic chains
    if network == "Ethereum" and address == "0xAlice":
        return [
            {
                'tx_hash': '0xunique_tx_hash_001',
                'amount': 2.5,
                'symbol': 'ETH',
                'network': 'Ethereum',
                'address': '0xAlice'
            }
        ]
    return []

def perform_reconciliation(explorer_transactions_batch):
    """
    Core reconciliation logic that compares a batch of external explorer transactions
    against local journal entries, updates matching entries as reconciled, and logs
    discrepancies (amount mismatches, missing local transactions, network mismatches).
    """
    reconciled_count = 0
    discrepancies = []

    for tx in explorer_transactions_batch:
        tx_hash = tx.get('tx_hash')
        ext_amount = Decimal(str(tx.get('amount', '0')))
        symbol = tx.get('symbol')
        network = tx.get('network')
        address = tx.get('address')

        try:
            with transaction.atomic():
                # Locate local JournalEntry using tx_hash as idempotency_key
                try:
                    entry = JournalEntry.objects.select_for_update().get(idempotency_key=tx_hash)
                except JournalEntry.DoesNotExist:
                    reason = 'Transaction not found in Coinbook DB'
                    logger.warning(
                        f"RECONCILIATION_DISCREPANCY: {reason} for tx_hash {tx_hash} "
                        f"(Blockchain: amount={ext_amount}, symbol={symbol}, network={network}, address={address})"
                    )
                    discrepancies.append({
                        'tx_hash': tx_hash,
                        'reason': reason,
                        'amount': float(ext_amount),
                        'symbol': symbol,
                        'network': network,
                        'address': address
                    })
                    continue

                if entry.reconciled:
                    reconciled_count += 1
                    continue

                # Check for network mismatch if network is provided
                if network:
                    local_networks = {p.wallet.network for p in entry.postings.all()}
                    if network not in local_networks:
                        reason = f"Network mismatch. Local networks: {local_networks}, Blockchain network: {network}"
                        logger.warning(
                            f"RECONCILIATION_DISCREPANCY: {reason} for tx_hash {tx_hash}"
                        )
                        discrepancies.append({
                            'tx_hash': tx_hash,
                            'reason': reason,
                            'amount': float(ext_amount),
                            'symbol': symbol,
                            'network': network,
                            'address': address
                        })
                        continue

                # Calculate local amount
                # If address, network, and symbol are provided, get the amount for that specific wallet.
                # Otherwise, fallback to the original logic (DEBIT postings for this symbol)
                if address and network and symbol:
                    local_amount = entry.postings.filter(
                        wallet__address=address,
                        wallet__network=network,
                        wallet__symbol=symbol
                    ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0')
                else:
                    local_amount = entry.postings.filter(
                        entry_type=EntryType.DEBIT,
                        wallet__symbol=symbol
                    ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0')

                if local_amount == ext_amount:
                    entry.reconciled = True
                    entry.save(update_fields=['reconciled'])
                    reconciled_count += 1
                else:
                    reason = f"Amount mismatch. Local: {local_amount}, Blockchain: {ext_amount}"
                    logger.warning(
                        f"RECONCILIATION_DISCREPANCY: {reason} for tx_hash {tx_hash}"
                    )
                    discrepancies.append({
                        'tx_hash': tx_hash,
                        'reason': reason,
                        'amount': float(ext_amount),
                        'symbol': symbol,
                        'network': network,
                        'address': address
                    })

        except Exception as exc:
            logger.error(f"Error processing transaction {tx_hash} in reconciliation: {exc}")
            raise

    logger.info(f"Reconciliation run finished. Reconciled: {reconciled_count}, Discrepancies: {len(discrepancies)}")
    return {
        'reconciled_count': reconciled_count,
        'discrepancies': discrepancies
    }

@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def reconcile_blockchain_transactions(self, explorer_transactions_batch):
    """
    Asynchronously reconcile a batch of blockchain transactions against local journal entries.
    """
    try:
        return perform_reconciliation(explorer_transactions_batch)
    except Exception as exc:
        raise self.retry(exc=exc)

@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def reconcile_wallet_task(self, wallet_id):
    """
    Reconciles external transaction history for a specific wallet.
    """
    from .models import Wallet
    try:
        wallet = Wallet.objects.get(id=wallet_id)
    except Wallet.DoesNotExist:
        logger.error(f"Wallet with ID {wallet_id} does not exist.")
        return

    try:
        tx_history = mock_fetch_explorer_transactions(wallet.network, wallet.address)
        return perform_reconciliation(tx_history)
    except TransientExplorerError as exc:
        logger.warning(f"Transient explorer error for wallet {wallet_id}: {exc}. Retrying...")
        raise self.retry(exc=exc)
    except Exception as exc:
        logger.error(f"Error in reconcile_wallet_task for wallet {wallet_id}: {exc}")
        raise self.retry(exc=exc)

@shared_task
def scheduled_reconciliation_job():
    """
    Periodic scheduler task that finds all wallets in the DB and triggers
    reconciliation tasks for each of them.
    """
    from .models import Wallet
    wallets = Wallet.objects.all()
    logger.info(f"Scheduled reconciliation job started. Triggering for {wallets.count()} wallets.")
    for wallet in wallets:
        reconcile_wallet_task.delay(wallet.id)
    return f"Triggered reconciliation for {wallets.count()} wallets."


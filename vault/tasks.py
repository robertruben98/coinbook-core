from celery import shared_task
from decimal import Decimal
import logging
from django.db import transaction, models
from .models import JournalEntry, EntryType

logger = logging.getLogger(__name__)

@shared_task(bind=True, max_retries=3, default_retry_delay=5)
def reconcile_blockchain_transactions(self, explorer_transactions_batch):
    """
    Asynchronously reconcile a batch of blockchain transactions against local journal entries.
    explorer_transactions_batch is a list of dicts:
    [
        {
            'tx_hash': '0xabc123...',  # Maps to idempotency_key
            'amount': 1.5,            # Token amount transferred/swapped
            'symbol': 'ETH'           # Token symbol
        },
        ...
    ]
    """
    reconciled_count = 0
    discrepancies = []

    for tx in explorer_transactions_batch:
        tx_hash = tx['tx_hash']
        ext_amount = Decimal(str(tx['amount']))
        symbol = tx['symbol']

        try:
            with transaction.atomic():
                # Locate local JournalEntry using tx_hash as idempotency_key
                try:
                    entry = JournalEntry.objects.select_for_update().get(idempotency_key=tx_hash)
                except JournalEntry.DoesNotExist:
                    discrepancies.append({
                        'tx_hash': tx_hash,
                        'reason': 'Transaction not found in Coinbook DB',
                        'amount': float(ext_amount),
                        'symbol': symbol
                    })
                    continue

                if entry.reconciled:
                    reconciled_count += 1
                    continue

                # Sum the local transaction postings of type DEBIT for this token
                local_amount = entry.postings.filter(
                    entry_type=EntryType.DEBIT,
                    wallet__symbol=symbol
                ).aggregate(total=models.Sum('amount'))['total'] or Decimal('0')

                if local_amount == ext_amount:
                    entry.reconciled = True
                    entry.save(update_fields=['reconciled'])
                    reconciled_count += 1
                else:
                    discrepancies.append({
                        'tx_hash': tx_hash,
                        'reason': f'Amount mismatch. Local: {local_amount}, Blockchain: {ext_amount}',
                        'amount': float(ext_amount),
                        'symbol': symbol
                    })

        except Exception as exc:
            logger.error(f"Error processing transaction {tx_hash} in reconciliation: {exc}")
            raise self.retry(exc=exc)

    logger.info(f"Reconciliation run finished. Reconciled: {reconciled_count}, Discrepancies: {len(discrepancies)}")
    return {
        'reconciled_count': reconciled_count,
        'discrepancies': discrepancies
    }

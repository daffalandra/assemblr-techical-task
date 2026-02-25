import hashlib
import logging

import midtransclient
from django.conf import settings
from django.db import transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import Order, OrderItem, Product

logger = logging.getLogger(__name__)

# ─── Status priority for forward-only transitions ───────────────────────────────
# Higher number = further in lifecycle.  We only allow moving forward.
STATUS_PRIORITY = {
    Order.Status.PENDING: 0,
    Order.Status.PAID: 1,
    Order.Status.EXPIRED: 2,
    Order.Status.CANCELLED: 3,
    Order.Status.FAILED: 4,
    Order.Status.REFUNDED: 5,
}

# Statuses that mean the payment failed → stock should be restored
RESTORE_STOCK_STATUSES = {
    Order.Status.EXPIRED,
    Order.Status.CANCELLED,
    Order.Status.FAILED,
}

# Map Midtrans transaction_status to our internal status
MIDTRANS_STATUS_MAP = {
    'capture': Order.Status.PAID,
    'settlement': Order.Status.PAID,
    'pending': Order.Status.PENDING,
    'deny': Order.Status.CANCELLED,
    'cancel': Order.Status.CANCELLED,
    'expire': Order.Status.EXPIRED,
    'refund': Order.Status.REFUNDED,
    'partial_refund': Order.Status.REFUNDED,
    'failure': Order.Status.FAILED,
}


def _get_core_api() -> midtransclient.CoreApi:
    """Return a configured Midtrans CoreApi instance."""
    return midtransclient.CoreApi(
        is_production=settings.MIDTRANS_IS_PRODUCTION,
        server_key=settings.MIDTRANS_SERVER_KEY,
        client_key=settings.MIDTRANS_CLIENT_KEY,
    )


# ─── Create Midtrans Charge ────────────────────────────────────────────────────


def create_midtrans_charge(order: Order, payment_type: str = 'bank_transfer') -> dict:
    """
    Create a charge via Midtrans Core API and persist the transaction id.
    Returns the raw Midtrans response dict.
    """
    core_api = _get_core_api()

    item_details = []
    for item in order.items.select_related('product').all():
        item_details.append({
            'id': str(item.product.id),
            'price': int(item.price_at_purchase),
            'quantity': item.quantity,
            'name': item.product.name[:50],  # Midtrans limits name length
        })

    param = {
        'payment_type': payment_type,
        'transaction_details': {
            'order_id': f'ORDER-{order.pk}',
            'gross_amount': int(order.total_price),
        },
        'item_details': item_details,
        'customer_details': {
            'first_name': order.user.first_name or order.user.username,
            'email': order.user.email or 'noemail@example.com',
        },
    }

    # Add payment-method-specific params
    if payment_type == 'bank_transfer':
        param['bank_transfer'] = {'bank': 'bca'}

    response = core_api.charge(param)

    # Persist Midtrans references
    order.midtrans_transaction_id = response.get('transaction_id', '')
    order.midtrans_payment_type = response.get('payment_type', payment_type)
    order.save(update_fields=['midtrans_transaction_id', 'midtrans_payment_type', 'updated_at'])

    return response


# ─── Signature Verification ────────────────────────────────────────────────────


def verify_midtrans_signature(
    order_id: str,
    status_code: str,
    gross_amount: str,
    signature_key: str,
) -> bool:
    """
    Verify Midtrans webhook signature.
    SHA-512( order_id + status_code + gross_amount + server_key )
    """
    raw = order_id + status_code + gross_amount + settings.MIDTRANS_SERVER_KEY
    logger.debug('### Raw Data: %s', raw)
    computed = hashlib.sha512(raw.encode('utf-8')).hexdigest()
    return computed == signature_key


# ─── Handle Notification ───────────────────────────────────────────────────────


def handle_midtrans_notification(payload: dict) -> Order:
    """
    Process an incoming Midtrans webhook notification.

    - Validates signature
    - Maps Midtrans status → internal status
    - Uses transaction.atomic() + select_for_update() for safety
    - Forward-only status transitions ensure idempotency
    - Restores stock on cancel / expire / fail
    """
    order_id_str = payload['order_id']          # e.g. "ORDER-42"
    transaction_status = payload['transaction_status']
    fraud_status = payload.get('fraud_status', 'accept')
    signature_key = payload['signature_key']
    status_code = payload['status_code']
    gross_amount = payload['gross_amount']

    # 1. Verify signature
    if not verify_midtrans_signature(order_id_str, status_code, gross_amount, signature_key):
        raise PermissionDenied('Invalid signature.')

    # 2. Determine new internal status
    new_status = MIDTRANS_STATUS_MAP.get(transaction_status)
    if new_status is None:
        logger.warning('Unknown Midtrans transaction_status: %s', transaction_status)
        raise ValidationError(f'Unknown transaction_status: {transaction_status}')

    # For "capture" with credit card, check fraud_status
    if transaction_status == 'capture':
        if fraud_status == 'challenge':
            new_status = Order.Status.PENDING
        elif fraud_status == 'deny':
            new_status = Order.Status.CANCELLED

    # 3. Extract our order PK from the order_id string
    try:
        order_pk = int(order_id_str.replace('ORDER-', ''))
    except (ValueError, AttributeError):
        raise ValidationError(f'Invalid order_id format: {order_id_str}')

    # 4. Atomic update with row-level lock
    with transaction.atomic():
        try:
            order = Order.objects.select_for_update().get(pk=order_pk)
        except Order.DoesNotExist:
            raise ValidationError(f'Order not found: {order_pk}')

        old_status = order.status
        old_priority = STATUS_PRIORITY.get(old_status, -1)
        new_priority = STATUS_PRIORITY.get(new_status, -1)

        # Forward-only: only update if new status is further in lifecycle
        if new_priority > old_priority:
            order.status = new_status
            order.save(update_fields=['status', 'updated_at'])

            # Restore stock if order was cancelled / expired / failed
            if new_status in RESTORE_STOCK_STATUSES:
                _restore_stock(order)

            logger.info(
                'Order #%s status updated: %s → %s', order.pk, old_status, new_status,
            )
        else:
            logger.info(
                'Order #%s: ignoring status %s (current: %s, priority %d ≤ %d)',
                order.pk, new_status, old_status, new_priority, old_priority,
            )

    return order


def _restore_stock(order: Order) -> None:
    """Return reserved stock to products when an order is cancelled/expired/failed."""
    for item in order.items.select_related('product').all():
        product = Product.objects.select_for_update().get(pk=item.product_id)
        product.stock += item.quantity
        product.save(update_fields=['stock', 'updated_at'])

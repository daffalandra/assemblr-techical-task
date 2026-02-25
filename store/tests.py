import hashlib
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth.models import User
from django.test import TestCase
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from .models import Order, OrderItem, Product



def _make_signature(order_id, status_code, gross_amount, server_key):
    raw = f'{order_id}{status_code}{gross_amount}{server_key}'
    return hashlib.sha512(raw.encode('utf-8')).hexdigest()


class AuthTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def test_register_success(self):
        resp = self.client.post('/api/auth/register/', {
            'username': 'newuser',
            'password': 'securepass123',
            'email': 'new@example.com',
        })
        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)
        self.assertIn('token', resp.data)
        self.assertEqual(resp.data['username'], 'newuser')
        self.assertTrue(User.objects.filter(username='newuser').exists())

    def test_register_duplicate_username(self):
        User.objects.create_user('existing', password='pass12345678')
        resp = self.client.post('/api/auth/register/', {
            'username': 'existing',
            'password': 'securepass123',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

    def test_login_success(self):
        User.objects.create_user('testuser', password='testpass123')
        resp = self.client.post('/api/auth/login/', {
            'username': 'testuser',
            'password': 'testpass123',
        })
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertIn('token', resp.data)

    def test_login_invalid_credentials(self):
        resp = self.client.post('/api/auth/login/', {
            'username': 'noexist',
            'password': 'wrong',
        })
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


class ProductTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user('buyer', password='pass12345678')
        self.token = Token.objects.create(user=self.user)
        Product.objects.create(name='Widget', price=Decimal('50000.00'), stock=10)
        Product.objects.create(name='Gadget', price=Decimal('75000.00'), stock=5)

    def test_product_list_authenticated(self):
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')
        resp = self.client.get('/api/products/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 2)

    def test_product_list_unauthenticated(self):
        resp = self.client.get('/api/products/')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)


class OrderTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user('buyer', password='pass12345678')
        self.token = Token.objects.create(user=self.user)
        self.client.credentials(HTTP_AUTHORIZATION=f'Token {self.token.key}')

        self.product_a = Product.objects.create(name='Widget', price=Decimal('50000.00'), stock=10)
        self.product_b = Product.objects.create(name='Gadget', price=Decimal('75000.00'), stock=5)

    @patch('store.views.create_midtrans_charge')
    def test_create_order_success(self, mock_charge):
        mock_charge.return_value = {'transaction_id': 'test-txn-123', 'status_code': '201'}

        resp = self.client.post('/api/orders/', {
            'items': [
                {'product_id': self.product_a.id, 'quantity': 2},
                {'product_id': self.product_b.id, 'quantity': 1},
            ],
        }, format='json')

        self.assertEqual(resp.status_code, status.HTTP_201_CREATED)

        # Verify total: 2 * 50000 + 1 * 75000 = 175000
        self.assertEqual(Decimal(resp.data['total_price']), Decimal('175000.00'))

        # Verify stock decremented
        self.product_a.refresh_from_db()
        self.product_b.refresh_from_db()
        self.assertEqual(self.product_a.stock, 8)
        self.assertEqual(self.product_b.stock, 4)

        # Verify order items count
        order = Order.objects.get(pk=resp.data['id'])
        self.assertEqual(order.items.count(), 2)

        # Verify Midtrans was called
        mock_charge.assert_called_once()

    @patch('store.views.create_midtrans_charge')
    def test_create_order_insufficient_stock(self, mock_charge):
        resp = self.client.post('/api/orders/', {
            'items': [
                {'product_id': self.product_a.id, 'quantity': 999},
            ],
        }, format='json')

        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)

        # Stock should be unchanged
        self.product_a.refresh_from_db()
        self.assertEqual(self.product_a.stock, 10)

        # No order created
        self.assertEqual(Order.objects.count(), 0)

        # Midtrans should NOT be called
        mock_charge.assert_not_called()

    def test_create_order_unauthenticated(self):
        self.client.credentials()  # clear auth
        resp = self.client.post('/api/orders/', {
            'items': [{'product_id': self.product_a.id, 'quantity': 1}],
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_401_UNAUTHORIZED)

    @patch('store.views.create_midtrans_charge')
    def test_order_list_filtered_by_user(self, mock_charge):
        mock_charge.return_value = {'transaction_id': 'txn-1', 'status_code': '201'}

        # Create an order for our user
        self.client.post('/api/orders/', {
            'items': [{'product_id': self.product_a.id, 'quantity': 1}],
        }, format='json')

        # Another user's order
        other_user = User.objects.create_user('other', password='pass12345678')
        order2 = Order.objects.create(user=other_user, total_price=Decimal('10000.00'))

        resp = self.client.get('/api/orders/list/')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)
        self.assertEqual(len(resp.data), 1)
        self.assertEqual(resp.data[0]['user'], 'buyer')

    def test_create_order_nonexistent_product(self):
        resp = self.client.post('/api/orders/', {
            'items': [{'product_id': 99999, 'quantity': 1}],
        }, format='json')
        self.assertEqual(resp.status_code, status.HTTP_400_BAD_REQUEST)


from django.test import override_settings


@override_settings(MIDTRANS_SERVER_KEY='test-server-key')
class WebhookTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.user = User.objects.create_user('buyer', password='pass12345678')
        self.order = Order.objects.create(
            user=self.user,
            total_price=Decimal('100000.00'),
            status=Order.Status.PENDING,
        )
        # Create an order item so stock restoration can work
        self.product = Product.objects.create(name='Widget', price=Decimal('100000.00'), stock=8)
        OrderItem.objects.create(
            order=self.order,
            product=self.product,
            quantity=2,
            price_at_purchase=Decimal('100000.00'),
        )

    def _build_notification(self, transaction_status='settlement', order=None):
        order = order or self.order
        order_id = f'ORDER-{order.pk}'
        status_code = '200'
        gross_amount = str(int(order.total_price)) + '.00'
        signature = _make_signature(
            order_id, status_code, gross_amount, 'test-server-key',
        )
        return {
            'order_id': order_id,
            'transaction_status': transaction_status,
            'fraud_status': 'accept',
            'signature_key': signature,
            'status_code': status_code,
            'gross_amount': gross_amount,
        }

    def test_webhook_settlement_updates_to_paid(self):
        payload = self._build_notification('settlement')
        resp = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)

    def test_webhook_duplicate_is_idempotent(self):
        payload = self._build_notification('settlement')

        # First call
        resp1 = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp1.status_code, status.HTTP_200_OK)

        # Second call (duplicate)
        resp2 = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp2.status_code, status.HTTP_200_OK)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)

    def test_webhook_invalid_signature_returns_403(self):
        payload = self._build_notification('settlement')
        payload['signature_key'] = 'tampered-signature-value'

        resp = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_403_FORBIDDEN)

        # Status should not change
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PENDING)

    def test_webhook_expire_restores_stock(self):
        payload = self._build_notification('expire')
        resp = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.EXPIRED)

        # Stock should be restored (was 8, item qty=2 → 10)
        self.product.refresh_from_db()
        self.assertEqual(self.product.stock, 10)

    def test_webhook_paid_cannot_revert_to_pending(self):
        """Forward-only: once paid, ignore a 'pending' webhook."""
        # First, mark as paid
        self.order.status = Order.Status.PAID
        self.order.save()

        payload = self._build_notification('pending')
        resp = self.client.post('/api/payments/notification/', payload, format='json')
        self.assertEqual(resp.status_code, status.HTTP_200_OK)

        self.order.refresh_from_db()
        self.assertEqual(self.order.status, Order.Status.PAID)  # unchanged

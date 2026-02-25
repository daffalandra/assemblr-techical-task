import logging

from django.db import transaction
from rest_framework import generics, status, viewsets
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Order, OrderItem, Product
from .serializers import (
    CreateOrderSerializer,
    LoginSerializer,
    MidtransNotificationSerializer,
    OrderSerializer,
    ProductSerializer,
    RegisterSerializer,
)
from .services import create_midtrans_charge, handle_midtrans_notification

logger = logging.getLogger(__name__)


# ─── Auth ───────────────────────────────────────────────────────────────────────


class RegisterView(generics.CreateAPIView):
    """POST /api/auth/register/ — create user & return auth token."""
    permission_classes = [AllowAny]
    serializer_class = RegisterSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                'user_id': user.pk,
                'username': user.username,
                'token': token.key,
            },
            status=status.HTTP_201_CREATED,
        )


class LoginView(APIView):
    """POST /api/auth/login/ — validate credentials & return auth token."""
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data['user']
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                'user_id': user.pk,
                'username': user.username,
                'token': token.key,
            },
            status=status.HTTP_200_OK,
        )


# ─── Products ──────────────────────────────────────────────────────────────────


class ProductViewSet(viewsets.ReadOnlyModelViewSet):
    """GET /api/products/ and /api/products/<pk>/"""
    queryset = Product.objects.all()
    serializer_class = ProductSerializer


# ─── Orders ─────────────────────────────────────────────────────────────────────


class CreateOrderView(generics.CreateAPIView):
    """POST /api/orders/ — create a new order with Midtrans charge."""
    serializer_class = CreateOrderSerializer

    def create(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        items_data = serializer.validated_data['items']
        payment_type = serializer.validated_data.get('payment_type', 'bank_transfer')

        with transaction.atomic():
            # Lock products for update to prevent race conditions
            product_ids = [item['product_id'] for item in items_data]
            products = {
                p.id: p
                for p in Product.objects.select_for_update().filter(id__in=product_ids)
            }

            # Validate stock availability
            errors = []
            for item in items_data:
                product = products[item['product_id']]
                if product.stock < item['quantity']:
                    errors.append(
                        f'Insufficient stock for "{product.name}": '
                        f'requested {item["quantity"]}, available {product.stock}.'
                    )
            if errors:
                return Response(
                    {'errors': errors},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            # Create order
            order = Order.objects.create(user=request.user)

            # Create order items & deduct stock
            total_price = 0
            for item in items_data:
                product = products[item['product_id']]
                quantity = item['quantity']
                price = product.price

                OrderItem.objects.create(
                    order=order,
                    product=product,
                    quantity=quantity,
                    price_at_purchase=price,
                )

                product.stock -= quantity
                product.save(update_fields=['stock', 'updated_at'])

                total_price += price * quantity

            order.total_price = total_price
            order.save(update_fields=['total_price', 'updated_at'])

        # Charge via Midtrans (outside the stock-lock transaction)
        try:
            midtrans_response = create_midtrans_charge(order, payment_type)
        except Exception as e:
            logger.error('Midtrans charge failed for Order #%s: %s', order.pk, e)
            midtrans_response = {'error': str(e)}

        # Refresh to get all saved fields
        order.refresh_from_db()
        order_data = OrderSerializer(order).data
        order_data['midtrans_response'] = midtrans_response

        return Response(order_data, status=status.HTTP_201_CREATED)


class OrderListView(generics.ListAPIView):
    """GET /api/orders/ — list current user's orders."""
    serializer_class = OrderSerializer

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related('items__product')


class OrderDetailView(generics.RetrieveAPIView):
    """GET /api/orders/<pk>/ — single order detail for the authenticated user."""
    serializer_class = OrderSerializer

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related('items__product')


# ─── Midtrans Webhook ──────────────────────────────────────────────────────────


class MidtransWebhookView(APIView):
    """
    POST /api/payments/notification/

    No user authentication — secured via Midtrans signature verification.
    Always returns 200 to Midtrans (except for invalid signatures → 403).
    """
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = MidtransNotificationSerializer(data=request.data)
        if not serializer.is_valid():
            logger.warning('Invalid webhook payload: %s', serializer.errors)
            # Return 200 so Midtrans doesn't retry with bad data
            return Response({'status': 'invalid payload'}, status=status.HTTP_200_OK)

        try:
            order = handle_midtrans_notification(serializer.validated_data)
            return Response(
                {'status': 'ok', 'order_id': order.pk, 'order_status': order.status},
                status=status.HTTP_200_OK,
            )
        except Exception as e:
            # PermissionDenied → 403 (bad signature)
            if hasattr(e, 'status_code') and e.status_code == 403:
                return Response(
                    {'status': 'error', 'message': str(e.detail)},
                    status=status.HTTP_403_FORBIDDEN,
                )
            logger.exception('Webhook processing error: %s', e)
            # Return 200 for other errors so Midtrans doesn't keep retrying
            return Response(
                {'status': 'error', 'message': str(e)},
                status=status.HTTP_200_OK,
            )

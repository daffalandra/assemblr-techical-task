from django.contrib.auth import authenticate
from django.contrib.auth.models import User
from rest_framework import serializers

from .models import Order, OrderItem, Product


# ─── Auth ───────────────────────────────────────────────────────────────────────


class RegisterSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    email = serializers.EmailField(required=False, default='')
    password = serializers.CharField(write_only=True, min_length=8)

    def validate_username(self, value):
        if User.objects.filter(username=value).exists():
            raise serializers.ValidationError('Username already exists.')
        return value

    def create(self, validated_data):
        return User.objects.create_user(
            username=validated_data['username'],
            email=validated_data.get('email', ''),
            password=validated_data['password'],
        )


class LoginSerializer(serializers.Serializer):
    username = serializers.CharField()
    password = serializers.CharField(write_only=True)

    def validate(self, attrs):
        user = authenticate(
            username=attrs['username'],
            password=attrs['password'],
        )
        if not user:
            raise serializers.ValidationError('Invalid username or password.')
        attrs['user'] = user
        return attrs


# ─── Product ────────────────────────────────────────────────────────────────────


class ProductSerializer(serializers.ModelSerializer):
    class Meta:
        model = Product
        fields = ['id', 'name', 'description', 'price', 'stock', 'created_at', 'updated_at']
        read_only_fields = fields


# ─── Order Items ────────────────────────────────────────────────────────────────


class OrderItemInputSerializer(serializers.Serializer):
    product_id = serializers.IntegerField()
    quantity = serializers.IntegerField(min_value=1)


class OrderItemSerializer(serializers.ModelSerializer):
    product = ProductSerializer(read_only=True)
    subtotal = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)

    class Meta:
        model = OrderItem
        fields = ['id', 'product', 'quantity', 'price_at_purchase', 'subtotal']
        read_only_fields = fields


# ─── Order ──────────────────────────────────────────────────────────────────────


class OrderSerializer(serializers.ModelSerializer):
    items = OrderItemSerializer(many=True, read_only=True)
    user = serializers.StringRelatedField(read_only=True)

    class Meta:
        model = Order
        fields = [
            'id', 'user', 'status', 'total_price',
            'midtrans_transaction_id', 'midtrans_payment_type',
            'items', 'created_at', 'updated_at',
        ]
        read_only_fields = fields


class CreateOrderSerializer(serializers.Serializer):
    items = OrderItemInputSerializer(many=True, min_length=1)
    payment_type = serializers.CharField(default='bank_transfer', required=False)

    def validate_items(self, value):
        product_ids = [item['product_id'] for item in value]
        existing = set(
            Product.objects.filter(id__in=product_ids).values_list('id', flat=True)
        )
        missing = set(product_ids) - existing
        if missing:
            raise serializers.ValidationError(
                f'Products not found: {sorted(missing)}'
            )
        # Check for duplicate product IDs
        if len(product_ids) != len(set(product_ids)):
            raise serializers.ValidationError('Duplicate product IDs are not allowed.')
        return value


# ─── Midtrans Webhook ──────────────────────────────────────────────────────────


class MidtransNotificationSerializer(serializers.Serializer):
    order_id = serializers.CharField()
    transaction_status = serializers.CharField()
    fraud_status = serializers.CharField(required=False, default='accept')
    signature_key = serializers.CharField()
    status_code = serializers.CharField()
    gross_amount = serializers.CharField()

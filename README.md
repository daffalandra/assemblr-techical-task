# Django Checkout System with Midtrans

A simple checkout system built with Django REST Framework, integrated with Midtrans Sandbox (Core API). Supports user authentication, product listing, atomic order creation with stock management, and real-time payment status updates via webhook.

## Features

- **User authentication** — Register & login with token-based auth (DRF TokenAuthentication)
- **Product catalog** — Browse available products with stock tracking
- **Order creation** — Atomic order processing with:
  - Stock availability validation
  - Row-level locking (`select_for_update()`) to prevent race conditions
  - Automatic stock deduction
  - Automatic total price calculation
  - Price snapshot at purchase time
- **Midtrans Core API** — Direct charge integration (BCA Virtual Account by default)
- **Webhook handling** — Signature-validated, idempotent webhook endpoint with:
  - SHA-512 signature verification (no user auth required)
  - Forward-only status transitions (prevents duplicate webhook issues)
  - Automatic stock restoration on cancel/expire/fail
- **Security** — All credentials loaded from environment variables, no hardcoded secrets

## Tech Stack

- Python 3.10+
- Django 4.2
- Django REST Framework 3.14+
- PostgreSQL (SQLite for testing)
- Midtrans Core API (Sandbox)

## Prerequisites

- Python 3.10 or higher
- PostgreSQL server running locally (or remote)
- Midtrans Sandbox account ([https://dashboard.sandbox.midtrans.com](https://dashboard.sandbox.midtrans.com))

## Setup

### 1. Clone & enter project

```bash
git clone <repository-url>
cd assemblr_task
```

### 2. Create virtual environment

```bash
python -m venv venv
source venv/bin/activate  # macOS/Linux
# or: venv\Scripts\activate  # Windows
```

### 3. Install dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure environment

```bash
cp .env.example .env
```

Edit `.env` and fill in your actual values:

```dotenv
SECRET_KEY=your-django-secret-key-here
DEBUG=True

DB_NAME=checkout_db
DB_USER=postgres
DB_PASSWORD=yourpassword
DB_HOST=localhost
DB_PORT=5432

MIDTRANS_SERVER_KEY=SB-Mid-server-YOUR_KEY_HERE
MIDTRANS_CLIENT_KEY=SB-Mid-client-YOUR_KEY_HERE
MIDTRANS_IS_PRODUCTION=False
```

### 5. Create PostgreSQL database

```bash
createdb checkout_db
# or via psql:
# psql -U postgres -c "CREATE DATABASE checkout_db;"
```

### 6. Run migrations

```bash
python manage.py migrate
```

### 7. Create superuser

```bash
python manage.py createsuperuser
```

### 8. Seed products

Go to `http://localhost:8000/admin/`, log in, and add products via the Product admin.

### 9. Run server

```bash
python manage.py runserver
```

## API Endpoints

### Authentication

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/api/auth/register/` | No | Register new user |
| POST | `/api/auth/login/` | No | Login & get token |

### Products

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| GET | `/api/products/` | Token | List all products |
| GET | `/api/products/{id}/` | Token | Product detail |

### Orders

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/api/orders/` | Token | Create order + Midtrans charge |
| GET | `/api/orders/list/` | Token | List user's orders |
| GET | `/api/orders/{id}/` | Token | Order detail |

### Webhook

| Method | Endpoint | Auth | Description |
|--------|----------|------|-------------|
| POST | `/api/payments/notification/` | None (signature verified) | Midtrans webhook |

## Example Requests

### Register

```bash
curl -X POST http://localhost:8000/api/auth/register/ \
  -H "Content-Type: application/json" \
  -d '{"username": "john", "email": "john@example.com", "password": "securepass123"}'
```

**Response (201):**
```json
{
  "user_id": 1,
  "username": "john",
  "token": "abc123def456..."
}
```

### Login

```bash
curl -X POST http://localhost:8000/api/auth/login/ \
  -H "Content-Type: application/json" \
  -d '{"username": "john", "password": "securepass123"}'
```

### List Products

```bash
curl http://localhost:8000/api/products/ \
  -H "Authorization: Token abc123def456..."
```

### Create Order

```bash
curl -X POST http://localhost:8000/api/orders/ \
  -H "Authorization: Token abc123def456..." \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {"product_id": 1, "quantity": 2},
      {"product_id": 2, "quantity": 1}
    ],
    "payment_type": "bank_transfer"
  }'
```

**Response (201):**
```json
{
  "id": 1,
  "user": "john",
  "status": "pending",
  "total_price": "175000.00",
  "midtrans_transaction_id": "...",
  "midtrans_payment_type": "bank_transfer",
  "items": [
    {
      "id": 1,
      "product": {"id": 1, "name": "Widget", "price": "50000.00", "stock": 8, ...},
      "quantity": 2,
      "price_at_purchase": "50000.00",
      "subtotal": "100000.00"
    },
    ...
  ],
  "midtrans_response": {
    "status_code": "201",
    "transaction_id": "...",
    "va_numbers": [{"bank": "bca", "va_number": "..."}],
    ...
  }
}
```

### Simulate Webhook (for testing)

```bash
# Calculate signature: SHA-512(order_id + status_code + gross_amount + server_key)
curl -X POST http://localhost:8000/api/payments/notification/ \
  -H "Content-Type: application/json" \
  -d '{
    "order_id": "ORDER-1",
    "transaction_status": "settlement",
    "fraud_status": "accept",
    "signature_key": "<computed_sha512_hex>",
    "status_code": "200",
    "gross_amount": "175000.00"
  }'
```

## Running Tests

```bash
python manage.py test store -v2
```

Tests use SQLite in-memory database, so no PostgreSQL is required for testing.

## Architecture Notes

### Atomic Transactions
- Order creation uses `transaction.atomic()` with `select_for_update()` on product rows to prevent overselling under concurrent requests.

### Webhook Idempotency
- Webhook processing uses `select_for_update()` on the order row within `transaction.atomic()`.
- Status transitions are forward-only (pending → paid → expired/cancelled/failed → refunded). A duplicate "settlement" webhook won't re-process an already-paid order.

### Signature Verification
- Webhook endpoint has no user authentication (`AllowAny`, no auth classes).
- Security is provided by SHA-512 signature verification: `SHA512(order_id + status_code + gross_amount + server_key)`.

### Stock Management
- Stock is deducted atomically when an order is created.
- Stock is restored if the order is later cancelled, expired, or failed (via webhook).

## Project Structure

```
assemblr_task/
├── manage.py
├── requirements.txt
├── .env.example
├── README.md
├── checkout_project/
│   ├── settings.py      # Django settings with env vars
│   ├── urls.py          # Root URL config
│   ├── wsgi.py
│   └── asgi.py
└── store/
    ├── models.py        # Product, Order, OrderItem
    ├── serializers.py   # DRF serializers
    ├── services.py      # Midtrans integration & webhook handler
    ├── views.py         # API views
    ├── urls.py          # URL routing
    ├── admin.py         # Admin registration
    └── tests.py         # Automated tests
```

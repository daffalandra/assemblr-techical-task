from django.urls import include, path
from rest_framework.routers import DefaultRouter

from . import views

router = DefaultRouter()
router.register(r'products', views.ProductViewSet, basename='product')

urlpatterns = [
    # Auth
    path('api/auth/register/', views.RegisterView.as_view(), name='register'),
    path('api/auth/login/', views.LoginView.as_view(), name='login'),

    # Products (via router)
    path('api/', include(router.urls)),

    # Orders
    path('api/orders/', views.CreateOrderView.as_view(), name='order-create'),
    path('api/orders/list/', views.OrderListView.as_view(), name='order-list'),
    path('api/orders/<int:pk>/', views.OrderDetailView.as_view(), name='order-detail'),

    # Midtrans webhook
    path('api/payments/notification/', views.MidtransWebhookView.as_view(), name='midtrans-webhook'),
]

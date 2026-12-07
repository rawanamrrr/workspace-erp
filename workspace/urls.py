from django.urls import path

from . import views

app_name = 'workspace'

urlpatterns = [
    # Floor board
    path('', views.board, name='board'),
    path('api/board/', views.board_data, name='board_data'),
    path('api/customers/search/', views.customer_search, name='customer_search'),
    path('api/customers/create/', views.customer_create, name='customer_create'),

    # Visits
    path('api/check-in/', views.check_in, name='check_in'),
    path('session/<int:pk>/', views.session_detail, name='session'),
    path('session/<int:pk>/preview/', views.session_preview, name='session_preview'),
    path('session/<int:pk>/pause/', views.session_pause, name='session_pause'),
    path('session/<int:pk>/resume/', views.session_resume, name='session_resume'),
    path('session/<int:pk>/move/', views.session_move, name='session_move'),
    path('session/<int:pk>/add-seat/', views.session_add_seat, name='session_add_seat'),
    path('session/<int:pk>/leave-seat/', views.session_leave_seat, name='session_leave_seat'),
    path('session/<int:pk>/use-subscription/', views.session_use_subscription, name='session_use_subscription'),
    path('session/<int:pk>/checkout/', views.session_checkout, name='session_checkout'),
    path('session/<int:pk>/reopen/', views.session_reopen, name='session_reopen'),
    path('session/<int:pk>/cancel/', views.session_cancel, name='session_cancel'),
    path('history/', views.history, name='history'),

    # Bookings
    path('bookings/', views.bookings, name='bookings'),
    path('api/bookings/save/', views.booking_save, name='booking_save'),
    path('api/bookings/<int:pk>/cancel/', views.booking_cancel, name='booking_cancel'),
    path('api/bookings/<int:pk>/check-in/', views.booking_check_in, name='booking_check_in'),

    # Plans and subscriptions
    path('plans/', views.plans, name='plans'),
    path('subscriptions/', views.subscriptions, name='subscriptions'),
    path('subscriptions/<int:pk>/', views.subscription_detail, name='subscription_detail'),
    path('api/subscriptions/sell/', views.subscription_sell, name='subscription_sell'),
    path('api/subscriptions/<int:pk>/adjust/', views.subscription_adjust, name='subscription_adjust'),
    path('api/subscriptions/<int:pk>/freeze/', views.subscription_freeze, name='subscription_freeze'),
    path('api/subscriptions/<int:pk>/unfreeze/', views.subscription_unfreeze, name='subscription_unfreeze'),
    path('api/subscriptions/<int:pk>/cancel/', views.subscription_cancel, name='subscription_cancel'),
    path('api/subscriptions/<int:pk>/reactivate/', views.subscription_reactivate, name='subscription_reactivate'),
    path('api/subscriptions/<int:pk>/renew/', views.subscription_renew, name='subscription_renew'),

    # Setup and reports
    path('spaces/', views.spaces, name='spaces'),
    path('reports/', views.reports, name='reports'),
]

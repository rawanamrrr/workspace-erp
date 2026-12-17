from django.urls import path

from . import api_v1, views

app_name = 'workspace'

urlpatterns = [
    # Floor board
    path('', views.board, name='board'),
    path('api/v1/spaces/', api_v1.spaces, name='api_v1_spaces'),
    path('api/v1/live/', api_v1.live, name='api_v1_live'),
    path('api/v1/bookings/', api_v1.bookings, name='api_v1_bookings'),
    path('api/v1/summary/', api_v1.summary, name='api_v1_summary'),
    path('api/board/', views.board_data, name='board_data'),
    path('api/customers/search/', views.customer_search, name='customer_search'),
    path('api/customers/create/', views.customer_create, name='customer_create'),

    # Visits
    path('api/check-in/', views.check_in, name='check_in'),
    path('session/<int:pk>/', views.session_detail, name='session'),
    path('session/<int:pk>/ticket/', views.session_ticket, name='session_ticket'),
    path('session/<int:pk>/preview/', views.session_preview, name='session_preview'),
    path('session/<int:pk>/bill/', views.session_bill, name='session_bill'),
    path('api/menu/', views.cafe_menu, name='cafe_menu'),
    path('session/<int:pk>/pause/', views.session_pause, name='session_pause'),
    path('session/<int:pk>/resume/', views.session_resume, name='session_resume'),
    path('session/<int:pk>/move/', views.session_move, name='session_move'),
    path('session/<int:pk>/extend/', views.session_extend, name='session_extend'),
    path('session/<int:pk>/add-seat/', views.session_add_seat, name='session_add_seat'),
    path('session/<int:pk>/leave-seat/', views.session_leave_seat, name='session_leave_seat'),
    path('session/<int:pk>/use-subscription/', views.session_use_subscription, name='session_use_subscription'),
    path('session/<int:pk>/checkout/', views.session_checkout, name='session_checkout'),
    path('session/<int:pk>/reopen/', views.session_reopen, name='session_reopen'),
    path('session/<int:pk>/undo-checkout/', views.session_undo_checkout, name='session_undo_checkout'),
    path('session/<int:pk>/split/', views.session_split, name='session_split'),
    path('session/<int:pk>/remove-item/', views.session_remove_item, name='session_remove_item'),
    path('session/<int:pk>/code/', views.session_code, name='session_code'),
    path('booking/<int:pk>/confirm/', views.booking_confirm, name='booking_confirm'),
    path('booking/<int:pk>/deposit/', views.booking_deposit, name='booking_deposit'),
    path('codes/', views.codes, name='codes'),
    path('session/<int:pk>/deposit/', views.session_deposit, name='session_deposit'),
    path('session/<int:pk>/cancel/', views.session_cancel, name='session_cancel'),
    path('history/', views.history, name='history'),

    # Visitors' internet
    path('internet/', views.internet, name='internet'),
    path('internet/data/', views.internet_data, name='internet_data'),
    path('session/<int:pk>/more-internet/', views.session_more_internet, name='session_more_internet'),
    path('session/<int:pk>/devices/', views.session_devices, name='session_devices'),
    path('session/<int:pk>/reprint-ticket/', views.session_reprint_ticket, name='session_reprint_ticket'),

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

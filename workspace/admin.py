from django.contrib import admin

from .models import Booking, Plan, Session, Space, Subscription


@admin.register(Space)
class SpaceAdmin(admin.ModelAdmin):
    list_display = ('name', 'space_type', 'capacity', 'pricing_mode', 'hourly_rate', 'day_rate', 'is_bookable', 'is_active')
    list_filter = ('space_type', 'is_active', 'is_bookable')


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ('name', 'plan_type', 'price', 'included_hours', 'validity_days', 'is_active')


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ('customer', 'plan', 'status', 'start_date', 'end_date', 'minutes_used', 'minutes_total')
    list_filter = ('status', 'plan')
    raw_id_fields = ('customer', 'order')


@admin.register(Session)
class SessionAdmin(admin.ModelAdmin):
    list_display = ('id', 'space', 'customer', 'guest_name', 'status', 'started_at', 'ended_at', 'time_amount')
    list_filter = ('status', 'space')
    raw_id_fields = ('customer', 'order', 'subscription', 'booking')


@admin.register(Booking)
class BookingAdmin(admin.ModelAdmin):
    list_display = ('space', 'customer', 'contact_name', 'start_at', 'end_at', 'status')
    list_filter = ('status', 'space')
    raw_id_fields = ('customer',)

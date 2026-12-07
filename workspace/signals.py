"""Keep a visit in step with its invoice."""
from django.db.models.signals import post_save
from django.dispatch import receiver

from sales.models import Order


@receiver(post_save, sender=Order, dispatch_uid='workspace_session_follow_order')
def follow_order(sender, instance, created, **kwargs):
    """When the visit's invoice is paid (closed), the visit is finished."""
    if created or instance.is_open or instance.order_type != Order.ORDER_TYPE_WORKSPACE:
        return
    from .models import Session
    from .services import mark_closed
    session = Session.objects.filter(order=instance, status=Session.STATUS_CHECKOUT).first()
    if session is not None and instance.status != Order.STATUS_VOID:
        mark_closed(session, instance.user)

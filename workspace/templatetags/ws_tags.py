"""Small helpers for workspace templates: ready-made WhatsApp messages to customers."""
from urllib.parse import quote

from django import template

register = template.Library()


def _wa(customer, message):
    phone = customer.whatsapp_phone() if customer is not None else ''
    return 'https://wa.me/%s?text=%s' % (phone, quote(message)) if phone else ''


def _store_name():
    try:
        from settings.models import SystemSetting
        s = SystemSetting.objects.first()
        return (getattr(s, 'store_name', '') or getattr(s, 'company_name', '') or '').strip()
    except Exception:
        return ''


@register.simple_tag
def invoice_whatsapp(order):
    """wa.me link that sends the invoice summary to the invoice's customer ('' if none)."""
    customer = getattr(order, 'customer', None)
    if customer is None:
        return ''
    name = ('%s %s' % (customer.first_name or '', customer.last_name or '')).strip()
    lines = []
    for it in order.items.filter(is_void=False).select_related('product')[:25]:
        qty = ('%f' % it.quantity).rstrip('0').rstrip('.')
        lines.append('- %s × %s = %.2f' % (it.product.name if it.product else '', qty, it.subtotal))
    store = _store_name()
    msg = 'مرحباً %s،\nفاتورة رقم %s%s بتاريخ %s:\n%s\n' % (
        name, order.pk, (' من ' + store) if store else '', order.created_at.strftime('%Y-%m-%d'), '\n'.join(lines))
    if order.discount:
        msg += 'الخصم: %.2f\n' % order.discount
    msg += 'الإجمالي: %.2f ج.م\nالمدفوع: %.2f ج.م' % (order.total_amount, order.received_amount or 0)
    rest = (order.total_amount or 0) - (order.received_amount or 0)
    if rest > 0:
        msg += '\nالمتبقي: %.2f ج.م' % rest
    msg += '\nشكراً لزيارتك 🌿'
    return _wa(customer, msg)


@register.simple_tag
def subscription_whatsapp(sub):
    """wa.me link reminding the customer that their package / subscription is ending."""
    customer = sub.customer
    name = ('%s %s' % (customer.first_name or '', customer.last_name or '')).strip()
    days = sub.days_left
    when = 'اليوم' if days <= 0 else ('غداً' if days == 1 else 'بعد %d أيام' % days)
    msg = ('مرحباً %s،\nنذكّرك بأن %s الخاصة بك تنتهي %s (%s).\nالمتبقي: %s.\n'
           'يمكنك تجديدها في أي وقت من الاستقبال. شكراً 🌿') % (
        name, sub.plan.name, when, sub.end_date.strftime('%Y-%m-%d'), sub.left_label)
    return _wa(customer, msg)

"""«حسب الموظف»: what each employee did at the reception in a period.

Everything here is read from records the reception already writes with the user who did
it: the visit timeline (SessionEvent), bookings (created_by) and subscription history
(SubscriptionLog). Nothing new is stored.
"""
from collections import defaultdict
from decimal import Decimal

from django.contrib.auth.models import User

from .models import Booking, SessionEvent, Subscription, SubscriptionLog

ZERO = Decimal('0.00')


def _name(user):
    if user is None:
        return 'غير معروف'
    return user.get_full_name() or user.username


def staff_summary(start, end):
    """One row per employee: [{'user_id', 'name', 'checkins', 'closes', 'collected',
    'cancels', 'bookings', 'subs', 'subs_amount'}], busiest first. start/end are aware
    datetimes (end exclusive)."""
    rows = defaultdict(lambda: {'checkins': 0, 'closes': 0, 'collected': ZERO, 'cancels': 0,
                                'bookings': 0, 'subs': 0, 'subs_amount': ZERO})
    events = (SessionEvent.objects.filter(created_at__gte=start, created_at__lt=end,
                                          kind__in=('checkin', 'close', 'cancel'))
              .values_list('user_id', 'kind', 'session__order__total_amount'))
    for user_id, kind, total in events:
        row = rows[user_id]
        if kind == 'checkin':
            row['checkins'] += 1
        elif kind == 'close':
            row['closes'] += 1
            row['collected'] += total or ZERO
        else:
            row['cancels'] += 1
    for user_id in (Booking.objects.filter(created_at__gte=start, created_at__lt=end)
                    .values_list('created_by_id', flat=True)):
        rows[user_id]['bookings'] += 1
    for user_id, paid in (SubscriptionLog.objects
                          .filter(created_at__gte=start, created_at__lt=end,
                                  action__in=(SubscriptionLog.ACTION_PURCHASE, SubscriptionLog.ACTION_RENEW))
                          .values_list('user_id', 'subscription__price_paid')):
        rows[user_id]['subs'] += 1
        rows[user_id]['subs_amount'] += paid or ZERO
    users = User.objects.in_bulk([u for u in rows if u])
    out = []
    for user_id, row in rows.items():
        row.update(user_id=user_id or 0, name=_name(users.get(user_id)))
        row['total'] = row['collected'] + row['subs_amount']
        out.append(row)
    out.sort(key=lambda r: (-(r['checkins'] + r['closes'] + r['cancels'] + r['bookings'] + r['subs']), r['name']))
    return out


def staff_actions(user_id, start, end, limit=400):
    """Everything one employee did in the period, newest first:
    [{'at', 'what', 'who', 'place', 'detail', 'amount', 'session_id'}]. user_id 0 = unknown."""
    who = user_id or None
    items = []
    for ev in (SessionEvent.objects.filter(user_id=who, created_at__gte=start, created_at__lt=end)
               .select_related('session__space', 'session__customer', 'session__order')
               .order_by('-created_at')[:limit]):
        s = ev.session
        items.append({'at': ev.created_at, 'what': ev.get_kind_display(), 'kind': ev.kind,
                      'who': s.display_name if s else '', 'place': s.space.name if s and s.space_id else '',
                      'detail': ev.detail,
                      'amount': (s.order.total_amount if ev.kind == 'close' and s and s.order_id else None),
                      'session_id': s.pk if s else None})
    for b in (Booking.objects.filter(created_by_id=who, created_at__gte=start, created_at__lt=end)
              .select_related('space', 'customer').order_by('-created_at')[:limit]):
        items.append({'at': b.created_at, 'what': 'حجز جديد', 'kind': 'booking',
                      'who': b.contact_name or (str(b.customer) if b.customer_id else ''),
                      'place': b.space.name if b.space_id else '', 'detail': b.start_at and 'موعده %s' % _local(b.start_at),
                      'amount': b.deposit_amount or None, 'session_id': None})
    for log in (SubscriptionLog.objects.filter(user_id=who, created_at__gte=start, created_at__lt=end)
                .select_related('subscription__plan', 'subscription__customer').order_by('-created_at')[:limit]):
        sub = log.subscription
        sold = log.action in (SubscriptionLog.ACTION_PURCHASE, SubscriptionLog.ACTION_RENEW)
        items.append({'at': log.created_at, 'what': 'اشتراك — ' + log.get_action_display(), 'kind': 'sub',
                      'who': str(sub.customer) if sub.customer_id else '', 'place': sub.plan.name if sub.plan_id else '',
                      'detail': log.note, 'amount': sub.price_paid if sold else None, 'session_id': None})
    items.sort(key=lambda i: i['at'], reverse=True)
    return items[:limit]


def _local(dt):
    from django.utils import timezone
    t = timezone.localtime(dt)
    return t.strftime('%d/%m %I:%M').replace(' 0', ' ') + (' م' if t.hour >= 12 else ' ص')

"""Numbers for the workspace part of the main dashboard: who is inside right now, how full
each place is, today's bookings, memberships, and what the period earned from time."""
from datetime import datetime, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from .models import Booking, Session, Subscription


def _day(value):
    try:
        return datetime.strptime(value, '%Y-%m-%d').date() if value else None
    except ValueError:
        return None


def _drawer():
    """Cash that should be in the drawer for the open shift (None when no shift is open)."""
    try:
        from financial.reports import _shift_summary
        from sales.utils import get_active_shift
        shift = get_active_shift()
        if shift is None:
            return None
        s = _shift_summary(shift)
        return {'opening': shift.start_balance, 'cash_in': s['cash_in'], 'cash_out': s['cash_out'],
                'expected': shift.start_balance + s['net_cash'], 'expenses': s['expenses'],
                'collected': s['sales']['received'], 'employee': shift.employee}
    except Exception:
        return None


def summary(branch, date_from=None, date_to=None):
    from . import views      # the live picture is the same one the reception screen shows
    now = timezone.now()
    today = timezone.localdate()
    board = views._board_payload(branch)['spaces']

    spaces, alerts = [], []
    inside = seats = rooms = rooms_busy = waiting_pay = 0
    for sp in board:
        running = [s for s in sp['sessions'] if s['status'] != Session.STATUS_CHECKOUT]
        waiting_pay += len(sp['sessions']) - len(running)
        inside += sp['used']
        if sp['per_person']:
            seats += sp['capacity']
            percent = round(100 * sp['used'] / sp['capacity']) if sp['capacity'] else 0
            label = '%d من %d' % (sp['used'], sp['capacity'])
        else:
            rooms += 1
            busy = sp['state'] == 'busy'
            rooms_busy += 1 if busy else 0
            percent = 100 if busy else 0
            label = 'مشغولة' if busy else ('محجوزة الآن' if sp['state'] == 'reserved' else 'شاغرة')
        spaces.append({'name': sp['name'], 'icon': sp['icon'], 'per_person': sp['per_person'],
                       'percent': min(100, percent), 'label': label, 'state': sp['state'],
                       'next': sp['booking']})
        for s in running:
            if s.get('left') is not None and s['left'] <= s.get('warn', 0):
                mins = abs(s['left']) // 60
                alerts.append({'over': s['left'] <= 0, 'name': s['name'], 'space': sp['name'],
                               'text': ('انتهى وقته منذ %d د' % mins) if s['left'] <= 0 else ('باقي %d د' % max(1, mins))})
            elif s.get('forgotten'):
                alerts.append({'over': True, 'name': s['name'], 'space': sp['name'], 'text': 'جلسة مفتوحة منذ مدة طويلة'})

    # Who is here right now, and what each of them owes so far.
    from . import services
    people, open_total = [], Decimal('0.00')
    open_visits = list(Session.objects.filter(branch=branch, status__in=Session.OPEN_STATUSES)
                       .select_related('customer', 'space', 'order', 'subscription__plan', 'discount_code')
                       .prefetch_related('segments', 'seats').order_by('started_at'))
    views._attach_cafe(open_visits)
    for v in open_visits:
        waiting = v.status == Session.STATUS_CHECKOUT
        if waiting:
            owed = v.order.total_amount if v.order else Decimal('0.00')
        else:
            time_total = services.preview(v, now)['time_total']
            owed = max(Decimal('0.00'), time_total + v.cafe_sum - services.paid_deposits(v)[0]
                       - services.time_discount_for(v, time_total)[0])
        mins = views._billable_seconds(v, now) // 60
        people.append({'name': v.display_name, 'space': v.space.name, 'started': v.started_at,
                       'stay': '%d:%02d' % divmod(mins, 60), 'owed': owed, 'waiting': waiting,
                       'people': v.party_size})
        open_total += owed

    day_start = timezone.make_aware(datetime.combine(today, datetime.min.time()))
    todays = (Booking.objects.filter(space__branch=branch, start_at__gte=day_start,
                                     start_at__lt=day_start + timedelta(days=1))
              .exclude(status__in=[Booking.STATUS_CANCELLED, Booking.STATUS_NO_SHOW])
              .select_related('space', 'customer').order_by('start_at'))
    coming = [b for b in todays if b.status == Booking.STATUS_BOOKED and b.end_at > now]

    subs = Subscription.objects.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today)
    expiring = list(subs.filter(end_date__lte=today + timedelta(days=7))
                    .select_related('customer', 'plan').order_by('end_date')[:6])

    # The period the rest of the dashboard is showing (today when nothing is picked).
    start, end = _day(date_from) or (None if date_to else today), _day(date_to) or today
    # Day bounds as real times (not "__date"), so the database can use its index
    # instead of converting every visit of every past day.
    def _at(d):
        return timezone.make_aware(datetime.combine(d, datetime.min.time()))
    end_at = _at(end + timedelta(days=1))
    visits = Session.objects.filter(branch=branch).exclude(status=Session.STATUS_CANCELLED)
    ended = visits.filter(status__in=[Session.STATUS_CHECKOUT, Session.STATUS_CLOSED], ended_at__lt=end_at)
    started = visits.filter(started_at__lt=end_at)
    sold = Subscription.objects.filter(start_date__lte=end)
    if start:
        ended, started, sold = (ended.filter(ended_at__gte=_at(start)), started.filter(started_at__gte=_at(start)),
                                sold.filter(start_date__gte=start))
    agg = ended.aggregate(money=Sum('time_amount'), minutes=Sum('billed_minutes'))
    ended_count = ended.count()
    minutes = agg['minutes'] or 0
    avg = round(minutes / ended_count) if ended_count else 0

    return {
        'people': people, 'open_total': open_total, 'cash': _drawer(),
        'has_spaces': bool(board),
        'inside': inside, 'seats': seats,
        'seat_percent': round(100 * sum(s['used'] for s in board if s['per_person']) / seats) if seats else 0,
        'rooms': rooms, 'rooms_busy': rooms_busy, 'waiting_pay': waiting_pay,
        'spaces': spaces, 'alerts': alerts[:6],
        'bookings_today': todays.count(), 'bookings_coming': coming[:5], 'bookings_coming_count': len(coming),
        'subs_active': subs.count(), 'subs_expiring': expiring,
        'visits': started.count(), 'time_revenue': agg['money'] or Decimal('0.00'),
        'hours': round(minutes / 60, 1), 'avg_stay': '%d س %d د' % (avg // 60, avg % 60) if avg >= 60 else '%d د' % avg,
        'subs_sold': sold.count(), 'subs_revenue': sold.aggregate(m=Sum('price_paid'))['m'] or Decimal('0.00'),
    }

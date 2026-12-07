"""Workspace screens and their JSON actions. Rules live in services.py; views stay thin."""
import json
from datetime import datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import has_permission, require_permission
from crm.models import Customer

from . import billing, services
from .models import (
    Booking, Plan, Session, SessionSeat, Space, Subscription, SubscriptionLog,
)
from .services import WorkspaceError


# ── helpers ─────────────────────────────────────────────────────────────────────────────
def _branch(request):
    from restaurant.views import _active_branch
    branch, _ = _active_branch(request)
    return branch


def api(view):
    """JSON action: parses the body into request.json and turns rule errors into messages."""
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        try:
            request.json = json.loads(request.body or b'{}') if request.body else {}
        except ValueError:
            return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)
        try:
            return view(request, *args, **kwargs)
        except WorkspaceError as exc:
            return JsonResponse({'status': 'error', 'message': str(exc)}, status=400)
    return wrapper


def _ok(**data):
    data['status'] = 'ok'
    return JsonResponse(data)


def _customer_name(c):
    return ('%s %s' % (c.first_name or '', c.last_name or '')).strip()


def _parse_local(value):
    """'2026-01-10T14:30' (local time) → aware datetime, or None."""
    if not value:
        return None
    try:
        naive = datetime.strptime(value[:16], '%Y-%m-%dT%H:%M')
    except ValueError:
        raise WorkspaceError('صيغة التاريخ/الوقت غير صحيحة.')
    return timezone.make_aware(naive, timezone.get_current_timezone())


def _iso(dt):
    return timezone.localtime(dt).strftime('%Y-%m-%dT%H:%M') if dt else None


def _hm(dt):
    return timezone.localtime(dt).strftime('%H:%M') if dt else ''


def _billable_seconds(session, now):
    total = 0
    for seg in session.segments.all():
        end = seg.ended_at or now
        if end > seg.started_at:
            total += (end - seg.started_at).total_seconds()
    return int(total)


def _session_card(session, now, forgotten_hours):
    open_secs = (now - session.started_at).total_seconds()
    return {
        'id': session.pk,
        'name': session.display_name,
        'people': session.party_size,
        'status': session.status,
        'status_label': session.get_status_display(),
        'started': _hm(session.started_at),
        'seconds': _billable_seconds(session, now),
        'running': session.status == Session.STATUS_ACTIVE,
        'forgotten': bool(forgotten_hours and session.is_running and open_secs > forgotten_hours * 3600),
        'member': session.subscription_id is not None,
        'order_id': session.order_id,
        'url': reverse('workspace:session', args=[session.pk]),
    }


def _board_payload(branch):
    from settings.policies import get_policy
    now = timezone.now()
    forgotten_hours = services.forgotten_after_hours()
    warn = int(get_policy('workspace.booking_warn_minutes') or 0)
    spaces = list(Space.objects.filter(branch=branch, is_active=True))
    sessions = (Session.objects.filter(branch=branch, status__in=Session.OPEN_STATUSES)
                .select_related('customer', 'space').prefetch_related('segments'))
    by_space = {}
    for s in sessions:
        by_space.setdefault(s.space_id, []).append(s)
    day_end = now + timedelta(hours=24)
    upcoming = {}
    for b in (Booking.objects.filter(space__in=spaces, status=Booking.STATUS_BOOKED,
                                     end_at__gt=now, start_at__lt=day_end)
              .select_related('customer').order_by('start_at')):
        upcoming.setdefault(b.space_id, b)
    out = []
    for sp in spaces:
        sess = by_space.get(sp.pk, [])
        running = [s for s in sess if s.is_running]
        used = sum(s.party_size for s in running)
        nb = upcoming.get(sp.pk)
        booking = None
        if nb:
            booking = {
                'id': nb.pk, 'name': nb.display_name, 'start': _hm(nb.start_at), 'end': _hm(nb.end_at),
                'now': nb.start_at <= now,
                'soon': nb.start_at > now and nb.start_at <= now + timedelta(minutes=warn),
                'people': nb.people_count,
            }
        if sp.is_per_person:
            state = 'full' if used >= sp.capacity else ('busy' if used else 'free')
        else:
            state = 'busy' if running else ('reserved' if booking and booking['now'] else 'free')
        out.append({
            'id': sp.pk, 'name': sp.name, 'type': sp.space_type, 'type_label': sp.get_space_type_display(),
            'icon': sp.icon, 'capacity': sp.capacity, 'per_person': sp.is_per_person,
            'rate': float(sp.hourly_rate), 'day_rate': float(sp.day_rate) if sp.day_rate else None,
            'bookable': sp.is_bookable, 'used': used, 'state': state,
            'sessions': [_session_card(s, now, forgotten_hours) for s in sess],
            'booking': booking,
        })
    return {
        'spaces': out,
        'stats': {
            'people': sum(s['used'] for s in out),
            'sessions': sum(1 for s in sessions if s.is_running),
            'awaiting_payment': sum(1 for s in sessions if s.status == Session.STATUS_CHECKOUT),
            'forgotten': sum(1 for sp in out for c in sp['sessions'] if c['forgotten']),
        },
        'server_time': now.isoformat(),
    }


# ── floor board ─────────────────────────────────────────────────────────────────────────
@login_required
@require_permission('workspace', 'view')
def board(request):
    branch = _branch(request)
    if branch is None:
        messages.error(request, 'لا يوجد فرع نشط.')
        return redirect('dashboard')
    from sales.utils import get_active_shift
    return render(request, 'workspace/board.html', {
        'branch': branch,
        'payload': _board_payload(branch),
        'type_choices': Space.TYPE_CHOICES,
        'has_spaces': Space.objects.filter(branch=branch, is_active=True).exists(),
        'shift_open': get_active_shift() is not None,
        'can_checkin': has_permission(request.user, 'workspace', 'checkin'),
        'can_setup': has_permission(request.user, 'workspace', 'setup'),
    })


@login_required
@require_permission('workspace', 'view')
@require_GET
def board_data(request):
    branch = _branch(request)
    if branch is None:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)
    return _ok(**_board_payload(branch))


def _subscription_json(sub):
    remaining = sub.minutes_remaining
    return {
        'id': sub.pk, 'plan': sub.plan.name, 'state': sub.state_label, 'usable': sub.is_usable,
        'remaining': 'غير محدود' if remaining is None else billing.format_minutes(remaining),
        'end_date': sub.end_date.strftime('%Y-%m-%d'), 'days_left': sub.days_left,
        'types': sub.plan.space_type_list,
    }


@login_required
@require_permission('workspace', 'view')
@require_GET
def customer_search(request):
    q = (request.GET.get('q') or '').strip()
    if len(q) < 2:
        return _ok(results=[])
    qs = Customer.objects.filter(Q(phone__icontains=q) | Q(phone2__icontains=q)
                                 | Q(first_name__icontains=q) | Q(last_name__icontains=q))[:8]
    results = []
    for c in qs:
        open_session = Session.objects.filter(customer=c, status__in=Session.RUNNING_STATUSES).first()
        results.append({
            'id': c.pk, 'name': _customer_name(c), 'phone': c.phone,
            'subscriptions': [_subscription_json(s) for s in services.usable_subscriptions(c)],
            'open_session': open_session.pk if open_session else None,
            'visits': Session.objects.filter(customer=c).exclude(status=Session.STATUS_CANCELLED).count(),
        })
    return _ok(results=results)


@login_required
@require_permission('workspace', 'checkin')
@require_POST
@api
def customer_create(request):
    name = (request.json.get('name') or '').strip()
    phone = (request.json.get('phone') or '').strip()
    if not name or not phone:
        raise WorkspaceError('اكتب الاسم ورقم الهاتف.')
    if Customer.objects.filter(phone=phone).exists():
        raise WorkspaceError('رقم الهاتف مسجل لعميل آخر.')
    first, _, last = name.partition(' ')
    c = Customer.objects.create(first_name=first, last_name=last, phone=phone)
    return _ok(customer={'id': c.pk, 'name': _customer_name(c), 'phone': c.phone,
                         'subscriptions': [], 'open_session': None, 'visits': 0})


# ── visits ──────────────────────────────────────────────────────────────────────────────
@login_required
@require_permission('workspace', 'checkin')
@require_POST
@api
def check_in(request):
    data = request.json
    branch = _branch(request)
    space = get_object_or_404(Space, pk=data.get('space_id'), branch=branch)
    customer = Customer.objects.filter(pk=data.get('customer_id')).first() if data.get('customer_id') else None
    sub = None
    if data.get('subscription_id'):
        sub = get_object_or_404(Subscription, pk=data['subscription_id'])
    booking = None
    if data.get('booking_id'):
        booking = get_object_or_404(Booking, pk=data['booking_id'], space=space)
        if booking.status != Booking.STATUS_BOOKED:
            raise WorkspaceError('الحجز «%s».' % booking.get_status_display())
        customer = customer or booking.customer
    if customer is None and not (data.get('guest_name') or '').strip():
        raise WorkspaceError('اختر عميلاً أو اكتب اسم الزائر.')
    session = services.check_in(
        branch=branch, space=space, user=request.user, customer=customer,
        guest_name=data.get('guest_name') or '', people=data.get('people') or 1,
        subscription=sub, booking=booking, notes=data.get('notes') or '')
    return _ok(session_id=session.pk, url=reverse('workspace:session', args=[session.pk]))


def _session_context(session):
    now = timezone.now()
    pv = services.preview(session)
    order = session.order
    time_item_ids = set(session.lines.values_list('order_item_id', flat=True))
    cafe_items, cafe_total = [], Decimal('0.00')
    if order is not None:
        for it in order.items.filter(is_void=False).select_related('product'):
            if it.pk in time_item_ids:
                continue
            cafe_items.append(it)
            cafe_total += it.subtotal
    seats = []
    for i, row in enumerate(pv['rows'], start=1):
        seat = row['seat']
        seats.append({
            'id': seat.pk, 'n': i, 'label': seat.label, 'joined': _hm(seat.joined_at),
            'left': _hm(seat.left_at) if seat.left_at else '', 'billed': seat.billed,
            'member': seat.uses_subscription, 'minutes': billing.format_minutes(row['minutes']),
            'amount': row['amount'],
        })
    return {
        'session': session, 'order': order, 'preview': pv, 'seats': seats,
        'cafe_items': cafe_items, 'cafe_total': cafe_total,
        'running_total': cafe_total + pv['time_total'],
        'elapsed': billing.format_minutes(pv['elapsed_minutes']),
        'covered_label': billing.format_minutes(
            session.covered_minutes if session.status in (Session.STATUS_CHECKOUT, Session.STATUS_CLOSED)
            else pv['covered_minutes']),
        'billable_seconds': _billable_seconds(session, now),
        'events': session.events.select_related('user').all(),
        'pauses': session.pauses.all(),
        'open_pause': session.pauses.filter(ended_at__isnull=True).first(),
    }


@login_required
@require_permission('workspace', 'view')
def session_detail(request, pk):
    session = get_object_or_404(Session.objects.select_related('space', 'customer', 'order', 'subscription__plan',
                                                               'booking', 'opened_by', 'closed_by'), pk=pk)
    ctx = _session_context(session)
    forgotten_hours = services.forgotten_after_hours()
    other_spaces = Space.objects.filter(branch=session.branch, is_active=True).exclude(pk=session.space_id)
    user = request.user
    ctx.update({
        'other_spaces': other_spaces,
        'usable_subs': services.usable_subscriptions(session.customer, session.space.space_type)
                       if session.is_running and session.subscription_id is None else [],
        'forgotten': bool(forgotten_hours and session.is_running
                          and (timezone.now() - session.started_at).total_seconds() > forgotten_hours * 3600),
        'now_local': _iso(timezone.now()),
        'started_local': _iso(session.started_at),
        'can_checkin': has_permission(user, 'workspace', 'checkin'),
        'can_checkout': has_permission(user, 'workspace', 'checkout'),
        'can_manage': has_permission(user, 'workspace', 'manage_sessions'),
        'can_order': has_permission(user, 'waiter', 'view'),
        'rules': services.get_rules(),
    })
    return render(request, 'workspace/session.html', ctx)


def _session_action(permission):
    """Decorator: POST JSON action on one session, guarded by a workspace permission."""
    def deco(fn):
        @login_required
        @require_permission('workspace', permission)
        @require_POST
        @api
        @wraps(fn)
        def wrapper(request, pk):
            session = get_object_or_404(Session, pk=pk)
            result = fn(request, session) or {}
            return _ok(url=reverse('workspace:session', args=[session.pk]), **result)
        return wrapper
    return deco


@_session_action('checkin')
def session_pause(request, session):
    services.pause(session, request.user, request.json.get('reason'))


@_session_action('checkin')
def session_resume(request, session):
    services.resume(session, request.user)


@_session_action('checkin')
def session_move(request, session):
    space = get_object_or_404(Space, pk=request.json.get('space_id'), branch=session.branch)
    services.move(session, space, request.user)


@_session_action('checkin')
def session_add_seat(request, session):
    services.add_seat(session, request.user, request.json.get('label') or '')


@_session_action('checkin')
def session_leave_seat(request, session):
    seat = None
    if request.json.get('seat_id'):
        seat = get_object_or_404(SessionSeat, pk=request.json['seat_id'], session=session)
    elif session.space.is_per_person:
        seat = session.seats.filter(left_at__isnull=True).order_by('-joined_at', '-id').first()
    services.leave_seat(session, seat, request.user)


@_session_action('checkin')
def session_use_subscription(request, session):
    """Attach one of the customer's usable subscriptions to a running visit."""
    if not session.is_running:
        raise WorkspaceError('الجلسة ليست جارية.')
    sub = get_object_or_404(Subscription, pk=request.json.get('subscription_id'), customer=session.customer)
    if not sub.is_usable or not sub.plan.covers(session.space.space_type):
        raise WorkspaceError('الاشتراك غير صالح لهذه الجلسة.')
    session.subscription = sub
    session.save(update_fields=['subscription'])
    first = session.seats.order_by('joined_at', 'id').first()
    if first and not first.billed:
        first.uses_subscription = True
        first.save(update_fields=['uses_subscription'])


@_session_action('checkout')
def session_checkout(request, session):
    ended_at = _parse_local(request.json.get('ended_at'))
    if ended_at is not None and not has_permission(request.user, 'workspace', 'manage_sessions'):
        raise WorkspaceError('تعديل وقت الخروج يحتاج صلاحية «إدارة الجلسات».')
    session = services.checkout(session, request.user, ended_at=ended_at, reason=request.json.get('reason') or '')
    return {'pay_url': reverse('restaurant:waiter_order_no_table', args=[session.order_id]),
            'total': float(session.order.total_amount)}


@_session_action('manage_sessions')
def session_reopen(request, session):
    services.reopen(session, request.user)


@_session_action('manage_sessions')
def session_cancel(request, session):
    services.cancel(session, request.user, request.json.get('reason'))


@login_required
@require_permission('workspace', 'view')
@require_GET
def session_preview(request, pk):
    session = get_object_or_404(Session, pk=pk)
    pv = services.preview(session)
    order = session.order
    time_ids = set(session.lines.values_list('order_item_id', flat=True))
    cafe_total = sum((i.subtotal for i in order.items.filter(is_void=False) if i.pk not in time_ids),
                     Decimal('0.00')) if order else Decimal('0.00')
    return _ok(time_total=float(pv['time_total']), cafe_total=float(cafe_total),
               total=float(pv['time_total'] + cafe_total), status=session.status,
               seconds=_billable_seconds(session, timezone.now()),
               covered=billing.format_minutes(pv['covered_minutes']))


# ── history ─────────────────────────────────────────────────────────────────────────────
@login_required
@require_permission('workspace', 'view')
def history(request):
    qs = Session.objects.select_related('space', 'customer', 'order').exclude(status=Session.STATUS_CANCELLED)
    customer = None
    if request.GET.get('customer'):
        customer = Customer.objects.filter(pk=request.GET['customer']).first()
        if customer:
            qs = qs.filter(customer=customer)
    q = (request.GET.get('q') or '').strip()
    if q:
        qs = qs.filter(Q(customer__phone__icontains=q) | Q(customer__first_name__icontains=q)
                       | Q(customer__last_name__icontains=q) | Q(guest_name__icontains=q))
    date_from, date_to = request.GET.get('from') or '', request.GET.get('to') or ''
    if date_from:
        qs = qs.filter(started_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(started_at__date__lte=date_to)
    if request.GET.get('space'):
        qs = qs.filter(space_id=request.GET['space'])
    summary = None
    if customer:
        agg = qs.filter(status=Session.STATUS_CLOSED).aggregate(
            n=Count('id'), minutes=Sum('billed_minutes'), covered=Sum('covered_minutes'), amount=Sum('time_amount'))
        last = qs.first()
        summary = {
            'visits': qs.count(),
            'hours': billing.format_minutes((agg['minutes'] or 0) + (agg['covered'] or 0)),
            'amount': agg['amount'] or Decimal('0.00'),
            'last': last.started_at if last else None,
            'subscriptions': Subscription.objects.filter(customer=customer).select_related('plan')[:6],
        }
    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    for s in page:
        s.total_minutes = billing.format_minutes(s.billed_minutes + s.covered_minutes)
    params = request.GET.copy()
    params.pop('page', None)
    return render(request, 'workspace/history.html', {
        'page': page, 'customer': customer, 'summary': summary, 'q': q,
        'date_from': date_from, 'date_to': date_to,
        'spaces': Space.objects.all(), 'space_id': request.GET.get('space') or '',
        'querystring': params.urlencode(),
    })


# ── bookings ────────────────────────────────────────────────────────────────────────────
DAY_START_HOUR, DAY_END_HOUR = 7, 24


def _booking_json(b):
    return {
        'id': b.pk, 'space_id': b.space_id, 'space': b.space.name, 'name': b.display_name,
        'phone': b.customer.phone if b.customer_id else b.contact_phone, 'title': b.title,
        'start': _iso(b.start_at), 'end': _iso(b.end_at), 'start_hm': _hm(b.start_at), 'end_hm': _hm(b.end_at),
        'people': b.people_count, 'status': b.status, 'status_label': b.get_status_display(),
        'notes': b.notes, 'session_id': b.session.pk if hasattr(b, 'session') else None,
        'date': timezone.localtime(b.start_at).strftime('%Y-%m-%d'),
    }


@login_required
@require_permission('workspace', 'bookings')
def bookings(request):
    """Cashier-style reception screen: pick a place card, then either «بدء الآن» (the visit
    starts this second, no time to type) or book a later time by tapping it. The page gets one
    day's bookings plus who is inside right now as JSON and works out free/busy itself."""
    branch = _branch(request)
    try:
        day = datetime.strptime(request.GET.get('date') or '', '%Y-%m-%d').date()
    except ValueError:
        day = timezone.localdate()
    tz = timezone.get_current_timezone()
    day_start = timezone.make_aware(datetime.combine(day, time(0, 0)), tz)
    day_end = day_start + timedelta(days=1)
    spaces = list(Space.objects.filter(branch=branch, is_active=True))
    day_bookings = (Booking.objects.filter(space__in=spaces, start_at__lt=day_end, end_at__gt=day_start)
                    .exclude(status__in=[Booking.STATUS_CANCELLED, Booking.STATUS_NO_SHOW])
                    .select_related('space', 'customer', 'session').order_by('start_at'))
    upcoming = (Booking.objects.filter(space__in=spaces, status=Booking.STATUS_BOOKED, end_at__gte=timezone.now())
                .select_related('space', 'customer', 'session').order_by('start_at')[:30])
    today = timezone.localdate()
    return render(request, 'workspace/bookings.html', {
        'day': day, 'today': today, 'has_spaces': bool(spaces),
        'payload': {
            'day': day.strftime('%Y-%m-%d'), 'today': today.strftime('%Y-%m-%d'),
            'now': _iso(timezone.now()),
            'first_hour': DAY_START_HOUR, 'last_hour': DAY_END_HOUR,
            'selected_space': request.GET.get('space') or '',
            'open_booking': request.GET.get('booking') or '',
            'mode': request.GET.get('mode') or '',
            'spaces': [{'id': s.pk, 'name': s.name, 'type': s.space_type, 'type_label': s.get_space_type_display(),
                        'icon': s.icon, 'capacity': s.capacity, 'rate': float(s.hourly_rate),
                        'per_person': s.is_per_person, 'bookable': s.is_bookable} for s in spaces],
            # who is inside right now: {space id: {used, state, sessions}} — refreshed by board_data
            'live': {str(sp['id']): {'used': sp['used'], 'state': sp['state'], 'sessions': sp['sessions']}
                     for sp in _board_payload(branch)['spaces']},
            'bookings': [_booking_json(b) for b in day_bookings],
            'upcoming': [_booking_json(b) for b in upcoming],
        },
        'can_checkin': has_permission(request.user, 'workspace', 'checkin'),
        'can_checkout': has_permission(request.user, 'workspace', 'checkout'),
        'can_order': has_permission(request.user, 'waiter', 'view'),
        'can_setup': has_permission(request.user, 'workspace', 'setup'),
    })


@login_required
@require_permission('workspace', 'bookings')
@require_POST
@api
def booking_save(request):
    data = request.json
    space = get_object_or_404(Space, pk=data.get('space_id'), branch=_branch(request))
    start_at, end_at = _parse_local(data.get('start')), _parse_local(data.get('end'))
    if not start_at or not end_at:
        raise WorkspaceError('حدد وقت البداية والنهاية.')
    if data.get('id'):
        booking = get_object_or_404(Booking, pk=data['id'])
        services.update_booking(booking, start_at=start_at, end_at=end_at, people=data.get('people') or 1,
                                user=request.user, space=space, title=data.get('title') or '',
                                notes=data.get('notes') or '')
    else:
        customer = Customer.objects.filter(pk=data.get('customer_id')).first() if data.get('customer_id') else None
        if customer is None and not (data.get('contact_name') or '').strip():
            raise WorkspaceError('اختر عميلاً أو اكتب اسم صاحب الحجز.')
        booking = services.create_booking(
            space=space, start_at=start_at, end_at=end_at, user=request.user, customer=customer,
            contact_name=data.get('contact_name') or '', contact_phone=data.get('contact_phone') or '',
            title=data.get('title') or '', people=data.get('people') or 1, notes=data.get('notes') or '')
    return _ok(id=booking.pk)


@login_required
@require_permission('workspace', 'bookings')
@require_POST
@api
def booking_cancel(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    services.cancel_booking(booking, request.user, request.json.get('reason') or '',
                            no_show=bool(request.json.get('no_show')))
    return _ok()


@login_required
@require_permission('workspace', 'checkin')
@require_POST
@api
def booking_check_in(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    session = services.check_in_booking(booking, request.user, _branch(request))
    return _ok(url=reverse('workspace:session', args=[session.pk]))


# ── setup: spaces and plans ─────────────────────────────────────────────────────────────
def _dec(value, default=None):
    if value in (None, ''):
        return default
    try:
        return Decimal(str(value))
    except InvalidOperation:
        raise WorkspaceError('قيمة رقمية غير صحيحة.')


@login_required
@require_permission('workspace', 'setup')
def spaces(request):
    branch = _branch(request)
    if request.method == 'POST':
        try:
            action = request.POST.get('action')
            if action == 'delete':
                sp = get_object_or_404(Space, pk=request.POST.get('id'), branch=branch)
                if sp.sessions.exists() or sp.bookings.exists():
                    sp.is_active = False
                    sp.save(update_fields=['is_active'])
                    messages.success(request, 'للمساحة سجل سابق، فتم إيقافها بدلاً من حذفها.')
                else:
                    sp.delete()
                    messages.success(request, 'تم حذف المساحة.')
            else:
                sp = get_object_or_404(Space, pk=request.POST['id'], branch=branch) if request.POST.get('id') else Space(branch=branch)
                name = (request.POST.get('name') or '').strip()
                if not name:
                    raise WorkspaceError('اكتب اسم المساحة.')
                if Space.objects.filter(branch=branch, name=name).exclude(pk=sp.pk).exists():
                    raise WorkspaceError('يوجد مساحة بنفس الاسم.')
                sp.name = name
                sp.space_type = request.POST.get('space_type') if request.POST.get('space_type') in dict(Space.TYPE_CHOICES) else Space.TYPE_OPEN
                sp.capacity = max(1, int(request.POST.get('capacity') or 1))
                sp.pricing_mode = (request.POST.get('pricing_mode') if request.POST.get('pricing_mode') in dict(Space.PRICING_CHOICES)
                                   else (Space.PRICING_PER_PERSON if sp.space_type in Space.PER_PERSON_TYPES else Space.PRICING_FLAT))
                sp.hourly_rate = _dec(request.POST.get('hourly_rate'), Decimal('0'))
                sp.day_rate = _dec(request.POST.get('day_rate'))
                sp.is_bookable = request.POST.get('is_bookable') == 'on'
                sp.is_active = request.POST.get('is_active', 'on') == 'on'
                sp.sort_order = int(request.POST.get('sort_order') or 0)
                sp.notes = (request.POST.get('notes') or '').strip()[:200]
                sp.save()
                messages.success(request, 'تم حفظ المساحة.')
        except (WorkspaceError, ValueError) as exc:
            messages.error(request, str(exc) if isinstance(exc, WorkspaceError) else 'قيمة غير صحيحة.')
        return redirect('workspace:spaces')
    all_spaces = Space.objects.filter(branch=branch)
    return render(request, 'workspace/spaces.html', {
        'branch': branch, 'spaces': all_spaces, 'type_choices': Space.TYPE_CHOICES,
        'pricing_choices': Space.PRICING_CHOICES,
        'per_person_types': json.dumps(list(Space.PER_PERSON_TYPES)),
        'bookable_types': json.dumps(list(Space.BOOKABLE_TYPES)),
        'rules': services.get_rules(),
    })


@login_required
@require_permission('workspace', 'setup')
def plans(request):
    if request.method == 'POST':
        try:
            action = request.POST.get('action')
            if action == 'delete':
                plan = get_object_or_404(Plan, pk=request.POST.get('id'))
                if plan.subscriptions.exists():
                    plan.is_active = False
                    plan.save(update_fields=['is_active'])
                    messages.success(request, 'للخطة مشتركون، فتم إيقاف بيعها بدلاً من حذفها.')
                else:
                    plan.delete()
                    messages.success(request, 'تم حذف الخطة.')
            else:
                plan = get_object_or_404(Plan, pk=request.POST['id']) if request.POST.get('id') else Plan()
                name = (request.POST.get('name') or '').strip()
                if not name:
                    raise WorkspaceError('اكتب اسم الخطة.')
                if Plan.objects.filter(name=name).exclude(pk=plan.pk).exists():
                    raise WorkspaceError('يوجد خطة بنفس الاسم.')
                plan.name = name
                plan.plan_type = request.POST.get('plan_type') if request.POST.get('plan_type') in dict(Plan.TYPE_CHOICES) else Plan.TYPE_PACKAGE
                plan.price = _dec(request.POST.get('price'), Decimal('0'))
                plan.included_hours = _dec(request.POST.get('included_hours'))
                plan.validity_days = max(1, int(request.POST.get('validity_days') or 1))
                valid_types = dict(Space.TYPE_CHOICES)
                plan.space_types = ','.join(t for t in request.POST.getlist('space_types') if t in valid_types)
                plan.cafe_discount_percent = _dec(request.POST.get('cafe_discount_percent'), Decimal('0'))
                plan.max_freeze_days = int(request.POST.get('max_freeze_days') or 0)
                plan.is_active = request.POST.get('is_active', 'on') == 'on'
                plan.save()
                services.plan_product(plan)
                messages.success(request, 'تم حفظ الخطة.')
        except (WorkspaceError, ValueError) as exc:
            messages.error(request, str(exc) if isinstance(exc, WorkspaceError) else 'قيمة غير صحيحة.')
        return redirect('workspace:plans')
    all_plans = Plan.objects.annotate(active_count=Count('subscriptions', filter=Q(subscriptions__status=Subscription.STATUS_ACTIVE)))
    for p in all_plans:
        p.type_labels = [dict(Space.TYPE_CHOICES)[t] for t in p.space_type_list]
    return render(request, 'workspace/plans.html', {
        'plans': all_plans, 'plan_types': Plan.TYPE_CHOICES, 'type_choices': Space.TYPE_CHOICES,
    })


# ── subscriptions ───────────────────────────────────────────────────────────────────────
@login_required
@require_permission('workspace', 'sell')
def subscriptions(request):
    today = timezone.localdate()
    qs = Subscription.objects.select_related('customer', 'plan', 'space')
    state = request.GET.get('state') or 'active'
    if state == 'active':
        qs = qs.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today)
    elif state == 'expiring':
        qs = qs.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today, end_date__lte=today + timedelta(days=7))
    elif state == 'frozen':
        qs = qs.filter(status=Subscription.STATUS_FROZEN)
    elif state == 'expired':
        qs = qs.filter(status=Subscription.STATUS_ACTIVE, end_date__lt=today)
    elif state == 'cancelled':
        qs = qs.filter(status=Subscription.STATUS_CANCELLED)
    q = (request.GET.get('q') or '').strip()
    if q:
        qs = qs.filter(Q(customer__phone__icontains=q) | Q(customer__first_name__icontains=q)
                       | Q(customer__last_name__icontains=q) | Q(plan__name__icontains=q))
    page = Paginator(qs, 40).get_page(request.GET.get('page'))
    for s in page:
        s.remaining_label = 'غير محدود' if s.minutes_remaining is None else billing.format_minutes(s.minutes_remaining)
    base = Subscription.objects.all()
    counts = {
        'active': base.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today).count(),
        'expiring': base.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today,
                                end_date__lte=today + timedelta(days=7)).count(),
        'frozen': base.filter(status=Subscription.STATUS_FROZEN).count(),
        'expired': base.filter(status=Subscription.STATUS_ACTIVE, end_date__lt=today).count(),
        'cancelled': base.filter(status=Subscription.STATUS_CANCELLED).count(),
    }
    return render(request, 'workspace/subscriptions.html', {
        'page': page, 'state': state, 'q': q, 'counts': counts,
        'plans_json': json.dumps([{'id': p.pk, 'name': p.name, 'price': float(p.price), 'type': p.get_plan_type_display(),
                                   'hours': float(p.included_hours) if p.included_hours is not None else None,
                                   'days': p.validity_days} for p in Plan.objects.filter(is_active=True)]),
        'desks_json': json.dumps([{'id': s.pk, 'name': s.name} for s in
                                  Space.objects.filter(is_active=True, space_type__in=[Space.TYPE_DESK, Space.TYPE_OFFICE])]),
        'has_plans': Plan.objects.filter(is_active=True).exists(),
    })


@login_required
@require_permission('workspace', 'sell')
def subscription_detail(request, pk):
    sub = get_object_or_404(Subscription.objects.select_related('customer', 'plan', 'space', 'order', 'created_by'), pk=pk)
    remaining = sub.minutes_remaining
    pct = 0
    if sub.minutes_total:
        pct = min(100, int(sub.minutes_used * 100 / sub.minutes_total))
    logs = list(sub.logs.select_related('user'))
    for log in logs:
        log.minutes_abs = billing.format_minutes(abs(log.minutes_delta))
    return render(request, 'workspace/subscription_detail.html', {
        'sub': sub, 'logs': logs,
        'sessions': sub.sessions.select_related('space')[:20],
        'used_label': billing.format_minutes(sub.minutes_used),
        'total_label': 'غير محدود' if sub.minutes_total is None else billing.format_minutes(sub.minutes_total),
        'remaining_label': 'غير محدود' if remaining is None else billing.format_minutes(remaining),
        'used_pct': pct,
        'can_manage': has_permission(request.user, 'workspace', 'manage_subscriptions'),
    })


@login_required
@require_permission('workspace', 'sell')
@require_POST
@api
def subscription_sell(request):
    data = request.json
    customer = get_object_or_404(Customer, pk=data.get('customer_id'))
    plan = get_object_or_404(Plan, pk=data.get('plan_id'))
    space = Space.objects.filter(pk=data.get('space_id')).first() if data.get('space_id') else None
    start = None
    if data.get('start_date'):
        try:
            start = datetime.strptime(data['start_date'], '%Y-%m-%d').date()
        except ValueError:
            raise WorkspaceError('تاريخ البداية غير صحيح.')
    sub, order = services.sell_plan(customer=customer, plan=plan, user=request.user, branch=_branch(request),
                                    space=space, start_date=start)
    return _ok(id=sub.pk, pay_url=reverse('restaurant:waiter_order_no_table', args=[order.pk]),
               url=reverse('workspace:subscription_detail', args=[sub.pk]))


def _subscription_action(fn):
    @login_required
    @require_permission('workspace', 'manage_subscriptions')
    @require_POST
    @api
    @wraps(fn)
    def wrapper(request, pk):
        sub = get_object_or_404(Subscription, pk=pk)
        result = fn(request, sub) or {}
        return _ok(**result)
    return wrapper


@_subscription_action
def subscription_adjust(request, sub):
    try:
        hours = Decimal(str(request.json.get('hours') or 0))
        days = int(request.json.get('days') or 0)
    except (InvalidOperation, ValueError):
        raise WorkspaceError('قيمة غير صحيحة.')
    services.adjust_subscription(sub, request.user, minutes_delta=int(hours * 60), days_delta=days,
                                 note=request.json.get('note'))


@_subscription_action
def subscription_freeze(request, sub):
    services.freeze_subscription(sub, request.user, request.json.get('note') or '')


@_subscription_action
def subscription_unfreeze(request, sub):
    services.unfreeze_subscription(sub, request.user)


@_subscription_action
def subscription_cancel(request, sub):
    services.cancel_subscription(sub, request.user, request.json.get('note'))


@_subscription_action
def subscription_reactivate(request, sub):
    services.reactivate_subscription(sub, request.user, request.json.get('note') or '')


@login_required
@require_permission('workspace', 'sell')
@require_POST
@api
def subscription_renew(request, pk):
    sub = get_object_or_404(Subscription, pk=pk)
    new, order = services.renew_subscription(sub, request.user, _branch(request))
    return _ok(pay_url=reverse('restaurant:waiter_order_no_table', args=[order.pk]),
               url=reverse('workspace:subscription_detail', args=[new.pk]))


# ── reports ─────────────────────────────────────────────────────────────────────────────
@login_required
@require_permission('workspace', 'reports')
def reports(request):
    today = timezone.localdate()
    try:
        date_from = datetime.strptime(request.GET.get('from') or '', '%Y-%m-%d').date()
    except ValueError:
        date_from = today.replace(day=1)
    try:
        date_to = datetime.strptime(request.GET.get('to') or '', '%Y-%m-%d').date()
    except ValueError:
        date_to = today
    closed = Session.objects.filter(status__in=[Session.STATUS_CLOSED, Session.STATUS_CHECKOUT],
                                    started_at__date__gte=date_from, started_at__date__lte=date_to)
    totals = closed.aggregate(n=Count('id'), minutes=Sum('billed_minutes'), covered=Sum('covered_minutes'),
                              amount=Sum('time_amount'), people=Sum('party_size'))
    n = totals['n'] or 0
    all_minutes = (totals['minutes'] or 0) + (totals['covered'] or 0)
    type_labels = dict(Space.TYPE_CHOICES)
    by_type = []
    for row in (closed.values('space__space_type').annotate(
            n=Count('id'), minutes=Sum('billed_minutes'), covered=Sum('covered_minutes'),
            amount=Sum('time_amount'), people=Sum('party_size')).order_by('-amount')):
        by_type.append({'label': type_labels.get(row['space__space_type'], ''), 'n': row['n'], 'people': row['people'] or 0,
                        'hours': billing.format_minutes((row['minutes'] or 0) + (row['covered'] or 0)),
                        'amount': row['amount'] or Decimal('0')})
    by_space = []
    for row in (closed.values('space__name').annotate(
            n=Count('id'), minutes=Sum('billed_minutes'), covered=Sum('covered_minutes'),
            amount=Sum('time_amount')).order_by('-amount')[:20]):
        by_space.append({'label': row['space__name'], 'n': row['n'],
                         'hours': billing.format_minutes((row['minutes'] or 0) + (row['covered'] or 0)),
                         'amount': row['amount'] or Decimal('0')})
    by_day = []
    for row in (closed.values('started_at__date').annotate(
            n=Count('id'), amount=Sum('time_amount'), people=Sum('party_size')).order_by('started_at__date')):
        by_day.append({'day': row['started_at__date'], 'n': row['n'], 'people': row['people'] or 0,
                       'amount': row['amount'] or Decimal('0')})
    max_day = max([d['amount'] for d in by_day] or [Decimal('0')])
    for d in by_day:
        d['pct'] = int(d['amount'] * 100 / max_day) if max_day else 0
    sold = Subscription.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
    plans_sold = list(sold.values('plan__name').annotate(n=Count('id'), amount=Sum('price_paid')).order_by('-amount'))
    sold_totals = sold.aggregate(n=Count('id'), amount=Sum('price_paid'))
    bookings_qs = Booking.objects.filter(start_at__date__gte=date_from, start_at__date__lte=date_to)
    booking_counts = {row['status']: row['n'] for row in bookings_qs.values('status').annotate(n=Count('id'))}
    return render(request, 'workspace/reports.html', {
        'date_from': date_from, 'date_to': date_to,
        'totals': {
            'n': n, 'people': totals['people'] or 0, 'hours': billing.format_minutes(all_minutes),
            'covered': billing.format_minutes(totals['covered'] or 0),
            'amount': totals['amount'] or Decimal('0'),
            'avg': billing.format_minutes(all_minutes // n) if n else '0:00',
        },
        'by_type': by_type, 'by_space': by_space, 'by_day': by_day,
        'plans_sold': plans_sold, 'sold_totals': {'n': sold_totals['n'] or 0, 'amount': sold_totals['amount'] or Decimal('0')},
        'active_subs': Subscription.objects.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today).count(),
        'expiring': Subscription.objects.filter(status=Subscription.STATUS_ACTIVE, end_date__gte=today,
                                                end_date__lte=today + timedelta(days=7)).select_related('customer', 'plan')[:15],
        'bookings': {
            'total': sum(booking_counts.values()),
            'completed': booking_counts.get(Booking.STATUS_COMPLETED, 0) + booking_counts.get(Booking.STATUS_CHECKED_IN, 0),
            'cancelled': booking_counts.get(Booking.STATUS_CANCELLED, 0),
            'no_show': booking_counts.get(Booking.STATUS_NO_SHOW, 0),
            'upcoming': booking_counts.get(Booking.STATUS_BOOKED, 0),
        },
    })

"""Workspace screens and their JSON actions. Rules live in services.py; views stay thin."""
import calendar
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.permissions import has_permission, require_permission
from crm.models import Customer
from settings.policies import get_policy

from . import billing, services, wifi
from .models import (
    Booking, DiscountCode, Plan, Session, SpaceRate, SessionLine, SessionSeat, Space, Subscription, SubscriptionLog,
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
        except services.OverCapacity as exc:   # the screen asks, then resends with over_capacity
            return JsonResponse({'status': 'confirm', 'message': str(exc)}, status=409)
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
    # 12-hour clock for staff: "4:05 PM"
    return timezone.localtime(dt).strftime('%I:%M %p').lstrip('0') if dt else ''


def _billable_seconds(session, now):
    total = 0
    for seg in session.segments.all():
        end = seg.ended_at or now
        if end > seg.started_at:
            total += (end - seg.started_at).total_seconds()
    return int(total)


# A visit's clock turns amber this many minutes before its expected end.
ENDING_SOON_MINUTES = 10


def _session_card(session, now, forgotten_hours, next_booking=None):
    open_secs = (now - session.started_at).total_seconds()
    planned_end = session.planned_end if session.status in Session.RUNNING_STATUSES else None
    return {
        # Expected end (planned length or the booking's end). `left` is seconds to go and
        # goes negative once the time is over; the page counts it down itself.
        'ends': _hm(planned_end) if planned_end else '',
        'left': int((planned_end - now).total_seconds()) if planned_end else None,
        'warn': int(get_policy('workspace.ending_soon_minutes') or ENDING_SOON_MINUTES) * 60,
        # Someone else has this room booked next (whole-room spaces only).
        'next': next_booking,
        'id': session.pk,
        'num': session.number,
        'name': session.display_name,
        # For the reception search: phone, and the booking it came from (if any).
        'phone': (session.customer.phone if session.customer_id
                  else (session.booking.contact_phone if session.booking_id else '')) or '',
        'booking_id': session.booking_id,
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
        # Cafe orders taken so far (shown beside the name; all paid together at the end).
        'wifi': (session.wifi_user if session.wifi_user == session.wifi_password
                 else '%s / %s' % (session.wifi_user, session.wifi_password)),
        'net': wifi.last_seen(session) if session.wifi_user else None,
        'cafe': getattr(session, 'cafe_rows', []),
        'cafe_total': float(getattr(session, 'cafe_sum', 0)),
    }


def _attach_cafe(sessions):
    """Give each session its cafe lines so far (`cafe_rows`, `cafe_sum`) in two queries."""
    from sales.models import OrderItem
    order_ids = [s.order_id for s in sessions if s.order_id]
    by_order = {}
    if order_ids:
        time_ids = set(SessionLine.objects.filter(session__in=sessions).values_list('order_item_id', flat=True))
        for it in (OrderItem.objects.filter(order_id__in=order_ids, is_void=False)
                   .select_related('product').order_by('pk')):
            if it.pk in time_ids:
                continue
            rows, _total = by_order.setdefault(it.order_id, ([], [Decimal('0.00')]))
            name = it.product.name if it.product else ''
            for r in rows:
                if r['name'] == name:
                    r['qty'] += float(it.quantity)
                    break
            else:
                rows.append({'name': name, 'qty': float(it.quantity)})
            _total[0] += it.subtotal
    for s in sessions:
        rows, total = by_order.get(s.order_id, ([], [Decimal('0.00')]))
        s.cafe_rows, s.cafe_sum = rows, total[0]


def _board_payload(branch):
    from settings.policies import get_policy
    now = timezone.now()
    forgotten_hours = services.forgotten_after_hours()
    warn = int(get_policy('workspace.booking_warn_minutes') or 0)
    spaces = list(Space.objects.filter(branch=branch, is_active=True))
    sessions = (Session.objects.filter(branch=branch, status__in=Session.OPEN_STATUSES)
                .select_related('customer', 'space', 'booking').prefetch_related('segments'))
    sessions = list(sessions)
    _attach_cafe(sessions)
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
            'rate': float(services.rate_at(sp, now)), 'day_rate': float(sp.day_rate) if sp.day_rate else None,
            'bookable': sp.is_bookable, 'used': used, 'state': state,
            'sessions': [_session_card(
                s, now, forgotten_hours,
                # The room is promised to someone else: tell whoever is in it now.
                next_booking=({'name': booking['name'], 'start': booking['start'],
                               'left': int((nb.start_at - now).total_seconds())}
                              if booking and not sp.is_per_person and s.is_running
                              and (booking['now'] or booking['soon']) else None))
                for s in sess],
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
    # The reception screen replaced this board as the place where everything happens;
    # anyone who can use it is sent there. View-only staff still get the read-only board.
    if (has_permission(request.user, 'workspace', 'checkin')
            or has_permission(request.user, 'workspace', 'bookings')):
        return redirect('workspace:bookings')
    branch = _branch(request)
    if branch is None:
        messages.error(request, 'لا يوجد فرع نشط.')
        return redirect('dashboard')
    from sales.utils import get_active_shift
    return render(request, 'workspace/board.html', {
        'branch': branch,
        'payload': _board_payload(branch),
        'type_choices': Space.type_choices(),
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
    if sub.visits_total is not None:
        left = '%d زيارة' % sub.visits_remaining
    else:
        left = 'غير محدود' if remaining is None else billing.format_minutes(remaining)
    return {
        'id': sub.pk, 'plan': sub.plan.name, 'state': sub.state_label, 'usable': sub.is_usable,
        'remaining': left,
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
        subscription=sub, booking=booking, notes=data.get('notes') or '',
        planned_minutes=data.get('planned_minutes'), over_capacity=bool(data.get('over_capacity')),
        devices=data.get('devices'))
    return _ok(session_id=session.pk, url=reverse('workspace:session', args=[session.pk]),
               ticket_url=_ticket_url(session))


def _ticket_url(session):
    """When «طباعة تذكرة دخول» is on in ثوابت النظام: print the ticket straight to the
    shop's printer when this machine has one set (the desktop app can't print from the
    page), and return None; otherwise the ticket page's link, for the browser to print."""
    if not get_policy('workspace.print_entry_ticket'):
        return None
    from . import ticket_print
    if ticket_print.printer_ready():
        ticket_print.print_entry_ticket_async(session)
        return None
    return reverse('workspace:session_ticket', args=[session.pk])


@login_required
@require_permission('workspace', 'view')
def session_ticket(request, pk):
    session = get_object_or_404(Session.objects.select_related('customer', 'space'), pk=pk)
    from . import ticket_print

    def picture(text):
        if not text:
            return ''
        import base64, io as _io
        buf = _io.BytesIO()
        ticket_print._qr_image(text, 250).save(buf, format='PNG')
        return 'data:image/png;base64,' + base64.b64encode(buf.getvalue()).decode()

    return render(request, 'workspace/entry_ticket.html', {
        's': session, 'num': session.number, 'phone': ticket_print.phone_of(session),
        'qr_src': picture(ticket_print.wifi_qr_text(session)),
        'login_src': picture(ticket_print.wifi_login_text(session)),
        'net': ticket_print.wifi_details(session)})


@login_required
@require_permission('workspace', 'view')
def internet(request):
    """Live: what each visitor inside is using of the internet."""
    branch = _branch(request)
    if branch is None:
        messages.error(request, 'لا يوجد فرع نشط.')
        return redirect('dashboard')
    return render(request, 'workspace/internet.html', {
        'payload': _internet_payload(branch),
        'can_manage': has_permission(request.user, 'workspace', 'manage_sessions'),
        'can_checkin': has_permission(request.user, 'workspace', 'checkin'), 'most_devices': wifi.MOST_DEVICES})


@login_required
@require_permission('workspace', 'view')
@require_GET
def internet_data(request):
    branch = _branch(request)
    if branch is None:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)
    return _ok(**_internet_payload(branch))


def _internet_payload(branch):
    reading = wifi.refresh(max_age=4)
    today = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    month = today.replace(day=1)
    rows, unsaved = [], {'today': 0, 'month': 0}      # used since the last time it was saved
    for s in (Session.objects.filter(branch=branch, status__in=Session.RUNNING_STATUSES).exclude(wifi_user='')
              .select_related('customer', 'space')):
        live = reading['codes'].get(s.wifi_user) or {}
        for since, key in ((today, 'today'), (month, 'month')):
            if s.started_at >= since:
                unsaved[key] += live.get('used', s.wifi_used) - s.wifi_used
        rows.append({
            'id': s.pk, 'num': s.number, 'name': s.display_name, 'space': s.space.name, 'people': s.party_size,
            'code': s.wifi_user, 'allowed': s.wifi_devices, 'total': wifi.devices_allowed(s), 'used': live.get('used', s.wifi_used), 'limit': s.wifi_limit,
            'full': live.get('full', wifi.is_full(s)), 'devices': live.get('devices', []),
            'up': live.get('up', 0), 'down': live.get('down', 0),
            'url': reverse('workspace:session', args=[s.pk]),
        })
    rows.sort(key=lambda r: -r['used'])
    sums = Session.objects.filter(branch=branch, started_at__gte=month).aggregate(
        month=Sum('wifi_used'), today=Sum('wifi_used', filter=Q(started_at__gte=today)))
    return {
        'off': bool(reading.get('off')), 'ok': reading['ok'], 'error': reading['error'],
        'at': timezone.localtime(reading['at']).strftime('%I:%M:%S %p').lstrip('0') if reading['at'] else '',
        'devices': sum(len(r['devices']) for r in rows),
        'up': sum(r['up'] for r in rows), 'down': sum(r['down'] for r in rows),
        'today': (sums['today'] or 0) + unsaved['today'], 'month': (sums['month'] or 0) + unsaved['month'], 'rows': rows,
    }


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
            it.removable = not (it.product and (it.product.sku or '').startswith('WS-'))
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
        'can_add_cafe': has_permission(user, 'waiter', 'create'),
        'can_void': has_permission(user, 'waiter', 'void'),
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


@_session_action('manage_sessions')
def session_more_internet(request, session):
    """A manager gives one visit more internet than its allowance."""
    gb = _dec(request.json.get('gb'), Decimal('0'))
    if not 0 < gb <= 50:
        raise WorkspaceError('اكتب عدد الجيجابايت من 1 إلى 50.')
    if not session.is_running or not session.wifi_user:
        raise WorkspaceError('هذه الزيارة ليس لها كود إنترنت الآن.')
    wifi.add_allowance(session, gb)
    services._log(session, 'note', request.user, 'زيادة باقة الإنترنت: %s جيجابايت' % ('%f' % gb).rstrip('0').rstrip('.'))


@_session_action('checkin')
def session_devices(request, session):
    """The reception allows more or fewer devices on one visit's code."""
    count = wifi.clean_devices(request.json.get('devices'))
    if not session.is_running or not session.wifi_user:
        raise WorkspaceError('هذه الزيارة ليس لها كود إنترنت الآن.')
    wifi.set_devices(session, count)
    services._log(session, 'note', request.user, 'أجهزة الإنترنت لكل فرد: %d' % count)


@_session_action('view')
def session_reprint_ticket(request, session):
    """The entry ticket again: it was lost, or the printer was out of paper."""
    from . import ticket_print
    if ticket_print.printer_ready():
        ticket_print.print_entry_ticket_async(session)
        return {'ticket_url': None}
    return {'ticket_url': reverse('workspace:session_ticket', args=[session.pk])}


@_session_action('checkin')
def session_pause(request, session):
    services.pause(session, request.user, request.json.get('reason'))


@_session_action('checkin')
def session_resume(request, session):
    services.resume(session, request.user)


@_session_action('checkin')
def session_move(request, session):
    space = get_object_or_404(Space, pk=request.json.get('space_id'), branch=session.branch)
    services.move(session, space, request.user, over_capacity=bool(request.json.get('over_capacity')))


@_session_action('checkin')
def session_extend(request, session):
    services.extend_plan(session, request.user, request.json.get('minutes'))


@_session_action('checkin')
def session_add_seat(request, session):
    services.add_seat(session, request.user, request.json.get('label') or '',
                      over_capacity=bool(request.json.get('over_capacity')))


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
    # Paid on the reception screen's bill window.
    return {'pay_url': reverse('workspace:bookings'), 'total': float(session.order.total_amount)}


@_session_action('manage_sessions')
def session_reopen(request, session):
    services.reopen(session, request.user)


@_session_action('checkout')
def session_undo_checkout(request, session):
    """The cashier ended the time on the reception screen, saw the amount, and closed the
    window without taking the money: the visit goes back to counting. Only the person who
    may end a visit can do this, and only while nothing has been paid (reopen checks)."""
    services.reopen(session, request.user)


@login_required
@require_permission('workspace', 'checkout')
@require_permission('waiter', 'edit')
@require_POST
@api
def session_deposit(request, pk):
    """Take part of the bill now while the visit goes on. This only prepares the small
    invoice for that amount; the screen then pays it like any other invoice, and from
    that moment it counts against the visit's final bill."""
    session = get_object_or_404(Session, pk=pk)
    deposit = services.start_deposit(session, request.user, request.json.get('amount'))
    return _ok(order_id=deposit.order_id, amount=float(deposit.amount))


@login_required
@require_permission('workspace', 'checkout')
@require_permission('waiter', 'edit')
@require_POST
@api
def session_split(request, pk):
    """Split the bill on the reception screen: some lines are paid now on their own
    invoice, the rest stay on the visit. Without `confirm` nothing changes — the reply is
    only the exact amount to collect for the chosen lines (same tax/service maths as the
    real split), so the cashier sees it before taking the money."""
    from sales.services import compute_discount_and_total, split_order_and_pay
    session = get_object_or_404(Session.objects.select_related('order'), pk=pk)
    order = session.order
    if session.status != Session.STATUS_CHECKOUT or order is None or not order.is_open:
        raise WorkspaceError('أنهِ وقت الجلسة أولاً، ثم قسّم الفاتورة.')
    items = {it.pk: it for it in order.items.filter(is_void=False)}
    picked = {}
    for raw_id, raw_qty in (request.json.get('items') or {}).items():
        try:
            item, qty = items.get(int(raw_id)), Decimal(str(raw_qty))
        except (TypeError, ValueError, InvalidOperation):
            raise WorkspaceError('أصناف غير صالحة.')
        if item is not None and qty > 0:
            picked[item.pk] = min(qty, item.quantity)
    if not picked:
        raise WorkspaceError('اختر ما سيُدفع الآن.')
    subtotal = order.subtotal_amount or Decimal('0')
    part = sum((items[i].price * q for i, q in picked.items()), Decimal('0'))
    if order.discount_type == 'percent':
        discount = subtotal * order.discount / Decimal('100') if subtotal > 0 else Decimal('0')
    else:
        discount = order.discount or Decimal('0')
    discount = min(discount, subtotal) if subtotal > 0 else Decimal('0')
    share = part / subtotal if subtotal > 0 else Decimal('0')
    quote = compute_discount_and_total(
        part, part, discount=(discount * share).quantize(Decimal('0.01')), discount_type='fixed',
        applied_deal=None, order_type=order.order_type,
        vat_rate=order.vat_rate_snapshot, vat_included=order.vat_included_snapshot)['total']
    if not request.json.get('confirm'):
        return _ok(amount=float(quote), rest=float(order.total_amount - quote))
    method = request.json.get('method')
    if method not in ('cash', 'visa', 'wallet', 'instapay'):
        raise WorkspaceError('طريقة دفع غير صالحة.')
    try:
        with transaction.atomic():
            new_order = split_order_and_pay(order, picked, {method: quote}, request.user)
    except ValueError as e:
        raise WorkspaceError(str(e))
    order.refresh_from_db()
    return _ok(amount=float(new_order.total_amount), invoice_id=new_order.pk,
               rest=float(order.total_amount) if order.is_open else 0.0, order_open=order.is_open)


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


@login_required
@require_permission('workspace', 'view')
@require_GET
def session_bill(request, pk):
    """Everything the reception screen needs to close a visit without leaving the page:
    the time charge so far (or the final one once the visit has ended), the cafe lines
    already on the invoice, and the total to collect."""
    session = get_object_or_404(Session.objects.select_related('space', 'customer', 'order'), pk=pk)
    order = session.order
    time_ids = set(session.lines.values_list('order_item_id', flat=True))
    cafe, time_lines = [], []
    if order:
        for it in order.items.filter(is_void=False).select_related('product', 'variant'):
            row = {'id': it.pk, 'qty': float(it.quantity), 'subtotal': float(it.subtotal),
                   'price': float(it.price), 'is_time': it.pk in time_ids,
                   'removable': it.pk not in time_ids and not (it.product and (it.product.sku or '').startswith('WS-')),
                   'name': (it.product.name if it.product else '') + (' — ' + it.variant.label if it.variant_id else '')
                           + (' (%s)' % '، '.join(str(m.get('option', '')) for m in it.modifiers) if it.modifiers else '')}
            (time_lines if it.pk in time_ids else cafe).append(row)
    cafe_total = sum((Decimal(str(r['subtotal'])) for r in cafe), Decimal('0.00'))
    ended = session.status in (Session.STATUS_CHECKOUT, Session.STATUS_CLOSED)
    paid = services.paid_deposits(session)[0]   # taken earlier while the visit went on
    if ended:
        time_total = sum((Decimal(str(r['subtotal'])) for r in time_lines), Decimal('0.00'))
        total = order.total_amount if order else Decimal('0.00')
        covered = ''
        discount = session.time_discount_applied or Decimal('0.00')
        discount_why = services.time_discount_for(session, session.time_amount)[1] if discount > 0 else ''
    else:
        pv = services.preview(session)
        time_total = pv['time_total']
        discount, discount_why = services.time_discount_for(session, time_total)
        # The estimate must match what checkout will ask for, so it carries the same tax
        # the invoice adds (at the rate this invoice was opened under).
        base = max(Decimal('0.00'), time_total + cafe_total - discount)
        tax = Decimal('0.00')
        if order:
            from sales.services import compute_vat_amount
            tax = compute_vat_amount(base, order.vat_rate_snapshot, order.vat_included_snapshot)
        total = max(Decimal('0.00'), base + tax - paid)
        covered = billing.format_minutes(pv['covered_minutes']) if pv['covered_minutes'] else ''
    return _ok(
        id=session.pk, name=session.display_name, space=session.space.name, status=session.status,
        ended=ended, order_id=session.order_id, order_open=bool(order and order.is_open),
        started=_hm(session.started_at), left_at=_hm(session.ended_at) if session.ended_at else '',
        seconds=_billable_seconds(session, timezone.now()), covered=covered,
        cafe=cafe, lines=time_lines + cafe, cafe_total=float(cafe_total), time_total=float(time_total), total=float(total),
        paid=float(paid), customer_id=session.customer_id,
        customer_name=_customer_name(session.customer) if session.customer_id else '',
        discount=float(discount), discount_why=discount_why,
        code=session.discount_code.code if session.discount_code_id else '',
        tax_add=_tax_add(order),
    )


@login_required
@require_permission('workspace', 'view')
@require_permission('waiter', 'create')
@require_POST
@api
def session_remove_item(request, pk):
    """Take a cafe item added by mistake off the visit. Whoever may cancel orders does it
    alone; anyone else needs a manager's name and password."""
    session = get_object_or_404(Session, pk=pk)
    approver = None
    if not has_permission(request.user, 'waiter', 'void'):
        from accounts.approvals import authorize_inline
        approver = authorize_inline(request.json.get('approver_username'), request.json.get('approver_password'), request.user)
        if approver is None:
            raise WorkspaceError('اسم المدير أو كلمة المرور غير صحيحة، أو ليست له صلاحية الموافقة.')
    qty = request.json.get('quantity')
    if qty is not None:
        try:
            qty = Decimal(str(qty))
        except InvalidOperation:
            qty = Decimal('0')
        if not qty.is_finite():
            raise WorkspaceError('الكمية غير صحيحة.')
    services.remove_cafe_item(session, request.user, request.json.get('item_id'), qty,
                              str(request.json.get('reason') or ''), approver)
    return _ok()


def _tax_add(order):
    """Tax % the invoice adds on top of prices (0 when prices already include it)."""
    if not order:
        return 0.0
    included = order.vat_included_snapshot if order.vat_included_snapshot is not None else get_policy('tax.vat_included_in_price')
    if included:
        return 0.0
    rate = order.vat_rate_snapshot if order.vat_rate_snapshot is not None else get_policy('tax.vat_rate')
    return float(rate or 0)


@login_required
@require_permission('workspace', 'checkout')
@require_POST
@api
def session_code(request, pk):
    """Put a discount code on the visit (empty text takes it off)."""
    session = get_object_or_404(Session, pk=pk)
    services.set_discount_code(session, request.user, request.json.get('code') or '')
    return _ok()


@login_required
@require_permission('workspace', 'setup')
def codes(request):
    """Discount codes: list, add, stop/start, delete."""
    if request.method == 'POST':
        try:
            action = request.POST.get('action')
            if action in ('toggle', 'delete'):
                code = get_object_or_404(DiscountCode, pk=request.POST.get('id'))
                if action == 'delete' and not code.sessions.exists():
                    code.delete()
                    messages.success(request, 'تم حذف الكود.')
                else:
                    code.is_active = not code.is_active if action == 'toggle' else False
                    code.save(update_fields=['is_active'])
                    messages.success(request, 'تم تفعيل الكود.' if code.is_active else 'تم إيقاف الكود.')
            else:
                text = (request.POST.get('code') or '').strip().upper().replace(' ', '')
                if not text:
                    raise WorkspaceError('اكتب الكود.')
                if DiscountCode.objects.filter(code__iexact=text).exists():
                    raise WorkspaceError('الكود موجود بالفعل.')
                percent = _dec(request.POST.get('percent'), Decimal('0')) or Decimal('0')
                amount = _dec(request.POST.get('amount'), Decimal('0')) or Decimal('0')
                if percent <= 0 and amount <= 0:
                    raise WorkspaceError('اكتب نسبة الخصم أو مبلغ الخصم.')
                if percent > 100:
                    raise WorkspaceError('النسبة لا تزيد عن 100.')

                def _day(key):
                    raw = request.POST.get(key) or ''
                    return datetime.strptime(raw, '%Y-%m-%d').date() if raw else None
                DiscountCode.objects.create(
                    code=text, description=(request.POST.get('description') or '').strip()[:150],
                    percent=percent, amount=Decimal('0') if percent > 0 else amount,
                    valid_from=_day('valid_from'), valid_to=_day('valid_to'),
                    max_uses=int(request.POST['max_uses']) if request.POST.get('max_uses') else None)
                messages.success(request, 'تم إضافة الكود.')
        except (WorkspaceError, ValueError) as exc:
            messages.error(request, str(exc) if isinstance(exc, WorkspaceError) else 'قيمة غير صحيحة.')
        return redirect('workspace:codes')
    return render(request, 'workspace/codes.html', {'codes': DiscountCode.objects.all()})


@login_required
@require_permission('workspace', 'view')
@require_GET
def cafe_menu(request):
    """The cafe menu in its simplest form, for adding a drink to a visit's bill from the
    reception screen. Sizes and choice groups (sugar level, extras) come with each item so
    they are picked right there."""
    from products.models import Product
    from restaurant.services import build_modifier_map
    choices = build_modifier_map()   # sugar level, extras… per product
    items = []
    # Same items the cashier screen sells: every active product that is not a raw material,
    # with or without a category, items staff put in «خدمات مساحة العمل» included.
    for p in (Product.objects.filter(is_active=True, is_raw_material=False)
              .exclude(sku__startswith='WS-')   # time, packages, deposits: the system's own lines
              .select_related('category').prefetch_related('variants').order_by('category__name', 'name')):
        sizes = ([{'id': v.id, 'label': v.label, 'price': float(v.price)}
                  for v in p.variants.all() if v.is_active and v.color == '']
                 if p.has_variants else [])
        items.append({'id': p.pk, 'name': p.name, 'price': float(p.price_retail or 0),
                      'cat': p.category.name if p.category_id else 'بدون قسم', 'sizes': sizes, 'groups': choices.get(p.pk, [])})
    return _ok(items=items)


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


def working_hours():
    """(open, close) hours the booking screen shows, as set on the spaces page."""
    from settings.policies import get_policy
    try:
        start, end = int(get_policy('workspace.open_hour')), int(get_policy('workspace.close_hour'))
    except (TypeError, ValueError):
        return DAY_START_HOUR, DAY_END_HOUR
    if not (0 <= start < end <= 24):
        return DAY_START_HOUR, DAY_END_HOUR
    return start, end


def _hour_label(h):
    if h in (0, 24):
        return '12:00 منتصف الليل'
    if h == 12:
        return '12:00 ظهراً'
    return '%d:00 %s' % (h if h < 12 else h - 12, 'ص' if h < 12 else 'م')


def _booking_json(b):
    return {
        'id': b.pk, 'space_id': b.space_id, 'space': b.space.name, 'name': b.display_name,
        'phone': b.customer.phone if b.customer_id else b.contact_phone, 'title': b.title,
        'start': _iso(b.start_at), 'end': _iso(b.end_at), 'start_hm': _hm(b.start_at), 'end_hm': _hm(b.end_at),
        'people': b.people_count, 'status': b.status, 'status_label': b.get_status_display(),
        'notes': b.notes, 'session_id': b.session.pk if hasattr(b, 'session') else None,
        'session_num': b.session.number if hasattr(b, 'session') else None,
        'date': timezone.localtime(b.start_at).strftime('%Y-%m-%d'),
        # «معلق» until the customer confirms; the عربون paid in advance and what is left
        'confirmed': b.is_confirmed, 'cost': float(services.booking_cost(b)),
        'deposit': float(b.deposit_amount) if services.booking_deposit_paid(b) else 0.0,
    }


def _require_any(*actions):
    """Let the view through when the user holds ANY of these workspace permissions."""
    def deco(fn):
        @wraps(fn)
        def wrapper(request, *args, **kwargs):
            if any(has_permission(request.user, 'workspace', a) for a in actions):
                return fn(request, *args, **kwargs)
            # Nobody matched: answer exactly as the single-permission decorator would.
            return require_permission('workspace', actions[0])(fn)(request, *args, **kwargs)
        wrapper.access_checks = getattr(fn, 'access_checks', ()) + (
            lambda u: any(has_permission(u, 'workspace', a) for a in actions),)
        return wrapper
    return deco


@login_required
# The reception screen is where a walk-in is checked in AND where a later time is booked,
# so either permission opens it. What each one may DO on it is still checked per action
# (check_in needs `checkin`; booking_save / booking_cancel need `bookings`).
@_require_any('checkin', 'bookings')
def bookings(request):
    """Cashier-style reception screen: pick a place card, then either «بدء الآن» (the visit
    starts this second, no time to type) or book a later time by tapping it. The page gets one
    day's bookings plus who is inside right now as JSON and works out free/busy itself."""
    branch = _branch(request)
    can_book = has_permission(request.user, 'workspace', 'bookings')
    try:
        day = datetime.strptime(request.GET.get('date') or '', '%Y-%m-%d').date()
    except ValueError:
        day = timezone.localdate()
    if not can_book:
        day = timezone.localdate()  # check-in only: the screen is always "today, now"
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
    # Nothing starts on this screen without an open shift — the bar on top shows it and
    # opens / closes it here, so the receptionist never has to leave the page.
    from sales.utils import get_active_shift
    from accounts.permissions import cashier_can_open_shift, cashier_can_close_shift
    shift = get_active_shift()
    if request.GET.get('live') == '1':
        # The screen stays open all day: every refresh also brings bookings made on another
        # device and whether a shift was opened elsewhere, not only who is inside.
        return _ok(shift_open=shift is not None,
                   bookings=[_booking_json(b) for b in day_bookings],
                   upcoming=[_booking_json(b) for b in upcoming])
    return render(request, 'workspace/bookings.html', {
        'wifi_on': wifi.enabled(), 'wifi_devices': wifi.default_devices(),
        'day': day, 'today': today, 'has_spaces': bool(spaces),
        'shift': shift,
        'can_open_shift': cashier_can_open_shift(request.user),
        'can_close_shift': cashier_can_close_shift(request.user),
        'payload': {
            'shift_open': shift is not None,
            'day': day.strftime('%Y-%m-%d'), 'today': today.strftime('%Y-%m-%d'),
            'now': _iso(timezone.now()),
            'first_hour': working_hours()[0], 'last_hour': working_hours()[1],
            'selected_space': request.GET.get('space') or '',
            'open_booking': request.GET.get('booking') or '',
            'mode': (request.GET.get('mode') or '') if can_book else '',
            'spaces': [{'id': s.pk, 'name': s.name, 'type': s.space_type, 'type_label': s.get_space_type_display(),
                        'icon': s.icon, 'capacity': s.capacity, 'rate': float(s.hourly_rate), 'rates': services.rates_for_screen(s),
                        'rate_now': float(services.rate_at(s)),
                        'per_person': s.is_per_person, 'bookable': s.is_bookable} for s in spaces],
            # who is inside right now: {space id: {used, state, sessions}} — refreshed by board_data
            'live': {str(sp['id']): {'used': sp['used'], 'state': sp['state'], 'sessions': sp['sessions']}
                     for sp in _board_payload(branch)['spaces']},
            'bookings': [_booking_json(b) for b in day_bookings],
            'upcoming': [_booking_json(b) for b in upcoming],
        },
        'can_checkin': has_permission(request.user, 'workspace', 'checkin'),
        'can_book': can_book,
        'can_checkout': has_permission(request.user, 'workspace', 'checkout'),
        'can_order': has_permission(request.user, 'waiter', 'view'),
        # closing a visit on this screen: adding cafe items and taking the payment
        'can_add_cafe': has_permission(request.user, 'waiter', 'create'),
        'can_pay': has_permission(request.user, 'waiter', 'edit'),
        'can_void': has_permission(request.user, 'waiter', 'void'),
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
        if 'confirmed' in data:
            services.confirm_booking(booking, request.user, bool(data.get('confirmed')))
    else:
        customer = Customer.objects.filter(pk=data.get('customer_id')).first() if data.get('customer_id') else None
        if customer is None and not (data.get('contact_name') or '').strip():
            raise WorkspaceError('اختر عميلاً أو اكتب اسم صاحب الحجز.')
        booking = services.create_booking(
            space=space, start_at=start_at, end_at=end_at, user=request.user, customer=customer,
            contact_name=data.get('contact_name') or '', contact_phone=data.get('contact_phone') or '',
            title=data.get('title') or '', people=data.get('people') or 1, notes=data.get('notes') or '',
            confirmed=bool(data.get('confirmed', True)))
    return _ok(id=booking.pk)


@login_required
@require_permission('workspace', 'bookings')
@require_POST
@api
def booking_confirm(request, pk):
    booking = get_object_or_404(Booking, pk=pk)
    services.confirm_booking(booking, request.user, bool(request.json.get('confirmed', True)))
    return _ok()


@login_required
@require_permission('workspace', 'bookings')
@require_POST
@api
def booking_deposit(request, pk):
    """Prepare the عربون invoice for a booking; the page then pays it like any invoice."""
    if not has_permission(request.user, 'waiter', 'edit'):
        raise WorkspaceError('ليس لديك صلاحية تحصيل المدفوعات.')
    booking = get_object_or_404(Booking, pk=pk)
    booking = services.start_booking_deposit(booking, request.user, _branch(request), request.json.get('amount'))
    return _ok(order_id=booking.deposit_order_id, amount=float(booking.deposit_amount))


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
    session = services.check_in_booking(booking, request.user, _branch(request),
                                        over_capacity=bool(request.json.get('over_capacity')))
    return _ok(url=reverse('workspace:session', args=[session.pk]), ticket_url=_ticket_url(session))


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
            if action == 'hours':
                from settings.models import SystemPolicy
                start, end = int(request.POST.get('open_hour')), int(request.POST.get('close_hour'))
                if not (0 <= start < end <= 24):
                    raise WorkspaceError('ميعاد النهاية لازم يكون بعد ميعاد البداية.')
                row, _ = SystemPolicy.objects.get_or_create(pk=1)
                row.values = dict(row.values or {}, **{'workspace.open_hour': start, 'workspace.close_hour': end})
                row.save()
                messages.success(request, 'تم حفظ مواعيد العمل.')
                return redirect('workspace:spaces')
            if action == 'type_names':
                from settings.models import SystemPolicy
                try:
                    wanted = json.loads(request.POST.get('types') or '[]')
                except ValueError:
                    raise WorkspaceError('قيمة غير صحيحة.')
                old_keys = {t['key'] for t in Space.type_list()}
                types, names = [], set()
                for t in wanted if isinstance(wanted, list) else []:
                    name = ' '.join(str(t.get('name') or '').split())[:40]
                    if not name:
                        continue
                    if name in names:
                        raise WorkspaceError('يوجد نوعان بنفس الاسم: %s' % name)
                    names.add(name)
                    key = str(t.get('key') or '')
                    if key not in old_keys:      # a new type: a short key of its own
                        n = 1
                        while 'type%d' % n in old_keys or any(x['key'] == 'type%d' % n for x in types):
                            n += 1
                        key = 'type%d' % n
                    types.append({'key': key, 'name': name, 'per_person': bool(t.get('per_person'))})
                if not types:
                    raise WorkspaceError('لازم يفضل نوع واحد على الأقل.')
                gone = old_keys - {t['key'] for t in types}
                used = sorted(set(Space.objects.filter(space_type__in=gone).values_list('space_type', flat=True)))
                if used:
                    labels = dict(Space.type_choices())
                    raise WorkspaceError('لا يمكن حذف «%s»: فيه أماكن من هذا النوع. غيّر نوعها أولاً.'
                                         % '، '.join(labels.get(k, k) for k in used))
                row, _ = SystemPolicy.objects.get_or_create(pk=1)
                row.values = dict(row.values or {}, **{'workspace.space_types': json.dumps(types, ensure_ascii=False)})
                row.save()
                messages.success(request, 'تم حفظ أنواع الأماكن.')
                return redirect('workspace:spaces')
            if action == 'rate_delete':
                get_object_or_404(SpaceRate, pk=request.POST.get('id'), space__branch=branch).delete()
                messages.success(request, 'تم حذف السعر.')
                return redirect('workspace:spaces')
            if action == 'rate_add':
                sp = get_object_or_404(Space, pk=request.POST.get('space_id'), branch=branch)
                start = datetime.strptime(request.POST.get('start_time') or '', '%H:%M').time()
                end = datetime.strptime(request.POST.get('end_time') or '', '%H:%M').time()
                if start == end:
                    raise WorkspaceError('يجب أن يختلف وقت البداية عن وقت النهاية.')
                rate = _dec(request.POST.get('hourly_rate'))
                if rate is None or rate < 0:
                    raise WorkspaceError('اكتب سعر الساعة.')
                valid = {str(d) for d, _ in SpaceRate.DAY_CHOICES}
                days = [d for d in request.POST.getlist('days') if d in valid]
                SpaceRate.objects.create(space=sp, name=(request.POST.get('name') or '').strip()[:80],
                                         days='' if len(days) == 7 else ','.join(days),
                                         start_time=start, end_time=end, hourly_rate=rate)
                messages.success(request, 'تم إضافة السعر.')
                return redirect('workspace:spaces')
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
                valid = [k for k, _ in Space.type_choices()]
                sp.space_type = request.POST.get('space_type') if request.POST.get('space_type') in valid else valid[0]
                sp.capacity = max(1, int(request.POST.get('capacity') or 1))
                sp.pricing_mode = (request.POST.get('pricing_mode') if request.POST.get('pricing_mode') in dict(Space.PRICING_CHOICES)
                                   else (Space.PRICING_PER_PERSON if sp.space_type in Space.per_person_types() else Space.PRICING_FLAT))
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
        'branch': branch, 'spaces': all_spaces, 'type_choices': Space.type_choices(),
        'pricing_choices': Space.PRICING_CHOICES,
        'type_list_json': json.dumps([dict(t, used=Space.objects.filter(space_type=t['key']).exists()) for t in Space.type_list()], ensure_ascii=False).replace('<', '\\u003c'),
        'open_hour': working_hours()[0], 'close_hour': working_hours()[1],
        'open_choices': [(h, _hour_label(h)) for h in range(0, 24)],
        'close_choices': [(h, _hour_label(h)) for h in range(1, 25)],
        'per_person_types': json.dumps(Space.per_person_types()),
        'bookable_types': json.dumps([k for k, _ in Space.type_choices()]),
        'rules': services.get_rules(),
        'rates': SpaceRate.objects.filter(space__branch=branch).select_related('space'),
        'day_choices': SpaceRate.DAY_CHOICES,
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
                plan.included_visits = None
                if plan.plan_type == Plan.TYPE_VISITS:
                    plan.included_visits = int(request.POST.get('included_visits') or 0)
                    plan.included_hours = None
                    if plan.included_visits <= 0:
                        raise WorkspaceError('اكتب عدد الزيارات في الباقة.')
                plan.validity_days = max(1, int(request.POST.get('validity_days') or 1))
                valid_types = dict(Space.type_choices())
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
        p.type_labels = [Space.type_label(t) for t in p.space_type_list]
    return render(request, 'workspace/plans.html', {
        'plans': all_plans, 'plan_types': Plan.TYPE_CHOICES, 'type_choices': Space.type_choices(),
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
        s.remaining_label = ('%d زيارة' % s.visits_remaining) if s.visits_total is not None else (
            'غير محدود' if s.minutes_remaining is None else billing.format_minutes(s.minutes_remaining))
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
    used_label = billing.format_minutes(sub.minutes_used)
    total_label = 'غير محدود' if sub.minutes_total is None else billing.format_minutes(sub.minutes_total)
    remaining_label = 'غير محدود' if remaining is None else billing.format_minutes(remaining)
    if sub.visits_total is not None:     # a visits package counts visits, not hours
        pct = min(100, int(sub.visits_used * 100 / sub.visits_total)) if sub.visits_total else 0
        used_label, total_label = '%d زيارة' % sub.visits_used, '%d زيارة' % sub.visits_total
        remaining_label = '%d زيارة' % sub.visits_remaining
    logs = list(sub.logs.select_related('user'))
    for log in logs:
        log.minutes_abs = billing.format_minutes(abs(log.minutes_delta))
    return render(request, 'workspace/subscription_detail.html', {
        'sub': sub, 'logs': logs,
        'sessions': sub.sessions.select_related('space')[:20],
        'used_label': used_label, 'total_label': total_label, 'remaining_label': remaining_label,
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
    on_visit = Session.objects.filter(order=order, status__in=Session.RUNNING_STATUSES).exists()
    return _ok(id=sub.pk, order_id=order.pk, total=float(order.total_amount), on_visit=on_visit,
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
    on_visit = Session.objects.filter(order=order, status__in=Session.RUNNING_STATUSES).exists()
    return _ok(order_id=order.pk, total=float(order.total_amount), on_visit=on_visit,
               url=reverse('workspace:subscription_detail', args=[new.pk]))


# ── reports ─────────────────────────────────────────────────────────────────────────────
MONTH_NAMES = ['يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو',
               'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر']


def _month_range(year, month):
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def _report_years(today):
    first = Session.objects.order_by('started_at').values_list('started_at', flat=True).first()
    start = min(timezone.localtime(first).year, today.year) if first else today.year
    return list(range(today.year, start - 1, -1))


def _hour_span(h):
    """17 -> «5 - 6 مساءً»; the hour where morning turns to evening names both."""
    half = lambda x: 'صباحاً' if x % 24 < 12 else 'مساءً'
    a, b = h % 12 or 12, (h + 1) % 12 or 12
    if half(h) == half(h + 1):
        return '%d - %d %s' % (a, b, half(h))
    return '%d %s - %d %s' % (a, half(h), b, half(h + 1))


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
    # The month/year picker: a whole month, or a whole year when no month is chosen.
    years = _report_years(today)
    try:
        year, month = int(request.GET.get('year') or 0), int(request.GET.get('month') or 0)
    except ValueError:
        year = month = 0
    if year in years and 0 <= month <= 12:
        date_from, date_to = _month_range(year, month) if month else (date(year, 1, 1), date(year, 12, 31))
        if date_from <= today:
            date_to = min(date_to, today)
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    month_start = today.replace(day=1)
    last_month = month_start - timedelta(days=1)
    periods = [{'label': label, 'from': a, 'to': b, 'on': (a, b) == (date_from, date_to)} for label, a, b in (
        ('اليوم', today, today),
        ('أمس', today - timedelta(days=1), today - timedelta(days=1)),
        ('آخر 7 أيام', today - timedelta(days=6), today),
        ('هذا الشهر', month_start, today),
        ('الشهر الماضي', last_month.replace(day=1), last_month),
        ('هذه السنة', today.replace(month=1, day=1), today),
    )]
    # What the picker shows: the month or year on screen, if it is exactly one.
    picked_month = 0
    for m in range(1, 13):
        a, b = _month_range(date_from.year, m)
        if date_from == a and date_to in (b, min(b, today)):
            picked_month = m
    # Day bounds as real times (not "__date"): the database then reads only the period,
    # instead of converting the date of every visit ever made for each figure below.
    def _at(d):
        return timezone.make_aware(datetime.combine(d, datetime.min.time()))
    closed = Session.objects.filter(status__in=[Session.STATUS_CLOSED, Session.STATUS_CHECKOUT],
                                    started_at__gte=_at(date_from), started_at__lt=_at(date_to + timedelta(days=1)))
    totals = closed.aggregate(n=Count('id'), minutes=Sum('billed_minutes'), covered=Sum('covered_minutes'),
                              amount=Sum('time_amount'), people=Sum('party_size'))
    n = totals['n'] or 0
    all_minutes = (totals['minutes'] or 0) + (totals['covered'] or 0)
    type_labels = dict(Space.type_choices())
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
        by_day.append({'label': row['started_at__date'].isoformat(), 'n': row['n'], 'people': row['people'] or 0,
                       'amount': row['amount'] or Decimal('0')})
    by_month = (date_to - date_from).days > 62      # a long period reads month by month
    if by_month:
        months = {}
        for d in by_day:
            m = months.setdefault(d['label'][:7], {'label': d['label'][:7], 'n': 0, 'people': 0, 'amount': Decimal('0')})
            for k in ('n', 'people', 'amount'):
                m[k] += d[k]
        by_day = list(months.values())
    max_day = max([d['amount'] for d in by_day] or [Decimal('0')])
    for d in by_day:
        d['pct'] = int(d['amount'] * 100 / max_day) if max_day else 0
    # Busy hours and days (by when people came in), in local time.
    hour_counts, day_counts = [0] * 24, [0] * 7
    day_hours = [[0] * 24 for _ in range(7)]
    # One time-zone lookup for the whole period: timezone.localtime() per visit takes a
    # lock each time, and with a year of visits and other devices working that queued up.
    tz = timezone.get_current_timezone()
    for started, people in closed.values_list('started_at', 'party_size'):
        local = started.astimezone(tz)
        hour_counts[local.hour] += people or 1
        weekday = (local.weekday() + 2) % 7     # Saturday first
        day_counts[weekday] += people or 1
        day_hours[weekday][local.hour] += people or 1
    busy_hours = [h for h in range(24) if hour_counts[h]]
    hour_range = range(min(busy_hours), max(busy_hours) + 1) if busy_hours else range(0)
    peak_hour = max(hour_range, key=lambda h: hour_counts[h]) if busy_hours else None

    def _hour_label(h):
        return '%d %s' % (h % 12 or 12, 'AM' if h < 12 else 'PM')
    day_names = ['السبت', 'الأحد', 'الاثنين', 'الثلاثاء', 'الأربعاء', 'الخميس', 'الجمعة']
    # The busiest hour of each weekday, and the one after it.
    busy_by_day = []
    for name, total, hours in zip(day_names, day_counts, day_hours):
        ranked = sorted((h for h in range(24) if hours[h]), key=lambda h: (-hours[h], h))[:2]
        top = [{'label': _hour_span(h), 'people': hours[h]} for h in ranked]
        busy_by_day.append({'day': name, 'total': total, 'busiest': total and total == max(day_counts),
                            'first': top[0] if top else None, 'second': top[1] if len(top) > 1 else None})
    # New vs returning: a customer is new if their first visit ever falls inside the period.
    period_customers = set(closed.exclude(customer__isnull=True).values_list('customer_id', flat=True))
    new_customers = 0
    if period_customers:
        from django.db.models import Min
        firsts = (Session.objects.filter(customer_id__in=period_customers)
                  .exclude(status=Session.STATUS_CANCELLED)
                  .values('customer_id').annotate(first=Min('started_at')))
        new_customers = sum(1 for f in firsts if timezone.localtime(f['first']).date() >= date_from)
    guests = closed.filter(customer__isnull=True).count()
    seats = sum(sp.capacity for sp in Space.objects.filter(branch=_branch(request), is_active=True)) or 0
    days = (date_to - date_from).days + 1
    amount_total = totals['amount'] or Decimal('0')
    insights = {
        'peak_hour': _hour_label(peak_hour) if peak_hour is not None else '—',
        'peak_day': day_names[max(range(7), key=lambda i: day_counts[i])] if any(day_counts) else '—',
        'new': new_customers, 'returning': len(period_customers) - new_customers, 'guests': guests,
        'per_seat': (amount_total / seats).quantize(Decimal('0.01')) if seats else Decimal('0'),
        'per_day': (amount_total / days).quantize(Decimal('0.01')) if days > 0 else Decimal('0'),
        'seats': seats,
        'avg_spend': (amount_total / n).quantize(Decimal('0.01')) if n else Decimal('0'),
        'hours_chart': json.dumps({'labels': [_hour_label(h) for h in hour_range],
                                   'values': [hour_counts[h] for h in hour_range]}),
        'days_chart': json.dumps({'labels': day_names, 'values': day_counts}),
        'revenue_chart': json.dumps({'labels': [d['label'] if by_month else d['label'][5:] for d in by_day],
                                     'values': [float(d['amount']) for d in by_day]}),
    }
    sold = Subscription.objects.filter(created_at__date__gte=date_from, created_at__date__lte=date_to)
    plans_sold = list(sold.values('plan__name').annotate(n=Count('id'), amount=Sum('price_paid')).order_by('-amount'))
    sold_totals = sold.aggregate(n=Count('id'), amount=Sum('price_paid'))
    bookings_qs = Booking.objects.filter(start_at__date__gte=date_from, start_at__date__lte=date_to)
    booking_counts = {row['status']: row['n'] for row in bookings_qs.values('status').annotate(n=Count('id'))}
    from .staff_report import staff_actions, staff_summary
    staff_rows = staff_summary(_at(date_from), _at(date_to + timedelta(days=1)))
    try:
        staff_pick = int(request.GET.get('staff')) if request.GET.get('staff') not in (None, '') else None
    except ValueError:
        staff_pick = None
    staff_picked = next((r for r in staff_rows if r['user_id'] == staff_pick), None)
    return render(request, 'workspace/reports.html', {
        'date_from': date_from, 'date_to': date_to,
        'staff_rows': staff_rows, 'staff_picked': staff_picked,
        'staff_items': staff_actions(staff_pick, _at(date_from), _at(date_to + timedelta(days=1))) if staff_picked else [],
        'periods': periods, 'years': years, 'picked_year': date_from.year, 'picked_month': picked_month,
        'whole_year': date_from == date(date_from.year, 1, 1) and date_to in (date(date_from.year, 12, 31), today),
        'months': list(enumerate(MONTH_NAMES, 1)), 'busy_by_day': busy_by_day,
        'totals': {
            'n': n, 'people': totals['people'] or 0, 'hours': billing.format_minutes(all_minutes),
            'covered': billing.format_minutes(totals['covered'] or 0),
            'amount': totals['amount'] or Decimal('0'),
            'avg': billing.format_minutes(all_minutes // n) if n else '0:00',
        },
        'by_type': by_type, 'by_space': by_space, 'by_day': by_day, 'by_month': by_month, 'insights': insights,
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

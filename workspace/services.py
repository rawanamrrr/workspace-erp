"""Workspace operations. Every state change goes through here so the rules live in one place.

Views stay thin: they parse input, call a function below inside its own transaction, and turn
``WorkspaceError`` into a message for the user.
"""
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from . import billing
from .models import (
    Booking, Plan, Session, SessionEvent, SessionLine, SessionPause, SessionSeat,
    SessionSegment, Space, Subscription, SubscriptionLog, SessionDeposit, DiscountCode,
)

SERVICE_CATEGORY_NAME = 'خدمات مساحة العمل'


class WorkspaceError(Exception):
    """A rule was broken; the message is safe to show to the user (Arabic)."""


class OverCapacity(WorkspaceError):
    """The shared space would go over its seats. Not a hard stop: the screen asks the
    employee, and if they agree the call is sent again with over_capacity=True."""


# ── settings ────────────────────────────────────────────────────────────────────────────
def get_rules():
    from settings.policies import get_policy
    return billing.Rules(
        rounding_minutes=int(get_policy('workspace.rounding_minutes') or 0),
        grace_minutes=int(get_policy('workspace.grace_minutes') or 0),
        min_minutes=int(get_policy('workspace.min_minutes') or 0),
    )


def forgotten_after_hours():
    from settings.policies import get_policy
    return int(get_policy('workspace.forgotten_after_hours') or 0)


# ── invoice plumbing ────────────────────────────────────────────────────────────────────
def _service_category():
    from products.models import Category
    cat, _ = Category.objects.get_or_create(
        name=SERVICE_CATEGORY_NAME,
        # A "menu" category is one whose items carry no stock count, which is exactly what a
        # service is: it keeps these out of the low-stock and out-of-stock alerts. Inactive,
        # so it never shows on the cafe menu or the cashier grid.
        defaults={'is_menu_category': True, 'is_active': False},
    )
    if not cat.is_menu_category:
        cat.is_menu_category = True
        cat.save(update_fields=['is_menu_category'])
    return cat


def _service_product(sku, name):
    """Hidden (inactive) product used only to label invoice lines. Never stock-tracked and
    never shown on the cafe menu, the cashier grid or stock reports."""
    from products.models import Product
    product = Product.objects.filter(sku=sku).first()
    if product is None:
        product = Product.objects.create(
            sku=sku, name=name, category=_service_category(), is_active=False,
            cost_price=Decimal('0.00'), price_retail=Decimal('0.00'), unit_measure='PCS',
        )
    elif product.name != name:
        product.name = name
        product.save(update_fields=['name'])
    return product


def time_product(space_type):
    label = Space.type_label(space_type) or 'مساحة'
    return _service_product('WS-TIME-%s' % space_type.upper().replace('_', '-'), 'وقت — %s' % label)


def plan_product(plan):
    product = _service_product('WS-PLAN-%d' % plan.pk, plan.name)
    if plan.product_id != product.pk:
        Plan.objects.filter(pk=plan.pk).update(product=product)
        plan.product = product
    return product


def _recompute(order):
    from restaurant.views import _recompute_order_totals
    _recompute_order_totals(order)
    order.save(update_fields=['subtotal_amount', 'service_charge', 'vat_amount', 'total_amount'])


def _require_shift():
    from sales.utils import get_active_shift
    shift = get_active_shift()
    if shift is None:
        raise WorkspaceError('لا توجد وردية مفتوحة. افتح وردية أولاً.')
    return shift


def open_invoice(branch, user, customer=None):
    """A new open invoice of type 'workspace' (no service charge; VAT per store settings)."""
    from sales.models import Order
    from sales.services import current_vat_snapshot
    shift = _require_shift()
    vat_rate, vat_included = current_vat_snapshot()
    return Order.objects.create(
        user=user, shift=shift, warehouse=branch, customer=customer,
        order_type=Order.ORDER_TYPE_WORKSPACE, table=None, waiter=user,
        is_open=True, is_completed=False,
        # Nothing for the barista yet; cafe items added later set their own status.
        kitchen_status=Order.PREP_DELIVERED,
        vat_rate_snapshot=vat_rate, vat_included_snapshot=vat_included,
    )


def _add_invoice_line(order, product, quantity, unit_price, note='', user=None):
    """A service line: already 'served', never sent to the barista.

    It is logged as a sale movement exactly like a cafe item (out of a product that holds
    no stock, so no quantity changes anywhere): the dashboard, sold-items, profitability
    and sales-analytics reports are all built from those movements, and time or plan
    revenue would be missing from every one of them without it."""
    from products.inventory_services import issue_stock
    from sales.models import OrderItem
    quantity, unit_price = Decimal(quantity), Decimal(unit_price)
    issue_stock(product, order.warehouse, quantity, user=user, reference=str(order.id),
                note='مساحة العمل — فاتورة #%d' % order.id, transaction_type='OUT',
                unit_price=unit_price, allow_negative=True)
    return OrderItem.objects.create(
        order=order, product=product, quantity=quantity, price=unit_price,
        sell_unit='box', cost_price=Decimal('0.00'), note=note,
        kitchen_status=OrderItem.KITCHEN_SERVED, printed=True, recipe_deducted=True,
    )


def _remove_invoice_line(item):
    """Delete a service line together with the sale movement logged for it."""
    from products.models import StockTransaction
    txn = (StockTransaction.objects
           .filter(reference_number=str(item.order_id), product_id=item.product_id,
                   transaction_type='OUT', quantity=item.quantity)
           .order_by('-id').first())
    if txn is not None:
        txn.delete()
    item.delete()


def _log(session, kind, user, detail=''):
    SessionEvent.objects.create(session=session, kind=kind, user=user, detail=detail[:255])


# ── availability ────────────────────────────────────────────────────────────────────────
def occupancy(space):
    """People currently in a space (open seats for per-person, party sizes for whole-space)."""
    sessions = Session.objects.filter(space=space, status__in=Session.RUNNING_STATUSES)
    if space.is_per_person:
        return SessionSeat.objects.filter(session__in=sessions, left_at__isnull=True).count()
    return sum(s.party_size for s in sessions)


def running_session_in(space):
    return Session.objects.filter(space=space, status__in=Session.RUNNING_STATUSES).first()


def booking_conflicts(space, start_at, end_at, exclude_id=None):
    """Bookings that hold `space` during any part of [start_at, end_at)."""
    qs = Booking.objects.filter(space=space, status__in=Booking.HOLDING_STATUSES,
                                start_at__lt=end_at, end_at__gt=start_at)
    if exclude_id:
        qs = qs.exclude(pk=exclude_id)
    return qs


def booked_seats_peak(space, start_at, end_at, exclude_id=None):
    """Most seats held by bookings at any one moment of [start_at, end_at)."""
    rows = list(booking_conflicts(space, start_at, end_at, exclude_id)
                .values_list('start_at', 'end_at', 'people_count'))
    peak = 0
    # The count only goes up where a booking starts, so those moments are enough to check.
    for moment in [start_at] + [s for s, _, _ in rows if s > start_at]:
        peak = max(peak, sum(p for s, e, p in rows if s <= moment < e))
    return peak


def seats_held_now(space, ignore_booking=None):
    """Seats of a per-person space reserved right now by bookings that have not arrived yet."""
    now = timezone.now()
    held = Booking.objects.filter(space=space, status=Booking.STATUS_BOOKED, start_at__lte=now, end_at__gt=now)
    if ignore_booking is not None:
        held = held.exclude(pk=ignore_booking.pk)
    return sum(held.values_list('people_count', flat=True))


def next_booking(space, after=None, within_minutes=None):
    after = after or timezone.now()
    qs = Booking.objects.filter(space=space, status=Booking.STATUS_BOOKED, end_at__gt=after)
    if within_minutes is not None:
        qs = qs.filter(start_at__lte=after + timedelta(minutes=within_minutes))
    return qs.order_by('start_at').first()


def _check_room_for(space, people, *, ignore_session=None, ignore_booking=None, over_capacity=False):
    """Raise if `people` more cannot enter `space` right now. In a shared space, going over
    the seats is only a warning (OverCapacity) that the employee may accept."""
    if not space.is_active:
        raise WorkspaceError('هذه المساحة غير مفعّلة.')
    if space.is_per_person:
        used = occupancy(space)
        if ignore_session is not None and ignore_session.space_id == space.pk:
            used -= ignore_session.people_count
        if over_capacity:
            return
        if used + people > space.capacity:
            raise OverCapacity('%s بها %d من %d، ودخول %d سيجعل العدد %d — أكثر من السعة. '
                               'هل تريد إدخالهم رغم ذلك؟ (يُحتسب كل فرد كالمعتاد)'
                               % (space.name, used, space.capacity, people, used + people))
        held = seats_held_now(space, ignore_booking)
        if used + held + people > space.capacity:
            raise OverCapacity('باقي المقاعد محجوزة الآن (%d محجوز، %d مشغول من %d). '
                               'هل تريد إدخالهم رغم ذلك؟ وإذا لم يحضر صاحب الحجز فسجّل «لم يحضر».'
                               % (held, used, space.capacity))
    else:
        other = Session.objects.filter(space=space, status__in=Session.RUNNING_STATUSES)
        if ignore_session is not None:
            other = other.exclude(pk=ignore_session.pk)
        if other.exists():
            raise WorkspaceError('%s مشغولة الآن بجلسة أخرى.' % space.name)
        if people > space.capacity:
            raise WorkspaceError('العدد (%d) أكبر من سعة %s (%d).' % (people, space.name, space.capacity))
        now = timezone.now()
        held = Booking.objects.filter(space=space, status=Booking.STATUS_BOOKED,
                                      start_at__lte=now, end_at__gt=now)
        if ignore_booking is not None:
            held = held.exclude(pk=ignore_booking.pk)
        blocker = held.first()
        if blocker:
            raise WorkspaceError('%s محجوزة الآن لـ %s حتى %s.' % (
                space.name, blocker.display_name, timezone.localtime(blocker.end_at).strftime('%H:%M')))


# ── subscriptions a customer can use ────────────────────────────────────────────────────
def usable_subscriptions(customer, space_type=None):
    if customer is None:
        return []
    out = []
    for sub in Subscription.objects.filter(customer=customer, status=Subscription.STATUS_ACTIVE) \
                                   .select_related('plan').order_by('end_date'):
        if not sub.is_usable:
            continue
        if space_type and not sub.plan.covers(space_type):
            continue
        out.append(sub)
    return out


# ── visits ──────────────────────────────────────────────────────────────────────────────
def _open_segment(session, space, at):
    return SessionSegment.objects.create(
        session=session, space=space, pricing_mode=space.pricing_mode,
        hourly_rate=space.hourly_rate, day_rate=space.day_rate, started_at=at)


def _close_open_segments(session, at):
    for seg in session.segments.filter(ended_at__isnull=True):
        seg.ended_at = max(at, seg.started_at)
        seg.save(update_fields=['ended_at'])


@transaction.atomic
def check_in(*, branch, space, user, customer=None, guest_name='', people=1,
             subscription=None, booking=None, notes='', planned_minutes=None, over_capacity=False,
             devices=None):
    # Lock the space row so two receptionists cannot both take the last seat / the same room.
    space = Space.objects.select_for_update().get(pk=space.pk)
    people = max(1, int(people or 1))
    _check_room_for(space, people, ignore_booking=booking, over_capacity=over_capacity)
    if customer is not None:
        already = Session.objects.filter(customer=customer, status__in=Session.RUNNING_STATUSES).first()
        if already:
            raise WorkspaceError('العميل لديه جلسة مفتوحة بالفعل في %s.' % already.space.name)
    if subscription is not None:
        if customer is None or subscription.customer_id != customer.pk:
            raise WorkspaceError('الاشتراك لا يخص هذا العميل.')
        if not subscription.is_usable:
            raise WorkspaceError('الاشتراك غير صالح للاستخدام (%s).' % subscription.state_label)
        if not subscription.plan.covers(space.space_type):
            raise WorkspaceError('الاشتراك لا يشمل هذا النوع من المساحات.')

    from . import wifi
    now = timezone.now()
    order = open_invoice(branch, user, customer)
    session = Session.objects.create(
        branch=branch, space=space, customer=customer, guest_name=(guest_name or '').strip(),
        started_at=now, order=order, subscription=subscription, booking=booking,
        party_size=people, notes=(notes or '').strip(), opened_by=user,
        planned_minutes=_clean_planned(planned_minutes), wifi_devices=wifi.clean_devices(devices))
    from .ticket_print import shift_number
    session.shift_no = shift_number(session)
    session.save(update_fields=['shift_no'])
    _open_segment(session, space, now)
    seat_count = people if space.is_per_person else 1
    for i in range(seat_count):
        SessionSeat.objects.create(session=session, joined_at=now,
                                   uses_subscription=(i == 0 and subscription is not None))
    if booking is not None:
        booking.status = Booking.STATUS_CHECKED_IN
        booking.save(update_fields=['status'])
    _log(session, 'checkin', user, '%s — %d فرد' % (space.name, people))
    if wifi.enabled():
        transaction.on_commit(lambda: wifi.create_for(session))
    return session


def _sync_wifi(session):
    """Once this is saved, make the visit's internet code match it: there while the visit
    runs, gone when it isn't."""
    from . import wifi
    if wifi.enabled():
        transaction.on_commit(lambda: wifi.sync(session.pk))


def _require_status(session, *allowed):
    if session.status not in allowed:
        raise WorkspaceError('لا يمكن تنفيذ هذا الإجراء والجلسة «%s».' % session.get_status_display())


@transaction.atomic
def pause(session, user, reason):
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE)
    reason = (reason or '').strip()
    if not reason:
        raise WorkspaceError('اكتب سبب الإيقاف المؤقت.')
    now = timezone.now()
    _close_open_segments(session, now)
    SessionPause.objects.create(session=session, started_at=now, reason=reason[:200], user=user)
    session.status = Session.STATUS_PAUSED
    session.save(update_fields=['status'])
    _log(session, 'pause', user, reason)
    return session


@transaction.atomic
def resume(session, user):
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_PAUSED)
    now = timezone.now()
    session.pauses.filter(ended_at__isnull=True).update(ended_at=now)
    _open_segment(session, session.space, now)
    session.status = Session.STATUS_ACTIVE
    session.save(update_fields=['status'])
    _log(session, 'resume', user)
    return session


@transaction.atomic
def move(session, new_space, user, over_capacity=False):
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    if new_space.pk == session.space_id:
        raise WorkspaceError('الجلسة موجودة في هذه المساحة بالفعل.')
    new_space = Space.objects.select_for_update().get(pk=new_space.pk)
    people = session.people_count if session.space.is_per_person else session.party_size
    _check_room_for(new_space, people, over_capacity=over_capacity)
    now = timezone.now()
    old_name = session.space.name
    was_per_person = session.space.is_per_person
    if session.status == Session.STATUS_ACTIVE:
        _close_open_segments(session, now)
        _open_segment(session, new_space, now)
    if new_space.is_per_person and not was_per_person:
        # Coming out of a room into shared seating: everyone needs their own seat from now.
        have = session.seats.filter(left_at__isnull=True).count()
        for _ in range(max(0, session.party_size - have)):
            SessionSeat.objects.create(session=session, joined_at=now)
    session.space = new_space
    session.save(update_fields=['space'])
    _log(session, 'move', user, '%s ← %s' % (new_space.name, old_name))
    return session


@transaction.atomic
def add_seat(session, user, label='', over_capacity=False):
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    space = Space.objects.select_for_update().get(pk=session.space_id)
    _check_room_for(space, 1, ignore_session=None if space.is_per_person else session,
                    over_capacity=over_capacity)
    session.party_size += 1
    if session.wifi_limit:     # one more person, one more person's internet
        from . import wifi
        session.wifi_limit += wifi.allowance(1)
    session.save(update_fields=['party_size', 'wifi_limit'])
    _sync_wifi(session)
    if space.is_per_person:
        SessionSeat.objects.create(session=session, joined_at=timezone.now(), label=(label or '')[:80])
    _log(session, 'join', user, label or '')
    return session


def _rate_windows(rates, start, end):
    """[(window_start, window_end, rate)] of the space's special-price windows that touch
    start..end, in local time (a window may run past midnight)."""
    from datetime import datetime as _dt
    tz = timezone.get_current_timezone()
    out = []
    day = timezone.localtime(start).date() - timedelta(days=1)
    last = timezone.localtime(end).date()
    while day <= last:
        for r in rates:
            days = r.day_list
            if days and day.weekday() not in days:
                continue
            w_start = timezone.make_aware(_dt.combine(day, r.start_time), tz)
            end_day = day + timedelta(days=1) if r.end_time <= r.start_time else day
            w_end = timezone.make_aware(_dt.combine(end_day, r.end_time), tz)
            if w_end > start and w_start < end:
                out.append((w_start, w_end, r.hourly_rate))
        day += timedelta(days=1)
    return out


def _split_by_rates(seg_start, seg_end, base_rate, rates):
    """Cut one stretch of time into pieces, each with its hourly price."""
    if not rates:
        return [(seg_start, seg_end, base_rate)]
    windows = _rate_windows(rates, seg_start, seg_end)
    if not windows:
        return [(seg_start, seg_end, base_rate)]
    cuts = {seg_start, seg_end}
    for w_start, w_end, _r in windows:
        for t in (w_start, w_end):
            if seg_start < t < seg_end:
                cuts.add(t)
    cuts = sorted(cuts)
    pieces = []
    for a, b in zip(cuts, cuts[1:]):
        mid = a + (b - a) / 2
        rate = next((r for ws, we, r in windows if ws <= mid < we), base_rate)
        if pieces and pieces[-1][2] == rate and pieces[-1][1] == a:
            pieces[-1] = (pieces[-1][0], b, rate)
        else:
            pieces.append((a, b, rate))
    return pieces


def _segments_for(session, until):
    out = []
    rates_by_space = {}
    for seg in session.segments.select_related('space').all():
        end = seg.ended_at or until
        if end <= seg.started_at:
            continue
        if seg.space_id not in rates_by_space:
            rates_by_space[seg.space_id] = list(seg.space.rates.filter(is_active=True))
        for start, stop, rate in _split_by_rates(seg.started_at, end, seg.hourly_rate, rates_by_space[seg.space_id]):
            out.append(billing.Segment(
                start=start, end=stop,
                per_person=(seg.pricing_mode == Space.PRICING_PER_PERSON),
                hourly_rate=rate, day_rate=seg.day_rate,
                space_type=seg.space.space_type, space_name=seg.space.name))
    return out


def _coverage(session):
    """(minutes the subscription can still pay, space types it is valid for)."""
    sub = session.subscription
    if sub is None or not sub.is_usable:
        return 0, None
    return sub.minutes_remaining, sub.plan.space_type_list


def preview(session, at=None):
    """What the visit would cost if it ended at `at` (default now). Read-only."""
    at = at or timezone.now()
    if session.ended_at and session.status in (Session.STATUS_CHECKOUT, Session.STATUS_CLOSED):
        at = session.ended_at
    segments = _segments_for(session, at)
    rules = get_rules()
    coverage, covered_types = _coverage(session)
    seats = list(session.seats.all())
    main_id = seats[0].pk if seats else None
    rows = []
    total = Decimal('0.00')
    billed = covered = raw = 0
    for seat in seats:
        if seat.billed:
            rows.append({'seat': seat, 'charge': None, 'amount': seat.amount,
                         'minutes': seat.billed_minutes + seat.covered_minutes})
            total += seat.amount
            continue
        charge = billing.compute_seat_charge(
            seat.joined_at, seat.left_at or at, segments, rules,
            include_flat=(seat.pk == main_id),
            coverage_minutes=coverage if seat.uses_subscription else 0,
            covered_types=covered_types)
        rows.append({'seat': seat, 'charge': charge, 'amount': charge.amount,
                     'minutes': charge.raw_minutes})
        total += charge.amount
        billed += charge.billed_minutes
        covered += charge.covered_minutes
        raw = max(raw, charge.raw_minutes)
    return {'rows': rows, 'time_total': total, 'billed_minutes': billed,
            'covered_minutes': covered, 'elapsed_minutes': raw, 'at': at}


def _bill_seat(session, seat, charge, *, early_leave=False):
    """Write one seat's charge onto the invoice and mark the seat billed."""
    lines = []
    for part in charge.parts:
        if not part.billed_minutes and not part.covered_minutes:
            continue    # a few minutes fully forgiven by the grace rule: nothing to show
        # The exact time stayed comes first, so the printed invoice shows it to the minute;
        # what was charged follows (it can differ: rounding, minimum, the daily cap).
        # Just the exact time stayed (and from–to below); the charged hours aren't printed.
        note = '%s س' % billing.format_minutes(part.raw_minutes)
        if part.covered_minutes and not part.billed_minutes:
            note += ' — مغطى بالاشتراك'
        if len(charge.parts) == 1 and seat.joined_at and seat.left_at:
            def fmt(t):
                t = timezone.localtime(t)
                return t.strftime('%I:%M').lstrip('0') + (' م' if t.hour >= 12 else ' ص')
            start = seat.joined_at.replace(second=0, microsecond=0)
            end = seat.left_at.replace(second=0, microsecond=0)
            if not session.pauses.exists():
                # a started minute counts as a minute: line the shown end up with «قعد …»
                end = start + timedelta(minutes=part.raw_minutes)
            note += ' (من %s إلى %s)' % (fmt(start), fmt(end))
        if part.billed_minutes and part.hourly_rate:
            note += ' — × %s' % ('%g' % float(part.hourly_rate))
        if part.space_name:
            note = '%s — %s' % (part.space_name, note)
        lines.append((part.space_type, part.amount, note))
    seat.billed = True
    seat.billed_minutes = charge.billed_minutes
    seat.covered_minutes = charge.covered_minutes
    seat.amount = charge.amount
    seat.save(update_fields=['billed', 'billed_minutes', 'covered_minutes', 'amount', 'left_at'])
    return lines


def _write_lines(session, grouped, *, early_leave=False, user=None):
    """grouped: {(space_type, amount, note): count} → one invoice line per group, quantity =
    number of people, so the existing split screen can let one of them pay their share."""
    for (space_type, amount, note), count in grouped.items():
        item = _add_invoice_line(session.order, time_product(space_type), count, amount, note, user=user)
        SessionLine.objects.create(session=session, order_item=item, is_early_leave=early_leave)


def _use_subscription(session, minutes, user):
    if not minutes or session.subscription_id is None:
        return
    sub = Subscription.objects.select_for_update().get(pk=session.subscription_id)
    sub.minutes_used += minutes
    note = 'جلسة #%d' % session.pk
    if sub.visits_total is not None and not session.visit_consumed:
        # a visits package: the whole visit costs one visit, however long it was
        sub.visits_used += 1
        session.visit_consumed = True
        Session.objects.filter(pk=session.pk).update(visit_consumed=True)
        note += ' — زيارة %d من %d' % (sub.visits_used, sub.visits_total)
    sub.save(update_fields=['minutes_used', 'visits_used'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_USE,
                                   minutes_delta=minutes, session=session, user=user, note=note)


def time_discount_for(session, time_total):
    """(amount, description) taken off a visit's time charge: the customer's standing price
    break first, then the discount code on what is left."""
    base = Decimal(time_total or 0)
    off, why = Decimal('0.00'), []
    customer = session.customer if session.customer_id else None
    pct = getattr(customer, 'time_discount_percent', None) or Decimal('0.00')
    if pct > 0 and base > 0:
        part = (base * pct / Decimal('100')).quantize(billing.CENT)
        off += part
        why.append('خصم العميل %s%%' % ('%f' % pct).rstrip('0').rstrip('.'))
    code = session.discount_code if session.discount_code_id else None
    if code is not None and not code.problem and base - off > 0:
        part = code.discount_on(base - off)
        if part > 0:
            off += part
            why.append('كود %s (%s)' % (code.code, code.label))
    return off, ' + '.join(why)


@transaction.atomic
def set_discount_code(session, user, text):
    """Put a discount code on a visit (or take it off with an empty text). While the visit
    runs it is only remembered; once the time is on the invoice it is applied at once."""
    session = Session.objects.select_for_update().get(pk=session.pk)
    text = (text or '').strip()
    if session.status == Session.STATUS_CHECKOUT:
        if session.order is None or not session.order.is_open:
            raise WorkspaceError('تم دفع الفاتورة.')
        code = _find_code(text) if text else None
        order = session.order
        old_off = session.time_discount_applied or Decimal('0.00')
        if old_off > 0 and session.discount_code_id:
            DiscountCode.objects.filter(pk=session.discount_code_id, used_count__gt=0).update(
                used_count=F('used_count') - 1)
        session.discount_code = code
        new_off, _why = time_discount_for(session, session.time_amount)
        fixed = order.discount if order.discount_type == 'fixed' else Decimal('0.00')
        order.discount = max(Decimal('0.00'), (fixed or Decimal('0.00')) - old_off + new_off)
        order.discount_type = 'fixed'
        order.save(update_fields=['discount', 'discount_type'])
        _recompute(order)
        if code is not None and new_off > 0:
            DiscountCode.objects.filter(pk=code.pk).update(used_count=F('used_count') + 1)
        session.time_discount_applied = new_off
        session.save(update_fields=['discount_code', 'time_discount_applied'])
        _log(session, 'note', user, ('كود خصم: %s' % code.code) if code else 'إلغاء كود الخصم')
        return session
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    session.discount_code = _find_code(text) if text else None
    session.save(update_fields=['discount_code'])
    _log(session, 'note', user, ('كود خصم: %s' % session.discount_code.code) if session.discount_code else 'إلغاء كود الخصم')
    return session


def _find_code(text):
    code = DiscountCode.objects.filter(code__iexact=text).first()
    if code is None:
        raise WorkspaceError('كود الخصم غير صحيح.')
    if code.problem:
        raise WorkspaceError(code.problem)
    return code


@transaction.atomic
def leave_seat(session, seat, user):
    """One person leaves early: their time goes on the invoice now, so it can be paid with
    'تقسيم الفاتورة' while the rest of the group stays."""
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    if not session.space.is_per_person:
        if session.party_size <= 1:
            raise WorkspaceError('هذا آخر فرد — أنهِ الجلسة بدلاً من ذلك.')
        session.party_size -= 1
        session.save(update_fields=['party_size'])
        _log(session, 'leave', user)
        return session
    seat = SessionSeat.objects.select_for_update().get(pk=seat.pk, session=session)
    if seat.left_at is not None:
        raise WorkspaceError('هذا الفرد غادر بالفعل.')
    if session.seats.filter(left_at__isnull=True).count() <= 1:
        raise WorkspaceError('هذا آخر فرد — أنهِ الجلسة بدلاً من ذلك.')
    seats = list(session.seats.all())
    now = timezone.now()
    coverage, covered_types = _coverage(session)
    charge = billing.compute_seat_charge(
        seat.joined_at, now, _segments_for(session, now), get_rules(),
        include_flat=(seat.pk == seats[0].pk),
        coverage_minutes=coverage if seat.uses_subscription else 0, covered_types=covered_types)
    seat.left_at = now
    grouped = {}
    for key in _bill_seat(session, seat, charge, early_leave=True):
        grouped[key] = grouped.get(key, 0) + 1
    _write_lines(session, grouped, early_leave=True, user=user)
    _use_subscription(session, charge.covered_minutes, user)
    session.party_size = max(1, session.party_size - 1)
    session.save(update_fields=['party_size'])
    _recompute(session.order)
    _log(session, 'leave', user, '%s — %s ج.م' % (seat.label or 'فرد', charge.amount))
    return session


@transaction.atomic
def checkout(session, user, ended_at=None, reason=''):
    """End the visit: put the time on the invoice. The invoice is then paid on the bill
    screen. `ended_at` (earlier than now) is for a forgotten checkout and needs a reason."""
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    if session.order is None or not session.order.is_open:
        raise WorkspaceError('فاتورة الجلسة غير مفتوحة.')
    _sync_wifi(session)
    now = timezone.now()
    overridden = False
    if ended_at is not None and ended_at < now - timedelta(minutes=1):
        if not (reason or '').strip():
            raise WorkspaceError('اكتب سبب تعديل وقت الخروج.')
        if ended_at <= session.started_at:
            raise WorkspaceError('وقت الخروج يجب أن يكون بعد وقت الدخول.')
        last_seat = session.seats.order_by('-joined_at').first()
        if last_seat and ended_at < last_seat.joined_at:
            raise WorkspaceError('وقت الخروج قبل انضمام آخر فرد.')
        overridden = True
        end = ended_at
    else:
        end = now

    session.pauses.filter(ended_at__isnull=True).update(ended_at=end)
    _close_open_segments(session, end)
    # A manual end time may cut segments that ran past it.
    for seg in session.segments.filter(ended_at__gt=end):
        seg.ended_at = max(end, seg.started_at)
        seg.save(update_fields=['ended_at'])

    segments = _segments_for(session, end)
    rules = get_rules()
    coverage, covered_types = _coverage(session)
    seats = list(session.seats.all())
    grouped = {}
    billed = covered = 0
    total = Decimal('0.00')
    for seat in seats:
        if seat.billed:
            total += seat.amount
            billed += seat.billed_minutes
            covered += seat.covered_minutes
            continue
        charge = billing.compute_seat_charge(
            seat.joined_at, end, segments, rules, include_flat=(seat.pk == seats[0].pk),
            coverage_minutes=coverage if seat.uses_subscription else 0, covered_types=covered_types)
        seat.left_at = end
        for key in _bill_seat(session, seat, charge):
            grouped[key] = grouped.get(key, 0) + 1
        if charge.covered_minutes:
            _use_subscription(session, charge.covered_minutes, user)
        total += charge.amount
        billed += charge.billed_minutes
        covered += charge.covered_minutes
    _write_lines(session, grouped, user=user)

    # Member cafe discount: a percentage of the cafe items on this invoice.
    order = session.order
    discount = Decimal('0.00')
    sub = session.subscription
    if sub is not None and sub.cafe_discount_percent > 0 and not order.discount:
        time_item_ids = set(session.lines.values_list('order_item_id', flat=True))
        cafe_total = sum((i.subtotal for i in order.items.filter(is_void=False)
                          if i.pk not in time_item_ids), Decimal('0.00'))
        discount = (cafe_total * sub.cafe_discount_percent / Decimal('100')).quantize(billing.CENT)
        if discount > 0:
            order.discount = discount
            order.discount_type = 'fixed'
            order.save(update_fields=['discount', 'discount_type'])
    # The customer's own price break and/or a discount code: off the time charge only.
    time_discount, _why = time_discount_for(session, total)
    if time_discount > 0:
        order.discount = (order.discount if order.discount_type == 'fixed' else Decimal('0.00')) + time_discount
        order.discount_type = 'fixed'
        order.save(update_fields=['discount', 'discount_type'])
        if session.discount_code_id and not session.discount_code.problem:
            DiscountCode.objects.filter(pk=session.discount_code_id).update(used_count=F('used_count') + 1)
    session.time_discount_applied = time_discount
    # Money already taken during the visit comes off the bill (before tax, so the amount
    # the customer still owes drops by exactly what they paid).
    deposit_net = paid_deposits(session)[1]
    if deposit_net > 0:
        order.discount = (order.discount if order.discount_type == 'fixed' else Decimal('0.00')) + deposit_net
        order.discount_type = 'fixed'
        order.save(update_fields=['discount', 'discount_type'])
    _recompute(order)

    session.status = Session.STATUS_CHECKOUT
    session.ended_at = end
    session.billed_minutes = billed
    session.covered_minutes = covered
    session.time_amount = total
    session.cafe_discount_applied = discount
    session.end_overridden = overridden
    session.end_override_reason = (reason or '').strip()[:200] if overridden else ''
    session.closed_by = user
    session.save()
    detail = '%s ج.م' % total
    if overridden:
        detail += ' — وقت خروج معدّل: %s (%s)' % (timezone.localtime(end).strftime('%H:%M'), reason.strip())
    _log(session, 'checkout', user, detail)
    return session


@transaction.atomic
def reopen(session, user):
    """Undo a checkout that has not been paid yet: remove the time lines and keep counting
    from where the visit stopped (the gap is treated as a pause)."""
    from sales.models import Order
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_CHECKOUT)
    order = session.order
    if order is None or not order.is_open:
        raise WorkspaceError('تم دفع الفاتورة — لا يمكن إعادة فتح الجلسة.')
    if Order.objects.filter(split_from=order, created_at__gte=session.ended_at).exists():
        raise WorkspaceError('تم دفع جزء من الفاتورة بعد إنهاء الجلسة — لا يمكن إعادة فتحها.')
    ended = session.ended_at
    now = timezone.now()
    for line in session.lines.filter(is_early_leave=False).select_related('order_item'):
        _remove_invoice_line(line.order_item)
    refund = 0
    for seat in session.seats.filter(left_at=ended, billed=True):
        refund += seat.covered_minutes
        seat.left_at = None
        seat.billed = False
        seat.billed_minutes = seat.covered_minutes = 0
        seat.amount = Decimal('0.00')
        seat.save()
    if refund and session.subscription_id:
        sub = Subscription.objects.select_for_update().get(pk=session.subscription_id)
        sub.minutes_used = max(0, sub.minutes_used - refund)
        if session.visit_consumed:
            sub.visits_used = max(0, sub.visits_used - 1)
            session.visit_consumed = False
        sub.save(update_fields=['minutes_used', 'visits_used'])
        SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_REFUND_USE,
                                       minutes_delta=-refund, session=session, user=user,
                                       note='إعادة فتح جلسة #%d' % session.pk)
    deposit_net = paid_deposits(session)[1]
    time_off = session.time_discount_applied or Decimal('0.00')
    if session.cafe_discount_applied or deposit_net > 0 or time_off > 0:
        # checkout() added these; it adds them again next time the visit ends
        order.discount = max(Decimal('0.00'), (order.discount or Decimal('0.00'))
                             - (session.cafe_discount_applied or Decimal('0.00')) - deposit_net - time_off)
        order.save(update_fields=['discount'])
    if time_off > 0 and session.discount_code_id:
        DiscountCode.objects.filter(pk=session.discount_code_id, used_count__gt=0).update(
            used_count=F('used_count') - 1)
    _recompute(order)
    SessionPause.objects.create(session=session, started_at=ended, ended_at=now,
                                reason='إعادة فتح بعد إنهاء', user=user)
    _open_segment(session, session.space, now)
    session.status = Session.STATUS_ACTIVE
    session.ended_at = None
    session.billed_minutes = session.covered_minutes = 0
    session.time_amount = session.cafe_discount_applied = Decimal('0.00')
    session.time_discount_applied = Decimal('0.00')
    session.end_overridden = False
    session.end_override_reason = ''
    session.save()
    _sync_wifi(session)
    _log(session, 'reopen', user)
    return session


def refresh_member_cafe_discount(order):
    """Cafe items added to an ended visit's invoice (the reception adds them right after
    stopping the clock, as the person leaves) get the member's cafe discount too: work it
    out again from what is on the invoice now and change only that part of the discount."""
    session = Session.objects.filter(order=order, status=Session.STATUS_CHECKOUT).select_related('subscription').first()
    if session is None or session.subscription is None or session.subscription.cafe_discount_percent <= 0:
        return
    old = session.cafe_discount_applied or Decimal('0.00')
    if not old and order.discount and order.discount_type != 'fixed':
        return   # a percentage discount was put on by hand: checkout() leaves it alone too
    time_item_ids = set(session.lines.values_list('order_item_id', flat=True))
    cafe_total = sum((i.subtotal for i in order.items.filter(is_void=False)
                      if i.pk not in time_item_ids and not (i.product and (i.product.sku or '').startswith('WS-'))),
                     Decimal('0.00'))
    new = (cafe_total * session.subscription.cafe_discount_percent / Decimal('100')).quantize(billing.CENT)
    if new == old:
        return
    order.discount = max(Decimal('0.00'), (order.discount or Decimal('0.00')) - old + new)
    order.discount_type = 'fixed'
    order.save(update_fields=['discount', 'discount_type'])
    Session.objects.filter(pk=session.pk).update(cafe_discount_applied=new)
    _recompute(order)


@transaction.atomic
def remove_cafe_item(session, user, item_id, qty=None, reason='', approver=None):
    """Take a drink added by mistake off a visit's bill, wholly or `qty` of it. If the time
    was already ended (the mistake is usually seen while paying), it is ended again after."""
    from sales.models import Order, OrderItem
    from sales.services import cancel_line
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED, Session.STATUS_CHECKOUT)
    reason = (reason or '').strip()
    if not reason:
        raise WorkspaceError('اكتب سبب الحذف.')
    order = Order.objects.select_for_update().filter(pk=session.order_id).first()
    if order is None or not order.is_open:
        raise WorkspaceError('تم دفع الفاتورة — اعمل مرتجعاً بدلاً من الحذف.')
    item = OrderItem.objects.select_for_update().filter(pk=item_id, order=order, is_void=False).first()
    if item is None:
        raise WorkspaceError('الصنف غير موجود على الحساب. حدّث الصفحة.')
    if hasattr(item, 'workspace_line') or (item.product and (item.product.sku or '').startswith('WS-')):
        raise WorkspaceError('يمكن حذف طلبات الكافيه فقط.')
    if qty is not None and not 0 < qty <= item.quantity:
        raise WorkspaceError('الكمية غير صحيحة.')
    ended = session.status == Session.STATUS_CHECKOUT
    if ended:
        left_at, overridden, why = session.ended_at, session.end_overridden, session.end_override_reason
        session = reopen(session, user)
        order = session.order
        earlier = left_at < timezone.now() - timedelta(minutes=1)
        if earlier:      # the visit really ended back then: nothing of the gap may stay on it
            session.pauses.filter(started_at=left_at, ended_at__gt=left_at).delete()
            session.segments.filter(started_at__gt=left_at, ended_at__isnull=True).delete()
    cancel_line(item, qty, user, reason[:200])
    _recompute(order)
    if ended:
        session = checkout(session, user, ended_at=left_at if earlier else None, reason=why or reason)
        session.end_overridden, session.end_override_reason = overridden, why
        session.save(update_fields=['end_overridden', 'end_override_reason'])
    paid = paid_deposits(session)[1]
    if paid > 0:
        time_ids = set(session.lines.values_list('order_item_id', flat=True))
        cafe = sum((i.subtotal for i in order.items.filter(is_void=False) if i.pk not in time_ids), Decimal('0.00'))
        time_total = session.time_amount if ended else preview(session)['time_total']
        if paid > time_total + cafe + Decimal('0.01'):
            raise WorkspaceError('العميل دفع جزءاً أكبر من الحساب بعد الحذف. أنهِ الجلسة ثم اعمل مرتجعاً للصنف.')
    count = ('%f' % (qty if qty is not None else item.quantity)).rstrip('0').rstrip('.')
    _log(session, 'note', user, 'حذف من الحساب: %s × %s — %s%s' % (
        item.product.name if item.product else '', count, reason[:120],
        ' (بموافقة %s)' % (approver.get_full_name() or approver.username) if approver else ''))
    return session


def mark_closed(session, user=None):
    """The invoice was paid: the visit is finished."""
    if session.status != Session.STATUS_CHECKOUT:
        return
    session.status = Session.STATUS_CLOSED
    session.save(update_fields=['status'])
    if session.booking_id:
        Booking.objects.filter(pk=session.booking_id).update(status=Booking.STATUS_COMPLETED)
    _log(session, 'close', user)


@transaction.atomic
def cancel(session, user, reason):
    """Cancel a visit opened by mistake. Only possible while nothing is on its invoice."""
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    reason = (reason or '').strip()
    if not reason:
        raise WorkspaceError('اكتب سبب الإلغاء.')
    order = session.order
    if order is not None and order.items.filter(is_void=False).exists():
        raise WorkspaceError('على الفاتورة أصناف — ألغِ الأصناف أولاً أو أنهِ الجلسة.')
    now = timezone.now()
    _close_open_segments(session, now)
    session.pauses.filter(ended_at__isnull=True).update(ended_at=now)
    session.seats.filter(left_at__isnull=True).update(left_at=now)
    if order is not None and order.is_open:
        from sales.models import Order
        order.is_open = False
        order.is_completed = False
        order.status = Order.STATUS_VOID
        order.voided_at = now
        order.voided_by = user
        order.void_reason = 'إلغاء جلسة: %s' % reason
        order.save(update_fields=['is_open', 'is_completed', 'status', 'voided_at', 'voided_by', 'void_reason'])
    session.status = Session.STATUS_CANCELLED
    session.ended_at = now
    session.closed_by = user
    session.save(update_fields=['status', 'ended_at', 'closed_by'])
    _sync_wifi(session)
    if session.booking_id:
        Booking.objects.filter(pk=session.booking_id).update(status=Booking.STATUS_BOOKED)
    _log(session, 'cancel', user, reason)
    return session


# ── bookings ────────────────────────────────────────────────────────────────────────────
def _validate_booking_window(space, start_at, end_at, people, exclude_id=None):
    if not space.is_bookable:
        raise WorkspaceError('%s غير قابلة للحجز المسبق.' % space.name)
    if end_at <= start_at:
        raise WorkspaceError('وقت النهاية يجب أن يكون بعد وقت البداية.')
    if people > space.capacity:
        raise WorkspaceError('العدد (%d) أكبر من سعة %s (%d).' % (people, space.name, space.capacity))
    if space.is_per_person:
        # Shared seating: many bookings can overlap, as long as there are seats for everyone.
        booked = booked_seats_peak(space, start_at, end_at, exclude_id)
        if booked + people > space.capacity:
            raise WorkspaceError('لا توجد مقاعد كافية في %s في هذا الوقت: المتاح %d من %d.' % (
                space.name, max(space.capacity - booked, 0), space.capacity))
        return
    clash = booking_conflicts(space, start_at, end_at, exclude_id).first()
    if clash:
        raise WorkspaceError('يتعارض مع حجز %s من %s إلى %s.' % (
            clash.display_name,
            timezone.localtime(clash.start_at).strftime('%H:%M'),
            timezone.localtime(clash.end_at).strftime('%H:%M')))


@transaction.atomic
def create_booking(*, space, start_at, end_at, user, customer=None, contact_name='',
                   contact_phone='', title='', people=1, notes='', confirmed=True):
    space = Space.objects.select_for_update().get(pk=space.pk)   # serialises competing bookings
    people = max(1, int(people or 1))
    if end_at <= timezone.now():
        raise WorkspaceError('لا يمكن الحجز في وقت مضى.')
    _validate_booking_window(space, start_at, end_at, people)
    return Booking.objects.create(
        space=space, customer=customer, contact_name=(contact_name or '').strip()[:120],
        contact_phone=(contact_phone or '').strip()[:30], title=(title or '').strip()[:150],
        start_at=start_at, end_at=end_at, people_count=people,
        notes=(notes or '').strip()[:255], created_by=user, is_confirmed=bool(confirmed))


def rate_at(space, at=None):
    """The space's hourly price at this moment (a special-price window, or the normal price)."""
    at = at or timezone.now()
    rates = [r for r in space.rates.all() if r.is_active]
    for a, b, rate in _split_by_rates(at, at + timedelta(minutes=1), space.hourly_rate, rates):
        return rate
    return space.hourly_rate


def rates_for_screen(space):
    """The special-price windows for the reception screen: [{days, from, to, rate}] (minutes)."""
    return [{'days': r.day_list, 'from': r.start_time.hour * 60 + r.start_time.minute,
             'to': r.end_time.hour * 60 + r.end_time.minute, 'rate': float(r.hourly_rate)}
            for r in space.rates.all() if r.is_active]


def booking_cost(booking):
    """What the booked time will cost at today's price (the final bill follows the real time)."""
    space = booking.space
    minutes = max(0, int((booking.end_at - booking.start_at).total_seconds() // 60))
    people = booking.people_count if space.is_per_person else 1
    rates = [r for r in space.rates.all() if r.is_active]
    cost = sum((billing.price(int((b - a).total_seconds() // 60), rate)
                for a, b, rate in _split_by_rates(booking.start_at, booking.end_at, space.hourly_rate, rates)),
               Decimal('0')) * people if minutes else Decimal('0')
    if space.day_rate and space.day_rate > 0:
        cost = min(cost, Decimal(space.day_rate) * people)
    return cost.quantize(billing.CENT)


def confirm_booking(booking, user, confirmed=True):
    if booking.status != Booking.STATUS_BOOKED:
        raise WorkspaceError('الحجز «%s».' % booking.get_status_display())
    booking.is_confirmed = bool(confirmed)
    booking.save(update_fields=['is_confirmed'])
    return booking


def booking_deposit_paid(booking):
    order = booking.deposit_order if booking.deposit_order_id else None
    return order is not None and not order.is_open and (order.close_type or '') != ''


@transaction.atomic
def start_booking_deposit(booking, user, branch, amount):
    """Prepare a small invoice for the booking's عربون (what the customer hands over, tax
    included). It is paid like any invoice and comes off the visit's bill on arrival."""
    booking = Booking.objects.select_for_update().get(pk=booking.pk)
    if booking.status != Booking.STATUS_BOOKED:
        raise WorkspaceError('الحجز «%s».' % booking.get_status_display())
    if booking_deposit_paid(booking):
        raise WorkspaceError('تم دفع عربون لهذا الحجز بالفعل.')
    try:
        amount = Decimal(str(amount)).quantize(billing.CENT)
    except Exception:
        raise WorkspaceError('اكتب مبلغ العربون.')
    if amount <= 0:
        raise WorkspaceError('اكتب مبلغ العربون.')
    old = booking.deposit_order if booking.deposit_order_id else None
    if old is not None:           # prepared earlier and never paid
        booking.deposit_order = None
        booking.save(update_fields=['deposit_order'])
        for item in old.items.all():
            _remove_invoice_line(item)
        old.delete()
    note = 'عربون حجز #%d — %s' % (booking.pk, booking.space.name)
    order = open_invoice(branch, user, booking.customer)
    item = _add_invoice_line(order, deposit_product(), 1, amount, note=note, user=user)
    _recompute(order)
    if order.total_amount != amount and order.total_amount > 0:
        net = (amount * amount / order.total_amount).quantize(billing.CENT)
        _remove_invoice_line(item)
        _add_invoice_line(order, deposit_product(), 1, net, note=note, user=user)
        _recompute(order)
    booking.deposit_order = order
    booking.deposit_amount = order.total_amount
    booking.save(update_fields=['deposit_order', 'deposit_amount'])
    return booking


@transaction.atomic
def update_booking(booking, *, start_at, end_at, people, user, space=None, title=None, notes=None):
    if booking.status != Booking.STATUS_BOOKED:
        raise WorkspaceError('لا يمكن تعديل حجز «%s».' % booking.get_status_display())
    space = Space.objects.select_for_update().get(pk=(space or booking.space).pk)
    people = max(1, int(people or 1))
    _validate_booking_window(space, start_at, end_at, people, exclude_id=booking.pk)
    booking.space = space
    booking.start_at, booking.end_at, booking.people_count = start_at, end_at, people
    if title is not None:
        booking.title = title.strip()[:150]
    if notes is not None:
        booking.notes = notes.strip()[:255]
    booking.save()
    return booking


def cancel_booking(booking, user, reason='', no_show=False):
    if booking.status != Booking.STATUS_BOOKED:
        raise WorkspaceError('لا يمكن إلغاء حجز «%s».' % booking.get_status_display())
    booking.status = Booking.STATUS_NO_SHOW if no_show else Booking.STATUS_CANCELLED
    booking.cancelled_reason = (reason or '').strip()[:200]
    booking.save(update_fields=['status', 'cancelled_reason'])
    return booking


MAX_PLANNED_MINUTES = 24 * 60


def _clean_planned(minutes):
    """A planned visit length in whole minutes, or None for an open-ended visit."""
    try:
        minutes = int(minutes or 0)
    except (TypeError, ValueError):
        return None
    return min(minutes, MAX_PLANNED_MINUTES) if minutes > 0 else None


@transaction.atomic
def extend_plan(session, user, minutes):
    """Push the expected end of a running visit later (the person decided to stay longer).
    Counted from the planned end, or from now if that has already passed."""
    if session.status not in Session.RUNNING_STATUSES:
        raise WorkspaceError('الجلسة ليست جارية.')
    minutes = _clean_planned(minutes)
    if not minutes:
        raise WorkspaceError('حدد مدة التمديد.')
    now = timezone.now()
    base = max(session.planned_end or now, now)
    total = int(round((base + timedelta(minutes=minutes) - session.started_at).total_seconds() / 60))
    session.planned_minutes = min(max(total, 1), MAX_PLANNED_MINUTES)
    session.save(update_fields=['planned_minutes'])
    _log(session, 'note', user, 'تمديد الوقت المتوقع %d دقيقة — حتى %s' % (
        minutes, timezone.localtime(session.planned_end).strftime('%H:%M')))
    return session


def check_in_booking(booking, user, branch, over_capacity=False):
    if booking.status != Booking.STATUS_BOOKED:
        raise WorkspaceError('الحجز «%s».' % booking.get_status_display())
    session = check_in(branch=branch, space=booking.space, user=user, customer=booking.customer,
                       guest_name=booking.contact_name or booking.title, people=booking.people_count,
                       booking=booking, notes=booking.notes, over_capacity=over_capacity)
    if booking_deposit_paid(booking):
        # the عربون was paid in advance: it comes off this visit's bill like any part payment
        order = booking.deposit_order
        SessionDeposit.objects.get_or_create(order=order, defaults={
            'session': session, 'amount': order.total_amount, 'net': order.subtotal_amount, 'user': user})
    return session


# ── plans and subscriptions ─────────────────────────────────────────────────────────────
@transaction.atomic
def sell_plan(*, customer, plan, user, branch, space=None, start_date=None):
    """Sell a package / membership / day pass. The price goes on the customer's open visit
    invoice if they have one, otherwise on a new open invoice — either way it is paid on the
    normal bill screen, and revenue is recognised by that invoice (at sale)."""
    if customer is None:
        raise WorkspaceError('اختر عميلاً مسجلاً لبيع الاشتراك.')
    if not plan.is_active:
        raise WorkspaceError('هذه الخطة غير متاحة للبيع.')
    start = start_date or timezone.localdate()
    running = Session.objects.filter(customer=customer, status__in=Session.RUNNING_STATUSES,
                                     order__is_open=True).select_related('order').first()
    order = running.order if running else open_invoice(branch, user, customer)
    _add_invoice_line(order, plan_product(plan), 1, plan.price,
                      'صالح حتى %s' % (start + timedelta(days=plan.validity_days - 1)).strftime('%Y-%m-%d'),
                      user=user)
    _recompute(order)
    sub = Subscription.objects.create(
        customer=customer, plan=plan, space=space, start_date=start,
        end_date=start + timedelta(days=max(plan.validity_days, 1) - 1),
        minutes_total=None if plan.plan_type == Plan.TYPE_VISITS else plan.included_minutes,
        visits_total=plan.included_visits if plan.plan_type == Plan.TYPE_VISITS else None,
        price_paid=plan.price,
        cafe_discount_percent=plan.cafe_discount_percent, order=order, created_by=user)
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_PURCHASE, user=user,
                                   note='%s — %s ج.م' % (plan.name, plan.price))
    # Bought during a visit with nothing covering it yet: start using it right away.
    if running and running.subscription_id is None and plan.covers(running.space.space_type):
        running.subscription = sub
        running.save(update_fields=['subscription'])
        first = running.seats.order_by('joined_at', 'id').first()
        if first and not first.billed:
            first.uses_subscription = True
            first.save(update_fields=['uses_subscription'])
    return sub, order


def _sub_for_update(subscription):
    return Subscription.objects.select_for_update().get(pk=subscription.pk)


@transaction.atomic
def adjust_subscription(subscription, user, *, minutes_delta=0, days_delta=0, note=''):
    """Manual correction of used minutes and/or the expiry date. A note is required."""
    note = (note or '').strip()
    if not note:
        raise WorkspaceError('اكتب سبب التعديل.')
    if not minutes_delta and not days_delta:
        raise WorkspaceError('لا يوجد تعديل.')
    sub = _sub_for_update(subscription)
    if minutes_delta:
        sub.minutes_used = max(0, sub.minutes_used + int(minutes_delta))
    if days_delta:
        sub.end_date = sub.end_date + timedelta(days=int(days_delta))
        if sub.end_date < sub.start_date:
            raise WorkspaceError('تاريخ الانتهاء لا يمكن أن يسبق تاريخ البداية.')
    sub.save(update_fields=['minutes_used', 'end_date'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_ADJUST, user=user,
                                   minutes_delta=int(minutes_delta or 0), days_delta=int(days_delta or 0),
                                   note=note[:255])
    return sub


@transaction.atomic
def freeze_subscription(subscription, user, note=''):
    sub = _sub_for_update(subscription)
    if sub.status != Subscription.STATUS_ACTIVE or sub.is_expired:
        raise WorkspaceError('لا يمكن تجميد اشتراك «%s».' % sub.state_label)
    if sub.plan.max_freeze_days and sub.freeze_days_used >= sub.plan.max_freeze_days:
        raise WorkspaceError('تم استخدام كل أيام التجميد المسموحة (%d).' % sub.plan.max_freeze_days)
    if Session.objects.filter(subscription=sub, status__in=Session.RUNNING_STATUSES).exists():
        raise WorkspaceError('الاشتراك مستخدم في جلسة مفتوحة الآن.')
    sub.status = Subscription.STATUS_FROZEN
    sub.frozen_at = timezone.localdate()
    sub.save(update_fields=['status', 'frozen_at'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_FREEZE, user=user,
                                   note=(note or '').strip()[:255])
    return sub


@transaction.atomic
def unfreeze_subscription(subscription, user):
    """Resume a frozen subscription; the days it was frozen are added back to its expiry
    (up to the plan's freeze allowance, when the plan sets one)."""
    sub = _sub_for_update(subscription)
    if sub.status != Subscription.STATUS_FROZEN:
        raise WorkspaceError('الاشتراك ليس مجمّداً.')
    days = max(0, (timezone.localdate() - (sub.frozen_at or timezone.localdate())).days)
    allowance = sub.plan.max_freeze_days
    credited = days if not allowance else max(0, min(days, allowance - sub.freeze_days_used))
    sub.status = Subscription.STATUS_ACTIVE
    sub.end_date = sub.end_date + timedelta(days=credited)
    sub.freeze_days_used += days
    sub.frozen_at = None
    sub.save(update_fields=['status', 'end_date', 'freeze_days_used', 'frozen_at'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_UNFREEZE, user=user,
                                   days_delta=credited, note='مدة التجميد %d يوم' % days)
    return sub


@transaction.atomic
def cancel_subscription(subscription, user, note=''):
    note = (note or '').strip()
    if not note:
        raise WorkspaceError('اكتب سبب الإيقاف.')
    sub = _sub_for_update(subscription)
    if sub.status == Subscription.STATUS_CANCELLED:
        raise WorkspaceError('الاشتراك موقوف بالفعل.')
    sub.status = Subscription.STATUS_CANCELLED
    sub.frozen_at = None
    sub.save(update_fields=['status', 'frozen_at'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_CANCEL, user=user,
                                   note=note[:255])
    return sub


@transaction.atomic
def reactivate_subscription(subscription, user, note=''):
    sub = _sub_for_update(subscription)
    if sub.status != Subscription.STATUS_CANCELLED:
        raise WorkspaceError('الاشتراك ليس موقوفاً.')
    sub.status = Subscription.STATUS_ACTIVE
    sub.save(update_fields=['status'])
    SubscriptionLog.objects.create(subscription=sub, action=SubscriptionLog.ACTION_REACTIVATE, user=user,
                                   note=(note or '').strip()[:255])
    return sub


@transaction.atomic
def renew_subscription(subscription, user, branch):
    """Sell the same plan again, starting the day after the current one ends (or today if it
    has already ended). The old subscription is kept as history."""
    old = subscription
    today = timezone.localdate()
    start = old.end_date + timedelta(days=1) if old.end_date >= today and old.status != Subscription.STATUS_CANCELLED else today
    new, order = sell_plan(customer=old.customer, plan=old.plan, user=user, branch=branch,
                           space=old.space, start_date=start)
    SubscriptionLog.objects.create(subscription=old, action=SubscriptionLog.ACTION_RENEW, user=user,
                                   note='تم التجديد باشتراك #%d' % new.pk)
    return new, order


# ── paying part of the bill while the visit goes on ────────────────────────────────────
def deposit_product():
    return _service_product('WS-DEPOSIT', 'دفعة من حساب الجلسة')


def paid_deposits(session):
    """(gross, net) of the money already taken for this visit."""
    gross = net = Decimal('0.00')
    for d in session.deposits.select_related('order'):
        if d.is_paid:
            gross += d.amount
            net += d.net
    return gross, net


def _drop_unpaid_deposits(session):
    """A deposit whose invoice was never paid (the cashier backed out) is thrown away."""
    for d in session.deposits.select_related('order'):
        if d.is_paid:
            continue
        order = d.order
        for item in order.items.all():
            _remove_invoice_line(item)
        d.delete()
        order.delete()


@transaction.atomic
def start_deposit(session, user, amount):
    """Prepare a small invoice for `amount` (what the customer hands over, tax included).
    It is paid like any other invoice; until then it changes nothing on the visit."""
    session = Session.objects.select_for_update().get(pk=session.pk)
    _require_status(session, Session.STATUS_ACTIVE, Session.STATUS_PAUSED)
    try:
        amount = Decimal(str(amount)).quantize(billing.CENT)
    except Exception:
        raise WorkspaceError('اكتب المبلغ المدفوع.')
    if amount <= 0:
        raise WorkspaceError('اكتب المبلغ المدفوع.')
    _drop_unpaid_deposits(session)
    order = open_invoice(session.branch, user, session.customer)
    item = _add_invoice_line(order, deposit_product(), 1, amount, note='جلسة #%d' % session.pk, user=user)
    _recompute(order)
    if order.total_amount != amount and order.total_amount > 0:
        # Tax is added on top here: price the line so that the customer pays exactly `amount`.
        net = (amount * amount / order.total_amount).quantize(billing.CENT)
        _remove_invoice_line(item)
        _add_invoice_line(order, deposit_product(), 1, net, note='جلسة #%d' % session.pk, user=user)
        _recompute(order)
    # Never take more than the visit has cost so far.
    pv = preview(session)
    time_ids = set(session.lines.values_list('order_item_id', flat=True))
    cafe = sum((i.subtotal for i in session.order.items.filter(is_void=False) if i.pk not in time_ids),
               Decimal('0.00')) if session.order else Decimal('0.00')
    already = paid_deposits(session)[1]
    if order.subtotal_amount > pv['time_total'] + cafe - already + Decimal('0.01'):
        raise WorkspaceError('المبلغ أكبر من حساب الجلسة حتى الآن.')
    return SessionDeposit.objects.create(session=session, order=order, amount=order.total_amount,
                                         net=order.subtotal_amount, user=user)

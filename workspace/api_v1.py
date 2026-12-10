"""A small JSON API so other systems (website, booking app, accounting) can read the
workspace and add bookings. Every call needs the key from Settings → «الربط مع أنظمة أخرى»:

    Authorization: Bearer <key>

GET  /workspace/api/v1/spaces/        spaces and prices
GET  /workspace/api/v1/live/          who is inside now (per space)
GET  /workspace/api/v1/bookings/?date=YYYY-MM-DD
POST /workspace/api/v1/bookings/      {"space": id, "start": iso, "end": iso, "name", "phone", "people", "title"}
GET  /workspace/api/v1/summary/?from=YYYY-MM-DD&to=YYYY-MM-DD
"""
import hmac
import json
from datetime import datetime, time, timedelta
from functools import wraps

from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from django.views.decorators.csrf import csrf_exempt

from products.models import Warehouse
from settings.policies import get_policy

from . import services
from .models import Booking, Session, Space
from .services import WorkspaceError


def _branch():
    return Warehouse.objects.filter(is_active=True, is_sales_point=True).order_by('pk').first()


def token_required(view):
    @csrf_exempt
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        key = (get_policy('api.key') or '').strip()
        if not get_policy('api.enabled') or len(key) < 16:
            return JsonResponse({'error': 'API is disabled'}, status=403)
        sent = request.headers.get('Authorization', '')
        sent = sent[7:].strip() if sent.lower().startswith('bearer ') else ''
        if not hmac.compare_digest(sent.encode(), key.encode()):
            return JsonResponse({'error': 'invalid key'}, status=401)
        try:
            return view(request, *args, **kwargs)
        except WorkspaceError as exc:
            return JsonResponse({'error': str(exc)}, status=400)
    return wrapper


def _iso(dt):
    return timezone.localtime(dt).isoformat() if dt else None


@token_required
def spaces(request):
    rows = Space.objects.filter(branch=_branch(), is_active=True)
    return JsonResponse({'spaces': [{
        'id': s.pk, 'name': s.name, 'type': s.space_type, 'capacity': s.capacity,
        'hourly_rate': float(s.hourly_rate), 'day_rate': float(s.day_rate) if s.day_rate else None,
        'bookable': s.is_bookable,
        'special_rates': [{'name': r.name, 'days': r.days_label, 'from': r.start_time.strftime('%H:%M'),
                           'to': r.end_time.strftime('%H:%M'), 'hourly_rate': float(r.hourly_rate)}
                          for r in s.rates.filter(is_active=True)],
    } for s in rows]})


@token_required
def live(request):
    running = Session.objects.filter(branch=_branch(), status__in=Session.RUNNING_STATUSES)
    by_space = {}
    for s in running.select_related('space'):
        by_space[s.space_id] = by_space.get(s.space_id, 0) + (s.party_size or 1)
    return JsonResponse({'now': _iso(timezone.now()), 'spaces': [{
        'id': sp.pk, 'name': sp.name, 'capacity': sp.capacity, 'people_inside': by_space.get(sp.pk, 0),
        'free': max(0, sp.capacity - by_space.get(sp.pk, 0)),
    } for sp in Space.objects.filter(branch=_branch(), is_active=True)]})


def _booking_row(b):
    return {'id': b.pk, 'space': b.space_id, 'space_name': b.space.name, 'start': _iso(b.start_at),
            'end': _iso(b.end_at), 'name': b.contact_name or (str(b.customer) if b.customer else ''),
            'people': b.people_count, 'status': b.status, 'confirmed': b.is_confirmed}


@token_required
def bookings(request):
    if request.method == 'POST':
        try:
            data = json.loads(request.body or b'{}')
        except ValueError:
            return JsonResponse({'error': 'invalid JSON'}, status=400)
        space = Space.objects.filter(pk=data.get('space'), branch=_branch(), is_active=True).first()
        if space is None or not space.is_bookable:
            return JsonResponse({'error': 'unknown or non-bookable space'}, status=400)
        start, end = parse_datetime(str(data.get('start') or '')), parse_datetime(str(data.get('end') or ''))
        if not start or not end or end <= start:
            return JsonResponse({'error': 'start/end must be ISO datetimes, end after start'}, status=400)
        if timezone.is_naive(start):
            start, end = timezone.make_aware(start), timezone.make_aware(end)
        if not (data.get('name') or '').strip() or not (data.get('phone') or '').strip():
            return JsonResponse({'error': 'name and phone are required'}, status=400)
        with transaction.atomic():
            b = services.create_booking(
                space=space, start_at=start, end_at=end, user=None, contact_name=data.get('name'),
                contact_phone=data.get('phone'), title=data.get('title') or 'حجز أونلاين',
                people=data.get('people') or 1, notes='من الـ API', confirmed=False)
        return JsonResponse({'booking': _booking_row(b)}, status=201)
    day = parse_date(request.GET.get('date') or '') or timezone.localdate()
    start = timezone.make_aware(datetime.combine(day, time.min))
    rows = (Booking.objects.filter(space__branch=_branch(), start_at__lt=start + timedelta(days=1),
                                   end_at__gt=start).select_related('space', 'customer').order_by('start_at'))
    return JsonResponse({'date': day.isoformat(), 'bookings': [_booking_row(b) for b in rows]})


@token_required
def summary(request):
    from .dashboard import summary as ws_summary
    today = timezone.localdate()
    d_from = parse_date(request.GET.get('from') or '') or today
    d_to = parse_date(request.GET.get('to') or '') or d_from
    s = ws_summary(_branch(), d_from.isoformat(), d_to.isoformat())
    keep = ('visits', 'hours', 'avg_stay', 'time_revenue', 'subs_sold', 'subs_revenue',
            'inside', 'seats', 'seat_percent', 'rooms', 'rooms_busy', 'waiting_pay', 'open_total',
            'subs_active')
    out = {}
    for k in keep:
        v = s.get(k)
        if hasattr(v, 'quantize'):
            v = float(v)
        if v is None or isinstance(v, (int, float, str)):
            out[k] = v
    return JsonResponse({'from': d_from.isoformat(), 'to': d_to.isoformat(), 'summary': out})

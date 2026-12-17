"""Visitors' internet on a MikroTik router (RouterOS 7 REST API, hotspot users).

Each visit gets one random code when it starts. The router lets devices in with that code,
counts what they use and cuts them off at the limit. This module keeps the two sides alike:

    sync(visit id)   the visit started, ended, was reopened or grew: make or remove its code
    refresh()        read the router once: save what everyone has used, cut off who is over
                     the limit, put back codes a router reset lost, drop codes of ended visits

Nothing here may hold up the reception. With the router off, visits open and close as usual
and the code reaches the router once it answers again (the desktop app calls refresh() every
20 seconds, the internet screen every few).

How usage is counted: the router keeps a total per code for finished connections, plus a live
count per connected device. A power cut loses the live part, so the visit keeps its own total
(`wifi_used`) and how much of it the router has forgotten (`wifi_base`): used = base + router.
The router's limit is lowered by the same amount, so it stays right while this computer is off.
"""
import logging
import platform
import re
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone

from settings.policies import get_policy

log = logging.getLogger(__name__)

GB = 1000 ** 3
TIMEOUT = (2, 6)            # seconds to connect, to answer: the router is on the same cable
CODE_LENGTH = 9
MOST_DEVICES = 5            # per person, that the reception can choose
SAVE_EVERY = 15             # seconds between saving usage that only crept up
ANY_DEVICE = '00:00:00:00:00:00'
PROFILE_FIELDS = ('rate-limit', 'idle-timeout', 'keepalive-timeout', 'add-mac-cookie', 'mac-cookie-timeout',
                  'status-autorefresh', 'parent-queue')

_lock = threading.RLock()   # one conversation with the router at a time
_reading = None             # the last refresh(): what the screens show
_samples = {}               # (code, mac) -> (clock, up bytes, down bytes, up speed, down speed)
_signed_out = {}            # code -> devices to let back in by themselves when that is right
_known = {}                 # code -> devices connected at the last good reading
_uptime = 0                 # seconds the router had been on at that reading
_profiles = (0.0, frozenset())
_saved_at = 0.0


def enabled():
    return bool(get_policy('wifi.enabled')) and bool((get_policy('wifi.router_url') or '').strip())


# ── talking to the router ───────────────────────────────────────────────────────────────
def _call(method, path, payload=None):
    import requests
    base = (get_policy('wifi.router_url') or '').strip().rstrip('/')
    auth = ((get_policy('wifi.router_user') or '').strip(), get_policy('wifi.router_password') or '')
    r = requests.request(method, base + '/rest' + path, json=payload, auth=auth,
                         timeout=TIMEOUT, verify=False)
    r.raise_for_status()
    return r.json() if r.content else None


def _delete(path):
    """Delete something that may already be gone."""
    try:
        _call('DELETE', path)
    except Exception as exc:
        if getattr(getattr(exc, 'response', None), 'status_code', None) != 404:
            raise


def _why(exc):
    """What went wrong with the router, in words the reception can act on."""
    import requests
    status = getattr(getattr(exc, 'response', None), 'status_code', None)
    if status == 401:
        return 'اسم مستخدم الراوتر أو كلمة المرور غير صحيحة.'
    if status == 404 or isinstance(exc, ValueError):
        return 'هذا العنوان يرد، لكنه ليس راوتر MikroTik بالإصدار 7.'
    if isinstance(exc, (requests.ConnectionError, requests.Timeout, OSError)) and status is None:
        return 'الراوتر لا يرد. تأكد أنه يعمل وأن كابل هذا الكمبيوتر موصول به، ثم راجع عنوانه في «ثوابت النظام».'
    detail = ''
    try:
        detail = exc.response.json().get('detail', '')
    except Exception:
        pass
    return 'الراوتر رفض الطلب: %s' % (detail or exc)


def _total(row):
    return int(row.get('bytes-in') or 0) + int(row.get('bytes-out') or 0)


# ── what a visit's code should look like ────────────────────────────────────────────────
def allowance(people):
    """Bytes a visit of that many people may use together (0 = no limit)."""
    try:
        gb = Decimal(str(get_policy('wifi.gb_per_person') or 0))
    except InvalidOperation:
        gb = Decimal(0)
    return int(gb * GB) * max(1, people or 1)


def is_full(session):
    return bool(session.wifi_limit) and session.wifi_used >= session.wifi_limit


def _new_code():
    from .models import Session
    while True:
        code = ''.join(secrets.choice('23456789') for _ in range(CODE_LENGTH))
        if not Session.objects.filter(wifi_user=code, status__in=Session.OPEN_STATUSES).exists():
            return code


def _comment(session):
    # With this computer's name: a second copy of the program (say, a test laptop) pointed at
    # the same router must not clear away codes that aren't its own.
    return 'workspace visit #%s @%s' % (session.pk, platform.node())


def default_devices():
    """Devices per person when the reception doesn't choose."""
    try:
        return min(MOST_DEVICES, max(1, int(get_policy('wifi.devices_per_person') or 1)))
    except (TypeError, ValueError):
        return 1


def clean_devices(value):
    """The number the reception chose, or the usual one."""
    try:
        return min(MOST_DEVICES, max(1, int(value)))
    except (TypeError, ValueError):
        return default_devices()


def devices_allowed(session):
    """Devices that may be online together with this visit's code."""
    return max(1, session.wifi_devices) * max(1, session.party_size)


def _profile(devices):
    """The router profile that allows this many devices. The router file makes one for two
    devices («digispace») and for even numbers («digispace-4» = 4 people, 8 devices); any
    other number is made here from the plain one the first time it is needed."""
    global _profiles
    base = (get_policy('wifi.profile') or '').strip()
    if not base or devices == 2:
        return base
    at, names = _profiles
    if not names or time.monotonic() - at > 600:
        names = frozenset(p.get('name') for p in _call('GET', '/ip/hotspot/user/profile') or [])
    group, exact = '%s-%d' % (base, devices // 2), '%s-x%d' % (base, devices)
    if devices % 2 == 0 and group in names:
        name = group
    else:
        name = exact
        if exact not in names:
            plain = next(iter(_call('GET', '/ip/hotspot/user/profile?name=' + base) or []), None)
            if plain is None:
                return base
            copy = {k: plain[k] for k in PROFILE_FIELDS if plain.get(k)}
            try:
                _call('PUT', '/ip/hotspot/user/profile', {**copy, 'name': exact, 'shared-users': str(devices)})
            except Exception as exc:        # better a code for two devices than no code
                log.warning('wifi: no profile for %d devices: %s', devices, _why(exc))
                return base
            names |= {exact}
    _profiles = (time.monotonic(), names)
    return name


def _lock_to_device(session, user, devices):
    """A code for one device belongs to the first one that uses it; with more, to nobody."""
    owner = user.get('mac-address') or ANY_DEVICE
    if devices_allowed(session) > 1:
        want = ANY_DEVICE
    elif owner == ANY_DEVICE and devices:
        want = devices[0]['mac-address']
    else:
        return {}
    return {'mac-address': want} if want != owner else {}


def _router_limit(session):
    """The limit to set on the router, whose own count misses `wifi_base`. Never 0 for a
    limited visit: the router reads 0 as «no limit»."""
    return max(1, session.wifi_limit - session.wifi_base) if session.wifi_limit else 0


def _sign_in(session, devices):
    """Let devices straight back in, without typing the code again."""
    for d in devices:
        try:
            _call('POST', '/ip/hotspot/active/login', {
                'user': session.wifi_user, 'password': session.wifi_password,
                'ip': d['address'], 'mac-address': d['mac-address']})
        except Exception as exc:      # it left the Wi-Fi meanwhile; the code still works by hand
            log.info('wifi: %s was not signed in again: %s', d.get('mac-address'), exc)


def _remember(code, devices):
    """Keep a code's devices, so that they can be let back in by themselves. The last good
    reading counts too: the router cuts a device off at the limit before we get to see it."""
    every = _signed_out.pop(code, []) + _known.get(code, []) + devices
    if every:
        _signed_out[code] = list({d['mac-address']: d for d in every}.values())
    while len(_signed_out) > 200:
        _signed_out.pop(next(iter(_signed_out)))


def _settle(session, user, devices):
    """Make the router's user for a running visit what it should be, and count its usage."""
    code, allowed = session.wifi_user, devices_allowed(session)
    hours = int(get_policy('wifi.code_hours') or 0)
    if user is None:
        session.wifi_base = session.wifi_used      # a new user starts counting from zero
        payload = {'name': code, 'password': session.wifi_password, 'comment': _comment(session),
                   'limit-bytes-total': str(_router_limit(session))}
        profile = _profile(allowed)
        if profile:
            payload['profile'] = profile
        if hours > 0:   # the router adds up every device's time, so allow for all of them
            payload['limit-uptime'] = '%dh' % (hours * allowed)
        _call('PUT', '/ip/hotspot/user', payload)
        _sign_in(session, _signed_out.pop(code, []))
        return
    seen = _total(user) + sum(_total(d) for d in devices)
    session.wifi_used = max(session.wifi_used, session.wifi_base + seen)
    session.wifi_base = session.wifi_used - seen
    old, limit, profile = int(user.get('limit-bytes-total') or 0), _router_limit(session), _profile(allowed)
    change = {}
    owner = _lock_to_device(session, user, devices)
    if owner:
        try:
            _call('PATCH', '/ip/hotspot/user/' + user['.id'], owner)
        except Exception as exc:
            log.warning('wifi: visit %s was not locked to its device: %s', session.pk, _why(exc))
    if limit != old:
        change['limit-bytes-total'] = str(limit)
    if profile and user.get('profile') != profile:
        change['profile'] = profile
        if hours > 0:
            change['limit-uptime'] = '%dh' % (hours * allowed)
    if change:
        _call('PATCH', '/ip/hotspot/user/' + user['.id'], change)
    for d in devices[allowed:]:             # the reception allowed fewer than are connected
        _delete('/ip/hotspot/active/' + d['.id'])
    del devices[allowed:]
    if is_full(session):
        for d in devices:
            _delete('/ip/hotspot/active/' + d['.id'])
        _remember(code, devices)
    elif old and (limit > old or not limit):
        # A connected device keeps the limit it signed in with: sign it in again for the new one.
        for d in devices:
            _delete('/ip/hotspot/active/' + d['.id'])
        _remember(code, devices)
        _sign_in(session, _signed_out.pop(code, []))


def _drop(user, devices):
    """Remove a code from the router with everything it has open."""
    code = user.get('name')
    _delete('/ip/hotspot/user/' + user['.id'])
    for d in devices:
        _delete('/ip/hotspot/active/' + d['.id'])
    for row in _call('GET', '/ip/hotspot/cookie?user=' + code) or []:
        _delete('/ip/hotspot/cookie/' + row['.id'])


def _save(sessions):
    from .models import Session
    with transaction.atomic():
        for s in sessions:
            Session.objects.filter(pk=s.pk).update(wifi_used=s.wifi_used, wifi_base=s.wifi_base)


# ── one visit ───────────────────────────────────────────────────────────────────────────
def create_for(session):
    """Give a running visit its code and put it on the router (or bring it up to date).
    Returns True when the router has it; if it is off, the code is kept and goes there later."""
    if not enabled():
        return False
    with _lock:
        if not session.wifi_user:
            session.wifi_user = session.wifi_password = _new_code()
            session.wifi_limit = allowance(session.party_size)
            session.save(update_fields=['wifi_user', 'wifi_password', 'wifi_limit'])
        try:
            users = _call('GET', '/ip/hotspot/user?name=' + session.wifi_user) or []
            devices = _call('GET', '/ip/hotspot/active?user=' + session.wifi_user) or [] if users else []
            _settle(session, users[0] if users else None, devices)
        except Exception as exc:          # router off / wrong settings: never block the visit
            log.warning('wifi: code of visit %s is not on the router yet: %s', session.pk, exc)
            return False
        _save([session])
    return True


def remove_for(session):
    """The visit ended: note what it used and take its code off the router."""
    if not session.wifi_user or not enabled():
        return False
    with _lock:
        try:
            users = _call('GET', '/ip/hotspot/user?name=' + session.wifi_user) or []
            devices = _call('GET', '/ip/hotspot/active?user=' + session.wifi_user) or []
            for user in users:
                _count_last(session, user, devices)
                _drop(user, devices)
            _remember(session.wifi_user, devices)      # in case the visit is reopened
        except Exception as exc:          # refresh() clears it away once the router answers
            log.warning('wifi: could not remove code of visit %s: %s', session.pk, exc)
            return False
    return True


def _count_last(session, user, devices):
    session.wifi_used = max(session.wifi_used, session.wifi_base + _total(user) + sum(_total(d) for d in devices))
    session.wifi_base = session.wifi_used
    _save([session])


def sync(session_id):
    """Make the router agree with a visit as it is now."""
    from .models import Session
    session = Session.objects.filter(pk=session_id).first()
    if session is None or not enabled():
        return False
    return create_for(session) if session.is_running else remove_for(session)


def add_allowance(session, gb):
    """Give a running visit more internet. Devices already connected (or cut off at the
    limit) carry on by themselves."""
    from django.db.models import F
    from .models import Session
    Session.objects.filter(pk=session.pk, wifi_limit__gt=0).update(wifi_limit=F('wifi_limit') + int(Decimal(str(gb)) * GB))
    return sync(session.pk)


def set_devices(session, per_person):
    """Change how many devices each person of a running visit may use."""
    from .models import Session
    Session.objects.filter(pk=session.pk).update(wifi_devices=per_person)
    return sync(session.pk)


# ── everyone at once ────────────────────────────────────────────────────────────────────
def _note_restart():
    """After a power cut the router forgets who was signed in. Remember them, so that nobody
    has to type a code again once their phone is back on the Wi-Fi."""
    global _uptime
    text = (_call('GET', '/system/resource') or {}).get('uptime') or ''
    now = sum(int(n) * {'w': 604800, 'd': 86400, 'h': 3600, 'm': 60, 's': 1}[unit]
              for n, unit in re.findall(r'(\d+)([wdhms])', text))
    if now < _uptime:
        log.info('wifi: the router restarted')
        for code, devices in _known.items():
            _signed_out.setdefault(code, devices)
    _uptime = now


def _let_back_in(session, hosts):
    """Sign in the devices waiting for it that are on the Wi-Fi now; the rest keep waiting."""
    waiting = _signed_out.pop(session.wifi_user, [])
    here = [dict(d, address=hosts[d['mac-address']]) for d in waiting if d['mac-address'] in hosts]
    away = [d for d in waiting if d['mac-address'] not in hosts]
    if away:
        _signed_out[session.wifi_user] = away
    _sign_in(session, here)


def _speeds(code, device):
    """(up, down) of one device in bits a second, since the last reading."""
    key, now = (code, device.get('mac-address')), time.monotonic()
    up, down = int(device.get('bytes-in') or 0), int(device.get('bytes-out') or 0)
    old = _samples.get(key)
    speed = (0, 0)
    if old:
        passed = now - old[0]
        if passed < 2:
            return old[3], old[4]
        if up >= old[1] and down >= old[2]:
            speed = (int((up - old[1]) * 8 / passed), int((down - old[2]) * 8 / passed))
    _samples[key] = (now, up, down) + speed
    return speed


def refresh(max_age=0):
    """Read the router once and put both sides in step. Returns what the screens show:
    {'ok', 'error', 'at', 'router', 'codes': {code: {'up', 'down', 'devices': [...]}}}.
    A reading younger than `max_age` seconds is used again."""
    global _reading, _saved_at
    from .models import Session
    if not enabled():
        _reading = None
        return {'ok': False, 'off': True, 'error': '', 'at': None, 'router': '', 'codes': {}}
    with _lock:
        if _reading and time.monotonic() - _reading['clock'] < max_age:
            return _reading
        reading = {'ok': True, 'error': '', 'at': timezone.now(), 'clock': time.monotonic(),
                   'router': (_reading or {}).get('router', ''), 'codes': {}}
        try:
            # The router first, the visits second: a visit is saved before its code is made,
            # so a code on the router always finds its visit here.
            users = {u.get('name'): u for u in _call('GET', '/ip/hotspot/user') or []}
            active = {}
            for d in _call('GET', '/ip/hotspot/active') or []:
                active.setdefault(d.get('user'), []).append(d)
            names = {l.get('mac-address'): l.get('host-name') or '' for l in _call('GET', '/ip/dhcp-server/lease') or []}
            _note_restart()
            hosts = {}
            if _signed_out:
                hosts = {h.get('mac-address'): h.get('address') for h in _call('GET', '/ip/hotspot/host') or []
                         if h.get('authorized') != 'true'}
            if not reading['router']:
                reading['router'] = (_call('GET', '/system/identity') or {}).get('name', '')

            visits = list(Session.objects.filter(status__in=Session.RUNNING_STATUSES))
            before = {s.pk: (s.wifi_used, s.wifi_base) for s in visits}
            urgent = False
            for s in visits:
                if not s.wifi_user:          # opened before this was switched on
                    create_for(s)
                    continue
                devices = active.get(s.wifi_user, [])
                _settle(s, users.get(s.wifi_user), devices)
                if hosts and s.wifi_user in _signed_out and not is_full(s):
                    _let_back_in(s, hosts)
                urgent = urgent or is_full(s) or s.wifi_base != before[s.pk][1]
                rows = []
                for d in devices if not is_full(s) else []:
                    up, down = _speeds(s.wifi_user, d)
                    rows.append({'name': names.get(d.get('mac-address')) or '', 'mac': d.get('mac-address', ''),
                                 'ip': d.get('address', ''), 'up': up, 'down': down})
                reading['codes'][s.wifi_user] = {
                    'devices': rows, 'up': sum(r['up'] for r in rows), 'down': sum(r['down'] for r in rows)}

            running = {s.wifi_user for s in visits}
            for code, user in users.items():       # the router was off when these visits ended
                mine = re.match(r'workspace visit #(\d+) @(.*)$', user.get('comment') or '')
                if mine and mine[2] == platform.node() and code not in running:
                    ended = Session.objects.filter(pk=int(mine[1]), wifi_user=code).first()
                    if ended is not None:
                        _count_last(ended, user, active.get(code, []))
                    _drop(user, active.get(code, []))

            changed = [s for s in visits if (s.wifi_used, s.wifi_base) != before[s.pk]]
            if changed and (urgent or time.monotonic() - _saved_at > SAVE_EVERY):
                _save(changed)
                _saved_at = time.monotonic()
            _known.clear()
            _known.update(active)
            live = {(code, d.get('mac-address')) for code, rows in active.items() for d in rows}
            for key in [k for k in _samples if k not in live]:
                del _samples[key]
            for s in visits:
                if s.wifi_user in reading['codes']:
                    reading['codes'][s.wifi_user].update(used=s.wifi_used, limit=s.wifi_limit, full=is_full(s))
        except Exception as exc:
            if not _reading or _reading['ok']:
                log.warning('wifi: the router did not answer: %s', exc)
            reading.update(ok=False, error=_why(exc), codes={})
        _reading = reading
        return reading


def last_seen(session):
    """What the reception rows show beside a visitor, without asking the router: the last
    reading if it is fresh, otherwise what was saved."""
    live = (_reading or {}).get('codes', {}).get(session.wifi_user) if session.wifi_user else None
    fresh = bool(live) and 'used' in live and time.monotonic() - _reading['clock'] < 60
    used = max(session.wifi_used, live['used']) if fresh else session.wifi_used
    return {'used': used, 'limit': session.wifi_limit, 'devices': len(live['devices']) if fresh else None,
            'full': bool(session.wifi_limit) and used >= session.wifi_limit}


def test_connection():
    """(ok, message) for a «is it connected?» check."""
    try:
        info = _call('GET', '/system/identity')
        return True, 'متصل بالراوتر: %s' % (info or {}).get('name', '')
    except Exception as exc:
        return False, _why(exc)

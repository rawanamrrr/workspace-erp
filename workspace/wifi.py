"""Wi-Fi codes on a MikroTik router (RouterOS 7 REST API, /rest/ip/hotspot/user).

At check-in a hotspot user (code + password) is made for the visitor; at checkout it is
removed. Everything here is best-effort: if the router is off or misconfigured the visit
still opens and closes normally, and the reception just doesn't see a Wi-Fi code.
"""
import logging
import secrets

from settings.policies import get_policy

log = logging.getLogger(__name__)
TIMEOUT = 4


def enabled():
    return bool(get_policy('wifi.enabled')) and bool((get_policy('wifi.router_url') or '').strip())


def _call(method, path, payload=None):
    import requests
    base = (get_policy('wifi.router_url') or '').strip().rstrip('/')
    auth = ((get_policy('wifi.router_user') or '').strip(), get_policy('wifi.router_password') or '')
    r = requests.request(method, base + '/rest' + path, json=payload, auth=auth,
                         timeout=TIMEOUT, verify=False)
    r.raise_for_status()
    return r.json() if r.content else None


def _new_code():
    return ''.join(secrets.choice('23456789') for _ in range(6))


def create_for(session):
    """Make a hotspot user for this visit and store it on the session. Returns True on success."""
    if not enabled() or session.wifi_user:
        return False
    code, password = _new_code(), _new_code()
    hours = int(get_policy('wifi.code_hours') or 0)
    payload = {'name': code, 'password': password,
               'comment': 'workspace visit #%s' % session.pk}
    profile = (get_policy('wifi.profile') or '').strip()
    if profile:
        payload['profile'] = profile
    if hours > 0:
        payload['limit-uptime'] = '%dh' % hours
    try:
        _call('PUT', '/ip/hotspot/user', payload)
    except Exception as exc:          # router off / wrong settings: never block the visit
        log.warning('wifi: could not create code for session %s: %s', session.pk, exc)
        return False
    session.wifi_user, session.wifi_password = code, password
    session.save(update_fields=['wifi_user', 'wifi_password'])
    return True


def remove_for(session):
    """Delete the visit's hotspot user (and kick it off) at checkout."""
    if not session.wifi_user or not enabled():
        return False
    try:
        for kind in ('/ip/hotspot/active', '/ip/hotspot/user'):
            key = 'user' if kind.endswith('active') else 'name'
            for row in _call('GET', '%s?%s=%s' % (kind, key, session.wifi_user)) or []:
                _call('DELETE', '%s/%s' % (kind, row['.id']))
    except Exception as exc:
        log.warning('wifi: could not remove code for session %s: %s', session.pk, exc)
        return False
    return True


def test_connection():
    """(ok, message) for the settings page's «اختبار الاتصال»."""
    try:
        info = _call('GET', '/system/identity')
        return True, 'متصل بالراوتر: %s' % (info or {}).get('name', '')
    except Exception as exc:
        return False, 'تعذر الاتصال بالراوتر: %s' % exc

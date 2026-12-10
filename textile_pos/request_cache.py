"""A tiny per-request memo for "the one settings row" lookups.

The policy row used to be read from the database every time any code asked for a single
policy — 351 times while drawing the dashboard — and the licence row three times on every
page. Those rows cannot change in the middle of a request (and when the request itself
saves one, the post_save hook below drops the memo), so they are read once per request.

Nothing is remembered between requests or between processes, and outside a request
(management commands, the shell, websocket consumers, tests calling services directly)
nothing is cached at all: `cached()` just calls the loader. That keeps it impossible for
one user/worker to see another's stale value.
"""
from contextvars import ContextVar

_store = ContextVar('request_cache_store', default=None)

POLICY = 'settings.policy_values'
LICENSE = 'licensing.system_license'


def cached(key, loader):
    store = _store.get()
    if store is None:
        return loader()
    if key not in store:
        store[key] = loader()
    return store[key]


def invalidate(key=None):
    store = _store.get()
    if store is None:
        return
    if key is None:
        store.clear()
    else:
        store.pop(key, None)


class RequestCacheMiddleware:
    """Opens an empty memo for the request and throws it away afterwards."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        _store.set({})
        try:
            return self.get_response(request)
        finally:
            _store.set(None)


def connect_invalidation():
    """Drop the memo whenever one of the cached rows is written (called from AppConfig.ready)."""
    from django.db.models.signals import post_delete, post_save

    from licensing.models import SystemLicense
    from settings.models import SystemPolicy

    def _drop_policy(**kwargs):
        invalidate(POLICY)

    def _drop_license(**kwargs):
        invalidate(LICENSE)

    for signal in (post_save, post_delete):
        signal.connect(_drop_policy, sender=SystemPolicy, weak=False,
                       dispatch_uid='request_cache_policy_%s' % id(signal))
        signal.connect(_drop_license, sender=SystemLicense, weak=False,
                       dispatch_uid='request_cache_license_%s' % id(signal))

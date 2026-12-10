"""«هل يفتح هذا المستخدم هذه الصفحة؟» — answered from the rule written on the page itself.

accounts.permissions' decorators leave the exact test they apply on the view
(`access_checks`), so the assistant never keeps a second copy of who may do what: change the
permission on a view and the assistant follows. Only views that test the user inside their
own body (no decorator to read) are listed here.
"""
import re
from functools import lru_cache

from django.urls import URLPattern, URLResolver, get_resolver

from accounts.permissions import cashier_can_close_shift, cashier_can_open_shift, has_permission


def is_owner(user):
    return bool(user.is_superuser or getattr(getattr(user, 'profile', None), 'is_master', False))


def _super(user):
    return bool(user.is_superuser)


# Checked in addition to whatever the view's decorators say.
IN_BODY = {
    'dashboard': lambda u: has_permission(u, 'dashboard', 'view'),
    'financial:start_shift': cashier_can_open_shift,
    'financial:start_shift_ajax': cashier_can_open_shift,
    'financial:close_shift': cashier_can_close_shift,
    'policies_view': is_owner,
    'download_database': is_owner,
    'import_database': is_owner,
    'error_history': _super,
    'restart_gunicorn': _super,
    'broadcast_notification': _super,
    'license_activation': is_owner,
    'onboarding': is_owner,
    'assistant:questions': is_owner,
    # any signed-in user may look one invoice up; the assistant only sends those who can list them
    'order_invoice': lambda u: can_open(u, 'order_list') or has_permission(u, 'pos', 'view'),
}

# Changing the general settings is the owner's alone even though others may look at them.
RIGHTS = {
    'owner': is_owner,
    'settings_edit': is_owner,
}


@lru_cache(maxsize=1)
def _views():
    """{'workspace:bookings': (view function, 'workspace/bookings/')} for every named URL."""
    out = {}

    def walk(patterns, prefix, route):
        for p in patterns:
            here = route + str(p.pattern)
            if isinstance(p, URLResolver):
                walk(p.url_patterns, prefix + (p.namespace + ':' if p.namespace else ''), here)
            elif isinstance(p, URLPattern) and p.name:
                out.setdefault(prefix + p.name, (p.callback, here))
    walk(get_resolver().url_patterns, '', '')
    return out


def exists(name):
    return name in _views()


def route_regex(name):
    """A pattern for the addresses of a page: «crm/<int:pk>/» -> ^/crm/\\d+/$"""
    parts = re.split(r'(<[^>]+>)', _views()[name][1])
    return '^/' + ''.join(
        (r'\d+' if x.startswith('<int:') else '[^/]+') if x.startswith('<') else re.escape(x) for x in parts) + '$'


def can_open(user, name):
    """Would the view called `name` let this user in?"""
    view = _views()[name][0]        # a wrong name is a mistake in the content: let it show
    if not getattr(user, 'is_authenticated', False):
        return False
    extra = IN_BODY.get(name)
    if extra is not None and not extra(user):
        return False
    return all(check(user) for check in getattr(view, 'access_checks', ()))


def allowed(user, rule):
    """One requirement: a URL name, 'module.action', or a key of RIGHTS."""
    if rule in RIGHTS:
        return RIGHTS[rule](user)
    if '.' in rule:
        module, action = rule.split('.', 1)
        return has_permission(user, module, action)
    return can_open(user, rule)


def allowed_all(user, rules):
    return all(allowed(user, r) for r in rules)

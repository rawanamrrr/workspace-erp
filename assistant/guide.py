"""The written guide («دليل المستخدم»), made from the same entries the assistant answers with.

One source for both: a screen that changes is corrected in one place, and each person reads
only about what their permissions let them do.
"""
from . import catalog

# Section -> the first entry of each run that belongs to it (entries keep the order they are
# written in, so a new lesson lands in the section of the one above it).
SECTIONS = [
    ('reception', 'الاستقبال: الزيارات والحجوزات', 'fa-door-open', ('checkin', 'how-time')),
    ('shift', 'الوردية والدرج', 'fa-clock', ('open-shift', 'shift-meaning', 'why-shortage')),
    ('subscriptions', 'الاشتراكات', 'fa-id-card', ('sell-sub', 'plan-types')),
    ('pos', 'الكاشير', 'fa-cash-register', ('sell',)),
    ('sales', 'الفواتير والمرتجعات', 'fa-file-invoice', ('reprint', 'refund-void')),
    ('customers', 'العملاء', 'fa-users', ('add-customer', 'pay-credit')),
    ('finance', 'الحسابات والمصروفات', 'fa-coins', ('expense', 'withdraw-expense', 'vat-how', 'sub-revenue')),
    ('staff', 'الموظفون والرواتب', 'fa-user-tie', ('add-salary',)),
    ('stock', 'المنيو والمخزون والمشتريات', 'fa-boxes-stacked', ('add-product', 'stock-in')),
    ('spaces', 'تجهيز الأماكن والباقات والأسعار', 'fa-building', ('add-plan',)),
    ('users', 'المستخدمون والصلاحيات', 'fa-user-shield', ('add-user',)),
    ('settings', 'الإعدادات', 'fa-gear', ('shop-info',)),
    ('general', 'حسابك واستخدام النظام', 'fa-circle-info', ('change-password', 'who-sees')),
    ('problems', 'حل المشكلات والرسائل', 'fa-screwdriver-wrench', ('fix-no-shift',)),
]


def _blocks(text):
    """[('p', 'line') | ('ul', [lines])] — the same marks the chat understands."""
    out = []
    for line in filter(None, (x.strip() for x in text.splitlines())):
        if not line.startswith('- '):
            out.append(('p', line))
        elif out and out[-1][0] == 'ul':
            out[-1][1].append(line[2:])
        else:
            out.append(('ul', [line[2:]]))
    return out


def section_of():
    """{entry key: section id} for every lesson, fact and problem."""
    starts = {key: name for name, _t, _i, keys in SECTIONS for key in keys}
    out, here = {}, None
    for key, e in catalog.entries().items():
        if e.kind not in ('lesson', 'fact', 'fix'):
            continue
        here = starts.get(key, here)
        out[key] = here
    return out


def build(user):
    places = section_of()
    rows = {name: [] for name, *_ in SECTIONS}
    for key, name in places.items():
        e = catalog.entries()[key]
        if catalog.can_see(user, e):
            steps = [{'note': s['note'], 'warn': s['warn']} for s in catalog.steps_for(user, e)]
            rows[name].append({'key': key, 'title': e.title, 'steps': steps, 'blocks': _blocks(e.text)})
    return [{'id': name, 'title': title, 'icon': icon, 'rows': rows[name]}
            for name, title, icon, _k in SECTIONS if rows[name]]

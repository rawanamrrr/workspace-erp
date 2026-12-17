"""
User-customizable shortcuts (favorites) registry.

Each entry: key (url name), label, icon, section, (module, action) or None, master_only flag.
"""
from django.urls import reverse, NoReverseMatch

# key, label, icon (Font Awesome), section, (module, action) or None, master_only
AVAILABLE_SHORTCUTS = [
    # ── الرئيسية ──
    # Not None: the dashboard is gated on dashboard.view like any other page. Leaving it
    # unconditional made it look available to everyone, and since it is the first entry
    # here it became the landing page for every role without one of its own — so a
    # stock-keeper, an accountant or a CRM user logging in was sent straight to a page
    # they are not allowed to open, and met "ممنوع" instead of their own screen.
    ('dashboard',                    'الرئيسية',           'fa-gauge-high',            'الرئيسية',            ('dashboard', 'view'),   False),
    ('pos_view',                     'الكاشير',         'fa-cash-register',         'الرئيسية',            ('pos', 'view'),          False),

    # ── مساحة العمل ──
    ('workspace:board',              'لوحة المساحات',      'fa-building-user',         'مساحة العمل',         ('workspace', 'view'),    False),
    ('workspace:bookings',           'الاستقبال', 'fa-bell-concierge',         'مساحة العمل',         ('workspace', 'checkin'), False),
    ('workspace:subscriptions',      'اشتراكات العملاء',   'fa-id-card',               'مساحة العمل',         ('workspace', 'sell'),    False),
    ('workspace:history',            'سجل الزيارات',       'fa-clock-rotate-left',     'مساحة العمل',         ('workspace', 'view'),    False),
    ('workspace:internet',           'إنترنت الزوار',      'fa-wifi',                  'مساحة العمل',         ('workspace', 'view'),    False),
    ('workspace:reports',            'تقرير الزيارات', 'fa-chart-column',          'مساحة العمل',         ('workspace', 'reports'), False),

    ('workspace:plans', 'الخطط والأسعار', 'fa-tags', 'مساحة العمل', ('workspace', 'setup'), False),
    ('workspace:spaces', 'إعداد المساحات', 'fa-table-cells', 'مساحة العمل', ('workspace', 'setup'), False),
    # ── المبيعات ──
    ('order_list',                  'سجل الفواتير',       'fa-file-invoice',          'المبيعات',            ('pos', 'view'),          False),
    ('sold_items_list',              'مبيعات الأصناف',     'fa-list-check',            'المبيعات',            ('sales', 'view'),        False),
    ('refund_view',                  'مرتجع جديد',         'fa-rotate-left',           'المبيعات',            ('sales', 'refund'),      False),
    ('returns_register',             'سجل المرتجعات',      'fa-clock-rotate-left',     'المبيعات',            ('sales', 'refund'),      False),
    # Was gated on ('financial', 'view') — a stale mismatch against the page's real gate
    # (require_granular_action('sales', 'expenses', 'financial', 'view')). _can() below
    # only calls plain has_permission, not the fallback-aware has_granular_action, so a
    # role granted ONLY "المصروفات" (sales:expenses) with no financial:view satisfied
    # neither this shortcut NOR — since get_best_landing_url falls back to
    # available_for() when nothing else matches — could even land anywhere after login,
    # landing on "لا توجد صلاحيات" instead of سجل المصروفات.
    ('expense_list',                 'المصروفات',          'fa-receipt',               'المبيعات',            ('sales', 'expenses'),    False),
    ('financial:salary_list',        'رواتب الموظفين',     'fa-money-bill-wave',       'المبيعات',            ('financial', 'view'),    False),
    ('financial:deal_list',          'العروض والخصومات',   'fa-tags',                  'المبيعات',            ('financial', 'view'),    False),

    ('voided_register', 'الفواتير الملغاة', 'fa-ban', 'المبيعات', ('financial', 'view'), False),
    ('sold_items_report', 'تقرير مبيعات الأصناف', 'fa-chart-bar', 'المبيعات', ('products', 'view'), False),
    ('restaurant:category_sales_report', 'مبيعات كل قسم', 'fa-layer-group', 'المبيعات', ('financial', 'view'), False),
    ('restaurant:product_sales_report', 'أفضل الأصناف مبيعاً', 'fa-ranking-star', 'المبيعات', ('financial', 'view'), False),
    ('approvals_log', 'سجل الاعتمادات', 'fa-user-check', 'المبيعات', ('sales', 'manage'), False),
    # ── مخزون الكافيه والمشتريات ──
    ('product_list',                 'قائمة الأصناف',      'fa-barcode',               'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('transaction_list',             'حركة المخزون',       'fa-right-left',            'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('low_stock_report',             'النواقص',            'fa-triangle-exclamation',  'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('inventory_insights',           'تحليل الطلب',        'fa-lightbulb',             'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('stock_valuation',              'تقييم المخزون',      'fa-coins',                 'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('stocktake_list',               'الجرد',              'fa-clipboard-check',       'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('supplier_list',                'قائمة الموردين',     'fa-truck',                 'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('purchase_invoice_create',      'فاتورة شراء جديدة',  'fa-file-invoice-dollar',   'مخزون الكافيه والمشتريات', ('products', 'view'),     False),
    ('purchase_order_list',          'أوامر الشراء (PO)',  'fa-cart-flatbed',          'مخزون الكافيه والمشتريات', ('products', 'view'),     False),

    ('product_create', 'إضافة صنف', 'fa-plus', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('raw_material_list', 'المواد الخام (خامات)', 'fa-wheat-awn', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('restaurant:raw_material_usage_report', 'استهلاك المواد الخام', 'fa-blender', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('transaction_create', 'إضافة حركة مخزون', 'fa-plus', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('stock_alerts', 'تنبيهات النواقص', 'fa-bell', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('expiry_report', 'تقرير الصلاحية', 'fa-calendar-xmark', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('supplier_create', 'إضافة مورد', 'fa-user-plus', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('supplier_price_comparison', 'مقارنة أسعار الموردين', 'fa-scale-balanced', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('purchase_invoice_list', 'سجل فواتير الشراء', 'fa-file-lines', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('purchase_return_create', 'مرتجع شراء', 'fa-rotate-left', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('purchase_order_create', 'إضافة أمر شراء', 'fa-cart-plus', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('ap_aging', 'أعمار ديون الموردين', 'fa-hourglass-half', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('costing_view', 'أداة التكليف', 'fa-calculator', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('category_list', 'الفئات (الكاتيجوري)', 'fa-folder', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('kind_list', 'الأنواع', 'fa-shapes', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('size_list', 'الأحجام', 'fa-up-right-and-down-left-from-center', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('unit_list', 'وحدات القياس', 'fa-ruler', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('restaurant:modifier_group_list', 'الإضافات والاختيارات', 'fa-list-ul', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('restaurant:menu_recipe_list', 'الوصفة', 'fa-book-open', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),
    ('restaurant:subrecipe_list', 'الوصفة الفرعية', 'fa-book', 'مخزون الكافيه والمشتريات', ('products', 'view'), False),

    # ── العملاء ──
    ('customer_list',                'قائمة العملاء','fa-users-viewfinder',      'العملاء',             ('crm', 'view'),          False),
    ('ar_aging',                     'أعمار ديون العملاء',       'fa-hourglass-half',        'العملاء',             ('crm', 'view'),          False),

    # ── التقارير المالية ──
    ('financial:dashboard',          'لوحة الخزنة',   'fa-vault',                 'التقارير المالية',    ('financial', 'view'),    False),
    ('financial:daily_summary',      'ملخص اليوم',         'fa-calendar-day',          'التقارير المالية',    ('financial', 'view'),    False),
    ('financial:profitability',      'الربحية',            'fa-sack-dollar',           'التقارير المالية',    ('financial', 'view'),    False),
    ('financial:financial_position', 'المركز المالي',      'fa-scale-unbalanced',      'التقارير المالية',    ('financial', 'view'),    False),
    ('financial:income_statement',   'قائمة الدخل',        'fa-chart-pie',             'التقارير المالية',    ('financial', 'view'),    False),
    ('financial:sales_analytics',    'تحليلات المبيعات',   'fa-chart-line',            'التقارير المالية',    ('financial', 'view'),    False),
    ('customer_create', 'إضافة عميل', 'fa-user-plus', 'العملاء', ('crm', 'create'), False),
    ('financial:shift_x_report', 'تقرير الوردية (X)', 'fa-receipt', 'التقارير المالية', ('pos', 'view'), False),
    ('financial:add_transaction', 'إضافة عملية مالية', 'fa-plus', 'التقارير المالية', ('financial', 'manage'), False),
    ('financial:withdrawal', 'سحب نقدي', 'fa-money-bill-transfer', 'التقارير المالية', ('financial', 'manage'), False),
    ('financial:account_list', 'دليل الحسابات', 'fa-book', 'التقارير المالية', ('financial', 'view'), False),
    ('financial:account_create', 'إضافة حساب مالي', 'fa-plus', 'التقارير المالية', ('financial', 'manage'), False),
    ('financial:advance_list', 'السلف', 'fa-hand-holding-dollar', 'التقارير المالية', ('financial', 'view'), False),
    ('financial:cash_flow', 'التدفقات النقدية ونقطة التعادل', 'fa-water', 'التقارير المالية', ('financial', 'view'), False),
    ('financial:trial_balance', 'ميزان المراجعة', 'fa-scale-balanced', 'التقارير المالية', ('financial', 'view'), False),
    ('financial:balance_sheet', 'الميزانية العمومية', 'fa-file-invoice', 'التقارير المالية', ('financial', 'view'), False),
    ('financial:vat_report', 'تقرير ضريبة القيمة المضافة', 'fa-percent', 'التقارير المالية', ('financial', 'view'), False),

    # ── التحكم والنظام ──
    ('user_list',                    'المستخدمين',         'fa-users-gear',            'التحكم والنظام',      ('users', 'view'),        False),
    ('settings_view',                'إعدادات النظام',     'fa-sliders',               'التحكم والنظام',      ('settings', 'view'),     False),
    ('attendance_devices:device_list', 'أجهزة البصمة والحضور', 'fa-fingerprint', 'التحكم والنظام', ('financial', 'manage'), False),

    # ── أدوات المالك (master only) ──
    ('license_activation',           'إدارة الترخيص',      'fa-key',                   'أدوات المالك',        None,                    True),
    ('activity_logs',                'سجل الأنشطة',        'fa-clipboard-list',        'أدوات المالك',        None,                    True),
    ('error_history',                'سجل الأخطاء',        'fa-exclamation-triangle',  'أدوات المالك',        None,                    True),
    ('financial:all_transactions',   'كل الحركات المالية', 'fa-money-bill-transfer',   'أدوات المالك',        None,                    True),
    ('financial:shift_history',      'سجل الورديات',       'fa-clock-rotate-left',     'أدوات المالك',        None,                    True),
    ('role_list',                    'إدارة الأدوار',      'fa-shield-halved',         'أدوات المالك',        None,                    True),
]

_BY_KEY = {s[0]: s for s in AVAILABLE_SHORTCUTS}

# Kept for choosing where someone lands after login, but not offered on the favourites
# page: they have no link in the top menu, so the favourites-only menu can't show them.
NOT_IN_MENU = {'workspace:board', 'inventory_insights', 'settings_view', 'error_history'}

SECTION_ORDER = [
    'الرئيسية', 'مساحة العمل', 'المبيعات', 'مخزون الكافيه والمشتريات',
    'العملاء', 'التقارير المالية', 'التحكم والنظام', 'أدوات المالك',
]


def _can(user, perm, master_only):
    if master_only:
        return getattr(getattr(user, 'profile', None), 'is_master', False)
    if perm is None:
        return True
    from .permissions import has_permission
    return has_permission(user, perm[0], perm[1])


def available_for(user):
    """Shortcuts the user is allowed to pin (resolvable + permitted)."""
    out = []
    for key, label, icon, section, perm, master_only in AVAILABLE_SHORTCUTS:
        if not _can(user, perm, master_only):
            continue
        try:
            url = reverse(key)
        except NoReverseMatch:
            continue
        out.append({'key': key, 'label': label, 'icon': icon, 'section': section, 'url': url})
    return out


def available_grouped(user):
    """Return shortcuts grouped by section, in SECTION_ORDER."""
    flat = [s for s in available_for(user) if s['key'] not in NOT_IN_MENU]
    groups = {}
    for s in flat:
        groups.setdefault(s['section'], []).append(s)
    return [{'section': sec, 'items': groups[sec]} for sec in SECTION_ORDER if sec in groups]


def resolve_favorites(user):
    """Resolve a user's saved favorite keys into renderable {key,label,icon,url}."""
    profile = getattr(user, 'profile', None)
    keys = (profile.favorites or []) if profile else []
    out = []
    for key in keys:
        meta = _BY_KEY.get(key)
        if not meta or not _can(user, meta[4], meta[5]):
            continue
        try:
            url = reverse(key)
        except NoReverseMatch:
            continue
        out.append({'key': key, 'label': meta[1], 'icon': meta[2], 'url': url})
    return out

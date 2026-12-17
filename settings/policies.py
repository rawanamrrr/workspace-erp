"""System Policy engine (Layer 2) — the customer-configurable "ثوابت النظام" constants.

This is the middle layer of the 3-layer config model:
- Layer 1 = MarketProfile (settings/market_profiles.py): what a market exposes at all.
- Layer 2 = THIS: store-wide behavior toggles the master/customer CAN change (preferences).
- Layer 3 = Feature entitlements (licensing/features.py): dev-locked paid capabilities.

Policies are NOT per-user permissions (those live on Role/UserProfile) and NOT dev-locked
features. They are store-wide behavior switches — the SKY SOFT "system constants" page.

`POLICY_REGISTRY` is the single source of truth. Stored values live in the SystemPolicy
singleton (settings.models). `get_policy(key)` returns the stored value or the registry
default; `resolved_policies()` returns the full resolved map for templates/context.

To add a policy: add one registry entry. To enforce it: call get_policy('key') at the
decision point (or read `policies.key` in a template). Adding an entry never changes behavior
until something reads it — defaults are chosen to preserve current behavior.
"""

# Tab groups (mirror the SKY SOFT constants tabs). key -> Arabic label.
# NOTE: 'payroll' policies exist in POLICY_REGISTRY below and are still read via
# get_policy()/resolved_policies() exactly like any other policy, but are deliberately
# left OUT of this dict so they never appear on the generic "ثوابت النظام" page —
# they get their own dedicated "إعدادات الحضور والخصومات" page under
# financial/salaries/ instead (financial.views.attendance_settings), since they're
# specific to one module rather than a store-wide constant. Both pages write into the
# exact same SystemPolicy.values store, so nothing about storage/reading changes.
POLICY_GROUPS = {
    'sales':     'المبيعات والحسابات',
    'cashier':   'كاشير الكافيه',
    'tax':       'الضريبة',
    'inventory': 'مخزون الكافيه',
    'purchases': 'مشتريات الكافيه',
    'customers': 'العملاء',
    'receipts':  'الفواتير والإيصالات',
    'shifts':    'الورديات والخزنة',
    'workspace': 'مساحة العمل والاستقبال',
    'wifi':      'الواي فاي (راوتر MikroTik)',
    'expenses':  'المصاريف اليومية',
    'targets':   'الأهداف الشهرية (التارجت)',
    'backups':   'النسخ الاحتياطي التلقائي',
}

# Each policy: key -> dict(group, label, help, type, default, [choices]).
# type: 'bool' | 'int' | 'decimal' | 'choice' | 'text' | 'price_list'
# 'price_list': stored/edited as a comma-separated string of numbers (e.g. "20,30,50"),
# but rendered in the UI as a repeatable "add another price" list instead of a raw text box.
POLICY_REGISTRY = {
    # ── Sales ──────────────────────────────────────────────────────────────
    'sales.require_customer_on_credit': dict(
        group='sales', type='bool', default=True,
        label='إلزام اختيار عميل عند البيع الآجل',
        help='لا يمكن إتمام فاتورة آجلة بدون تحديد العميل.'),
    'sales.allow_negative_stock': dict(
        group='sales', type='bool', default=False,
        label='السماح بالبيع بكمية أكبر من المتاح (رصيد سالب)',
        help='عند التفعيل يمكن البيع حتى لو لم يكفِ المخزون.'),
    'sales.show_profit_on_invoice': dict(
        group='sales', type='bool', default=False,
        label='إظهار الربح على الفواتير والتقارير',
        help='يعرض هامش الربح للمستخدمين المصرّح لهم.'),
    # ── Cashier / POS ──────────────────────────────────────────────────────
    'cashier.allow_discount': dict(
        group='cashier', type='bool', default=True,
        label='السماح بالخصم في الكاشير',
        help='إيقافه يمنع أي خصم على مستوى المتجر (تحدّه أيضاً صلاحية المستخدم).'),
    'cashier.confirm_before_checkout': dict(
        group='cashier', type='bool', default=True,
        label='تأكيد قبل إتمام عملية البيع',
        help='يعرض نافذة مراجعة قبل حفظ الفاتورة.'),

    # ── Tax & service charge ─────────────────────────────────────────────────
    'tax.vat_rate': dict(
        group='tax', type='decimal', default='0.00',
        label='نسبة ضريبة القيمة المضافة %',
        help='0 = غير مفعّلة. تُستخدم في تقرير الضريبة والفاتورة (لا تغيّر أسعار البيع نفسها).'),
    'tax.vat_number': dict(
        group='tax', type='text', default='',
        label='الرقم الضريبي للمنشأة',
        help='يُطبع أسفل الفاتورة عند تفعيل الضريبة (اختياري).'),
    'tax.vat_included_in_price': dict(
        group='tax', type='bool', default=True,
        label='الضريبة مضمنة في الأسعار',
        help='مفعّلة (الافتراضي): الأسعار شاملة الضريبة بالفعل — الفاتورة تعرض جزء الضريبة دون تغيير الإجمالي. '
             'غير مفعّلة: الأسعار بدون ضريبة، وتُضاف الضريبة فوق الإجمالي في الفاتورة.'),
    # ── Inventory ──────────────────────────────────────────────────────────
    'inventory.warn_low_stock': dict(
        group='inventory', type='bool', default=True,
        label='تنبيه عند انخفاض الرصيد عن حد النواقص',
        help='يظهر تحذير النواقص في الشاشات والتقارير.'),
    'inventory.block_sale_when_out_of_stock': dict(
        group='inventory', type='bool', default=False,
        label='منع بيع المنتجات منتهية الرصيد تماماً',
        help='يمنع إضافة منتج رصيده صفر للسلة (مستقل عن الرصيد السالب).'),

    # ── Purchases ──────────────────────────────────────────────────────────
    'purchases.update_cost_on_receipt': dict(
        group='purchases', type='bool', default=True,
        label='تحديث متوسط سعر التكلفة عند استلام المشتريات',
        help='يعيد حساب التكلفة تلقائياً من فواتير الشراء.'),
    'purchases.update_sale_price_on_receipt': dict(
        group='purchases', type='bool', default=False,
        label='اقتراح تحديث سعر البيع عند استلام المشتريات',
        help='يعرض اقتراحاً لتعديل سعر البيع وفق آخر تكلفة (7.3).'),

    # ── Customers ──────────────────────────────────────────────────────────
    'customers.enforce_credit_limit': dict(
        group='customers', type='bool', default=True,
        label='تطبيق حد الائتمان للعميل',
        help='يمنع تجاوز رصيد العميل لحد الائتمان المحدد له (يتجاوزه المدير).'),

    # ── Receipts ───────────────────────────────────────────────────────────
    'receipts.show_tax_breakdown': dict(
        group='receipts', type='bool', default=False,
        label='إظهار تفاصيل الضريبة على الإيصال',
        help='يعرض قيمة ضريبة القيمة المضافة منفصلة (يتطلب تفعيل الضريبة).'),
    'receipts.show_salesman_name': dict(
        group='receipts', type='bool', default=True,
        label='إظهار اسم البائع على الإيصال',
        help='يطبع اسم البائع/الكاشير في ترويسة الإيصال.'),
    'receipts.auto_print_invoice': dict(
        group='receipts', type='bool', default=True,
        label='طباعة الفاتورة تلقائياً (بدون الضغط على "طباعة")',
        help='عند تفعيلها تُطبع الفاتورة من تلقاء نفسها بمجرد ظهورها بعد إتمام الدفع. عند إيقافها تظهر الفاتورة وتنتظر ضغط موظف الاستقبال أو الكاشير على زر "طباعة" — مفيد لمراجعة الفاتورة قبل طباعتها أو للطلبات التي لا تحتاج إيصالاً مطبوعاً.'),

    # ── Shifts / Cash Register ───────────────────────────────────────────────
    'shifts.require_open_shift_before_sales': dict(
        group='shifts', type='bool', default=True,
        label='إلزام فتح وردية قبل البيع في كاشير الكافيه',
        help='يمنع أي عملية بيع أو مرتجع في كاشير الكافيه دون وردية مفتوحة (لا يشمل المالك/المدير). أما تسجيل دخول الزوار في الاستقبال فيتطلب وردية مفتوحة دائماً.'),
    'shifts.shortage_alert_amount': dict(
        group='shifts', type='decimal', default='0',
        label='تنبيه المالك عند عجز الوردية الذي يتجاوز (ج)',
        help='عند إغلاق وردية بعجز في الدرج أكبر من هذا المبلغ يصل إشعار فوري (الجرس بأعلى الشاشة) لكل مالك/مدير، مع رابط تقرير الوردية. اتركه 0 للتنبيه عند أي عجز.'),
    'targets.monthly_revenue': dict(
        group='targets', type='decimal', default='0',
        label='هدف الإيراد الشهري (ج)',
        help='يظهر في الصفحة الرئيسية شريط تقدّم بما تحقق هذا الشهر مقابل الهدف، والمعدل المطلوب يومياً لبلوغه. اتركه 0 لإخفائه.'),
    'targets.monthly_subscriptions': dict(
        group='targets', type='int', default=0,
        label='هدف عدد الاشتراكات والباقات المُباعة شهرياً',
        help='عدد الاشتراكات/الباقات المطلوب بيعها في الشهر. اتركه 0 لإخفائه.'),
    'shifts.cashier_can_open_shift': dict(
        group='shifts', type='bool', default=True,
        label='السماح للموظف بفتح وردية',
        help='عند التفعيل يظهر لموظف الاستقبال أو الكاشير زر فتح الوردية (تحدّه أيضاً صلاحية المستخدم). عند الإيقاف لا يظهر لأي موظف، ويبقى فتح الوردية متاحاً للمالك/المدير دائماً.'),
    'shifts.cashier_can_close_shift': dict(
        group='shifts', type='bool', default=True,
        label='السماح للموظف بإغلاق وردية',
        help='عند التفعيل يظهر لموظف الاستقبال أو الكاشير زر إغلاق الوردية (تحدّه أيضاً صلاحية المستخدم). عند الإيقاف لا يظهر لأي موظف، ويبقى إغلاق الوردية متاحاً للمالك/المدير دائماً.'),

    # ── Daily Expenses (مصاريف يومية) ─────────────────────────────────────────
    'expenses.approval_threshold': dict(
        group='expenses', type='decimal', default='200',
        label='حد اعتماد المصاريف اليومية (ج.م)',
        help='أي مصروف يومي بمبلغ أكبر من هذا الحد يتطلب اعتماد مدير (نفس نظام اعتماد الخصومات) قبل حفظه — 0 يعني بدون حد.'),

    # ── Automatic daily backup ───────────────────────────────────────────────
    'backups.daily_enabled': dict(
        group='backups', type='bool', default=True,
        label='نسخة احتياطية يومية تلقائية',
        help='ينشئ البرنامج نسخة كاملة من قاعدة البيانات مرة واحدة كل يوم في الموعد المحدد أدناه، بدون أي تدخل. إذا كان البرنامج مغلقاً وقت الموعد، تُؤخذ النسخة فور فتحه في اليوم نفسه.'),
    'backups.daily_time': dict(
        group='backups', type='time', default='02:00',
        label='موعد النسخة اليومية',
        help='اختر وقتاً تكون فيه المساحة هادئة — أخذ النسخة يستغرق ثوانيَ ويقرأ من قاعدة البيانات أثناء عمل البرنامج.'),
    'backups.folder': dict(
        group='backups', type='path', default='',
        label='مكان حفظ النسخ الاحتياطية',
        help='المسار الكامل للمجلد الذي تُحفظ فيه النسخ، مثل D:\\DigiSpace-Backups — يُفضّل قرص أو مكان غير القرص الذي عليه البرنامج. اتركه فارغاً لحفظها داخل مجلد بيانات البرنامج.'),
    'backups.keep_count': dict(
        group='backups', type='int', default=30,
        label='عدد النسخ المحفوظة',
        help='يحتفظ البرنامج بأحدث هذا العدد من النسخ ويحذف الأقدم تلقائياً حتى لا يمتلئ القرص. 30 نسخة ≈ شهر.'),

    # ── Kitchen (KDS) ──────────────────────────────────────────────────────
    # Both screens ON by default: this is a switch for shops that don't need them, and
    # flipping behaviour for existing installs on upgrade would be a nasty surprise.
    #
    # Turning one OFF is not cosmetic — it stops the work at the source. No websocket
    # broadcast is sent for it (restaurant.consumers.push_event), the screen itself stops
    # querying, and its freshness poll (live_token) short-circuits. That matters because
    # both queues are "everything not yet marked done": a shop that never marks anything
    # done accumulates an ever-growing backlog that every one of those queries has to walk
    # — the incoming-orders queue in particular has no date bound at all, so it grows for
    # as long as the shop has been open.
    # ── Workspace time billing ─────────────────────────────────────────────
    'workspace.rounding_minutes': dict(
        group='workspace', type='int', default=15,
        label='وحدة تقريب الوقت (بالدقائق)',
        help='يُقرَّب وقت الجلسة لأعلى إلى مضاعفات هذه القيمة. مثال: 15 = الحساب بربع الساعة. ضع 1 للحساب بالدقيقة.'),
    'workspace.grace_minutes': dict(
        group='workspace', type='int', default=5,
        label='دقائق السماح',
        help='الدقائق الزائدة عن وحدة التقريب التي لا تُحتسب. مثال: مع تقريب 15 وسماح 5، جلسة 65 دقيقة تُحسب 60 دقيقة.'),
    'workspace.min_minutes': dict(
        group='workspace', type='int', default=30,
        label='الحد الأدنى للمحاسبة (بالدقائق)',
        help='أقل وقت يُحاسَب عليه الزائر مهما كانت مدة الجلسة. ضع 0 لإلغائه.'),
    'workspace.forgotten_after_hours': dict(
        group='workspace', type='int', default=12,
        label='تنبيه الجلسة المنسية بعد (ساعات)',
        help='تُعلَّم الجلسة المفتوحة لأكثر من هذه المدة كجلسة منسية على لوحة المساحات. ضع 0 لإيقاف التنبيه.'),
    'workspace.booking_warn_minutes': dict(
        group='workspace', type='int', default=30,
        label='تنبيه قرب موعد حجز (بالدقائق)',
        help='عند تسجيل دخول إلى غرفة لها حجز يبدأ خلال هذه المدة يظهر تنبيه لموظف الاستقبال.'),
    'workspace.ending_soon_minutes': dict(
        group='workspace', type='int', default=10,
        label='تنبيه قرب انتهاء وقت الزائر (بالدقائق)',
        help='يتحول وقت الزائر ومربع مكانه إلى الأصفر قبل نهاية المدة المحددة بهذه الدقائق، ثم إلى الأحمر عند انتهائها.'),
    'printing.paper': dict(
        group='workspace', type='choice', default='80',
        choices=[('80', '80 مم (العريض)'), ('driver', 'حسب إعداد الطابعة في ويندوز')],
        label='عرض ورق طابعة الفواتير والتذاكر',
        help='إذا خرجت الطباعة صغيرة في جانب الورقة فاختر 80 مم. ولطابعة 58 مم اختر «حسب إعداد الطابعة».'),
    'workspace.print_entry_ticket': dict(
        group='workspace', type='bool', default=False,
        label='طباعة تذكرة دخول عند «بدء الآن»',
        help='تُطبع تذكرة صغيرة (مقاس 80 مم) لكل زائر فور تسجيل دخوله، فيها اسمه ورقم الزيارة ورقم هاتفه وكود الواي فاي وكلمة مروره.'),

    # The names of the space types (the list in «مساحة جديدة»), editable by the shop. Group
    # 'space_types' is left out of POLICY_GROUPS: they're edited on the spaces page itself.
    'workspace.space_types': dict(
        group='space_types', type='text', default='',
        label='أنواع الأماكن', help='قائمة الأنواع التي يضيفها المكان ويحذفها (JSON).'),
    'workspace.type_name.open_space': dict(
        group='space_types', type='text', default='مساحة مشتركة',
        label='اسم النوع: مساحة مشتركة',
        help='الاسم الذي يظهر لهذا النوع في قائمة «النوع» عند إضافة مكان، وفي الاستقبال والتقارير والفواتير.'),
    'workspace.type_name.dedicated_desk': dict(
        group='space_types', type='text', default='مكتب ثابت',
        label='اسم النوع: مكتب ثابت', help='يُحاسب للفرد افتراضياً.'),
    'workspace.type_name.private_office': dict(
        group='space_types', type='text', default='مكتب خاص',
        label='اسم النوع: مكتب خاص', help='يُحاسب للمساحة كلها افتراضياً.'),
    'workspace.type_name.meeting_room': dict(
        group='space_types', type='text', default='غرفة اجتماعات',
        label='اسم النوع: غرفة اجتماعات', help='يُحاسب للمساحة كلها افتراضياً.'),
    'workspace.type_name.conference_room': dict(
        group='space_types', type='text', default='قاعة مؤتمرات',
        label='اسم النوع: قاعة مؤتمرات', help='يُحاسب للمساحة كلها افتراضياً.'),

    # Opening hours: the booking screen offers times only between these (edited on the spaces page).
    'workspace.open_hour': dict(
        group='space_types', type='int', default=7,
        label='بداية مواعيد العمل', help='أول ساعة تظهر في شاشة الحجز.'),
    'workspace.close_hour': dict(
        group='space_types', type='int', default=24,
        label='نهاية مواعيد العمل', help='آخر ساعة في شاشة الحجز (24 = منتصف الليل).'),

    'wifi.enabled': dict(
        group='wifi', type='bool', default=False,
        label='إنشاء كود واي فاي لكل زائر تلقائياً',
        help='عند التفعيل: مع كل تسجيل دخول يُنشأ للزائر كود عشوائي على راوتر MikroTik، يظهر في بطاقة الجلسة ويُطبع على تذكرة الدخول، ويتوقف تلقائياً عند إنهاء الجلسة. وإذا كان الراوتر مطفأً تُفتح الجلسة كالمعتاد ويصل الكود إليه فور عودته.'),
    'wifi.gb_per_person': dict(
        group='wifi', type='decimal', default='3',
        label='باقة الإنترنت لكل فرد (جيجابايت)',
        help='يتوقف الإنترنت عن الزائر عند استهلاكها (تحميل ورفع معاً). المجموعة تشترك في كود واحد وباقة واحدة: 4 أفراد × 3 = 12 جيجابايت. 0 = بلا حد. لا تؤثر على الزيارات المفتوحة الآن.'),
    'wifi.devices_per_person': dict(
        group='wifi', type='int', default=1,
        label='عدد الأجهزة لكل فرد',
        help='كم جهازاً يعمل بكود الزائر. 1 = الكود لجهاز واحد فقط: يُقفل على أول جهاز يستخدمه ولا يفيد أي شخص آخر. يمكن للاستقبال اختيار عدد آخر لأي زائر عند «بدء الآن»، أو تغييره أثناء الزيارة من «إنترنت الزوار».'),
    'wifi.router_url': dict(
        group='wifi', type='text', default='http://192.168.77.1',
        label='عنوان الراوتر',
        help='http://192.168.77.1 هو العنوان الذي يضبطه ملف إعداد الراوتر المرفق مع النظام. لراوتر مضبوط بطريقة أخرى يجب تفعيل خدمة www عليه (RouterOS 7).'),
    'wifi.router_user': dict(
        group='wifi', type='text', default='digispace',
        label='اسم مستخدم الراوتر',
        help='مستخدم مخصص للنظام بصلاحيات read و write و api و rest-api فقط، وليس مدير الراوتر.'),
    'wifi.router_password': dict(
        group='wifi', type='text', default='',
        label='كلمة مرور مستخدم الراوتر', help=''),
    'wifi.profile': dict(
        group='wifi', type='text', default='digispace',
        label='ملف تعريف الـ Hotspot (Profile)',
        help='اسم User Profile على الراوتر (للسرعة وعدد الأجهزة). وللمجموعات يُستخدم الملف بنفس الاسم وعدد الأفراد إن وُجد، مثل digispace-4. فارغ = default.'),
    'wifi.ssid': dict(
        group='wifi', type='text', default='',
        label='اسم شبكة الواي فاي (SSID)',
        help='كما هو مكتوب في الأكسس بوينت بالضبط. يُطبع على تذكرة الدخول مع رمز QR يوصل موبايل الزائر بالشبكة مباشرة. فارغ = بدون رمز.'),
    'wifi.network_password': dict(
        group='wifi', type='text', default='',
        label='كلمة مرور الشبكة نفسها',
        help='كلمة مرور الواي فاي في الأكسس بوينت (غير كود الزائر). اتركها فارغة إذا كانت الشبكة مفتوحة.'),
    'wifi.login_url': dict(
        group='wifi', type='text', default='http://10.77.0.1/login',
        label='عنوان صفحة إدخال الكود',
        help='يُطبع على التذكرة رمز QR ثانٍ يُدخل كود الزائر بدلاً من كتابته. http://10.77.0.1/login هو العنوان الذي يضبطه ملف إعداد الراوتر المرفق مع النظام. فارغ = بدون هذا الرمز.'),
    'wifi.code_hours': dict(
        group='wifi', type='int', default=12,
        label='أقصى مدة للكود (بالساعات)',
        help='احتياط للزيارات التي نُسي إنهاؤها: يتوقف الكود بعد هذه المدة من الاتصال حتى لو كانت الجلسة ما زالت مفتوحة. 0 = حتى إنهاء الجلسة.'),

    'api.enabled': dict(
        group='api', type='bool', default=False,
        label='تفعيل الربط (API)',
        help='يسمح لموقعكم أو لتطبيق حجز أو لنظام محاسبة بقراءة المساحات والإشغال والحجوزات وإضافة حجوزات (تُسجَّل «معلقة» حتى يؤكدها الاستقبال). العناوين ضمن /workspace/api/v1/ — التفاصيل في دليل مساحة العمل.'),
    'api.key': dict(
        group='api', type='text', default='',
        label='مفتاح الربط',
        help='كلمة سر طويلة (16 حرفاً على الأقل) تُرسل مع كل طلب: Authorization: Bearer <المفتاح>. غيّرها إذا تسرّبت.'),

    # ── Payroll ──────────────────────────────────────────────────────────────
    'payroll.absence_deduction_percent': dict(
        group='payroll', type='decimal', default='3.33',
        label='نسبة الخصم عن كل يوم غياب (%)',
        help='النسبة المئوية من الراتب الأساسي التي تُخصم عن كل يوم غياب في قسيمة الراتب (الافتراضي 3.33% ≈ يوم من 30).'),
    'payroll.punch_debounce_minutes': dict(
        group='payroll', type='int', default='60',
        label='تجاهل بصمات الجهاز المتكررة خلال (دقيقة)',
        help='أي بصمة إضافية لنفس الموظف خلال هذه المدة من آخر بصمة مقبولة تُعتبر بصمة عرضية مكررة وتُتجاهل تماماً (لا تُحتسب كحضور أو انصراف) — ما لم تكن بعد بداية الشيفت التالي فعلياً.'),
    # ── Shifts ──────────────────────────────────────────────────────────────
    # Replaces the old single global payroll.grace_period_minutes/work_start_time/
    # work_end_time (one shift only) with up to 5 independently-configured shifts, each
    # with its own حضور/انصراف/فترة سماح. Which shift an employee is measured against
    # is auto-matched (financial.views._match_shift_and_compute) to whichever shift's
    # start time is closest to their actual arrival — no per-employee shift assignment
    # needed. Shift 1's defaults intentionally match the OLD single-shift defaults
    # exactly (09:00/17:00/15min) so a store that never touches this stays on identical
    # behavior; a real prior customization is carried over once by a data migration
    # (settings/migrations — see the one accompanying this change) rather than silently
    # reset to these defaults.
    'payroll.shift_count': dict(
        group='payroll', type='choice', default='1',
        choices=[('1', 'شيفت واحد'), ('2', 'شيفتان'), ('3', '3 شيفتات'),
                 ('4', '4 شيفتات'), ('5', '5 شيفتات')],
        label='عدد الشيفتات',
        help='كل شيفت له موعد حضور/انصراف/فترة سماح خاصة به — يتم مطابقة كل موظف تلقائياً مع أقرب شيفت لوقت حضوره الفعلي.'),
    'payroll.shift_1_start': dict(
        group='payroll', type='time', default='09:00',
        label='الشيفت 1 — موعد الحضور الرسمي (HH:MM)', help=''),
    'payroll.shift_1_end': dict(
        group='payroll', type='time', default='17:00',
        label='الشيفت 1 — موعد الانصراف الرسمي (HH:MM)', help=''),
    'payroll.shift_1_grace_minutes': dict(
        group='payroll', type='int', default='15',
        label='الشيفت 1 — فترة السماح قبل احتساب التأخير (دقيقة)', help=''),
    'payroll.shift_2_start': dict(
        group='payroll', type='time', default='17:00',
        label='الشيفت 2 — موعد الحضور الرسمي (HH:MM)', help=''),
    'payroll.shift_2_end': dict(
        group='payroll', type='time', default='01:00',
        label='الشيفت 2 — موعد الانصراف الرسمي (HH:MM)', help=''),
    'payroll.shift_2_grace_minutes': dict(
        group='payroll', type='int', default='15',
        label='الشيفت 2 — فترة السماح قبل احتساب التأخير (دقيقة)', help=''),
    'payroll.shift_3_start': dict(
        group='payroll', type='time', default='07:00',
        label='الشيفت 3 — موعد الحضور الرسمي (HH:MM)', help=''),
    'payroll.shift_3_end': dict(
        group='payroll', type='time', default='15:00',
        label='الشيفت 3 — موعد الانصراف الرسمي (HH:MM)', help=''),
    'payroll.shift_3_grace_minutes': dict(
        group='payroll', type='int', default='15',
        label='الشيفت 3 — فترة السماح قبل احتساب التأخير (دقيقة)', help=''),
    'payroll.shift_4_start': dict(
        group='payroll', type='time', default='08:00',
        label='الشيفت 4 — موعد الحضور الرسمي (HH:MM)', help=''),
    'payroll.shift_4_end': dict(
        group='payroll', type='time', default='16:00',
        label='الشيفت 4 — موعد الانصراف الرسمي (HH:MM)', help=''),
    'payroll.shift_4_grace_minutes': dict(
        group='payroll', type='int', default='15',
        label='الشيفت 4 — فترة السماح قبل احتساب التأخير (دقيقة)', help=''),
    'payroll.shift_5_start': dict(
        group='payroll', type='time', default='22:00',
        label='الشيفت 5 — موعد الحضور الرسمي (HH:MM)', help=''),
    'payroll.shift_5_end': dict(
        group='payroll', type='time', default='06:00',
        label='الشيفت 5 — موعد الانصراف الرسمي (HH:MM)', help=''),
    'payroll.shift_5_grace_minutes': dict(
        group='payroll', type='int', default='15',
        label='الشيفت 5 — فترة السماح قبل احتساب التأخير (دقيقة)', help=''),
    'payroll.late_deduction_method': dict(
        group='payroll', type='choice', default='fixed_rate',
        choices=[('fixed_rate', 'سعر ثابت لكل ساعة تأخير'), ('employee_hourly', 'حسب أجر الموظف الفعلي (الراتب ÷ أيام العمل ÷ ساعات العمل)')],
        label='طريقة حساب خصم التأخير',
        help='"سعر ثابت" يطبّق نفس السعر على الجميع بغض النظر عن راتبهم. "حسب أجر الموظف" يحسب سعر الساعة الفعلي لكل موظف من راتبه.'),
    'payroll.late_deduction_per_hour': dict(
        group='payroll', type='decimal', default='0',
        label='سعر ساعة التأخير الثابت (ج.م)',
        help='يُستخدم فقط عندما تكون طريقة الحساب "سعر ثابت". 0 = لا يوجد خصم تأخير.'),
    'payroll.working_days_per_month': dict(
        group='payroll', type='int', default='26',
        label='عدد أيام العمل في الشهر',
        help='يُستخدم لحساب أجر الساعة الفعلي للموظف عندما تكون طريقة حساب خصم التأخير "حسب أجر الموظف".'),
    'payroll.working_hours_per_day': dict(
        group='payroll', type='decimal', default='8',
        label='عدد ساعات العمل في اليوم',
        help='يُستخدم لحساب أجر الساعة الفعلي للموظف عندما تكون طريقة حساب خصم التأخير "حسب أجر الموظف".'),
}


def _coerce(meta, raw):
    """Coerce a stored raw value to the policy's declared type, falling back to default.

    The registry default is coerced too (not returned raw) — a 'decimal' policy declared
    with a string default like '3.33' must still come back as a real Decimal, or arithmetic
    on the unconfigured (default) value blows up the first time anyone reads it.
    """
    t = meta.get('type', 'bool')
    default = meta.get('default')
    if raw is None:
        raw = default
        if raw is None:
            return None
    try:
        if t == 'bool':
            if isinstance(raw, bool):
                return raw
            return str(raw).lower() in ('1', 'true', 'on', 'yes')
        if t == 'int':
            return int(raw)
        if t == 'decimal':
            from decimal import Decimal
            return Decimal(str(raw))
        if t == 'choice':
            valid = {c[0] for c in meta.get('choices', [])}
            return raw if raw in valid else default
        return raw
    except Exception:
        return default


def _load_stored_values():
    try:
        from .models import SystemPolicy
        obj = SystemPolicy.objects.first()
        return (obj.values or {}) if obj else {}
    except Exception:
        return {}


def _stored_values():
    # Read once per request instead of once per get_policy() call (the dashboard alone
    # asked 351 times). See textile_pos/request_cache.py — saving the row drops the memo.
    from textile_pos.request_cache import POLICY, cached
    return cached(POLICY, _load_stored_values)


def get_policy(key):
    """Resolved value for one policy key (stored value or registry default)."""
    meta = POLICY_REGISTRY.get(key)
    if not meta:
        return None
    return _coerce(meta, _stored_values().get(key))


def resolved_policies():
    """Full {key: resolved_value} map — for the context processor / forms."""
    stored = _stored_values()
    return {key: _coerce(meta, stored.get(key)) for key, meta in POLICY_REGISTRY.items()}


def grouped_registry():
    """[(group_key, group_label, [(key, meta), ...]), ...] in registry order — for the UI."""
    out = []
    for gkey, glabel in POLICY_GROUPS.items():
        items = [(k, m) for k, m in POLICY_REGISTRY.items() if m.get('group') == gkey]
        if items:
            out.append((gkey, glabel, items))
    return out

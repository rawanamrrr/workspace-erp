"""Workspace management: spaces, visits (sessions), room bookings, plans and subscriptions.

How the pieces fit:

* A ``Space`` is something a customer occupies: a shared open area with N seats, a dedicated
  desk, a private office, a meeting room or a conference room. Each carries its own pricing.
* A ``Session`` is one visit. It owns ONE open invoice (``sales.Order``): cafe items are added
  to that invoice during the visit, and the time charge is added as invoice lines at checkout,
  so the customer pays a single bill. The invoice is paid on the existing open-bill screen
  (payment methods, split invoice, pay-later on the customer's account).
* Time is tracked with ``SessionSegment`` rows (where the visit was and at what rate; a pause
  or a move ends one segment and a resume/move starts the next) and ``SessionSeat`` rows (one
  per person, so people can join late or leave early and each is billed for their own time).
* A ``Booking`` reserves a space for a time range; overlapping bookings are rejected.
* A ``Plan`` is what is sold (hours package, membership, day pass); a ``Subscription`` is a
  customer's purchased plan. Every change to a subscription is written to
  ``SubscriptionLog``.
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models
from django.utils import timezone


class Space(models.Model):
    TYPE_OPEN = 'open_space'
    TYPE_DESK = 'dedicated_desk'
    TYPE_OFFICE = 'private_office'
    TYPE_MEETING = 'meeting_room'
    TYPE_CONFERENCE = 'conference_room'
    TYPE_CHOICES = [
        (TYPE_OPEN, 'مساحة مشتركة'),
        (TYPE_DESK, 'مكتب ثابت'),
        (TYPE_OFFICE, 'مكتب خاص'),
        (TYPE_MEETING, 'غرفة اجتماعات'),
        (TYPE_CONFERENCE, 'قاعة مؤتمرات'),
    ]
    TYPE_ICONS = {
        TYPE_OPEN: 'fa-people-group',
        TYPE_DESK: 'fa-desktop',
        TYPE_OFFICE: 'fa-door-closed',
        TYPE_MEETING: 'fa-handshake',
        TYPE_CONFERENCE: 'fa-person-chalkboard',
    }
    # Types priced per person by default; the rest are priced for the whole space.
    PER_PERSON_TYPES = (TYPE_OPEN, TYPE_DESK)
    # Types that can be reserved ahead of time by default.
    BOOKABLE_TYPES = (TYPE_OPEN, TYPE_DESK, TYPE_OFFICE, TYPE_MEETING, TYPE_CONFERENCE)

    PRICING_PER_PERSON = 'per_person'
    PRICING_FLAT = 'flat'
    PRICING_CHOICES = [
        (PRICING_PER_PERSON, 'للفرد في الساعة'),
        (PRICING_FLAT, 'للمساحة كلها في الساعة'),
    ]

    branch = models.ForeignKey('products.Warehouse', on_delete=models.CASCADE,
                               related_name='spaces', verbose_name="الفرع")
    name = models.CharField(max_length=100, verbose_name="اسم المساحة")
    space_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=TYPE_OPEN,
                                  db_index=True, verbose_name="النوع")
    capacity = models.PositiveIntegerField(default=1, verbose_name="السعة (عدد الأفراد)")
    pricing_mode = models.CharField(max_length=12, choices=PRICING_CHOICES,
                                    default=PRICING_PER_PERSON, verbose_name="طريقة التسعير")
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                      verbose_name="سعر الساعة")
    day_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True,
                                   verbose_name="الحد الأقصى اليومي",
                                   help_text="أقصى مبلغ يُحاسَب عليه في اليوم الواحد. اتركه فارغاً لعدم وضع حد.")
    is_bookable = models.BooleanField(default=True, verbose_name="قابلة للحجز المسبق")
    is_active = models.BooleanField(default=True, verbose_name="نشطة")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    notes = models.CharField(max_length=200, blank=True, default='', verbose_name="ملاحظات")

    class Meta:
        verbose_name = "مساحة"
        verbose_name_plural = "المساحات"
        ordering = ['sort_order', 'space_type', 'name']
        unique_together = [('branch', 'name')]

    def __str__(self):
        return self.name

    @property
    def is_per_person(self):
        return self.pricing_mode == self.PRICING_PER_PERSON

    @property
    def icon(self):
        return self.TYPE_ICONS.get(self.space_type, 'fa-chair')

    @classmethod
    def type_list(cls):
        """The shop's own list of space types: [{'key', 'name', 'per_person'}]. The shop adds,
        renames and deletes them on the spaces page (stored as JSON in the policy
        'workspace.space_types'); until it does, the five built-in types (with any names it
        gave them earlier) are the list."""
        import json
        from settings.policies import get_policy
        try:
            saved = json.loads(get_policy('workspace.space_types') or '[]')
        except (TypeError, ValueError):
            saved = []
        saved = [t for t in saved if isinstance(t, dict) and t.get('key') and t.get('name')]
        if saved:
            return [{'key': str(t['key']), 'name': str(t['name']), 'per_person': bool(t.get('per_person'))}
                    for t in saved]
        return [{'key': key, 'name': (get_policy('workspace.type_name.%s' % key) or '').strip() or label,
                 'per_person': key in cls.PER_PERSON_TYPES} for key, label in cls.TYPE_CHOICES]

    @classmethod
    def type_choices(cls):
        return [(t['key'], t['name']) for t in cls.type_list()]

    @classmethod
    def per_person_types(cls):
        return [t['key'] for t in cls.type_list() if t['per_person']]

    @classmethod
    def type_label(cls, key):
        return dict(cls.type_choices()).get(key, '')

    def get_space_type_display(self):
        return self.type_label(self.space_type)


class SpaceRate(models.Model):
    """A different hourly price for a space on some days / hours (e.g. evenings or Fridays).
    Time inside the window is charged at this price, the rest at the space's normal price."""
    DAY_CHOICES = [(5, 'السبت'), (6, 'الأحد'), (0, 'الاثنين'), (1, 'الثلاثاء'), (2, 'الأربعاء'),
                   (3, 'الخميس'), (4, 'الجمعة')]   # Python weekday numbers, Saturday first
    space = models.ForeignKey(Space, on_delete=models.CASCADE, related_name='rates', verbose_name="المساحة")
    name = models.CharField(max_length=80, blank=True, default='', verbose_name="الاسم")
    days = models.CharField(max_length=20, blank=True, default='', verbose_name="الأيام",
                            help_text="أرقام الأيام مفصولة بفاصلة؛ فارغ = كل الأيام.")
    start_time = models.TimeField(verbose_name="من الساعة")
    end_time = models.TimeField(verbose_name="إلى الساعة",
                                help_text="إذا كان أصغر من «من» فإن الفترة تمتد بعد منتصف الليل.")
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="سعر الساعة")
    is_active = models.BooleanField(default=True)

    class Meta:
        verbose_name = "سعر حسب الوقت"
        verbose_name_plural = "أسعار حسب الوقت"
        ordering = ['space', 'start_time']

    @property
    def day_list(self):
        return [int(d) for d in (self.days or '').split(',') if d.strip().isdigit()]

    @property
    def days_label(self):
        days = self.day_list
        if not days or len(days) == 7:
            return 'كل الأيام'
        names = dict(self.DAY_CHOICES)
        return '، '.join(names[d] for d, _ in self.DAY_CHOICES if d in days)


class Plan(models.Model):
    """Something sold to a customer that covers workspace time."""
    TYPE_PACKAGE = 'package'
    TYPE_MEMBERSHIP = 'membership'
    TYPE_DAY_PASS = 'day_pass'
    TYPE_VISITS = 'visits'
    TYPE_CHOICES = [
        (TYPE_PACKAGE, 'باقة ساعات'),
        (TYPE_VISITS, 'باقة زيارات'),
        (TYPE_MEMBERSHIP, 'اشتراك'),
        (TYPE_DAY_PASS, 'تذكرة يوم'),
    ]

    name = models.CharField(max_length=120, unique=True, verbose_name="اسم الخطة")
    plan_type = models.CharField(max_length=12, choices=TYPE_CHOICES, default=TYPE_PACKAGE,
                                 verbose_name="النوع")
    price = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="السعر")
    included_hours = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True,
                                         verbose_name="عدد الساعات",
                                         help_text="اتركه فارغاً لساعات غير محدودة خلال مدة الصلاحية.")
    # A visits package: each visit uses one, whatever its length.
    included_visits = models.PositiveIntegerField(null=True, blank=True, verbose_name="عدد الزيارات")
    validity_days = models.PositiveIntegerField(default=30, verbose_name="مدة الصلاحية (أيام)")
    # Comma-separated Space.space_type keys; empty = every type.
    space_types = models.CharField(max_length=120, blank=True, default='',
                                   verbose_name="أنواع المساحات المشمولة")
    cafe_discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'),
                                                verbose_name="خصم الكافيه للمشترك %")
    max_freeze_days = models.PositiveIntegerField(default=0, verbose_name="أقصى أيام تجميد")
    is_active = models.BooleanField(default=True, verbose_name="متاحة للبيع")
    # The (hidden) product that represents this plan on invoices.
    product = models.OneToOneField('products.Product', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='workspace_plan', editable=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "خطة"
        verbose_name_plural = "الباقات والاشتراكات"
        ordering = ['plan_type', 'price']

    def __str__(self):
        return self.name

    @property
    def space_type_list(self):
        return [s for s in (self.space_types or '').split(',') if s]

    def covers(self, space_type):
        types = self.space_type_list
        return not types or space_type in types

    @property
    def included_minutes(self):
        if self.included_hours is None:
            return None
        return int(self.included_hours * 60)


class Subscription(models.Model):
    STATUS_ACTIVE = 'active'
    STATUS_FROZEN = 'frozen'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, 'سارٍ'),
        (STATUS_FROZEN, 'مجمّد'),
        (STATUS_CANCELLED, 'موقوف'),
    ]

    customer = models.ForeignKey('crm.Customer', on_delete=models.PROTECT,
                                 related_name='workspace_subscriptions', verbose_name="العميل")
    plan = models.ForeignKey(Plan, on_delete=models.PROTECT, related_name='subscriptions',
                             verbose_name="الخطة")
    # A dedicated desk / private office rented with this subscription (optional).
    space = models.ForeignKey(Space, on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='subscriptions', verbose_name="المساحة المخصصة")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE,
                              db_index=True, verbose_name="الحالة")
    start_date = models.DateField(verbose_name="تاريخ البداية")
    end_date = models.DateField(verbose_name="تاريخ الانتهاء")
    # Snapshot of what was bought (the plan may be edited later). None = unlimited.
    minutes_total = models.PositiveIntegerField(null=True, blank=True, verbose_name="إجمالي الدقائق")
    minutes_used = models.PositiveIntegerField(default=0, verbose_name="الدقائق المستخدمة")
    # A visits package counts visits instead of minutes. None = not a visits package.
    visits_total = models.PositiveIntegerField(null=True, blank=True, verbose_name="إجمالي الزيارات")
    visits_used = models.PositiveIntegerField(default=0, verbose_name="الزيارات المستخدمة")
    price_paid = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                     verbose_name="السعر وقت البيع")
    cafe_discount_percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'),
                                                verbose_name="خصم الكافيه %")
    order = models.ForeignKey('sales.Order', on_delete=models.SET_NULL, null=True, blank=True,
                              related_name='workspace_subscriptions', verbose_name="فاتورة البيع")
    frozen_at = models.DateField(null=True, blank=True, verbose_name="تاريخ التجميد")
    freeze_days_used = models.PositiveIntegerField(default=0, verbose_name="أيام التجميد المستخدمة")
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='+', verbose_name="باعها")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "اشتراك عميل"
        verbose_name_plural = "اشتراكات العملاء"
        ordering = ['-created_at']
        indexes = [models.Index(fields=['customer', 'status'])]

    def __str__(self):
        return f"{self.plan.name} — {self.customer}"

    @property
    def minutes_remaining(self):
        """None = unlimited."""
        if self.minutes_total is None:
            return None
        return max(0, self.minutes_total - self.minutes_used)

    @property
    def is_expired(self):
        return self.status != self.STATUS_FROZEN and self.end_date < timezone.localdate()

    @property
    def visits_remaining(self):
        """None = this is not a visits package."""
        if self.visits_total is None:
            return None
        return max(0, self.visits_total - self.visits_used)

    @property
    def left_label(self):
        if self.visits_total is not None:
            return '%d زيارة' % self.visits_remaining
        if self.minutes_total is None:
            return 'غير محدود'
        return '%d:%02d س' % divmod(self.minutes_remaining, 60)

    @property
    def is_exhausted(self):
        if self.visits_total is not None and self.visits_used >= self.visits_total:
            return True
        return self.minutes_total is not None and self.minutes_used >= self.minutes_total

    @property
    def is_usable(self):
        return (self.status == self.STATUS_ACTIVE and not self.is_expired and not self.is_exhausted
                and self.start_date <= timezone.localdate())

    @property
    def state_label(self):
        if self.status == self.STATUS_CANCELLED:
            return 'موقوف'
        if self.status == self.STATUS_FROZEN:
            return 'مجمّد'
        if self.is_expired:
            return 'منتهي'
        if self.is_exhausted:
            return 'مستنفد'
        if self.start_date > timezone.localdate():
            return 'لم يبدأ'
        return 'سارٍ'

    @property
    def days_left(self):
        return (self.end_date - timezone.localdate()).days


class SubscriptionLog(models.Model):
    """Audit trail: every purchase, use, manual change, freeze, renewal and stop."""
    ACTION_PURCHASE = 'purchase'
    ACTION_USE = 'use'
    ACTION_REFUND_USE = 'refund_use'
    ACTION_ADJUST = 'adjust'
    ACTION_FREEZE = 'freeze'
    ACTION_UNFREEZE = 'unfreeze'
    ACTION_RENEW = 'renew'
    ACTION_CANCEL = 'cancel'
    ACTION_REACTIVATE = 'reactivate'
    ACTION_CHOICES = [
        (ACTION_PURCHASE, 'شراء'),
        (ACTION_USE, 'استخدام في جلسة'),
        (ACTION_REFUND_USE, 'إرجاع استخدام'),
        (ACTION_ADJUST, 'تعديل يدوي'),
        (ACTION_FREEZE, 'تجميد'),
        (ACTION_UNFREEZE, 'إلغاء التجميد'),
        (ACTION_RENEW, 'تجديد'),
        (ACTION_CANCEL, 'إيقاف'),
        (ACTION_REACTIVATE, 'إعادة تفعيل'),
    ]

    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name='logs')
    action = models.CharField(max_length=12, choices=ACTION_CHOICES)
    minutes_delta = models.IntegerField(default=0, verbose_name="تغيّر الدقائق المستخدمة")
    days_delta = models.IntegerField(default=0, verbose_name="تغيّر أيام الصلاحية")
    note = models.CharField(max_length=255, blank=True, default='')
    session = models.ForeignKey('Session', on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='subscription_logs')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']


class Session(models.Model):
    STATUS_ACTIVE = 'active'
    STATUS_PAUSED = 'paused'
    STATUS_CHECKOUT = 'checkout'   # time is on the invoice, waiting for payment
    STATUS_CLOSED = 'closed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_CHOICES = [
        (STATUS_ACTIVE, 'جارية'),
        (STATUS_PAUSED, 'متوقفة مؤقتاً'),
        (STATUS_CHECKOUT, 'بانتظار الدفع'),
        (STATUS_CLOSED, 'منتهية'),
        (STATUS_CANCELLED, 'ملغاة'),
    ]
    OPEN_STATUSES = (STATUS_ACTIVE, STATUS_PAUSED, STATUS_CHECKOUT)
    RUNNING_STATUSES = (STATUS_ACTIVE, STATUS_PAUSED)

    branch = models.ForeignKey('products.Warehouse', on_delete=models.PROTECT,
                               related_name='workspace_sessions', verbose_name="الفرع")
    space = models.ForeignKey(Space, on_delete=models.PROTECT, related_name='sessions',
                              verbose_name="المساحة الحالية")
    customer = models.ForeignKey('crm.Customer', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='workspace_sessions', verbose_name="العميل")
    guest_name = models.CharField(max_length=120, blank=True, default='', verbose_name="اسم الزائر")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE,
                              db_index=True, verbose_name="الحالة")
    started_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="وقت الدخول")
    ended_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الخروج")
    order = models.OneToOneField('sales.Order', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='workspace_session', verbose_name="الفاتورة")
    subscription = models.ForeignKey(Subscription, on_delete=models.SET_NULL, null=True, blank=True,
                                     related_name='sessions', verbose_name="الاشتراك المستخدم")
    booking = models.OneToOneField('Booking', on_delete=models.SET_NULL, null=True, blank=True,
                                   related_name='session', verbose_name="الحجز")
    # People in the visit. For a space priced per person this follows the open seats; for a
    # space priced as a whole it is only informational (capacity check, reports).
    party_size = models.PositiveIntegerField(default=1, verbose_name="عدد الأفراد")
    # How long the person said they would stay (optional). It only drives the "time is
    # nearly up / time is over" warnings on the reception screens — the bill is always the
    # time actually spent.
    planned_minutes = models.PositiveIntegerField(null=True, blank=True, verbose_name="المدة المتوقعة (دقائق)")
    # Member cafe discount put on the invoice at checkout (removed again on re-open).
    cafe_discount_applied = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    # A discount code typed at the desk, and what it (plus the customer's own price break)
    # took off the time charge when the visit ended.
    discount_code = models.ForeignKey('DiscountCode', on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name='sessions', verbose_name="كود الخصم")
    time_discount_applied = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))
    # This visit used up one visit of a visits package.
    visit_consumed = models.BooleanField(default=False)
    # The visit's number within its shift (1, 2, 3… again with every new shift): the
    # number printed on the entry ticket and shown on screen. 0 on visits from before.
    shift_no = models.PositiveIntegerField(default=0, verbose_name="رقم الزيارة في الوردية")
    wifi_user = models.CharField(max_length=32, blank=True, default='', verbose_name="كود الواي فاي")
    wifi_password = models.CharField(max_length=32, blank=True, default='', verbose_name="باسورد الواي فاي")
    # Internet in bytes: what this visit may use (0 = no limit), what it has used, and how
    # much of that the router no longer remembers (see workspace/wifi.py).
    wifi_limit = models.BigIntegerField(default=0, verbose_name="باقة الإنترنت (بايت)")
    # How many devices each person may have online with the code; the reception chooses it.
    wifi_devices = models.PositiveSmallIntegerField(default=2, verbose_name="أجهزة الإنترنت لكل فرد")
    wifi_used = models.BigIntegerField(default=0, verbose_name="استهلاك الإنترنت (بايت)")
    wifi_base = models.BigIntegerField(default=0)
    # Filled at checkout.
    billed_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق محسوبة")
    covered_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق مغطاة بالاشتراك")
    time_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                      verbose_name="قيمة الوقت")
    # Set when checkout used a hand-entered leave time (forgotten checkout).
    end_overridden = models.BooleanField(default=False, verbose_name="وقت خروج معدّل يدوياً")
    end_override_reason = models.CharField(max_length=200, blank=True, default='')
    notes = models.CharField(max_length=255, blank=True, default='', verbose_name="ملاحظات")
    opened_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    closed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        verbose_name = "جلسة"
        verbose_name_plural = "الجلسات"
        ordering = ['-started_at']
        indexes = [models.Index(fields=['branch', 'status']),
                   models.Index(fields=['customer', '-started_at'])]

    def __str__(self):
        return f"جلسة #{self.pk} — {self.display_name}"

    @property
    def planned_end(self):
        """When this visit is expected to end, or None for an open-ended one: the planned
        length if one was given (or extended), otherwise the end of the booking it came from."""
        if self.planned_minutes:
            return self.started_at + timedelta(minutes=self.planned_minutes)
        booking = self.booking if self.booking_id else None
        if booking is not None and booking.end_at > self.started_at:
            return booking.end_at
        return None

    @property
    def number(self):
        """The visit number staff see and the ticket shows."""
        return self.shift_no or self.pk

    @property
    def display_name(self):
        if self.customer_id:
            return ('%s %s' % (self.customer.first_name or '', self.customer.last_name or '')).strip() or str(self.customer)
        return self.guest_name or 'زائر'

    @property
    def is_open(self):
        return self.status in self.OPEN_STATUSES

    @property
    def is_running(self):
        return self.status in self.RUNNING_STATUSES

    @property
    def people_count(self):
        return self.seats.filter(left_at__isnull=True).count()


class SessionSegment(models.Model):
    """A stretch of a visit spent in one space at one rate. Pauses are the gaps between
    segments; a move closes one segment and opens another in the new space."""
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='segments')
    space = models.ForeignKey(Space, on_delete=models.PROTECT, related_name='+')
    # Pricing is snapshotted so later price edits never re-price a visit in progress.
    pricing_mode = models.CharField(max_length=12, choices=Space.PRICING_CHOICES)
    hourly_rate = models.DecimalField(max_digits=10, decimal_places=2)
    day_rate = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['started_at', 'id']


class SessionPause(models.Model):
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='pauses')
    started_at = models.DateTimeField()
    ended_at = models.DateTimeField(null=True, blank=True)
    reason = models.CharField(max_length=200, verbose_name="سبب الإيقاف")
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')

    class Meta:
        ordering = ['started_at', 'id']


class SessionSeat(models.Model):
    """One person in a visit. For a space priced as a whole there is a single seat that
    stands for the space itself."""
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='seats')
    label = models.CharField(max_length=80, blank=True, default='', verbose_name="الاسم")
    joined_at = models.DateTimeField()
    left_at = models.DateTimeField(null=True, blank=True)
    # True for the seat the session's subscription pays for.
    uses_subscription = models.BooleanField(default=False)
    billed = models.BooleanField(default=False, verbose_name="تمت إضافته للفاتورة")
    billed_minutes = models.PositiveIntegerField(default=0)
    covered_minutes = models.PositiveIntegerField(default=0)
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'))

    class Meta:
        ordering = ['joined_at', 'id']


class SessionLine(models.Model):
    """Marks an invoice line as a workspace time charge (so it can be rebuilt on re-open and
    is protected from being voided like a cafe item)."""
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='lines')
    order_item = models.OneToOneField('sales.OrderItem', on_delete=models.CASCADE,
                                      related_name='workspace_line')
    # Lines added when someone leaves early stay put if the visit is later re-opened.
    is_early_leave = models.BooleanField(default=False)


class SessionDeposit(models.Model):
    """Money taken during a visit that is still going on ("pay 200 now, we are staying").
    Each one is its own small paid invoice, so the cash drawer, the shift and the books see
    the money the moment it is received; the visit's final bill is reduced by the same
    amount at checkout. It only counts once its invoice has actually been paid."""
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='deposits')
    order = models.OneToOneField('sales.Order', on_delete=models.CASCADE, related_name='workspace_deposit')
    amount = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="المبلغ المدفوع")
    # The same amount before tax — what comes off the final bill's subtotal.
    net = models.DecimalField(max_digits=10, decimal_places=2)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['id']

    @property
    def is_paid(self):
        return not self.order.is_open and self.order.close_type != ''


class DiscountCode(models.Model):
    """A code the customer says at the desk for money off the time charge of a visit."""
    code = models.CharField(max_length=30, unique=True, verbose_name="الكود")
    description = models.CharField(max_length=150, blank=True, default='', verbose_name="الوصف")
    percent = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'),
                                  verbose_name="نسبة الخصم %")
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                 verbose_name="أو مبلغ ثابت")
    valid_from = models.DateField(null=True, blank=True, verbose_name="يبدأ من")
    valid_to = models.DateField(null=True, blank=True, verbose_name="ينتهي في")
    max_uses = models.PositiveIntegerField(null=True, blank=True, verbose_name="أقصى عدد مرات")
    used_count = models.PositiveIntegerField(default=0, verbose_name="مرات الاستخدام")
    is_active = models.BooleanField(default=True, verbose_name="مفعّل")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "كود خصم"
        verbose_name_plural = "أكواد الخصم"
        ordering = ['-created_at']

    def __str__(self):
        return self.code

    @property
    def problem(self):
        """Why the code cannot be used right now ('' = it can)."""
        today = timezone.localdate()
        if not self.is_active:
            return 'الكود موقوف.'
        if self.valid_from and today < self.valid_from:
            return 'الكود لم يبدأ بعد.'
        if self.valid_to and today > self.valid_to:
            return 'الكود انتهت صلاحيته.'
        if self.max_uses is not None and self.used_count >= self.max_uses:
            return 'الكود استُخدم العدد المسموح.'
        return ''

    @property
    def label(self):
        if self.percent > 0:
            return ('%f' % self.percent).rstrip('0').rstrip('.') + '%'
        return ('%f' % self.amount).rstrip('0').rstrip('.') + ' ج.م'

    def discount_on(self, base):
        base = Decimal(base or 0)
        if self.percent > 0:
            off = base * self.percent / Decimal('100')
        else:
            off = self.amount
        return max(Decimal('0.00'), min(off, base)).quantize(Decimal('0.01'))


class SessionEvent(models.Model):
    """Timeline of what happened in a visit (shown on the session page and in history)."""
    KIND_CHOICES = [
        ('checkin', 'دخول'), ('pause', 'إيقاف مؤقت'), ('resume', 'استئناف'),
        ('move', 'نقل'), ('join', 'انضمام فرد'), ('leave', 'خروج فرد'),
        ('checkout', 'إنهاء'), ('reopen', 'إعادة فتح'), ('close', 'دفع وإغلاق'),
        ('cancel', 'إلغاء'), ('note', 'ملاحظة'),
    ]
    session = models.ForeignKey(Session, on_delete=models.CASCADE, related_name='events')
    kind = models.CharField(max_length=10, choices=KIND_CHOICES)
    detail = models.CharField(max_length=255, blank=True, default='')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at', 'id']


class Booking(models.Model):
    STATUS_BOOKED = 'booked'
    STATUS_CHECKED_IN = 'checked_in'
    STATUS_COMPLETED = 'completed'
    STATUS_CANCELLED = 'cancelled'
    STATUS_NO_SHOW = 'no_show'
    STATUS_CHOICES = [
        (STATUS_BOOKED, 'محجوز'),
        (STATUS_CHECKED_IN, 'تم الحضور'),
        (STATUS_COMPLETED, 'مكتمل'),
        (STATUS_CANCELLED, 'ملغي'),
        (STATUS_NO_SHOW, 'لم يحضر'),
    ]
    # Statuses that hold the space and therefore block other bookings.
    HOLDING_STATUSES = (STATUS_BOOKED, STATUS_CHECKED_IN)

    space = models.ForeignKey(Space, on_delete=models.PROTECT, related_name='bookings',
                              verbose_name="المساحة")
    customer = models.ForeignKey('crm.Customer', on_delete=models.SET_NULL, null=True, blank=True,
                                 related_name='workspace_bookings', verbose_name="العميل")
    contact_name = models.CharField(max_length=120, blank=True, default='', verbose_name="الاسم")
    contact_phone = models.CharField(max_length=30, blank=True, default='', verbose_name="الهاتف")
    title = models.CharField(max_length=150, blank=True, default='', verbose_name="عنوان الحجز")
    start_at = models.DateTimeField(db_index=True, verbose_name="من")
    end_at = models.DateTimeField(db_index=True, verbose_name="إلى")
    people_count = models.PositiveIntegerField(default=1, verbose_name="عدد الأفراد")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_BOOKED,
                              db_index=True, verbose_name="الحالة")
    notes = models.CharField(max_length=255, blank=True, default='', verbose_name="ملاحظات")
    # False = «معلق»: the slot is held but the customer has not confirmed yet.
    is_confirmed = models.BooleanField(default=True, verbose_name="مؤكد")
    # Money taken in advance (عربون). It is a small paid invoice of its own, and comes off
    # the visit's bill when the customer arrives.
    deposit_amount = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                         verbose_name="العربون")
    deposit_order = models.OneToOneField('sales.Order', on_delete=models.SET_NULL, null=True, blank=True,
                                         related_name='workspace_booking_deposit')
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    cancelled_reason = models.CharField(max_length=200, blank=True, default='')

    class Meta:
        verbose_name = "حجز"
        verbose_name_plural = "الحجوزات"
        ordering = ['start_at']
        indexes = [models.Index(fields=['space', 'start_at', 'end_at'])]

    def __str__(self):
        return f"{self.space} — {self.start_at:%Y-%m-%d %H:%M}"

    @property
    def display_name(self):
        if self.customer_id:
            return ('%s %s' % (self.customer.first_name or '', self.customer.last_name or '')).strip() or str(self.customer)
        return self.contact_name or self.title or 'حجز'

    @property
    def is_holding(self):
        return self.status in self.HOLDING_STATUSES

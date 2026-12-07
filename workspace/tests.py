"""Tests for workspace time billing and the visit / booking / subscription rules."""
from datetime import datetime, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from crm.models import Customer
from financial.models import DailyShift
from products.models import Warehouse
from sales.models import Order

from . import billing, services
from .billing import Rules, Segment
from .models import Booking, Plan, Session, Space, Subscription, SubscriptionLog
from .services import WorkspaceError

T0 = datetime(2026, 1, 10, 10, 0, tzinfo=dt_timezone.utc)


def at(minutes):
    return T0 + timedelta(minutes=minutes)


def seg(start, end, rate='40', per_person=True, day_rate=None, space_type='open_space', name='Open'):
    return Segment(at(start), at(end), per_person, Decimal(rate),
                   None if day_rate is None else Decimal(day_rate), space_type, name)


RULES = Rules(rounding_minutes=15, grace_minutes=5, min_minutes=30)
EXACT = Rules(rounding_minutes=1, grace_minutes=0, min_minutes=0)


class RoundingTests(SimpleTestCase):
    def test_rounds_up_to_step(self):
        self.assertEqual(billing.round_minutes(61 + 5, RULES), 75)   # 66 → past grace → 75
        self.assertEqual(billing.round_minutes(52, RULES), 60)
        self.assertEqual(billing.round_minutes(46, RULES), 45)   # 1 min over a step is within grace

    def test_grace_forgives_small_overrun(self):
        self.assertEqual(billing.round_minutes(65, RULES), 60)
        self.assertEqual(billing.round_minutes(60, RULES), 60)

    def test_grace_never_makes_a_short_visit_free(self):
        self.assertEqual(billing.round_minutes(3, Rules(15, 5, 0)), 15)

    def test_minimum(self):
        self.assertEqual(billing.round_minutes(10, RULES), 30)
        self.assertEqual(billing.round_minutes(10, RULES, apply_minimum=False), 15)

    def test_exact_minutes(self):
        self.assertEqual(billing.round_minutes(47, EXACT), 47)

    def test_zero(self):
        self.assertEqual(billing.round_minutes(0, RULES), 0)


class SeatChargeTests(SimpleTestCase):
    def test_simple_hourly(self):
        c = billing.compute_seat_charge(at(0), at(120), [seg(0, 120)], RULES)
        self.assertEqual(c.billed_minutes, 120)
        self.assertEqual(c.amount, Decimal('80.00'))

    def test_pause_gap_is_not_charged(self):
        # 60 min, 30 min pause, 60 min
        c = billing.compute_seat_charge(at(0), at(150), [seg(0, 60), seg(90, 150)], RULES)
        self.assertEqual(c.raw_minutes, 120)
        self.assertEqual(c.amount, Decimal('80.00'))

    def test_late_joiner_only_pays_own_time(self):
        c = billing.compute_seat_charge(at(60), at(120), [seg(0, 120)], RULES)
        self.assertEqual(c.amount, Decimal('40.00'))

    def test_daily_cap(self):
        c = billing.compute_seat_charge(at(0), at(600), [seg(0, 600, day_rate='150')], RULES)
        self.assertEqual(c.amount, Decimal('150.00'))
        self.assertTrue(c.parts[0].capped)

    def test_move_between_rates_rounds_once(self):
        # 50 min open space @40 then 50 min meeting room @100 (flat), main seat
        segments = [seg(0, 50), seg(50, 100, rate='100', per_person=False, space_type='meeting_room', name='Room')]
        c = billing.compute_seat_charge(at(0), at(100), segments, RULES)
        self.assertEqual(c.raw_minutes, 100)
        self.assertEqual(c.billed_minutes, 105)                       # one rounding for the visit
        self.assertEqual(c.parts[0].billed_minutes, 50)
        self.assertEqual(c.parts[1].billed_minutes, 55)               # difference lands on the last part
        self.assertEqual(c.amount, billing.price(50, 40) + billing.price(55, 100))

    def test_pauses_and_moves_do_not_add_minutes(self):
        # 120 minutes cut into four pieces by a pause and a six-second stop in a room:
        # still 120 minutes, and the room is not billed for a started minute.
        room = dict(rate='200', per_person=False, space_type='meeting_room', name='Room')
        segments = [seg(0, 30.2), seg(30.2, 30.4), seg(30.4, 30.5, **room), seg(30.5, 120)]
        c = billing.compute_seat_charge(at(0), at(120), segments, RULES)
        self.assertEqual(c.raw_minutes, 120)
        self.assertEqual(len(c.parts), 1)
        self.assertEqual(c.amount, Decimal('80.00'))

    def test_grace_comes_off_the_end_of_the_visit(self):
        # 61 min open space then 2 min in a room = 63 → 60 by the grace rule. The three
        # forgiven minutes are the last three, so the room costs nothing.
        room = dict(rate='100', per_person=False, space_type='meeting_room', name='Room')
        c = billing.compute_seat_charge(at(0), at(63), [seg(0, 61), seg(61, 63, **room)], RULES)
        self.assertEqual(c.billed_minutes, 60)
        self.assertEqual([p.billed_minutes for p in c.parts], [60, 0])
        self.assertEqual(c.amount, Decimal('40.00'))

    def test_room_charged_once_not_per_person(self):
        segments = [seg(0, 60, rate='100', per_person=False, space_type='meeting_room')]
        main = billing.compute_seat_charge(at(0), at(60), segments, RULES, include_flat=True)
        other = billing.compute_seat_charge(at(0), at(60), segments, RULES, include_flat=False)
        self.assertEqual(main.amount, Decimal('100.00'))
        self.assertEqual(other.amount, Decimal('0.00'))

    def test_subscription_covers_everything(self):
        c = billing.compute_seat_charge(at(0), at(47), [seg(0, 47)], RULES, coverage_minutes=600)
        self.assertEqual(c.covered_minutes, 47)       # by the minute, never rounded up
        self.assertEqual(c.billed_minutes, 0)
        self.assertEqual(c.amount, Decimal('0.00'))

    def test_subscription_unlimited(self):
        c = billing.compute_seat_charge(at(0), at(500), [seg(0, 500)], RULES, coverage_minutes=None)
        self.assertEqual(c.covered_minutes, 500)
        self.assertEqual(c.amount, Decimal('0.00'))

    def test_subscription_runs_out_midway(self):
        # 120 min visit, 30 min left on the package → 90 charged (no minimum on the remainder)
        c = billing.compute_seat_charge(at(0), at(120), [seg(0, 120)], RULES, coverage_minutes=30)
        self.assertEqual(c.covered_minutes, 30)
        self.assertEqual(c.billed_minutes, 90)
        self.assertEqual(c.amount, Decimal('60.00'))

    def test_subscription_wrong_space_type(self):
        segments = [seg(0, 60, rate='100', per_person=False, space_type='meeting_room')]
        c = billing.compute_seat_charge(at(0), at(60), segments, RULES,
                                        coverage_minutes=600, covered_types=['open_space'])
        self.assertEqual(c.covered_minutes, 0)
        self.assertEqual(c.amount, Decimal('100.00'))


class WorkspaceDbTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user('reception', password='x')
        cls.branch = Warehouse.objects.create(name='Main')
        DailyShift.objects.create(employee=cls.user)
        cls.open_space = Space.objects.create(branch=cls.branch, name='Open', space_type=Space.TYPE_OPEN,
                                              capacity=3, pricing_mode=Space.PRICING_PER_PERSON,
                                              hourly_rate=Decimal('40'), day_rate=Decimal('150'))
        cls.room = Space.objects.create(branch=cls.branch, name='Room A', space_type=Space.TYPE_MEETING,
                                        capacity=6, pricing_mode=Space.PRICING_FLAT,
                                        hourly_rate=Decimal('100'), is_bookable=True)
        cls.customer = Customer.objects.create(first_name='Mona', last_name='Ali', phone='01000000001')
        cls.plan = Plan.objects.create(name='10 hours', plan_type=Plan.TYPE_PACKAGE, price=Decimal('300'),
                                       included_hours=Decimal('10'), validity_days=30,
                                       cafe_discount_percent=Decimal('10'))

    def clock(self, minutes):
        """Patch 'now' used by the services to T0 + minutes."""
        return mock.patch.object(timezone, 'now', return_value=at(minutes))


class VisitFlowTests(WorkspaceDbTestCase):
    def test_check_in_opens_one_invoice(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, people=2)
        self.assertEqual(s.status, Session.STATUS_ACTIVE)
        self.assertEqual(s.seats.count(), 2)
        self.assertTrue(s.order.is_open)
        self.assertEqual(s.order.order_type, Order.ORDER_TYPE_WORKSPACE)
        self.assertEqual(s.order.customer, self.customer)

    def test_capacity_is_enforced(self):
        with self.clock(0):
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, people=2)
            with self.assertRaises(WorkspaceError):
                services.check_in(branch=self.branch, space=self.open_space, user=self.user, people=2)

    def test_room_cannot_be_double_occupied(self):
        with self.clock(0):
            services.check_in(branch=self.branch, space=self.room, user=self.user, people=4)
            with self.assertRaises(WorkspaceError):
                services.check_in(branch=self.branch, space=self.room, user=self.user, people=2)

    def test_customer_cannot_have_two_open_visits(self):
        with self.clock(0):
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, customer=self.customer)
            with self.assertRaises(WorkspaceError):
                services.check_in(branch=self.branch, space=self.room, user=self.user, customer=self.customer)

    def test_time_is_logged_as_a_sale_for_the_reports(self):
        # Dashboard revenue and the sales reports are built from sale movements, so a time
        # line must log one — and must take it away again if the visit is re-opened.
        from products.models import StockTransaction
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, people=2)
        with self.clock(120):
            s = services.checkout(s, self.user)
        sales = StockTransaction.objects.filter(reference_number=str(s.order_id), transaction_type='OUT')
        self.assertEqual(sum(t.total_price for t in sales), Decimal('160.00'))
        self.assertEqual(sales.first().product.stock_quantity, 0)     # a service holds no stock
        with self.clock(121):
            services.reopen(s, self.user)
        self.assertFalse(sales.all().exists())                        # fresh query, not the cached rows

    def test_plan_sale_is_logged_as_a_sale_for_the_reports(self):
        from products.models import StockTransaction
        plan = Plan.objects.create(name='باقة للتقرير', price=Decimal('450'), included_hours=Decimal('20'))
        with self.clock(0):
            sub, order = services.sell_plan(customer=self.customer, plan=plan, user=self.user, branch=self.branch)
        sales = StockTransaction.objects.filter(reference_number=str(order.pk), transaction_type='OUT')
        self.assertEqual(sum(t.total_price for t in sales), Decimal('450.00'))

    def test_checkout_puts_time_on_the_invoice(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, people=2)
        with self.clock(120):
            s = services.checkout(s, self.user)
        self.assertEqual(s.status, Session.STATUS_CHECKOUT)
        self.assertEqual(s.time_amount, Decimal('160.00'))           # 2 people × 2 h × 40
        items = list(s.order.items.all())
        self.assertEqual(len(items), 1)                              # one line, quantity = people
        self.assertEqual(items[0].quantity, Decimal('2'))
        self.assertEqual(items[0].price, Decimal('80.00'))
        s.order.refresh_from_db()
        self.assertEqual(s.order.subtotal_amount, Decimal('160.00'))
        self.assertEqual(s.order.service_charge, Decimal('0'))       # no service charge on visits

    def test_pause_is_not_charged_and_needs_a_reason(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(60):
            with self.assertRaises(WorkspaceError):
                services.pause(s, self.user, '  ')
            services.pause(s, self.user, 'صلاة')
        with self.clock(90):
            services.resume(s, self.user)
        with self.clock(150):
            s = services.checkout(s, self.user)
        self.assertEqual(s.billed_minutes, 120)
        self.assertEqual(s.time_amount, Decimal('80.00'))

    def test_move_to_room_charges_each_part_at_its_own_rate(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(60):
            services.move(s, self.room, self.user)
        with self.clock(120):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('140.00'))           # 40 + 100
        self.assertEqual(s.order.items.count(), 2)

    def test_early_leaver_is_billed_at_once_and_group_continues(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, people=2)
        with self.clock(60):
            services.leave_seat(s, s.seats.last(), self.user)
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_ACTIVE)
        self.assertEqual(s.order.items.count(), 1)
        self.assertEqual(s.order.items.first().price, Decimal('40.00'))
        with self.clock(180):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('160.00'))           # 40 (left at 1h) + 120 (3h)

    def test_forgotten_checkout_uses_manual_end_time(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(900):
            with self.assertRaises(WorkspaceError):                  # reason is mandatory
                services.checkout(s, self.user, ended_at=at(120))
            s = services.checkout(s, self.user, ended_at=at(120), reason='نسي تسجيل الخروج')
        self.assertTrue(s.end_overridden)
        self.assertEqual(s.time_amount, Decimal('80.00'))

    def test_reopen_removes_time_lines_and_does_not_charge_the_gap(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(60):
            s = services.checkout(s, self.user)
        with self.clock(90):
            s = services.reopen(s, self.user)
        self.assertEqual(s.status, Session.STATUS_ACTIVE)
        self.assertEqual(s.order.items.count(), 0)
        with self.clock(150):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('80.00'))            # 60 + 60, gap free

    def test_paying_the_invoice_closes_the_visit(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(60):
            s = services.checkout(s, self.user)
        order = s.order
        order.is_open = False
        order.is_completed = True
        order.save()
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_CLOSED)

    def test_cancel_only_with_an_empty_invoice(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user)
        with self.clock(2):
            s = services.cancel(s, self.user, 'خطأ في الإدخال')
        self.assertEqual(s.status, Session.STATUS_CANCELLED)
        s.order.refresh_from_db()
        self.assertEqual(s.order.status, Order.STATUS_VOID)


class SubscriptionTests(WorkspaceDbTestCase):
    def _sell(self):
        sub, order = services.sell_plan(customer=self.customer, plan=self.plan, user=self.user, branch=self.branch)
        return sub, order

    def test_selling_a_plan_creates_an_invoice_line(self):
        sub, order = self._sell()
        self.assertEqual(sub.minutes_total, 600)
        self.assertTrue(order.is_open)
        self.assertEqual(order.subtotal_amount, Decimal('300.00'))
        self.assertEqual(sub.logs.first().action, SubscriptionLog.ACTION_PURCHASE)

    def test_visit_consumes_package_minutes_and_member_gets_cafe_discount(self):
        with self.clock(0):
            sub, _ = self._sell()
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, subscription=sub)
            # a cafe item on the same invoice
            services._add_invoice_line(s.order, services._service_product('T-COFFEE', 'Coffee'), 1, Decimal('50'))
        with self.clock(47):
            s = services.checkout(s, self.user)
        sub.refresh_from_db()
        self.assertEqual(sub.minutes_used, 47)
        self.assertEqual(s.time_amount, Decimal('0.00'))
        self.assertEqual(s.cafe_discount_applied, Decimal('5.00'))   # 10% of the coffee
        s.order.refresh_from_db()
        self.assertEqual(s.order.discount, Decimal('5.00'))

    def test_reopen_gives_the_minutes_back(self):
        with self.clock(0):
            sub, _ = self._sell()
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, subscription=sub)
        with self.clock(60):
            s = services.checkout(s, self.user)
        with self.clock(61):
            services.reopen(s, self.user)
        sub.refresh_from_db()
        self.assertEqual(sub.minutes_used, 0)

    def test_freeze_extends_expiry_by_days_frozen(self):
        sub, _ = self._sell()
        end = sub.end_date
        services.freeze_subscription(sub, self.user, 'سفر')
        sub.refresh_from_db()
        self.assertFalse(sub.is_usable)
        with mock.patch.object(timezone, 'localdate', return_value=sub.frozen_at + timedelta(days=5)):
            services.unfreeze_subscription(sub, self.user)
        sub.refresh_from_db()
        self.assertEqual(sub.end_date, end + timedelta(days=5))
        self.assertEqual(sub.status, Subscription.STATUS_ACTIVE)

    def test_manual_adjust_requires_a_note_and_is_logged(self):
        sub, _ = self._sell()
        with self.assertRaises(WorkspaceError):
            services.adjust_subscription(sub, self.user, minutes_delta=60)
        services.adjust_subscription(sub, self.user, minutes_delta=60, note='تصحيح')
        sub.refresh_from_db()
        self.assertEqual(sub.minutes_used, 60)
        self.assertEqual(sub.logs.first().action, SubscriptionLog.ACTION_ADJUST)

    def test_cancelled_subscription_cannot_be_used(self):
        sub, _ = self._sell()
        services.cancel_subscription(sub, self.user, 'طلب العميل')
        sub.refresh_from_db()
        with self.clock(0):
            with self.assertRaises(WorkspaceError):
                services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, subscription=sub)

    def test_renew_starts_after_the_current_one(self):
        sub, _ = self._sell()
        new, _ = services.renew_subscription(sub, self.user, self.branch)
        self.assertEqual(new.start_date, sub.end_date + timedelta(days=1))


class BookingTests(WorkspaceDbTestCase):
    def _book(self, start_h, end_h, **kw):
        base = timezone.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        return services.create_booking(space=kw.pop('space', self.room), user=self.user,
                                       start_at=base + timedelta(hours=start_h),
                                       end_at=base + timedelta(hours=end_h), **kw)

    def test_overlapping_booking_is_rejected(self):
        self._book(1, 3)
        with self.assertRaises(WorkspaceError):
            self._book(2, 4)
        with self.assertRaises(WorkspaceError):
            self._book(0, 2)

    def test_back_to_back_bookings_are_allowed(self):
        self._book(1, 3)
        self._book(3, 5)
        self.assertEqual(Booking.objects.count(), 2)

    def test_cancelled_booking_frees_the_slot(self):
        b = self._book(1, 3)
        services.cancel_booking(b, self.user, 'اعتذر')
        self._book(1, 3)

    def test_only_bookable_spaces(self):
        self.open_space.is_bookable = False
        self.open_space.save(update_fields=['is_bookable'])
        with self.assertRaises(WorkspaceError):
            self._book(1, 2, space=self.open_space)

    def test_shared_space_is_booked_by_seats_not_as_a_whole(self):
        # Open space has 3 seats: bookings may overlap until the seats run out.
        self._book(1, 3, space=self.open_space, contact_name='Ali', people=2)
        self._book(2, 4, space=self.open_space, contact_name='Sara', people=1)
        with self.assertRaises(WorkspaceError):
            self._book(2, 3, space=self.open_space, contact_name='Omar', people=1)   # 2 + 1 already there
        self._book(3, 5, space=self.open_space, contact_name='Omar', people=2)       # Ali has left by then
        self.assertEqual(Booking.objects.filter(space=self.open_space).count(), 3)

    def test_walk_in_cannot_take_a_seat_that_is_booked_now(self):
        now = timezone.now()
        held = Booking.objects.create(space=self.open_space, start_at=now - timedelta(minutes=10),
                                      end_at=now + timedelta(hours=1), contact_name='Team', people_count=2)
        services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Walk-in 1')
        with self.assertRaises(WorkspaceError):   # 1 inside + 2 reserved = full
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Walk-in 2')
        # The people who booked can always come in on their own booking…
        s = services.check_in_booking(held, self.user, self.branch)
        self.assertEqual(s.seats.count(), 2)

    def test_no_show_frees_the_reserved_seats(self):
        now = timezone.now()
        held = Booking.objects.create(space=self.open_space, start_at=now - timedelta(minutes=10),
                                      end_at=now + timedelta(hours=1), contact_name='Team', people_count=3)
        with self.assertRaises(WorkspaceError):
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Walk-in')
        services.cancel_booking(held, self.user, no_show=True)
        services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Walk-in')

    def test_capacity(self):
        with self.assertRaises(WorkspaceError):
            self._book(1, 2, people=20)

    def test_walk_in_blocked_while_room_is_booked_now(self):
        now = timezone.now()
        Booking.objects.create(space=self.room, start_at=now - timedelta(minutes=10),
                               end_at=now + timedelta(hours=1), contact_name='Team')
        with self.assertRaises(WorkspaceError):
            services.check_in(branch=self.branch, space=self.room, user=self.user, people=2)

    def test_booking_check_in_links_the_visit(self):
        now = timezone.now()
        b = Booking.objects.create(space=self.room, start_at=now - timedelta(minutes=5),
                                   end_at=now + timedelta(hours=1), contact_name='Team', people_count=3)
        s = services.check_in_booking(b, self.user, self.branch)
        b.refresh_from_db()
        self.assertEqual(b.status, Booking.STATUS_CHECKED_IN)
        self.assertEqual(s.booking, b)
        self.assertEqual(s.party_size, 3)

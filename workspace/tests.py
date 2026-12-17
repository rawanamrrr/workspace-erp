"""Tests for workspace time billing and the visit / booking / subscription rules."""
import json
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.urls import reverse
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

    def test_invoice_shows_exactly_how_long_they_stayed(self):
        from django.test import Client
        boss = User.objects.create_superuser('boss2', '', 'x')
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Ali')
        with self.clock(107):                       # 1 hour 47 minutes
            s = services.checkout(s, self.user)
        c = Client(SERVER_NAME='localhost')
        c.force_login(boss)
        for style in ('thermal', 'a4'):
            html = c.get('/sales/invoice/%d/?style=%s' % (s.order_id, style)).content.decode()
            self.assertIn('1:47 س', html, style)
            self.assertNotIn('قعد', html, style)
            self.assertNotIn('محسوب', html, style)

    def test_special_rates_reach_reception(self):
        import datetime as _d
        from workspace.models import SpaceRate
        now = timezone.localtime()
        start = (now - _d.timedelta(hours=1)).time().replace(second=0, microsecond=0)
        end = (now + _d.timedelta(hours=1)).time().replace(second=0, microsecond=0)
        SpaceRate.objects.create(space=self.open_space, start_time=start, end_time=end, hourly_rate=Decimal('99'))
        self.assertEqual(services.rate_at(self.open_space), Decimal('99'))
        self.assertEqual(services.rates_for_screen(self.open_space)[0]['rate'], 99.0)

    def test_space_types_can_be_added_and_deleted(self):
        import json as _json
        from django.test import Client
        boss = User.objects.create_superuser('boss4', '', 'x')
        c = Client(SERVER_NAME='localhost')
        c.force_login(boss)
        used = {self.open_space.space_type, self.room.space_type}
        keep = [{'key': k, 'name': n, 'per_person': k in Space.per_person_types()} for k, n in Space.type_choices() if k in used]
        # drop the unused built-ins, add a new one charged per person
        c.post('/workspace/spaces/', {'action': 'type_names', 'types': _json.dumps(keep + [{'key': '', 'name': 'كابينة', 'per_person': True}])})
        names = dict(Space.type_choices())
        self.assertEqual(len(names), len(keep) + 1)
        new_key = [k for k, n in names.items() if n == 'كابينة'][0]
        self.assertIn(new_key, Space.per_person_types())
        # a place of the new type, priced per person by default
        c.post('/workspace/spaces/', {'action': 'save', 'name': 'Booth 1', 'space_type': new_key, 'capacity': '2', 'hourly_rate': '25'})
        booth = Space.objects.get(name='Booth 1')
        self.assertEqual((booth.space_type, booth.pricing_mode, booth.get_space_type_display()), (new_key, Space.PRICING_PER_PERSON, 'كابينة'))
        # a type with places on it can't be deleted
        c.post('/workspace/spaces/', {'action': 'type_names', 'types': _json.dumps(keep)})
        self.assertIn(new_key, dict(Space.type_choices()))
        # its invoice line is named after it
        from workspace.services import time_product
        self.assertEqual(time_product(new_key).name, 'وقت — كابينة')

    def test_space_type_names_can_be_changed_from_settings(self):
        from settings.models import SystemPolicy

        def set_policy(key, value):
            row, _ = SystemPolicy.objects.get_or_create(pk=1)
            row.values = dict(row.values or {}, **{key: value})
            row.save()
        set_policy('workspace.type_name.dedicated_desk', 'مكتب مخصص')
        self.assertIn(('dedicated_desk', 'مكتب مخصص'), Space.type_choices())
        self.assertEqual(self.open_space.get_space_type_display(), 'مساحة مشتركة')   # untouched name stays
        set_policy('workspace.type_name.open_space', 'أوبن سبيس')
        self.assertEqual(Space.objects.get(pk=self.open_space.pk).get_space_type_display(), 'أوبن سبيس')

    def test_working_hours_set_on_the_spaces_page_shape_the_booking_screen(self):
        from django.test import Client
        boss = User.objects.create_superuser('boss3', '', 'x')
        c = Client(SERVER_NAME='localhost')
        c.force_login(boss)
        c.post('/workspace/spaces/', {'action': 'hours', 'open_hour': '9', 'close_hour': '23'})
        html = c.get('/workspace/bookings/').content.decode()
        self.assertIn('"first_hour": 9', html)
        self.assertIn('"last_hour": 23', html)
        c.post('/workspace/spaces/', {'action': 'hours', 'open_hour': '20', 'close_hour': '10'})   # refused
        html = c.get('/workspace/bookings/').content.decode()
        self.assertIn('"first_hour": 9', html)

    def test_cafe_added_after_the_clock_stops_still_gets_the_member_discount(self):
        # the reception's bill window: «إنهاء وحساب» stops the clock first, then puts the
        # cafe items the person ordered on the invoice
        from django.test import Client
        from products.models import Product
        coffee = Product.objects.create(name='Latte', sku='T-LATTE', price_retail=Decimal('60'),
                                        cost_price=Decimal('10'))
        boss = User.objects.create_superuser('boss', '', 'x')
        with self.clock(0):
            sub, _ = self._sell()
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, subscription=sub)
        with self.clock(30):
            s = services.checkout(s, self.user)
        self.assertEqual(s.cafe_discount_applied, Decimal('0.00'))
        c = Client(SERVER_NAME='localhost')
        c.force_login(boss)
        r = c.post('/restaurant/waiter/order/%d/add-items/' % s.order_id,
                   data='{"items": [{"product_id": %d, "quantity": 2}]}' % coffee.pk,
                   content_type='application/json', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(r.json()['status'], 'ok', r.content)
        s.refresh_from_db(); s.order.refresh_from_db()
        self.assertEqual(s.cafe_discount_applied, Decimal('12.00'))   # 10% of 2 × 60
        self.assertEqual(s.order.discount, Decimal('12.00'))
        # more added: the discount follows; reopening takes exactly it off again
        c.post('/restaurant/waiter/order/%d/add-items/' % s.order_id,
               data='{"items": [{"product_id": %d, "quantity": 1}]}' % coffee.pk,
               content_type='application/json', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        s.refresh_from_db(); s.order.refresh_from_db()
        self.assertEqual(s.order.discount, Decimal('18.00'))
        with self.clock(31):
            s = services.reopen(s, self.user)
        s.order.refresh_from_db()
        self.assertEqual(s.order.discount, Decimal('0.00'))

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


class ReceptionScreenPermissionTests(WorkspaceDbTestCase):
    """The reception screen is both the walk-in screen and the booking screen, so either
    permission opens it — but each one only unlocks its own actions."""

    def _login(self, username, actions):
        user = User.objects.create_user(username, password='x')
        profile = user.profile
        profile.direct_permissions = {'workspace': actions}
        profile.onboarding_completed = True
        profile.save()
        self.client.force_login(user)
        return user

    def test_check_in_only_staff_can_open_it_but_not_book(self):
        self._login('desk', ['view', 'checkin'])
        page = self.client.get(reverse('workspace:bookings') + '?mode=later&date=2030-01-01')
        self.assertEqual(page.status_code, 200)
        self.assertFalse(page.context['can_book'])
        self.assertTrue(page.context['can_checkin'])
        # No booking permission: the screen stays on "today, now" whatever the URL asks.
        self.assertEqual(page.context['payload']['mode'], '')
        self.assertEqual(page.context['payload']['day'], page.context['payload']['today'])

        saved = self.client.post(reverse('workspace:booking_save'), data='{}',
                                 content_type='application/json')
        self.assertEqual(saved.status_code, 403)

    def test_booking_only_staff_can_open_it_but_not_check_in(self):
        self._login('planner', ['view', 'bookings'])
        page = self.client.get(reverse('workspace:bookings'))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context['can_book'])
        self.assertFalse(page.context['can_checkin'])

        started = self.client.post(reverse('workspace:check_in'), data='{}',
                                   content_type='application/json')
        self.assertEqual(started.status_code, 403)

    def test_staff_with_neither_permission_are_refused(self):
        self._login('viewer', ['view'])
        self.assertEqual(self.client.get(reverse('workspace:bookings')).status_code, 403)


class ExpectedEndTests(WorkspaceDbTestCase):
    """The optional "how long will you stay" on a visit: it drives the nearly-up / over
    warnings only, never the bill."""

    def _card(self, session, minutes):
        from . import views
        with self.clock(minutes):
            payload = views._board_payload(self.branch)
        return next(c for sp in payload['spaces'] for c in sp['sessions'] if c['id'] == session.pk)

    def test_open_ended_visit_has_no_countdown(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        self.assertIsNone(s.planned_end)
        card = self._card(s, 30)
        self.assertIsNone(card['left'])
        self.assertEqual(card['ends'], '')

    def test_planned_visit_counts_down_then_goes_over(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  guest_name='A', planned_minutes=60)
        self.assertEqual(s.planned_end, at(60))
        self.assertEqual(self._card(s, 20)['left'], 40 * 60)
        near = self._card(s, 55)
        self.assertLessEqual(near['left'], near['warn'])      # inside the warning window
        self.assertEqual(self._card(s, 75)['left'], -15 * 60)  # 15 minutes over

    def test_the_bill_ignores_the_planned_length(self):
        with self.clock(0):
            planned = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                        guest_name='A', planned_minutes=60)
            open_ended = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                           guest_name='B')
        with self.clock(150):
            self.assertEqual(services.preview(planned)['time_total'],
                             services.preview(open_ended)['time_total'])

    def test_extending_moves_the_end_from_the_plan_or_from_now_if_late(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  guest_name='A', planned_minutes=60)
        with self.clock(50):   # still inside the hour: 60 + 30
            services.extend_plan(s, self.user, 30)
        self.assertEqual(s.planned_end, at(90))
        with self.clock(120):  # already 30 minutes late: counted from now
            services.extend_plan(s, self.user, 30)
        self.assertEqual(s.planned_end, at(150))

    def test_visit_started_from_a_booking_ends_with_the_booking(self):
        with self.clock(0):
            booking = services.create_booking(
                space=self.room, user=self.user, start_at=at(0), end_at=at(120),
                contact_name='Team', people=4)
            s = services.check_in_booking(booking, self.user, self.branch)
        self.assertEqual(s.planned_end, at(120))
        self.assertEqual(self._card(s, 115)['left'], 5 * 60)

    def test_room_card_says_who_has_it_booked_next(self):
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.room, user=self.user, guest_name='Now')
            services.create_booking(space=self.room, user=self.user, start_at=at(60), end_at=at(120),
                                  contact_name='Later', people=2)
        self.assertIsNone(self._card(s, 10)['next'])            # 50 minutes away: not yet
        nxt = self._card(s, 45)['next']                          # 15 minutes away
        self.assertEqual(nxt['name'], 'Later')
        self.assertEqual(nxt['left'], 15 * 60)


class InPageBillTests(WorkspaceDbTestCase):
    """Closing a visit from the reception screen: the bill, cafe extras and payment are
    all served to that one page."""

    def _login(self):
        user = User.objects.create_user('front', password='x')
        profile = user.profile
        profile.direct_permissions = {'workspace': ['view', 'checkin', 'checkout'], 'waiter': ['view', 'create', 'edit']}
        profile.onboarding_completed = True
        profile.save()
        self.client.force_login(user)

    def test_bill_is_an_estimate_while_inside_and_exact_after_the_time_ends(self):
        self._login()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            running = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            self.assertFalse(running['ended'])
            self.assertGreater(running['time_total'], 0)
            self.assertEqual(running['total'], running['time_total'] + running['cafe_total'])
            done = self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}',
                                    content_type='application/json').json()
            self.assertEqual(done['status'], 'ok')
            ended = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        self.assertTrue(ended['ended'])
        self.assertTrue(ended['order_open'])
        self.assertEqual(ended['total'], done['total'])
        self.assertEqual(ended['time_total'], running['time_total'])

    def test_paying_from_the_screen_closes_the_visit(self):
        self._login()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            bill = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            paid = self.client.post(reverse('restaurant:close_check', args=[bill['order_id']]),
                                    {'close_type': 'cash', 'received_amount': str(bill['total'])}).json()
            after = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        self.assertEqual(paid['status'], 'ok')
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_CLOSED)
        self.assertFalse(after['order_open'])

    def test_menu_lists_cafe_items_but_not_time_charges(self):
        self._login()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            services.checkout(s, self.user)   # creates the time-charge product
        menu = self.client.get(reverse('workspace:cafe_menu')).json()
        self.assertEqual(menu['status'], 'ok')
        time_product = services.time_product(self.open_space.space_type)
        self.assertNotIn(time_product.pk, [i['id'] for i in menu['items']])

    def test_screen_tells_the_page_what_this_user_may_do(self):
        self._login()
        page = self.client.get(reverse('workspace:bookings'))
        self.assertTrue(page.context['can_add_cafe'])
        self.assertTrue(page.context['can_pay'])

    def _ended_visit(self):
        self._login()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A', people=2)
        return s

    def test_closing_the_window_without_paying_puts_the_visit_back_to_counting(self):
        s = self._ended_visit()
        with self.clock(60):
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            undone = self.client.post(reverse('workspace:session_undo_checkout', args=[s.pk]), data='{}',
                                      content_type='application/json').json()
            bill = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        self.assertEqual(undone['status'], 'ok')
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_ACTIVE)
        self.assertIsNone(s.ended_at)
        self.assertFalse(bill['ended'])
        self.assertEqual(bill['lines'], [])          # the time charge is off the invoice again

    def test_split_quotes_first_then_pays_part_and_leaves_the_rest(self):
        s = self._ended_visit()
        with self.clock(60):
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            bill = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            line = bill['lines'][0]
            url = reverse('workspace:session_split', args=[s.pk])
            half = {str(line['id']): line['qty'] / 2}
            quote = self.client.post(url, data=json.dumps({'items': half}), content_type='application/json').json()
            self.assertEqual(quote['status'], 'ok')
            self.assertAlmostEqual(quote['amount'] + quote['rest'], bill['total'], places=1)
            # a quote changes nothing
            self.assertEqual(self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()['total'], bill['total'])
            paid = self.client.post(url, data=json.dumps({'items': half, 'method': 'cash', 'confirm': True}),
                                    content_type='application/json').json()
            self.assertEqual(paid['status'], 'ok')
            self.assertTrue(paid['order_open'])
            self.assertAlmostEqual(paid['amount'], quote['amount'], places=2)
            after = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            self.assertAlmostEqual(after['total'], quote['rest'], places=1)
            # once part is paid the visit can no longer go back to counting
            undo = self.client.post(reverse('workspace:session_undo_checkout', args=[s.pk]), data='{}',
                                    content_type='application/json').json()
            self.assertEqual(undo['status'], 'error')
            # paying the rest the same way closes the visit
            rest = {str(l['id']): l['qty'] for l in after['lines']}
            done = self.client.post(url, data=json.dumps({'items': rest, 'method': 'visa', 'confirm': True}),
                                    content_type='application/json').json()
        self.assertEqual(done['status'], 'ok')
        self.assertFalse(done['order_open'])
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_CLOSED)

    def test_part_payment_puts_the_rest_on_the_customers_account(self):
        from crm.models import Customer
        s = self._ended_visit()
        debtor = Customer.objects.create(first_name='Mona', phone='01000000991')
        with self.clock(60):
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            bill = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            close = reverse('restaurant:close_check', args=[bill['order_id']])
            # less than the total with nobody to owe it: refused
            refused = self.client.post(close, {'close_type': 'cash', 'received_amount': '1'})
            self.assertEqual(refused.status_code, 400)
            paid = self.client.post(close, {'close_type': 'cash', 'received_amount': '1', 'customer_id': debtor.pk}).json()
        self.assertEqual(paid['status'], 'ok')
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_CLOSED)
        self.assertEqual(s.order.customer_id, debtor.pk)
        self.assertEqual(s.order.received_amount, Decimal('1'))

    def test_menu_carries_each_items_choice_groups(self):
        self._login()
        menu = self.client.get(reverse('workspace:cafe_menu')).json()
        self.assertEqual(menu['status'], 'ok')
        for item in menu['items']:
            self.assertIn('groups', item)
            self.assertIn('sizes', item)

    def test_reception_list_shows_each_visits_cafe_orders_but_not_its_time_charge(self):
        self._login()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        item = services.deposit_product()      # any sellable product stands in for a cafe item
        with self.clock(30):
            services._add_invoice_line(s.order, item, 2, Decimal('20.00'), user=self.user)
            services._add_invoice_line(s.order, item, 1, Decimal('20.00'), user=self.user)
            card = self._card(s)
            self.assertEqual(card['cafe'], [{'name': item.name, 'qty': 3.0}])
            self.assertAlmostEqual(card['cafe_total'], 60.0, places=2)
        with self.clock(60):
            services.checkout(s, self.user)    # the time charge joins the invoice
            card = self._card(s)
            self.assertEqual(card['cafe'], [{'name': item.name, 'qty': 3.0}])
            self.assertAlmostEqual(card['cafe_total'], 60.0, places=2)

    def test_reception_card_carries_phone_and_number_for_the_search(self):
        from crm.models import Customer
        self._login()
        mona = Customer.objects.create(first_name='Mona', phone='01000000555')
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, customer=mona)
            card = self._card(s)
        self.assertEqual(card['id'], s.pk)
        self.assertEqual(card['phone'], '01000000555')
        self.assertIn('booking_id', card)

    def _card(self, session):
        from workspace.views import _board_payload
        data = json.loads(json.dumps(_board_payload(self.branch), default=str))
        return [c for sp in data['spaces'] for c in sp['sessions'] if c['id'] == session.pk][0]

    def _pay_deposit(self, session, amount, method='cash'):
        d = self.client.post(reverse('workspace:session_deposit', args=[session.pk]),
                             data=json.dumps({'amount': amount}), content_type='application/json').json()
        self.assertEqual(d['status'], 'ok', d)
        paid = self.client.post(reverse('restaurant:close_check', args=[d['order_id']]),
                                {'close_type': method, 'received_amount': str(d['amount'])}).json()
        self.assertEqual(paid['status'], 'ok', paid)
        return d

    def test_paying_part_keeps_the_visit_running_and_comes_off_the_final_bill(self):
        s = self._ended_visit()            # still inside (two people)
        with self.clock(120):
            before = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            part = round(before['total'] / 2, 2)
            d = self._pay_deposit(s, part)
            self.assertAlmostEqual(d['amount'], part, places=2)      # the customer pays exactly that
            mid = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        s.refresh_from_db()
        self.assertEqual(s.status, Session.STATUS_ACTIVE)            # the visit goes on
        self.assertFalse(mid['ended'])
        self.assertAlmostEqual(mid['paid'], part, places=2)
        self.assertAlmostEqual(mid['total'], before['total'] - part, places=1)
        with self.clock(240):                                        # they stayed longer
            later = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            self.assertGreater(later['total'], mid['total'])
            done = self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}',
                                    content_type='application/json').json()
            final = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        s.refresh_from_db()
        # what is left to pay = the whole visit minus what was already taken
        self.assertAlmostEqual(float(final['total']) + part, float(s.time_amount), delta=0.05)
        self.assertEqual(done['total'], final['total'])

    def test_a_deposit_that_was_never_paid_does_not_count(self):
        s = self._ended_visit()
        with self.clock(120):
            before = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            self.client.post(reverse('workspace:session_deposit', args=[s.pk]),
                             data=json.dumps({'amount': 5}), content_type='application/json')
            after = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        self.assertEqual(after['paid'], 0)
        self.assertEqual(after['total'], before['total'])

    def test_cannot_take_more_than_the_visit_costs_so_far(self):
        s = self._ended_visit()
        with self.clock(60):
            bill = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            r = self.client.post(reverse('workspace:session_deposit', args=[s.pk]),
                                 data=json.dumps({'amount': bill['total'] * 3}), content_type='application/json')
        self.assertEqual(r.status_code, 400)

    def test_ending_then_backing_out_keeps_the_deposit_for_next_time(self):
        s = self._ended_visit()
        with self.clock(120):
            before = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            part = round(before['total'] / 2, 2)
            self._pay_deposit(s, part)
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            self.client.post(reverse('workspace:session_undo_checkout', args=[s.pk]), data='{}', content_type='application/json')
            again = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
            self.client.post(reverse('workspace:session_checkout', args=[s.pk]), data='{}', content_type='application/json')
            final = self.client.get(reverse('workspace:session_bill', args=[s.pk])).json()
        self.assertFalse(again['ended'])
        self.assertAlmostEqual(again['paid'], part, places=2)
        self.assertAlmostEqual(final['total'], before['total'] - part, delta=0.05)   # taken off once, not twice


class DashboardSummaryTests(WorkspaceDbTestCase):
    """The main dashboard leads with the workspace: people inside, rooms, bookings."""

    def test_counts_people_inside_and_time_earned(self):
        from .dashboard import summary
        with self.clock(0):
            a = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A', people=2)
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='B')
            live = summary(self.branch)
        self.assertTrue(live['has_spaces'])
        self.assertEqual(live['inside'], 3)
        self.assertEqual(live['visits'], 2)
        self.assertEqual(live['time_revenue'], Decimal('0.00'))
        with self.clock(60):
            services.checkout(a, self.user)
            after = summary(self.branch)
        self.assertEqual(after['inside'], 1)
        self.assertEqual(after['waiting_pay'], 1)
        a.refresh_from_db()
        self.assertEqual(after['time_revenue'], a.time_amount)

    def test_dashboard_page_shows_the_workspace_section(self):
        admin = User.objects.create_superuser('boss', password='x')
        admin.profile.onboarding_completed = True
        admin.profile.save()
        self.client.force_login(admin)
        page = self.client.get(reverse('dashboard'))
        self.assertEqual(page.status_code, 200)
        self.assertIn('ws', page.context)
        if page.context['ws']['has_spaces']:      # the admin's active branch is the one with spaces
            self.assertContains(page, 'الموجودين الآن')


class ClientExtrasTests(WorkspaceDbTestCase):
    """Visits packages, discount codes, a customer's own price break, and booking deposits."""

    def test_visits_package_uses_one_visit_however_long_the_stay(self):
        plan = Plan.objects.create(name='5 visits', plan_type=Plan.TYPE_VISITS, price=Decimal('200'),
                                   included_visits=2, validity_days=30)
        with self.clock(0):
            sub, _ = services.sell_plan(customer=self.customer, plan=plan, user=self.user, branch=self.branch)
            self.assertEqual(sub.visits_total, 2)
            self.assertIsNone(sub.minutes_total)
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  customer=self.customer, subscription=sub)
        with self.clock(200):
            s = services.checkout(s, self.user)
        sub.refresh_from_db()
        self.assertEqual(s.time_amount, Decimal('0.00'))      # the whole stay is covered
        self.assertEqual(sub.visits_used, 1)
        self.assertEqual(sub.visits_remaining, 1)
        with self.clock(201):
            s = services.reopen(s, self.user)                  # not leaving after all
        sub.refresh_from_db()
        self.assertEqual(sub.visits_used, 0)
        with self.clock(260):
            s = services.checkout(s, self.user)
        sub.refresh_from_db()
        self.assertEqual(sub.visits_used, 1)
        services.mark_closed(s, self.user)
        with self.clock(300):
            s2 = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                   customer=self.customer, subscription=sub)
        with self.clock(330):
            services.checkout(s2, self.user)
        sub.refresh_from_db()
        self.assertTrue(sub.is_exhausted)                      # both visits are gone
        self.assertFalse(sub.is_usable)

    def test_discount_code_comes_off_the_time_only_and_reopen_undoes_it(self):
        from .models import DiscountCode
        code = DiscountCode.objects.create(code='HALF', percent=Decimal('50'))
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
            services._add_invoice_line(s.order, services._service_product('T-COFFEE', 'Coffee'), 1, Decimal('50'))
            services.set_discount_code(s, self.user, 'half')
        with self.clock(120):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('80.00'))
        self.assertEqual(s.time_discount_applied, Decimal('40.00'))
        s.order.refresh_from_db()
        self.assertEqual(s.order.discount, Decimal('40.00'))   # nothing off the coffee
        code.refresh_from_db()
        self.assertEqual(code.used_count, 1)
        with self.clock(121):
            s = services.reopen(s, self.user)
        s.order.refresh_from_db()
        code.refresh_from_db()
        self.assertEqual(s.order.discount, Decimal('0.00'))
        self.assertEqual(code.used_count, 0)

    def test_code_typed_after_the_time_is_on_the_invoice_applies_at_once(self):
        from .models import DiscountCode
        DiscountCode.objects.create(code='TEN', amount=Decimal('10'))
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            s = services.checkout(s, self.user)
            before = s.order.total_amount
            s = services.set_discount_code(s, self.user, 'TEN')
            s.order.refresh_from_db()
            self.assertEqual(s.time_discount_applied, Decimal('10.00'))
            self.assertLess(s.order.total_amount, before)
            s = services.set_discount_code(s, self.user, '')          # taken off again
            s.order.refresh_from_db()
            self.assertEqual(s.order.total_amount, before)

    def test_a_bad_or_stopped_code_is_refused(self):
        from .models import DiscountCode
        DiscountCode.objects.create(code='OFF', percent=Decimal('10'), is_active=False)
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
            with self.assertRaises(WorkspaceError):
                services.set_discount_code(s, self.user, 'NOPE')
            with self.assertRaises(WorkspaceError):
                services.set_discount_code(s, self.user, 'OFF')

    def test_customers_own_price_break_applies_to_every_visit(self):
        self.customer.time_discount_percent = Decimal('25')
        self.customer.save()
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, customer=self.customer)
        with self.clock(60):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('40.00'))
        self.assertEqual(s.time_discount_applied, Decimal('10.00'))

    def test_booking_deposit_comes_off_the_bill_when_the_customer_arrives(self):
        with self.clock(0):
            b = services.create_booking(space=self.room, start_at=at(60), end_at=at(180), user=self.user,
                                        contact_name='Team', people=4, confirmed=False)
            self.assertFalse(b.is_confirmed)
            self.assertEqual(services.booking_cost(b), Decimal('200.00'))
            services.confirm_booking(b, self.user)
            b = services.start_booking_deposit(b, self.user, self.branch, 50)
            self.assertFalse(services.booking_deposit_paid(b))
            order = b.deposit_order
            self.assertEqual(order.total_amount, Decimal('50.00'))
            order.is_open = False                 # paid at the desk
            order.close_type = 'cash'
            order.save()
            b.refresh_from_db()
            self.assertTrue(b.is_confirmed)
            self.assertTrue(services.booking_deposit_paid(b))
            with self.assertRaises(WorkspaceError):
                services.start_booking_deposit(b, self.user, self.branch, 20)
        with self.clock(60):
            s = services.check_in_booking(b, self.user, self.branch)
            self.assertEqual(services.paid_deposits(s)[0], Decimal('50.00'))
        with self.clock(180):
            s = services.checkout(s, self.user)
        s.order.refresh_from_db()
        self.assertEqual(s.time_amount, Decimal('200.00'))
        self.assertEqual(s.order.subtotal_amount - s.order.discount, Decimal('150.00'))

    def test_dashboard_lists_who_is_inside_with_what_they_owe(self):
        from .dashboard import summary
        with self.clock(0):
            services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            live = summary(self.branch)
        self.assertEqual([p['name'] for p in live['people']], ['A'])
        self.assertEqual(live['people'][0]['owed'], Decimal('40.00'))
        self.assertEqual(live['open_total'], Decimal('40.00'))
        self.assertIsNotNone(live['cash'])

    def test_new_pages_open(self):
        admin = User.objects.create_superuser('boss', password='x')
        admin.profile.onboarding_completed = True
        admin.profile.save()
        self.client.force_login(admin)
        for name in ('workspace:codes', 'workspace:reports', 'workspace:plans', 'financial:cash_flow'):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200, name)
        self.assertEqual(self.client.get(reverse('customer_detail', args=[self.customer.pk])).status_code, 200)


class ReportPeriodTests(WorkspaceDbTestCase):
    """The report's ready periods, its month/year picker and the busiest hour of each weekday."""

    def setUp(self):
        super().setUp()
        admin = User.objects.create_superuser('boss', password='x')
        admin.profile.onboarding_completed = True
        admin.profile.save()
        self.client.force_login(admin)

    def visit(self, day, hour, people):
        start = timezone.make_aware(datetime.combine(day, time(hour, 15)))
        Session.objects.create(branch=self.branch, space=self.open_space, guest_name='A', party_size=people,
                               started_at=start, ended_at=start + timedelta(hours=1), status=Session.STATUS_CLOSED)

    def report(self, **params):
        response = self.client.get(reverse('workspace:reports'), params)
        self.assertEqual(response.status_code, 200)
        return response.context

    def test_by_employee_shows_who_did_what(self):
        ali = User.objects.create_user('ali', password='x', first_name='Ali')
        mona = User.objects.create_user('mona', password='x', first_name='Mona')
        # real time throughout: the visit log is stamped with the real clock
        soon = timezone.now() + timedelta(days=2)
        s = services.check_in(branch=self.branch, space=self.open_space, user=ali, guest_name='Guest')
        services.create_booking(space=self.room, start_at=soon, end_at=soon + timedelta(hours=1), user=ali, contact_name='Team')
        gone = services.check_in(branch=self.branch, space=self.open_space, user=mona, guest_name='Oops')
        services.cancel(gone, mona, 'خطأ')
        s = services.checkout(s, mona)
        services.mark_closed(s, mona)
        day = timezone.localdate().isoformat()
        ctx = self.report(**{'from': day, 'to': day})
        rows = {r['name']: r for r in ctx['staff_rows']}
        self.assertEqual((rows['Ali']['checkins'], rows['Ali']['bookings'], rows['Ali']['closes']), (1, 1, 0))
        self.assertEqual((rows['Mona']['checkins'], rows['Mona']['closes'], rows['Mona']['cancels']), (1, 1, 1))
        s.order.refresh_from_db()
        self.assertEqual(rows['Mona']['collected'], s.order.total_amount)
        ctx = self.report(**{'from': day, 'to': day, 'staff': mona.pk})
        self.assertEqual(ctx['staff_picked']['name'], 'Mona')
        self.assertEqual({i['kind'] for i in ctx['staff_items']}, {'checkin', 'cancel', 'checkout', 'close'})

    def test_busiest_hour_of_each_weekday(self):
        friday = date(2025, 3, 7)
        self.visit(friday, 17, 2)
        self.visit(friday + timedelta(days=7), 17, 3)      # the same hour on another Friday adds up
        self.visit(friday, 11, 4)
        self.visit(friday + timedelta(days=1), 20, 1)      # Saturday
        self.visit(date(2025, 4, 4), 9, 50)                # a Friday outside the month
        days = {d['day']: d for d in self.report(year=2025, month=3)['busy_by_day']}
        self.assertEqual(len(days), 7)
        self.assertEqual(days['الجمعة']['first'], {'label': '5 - 6 مساءً', 'people': 5})
        self.assertEqual(days['الجمعة']['second'], {'label': '11 صباحاً - 12 مساءً', 'people': 4})
        self.assertTrue(days['الجمعة']['busiest'])
        self.assertEqual(days['السبت']['first']['label'], '8 - 9 مساءً')
        self.assertIsNone(days['الأحد']['first'])

    def test_month_and_year_picker(self):
        self.visit(date(2024, 2, 29), 10, 1)
        c = self.report(year=2024, month=2)
        self.assertEqual((c['date_from'], c['date_to'], c['picked_month']), (date(2024, 2, 1), date(2024, 2, 29), 2))
        c = self.report(year=2024, month='')
        self.assertEqual((c['date_from'], c['date_to'], c['picked_month']), (date(2024, 1, 1), date(2024, 12, 31), 0))
        self.assertEqual(c['years'][-1], 2024)
        self.assertEqual([d['label'] for d in c['by_day']], ['2024-02'])               # a year reads by month
        today = timezone.localdate()
        self.assertEqual(self.report(year=today.year, month='')['date_to'], today)      # not past today
        self.assertEqual(self.report(year='x', month=99)['date_to'], today)             # nonsense: this month

    def test_ready_periods(self):
        today = timezone.localdate()
        yesterday = today - timedelta(days=1)
        self.visit(yesterday, 10, 1)
        c = self.report(**{'from': yesterday.isoformat(), 'to': yesterday.isoformat()})
        self.assertEqual(c['totals']['n'], 1)
        self.assertIn('أمس', [p['label'] for p in c['periods'] if p['on']])
        self.assertEqual(self.report(**{'from': today.isoformat(), 'to': today.isoformat()})['totals']['n'], 0)


class RemainingFeaturesTests(WorkspaceDbTestCase):
    """Prices by time of day, the API, Wi-Fi codes when no router is set, WhatsApp links."""

    def test_time_window_price_applies_only_inside_the_window(self):
        from .models import SpaceRate
        start = timezone.localtime(at(60)).time()
        end = timezone.localtime(at(600)).time()
        SpaceRate.objects.create(space=self.open_space, start_time=start, end_time=end, hourly_rate=Decimal('80'))
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(120):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('120.00'))    # 1h at 40 + 1h at 80

    def test_day_price_still_caps_a_split_visit(self):
        from .models import SpaceRate
        start = timezone.localtime(at(60)).time()
        end = timezone.localtime(at(900)).time()
        SpaceRate.objects.create(space=self.open_space, start_time=start, end_time=end, hourly_rate=Decimal('80'))
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(300):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('150.00'))    # 40 + 4×80 = 360, capped at 150

    def test_other_days_keep_the_normal_price(self):
        from .models import SpaceRate
        other = (timezone.localtime(at(0)).weekday() + 3) % 7
        SpaceRate.objects.create(space=self.open_space, days=str(other), start_time=timezone.localtime(at(0)).time(),
                                 end_time=timezone.localtime(at(600)).time(), hourly_rate=Decimal('80'))
        with self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        with self.clock(60):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('40.00'))

    def test_api_needs_the_key_and_lists_and_books(self):
        import json as _json
        from django.test import Client
        key = 'k' * 20
        vals = {'api.enabled': True, 'api.key': key}
        with mock.patch('workspace.api_v1.get_policy', side_effect=lambda k: vals.get(k)), \
             mock.patch('workspace.api_v1._branch', return_value=self.branch):
            c = Client()
            self.assertEqual(c.get('/workspace/api/v1/spaces/').status_code, 401)
            auth = {'HTTP_AUTHORIZATION': 'Bearer ' + key}
            r = c.get('/workspace/api/v1/spaces/', **auth)
            self.assertEqual(r.status_code, 200)
            self.assertIn('Open', [s['name'] for s in r.json()['spaces']])
            self.assertEqual(c.get('/workspace/api/v1/live/', **auth).status_code, 200)
            self.assertEqual(c.get('/workspace/api/v1/summary/', **auth).status_code, 200)
            start = timezone.now() + timedelta(days=1)
            room = Space.objects.filter(branch=self.branch, is_bookable=True, space_type=Space.TYPE_MEETING).first()
            r = c.post('/workspace/api/v1/bookings/', data=_json.dumps({
                'space': room.pk, 'start': start.isoformat(), 'end': (start + timedelta(hours=2)).isoformat(),
                'name': 'Online', 'phone': '01000000000'}), content_type='application/json', **auth)
            self.assertEqual(r.status_code, 201, r.content)
            self.assertFalse(r.json()['booking']['confirmed'])   # waits for reception to confirm
        with mock.patch('workspace.api_v1.get_policy', return_value=None):
            self.assertEqual(Client().get('/workspace/api/v1/spaces/', HTTP_AUTHORIZATION='Bearer ' + key).status_code, 403)

    def test_wifi_off_means_no_code_and_no_router_calls(self):
        from . import wifi
        with mock.patch('workspace.wifi.get_policy', return_value=None), \
             mock.patch('requests.request') as req, self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
        self.assertEqual(s.wifi_user, '')
        req.assert_not_called()
        self.assertFalse(wifi.enabled())

    def test_wifi_router_down_does_not_block_the_visit(self):
        from . import wifi
        vals = {'wifi.enabled': True, 'wifi.router_url': 'http://192.0.2.1', 'wifi.code_hours': 12}
        with mock.patch('workspace.wifi.get_policy', side_effect=lambda k: vals.get(k)), \
             mock.patch('requests.request', side_effect=OSError('down')), self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
            self.assertFalse(wifi.create_for(s))
        s.refresh_from_db()
        self.assertTrue(s.wifi_user)      # kept: it goes to the router when that is back

    def test_wifi_code_is_made_when_router_answers(self):
        from . import wifi
        vals = {'wifi.enabled': True, 'wifi.router_url': 'http://192.0.2.1', 'wifi.code_hours': 12}
        resp = mock.Mock(content=b'{}', json=lambda: {}, raise_for_status=lambda: None)
        with mock.patch('workspace.wifi.get_policy', side_effect=lambda k: vals.get(k)), \
             mock.patch('requests.request', return_value=resp) as req, self.clock(0):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='A')
            self.assertTrue(wifi.create_for(s))
        s.refresh_from_db()
        self.assertEqual(len(s.wifi_user), wifi.CODE_LENGTH)
        self.assertEqual(req.call_args.kwargs['json']['limit-uptime'], '24h')   # 12 hours on two devices

    def test_whatsapp_reminder_link(self):
        from .templatetags.ws_tags import subscription_whatsapp
        plan = Plan.objects.create(name='Month', plan_type=Plan.TYPE_PACKAGE, price=Decimal('500'),
                                   included_hours=10, validity_days=30)
        self.customer.phone = '01012345678'
        self.customer.save()
        sub, _ = services.sell_plan(customer=self.customer, plan=plan, user=self.user, branch=self.branch)
        link = subscription_whatsapp(sub)
        self.assertTrue(link.startswith('https://wa.me/201012345678?text='))


class OverCapacityTests(WorkspaceDbTestCase):
    """Shared space over its seats: a warning the employee may accept, and everyone is charged."""

    def _fill(self, n):
        with self.clock(0):
            return services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                     guest_name='Group', people=n, over_capacity=True)

    def test_going_over_warns_then_lets_them_in_and_charges_each(self):
        cap = self.open_space.capacity
        self._fill(cap - 2)
        with self.clock(0):
            with self.assertRaises(services.OverCapacity):
                services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='B', people=3)
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  guest_name='B', people=3, over_capacity=True)
        self.assertEqual(s.seats.count(), 3)
        with self.clock(60):
            s = services.checkout(s, self.user)
        self.assertEqual(s.time_amount, Decimal('120.00'))    # 3 people × 1h × 40

    def test_screen_gets_a_question_not_an_error(self):
        from django.urls import reverse
        self._fill(self.open_space.capacity)
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        url = reverse('workspace:check_in')
        body = {'space_id': self.open_space.pk, 'guest_name': 'C', 'people': 1}
        with mock.patch('workspace.views._branch', return_value=self.branch):
            r = self.client.post(url, data=json.dumps(body), content_type='application/json')
            self.assertEqual(r.json()['status'], 'confirm')
            body['over_capacity'] = True
            r = self.client.post(url, data=json.dumps(body), content_type='application/json')
            self.assertEqual(r.json()['status'], 'ok')

    def test_add_person_over_seats_also_asks(self):
        s = self._fill(self.open_space.capacity)
        with self.clock(5):
            with self.assertRaises(services.OverCapacity):
                services.add_seat(s, self.user)
            services.add_seat(s, self.user, over_capacity=True)
        self.assertEqual(s.seats.count(), self.open_space.capacity + 1)


class TreasuryPeriodTests(WorkspaceDbTestCase):
    """Treasury page period filter: packages count in month views, not in the day."""

    def test_package_counts_in_the_month_not_today(self):
        from django.test import RequestFactory
        from financial.views import _treasury_period
        plan = Plan.objects.create(name='Month', plan_type=Plan.TYPE_MEMBERSHIP, price=Decimal('1500'),
                                   validity_days=30)
        services.sell_plan(customer=self.customer, plan=plan, user=self.user, branch=self.branch)
        rf = RequestFactory()
        day = _treasury_period(rf.get('/financial/', {'p': 'today'}))
        month = _treasury_period(rf.get('/financial/', {'p': 'month'}))
        self.assertEqual(day['packages'], Decimal('1500'))
        self.assertFalse(day['packages_in_revenue'])
        self.assertTrue(month['packages_in_revenue'])
        self.assertEqual(month['revenue'] - day['revenue'], Decimal('1500'))

    def test_every_period_opens(self):
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        for p in ('today', 'yesterday', 'week', 'month', 'last_month', 'year', 'all'):
            self.assertEqual(self.client.get('/financial/', {'p': p}).status_code, 200, p)
        self.assertEqual(self.client.get('/financial/', {'from': '2026-01-01', 'to': '2026-01-31'}).status_code, 200)


class EntryTicketTests(WorkspaceDbTestCase):
    """«طباعة تذكرة دخول»: off by default; when on, check-in returns a ticket link that prints name, number and Wi-Fi."""

    def _check_in(self):
        from django.urls import reverse
        self.user.is_superuser = True
        self.user.save()
        self.client.force_login(self.user)
        body = {'space_id': self.open_space.pk, 'guest_name': 'Mona', 'people': 1}
        with mock.patch('workspace.views._branch', return_value=self.branch):
            return self.client.post(reverse('workspace:check_in'), data=json.dumps(body),
                                    content_type='application/json').json()

    def test_off_by_default(self):
        self.assertIsNone(self._check_in()['ticket_url'])

    def test_on_prints_name_number_and_wifi(self):
        with mock.patch('workspace.views.get_policy', side_effect=lambda k: k == 'workspace.print_entry_ticket'):
            r = self._check_in()
        self.assertTrue(r['ticket_url'])
        s = Session.objects.get(pk=r['session_id'])
        s.wifi_user, s.wifi_password = 'ab12cd', 'zz99xx'
        s.save()
        html = self.client.get(r['ticket_url']).content.decode()
        for text in ('Mona', 'رقم الزيارة', 'ab12cd', 'zz99xx'):
            self.assertIn(text, html)
        s.wifi_user = s.wifi_password = '234567892'      # one code for both, as it is made now
        s.wifi_limit = 3 * 1000 ** 3
        s.save()
        html = self.client.get(r['ticket_url']).content.decode()
        self.assertIn('234 567 892', html)
        self.assertIn('باقتك 3 جيجابايت', html)

    def test_desktop_app_prints_straight_to_the_printer(self):
        # WebView2 ignores window.print(): with a printer set, the server prints it.
        on = lambda k: k == 'workspace.print_entry_ticket'
        with mock.patch('workspace.views.get_policy', side_effect=on), \
                mock.patch('workspace.ticket_print.printer_ready', return_value=True), \
                mock.patch('workspace.ticket_print.print_entry_ticket_async') as printed:
            r = self._check_in()
        self.assertIsNone(r['ticket_url'])
        self.assertEqual(printed.call_args[0][0].pk, r['session_id'])

    def test_ticket_number_starts_again_each_shift_and_has_wifi_qr(self):
        from workspace import ticket_print
        first = Session.objects.get(pk=self._check_in()['session_id'])
        second = Session.objects.get(pk=self._check_in()['session_id'])
        self.assertEqual(ticket_print.shift_number(second), ticket_print.shift_number(first) + 1)
        DailyShift.objects.filter(is_closed=False).update(is_closed=True, end_time=timezone.now())
        DailyShift.objects.create(employee=self.user, start_time=timezone.now())
        third = Session.objects.get(pk=self._check_in()['session_id'])
        self.assertEqual(ticket_print.shift_number(third), 1)
        # the system keeps the same number the ticket shows
        self.assertEqual((third.shift_no, third.number), (1, 1))
        self.assertEqual(second.number, first.number + 1)
        with mock.patch('settings.policies.get_policy', side_effect=lambda k: {'wifi.ssid': 'Guests;1', 'wifi.network_password': ''}.get(k, '')):
            self.assertEqual(ticket_print.wifi_qr_text(), 'WIFI:T:nopass;S:Guests\\;1;;')
            img = ticket_print.render_entry_ticket_image(third)
        self.assertEqual(img.width, 576)

    def test_ticket_shows_the_phone_typed_on_the_booking(self):
        from workspace import ticket_print
        s = Session.objects.get(pk=self._check_in()['session_id'])
        s.booking = Booking.objects.create(space=s.space, contact_name='Mona', contact_phone='01022223333',
                                           start_at=timezone.now(), end_at=timezone.now() + timedelta(hours=1))
        s.save()
        self.assertEqual(ticket_print.phone_of(s), '01022223333')

    def test_prints_customer_phone(self):
        from crm.models import Customer
        with mock.patch('workspace.views.get_policy', side_effect=lambda k: k == 'workspace.print_entry_ticket'):
            r = self._check_in()
        s = Session.objects.get(pk=r['session_id'])
        s.customer = Customer.objects.create(first_name='Mona', phone='01011112222')
        s.save()
        html = self.client.get(r['ticket_url']).content.decode()
        self.assertIn('الهاتف', html)
        self.assertIn('01011112222', html)

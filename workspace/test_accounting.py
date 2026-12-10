"""A full working day run through the same endpoints the screens call, then every money
and stock figure checked against numbers worked out by hand.

Prices: shared space 20/h per person with an 80 full-day cap, meeting room 100/h,
coffee 30 (bought ready-made, cost 10), latte 40 (made from 1 milk at cost 5).
Rules: 15-min rounding, 5-min grace, 30-min minimum. The receptionist is NOT the
person who opened the shift.

  A  walk-in «Ali», shared 0→120 min = 40; 2 coffees + 2 lattes, 1 latte cancelled
     → 40 + 60 + 40 = 140, cash
  B  Mona + 1 friend, shared 0→600 min; Mona buys a 300 package on her visit, which
     covers her own time → package 300 + friend 80 (day cap) = 380, InstaPay
  C  walk-in «Omar», 0→60 min = 20: 10 paid in cash mid-visit, 10 on Sara's account
  E  room booked 120→180 = 100: 50 deposit in cash, the other 50 by wallet
  F  a 30 expense paid out of the drawer

  cash in 140 + 10 + 50 = 200, out 30 → drawer 500 + 200 − 30 = 670
  InstaPay 380 · wallet 50 · Sara owes 10
  revenue 140 + 380 + 20 + 100 = 640 (300 of it the package)
  cost of goods: 2 coffees × 10 + 1 latte × 5 = 25
  stock: coffee 20 → 18, milk 10 → 9
"""
import json
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User
from django.db.models import Sum
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from crm.models import Customer
from financial.models import Account, DailyShift, JournalLine, Transaction
from products.inventory_services import restore_stock
from products.models import Category, Product, Warehouse
from restaurant.models import Recipe, RecipeItem
from sales.models import Order, OrderItem

from .models import Plan, Session, Space
from .tests import at

D = Decimal


class AccountingTestBase(TestCase):

    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_superuser('owner', 'o@x.com', 'x')
        cls.rec = User.objects.create_superuser('front', 'f@x.com', 'x')
        for u in (cls.owner, cls.rec):
            u.profile.onboarding_completed = True
            u.profile.save()
        cls.branch = Warehouse.objects.create(name='ORDO', is_sales_point=True)
        cls.open = Space.objects.create(branch=cls.branch, name='Shared', space_type=Space.TYPE_OPEN, capacity=27,
                                        pricing_mode=Space.PRICING_PER_PERSON, hourly_rate=D('20'), day_rate=D('80'))
        cls.room = Space.objects.create(branch=cls.branch, name='Meeting', space_type=Space.TYPE_MEETING, capacity=8,
                                        pricing_mode=Space.PRICING_FLAT, hourly_rate=D('100'), is_bookable=True)
        shelf = Category.objects.create(name='Snacks & bottles', is_menu_category=False)
        bar = Category.objects.create(name='Hot drinks', is_menu_category=True)
        prices = dict(price_semi_wholesale=D('0'), price_wholesale=D('0'), is_active=True)
        cls.coffee = Product.objects.create(name='Coffee', sku='COF', category=shelf, cost_price=D('10'),
                                            price_retail=D('30'), track_stock_no_recipe=True, **prices)
        cls.latte = Product.objects.create(name='Latte', sku='LAT', category=bar, cost_price=D('0'),
                                           price_retail=D('40'), **prices)
        cls.milk = Product.objects.create(name='Milk', sku='MLK', cost_price=D('5'), price_retail=D('0'),
                                          is_raw_material=True, **{k: v for k, v in prices.items()})
        recipe = Recipe.objects.create(product=cls.latte)
        RecipeItem.objects.create(recipe=recipe, ingredient=cls.milk, quantity=D('1'))
        restore_stock(cls.coffee, cls.branch, D('20'), transaction_type='IN', cost_price=D('10'))
        restore_stock(cls.milk, cls.branch, D('10'), transaction_type='IN', cost_price=D('5'))
        cls.mona = Customer.objects.create(first_name='Mona', phone='01000000001')
        cls.sara = Customer.objects.create(first_name='Sara', phone='01000000002')
        cls.plan = Plan.objects.create(name='Package', plan_type=Plan.TYPE_PACKAGE, price=D('300'),
                                       included_hours=D('20'), validity_days=30)

    # ── helpers ────────────────────────────────────────────────────────────────────
    def clock(self, minutes):
        return mock.patch.object(timezone, 'now', return_value=at(minutes))

    def post(self, url, data):
        with mock.patch('workspace.views._branch', return_value=self.branch):
            r = self.client.post(url, data=json.dumps(data), content_type='application/json')
        body = r.json()
        self.assertEqual(body.get('status'), 'ok', body)
        return body

    def get(self, url):
        with mock.patch('workspace.views._branch', return_value=self.branch):
            return self.client.get(url).json()

    def pay(self, order_id, method, amount=None, customer=None):
        data = {'close_type': method}
        if amount is not None:
            data['received_amount'] = str(amount)
        if customer is not None:
            data['customer_id'] = customer.pk
        body = self.client.post(reverse('restaurant:close_check', args=[order_id]), data).json()
        self.assertEqual(body.get('status'), 'ok', body)

    def check_in(self, **data):
        return self.post(reverse('workspace:check_in'), dict(space_id=self.open.pk, **data))['session_id']

    def checkout(self, sid):
        return self.post(reverse('workspace:session_checkout', args=[sid]), {})

    def bill(self, sid):
        return self.get(reverse('workspace:session_bill', args=[sid]))

    def order_of(self, sid):
        return Session.objects.get(pk=sid).order_id

    def balance(self, acc_type):
        acc = Account.objects.filter(account_type=acc_type).first()
        return acc.balance if acc else D('0')

    def stock(self, product):
        product.refresh_from_db()
        return product.stock_quantity

    def close_shift_expected(self, shift):
        return self.client.get(reverse('financial:close_shift', args=[shift.pk])).context['expected_balance']

    def open_shift(self, minutes, user, start):
        with self.clock(minutes):
            return DailyShift.objects.create(employee=user, start_balance=D(start))


class FullDayAccountingTests(AccountingTestBase):

    def run_day(self):
        self.shift = self.open_shift(-10, self.owner, '500')
        self.client.force_login(self.rec)
        local = lambda m: timezone.localtime(at(m)).strftime('%Y-%m-%dT%H:%M')

        with self.clock(0):
            a = self.check_in(guest_name='Ali')
            b = self.check_in(customer_id=self.mona.pk, people=2)
            c = self.check_in(guest_name='Omar')
            booking = self.post(reverse('workspace:booking_save'), {
                'space_id': self.room.pk, 'start': local(120), 'end': local(180),
                'contact_name': 'Team', 'contact_phone': '01000000003', 'people': 4, 'confirmed': True})['id']
            dep = self.post(reverse('workspace:booking_deposit', args=[booking]), {'amount': 50})
            self.pay(dep['order_id'], 'cash')
            sub = self.post(reverse('workspace:subscription_sell'), {'customer_id': self.mona.pk, 'plan_id': self.plan.pk})
            self.assertTrue(sub['on_visit'])
        with self.clock(30):
            added = self.post(reverse('restaurant:waiter_add_items_no_table', args=[self.order_of(a)]),
                              {'items': [{'product_id': self.coffee.pk, 'quantity': 2},
                                         {'product_id': self.latte.pk, 'quantity': 2}]})
            latte_line = OrderItem.objects.get(pk__in=added['new_item_ids'], product=self.latte)
            self.assertEqual(self.stock(self.milk), D('8'), 'two lattes use two milk at once')
            r = self.client.post(reverse('restaurant:void_order_item', args=[latte_line.pk]),
                                 data=json.dumps({'reason': 'wrong drink', 'quantity': 1}),
                                 content_type='application/json').json()
            self.assertEqual(r['status'], 'ok', r)
            part = self.post(reverse('workspace:session_deposit', args=[c]), {'amount': 10})
            self.pay(part['order_id'], 'cash')
        with self.clock(60):
            self.checkout(c)
            self.assertAlmostEqual(self.bill(c)['total'], 10, places=2)
            self.pay(self.order_of(c), 'cl', customer=self.sara)
        with self.clock(120):
            self.checkout(a)
            self.assertAlmostEqual(self.bill(a)['total'], 140, places=2)
            self.pay(self.order_of(a), 'cash')
            room = self.post(reverse('workspace:booking_check_in', args=[booking]), {})
            room_sid = int(room['url'].rstrip('/').split('/')[-1])
        with self.clock(180):
            self.checkout(room_sid)
            self.assertAlmostEqual(self.bill(room_sid)['total'], 50, places=2)
            self.pay(self.order_of(room_sid), 'wallet')
            drawer = Account.objects.get(account_type='CASH_DRAWER')
            Transaction.objects.create(shift=self.shift, account=drawer, transaction_type='EXPENSE',
                                       amount=D('30'), description='cleaning', created_by=self.rec)
        with self.clock(600):
            self.checkout(b)
            self.assertAlmostEqual(self.bill(b)['total'], 380, places=2)
            self.pay(self.order_of(b), 'instapay')

    def test_invoices_accounts_and_drawer(self):
        self.run_day()
        self.assertFalse(Order.objects.filter(is_open=True).exists(), 'every invoice is settled')
        # each payment account got exactly what was taken by that method
        self.assertEqual(self.balance('CASH_DRAWER'), D('170'))          # 200 in − 30 out
        self.assertEqual(self.balance('INSTAPAY'), D('380'))
        self.assertEqual(self.balance('VODAFONE_CASH'), D('50'))
        self.assertEqual(self.balance('BANK'), D('0'))
        # the close-shift screen expects opening + cash in − cash out
        with self.clock(610):
            self.client.force_login(self.owner)
            self.assertEqual(self.close_shift_expected(self.shift), D('670'))
        # Sara owes the 10 left on Omar's visit; Mona owes nothing
        self.assertEqual(abs(self.sara.get_balance()), D('10'))
        self.assertEqual(self.mona.get_balance(), D('0'))

    def test_revenue_is_counted_once(self):
        self.run_day()
        # deposits and part payments are their own invoices and come off the final bill,
        # so the sum of all invoices is exactly what the day earned
        total = Order.objects.active().aggregate(t=Sum('total_amount'))['t']
        self.assertEqual(total, D('640'))
        revenue = JournalLine.objects.filter(account__code__isnull=False, credit__gt=0,
                                             account__account_type='REVENUE').aggregate(t=Sum('credit'))['t']
        self.assertEqual(revenue, D('640'))
        lines = JournalLine.objects.aggregate(d=Sum('debit'), c=Sum('credit'))
        self.assertEqual(lines['d'], lines['c'], 'the journal balances')

    def test_stock_and_cost_of_goods(self):
        self.run_day()
        self.assertEqual(self.stock(self.coffee), D('18'))
        self.assertEqual(self.stock(self.milk), D('9'), 'the cancelled latte gave its milk back')
        latte = OrderItem.objects.get(product=self.latte, is_void=False)
        self.assertEqual(latte.cost_price, D('5.00'), 'a made-to-order drink costs its ingredients')
        cogs = JournalLine.objects.filter(account__account_type='EXPENSE', debit__gt=0) \
            .exclude(entry__description__icontains='cleaning').aggregate(t=Sum('debit'))['t'] or D('0')
        self.assertEqual(cogs, D('25'))

    def test_treasury_and_dashboard_for_the_day(self):
        self.run_day()
        self.client.force_login(self.owner)
        with self.clock(610):
            page = self.client.get(reverse('financial:dashboard') + '?p=today').context['period']
            self.assertEqual(page['flow']['sales']['total'], D('640'))
            self.assertEqual(page['packages'], D('300'))
            self.assertEqual(page['revenue'], D('340'), 'a day shows the package apart')
            self.assertEqual(page['flow']['cash_in'], D('200'))
            self.assertEqual(page['flow']['cash_out'], D('30'))
            month = self.client.get(reverse('financial:dashboard') + '?p=month').context['period']
            self.assertEqual(month['revenue'], D('640'), 'a month includes it')


class ShiftHandoverTests(AccountingTestBase):
    """A visit that starts on one shift and is paid on the next: the money belongs to
    the shift whose drawer it went into."""

    def test_cash_goes_to_the_shift_that_took_it(self):
        morning = self.open_shift(-10, self.owner, '500')
        self.client.force_login(self.rec)
        with self.clock(0):
            sid = self.check_in(guest_name='Late leaver')
        with self.clock(30):
            morning.end_time, morning.is_closed = timezone.now(), True
            morning.save()
        evening = self.open_shift(40, self.rec, '100')
        with self.clock(60):
            self.checkout(sid)
            self.pay(self.order_of(sid), 'cash')
            self.client.force_login(self.owner)
            self.assertEqual(self.close_shift_expected(evening), D('120'))
            self.assertEqual(self.close_shift_expected(morning), D('500'))
        self.assertEqual(Order.objects.get(pk=self.order_of(sid)).shift_id, evening.pk)




class MainDashboardTests(FullDayAccountingTests):
    def test_main_dashboard_matches_the_books(self):
        self.run_day()
        self.client.force_login(self.owner)
        with self.clock(610):
            ctx = self.client.get(reverse('dashboard')).context
        self.assertEqual(ctx['packages_revenue'], 300.0)
        self.assertEqual(ctx['revenue'], 340.0, 'day revenue without the package, deposits once, cancelled latte out')


class EstimateIncludesTaxTests(AccountingTestBase):
    """The running estimate on the visit's bill must be what checkout will ask for."""

    def test_estimate_equals_the_final_bill_with_tax(self):
        from settings.models import SystemPolicy
        obj, _ = SystemPolicy.objects.get_or_create(pk=1)
        obj.values = dict(obj.values or {}, **{'tax.vat_rate': 14, 'tax.vat_included_in_price': False})
        obj.save()
        self.open_shift(-10, self.owner, '0')
        self.client.force_login(self.rec)
        with self.clock(0):
            sid = self.check_in(guest_name='Taxed')
        with self.clock(120):
            estimate = self.bill(sid)['total']
            self.checkout(sid)
            final = self.bill(sid)['total']
        self.assertAlmostEqual(final, 45.6, places=2)       # 40 + 14%
        self.assertAlmostEqual(estimate, final, places=2)


class NewReportsTests(FullDayAccountingTests):
    """Balance sheet, monthly targets, shortage alert, Excel export, reception shift bar."""

    def test_balance_sheet_balances_and_shows_cash(self):
        self.run_day()
        self.client.force_login(self.owner)
        with self.clock(610):
            bs = self.client.get(reverse('financial:balance_sheet')).context['bs']
        self.assertTrue(bs['balanced'])
        self.assertEqual(bs['cash_total'], D('600'))            # drawer 170 + InstaPay 380 + wallet 50
        self.assertEqual(bs['total_assets'], bs['total_le'])

    def test_monthly_targets(self):
        from settings.models import SystemPolicy
        from financial.reports import month_targets
        self.assertIsNone(month_targets())
        self.run_day()
        obj, _ = SystemPolicy.objects.get_or_create(pk=1)
        obj.values = dict(obj.values or {}, **{'targets.monthly_revenue': '6400', 'targets.monthly_subscriptions': 4})
        obj.save()
        with self.clock(610):
            t = month_targets()
        self.assertEqual(t['revenue'], D('640'))
        self.assertEqual(t['revenue_pct'], 10)
        self.assertEqual((t['subs'], t['subs_pct']), (1, 25))

    def test_shortage_alerts_the_owner(self):
        from notifications.models import Notification
        self.run_day()
        self.client.force_login(self.rec)
        with self.clock(620):
            self.client.post(reverse('financial:close_shift', args=[self.shift.pk]),
                             {'actual_closing_balance': '650', 'notes': ''})
        self.shift.refresh_from_db()
        self.assertTrue(self.shift.is_closed)
        self.assertEqual(self.shift.difference, D('-20'))
        alerts = Notification.objects.filter(recipient=self.owner)
        self.assertEqual(alerts.count(), 1)
        self.assertIn('20.00', alerts.first().title)

    def test_excel_export(self):
        from io import BytesIO
        from openpyxl import load_workbook
        self.client.force_login(self.owner)
        r = self.client.post(reverse('financial:export_tables_excel'), data=json.dumps({
            'title': 'ميزان', 'tables': [{'name': 'الحسابات', 'rows': [
                {'head': True, 'cells': ['الحساب', 'مدين']}, {'cells': ['درج', '1,250.50']}]}]}),
            content_type='application/json')
        self.assertEqual(r.status_code, 200)
        ws = load_workbook(BytesIO(r.content))['الحسابات']
        self.assertEqual(ws['B2'].value, 1250.5)
        self.assertTrue(ws.sheet_view.rightToLeft)

    def test_reception_shows_the_shift(self):
        self.client.force_login(self.rec)
        with mock.patch('workspace.views._branch', return_value=self.branch):
            page = self.client.get(reverse('workspace:bookings')).content.decode()
        self.assertIn('لا توجد وردية مفتوحة', page)
        self.open_shift(-10, self.owner, '0')
        with mock.patch('workspace.views._branch', return_value=self.branch):
            page = self.client.get(reverse('workspace:bookings')).content.decode()
        self.assertIn('وردية مفتوحة منذ', page)
        self.check_in(guest_name='x')     # with a shift open, «بدء الآن» goes ahead


class CloseShiftTransferListTests(AccountingTestBase):
    """End-of-shift «move today's money to…» must only offer places that hold money."""

    def test_only_money_accounts_are_offered(self):
        from financial.models import DailyShift
        shift = DailyShift.objects.filter(is_closed=False).first() or DailyShift.objects.create(
            employee=self.owner, start_balance=0)
        self.client.force_login(self.owner)
        r = self.client.get(reverse('financial:close_shift', args=[shift.pk]))
        self.assertEqual(r.status_code, 200)
        types = {a.account_type for a in r.context['withdrawal_accounts']}
        self.assertIn('SAFE', types)
        self.assertTrue(types <= {'SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY'}, types)

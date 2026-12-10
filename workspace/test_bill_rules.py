"""Taking a wrong cafe item off a visit, and who may leave owing money at reception."""
from decimal import Decimal as D

from django.contrib.auth.models import User
from django.urls import reverse

from accounts.models import ApprovalRequest, Role
from sales.models import Order, OrderItem

from .models import Session
from .test_accounting import AccountingTestBase


class BillRulesTests(AccountingTestBase):
    now = 60                                         # minutes since they came in

    def setUp(self):
        self.open_shift(-10, self.owner, '500')
        self.desk = User.objects.create_user('desk', password='x')
        self.desk.profile.onboarding_completed = True
        self.desk.profile.save()
        self.desk.profile.roles.add(Role.objects.create(name='desk test', permissions={
            'workspace': ['view', 'checkin', 'checkout'], 'waiter': ['view', 'create', 'edit']}))
        self.client.force_login(self.rec)

    def visit(self, **who):
        with self.clock(0):
            sid = self.check_in(**(who or {'guest_name': 'Ali'}))
            self.post(reverse('restaurant:waiter_add_items_no_table', args=[self.order_of(sid)]),
                      {'items': [{'product_id': self.latte.pk, 'quantity': 2}]})
        return sid, OrderItem.objects.get(order_id=self.order_of(sid), product=self.latte)

    def remove(self, sid, item, **data):
        data = dict({'item_id': item.pk, 'reason': 'wrong'}, **data)
        with self.clock(self.now):
            return self.client.post(reverse('workspace:session_remove_item', args=[sid]), data, content_type='application/json')

    def close(self, sid, method='cl', **data):
        with self.clock(self.now):
            return self.client.post(reverse('restaurant:close_check', args=[self.order_of(sid)]), dict(close_type=method, **data))

    def test_part_then_all_and_the_visit_goes_on(self):
        sid, item = self.visit()
        self.assertEqual(self.stock(self.milk), D('8'))
        self.now = 30
        with self.clock(30):
            self.assertEqual(self.remove(sid, item, quantity=1).json()['status'], 'ok')
            self.assertEqual(self.stock(self.milk), D('9'))
            self.assertEqual(self.bill(sid)['cafe_total'], 40)
            self.assertEqual(self.remove(sid, item).json()['status'], 'ok')
            self.assertEqual(self.stock(self.milk), D('10'))
            self.assertEqual(self.bill(sid)['cafe'], [])
            self.assertTrue(Order.objects.get(pk=self.order_of(sid)).is_open, 'the last item does not close the visit')
        with self.clock(60):
            self.checkout(sid)
            self.assertEqual(self.bill(sid)['total'], 20)

    def test_the_general_cancel_keeps_the_visit_open_too(self):
        sid, item = self.visit()
        self.client.post(reverse('restaurant:void_order_item', args=[item.pk]))
        self.assertTrue(Order.objects.get(pk=self.order_of(sid)).is_open)

    def test_after_the_time_was_ended(self):
        for later in (60, 400):                      # at once, or hours after they left
            sid, item = self.visit()
            with self.clock(60):
                self.checkout(sid)
                self.assertEqual(self.bill(sid)['total'], 100)
            self.now = later
            with self.clock(later):
                r = self.remove(sid, item, quantity=1)
                self.assertEqual(r.json()['status'], 'ok', r.content)
                bill = self.bill(sid)
            self.assertEqual((bill['time_total'], bill['total'], bill['ended']), (20, 60, True), later)
            s = Session.objects.get(pk=sid)
            self.assertEqual((s.billed_minutes, s.end_overridden), (60, False))

    def test_refusals(self):
        sid, item = self.visit()
        self.assertEqual(self.remove(sid, item, reason=' ').status_code, 400)
        for bad in (0, -1, 3, 'x', 'NaN'):
            self.assertEqual(self.remove(sid, item, quantity=bad).status_code, 400, bad)
        with self.clock(60):
            self.checkout(sid)
            time_line = Session.objects.get(pk=sid).lines.get().order_item
            self.assertEqual(self.remove(sid, time_line).status_code, 400)
            self.pay(self.order_of(sid), 'cash')
            self.assertEqual(self.remove(sid, item).status_code, 400)
        item.refresh_from_db()
        self.assertFalse(item.is_void)

    def test_money_already_taken_is_not_lost(self):
        sid, item = self.visit()
        self.now = 30
        with self.clock(30):
            part = self.post(reverse('workspace:session_deposit', args=[sid]), {'amount': 80})
            self.pay(part['order_id'], 'cash')
            self.assertEqual(self.remove(sid, item).status_code, 400)
        item.refresh_from_db()
        self.assertFalse(item.is_void)

    def test_reception_needs_a_manager(self):
        sid, item = self.visit()
        self.client.force_login(self.desk)
        self.assertEqual(self.remove(sid, item).status_code, 400)
        self.assertEqual(self.remove(sid, item, approver_username='owner', approver_password='no').status_code, 400)
        self.assertEqual(self.remove(sid, item, approver_username='owner', approver_password='x').json()['status'], 'ok')

    def owing(self, **customer):
        for k, v in customer.items():
            setattr(self.sara, k, v)
        self.sara.save()
        sid, _item = self.visit(customer_id=self.sara.pk)
        with self.clock(60):
            self.checkout(sid)                       # 20 time + 80 cafe
        return sid

    def test_blacklisted_pays_in_full(self):
        sid = self.owing(is_blacklisted=True)
        r = self.close(sid, customer_id=self.sara.pk)
        self.assertEqual(r.status_code, 400)
        self.assertTrue(Order.objects.get(pk=self.order_of(sid)).is_open)
        self.assertEqual(self.close(sid, 'cash', received_amount='50', customer_id=self.sara.pk).status_code, 400)
        self.assertEqual(self.close(sid, 'cash').json()['status'], 'ok')

    def test_debt_limit(self):
        before = self.sara.get_balance()
        sid = self.owing(credit_limit=before + D('100'))
        self.client.force_login(self.desk)
        self.assertEqual(self.close(sid, customer_id=self.sara.pk).json()['status'], 'ok', 'exactly the limit is fine')
        again, _i = self.visit_as_owner()
        self.client.force_login(self.desk)
        r = self.close(again, customer_id=self.sara.pk)
        self.assertTrue(r.json().get('needs_manager'), r.content)
        self.assertEqual(self.close(again, customer_id=self.sara.pk, approver_username='owner', approver_password='bad').status_code, 400)
        r = self.close(again, customer_id=self.sara.pk, approver_username='owner', approver_password='x')
        self.assertEqual(r.json()['status'], 'ok', r.content)
        self.assertEqual(ApprovalRequest.objects.filter(kind='over_credit_limit', approved_by=self.owner).count(), 1)

    def visit_as_owner(self):
        self.client.force_login(self.rec)
        sid, item = self.visit(customer_id=self.sara.pk)
        with self.clock(60):
            self.checkout(sid)
        return sid, item

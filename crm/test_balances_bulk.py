"""
Customer.balances_for() — the balance of many customers in three queries.

It is the one balance formula (get_balance() is the same method for a single customer), so
these tests pin the rules it must keep: an invoice with several lines counts once, voided
and item-less invoices do not count, and manual debts / payments / opening balance are all
included. The cashier's customer picker and the customers page both rely on it.
"""
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase

from crm.models import Customer, CustomerPayment
from sales.models import Order, OrderItem


class BulkBalanceTests(TestCase):
    def setUp(self):
        self.u = User.objects.create_user('bulk', password='x')
        self.a = Customer.objects.create(first_name='A', last_name='One', phone='B1',
                                         opening_balance=Decimal('50'))
        self.b = Customer.objects.create(first_name='B', last_name='Two', phone='B2')
        self.c = Customer.objects.create(first_name='C', last_name='Three', phone='B3')

    def _order(self, customer, total, received, lines=1, status=None):
        o = Order.objects.create(user=self.u, customer=customer, total_amount=Decimal(total),
                                 subtotal_amount=Decimal(total), received_amount=Decimal(received),
                                 cash_paid=Decimal(received))
        for _ in range(lines):
            OrderItem.objects.create(order=o, product=None, quantity=Decimal('1'),
                                     price=Decimal(total) / max(lines, 1))
        if status:
            o.status = status
            o.save(update_fields=['status'])
        return o

    def test_rules(self):
        # A: opening 50, a 3-line invoice of 300 with 100 paid (must count ONCE: +200),
        #    a voided invoice (ignored), an item-less invoice (ignored),
        #    a manual debt of 25 and a payment of 40  ->  50 + 200 + 25 - 40 = 235
        self._order(self.a, '300', '100', lines=3)
        self._order(self.a, '999', '0', status=Order.STATUS_VOID)
        self._order(self.a, '777', '0', lines=0)
        CustomerPayment.objects.create(customer=self.a, user=self.u, amount=Decimal('25'),
                                       transaction_type='debt')
        CustomerPayment.objects.create(customer=self.a, user=self.u, amount=Decimal('40'),
                                       transaction_type='payment')
        # B: paid 30 more than the invoice -> the shop owes them 30
        self._order(self.b, '70', '100', lines=2)
        # C: nothing at all

        balances = Customer.balances_for(Customer.objects.all())

        self.assertEqual(balances[self.a.pk], Decimal('235'))
        self.assertEqual(balances[self.b.pk], Decimal('-30'))
        self.assertEqual(balances[self.c.pk], Decimal('0'))

    def test_matches_get_balance_for_everyone(self):
        self._order(self.a, '120', '20', lines=2)
        self._order(self.b, '80', '80')
        CustomerPayment.objects.create(customer=self.b, user=self.u, amount=Decimal('15'),
                                       transaction_type='debt')
        customers = list(Customer.objects.all())
        balances = Customer.balances_for(customers)
        for cust in customers:
            self.assertEqual(balances[cust.pk], cust.get_balance())

    def test_three_queries_however_many_customers(self):
        for i in range(12):
            cust = Customer.objects.create(first_name='N', last_name=str(i), phone='N%d' % i)
            self._order(cust, '10', '0')
        customers = list(Customer.objects.all())
        with self.assertNumQueries(2):  # invoices + payments log; customers are already loaded
            Customer.balances_for(customers)

    def test_empty_list(self):
        self.assertEqual(Customer.balances_for([]), {})

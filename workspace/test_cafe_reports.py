"""Every sales report counts cafe items sold at the cashier AND those ordered from the
reception for a visit: one coffee + one latte at each, then each report is read back."""
import json
from decimal import Decimal

from django.urls import reverse

from products.models import Warehouse
from sales.models import Order

from .test_accounting import AccountingTestBase

D = Decimal


class CafeReportsCountBothScreensTests(AccountingTestBase):

    def setUp(self):
        # one shop, one selling branch — as in a real install
        Warehouse.objects.exclude(pk=self.branch.pk).update(is_sales_point=False)
        self.shift = self.open_shift(-10, self.owner, '500')
        self.client.force_login(self.owner)
        # the cashier
        r = self.client.post(reverse('submit_order_ajax'), data=json.dumps({
            'items': [{'product_id': self.coffee.pk, 'quantity': 1, 'price': 30},
                      {'product_id': self.latte.pk, 'quantity': 1, 'price': 40}],
            'cash_paid': 70, 'order_type': 'takeaway', 'skip_kitchen': True,
            'warehouse_id': self.branch.pk,
        }), content_type='application/json').json()
        self.assertEqual(r.get('status'), 'success', r)
        # the reception, for a visit
        with self.clock(0):
            sid = self.check_in(guest_name='Ali')
        with self.clock(30):
            self.post(reverse('restaurant:waiter_add_items_no_table', args=[self.order_of(sid)]),
                      {'items': [{'product_id': self.coffee.pk, 'quantity': 1},
                                 {'product_id': self.latte.pk, 'quantity': 1}]})
        with self.clock(60):
            self.checkout(sid)
            self.pay(self.order_of(sid), 'cash')
        self.assertEqual(Order.objects.count(), 2)

    def page(self, name, **params):
        r = self.client.get(reverse(name), params)
        self.assertEqual(r.status_code, 200, name)
        return r

    def test_best_sellers(self):
        r = self.page('restaurant:product_sales_report', period='all')
        rows = {row['product'].name: row['quantity'] for c in r.context['categories'] for row in c['rows']}
        self.assertEqual(rows.get('Coffee'), D('2'), rows)
        self.assertEqual(rows.get('Latte'), D('2'), rows)

    def test_sales_by_section(self):
        r = self.page('restaurant:category_sales_report', period='all')
        rows = {row['category'].name: row['quantity'] for row in r.context['rows']}
        self.assertEqual(rows.get('Snacks & bottles'), D('2'), rows)
        self.assertEqual(rows.get('Hot drinks'), D('2'), rows)

    def test_raw_material_use(self):
        r = self.page('restaurant:raw_material_usage_report', period='all')
        used = {row['material'].name: row['consumed'] for row in r.context['rows']}
        self.assertEqual(used.get('Milk'), D('2'), used)

    def test_sold_items(self):
        r = self.page('sold_items_report')
        text = r.content.decode()
        self.assertIn('Coffee', text)
        self.assertIn('Latte', text)

    def test_profitability(self):
        r = self.page('financial:profitability')
        rows = {row['name']: row['qty'] for row in r.context['rows']}
        self.assertEqual(rows.get('Coffee'), D('2'), rows)
        self.assertEqual(rows.get('Latte'), D('2'), rows)

    def test_sales_analytics(self):
        a = self.page('financial:sales_analytics').context['a']
        self.assertEqual(a['summary']['invoices'], 2)
        sold = {row['product__name']: row['qty'] for row in a['best_qty']}
        self.assertEqual(sold.get('Coffee'), D('2'), sold)
        self.assertEqual(sold.get('Latte'), D('2'), sold)

    def test_cafe_reports_leave_out_time_charges(self):
        r = self.page('restaurant:product_sales_report', period='all')
        names = [row['product'].name for c in r.context['categories'] for row in c['rows']]
        self.assertFalse([n for n in names if n.startswith('وقت')], names)

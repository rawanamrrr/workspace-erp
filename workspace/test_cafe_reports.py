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


class ReportsAddUpInTheDatabaseTests(CafeReportsCountBothScreensTests):
    """The busy-year speed-up adds figures up in the database; they must equal what the
    old line-by-line way gave (revenue, cost, profit, tax)."""

    def test_profit_and_tax_match_line_by_line(self):
        from financial.reports import profitability, sales_analytics
        from sales.models import OrderItem, orders_vat_total
        Order.objects.filter(pk=Order.objects.first().pk).update(
            vat_rate_snapshot=D('14'), vat_included_snapshot=True)
        Order.objects.filter(pk=Order.objects.last().pk).update(
            vat_rate_snapshot=D('14'), vat_included_snapshot=False, vat_amount=D('5.25'))
        lines = OrderItem.objects.filter(is_void=False).exclude(order__status='void')
        rows, totals = profitability()
        self.assertEqual(totals['revenue'], sum((it.subtotal for it in lines), D('0')))
        self.assertEqual(totals['cogs'], sum((it.cogs for it in lines), D('0')))
        by_name = {r['name']: r for r in rows}
        self.assertEqual(by_name['Coffee']['qty'], D('2'))
        top = {r['name']: r['profit'] for r in sales_analytics()['top_profit']}
        self.assertEqual(top['Latte'], sum((it.gross_profit for it in lines if it.product.name == 'Latte'), D('0')))
        orders = Order.objects.active()
        self.assertEqual(orders_vat_total(orders),
                         sum(((o.vat_breakdown() or {}).get('tax') or D('0') for o in orders), D('0')))
        self.assertEqual(orders_vat_total(orders, included_only=True),
                         sum((vb['tax'] for vb in (o.vat_breakdown() for o in orders) if vb and vb['included']), D('0')))
        self.assertGreater(orders_vat_total(orders), D('5.25'))

    def test_long_reports_show_latest_rows_with_full_totals(self):
        r = self.page('sold_items_report')
        from products.models import StockTransaction
        out = StockTransaction.objects.filter(transaction_type='OUT')
        self.assertEqual(r.context['total_quantity'], sum((t.quantity for t in out), D('0')))
        self.assertEqual(r.context['total_revenue'], sum((t.total_price for t in out), D('0')))
        self.assertFalse(r.context['rows_cut'])
        r = self.page('order_report')
        self.assertEqual(r.context['count'], 2)
        self.assertFalse(r.context['rows_cut'])


class ReceptionMenuMatchesCashierTests(AccountingTestBase):
    """An item added to the menu shows at the reception exactly as at the cashier: with no
    category, or in a category switched off — but never a raw material or a time line."""

    def test_same_items_as_the_cashier(self):
        from products.models import Category, Product
        off = Category.objects.create(name='Off section', is_active=False)
        Product.objects.create(name='No section tea', price_retail=10, cost_price=2, sku='T-NOCAT')
        Product.objects.create(name='Off section cake', price_retail=20, cost_price=5, sku='T-OFF', category=off)
        Product.objects.create(name='Raw sugar', price_retail=1, cost_price=1, sku='T-RAW', is_raw_material=True)
        self.client.force_login(self.owner)
        names = {i['name'] for i in self.client.get(reverse('workspace:cafe_menu'),
                 HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['items']}
        self.assertTrue({'No section tea', 'Off section cake', 'Coffee'} <= names, names)
        self.assertNotIn('Raw sugar', names)
        self.assertFalse(any(n.startswith('وقت') for n in names), names)


class OpenCashierScreenSeesChangesTests(AccountingTestBase):
    """The fingerprint an open cashier screen checks changes when the menu or the customer
    list changes, and NOT on an ordinary sale (stock moving)."""

    def stamp(self):
        return self.client.get(reverse('menu_stamp_api')).json()['stamp']

    def test_changes_with_menu_and_customers_not_with_sales(self):
        self.client.force_login(self.owner)
        first = self.stamp()
        self.assertIn(first, self.client.get(reverse('pos_view')).content.decode())
        self.coffee.stock_quantity = (self.coffee.stock_quantity or 0) + 5
        self.coffee.save()                       # stock moved, nothing on screen changed
        self.assertEqual(self.stamp(), first)
        self.coffee.price_retail = 99
        self.coffee.save()
        second = self.stamp()
        self.assertNotEqual(second, first)
        from crm.models import Customer
        Customer.objects.create(first_name='New', phone='01099999999')
        self.assertNotEqual(self.stamp(), second)

    def test_reception_refresh_brings_bookings_and_shift(self):
        self.client.force_login(self.owner)
        d = self.client.get(reverse('workspace:bookings') + '?live=1',
                            HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()
        self.assertEqual(d['status'], 'ok')
        self.assertIn('bookings', d)
        self.assertIn('upcoming', d)
        self.assertIn('shift_open', d)


class ServicesSectionItemsTests(AccountingTestBase):
    """An item staff put in «خدمات مساحة العمل» (printing…) shows at the reception, but the
    system's own time / package / deposit lines in that section never do."""

    def test_dashboard_best_sellers_leave_out_time_and_plans(self):
        from workspace.services import time_product
        time_product('open_space')
        self.client.force_login(self.owner)
        html = self.client.get('/').content.decode()
        self.assertNotIn('WS-TIME', html)

    def test_product_screens_leave_out_time_and_plans(self):
        from workspace.services import time_product
        time_product('open_space')
        self.client.force_login(self.owner)
        for url in ('/products/products/', '/products/products/quick-edit/', '/products/products/bulk-price/',
                    '/products/products/bulk-cost-price/', '/products/transactions/'):
            self.assertNotIn('WS-TIME', self.client.get(url).content.decode(), url)

    def test_staff_item_in_services_section_shows(self):
        from products.models import Product
        from workspace.services import _service_category, time_product
        time_product('shared')
        Product.objects.create(name='Printing', price_retail=5, cost_price=1, sku='PRN-1',
                               category=_service_category())
        self.client.force_login(self.owner)
        names = {i['name'] for i in self.client.get(reverse('workspace:cafe_menu'),
                 HTTP_X_REQUESTED_WITH='XMLHttpRequest').json()['items']}
        self.assertIn('Printing', names)
        self.assertFalse(any(n.startswith('وقت') for n in names), names)

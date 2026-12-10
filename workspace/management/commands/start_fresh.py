"""
start_fresh — clear the old cafe's trading history so the workspace starts with clean books.

KEEPS   users, roles and permissions, system settings and licence, the menu (categories,
        products, recipes, modifiers), customers, suppliers, the chart of accounts, spaces
        and plans, and the stock that is on the shelves now (it becomes the opening stock).
WIPES   invoices, returns, shifts, cash transactions, the journal, expenses, purchases,
        stock movements, customer / supplier payments, visits, bookings, subscriptions,
        payslips, advances, attendance history, notifications and logs.
RESETS  customer and supplier opening balances, account balances, document numbering and
        table status to zero.

Nothing is changed unless you pass --confirm with the database's own name:

    python manage.py start_fresh                       # dry run: shows what would happen
    python manage.py start_fresh --confirm db.sqlite3  # really do it (backs up first)

Options:
    --keep-attendance   keep attendance records and device punches
    --no-backup         skip the automatic backup (only if you already have one)
"""
import os
from decimal import Decimal

from django.apps import apps
from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

# Every model must be in exactly one of these two lists. A model that is in neither stops
# the command, so a table added later can never be wiped (or left full of old data) by accident.
KEEP = {
    # people, access, configuration
    'auth.User', 'auth.Group', 'auth.Permission', 'contenttypes.ContentType', 'sessions.Session',
    'admin.LogEntry', 'accounts.Role', 'accounts.UserProfile',
    'settings.SystemSetting', 'settings.SystemPolicy',
    'licensing.DeveloperAccount', 'licensing.Device', 'licensing.MasterStore',
    'licensing.SystemLicense', 'licensing.TokenLog',
    'attendance_devices.AttendanceDevice', 'attendance_devices.AttendanceDeviceCredential',
    'attendance_devices.DeviceEmployeeMapping',
    'financial.EmployeeSalary', 'financial.DealDiscount',
    # master data
    'crm.Customer', 'products.Supplier', 'products.SupplierProduct', 'financial.Account',
    'products.Category', 'products.Kind', 'products.Product', 'products.ProductCosting',
    'products.ProductImage', 'products.ProductPriceBreak', 'products.ProductVariant',
    'products.Size', 'products.UnitOfMeasure', 'products.Warehouse',
    'restaurant.KitchenStation', 'restaurant.MenuModifier', 'restaurant.MenuModifierGroup',
    'restaurant.Recipe', 'restaurant.RecipeItem', 'restaurant.SubRecipe', 'restaurant.SubRecipeItem',
    'restaurant.Section', 'restaurant.Table',
    'workspace.Space', 'workspace.Plan', 'workspace.SpaceRate', 'workspace.DiscountCode',
    # stock on the shelves (kept as opening stock; tidied below)
    'products.WarehouseStock', 'products.StockBatch',
    # numbering (kept as a table, counters restart below)
    'sales.DocumentSequence',
}

WIPE = {
    # sales
    'sales.Order', 'sales.OrderItem', 'sales.OrderRevision', 'sales.ReturnInvoice', 'sales.ReturnItem',
    'sales.Draft', 'sales.SavedOrder', 'sales.SavedOrderItem', 'sales.Expense', 'sales.OtherIncome',
    'sales.CashSettlement',
    # money
    'financial.Transaction', 'financial.JournalEntry', 'financial.JournalLine', 'financial.DailyShift',
    'financial.ShiftEmailLog', 'financial.PeriodLock', 'financial.Payslip', 'financial.PayslipAdjustment',
    'financial.EmployeeAdvance',
    'crm.CustomerPayment', 'crm.PaymentAllocation',
    # purchasing and stock movements
    'products.PurchaseInvoice', 'products.PurchaseInvoiceItem', 'products.PurchaseOrder',
    'products.PurchaseOrderItem', 'products.PurchaseReturn', 'products.PurchaseReturnItem',
    'products.SupplierPayment', 'products.StockTransaction', 'products.StockCount', 'products.StockCountItem',
    # workspace activity
    'workspace.Session', 'workspace.SessionEvent', 'workspace.SessionLine', 'workspace.SessionPause',
    'workspace.SessionSeat', 'workspace.SessionSegment', 'workspace.Booking',
    'workspace.Subscription', 'workspace.SubscriptionLog', 'workspace.SessionDeposit',
    # logs and inbox
    'notifications.Notification', 'accounts.ApprovalRequest', 'accounts.PasswordResetCode',
    'accounts.SystemError', 'accounts.UserActivityLog', 'accounts.UserIPHistory',
}

# Wiped unless --keep-attendance is given.
ATTENDANCE = {'financial.AttendanceRecord', 'attendance_devices.DevicePunch', 'attendance_devices.DeviceSyncLog'}

OPENING_NOTE = 'رصيد أول المدة'


def _label(model):
    return model._meta.label


class Command(BaseCommand):
    help = "Clear the old trading history (dry run unless --confirm <database name> is given)."

    def add_arguments(self, parser):
        parser.add_argument('--confirm', default='', metavar='DATABASE_NAME',
                            help="Type the database's name to really wipe. Without it nothing changes.")
        parser.add_argument('--keep-attendance', action='store_true', help="Keep attendance records and device punches.")
        parser.add_argument('--no-backup', action='store_true', help="Do not take the automatic backup first.")

    # ── planning ────────────────────────────────────────────────────────────────────────
    def _plan(self, keep_attendance):
        keep, wipe = set(KEEP), set(WIPE)
        (keep if keep_attendance else wipe).update(ATTENDANCE)
        models = [m for m in apps.get_models(include_auto_created=False) if not m._meta.proxy and m._meta.managed]
        labels = {_label(m) for m in models}
        unknown = sorted(labels - keep - wipe)
        if unknown:
            raise CommandError("These tables are not classified as keep or wipe — decide in start_fresh.py first: "
                               + ', '.join(unknown))
        both = sorted(keep & wipe)
        if both:
            raise CommandError("Listed as both keep and wipe: " + ', '.join(both))
        wipe_models = [m for m in models if _label(m) in wipe]
        keep_models = [m for m in models if _label(m) in keep]

        # A kept row pointing at a wiped row must be able to let go of it.
        to_null, blockers = [], []
        for m in keep_models:
            for f in m._meta.fields:
                if f.is_relation and f.related_model and _label(f.related_model) in wipe:
                    (to_null if f.null else blockers).append((m, f))
        if blockers:
            raise CommandError("Kept tables that cannot be detached from wiped ones: " + ', '.join(
                '%s.%s' % (_label(m), f.name) for m, f in blockers))

        # Many-to-many link tables that touch a wiped table go too.
        link_tables = []
        for m in models:
            for f in m._meta.local_many_to_many:
                through = f.remote_field.through
                if through._meta.auto_created and (_label(m) in wipe or _label(f.related_model) in wipe):
                    link_tables.append(through)
        return keep_models, wipe_models, to_null, link_tables

    def _db_name(self):
        name = str(settings.DATABASES['default']['NAME'])
        return os.path.basename(name) if 'sqlite3' in settings.DATABASES['default']['ENGINE'] else name

    # ── run ─────────────────────────────────────────────────────────────────────────────
    def handle(self, *args, **opts):
        keep_models, wipe_models, to_null, link_tables = self._plan(opts['keep_attendance'])
        db = settings.DATABASES['default']
        db_name = self._db_name()
        out = self.stdout.write

        out('')
        out('Database : %s  (%s)' % (db['NAME'], db['ENGINE'].rsplit('.', 1)[-1]))
        out('')
        out(self.style.WARNING('WILL BE WIPED'))
        total = 0
        for m in sorted(wipe_models, key=_label):
            n = m.objects.count()
            total += n
            if n:
                out('  %-44s %7d' % (_label(m), n))
        out('  %-44s %7d' % ('TOTAL ROWS', total))
        out('')
        out(self.style.SUCCESS('WILL BE KEPT'))
        for m in sorted(keep_models, key=_label):
            n = m.objects.count()
            if n:
                out('  %-44s %7d' % (_label(m), n))
        out('')
        out('RESET TO ZERO: customer and supplier opening balances, account balances, document')
        out('numbering, table status. Stock on the shelves is kept as opening stock.')
        out('')

        if not opts['confirm']:
            out(self.style.NOTICE('Dry run — nothing was changed. To really do it:'))
            out('    python manage.py start_fresh --confirm %s' % db_name)
            return
        if opts['confirm'] != db_name:
            raise CommandError('--confirm must be exactly the database name "%s". Nothing was changed.' % db_name)

        if not opts['no_backup']:
            out('Backing up first...')
            call_command('backup_db', stdout=self.stdout)   # raises if the backup fails → we stop here

        with transaction.atomic():
            # Django's foreign keys are checked when the transaction commits, so the order of
            # the deletes does not matter — an inconsistency would roll everything back.
            for m, f in to_null:
                m.objects.exclude(**{f.name: None}).update(**{f.name: None})
            for through in link_tables:
                through.objects.all()._raw_delete(connection.alias)
            for m in wipe_models:
                m.objects.all()._raw_delete(connection.alias)
            self._reset_master_data()
            self._opening_stock()

        out(self.style.SUCCESS('Done. %d rows removed; the books start clean.' % total))

    def _reset_master_data(self):
        from crm.models import Customer
        from financial.models import Account
        from products.models import Supplier
        from restaurant.models import Table
        from sales.models import DocumentSequence

        zero = Decimal('0.00')
        Customer.objects.exclude(opening_balance=zero).update(opening_balance=zero)
        Supplier.objects.exclude(opening_balance=zero).update(opening_balance=zero)
        Account.objects.exclude(balance=zero).update(balance=zero)
        DocumentSequence.objects.all().delete()
        Table.objects.all().update(status=Table.STATUS_FREE, reserved_name='', reserved_phone='',
                                   reserved_party_size=None, reserved_time=None, reserved_notes='')

    def _opening_stock(self):
        """Keep what is on the shelves, as one opening movement per product and warehouse."""
        from django.db.models import F, Sum
        from products.models import Product, StockBatch, StockTransaction, WarehouseStock

        zero = Decimal('0.00')
        # Service lines (workspace time, plans) and oversold items can sit below zero.
        WarehouseStock.objects.filter(quantity__lt=zero).update(quantity=zero)
        # Cost layers: drop the used-up ones; what is left is the opening layer.
        StockBatch.objects.filter(current_quantity__lte=zero).delete()
        StockBatch.objects.update(initial_quantity=F('current_quantity'), is_exhausted=False)

        totals = dict(WarehouseStock.objects.values_list('product_id').annotate(q=Sum('quantity')))
        for product in Product.objects.all():
            quantity = totals.get(product.pk) or zero
            if product.stock_quantity != quantity:
                Product.objects.filter(pk=product.pk).update(stock_quantity=quantity)

        StockTransaction.objects.bulk_create([
            StockTransaction(product_id=ws.product_id, warehouse_id=ws.warehouse_id, transaction_type='ADJ',
                             quantity=ws.quantity, note=OPENING_NOTE, reference_number='OPENING')
            for ws in WarehouseStock.objects.filter(quantity__gt=zero)
        ])

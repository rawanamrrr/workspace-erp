from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.db.models import Sum, Q, Count, F, ExpressionWrapper, DecimalField, Value, Case, When
from django.db.models.functions import ExtractHour
from .models import DailyShift, Transaction, Account, ShiftEmailLog
from .forms import StartShiftForm, CloseShiftForm, TransactionForm, AccountForm
from decimal import Decimal
from sales.models import Order, OrderItem, ReturnInvoice
from products.models import Product
from django.core.paginator import Paginator
from django.template.loader import render_to_string
from django.core.mail import EmailMessage
from django.core.mail.backends.smtp import EmailBackend
from django.conf import settings
from settings.models import SystemSetting
from accounts.permissions import require_permission, require_profit_view, require_granular_action, cashier_can_open_shift, cashier_can_close_shift, has_permission  # RBAC (Phase 3.1) + profit gate (3.2)
from django.core.exceptions import PermissionDenied
import logging
import re
from datetime import timedelta
import json
from django.views.decorators.http import require_POST

logger = logging.getLogger(__name__)

# See Account.exclude_dead_duplicates() — filters out the dead coded
# chart-of-accounts duplicates from account-selection querysets.
_exclude_dead_coded_accounts = Account.exclude_dead_duplicates


def _get_shift_orders(shift):
    linked_orders = shift.order_set.all().order_by('-created_at')
    if linked_orders.exists():
        return linked_orders

    # Fallback 1: derive order IDs from SALE transactions bound to this shift
    sale_tx = shift.transactions.filter(transaction_type='SALE').only('description')
    ids = []
    for t in sale_tx:
        m = re.search(r'#(\d+)', t.description or '')
        if m:
            ids.append(int(m.group(1)))
    if ids:
        q = Order.objects.filter(id__in=ids).order_by('-created_at')
        if q.exists():
            return q

    # Fallback 2: time range with a small grace window for edge timing issues
    end_t = shift.end_time if shift.end_time else timezone.now()
    start_t = shift.start_time - timedelta(minutes=5)
    return Order.objects.filter(created_at__range=(start_t, end_t)).select_related('customer').order_by('-created_at')


def send_shift_report_email(shift, base_url):
    try:
        settings_obj = SystemSetting.objects.first()
        if not settings_obj:
            ShiftEmailLog.objects.create(shift=shift, success=False, error_message='SystemSetting not found')
            return

        sender = (settings_obj.gmail_sender_email or '').strip()
        app_password = (settings_obj.gmail_app_password or '').strip()
        recipients = [e.strip() for e in (settings_obj.email_recipients or '').split(',') if e.strip()][:5]

        if not sender or not app_password or not recipients:
            ShiftEmailLog.objects.create(shift=shift, success=False, error_message='Missing sender/app password/recipients')
            return

        start_t = shift.start_time
        end_t = shift.end_time or timezone.now()
        orders = _get_shift_orders(shift).select_related('customer')
        order_ids = list(orders.values_list('id', flat=True))

        returns = ReturnInvoice.objects.filter(created_at__range=(start_t, end_t)).select_related('customer', 'original_order').order_by('-created_at')
        expenses_withdrawals = Transaction.objects.filter(
            shift=shift,
            transaction_type__in=['EXPENSE', 'WITHDRAWAL']
        ).order_by('-created_at')

        # Manual / other transactions (transfers, deposits, income, supplier payments)
        manual_transactions = Transaction.objects.filter(
            shift=shift,
            transaction_type__in=['TRANSFER', 'DEPOSIT', 'INCOME', 'SUPPLIER_PAYMENT']
        ).select_related('account', 'to_account', 'created_by').order_by('-created_at')

        totals = orders.aggregate(
            sales_count=Count('id'),
            sales_total=Sum('total_amount'),
            cash_total=Sum('cash_paid'),
            wallet_total=Sum('wallet_paid'),
            instapay_total=Sum('instapay_paid'),
            visa_total=Sum('visa_paid'),
        )
        sales_count = totals.get('sales_count') or 0
        other_total = (totals.get('wallet_total') or Decimal('0.00')) + (totals.get('instapay_total') or Decimal('0.00'))

        refund_cash_total = Transaction.objects.filter(
            shift=shift,
            transaction_type='REFUND'
        ).aggregate(v=Sum('amount'))['v'] or Decimal('0.00')

        # SECTION 6: TOP PRODUCTS
        item_revenue_expr = ExpressionWrapper(F('quantity') * F('price'), output_field=DecimalField(max_digits=14, decimal_places=2))
        top_products = (
            OrderItem.objects
            .filter(order_id__in=order_ids)
            .values('product__name', 'product__id')
            .annotate(total_qty=Sum('quantity'), total_revenue=Sum(item_revenue_expr))
            .order_by('-total_qty')[:10]
        ) if order_ids else []

        # SECTION 7: RUSH HOURS
        rush_hours = (
            orders
            .annotate(hour=ExtractHour('created_at'))
            .values('hour')
            .annotate(invoice_count=Count('id'), total_sales=Sum('total_amount'))
            .order_by('-invoice_count', 'hour')[:5]
        ) if sales_count > 0 else []
        rush_hours = list(rush_hours)
        max_rush_count = max([r.get('invoice_count') or 0 for r in rush_hours], default=0)
        for row in rush_hours:
            hour = int(row.get('hour') or 0)
            suffix = 'ص' if hour < 12 else 'م'
            hour12 = hour % 12
            if hour12 == 0:
                hour12 = 12
            row['hour_label'] = f"{hour12:02d}:00 {suffix}"
            count_val = row.get('invoice_count') or 0
            row['bar_width'] = int((count_val / max_rush_count) * 200) if max_rush_count > 0 else 0

        # SECTION 8: LOW / OUT OF STOCK
        try:
            Product._meta.get_field('min_stock_alert')
            low_stock = Product.objects.filter(
                stock_quantity__gt=0,
                stock_quantity__lte=F('min_stock_alert')
            ).order_by('stock_quantity')[:30]
        except Exception:
            if any(f.name == 'low_stock_threshold' for f in Product._meta.fields):
                low_stock = Product.objects.filter(
                    stock_quantity__gt=0,
                    stock_quantity__lte=F('low_stock_threshold')
                ).order_by('stock_quantity')[:30]
            else:
                low_threshold = getattr(settings, 'LOW_STOCK_THRESHOLD', 5)
                low_stock = Product.objects.filter(
                    stock_quantity__gt=0,
                    stock_quantity__lte=low_threshold
                ).order_by('stock_quantity')[:30]

        out_of_stock = Product.objects.filter(stock_quantity__lte=0).order_by('name')[:30]

        # SECTION 9: PROFIT ANALYSIS
        profit_analysis = []
        winners = []
        losers = []
        products_missing_cost = 0
        profit_summary = {
            'total_revenue': Decimal('0.00'),
            'total_cost': Decimal('0.00'),
            'total_profit': Decimal('0.00'),
            'margin_percent': Decimal('0.00'),
        }

        if sales_count > 0 and order_ids:
            base_items = OrderItem.objects.filter(order_id__in=order_ids, is_void=False)
            products_missing_cost = (
                base_items
                .filter(Q(product__cost_price__isnull=True) | Q(product__cost_price__lte=0))
                .values('product_id')
                .distinct()
                .count()
            )

            valid_items = base_items.filter(product__cost_price__gt=0)
            profit_qs = (
                valid_items
                .values('product__name', 'product__id')
                .annotate(
                    total_qty=Sum('quantity'),
                    total_revenue=Sum(item_revenue_expr),
                    total_cost=Sum(ExpressionWrapper(F('quantity') * F('product__cost_price'), output_field=DecimalField(max_digits=14, decimal_places=2))),
                )
                .annotate(
                    total_profit=ExpressionWrapper(F('total_revenue') - F('total_cost'), output_field=DecimalField(max_digits=14, decimal_places=2)),
                    profit_margin=Case(
                        When(total_revenue__gt=0, then=ExpressionWrapper((F('total_revenue') - F('total_cost')) * Value(100.0) / F('total_revenue'), output_field=DecimalField(max_digits=7, decimal_places=2))),
                        default=Value(0),
                        output_field=DecimalField(max_digits=7, decimal_places=2),
                    )
                )
                .order_by('-total_profit')
            )
            profit_analysis = list(profit_qs)
            winners = profit_analysis[:5]
            losers = list(profit_qs.order_by('total_profit')[:5])

            if profit_analysis:
                total_revenue = sum([(p.get('total_revenue') or Decimal('0.00')) for p in profit_analysis], Decimal('0.00'))
                total_cost = sum([(p.get('total_cost') or Decimal('0.00')) for p in profit_analysis], Decimal('0.00'))
                total_profit = total_revenue - total_cost
                margin_percent = (total_profit * Decimal('100') / total_revenue) if total_revenue > 0 else Decimal('0.00')
                profit_summary = {
                    'total_revenue': total_revenue,
                    'total_cost': total_cost,
                    'total_profit': total_profit,
                    'margin_percent': margin_percent,
                }

            for row in winners:
                margin = row.get('profit_margin') or Decimal('0')
                row['margin_bar'] = min(abs(float(margin)), 100.0)
            for row in losers:
                margin = row.get('profit_margin') or Decimal('0')
                row['margin_bar'] = min(abs(float(margin)), 100.0)

        # --- Prepare logo CID for email embedding ---
        logo_cid = ''
        logo_data = None
        logo_mime = 'image/png'
        if settings_obj.logo_base64:
            try:
                import base64 as b64
                raw = settings_obj.logo_base64
                # Strip data URI prefix: "data:image/png;base64,AAAA..."
                if ',' in raw:
                    header_part, b64_part = raw.split(',', 1)
                    if 'jpeg' in header_part or 'jpg' in header_part:
                        logo_mime = 'image/jpeg'
                    else:
                        logo_mime = 'image/png'
                    logo_data = b64.b64decode(b64_part)
                    logo_cid = 'cid:shift_logo'
            except Exception:
                logo_cid = ''
                logo_data = None

        context = {
            'BASE_URL': base_url.rstrip('/'),
            'system_settings': settings_obj,
            'shift': shift,
            'logo_cid': logo_cid,
            'cash_returns_total': refund_cash_total,
            'sales_count': sales_count,
            'sales_total': totals.get('sales_total') or Decimal('0.00'),
            'cash_total': totals.get('cash_total') or Decimal('0.00'),
            'card_total': totals.get('wallet_total') or Decimal('0.00'),
            'visa_total': totals.get('visa_total') or Decimal('0.00'),
            'other_total': other_total,
            'expenses_withdrawals': expenses_withdrawals,
            'manual_transactions': manual_transactions,
            'returns': returns,
            'invoices': orders,
            'top_products': top_products,
            'low_stock': low_stock,
            'out_of_stock': out_of_stock,
            'rush_hours': rush_hours,
            'max_rush_count': max_rush_count,
            'winners': winners,
            'losers': losers,
            'profit_analysis': profit_analysis,
            'products_missing_cost': products_missing_cost,
            'profit_summary': profit_summary,
            'shift_has_sales': sales_count > 0,
        }

        html_body = render_to_string('emails/shift_report.html', context)

        subject = f"تقرير إغلاق الشيفت #{shift.id} - {shift.start_time.date()}"
        backend = EmailBackend(
            host='smtp.gmail.com',
            port=587,
            username=sender,
            password=app_password,
            use_tls=True,
            fail_silently=False
        )
        msg = EmailMessage(subject, html_body, sender, recipients, connection=backend)
        msg.content_subtype = 'html'

        # Embed logo as CID attachment so email clients render it inline
        if logo_data and logo_cid:
            from email.mime.image import MIMEImage
            mime_img = MIMEImage(logo_data, _subtype=logo_mime.split('/')[-1])
            mime_img.add_header('Content-ID', '<shift_logo>')
            mime_img.add_header('Content-Disposition', 'inline', filename='logo.png')
            msg.attach(mime_img)
            msg.mixed_subtype = 'related'

        msg.send()
        ShiftEmailLog.objects.create(shift=shift, success=True, error_message='')
    except Exception as exc:
        ShiftEmailLog.objects.create(shift=shift, success=False, error_message=str(exc))
        logger.exception("Shift email failed for shift %s: %s", shift.id, str(exc))


# ─────────────────────────────────────────────
#  FINANCIAL DASHBOARD
# ─────────────────────────────────────────────

@login_required
@require_permission('financial', 'view')
def financial_dashboard(request):
    """
    لوحة التحكم المالية: تعرض الأرصدة الحالية وحالة الشيفت
    """
    # exclude_dead_duplicates() so the "الحسابات والمحافظ" list on this page doesn't
    # show the same coded-duplicate clutter that /financial/accounts/ had.
    all_accounts = _exclude_dead_coded_accounts(Account.objects.filter(is_active=True))

    # "الحسابات والمحافظ" card: only real money a cafe owner actually checks (cash
    # drawer/wallets/bank) plus "مسحوبات المالك" (their own drawings) — not the nominal
    # double-entry chart-of-accounts rows (الأصول/الخصوم/الإيرادات/المصروفات/COGS/AR/AP/
    # تقييم المخزون/حقوق الملكية...) that the system posts to internally and always sit
    # at a meaningless 0.00 on this dashboard anyway.
    accounts = all_accounts.filter(
        Q(account_type__in=['CASH_DRAWER', 'SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY'])
        | Q(name='مسحوبات المالك')
    )

    # SQLite's SUM() aggregate does its arithmetic in floating point internally, so summing
    # 2+ DecimalField rows can come back as e.g. Decimal('34565.8600000000') instead of
    # Decimal('34565.86') — quantize immediately so that noise never reaches a template
    # (a naive |intcomma or |floatformat can print those extra digits verbatim).
    def _cash_sum(account_type_in):
        raw = accounts.filter(account_type__in=account_type_in).aggregate(Sum('balance'))['balance__sum'] or Decimal('0')
        return Decimal(str(raw)).quantize(Decimal('0.01'))

    total_cash = _cash_sum(['CASH_DRAWER', 'SAFE'])
    total_vodafone = _cash_sum(['VODAFONE_CASH'])
    total_instapay = _cash_sum(['INSTAPAY'])
    total_bank = _cash_sum(['BANK'])

    # GLOBAL shift (not per-user)
    current_shift = DailyShift.objects.filter(is_closed=False).last()

    period = _treasury_period(request)
    recent_transactions = (Transaction.objects.select_related('account', 'created_by')
                           .filter(created_at__date__gte=period['from'], created_at__date__lte=period['to'])
                           .order_by('-created_at')[:150])

    context = {
        'accounts': accounts,
        'total_cash': total_cash,
        'total_vodafone': total_vodafone,
        'total_instapay': total_instapay,
        'total_bank': total_bank,
        'current_shift': current_shift,
        'recent_transactions': recent_transactions,
        'period': period,
    }
    return render(request, 'financial/dashboard.html', context)


TREASURY_PERIODS = [('today', 'اليوم'), ('yesterday', 'أمس'), ('week', 'آخر 7 أيام'),
                    ('month', 'الشهر الحالي'), ('last_month', 'الشهر الماضي'), ('year', 'السنة الحالية'),
                    ('all', 'كامل المدة')]


def _treasury_period(request):
    """The treasury page's chosen period and its money: what came in and went out, and the
    revenue — where monthly things (packages / subscriptions) only count in month-or-longer
    views: a 1,500 monthly subscription sold this morning is not "today's" income."""
    from datetime import date as _date, timedelta as _td
    from sales.models import Order, ReturnInvoice
    from crm.models import CustomerPayment
    from products.models import SupplierPayment
    from workspace.models import Subscription
    from .reports import _movement_summary

    today = timezone.localdate()
    key = request.GET.get('p') or 'today'
    custom_from = parse_date(request.GET.get('from') or '')
    custom_to = parse_date(request.GET.get('to') or '')
    if custom_from or custom_to:
        key = 'custom'
        d_from = custom_from or custom_to
        d_to = custom_to or custom_from
        if d_from > d_to:
            d_from, d_to = d_to, d_from
    elif key == 'yesterday':
        d_from = d_to = today - _td(days=1)
    elif key == 'week':
        d_from, d_to = today - _td(days=6), today
    elif key == 'month':
        d_from, d_to = today.replace(day=1), today
    elif key == 'last_month':
        d_to = today.replace(day=1) - _td(days=1)
        d_from = d_to.replace(day=1)
    elif key == 'year':
        d_from, d_to = today.replace(month=1, day=1), today
    elif key == 'all':
        first = Order.objects.order_by('created_at').values_list('created_at', flat=True).first()
        d_from, d_to = (timezone.localdate(first) if first else today), today
    else:
        key, d_from, d_to = 'today', today, today

    rng = dict(created_at__date__gte=d_from, created_at__date__lte=d_to)
    flow = _movement_summary(
        Order.objects.active().filter(**rng), ReturnInvoice.objects.filter(**rng),
        Transaction.objects.filter(**rng),
        CustomerPayment.objects.filter(transaction_type='payment', **rng).exclude(
            payment_method__in=['return_credit', 'return_cash_payout']),
        SupplierPayment.objects.filter(date__date__gte=d_from, date__date__lte=d_to))

    # What the customer actually paid for each package: its price plus the tax / service the
    # invoice added on top, so taking it out of a day leaves nothing of it behind.
    packages, packages_count = Decimal('0'), 0
    for sub in Subscription.objects.filter(**rng).select_related('order'):
        o = sub.order
        ratio = (o.total_amount / o.subtotal_amount) if o and o.subtotal_amount else Decimal('1')
        packages += (sub.price_paid * ratio).quantize(Decimal('0.01'))
        packages_count += 1
    # A month or longer: packages are part of the period's income. Shorter: shown apart.
    long_period = key in ('month', 'last_month', 'year', 'all') or (d_to - d_from).days >= 27
    sales_total = flow['sales']['total'] or Decimal('0')
    revenue = sales_total if long_period else max(Decimal('0'), sales_total - packages)

    labels = dict(TREASURY_PERIODS)
    return {
        'key': key, 'from': d_from, 'to': d_to, 'choices': TREASURY_PERIODS,
        'label': labels.get(key, '%s ← %s' % (d_from.isoformat(), d_to.isoformat())),
        'flow': flow, 'revenue': revenue, 'packages': packages, 'packages_count': packages_count,
        'packages_in_revenue': long_period,
    }


# ─────────────────────────────────────────────
#  ACCOUNT MANAGEMENT (CRUD)
# ─────────────────────────────────────────────

@login_required
@require_granular_action('financial', 'accounts', 'financial', 'view')
def account_list(request):
    """إدارة حسابات النظام المالية"""
    accounts = _exclude_dead_coded_accounts(Account.objects.all()).order_by('account_type', 'name')
    total_balance = accounts.filter(is_active=True).aggregate(Sum('balance'))['balance__sum'] or 0
    context = {
        'accounts': accounts,
        'total_balance': total_balance,
    }
    return render(request, 'financial/account_list.html', context)


@login_required
@require_granular_action('financial', 'accounts', 'financial', 'manage')
def account_create(request):
    """إنشاء حساب مالي جديد"""
    if request.method == 'POST':
        form = AccountForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "تم إنشاء الحساب بنجاح.")
            return redirect('financial:account_list')
    else:
        form = AccountForm()
    return render(request, 'financial/account_form.html', {'form': form, 'title': 'إضافة حساب جديد'})


@login_required
@require_permission('financial', 'manage')
def account_edit(request, pk):
    """تعديل حساب مالي"""
    account = get_object_or_404(Account, pk=pk)
    if request.method == 'POST':
        from .models import PeriodLock
        if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
            messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن تعديل رصيد حساب.")
            return redirect('financial:account_list')

        form = AccountForm(request.POST, instance=account)
        if form.is_valid():
            form.save()
            messages.success(request, "تم تحديث الحساب بنجاح.")
            return redirect('financial:account_list')
    else:
        form = AccountForm(instance=account)
    return render(request, 'financial/account_form.html', {'form': form, 'title': f'تعديل: {account.name}', 'account': account})


@login_required
@require_permission('financial', 'view')
def account_detail(request, pk):
    """عرض تفاصيل حساب وسجل معاملاته"""
    account = get_object_or_404(Account, pk=pk)
    transactions_list = Transaction.objects.filter(
        Q(account=account) | Q(to_account=account)
    ).select_related('created_by', 'shift').order_by('-created_at')

    # Date filter
    date_from = request.GET.get('date_from')
    date_to = request.GET.get('date_to')
    if date_from in [None, '', 'None', 'undefined']: date_from = None
    if date_to in [None, '', 'None', 'undefined']: date_to = None

    if date_from:
        transactions_list = transactions_list.filter(created_at__date__gte=date_from)
    if date_to:
        transactions_list = transactions_list.filter(created_at__date__lte=date_to)

    # شيفتات اليوم — same per-shift scoping already used on financial_statement/
    # all_transactions/expense_list.
    from datetime import datetime as _datetime
    from financial.models import get_business_date
    shift_id = request.GET.get('shift')
    if shift_id:
        transactions_list = transactions_list.filter(shift_id=shift_id)
    # شيفتات "اليوم المختار" — يوم واحد بالظبط (من=إلى) يعرض شيفتاته هو، مش شيفتات
    # يوم العمل الحالي دايمًا؛ فترة أطول أو مفيش فلتر خالص = يوم العمل الحالي.
    _single_day = None
    if date_from and date_to and date_from == date_to:
        try:
            _single_day = _datetime.strptime(date_from, '%Y-%m-%d').date()
        except ValueError:
            _single_day = None
    elif not date_from and not date_to:
        _single_day = get_business_date()
    today_shifts = (DailyShift.objects.filter(start_time__date=_single_day)
                     .select_related('employee').order_by('start_time')
                     if _single_day else DailyShift.objects.none())

    # Fix: Correctly calculate In/Out totals including Transfers
    total_in = transactions_list.filter(
        Q(account=account, transaction_type__in=['INCOME', 'DEPOSIT', 'SALE']) |
        Q(to_account=account, transaction_type='TRANSFER')
    ).aggregate(total=Sum('amount'))['total'] or 0
    
    total_out = transactions_list.filter(
        Q(account=account, transaction_type__in=['EXPENSE', 'WITHDRAWAL', 'SUPPLIER_PAYMENT', 'REFUND', 'TRANSFER'])
    ).aggregate(total=Sum('amount'))['total'] or 0

    paginator = Paginator(transactions_list, 30)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'account': account,
        'page_obj': page_obj,
        'stats': {
            'total_in': total_in,
            'total_out': total_out
        },
        'date_from': date_from,
        'date_to': date_to,
        'today_shifts': today_shifts,
        'selected_shift': int(shift_id) if shift_id else None,
    }
    return render(request, 'financial/account_detail.html', context)


# ─────────────────────────────────────────────
#  ALL TRANSACTIONS
# ─────────────────────────────────────────────

@login_required
@require_permission('financial', 'view')
def all_transactions(request):
    """صفحة عرض جميع العمليات المالية مع إحصائيات شاملة وفلترة."""
    transactions = Transaction.objects.select_related('account', 'created_by').all().order_by('-created_at')
    accounts = Account.objects.all()

    # --- Filtering ---
    date_from = request.GET.get('date_from')
    date_to = request.GET.get('date_to')
    if date_from in [None, '', 'None', 'undefined']: date_from = None
    if date_to in [None, '', 'None', 'undefined']: date_to = None

    if date_from:
        transactions = transactions.filter(created_at__date__gte=date_from)
    if date_to:
        transactions = transactions.filter(created_at__date__lte=date_to)

    trans_type = request.GET.get('type')
    if trans_type:
        transactions = transactions.filter(transaction_type=trans_type)

    account_id = request.GET.get('account')
    if account_id:
        transactions = transactions.filter(account_id=account_id)

    # شيفتات اليوم — lets a cashier/manager narrow this page down to just one of
    # today's shifts (or "كل اليوم") instead of only a raw date range, matching the
    # same per-shift scoping close_shift/daily_summary already use elsewhere.
    from datetime import datetime as _datetime
    from financial.models import get_business_date
    shift_id = request.GET.get('shift')
    if shift_id:
        transactions = transactions.filter(shift_id=shift_id)
    _single_day = None
    if date_from and date_to and date_from == date_to:
        try:
            _single_day = _datetime.strptime(date_from, '%Y-%m-%d').date()
        except ValueError:
            _single_day = None
    elif not date_from and not date_to:
        _single_day = get_business_date()
    today_shifts = (DailyShift.objects.filter(start_time__date=_single_day)
                     .select_related('employee').order_by('start_time')
                     if _single_day else DailyShift.objects.none())

    # --- Statistics (FIX: include SUPPLIER_PAYMENT and REFUND in expenses) ---
    stats = transactions.aggregate(
        total_income=Sum('amount', filter=Q(transaction_type__in=['INCOME', 'DEPOSIT', 'SALE'])),
        total_expense=Sum('amount', filter=Q(transaction_type__in=['EXPENSE', 'WITHDRAWAL', 'SUPPLIER_PAYMENT', 'REFUND'])),
        count_total=Count('id'),
        count_sales=Count('id', filter=Q(transaction_type='SALE')),
        count_expense=Count('id', filter=Q(transaction_type='EXPENSE')),
        count_income=Count('id', filter=Q(transaction_type__in=['INCOME', 'DEPOSIT'])),
        count_withdrawal=Count('id', filter=Q(transaction_type='WITHDRAWAL')),
        count_refund=Count('id', filter=Q(transaction_type='REFUND')),
    )

    # SQLite's SUM() does its arithmetic in floating point internally, so summing many
    # DecimalField rows can come back as e.g. Decimal('863201.6300000004') instead of
    # Decimal('863201.63') — quantize immediately, same fix already applied to the
    # dashboard's _cash_sum(), or the extra noise digits print verbatim in the template.
    total_income = Decimal(str(stats['total_income'] or 0)).quantize(Decimal('0.01'))
    total_expense = Decimal(str(stats['total_expense'] or 0)).quantize(Decimal('0.01'))
    net_flow = total_income - total_expense

    paginator = Paginator(transactions, 50)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'page_obj': page_obj,
        'accounts': accounts,
        'stats': stats,
        'net_flow': net_flow,
        'total_income': total_income,
        'total_expense': total_expense,
        'date_from': date_from,
        'date_to': date_to,
        'selected_type': trans_type,
        'selected_account': int(account_id) if account_id else None,
        'transaction_types': Transaction.TRANSACTION_TYPES,
        'today_shifts': today_shifts,
        'selected_shift': int(shift_id) if shift_id else None,
    }
    return render(request, 'financial/all_transactions.html', context)


@login_required
@require_permission('financial', 'view')
def print_all_transactions(request):
    """عرض مخصص لطباعة تقرير العمليات."""
    transactions = Transaction.objects.all().order_by('-created_at')

    date_from = request.GET.get('date_from')
    date_to = request.GET.get('date_to')
    if date_from in [None, '', 'None', 'undefined']: date_from = None
    if date_to in [None, '', 'None', 'undefined']: date_to = None

    if date_from:
        transactions = transactions.filter(created_at__date__gte=date_from)
    if date_to:
        transactions = transactions.filter(created_at__date__lte=date_to)

    trans_type = request.GET.get('type')
    if trans_type:
        transactions = transactions.filter(transaction_type=trans_type)

    account_id = request.GET.get('account')
    if account_id:
        transactions = transactions.filter(account_id=account_id)

    # شيفتات اليوم — mirrors all_transactions' own filter so "طباعة" from that page
    # prints exactly what's on screen, shift filter included.
    shift_id = request.GET.get('shift')
    if shift_id:
        transactions = transactions.filter(shift_id=shift_id)

    stats = transactions.aggregate(
        total_income=Sum('amount', filter=Q(transaction_type__in=['INCOME', 'DEPOSIT', 'SALE'])),
        total_expense=Sum('amount', filter=Q(transaction_type__in=['EXPENSE', 'WITHDRAWAL', 'SUPPLIER_PAYMENT', 'REFUND'])),
        count_total=Count('id')
    )
    total_income = Decimal(str(stats['total_income'] or 0)).quantize(Decimal('0.01'))
    total_expense = Decimal(str(stats['total_expense'] or 0)).quantize(Decimal('0.01'))
    net_flow = total_income - total_expense

    style = request.GET.get('style', 'a4')
    context = {
        'transactions': transactions,
        'stats': stats,
        'total_income': total_income,
        'total_expense': total_expense,
        'net_flow': net_flow,
        'date_from': date_from,
        'date_to': date_to,
        'style': style,
        'generated_at': timezone.now(),
        'user': request.user,
    }
    return render(request, 'financial/print_transactions.html', context)


# ─────────────────────────────────────────────
#  SHIFT MANAGEMENT
# ─────────────────────────────────────────────

def suggested_shift_start_balance():
    """رصيد بداية الوردية المقترح: العد الفعلي لآخر شيفت مغلق، أو رصيد الدرج الحالي احتياطياً."""
    last_closed = DailyShift.objects.filter(is_closed=True).order_by('-end_time').first()
    if last_closed and last_closed.actual_closing_balance is not None:
        return last_closed.actual_closing_balance
    cash_drawer = Account.objects.filter(account_type='CASH_DRAWER').first()
    return cash_drawer.balance if cash_drawer else Decimal('0.00')


def _open_shift(user, start_balance, opening_notes=''):
    """ينشئ شيفت جديد ويضبط رصيد درج الكاشير مع رصيد بداية الوردية المُدخل.

    مشتركة بين صفحة فتح الوردية الكاملة (start_shift) ونافذة فتح الوردية السريعة
    داخل شاشة الكاشير (start_shift_ajax) لتفادي تكرار منطق التسوية.
    """
    start_balance = start_balance or Decimal('0.00')
    shift = DailyShift.objects.create(
        employee=user, start_time=timezone.now(),
        start_balance=start_balance, opening_notes=opening_notes,
    )

    cash_drawer, created = Account.objects.get_or_create(
        account_type='CASH_DRAWER',
        defaults={'name': 'درج الكاشير', 'balance': start_balance}
    )

    if not created:
        system_balance = cash_drawer.balance
        diff = start_balance - system_balance
        if diff != 0:
            # FIX #10: عجز = مصروف إداري (ليس سحب). زيادة = إيداع.
            if diff > 0:
                t_type = 'DEPOSIT'
                t_desc = f"تسوية افتتاحية للشيفت — زيادة نقدية ({diff:+.2f} ج.م)"
            else:
                t_type = 'EXPENSE'
                t_desc = f"عجز افتتاحي في الشيفت ({diff:.2f} ج.م) — يستوجب المراجعة"

            Transaction.objects.create(
                shift=shift, account=cash_drawer, transaction_type=t_type,
                amount=abs(diff), description=t_desc, created_by=user,
            )

    return shift


def _after_shift_redirect(user):
    """Where to send someone once a shift action is done.

    The obvious answer, the financial dashboard, is one a cashier cannot open: they are
    allowed to run their own shift but not to read the branch's finances, so opening or
    closing a shift bounced them straight onto a 403 page. Send anyone without financial
    visibility back to the screen they actually work in.
    """
    from accounts.permissions import has_permission
    if has_permission(user, 'financial', 'view'):
        return redirect('financial:dashboard')
    if has_permission(user, 'pos', 'view'):
        return redirect('pos_view')
    return redirect('dashboard')


@login_required
def start_shift(request):
    """بدء شيفت جديد"""
    if not cashier_can_open_shift(request.user):
        raise PermissionDenied("You do not have permission to open a shift.")

    # منع أي شيفت مكرر — التحقق عالمياً
    if DailyShift.objects.filter(is_closed=False).exists():
        messages.warning(request, "يوجد شيفت مفتوح بالفعل في النظام! يرجى إغلاقه أولاً لضمان دقة الحسابات.")
        return _after_shift_redirect(request.user)

    if request.method == 'POST':
        form = StartShiftForm(request.POST)
        if form.is_valid():
            _open_shift(request.user, form.cleaned_data['start_balance'], form.cleaned_data.get('opening_notes', ''))
            messages.success(request, "تم فتح الشيفت بنجاح.")
            return _after_shift_redirect(request.user)
    else:
        form = StartShiftForm(initial={'start_balance': suggested_shift_start_balance()})

    return render(request, 'financial/shift_form.html', {'form': form})


@login_required
def start_shift_ajax(request):
    """فتح وردية سريع من داخل شاشة الكاشير (Popup) بدل الانتقال لصفحة منفصلة."""
    if not cashier_can_open_shift(request.user):
        return JsonResponse({'status': 'error', 'message': 'لا تمتلك صلاحية كافية للقيام بهذا الإجراء.'}, status=403)

    if request.method != 'POST':
        return JsonResponse({'status': 'error', 'message': 'Invalid method'}, status=405)

    if DailyShift.objects.filter(is_closed=False).exists():
        return JsonResponse({'status': 'error', 'message': 'يوجد شيفت مفتوح بالفعل في النظام.'}, status=400)

    try:
        start_balance = Decimal(str(request.POST.get('start_balance') or '0'))
    except Exception:
        return JsonResponse({'status': 'error', 'message': 'رصيد بداية غير صالح.'}, status=400)
    if start_balance < 0:
        return JsonResponse({'status': 'error', 'message': 'رصيد بداية الوردية لا يمكن أن يكون سالباً.'}, status=400)

    opening_notes = (request.POST.get('opening_notes') or '').strip()
    shift = _open_shift(request.user, start_balance, opening_notes)
    return JsonResponse({'status': 'success', 'message': 'تم فتح الوردية بنجاح.', 'shift_id': shift.id})


def _alert_shortage(shift, closed_by):
    """A shift closed short: tell every owner/manager at once (the bell on top), so a
    missing amount is seen the same day rather than found later in a report."""
    from settings.policies import get_policy
    from notifications.models import Notification
    from django.contrib.auth.models import User
    from django.urls import reverse
    shortage = -(shift.difference or Decimal('0'))
    try:
        limit = Decimal(str(get_policy('shifts.shortage_alert_amount') or '0'))
    except Exception:
        limit = Decimal('0')
    if shortage <= 0 or shortage <= limit:
        return
    who = closed_by.get_full_name() or closed_by.username
    link = reverse('financial:print_shift_summary', args=[shift.pk])
    for owner in User.objects.filter(is_superuser=True, is_active=True):
        Notification.objects.create(
            recipient=owner, created_by=closed_by, link=link,
            title=f"عجز في الوردية #{shift.pk}: {shortage:.2f} ج",
            message=(f"أُغلقت الوردية #{shift.pk} بعجز {shortage:.2f} ج — المتوقع في الدرج "
                     f"{shift.expected_closing_balance:.2f} ج والمعدود فعلياً {shift.actual_closing_balance or 0:.2f} ج. "
                     f"أغلقها: {who}."),
        )


@login_required
def close_shift(request, pk):
    """إغلاق الشيفت وحساب العجز/الزيادة"""
    if not cashier_can_close_shift(request.user):
        raise PermissionDenied("You do not have permission to close a shift.")
    shift = get_object_or_404(DailyShift, pk=pk)

    end_t = shift.end_time if shift.end_time else timezone.now()

    # 1. مبيعات الفترة (كل المبيعات خلال وقت الشيفت — لا يُقيَّد بمستخدم)
    orders = _get_shift_orders(shift)

    total_sales_amount = orders.aggregate(Sum('total_amount'))['total_amount__sum'] or Decimal('0.00')
    sales_cash = orders.aggregate(Sum('cash_paid'))['cash_paid__sum'] or Decimal('0.00')
    total_collected_wallet = orders.aggregate(Sum('wallet_paid'))['wallet_paid__sum'] or 0
    total_collected_instapay = orders.aggregate(Sum('instapay_paid'))['instapay_paid__sum'] or 0
    total_collected_visa = orders.aggregate(Sum('visa_paid'))['visa_paid__sum'] or 0
    total_collected = orders.aggregate(Sum('received_amount'))['received_amount__sum'] or 0
    total_deferred = total_sales_amount - total_collected

    # 2. معاملات الشيفت على درج الكاشير
    shift_transactions = Transaction.objects.filter(shift=shift, account__account_type='CASH_DRAWER')

    # Exclude _open_shift()'s own opening reconciliation entry — it exists purely to
    # bring the CASH_DRAWER ledger balance up to start_balance, which is already
    # counted via start_bal below. Including it here double-counts that same money.
    added_money = shift_transactions.filter(
        transaction_type__in=['DEPOSIT', 'INCOME']
    ).exclude(description__startswith='تسوية افتتاحية للشيفت').aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # Must mirror shift_x_report's `removed_money`/`supplier_pay` set and
    # DailyShift.calculate_expected_balance() exactly, or a cash supplier payment made
    # mid-shift makes this closing figure disagree with the X-report pulled minutes
    # earlier for the same shift.
    removed_money = shift_transactions.filter(
        transaction_type__in=['EXPENSE', 'WITHDRAWAL', 'REFUND', 'SUPPLIER_PAYMENT']
    ).exclude(description__startswith='عجز افتتاحي في الشيفت').aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # "ملخص العمليات"'s المصروفات/مسحوبات cards are a business-expense summary — every
    # سلفة/راتب/مصروف for the shift regardless of WHICH account paid it (cash, bank,
    # wallet...) — unlike removed_money/drawer_expenses_display right below, which must
    # stay scoped to shift_transactions (CASH_DRAWER only) since those specifically
    # answer "what happened to the physical drawer". Using shift_transactions here too
    # under-counted anything paid from a non-drawer account — e.g. a سلفة paid by bank
    # transfer showed in its preview list below (never drawer-scoped) but not in the
    # "إجمالي المصروفات" total itself, so the two visibly disagreed.
    shift_all_transactions = Transaction.objects.filter(shift=shift)

    # سلفة موظف is posted as a WITHDRAWAL, not an EXPENSE (see financial.advance_create —
    # it's a receivable, not a real operating cost, so it must stay out of removed_money's
    # EXPENSE-only siblings and out of the P&L). But on THIS screen's "ملخص العمليات" the
    # cashier wants to see سلف/رواتب together under "المصروفات", not buried inside the
    # generic "مسحوبات" line next to actual owner drawings — so pull it out of one and
    # into the other for display only; removed_money/expected_balance above are untouched
    # (an advance still correctly reduces the drawer either way, when paid from one).
    advance_display = shift_all_transactions.filter(
        transaction_type='WITHDRAWAL', expense__category='advance'
    ).aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # FIX #11: احسب المسحوبات والمرتجعات منفصلة للعرض
    total_withdrawals_display = shift_all_transactions.filter(
        transaction_type='WITHDRAWAL'
    ).exclude(expense__category='advance').aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    total_refunds_display = shift_all_transactions.filter(
        transaction_type='REFUND'
    ).aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # صرف راتب already posts as a real EXPENSE Transaction (see _pay_payslip) so it's
    # included here automatically; سلفة موظف (WITHDRAWAL) is added in separately above.
    total_expenses_display = (shift_all_transactions.filter(
        transaction_type='EXPENSE'
    ).aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')) + advance_display

    # Same exclusion as removed_money, but scoped to EXPENSE only — for the "حالة الدرج
    # (المتوقع)" breakdown specifically. total_expenses_display above (used in "ملخص
    # العمليات") deliberately keeps the opening-deficit entry since that's a real
    # expense-type transaction that happened this shift; but showing that same
    # unfiltered number as the "− مصروفات" line in the expected-drawer breakdown made
    # the rows not sum to "المتوقع" (which correctly excludes it) — e.g. 0+0+300-4170
    # displayed above a total of 300, since only the total used the filtered figure.
    drawer_expenses_display = shift_transactions.filter(
        transaction_type='EXPENSE'
    ).exclude(description__startswith='عجز افتتاحي في الشيفت').aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # A سلفة موظف paid out of THIS shift's cash drawer already reduced removed_money/
    # expected_balance above like any other WITHDRAWAL — it always has, that part was
    # never broken. What was missing is a matching row here: the breakdown only ever
    # showed "− مصروفات" (EXPENSE-only), so a cash-drawer advance vanished from the
    # displayed rows even though "المتوقع" already accounted for it, making the rows
    # not sum to the total and reading as if it hadn't been deducted at all.
    drawer_advance_display = shift_transactions.filter(
        transaction_type='WITHDRAWAL', expense__category='advance'
    ).aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # Drawer-scoped owner-drawings only (mirrors total_withdrawals_display's own
    # exclusion, but from shift_transactions — CASH_DRAWER accounts — not the unscoped
    # shift_all_transactions total_withdrawals_display uses). Needed as its own figure
    # because this "حالة الدرج" box must reflect only what actually moved the physical
    # drawer, while the "ملخص العمليات" card above it (total_withdrawals) intentionally
    # counts owner drawings from ANY account.
    drawer_withdrawals_display = shift_transactions.filter(
        transaction_type='WITHDRAWAL'
    ).exclude(expense__category='advance').aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # Cash paid out of the drawer to settle a supplier's invoice during this shift — part
    # of `removed_money` above (so it's already subtracted from `expected_balance`), but
    # it never had its own display line, so "حالة الدرج (المتوقع)" showed rows that didn't
    # actually sum to the total whenever a supplier was paid in cash mid-shift.
    total_supplier_payments_display = shift_transactions.filter(
        transaction_type='SUPPLIER_PAYMENT'
    ).aggregate(Sum('amount'))['amount__sum'] or Decimal('0.00')

    # 3. الرصيد المتوقع
    start_bal = shift.start_balance or Decimal('0.00')
    expected_balance = start_bal + sales_cash + added_money - removed_money

    # للعرض — سلفة موظف (WITHDRAWAL) moves into the "المصروفات" preview list too, same
    # display-only reclassification as advance_display/total_expenses_display above.
    all_expenses = Transaction.objects.filter(shift=shift, transaction_type='EXPENSE') | \
        Transaction.objects.filter(shift=shift, transaction_type='WITHDRAWAL', expense__category='advance')
    all_withdrawals = Transaction.objects.filter(
        shift=shift, transaction_type='WITHDRAWAL'
    ).exclude(expense__category='advance')
    all_refunds = Transaction.objects.filter(shift=shift, transaction_type='REFUND')
    other_transactions = Transaction.objects.filter(shift=shift).exclude(
        transaction_type__in=['SALE', 'EXPENSE', 'WITHDRAWAL', 'REFUND']
    )

    # Where the drawer's money can go at the end of a shift: only places that actually
    # hold money (safe, bank, wallets). Listing every account let a receptionist send the
    # day's cash into «Expenses», «Equity» or «COGS» with one click. A fresh install has
    # no safe yet, so one is created the first time it is needed.
    MONEY_TYPES = ('SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY')
    if not Account.objects.filter(account_type='SAFE', is_active=True).exists():
        Account.objects.create(name='الخزنة الرئيسية', account_type='SAFE')
    withdrawal_accounts = Account.objects.filter(
        is_active=True, account_type__in=MONEY_TYPES).order_by('account_type', 'name')

    if request.method == 'POST':
        if not request.user.is_superuser and shift.employee != request.user:
            messages.error(request, "لا يمكنك إغلاق شيفت مستخدم آخر إلا بصلاحيات المدير.")
            return _after_shift_redirect(request.user)

        from .models import PeriodLock
        if PeriodLock.is_locked(shift.start_time) and not has_permission(request.user, 'financial', 'manage'):
            messages.error(request, "الفترة المحاسبية لهذا الشيفت مغلقة، لا يمكن إغلاقه.")
            return _after_shift_redirect(request.user)

        form = CloseShiftForm(request.POST, instance=shift)
        if form.is_valid():
            final_shift = form.save(commit=False)
            final_shift.end_time = timezone.now()
            final_shift.expected_closing_balance = expected_balance
            final_shift.total_sales_cash = sales_cash
            final_shift.total_sales_visa = total_collected_visa

            # FIX #8: احفظ إجمالي المسحوبات
            final_shift.total_withdrawals = total_withdrawals_display
            # احفظ المصروفات والإيرادات
            final_shift.total_expenses = total_expenses_display

            actual = final_shift.actual_closing_balance or Decimal('0.00')
            final_shift.difference = actual - expected_balance
            final_shift.is_closed = True
            final_shift.save()

            # ─── Handle end-of-shift withdrawal/transfer ───
            withdraw_account_id = request.POST.get('withdraw_account_id', '').strip()
            if withdraw_account_id and withdraw_account_id != '0' and actual > 0:
                try:
                    target_account = Account.objects.get(pk=int(withdraw_account_id), is_active=True,
                                                         account_type__in=MONEY_TYPES)
                    cash_drawer = Account.objects.filter(account_type='CASH_DRAWER').first()
                    # العد الفعلي (actual) أكبر من المتوقع (expected) — فيه زيادة حقيقية في
                    # الدرج (مثلاً عميل دفع أكتر بالغلط، أو فكة زيادة) — مش خطأ يمنع القفل.
                    # درج الكاشير في السيستم (cash_drawer.balance) بيعكس المتوقع بس، فلو
                    # حاولنا نحوّل الـactual كامل من غير ما نسجل الفرق ده الأول، هيبان إن
                    # رصيد الدرج "مش كافي" رغم إن الفلوس فعليًا موجودة. سجّل الفرق كإيداع
                    # حقيقي في الدرج الأول عشان يبقى رصيده يعكس العدّ الفعلي، وبعدين حوّل
                    # الـactual كامل عادي للحساب المختار.
                    surplus = actual - expected_balance
                    if cash_drawer and surplus > 0:
                        Transaction.objects.create(
                            shift=final_shift,
                            account=cash_drawer,
                            transaction_type='DEPOSIT',
                            amount=surplus,
                            description=f"فائض جرد نهاية الشيفت #{final_shift.id} (العد الفعلي أكبر من المتوقع)",
                            created_by=request.user,
                        )
                        cash_drawer.refresh_from_db()
                    if cash_drawer and cash_drawer.balance >= actual:
                        Transaction.objects.create(
                            shift=final_shift,
                            account=cash_drawer,
                            to_account=target_account,
                            transaction_type='TRANSFER',
                            amount=actual,
                            description=f"تحويل إغلاق الشيفت #{final_shift.id} إلى {target_account.name}",
                            created_by=request.user,
                        )
                        messages.info(request, f"تم تحويل {actual} ج.م إلى «{target_account.name}».")
                    else:
                        # This used to fail silently — the cashier would believe the
                        # transfer happened just because the shift closed successfully.
                        drawer_balance = cash_drawer.balance if cash_drawer else Decimal('0.00')
                        messages.error(
                            request,
                            f"لم يتم تحويل {actual} ج.م إلى «{target_account.name}» — رصيد درج الكاشير "
                            f"({drawer_balance} ج.م) غير كافٍ. راجع الأمر يدوياً من صفحة الحسابات."
                        )
                except (Account.DoesNotExist, ValueError):
                    messages.error(request, "لم يتم تحويل مبلغ إغلاق الشيفت — حساب الوجهة المختار غير صالح.")

            try:
                base_url = request.build_absolute_uri('/').rstrip('/')
                send_shift_report_email(final_shift, base_url)
            except Exception as exc:
                logger.exception("Failed to send shift report email for shift %s: %s", final_shift.id, str(exc))

            _alert_shortage(final_shift, request.user)
            messages.success(request, f"تم إغلاق الشيفت. الفرق: {final_shift.difference} ج.م")
            return redirect('financial:close_shift', pk=shift.pk)
    else:
        form = CloseShiftForm(instance=shift)

    context = {
        'form': form,
        'shift': shift,
        'expected_balance': expected_balance,
        'cash_sales': sales_cash,
        'orders': orders,
        'total_sales_amount': total_sales_amount,
        'total_collected_cash': sales_cash,
        'total_collected_wallet': total_collected_wallet,
        'total_collected_instapay': total_collected_instapay,
        'total_collected_visa': total_collected_visa,
        'total_collected': total_collected,
        'total_deferred': total_deferred,
        'expenses': all_expenses,
        'total_expenses': total_expenses_display,
        'drawer_expenses': drawer_expenses_display,
        'drawer_advance': drawer_advance_display,
        'drawer_withdrawals': drawer_withdrawals_display,
        'withdrawals': all_withdrawals,
        'total_withdrawals': total_withdrawals_display,
        'refunds': all_refunds,
        'total_refunds': total_refunds_display,
        'total_supplier_payments': total_supplier_payments_display,
        'other_transactions': other_transactions,
        'added_money': added_money,
        'withdrawal_accounts': withdrawal_accounts,
    }
    return render(request, 'financial/close_shift.html', context)


@login_required
@require_permission('pos', 'view')
def print_shift_summary(request, pk):
    """طباعة ملخص الشيفت"""
    shift = get_object_or_404(DailyShift, pk=pk)
    end_t = shift.end_time if shift.end_time else timezone.now()

    orders = _get_shift_orders(shift)

    total_sales_amount = orders.aggregate(Sum('total_amount'))['total_amount__sum'] or 0
    total_collected_cash = orders.aggregate(Sum('cash_paid'))['cash_paid__sum'] or 0
    total_collected_wallet = orders.aggregate(Sum('wallet_paid'))['wallet_paid__sum'] or 0
    total_collected_instapay = orders.aggregate(Sum('instapay_paid'))['instapay_paid__sum'] or 0
    total_collected_visa = orders.aggregate(Sum('visa_paid'))['visa_paid__sum'] or 0
    total_collected = orders.aggregate(Sum('received_amount'))['received_amount__sum'] or 0
    total_deferred = total_sales_amount - total_collected

    # سلفة موظف (WITHDRAWAL) is shown under المصروفات here too — same reclassification
    # as close_shift(), for display only (see advance_display there for the full why).
    expenses = Transaction.objects.filter(shift=shift, transaction_type='EXPENSE') | \
        Transaction.objects.filter(shift=shift, transaction_type='WITHDRAWAL', expense__category='advance')
    total_expenses = expenses.aggregate(Sum('amount'))['amount__sum'] or 0

    # FIX #14: إضافة المسحوبات والمرتجعات للطباعة
    withdrawals = Transaction.objects.filter(
        shift=shift, transaction_type='WITHDRAWAL'
    ).exclude(expense__category='advance')
    total_withdrawals = withdrawals.aggregate(Sum('amount'))['amount__sum'] or 0

    refunds = Transaction.objects.filter(shift=shift, transaction_type='REFUND')
    total_refunds = refunds.aggregate(Sum('amount'))['amount__sum'] or 0

    # Same gap as close_shift(): shift.expected_closing_balance already subtracts cash
    # supplier payments, but the printed breakdown never showed that line, so the totals
    # on the receipt didn't visibly add up whenever a supplier was paid mid-shift.
    supplier_payments = Transaction.objects.filter(shift=shift, transaction_type='SUPPLIER_PAYMENT')
    total_supplier_payments = supplier_payments.aggregate(Sum('amount'))['amount__sum'] or 0

    other_transactions = Transaction.objects.filter(shift=shift).exclude(
        transaction_type__in=['SALE', 'EXPENSE', 'WITHDRAWAL', 'REFUND']
    )

    style = request.GET.get('style', 'thermal')

    context = {
        'shift': shift,
        'orders': orders,
        'total_sales_amount': total_sales_amount,
        'total_collected_cash': total_collected_cash,
        'total_collected_wallet': total_collected_wallet,
        'total_collected_instapay': total_collected_instapay,
        'total_collected_visa': total_collected_visa,
        'total_collected': total_collected,
        'total_deferred': total_deferred,
        'expenses': expenses,
        'total_expenses': total_expenses,
        'withdrawals': withdrawals,
        'total_withdrawals': total_withdrawals,
        'total_supplier_payments': total_supplier_payments,
        'refunds': refunds,
        'total_refunds': total_refunds,
        'other_transactions': other_transactions,
        'style': style,
    }
    return render(request, 'financial/print_shift_summary.html', context)


@login_required
@require_permission('financial', 'manage')
def add_transaction(request):
    """إضافة عملية مالية (مصروف، سحب، تحويل، إيداع)"""
    # ربط بالشيفت المفتوح عالمياً
    current_shift = DailyShift.objects.filter(is_closed=False).last()

    initial_type = request.GET.get('type')
    initial_data = {}
    if initial_type:
        initial_data['transaction_type'] = initial_type

    if request.method == 'POST':
        # Phase 4.5: same period-lock guard sales/views.py already applies to order
        # edits/voids — a closed accounting period must also block new cash movements.
        from .models import PeriodLock
        if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
            messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن إضافة عمليات مالية.")
            return redirect('financial:dashboard')

        form = TransactionForm(request.POST)
        if form.is_valid():
            trans = form.save(commit=False)
            trans.created_by = request.user
            if current_shift:
                trans.shift = current_shift
            trans.save()
            messages.success(request, "تم تسجيل العملية بنجاح.")
            return redirect('financial:dashboard')
    else:
        form = TransactionForm(initial=initial_data)

    return render(request, 'financial/transaction_form.html', {
        'form': form,
        'current_shift': current_shift,
    })


@login_required
@require_granular_action('financial', 'withdraw', 'financial', 'manage')
def withdrawal_view(request):
    """صفحة مخصصة لتسجيل المسحوبات (سحب المالك)"""
    current_shift = DailyShift.objects.filter(is_closed=False).last()

    if request.method == 'POST':
        from .models import PeriodLock
        if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
            messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن تسجيل مسحوبات.")
            return redirect('financial:dashboard')

        form = TransactionForm(request.POST)
        if form.is_valid():
            trans = form.save(commit=False)
            trans.created_by = request.user
            trans.transaction_type = 'WITHDRAWAL'
            if current_shift:
                trans.shift = current_shift
            trans.save()
            messages.success(request, f"تم تسجيل السحب: {trans.amount} ج.م بنجاح.")
            return redirect('financial:dashboard')
    else:
        # يملأ النوع مسبقاً WITHDRAWAL
        form = TransactionForm(initial={'transaction_type': 'WITHDRAWAL'})

    return render(request, 'financial/withdrawal_form.html', {
        'form': form,
        'current_shift': current_shift,
    })


@login_required
@require_granular_action('financial', 'shift_history', 'financial', 'view')
def shift_history(request):
    """سجل الشيفتات"""
    shifts_list = DailyShift.objects.all().order_by('-start_time')

    search_query = request.GET.get('q')
    if search_query:
        from django.db.models import Q as DQ
        shifts_list = shifts_list.filter(
            DQ(employee__username__icontains=search_query) |
            DQ(id__icontains=search_query)
        )

    date_from = request.GET.get('date_from')
    date_to = request.GET.get('date_to')
    if date_from in [None, '', 'None', 'undefined']: date_from = None
    if date_to in [None, '', 'None', 'undefined']: date_to = None

    if date_from:
        shifts_list = shifts_list.filter(start_time__date__gte=date_from)
    if date_to:
        shifts_list = shifts_list.filter(start_time__date__lte=date_to)

    status = request.GET.get('status')
    if status == 'open':
        shifts_list = shifts_list.filter(is_closed=False)
    elif status == 'closed':
        shifts_list = shifts_list.filter(is_closed=True)

    paginator = Paginator(shifts_list, 20)
    page_obj = paginator.get_page(request.GET.get('page'))

    context = {
        'page_obj': page_obj,
        'search_query': search_query,
        'date_from': date_from,
        'date_to': date_to,
        'status': status,
    }
    return render(request, 'financial/shift_history.html', context)


def _time_to_minutes(t):
    """A datetime.time (or 'HH:MM' string) to minutes-since-midnight, or None on any
    parse issue. Used by the modular/circular math below instead of datetime.combine,
    which breaks for overnight shifts (see _compute_early_departure_minutes)."""
    if t is None:
        return None
    if isinstance(t, str):
        try:
            h, m = (int(x) for x in t.split(':')[:2])
            return h * 60 + m
        except Exception:
            return None
    return t.hour * 60 + t.minute


def _compute_late_minutes(arrival_time, grace_minutes, work_start_str):
    """Minutes late = (arrival - work_start - grace), floored at 0. work_start_str is
    'HH:MM' from the matched shift's own start policy.

    Uses a SIGNED circular distance (result in [-720, 720) minutes) rather than plain
    subtraction so an arrival shortly before the shift start (e.g. 21:55 for a 22:00
    shift) reads as slightly early — not ~23h59m late from a naive same-day-only
    subtraction — while an arrival that's genuinely very late and has wrapped past
    midnight (e.g. 00:10 for that same 22:00 shift) still reads as ~10-130 minutes
    late instead of being clamped to 0. This is what makes overnight shifts (start >
    end, e.g. 22:00 → 06:00) work with the same formula as normal same-day shifts —
    no separate "is this shift overnight" branch needed here.
    """
    arrival_minutes = _time_to_minutes(arrival_time)
    start_minutes = _time_to_minutes(work_start_str)
    if arrival_minutes is None or start_minutes is None:
        return 0
    diff = ((arrival_minutes - start_minutes + 720) % 1440) - 720
    return max(0, diff - int(grace_minutes or 0))


def _compute_early_departure_minutes(departure_time, work_end_str, work_start_str=None):
    """Minutes left early = (scheduled shift duration - actual elapsed since start),
    floored at 0. Needs work_start_str too (not just work_end_str) to know the shift's
    real duration and to measure elapsed time going FORWARD from start — this is what
    makes it correct for overnight shifts: a 22:00→06:00 shift has an 8h duration
    regardless of the calendar-day boundary in between, and a departure at 05:55 is
    "475 minutes after start" (out of 480 scheduled) = 5 minutes early, not a nonsense
    negative number from subtracting two same-day-only datetimes.

    work_start_str is optional only for backwards compatibility with any other caller
    that genuinely doesn't have it; omitting it disables the overnight-aware duration
    calculation and falls back to treating work_end_str as the same-day boundary
    (correct for normal shifts, wrong for overnight ones).
    """
    departure_minutes = _time_to_minutes(departure_time)
    end_minutes = _time_to_minutes(work_end_str)
    if departure_minutes is None or end_minutes is None:
        return 0
    start_minutes = _time_to_minutes(work_start_str)
    if start_minutes is None:
        early = end_minutes - departure_minutes
        return max(0, early)
    shift_duration = (end_minutes - start_minutes) % 1440
    elapsed = (departure_minutes - start_minutes) % 1440
    return max(0, shift_duration - elapsed)


def _match_shift_and_compute(arrival_time, departure_time, force_shift_index=None):
    """Multi-shift support (إعدادات الحضور والخصومات → عدد الشيفتات): picks whichever
    configured shift's start time is closest to `arrival_time` — no per-employee shift
    assignment needed — then computes late/early-departure against THAT shift's own
    start/end/grace period. Both figures are measured against the SAME matched shift
    (not independently re-matching departure_time to its own nearest shift), since an
    employee's arrival and departure belong to one shift, not two different ones.

    Falls back to shift 1 when arrival_time is None (e.g. an absent day, or a manual
    entry with no clock time typed in) or the shift-count policy is misconfigured.

    `force_shift_index`, when given, skips the auto-matching step entirely and computes
    directly against that shift (used by attendance_devices.sync, which has already
    bucketed a day's punches by shift itself — re-deriving the match from arrival_time
    here could theoretically disagree with which bucket a punch was actually grouped
    into, so the caller's own grouping decision is authoritative instead).
    Returns (late_minutes, early_departure_minutes, matched_shift_index).
    """
    from settings.policies import get_policy

    try:
        shift_count = max(1, min(5, int(get_policy('payroll.shift_count') or 1)))
    except (TypeError, ValueError):
        shift_count = 1

    def _to_minutes(hhmm):
        try:
            h, m = (int(x) for x in str(hhmm).split(':')[:2])
            return h * 60 + m
        except Exception:
            return 0

    if force_shift_index is not None:
        shift_idx = max(1, min(shift_count, int(force_shift_index)))
    else:
        shift_idx = 1
        if arrival_time is not None:
            arrival_minutes = arrival_time.hour * 60 + arrival_time.minute
            best_diff = None
            for i in range(1, shift_count + 1):
                start_str = get_policy(f'payroll.shift_{i}_start')
                # Circular distance (never more than 720min either direction) — plain
                # subtraction would make an overnight shift's start (e.g. 22:00) look
                # extremely far from an arrival shortly after midnight (e.g. 00:10),
                # when in wall-clock terms they're only ~10-130 minutes apart.
                raw = abs(_to_minutes(start_str) - arrival_minutes)
                diff = min(raw, 1440 - raw)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    shift_idx = i

    work_start = get_policy(f'payroll.shift_{shift_idx}_start') or '09:00'
    work_end = get_policy(f'payroll.shift_{shift_idx}_end') or '17:00'
    try:
        grace = int(get_policy(f'payroll.shift_{shift_idx}_grace_minutes') or 0)
    except (TypeError, ValueError):
        grace = 0

    late = _compute_late_minutes(arrival_time, grace, work_start)
    early = _compute_early_departure_minutes(departure_time, work_end, work_start)
    return late, early, shift_idx


@login_required
@require_permission('financial', 'manage')
def attendance_daily(request):
    """'الغياب والتأخير' — mark every employee's status for one day. One row per
    (employee, date) via AttendanceRecord.get_or_create/update — resubmitting the same
    day just overwrites that day's row, it never stacks duplicate records (see
    AttendanceRecord's unique_together in financial/payroll_models.py).

    Employees = whoever has an EmployeeSalary config (financial/salaries/) — anyone
    without one isn't on payroll at all, so there's nothing to mark attendance against.
    """
    import datetime
    from datetime import date as date_cls
    from .payroll_models import EmployeeSalary, AttendanceRecord
    from settings.policies import get_policy

    from financial.models import get_business_date
    date_str = request.GET.get('date') or request.POST.get('date')
    try:
        selected_date = date_cls.fromisoformat(date_str) if date_str else get_business_date()
    except ValueError:
        selected_date = get_business_date()

    salaries = EmployeeSalary.objects.select_related('employee').order_by('employee__first_name', 'employee__username')

    if request.method == 'POST':
        from .models import PeriodLock
        if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
            messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن تسجيل حضور.")
            return redirect(f"{request.path}?date={selected_date.isoformat()}")

        saved_count = 0
        for sal in salaries:
            emp_id = sal.employee_id
            status = request.POST.get(f'status_{emp_id}')
            if not status or status not in dict(AttendanceRecord.STATUS_CHOICES):
                continue  # employee row wasn't part of this submission (e.g. filtered out client-side)

            arrival_raw = (request.POST.get(f'arrival_{emp_id}') or '').strip()
            departure_raw = (request.POST.get(f'departure_{emp_id}') or '').strip()
            note = (request.POST.get(f'note_{emp_id}') or '').strip()[:255]
            deduct_override = request.POST.get(f'deduct_{emp_id}')

            arrival_time = None
            departure_time = None
            try:
                if arrival_raw:
                    arrival_time = datetime.datetime.strptime(arrival_raw, '%H:%M').time()
                if departure_raw:
                    departure_time = datetime.datetime.strptime(departure_raw, '%H:%M').time()
            except ValueError:
                pass

            if status == AttendanceRecord.STATUS_PRESENT:
                late_minutes, early_minutes, _shift_idx = _match_shift_and_compute(arrival_time, departure_time)
            else:
                late_minutes, early_minutes = 0, 0

            record, created = AttendanceRecord.objects.get_or_create(
                employee_id=emp_id, date=selected_date, shift_index=1,
                defaults={
                    'status': status, 'arrival_time': arrival_time, 'departure_time': departure_time,
                    'late_minutes': late_minutes, 'early_departure_minutes': early_minutes,
                    'note': note, 'recorded_by': request.user, 'locked_by_manual_edit': True,
                },
            )
            if not created:
                record.status = status
                record.arrival_time = arrival_time
                record.departure_time = departure_time
                record.late_minutes = late_minutes
                record.early_departure_minutes = early_minutes
                record.note = note
                record.recorded_by = request.user
                # A human just explicitly saved this day through this form — lock it
                # against being silently overwritten by a later device sync (see
                # AttendanceRecord.locked_by_manual_edit).
                record.locked_by_manual_edit = True
            # Explicit checkbox override always wins over the status default (see
            # AttendanceRecord.save()'s first-save-only auto-default).
            if deduct_override is not None:
                record.deduct_salary = (deduct_override == 'on')
            record.save()
            saved_count += 1

        messages.success(request, f"تم حفظ حضور {saved_count} موظف ليوم {selected_date.strftime('%Y-%m-%d')}.")
        return redirect(f"{request.path}?date={selected_date.isoformat()}")

    all_day_records = list(
        AttendanceRecord.objects.filter(date=selected_date, employee__in=[s.employee_id for s in salaries])
    )
    # The manual form only ever edits shift_index=1 (it has no shift picker); rows for
    # shift 2+ only exist when the device-sync path (attendance_devices/sync.py) detected
    # punches for more than one shift that day — shown read-only below shift 1's inputs
    # so a manager can actually SEE that a second shift was recorded, instead of it being
    # invisible on this page.
    existing = {r.employee_id: r for r in all_day_records if r.shift_index == 1}
    extra_shifts_by_employee: dict[int, list] = {}
    for r in all_day_records:
        if r.shift_index != 1:
            extra_shifts_by_employee.setdefault(r.employee_id, []).append(r)

    rows = []
    counts = {k: 0 for k, _ in AttendanceRecord.STATUS_CHOICES}
    counts['unmarked'] = 0
    for sal in salaries:
        rec = existing.get(sal.employee_id)
        status = rec.status if rec else ''
        if status:
            counts[status] = counts.get(status, 0) + 1
        else:
            counts['unmarked'] += 1
        rows.append({
            'employee': sal.employee,
            'salary': sal,
            'record': rec,
            'status': status,
            'arrival_time': rec.arrival_time.strftime('%H:%M') if rec and rec.arrival_time else '',
            'departure_time': rec.departure_time.strftime('%H:%M') if rec and rec.departure_time else '',
            'late_minutes': rec.late_minutes if rec else 0,
            'note': rec.note if rec else '',
            'deduct_salary': rec.deduct_salary if rec else False,
            'extra_shifts': sorted(extra_shifts_by_employee.get(sal.employee_id, []), key=lambda r: r.shift_index),
        })

    return render(request, 'financial/attendance_daily.html', {
        'selected_date': selected_date,
        'rows': rows,
        'counts': counts,
        'total_employees': len(rows),
        'status_choices': AttendanceRecord.STATUS_CHOICES,
    })


@login_required
@require_permission('financial', 'manage')
def attendance_settings(request):
    """'إعدادات الحضور والخصومات' — the payroll/attendance policy knobs (grace period,
    work start/end time, lateness-deduction method & rate, working days/hours). Lives
    here under financial/salaries/ rather than the store-wide "ثوابت النظام" page,
    since these only matter to the payroll module — but they're still stored as regular
    Layer-2 policies (settings.policies.POLICY_REGISTRY, group='payroll') and read via
    the exact same get_policy()/resolved_policies() every other policy uses.
    """
    from settings.models import SystemPolicy
    from settings.policies import POLICY_REGISTRY, resolved_policies

    payroll_items = [(k, m) for k, m in POLICY_REGISTRY.items() if m.get('group') == 'payroll']
    policy_obj, _ = SystemPolicy.objects.get_or_create(pk=1)

    if request.method == 'POST':
        new_values = dict(policy_obj.values or {})
        for key, meta in payroll_items:
            field = key.replace('.', '__')
            t = meta.get('type', 'bool')
            if t == 'bool':
                new_values[key] = (request.POST.get(field) == 'on')
            elif t == 'int':
                try:
                    new_values[key] = int(request.POST.get(field) or meta.get('default') or 0)
                except (TypeError, ValueError):
                    new_values[key] = meta.get('default')
            elif t == 'decimal':
                new_values[key] = str(request.POST.get(field) or meta.get('default') or '0')
            elif t == 'choice':
                val = request.POST.get(field)
                valid = {c[0] for c in meta.get('choices', [])}
                new_values[key] = val if val in valid else meta.get('default')
            else:
                new_values[key] = request.POST.get(field, meta.get('default'))
        policy_obj.values = new_values
        policy_obj.save()
        messages.success(request, "تم حفظ إعدادات الحضور والخصومات بنجاح!")
        return redirect('financial:attendance_settings')

    resolved = resolved_policies()
    rows = []
    for key, meta in payroll_items:
        value = resolved.get(key)
        if meta.get('type') == 'decimal':
            value = str(value)
        rows.append({
            'key': key,
            'field': key.replace('.', '__'),
            'meta': meta,
            'value': value,
            'is_bool': meta.get('type') == 'bool',
            'is_choice': meta.get('type') == 'choice',
        })

    return render(request, 'financial/attendance_settings.html', {'rows': rows})


# User-Facing Salaries Views
@login_required
@require_granular_action('financial', 'salaries', 'financial', 'view')
def salary_list(request):
    from .payroll_models import EmployeeSalary, Payslip
    from decimal import Decimal
    salaries = EmployeeSalary.objects.all().select_related('employee')
    period = _current_period()
    for sal in salaries:
        pending = sum(
            (a.due_amount() for a in sal.employee.advances.filter(is_settled=False)),
            Decimal('0'),
        )
        sal.pending_advance = pending

        # This month's live الغياب والتأخير deduction — a preview only (nothing is
        # saved here), computed the exact same way _get_or_create_payslip/payslip_pay
        # would, so what this card shows matches what صرف الراتب actually pays. Without
        # this, the card's "الصافي" only ever reflected the سلفة deduction — absence/
        # lateness were invisible until you opened the full قسيمة راتب page.
        days_absent, late_minutes = _attendance_totals_for_period(sal.employee, period)
        preview_ps = Payslip(basic_salary=sal.basic_salary, days_absent=days_absent, late_minutes=late_minutes)
        sal.attendance_deduction = preview_ps.absence_deduction + preview_ps.lateness_deduction
        sal.days_absent_preview = days_absent
        sal.late_minutes_preview = late_minutes

        sal.net_after_advance = max(Decimal('0.00'), sal.net_salary - pending - sal.attendance_deduction)
    # Only real payment sources — a salary is paid out of cash/instapay/vodafone cash,
    # never out of a bookkeeping category (إيرادات/أصول/خصوم...) which just confused the
    # user with a dozen 0.00 options that aren't places money can actually come from.
    accounts = _exclude_dead_coded_accounts(
        Account.objects.filter(is_active=True, account_type__in=['CASH_DRAWER', 'INSTAPAY', 'VODAFONE_CASH'])
    ).order_by('name')
    return render(request, 'financial/salary_list.html', {'salaries': salaries, 'accounts': accounts})


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'manage')
def salary_create(request):
    from .payroll_models import EmployeeSalary
    from .forms import EmployeeSalaryForm
    if request.method == 'POST':
        form = EmployeeSalaryForm(request.POST)
        if form.is_valid():
            salary = form.save()
            messages.success(request, f"تم حفظ إعدادات مرتب الموظف {salary.employee.username} بنجاح.")
            return redirect('financial:salary_list')
    else:
        form = EmployeeSalaryForm()
    return render(request, 'financial/salary_form.html', {'form': form, 'is_edit': False})


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'manage')
def salary_edit(request, pk):
    from .payroll_models import EmployeeSalary
    from .forms import EmployeeSalaryForm
    salary = get_object_or_404(EmployeeSalary, pk=pk)
    if request.method == 'POST':
        form = EmployeeSalaryForm(request.POST, instance=salary)
        if form.is_valid():
            form.save()
            messages.success(request, f"تم تحديث إعدادات مرتب الموظف {salary.employee.username} بنجاح.")
            return redirect('financial:salary_list')
    else:
        form = EmployeeSalaryForm(instance=salary)
    return render(request, 'financial/salary_form.html', {'form': form, 'is_edit': True, 'salary': salary})


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'manage')
def salary_pay(request, pk):
    """Quick one-click "دفع" button on رواتب الموظفين. Used to pay straight off
    EmployeeSalary.net_salary — a completely separate computation from the قسيمة راتب
    (Payslip) register flow that never looked at attendance/advances/fixed-deduction
    adjustments at all. Now unified: this gets-or-creates the SAME Payslip record
    payslip_generate would (pulling in this month's الغياب والتأخير deductions and
    advance preview via _get_or_create_payslip) and pays it through the exact same
    _pay_payslip used by the payslip_detail page — one real payment code path, not two.
    """
    from .payroll_models import EmployeeSalary
    salary_config = get_object_or_404(EmployeeSalary, pk=pk)

    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة للصرف.")
        return redirect('financial:salary_list')

    account_id = request.POST.get('account_id')
    if not account_id:
        messages.error(request, "يرجى تحديد حساب الدفع.")
        return redirect('financial:salary_list')

    from .models import PeriodLock
    if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
        messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن صرف رواتب.")
        return redirect('financial:salary_list')

    payment_account = get_object_or_404(Account, id=account_id)

    period = _current_period()
    ps, _created = _get_or_create_payslip(salary_config, period)
    if ps.status == 'paid':
        messages.error(request, f"تم صرف راتب {salary_config.employee.username} لشهر {period} بالفعل.")
        return redirect('financial:salary_list')

    ok, message, net = _pay_payslip(ps, payment_account, request.user)
    if ok:
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect('financial:salary_list')


# ── Payroll register: payslips, adjustments, advances (قسائم الرواتب) ──────────
def _current_period():
    return timezone.now().strftime('%Y-%m')


def _attendance_totals_for_period(employee, period_month):
    """(days_absent, late_minutes) derived from AttendanceRecord for one employee/month —
    the actual bridge between الغياب والتأخير (daily facts) and a payslip's deduction.
    Without this, AttendanceRecord rows just sat there recording history with nothing
    ever reading them back into the salary math.

    days_absent counts rows flagged deduct_salary=True EXCLUDING 'present' — the
    خصم من الراتب checkbox is shown for every row regardless of status (so it also
    applies to e.g. a paid-vs-unpaid leave day), but on a 'present' day it only ever
    means "dock them for being late", never "count this as a missed day". Without the
    exclusion, checking that box for a present-but-late employee got them hit with an
    absence-day deduction on TOP of the lateness deduction below — one late arrival was
    being charged as if the employee both missed the whole day AND showed up late to it.
    late_minutes sums 'present' rows only (a day marked absent/leave/etc. doesn't also
    carry a lateness penalty on top).
    """
    from decimal import Decimal
    from .payroll_models import AttendanceRecord
    year, month = (int(x) for x in period_month.split('-')[:2])
    qs = AttendanceRecord.objects.filter(employee=employee, date__year=year, date__month=month)
    days_absent = qs.exclude(status=AttendanceRecord.STATUS_PRESENT).filter(deduct_salary=True).count()
    late_minutes = 0
    for r in qs.filter(status=AttendanceRecord.STATUS_PRESENT):
        late_minutes += r.total_late_minutes
    return Decimal(days_absent), late_minutes


def _get_or_create_payslip(cfg, period):
    """Create (or fetch) one employee's payslip for `period` ('YYYY-MM') — snapshotting
    their salary config, pulling that month's absence/lateness from الغياب والتأخير, and
    previewing the advance installment due. Shared by BOTH the قسيمة راتب register flow
    (payslip_generate) and the legacy one-click "دفع" button on رواتب الموظفين
    (salary_pay) — they used to be two separate code paths (the quick "دفع" button paid
    straight from EmployeeSalary.net_salary and never even looked at attendance,
    advances-preview, or fixed deductions), which meant a store using the quick button
    never got absence/lateness deductions applied at all. Now both create/reuse the exact
    same Payslip row, so there is only one real "what does this employee actually get
    paid this month" computation in the whole app.
    Returns (payslip, created).
    """
    from .payroll_models import Payslip, PayslipAdjustment
    from decimal import Decimal
    ps, created = Payslip.objects.get_or_create(
        employee=cfg.employee, period_month=period,
        defaults={'basic_salary': cfg.basic_salary, 'allowances': cfg.allowances},
    )
    if created:
        days_absent, late_minutes = _attendance_totals_for_period(cfg.employee, period)
        if days_absent or late_minutes:
            ps.days_absent = days_absent
            ps.late_minutes = late_minutes
            ps.save(update_fields=['days_absent', 'late_minutes'])
        if cfg.deductions and cfg.deductions > 0:
            PayslipAdjustment.objects.create(payslip=ps, kind='deduction',
                                             label='خصومات ثابتة', amount=cfg.deductions)
        due = sum((a.due_amount() for a in cfg.employee.advances.filter(is_settled=False)), Decimal('0'))
        if due:
            ps.advance_deducted = due
            ps.save(update_fields=['advance_deducted'])
    elif ps.status != 'paid':
        # An UNPAID payslip for this period already existed (e.g. auto-created on an
        # earlier visit to this page) — إعدادات مرتب الموظف (EmployeeSalary) may have been
        # edited since, and get_or_create's `defaults` are silently ignored on the
        # fetch-existing path, so without this the draft kept paying out on whatever
        # basic_salary/deductions were in effect the first time it was ever touched this
        # month. A PAID payslip is a closed financial record and must never be rewritten
        # after the fact — only ever resync a still-open draft.
        fixed_ded = ps.adjustments.filter(kind='deduction', label='خصومات ثابتة').first()
        cfg_deductions = cfg.deductions or Decimal('0.00')
        needs_save = False
        if ps.basic_salary != cfg.basic_salary:
            ps.basic_salary = cfg.basic_salary
            needs_save = True
        if ps.allowances != cfg.allowances:
            ps.allowances = cfg.allowances
            needs_save = True
        if needs_save:
            ps.save(update_fields=['basic_salary', 'allowances'])
        if cfg_deductions > 0:
            if fixed_ded:
                if fixed_ded.amount != cfg_deductions:
                    fixed_ded.amount = cfg_deductions
                    fixed_ded.save(update_fields=['amount'])
            else:
                PayslipAdjustment.objects.create(payslip=ps, kind='deduction',
                                                 label='خصومات ثابتة', amount=cfg_deductions)
        elif fixed_ded:
            fixed_ded.delete()
    return ps, created


def _expense_payment_method(account):
    """Map an Account's account_type to sales.Expense.payment_method (cash/bank/wallet/
    instapay) — Expense doesn't share Account's account_type vocabulary, so anything
    that logs a payout as an Expense (salary, advance) needs this to show the REAL
    method paid instead of silently defaulting to 'cash' regardless of which
    account/instapay/vodafone-cash was actually used.
    """
    return {
        'CASH_DRAWER': 'cash', 'SAFE': 'cash',
        'VODAFONE_CASH': 'wallet', 'INSTAPAY': 'instapay', 'BANK': 'bank',
    }.get(account.account_type, 'cash')


def _pay_payslip(ps, account, user):
    """Execute payment of a (not-yet-paid) payslip from `account` — applies due advance
    installments, posts the EXPENSE Transaction + categorized Expense, and marks the
    payslip paid. Shared by payslip_pay and salary_pay (see _get_or_create_payslip's
    docstring for why). Returns (ok: bool, message: str, net: Decimal|None) — never
    raises for an ordinary "insufficient balance" case, only for real DB errors.
    """
    from decimal import Decimal
    from django.db import transaction as db_tx

    # Same auto-sync as payslip_detail's GET — payment can happen via the quick "دفع"
    # button without ever viewing the payslip page first, so late_minutes must be
    # refreshed here too or a payment could go out still showing 0 دقيقة تأخير despite
    # attendance recording a late arrival.
    _, live_late_minutes = _attendance_totals_for_period(ps.employee, ps.period_month)
    if live_late_minutes != ps.late_minutes:
        ps.late_minutes = live_late_minutes

    plan = []
    applied_total = Decimal('0')
    for a in ps.employee.advances.filter(is_settled=False):
        due = a.due_amount()
        if due > 0:
            plan.append((a, due))
            applied_total += due
    ps.advance_deducted = applied_total
    net = ps.net
    if account.balance < net:
        return False, f"رصيد {account.name} ({account.balance} ج.م) لا يكفي لصرف الصافي ({net} ج.م).", None

    with db_tx.atomic():
        for a, due in plan:
            a.apply(due)
        desc = f"صرف راتب {ps.period_month} - {ps.employee.username}"
        # Categorized "رواتب موظفين" so this payout also appears in the position
        # report's "المصروفات حسب التصنيف" box, which only reads sales.Expense.
        # البند (title) is kept generic — no employee name — per سجل المصروفات wanting
        # a plain "صرف راتب" line; التصنيف already says "رواتب موظفين" and the fuller
        # "صرف راتب {period} - {employee}" wording (desc) still lives in the linked
        # Transaction's own description and in this row's description field below.
        from sales.models import Expense
        expense = Expense.objects.create(
            title='صرف راتب', category='salary', amount=net,
            description=f"صرف راتب {ps.employee.username} — {ps.period_month}",
            payment_method=_expense_payment_method(account),
            user=user,
        )
        # Linked via expense= so later editing this row's amount/payment method in سجل
        # المصروفات (sales.expense_edit) reverses/reapplies THIS transaction's account
        # balance exactly like any manually-entered expense — without this FK the edit
        # form found no transaction to sync and only ever updated the display row.
        from sales.utils import get_active_shift
        Transaction.objects.create(
            shift=get_active_shift(),
            account=account, transaction_type='EXPENSE', amount=net,
            description=desc, expense=expense,
            created_by=user,
        )
        ps.status = 'paid'
        ps.paid_at = timezone.now()
        ps.paid_account = account
        ps.net_paid = net
        ps.save()
    return True, f"تم صرف راتب {ps.period_month} ({net} ج.م) للموظف {ps.employee.username}.", net


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'manage')
def payslip_generate(request, salary_pk):
    """Create (or open) this period's payslip for an employee — see
    _get_or_create_payslip for what actually happens."""
    from .payroll_models import EmployeeSalary
    cfg = get_object_or_404(EmployeeSalary, pk=salary_pk)
    period = request.POST.get('period') or request.GET.get('period') or _current_period()
    ps, created = _get_or_create_payslip(cfg, period)
    if created:
        messages.success(request, f"تم إنشاء قسيمة راتب {period} للموظف {cfg.employee.username}.")
    return redirect('financial:payslip_detail', pk=ps.pk)


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'view')
def payslip_detail(request, pk):
    from .payroll_models import Payslip, PayslipAdjustment
    from decimal import Decimal
    ps = get_object_or_404(Payslip, pk=pk)
    if request.method == 'POST':
        if ps.status == 'paid':
            messages.error(request, "لا يمكن تعديل قسيمة مدفوعة.")
            return redirect('financial:payslip_detail', pk=pk)
        action = request.POST.get('action')
        if action == 'add_adjustment':
            try:
                amt = Decimal(str(request.POST.get('amount')))
                kind = request.POST.get('kind')
                if amt > 0 and kind in dict(PayslipAdjustment.KIND_CHOICES):
                    PayslipAdjustment.objects.create(payslip=ps, kind=kind, amount=amt,
                                                     label=request.POST.get('label', '')[:150])
                    messages.success(request, "تمت إضافة البند.")
                else:
                    messages.error(request, "بيانات غير صحيحة.")
            except Exception:
                messages.error(request, "مبلغ غير صحيح.")
        elif action == 'set_absence':
            try:
                ps.days_absent = Decimal(str(request.POST.get('days_absent') or 0))
                ps.save(update_fields=['days_absent'])
            except Exception:
                messages.error(request, "قيمة غير صحيحة.")
        elif action == 'del_adjustment':
            PayslipAdjustment.objects.filter(pk=request.POST.get('adj_id'), payslip=ps).delete()
        elif action == 'refresh_advance':
            due = sum((a.due_amount() for a in ps.employee.advances.filter(is_settled=False)), Decimal('0'))
            ps.advance_deducted = due
            ps.save(update_fields=['advance_deducted'])
        elif action == 'refresh_attendance':
            # Re-pull from الغياب والتأخير — needed when attendance for this month gets
            # entered/edited AFTER the payslip was already generated (the initial pull
            # only happens once, at creation time, in payslip_generate).
            days_absent, late_minutes = _attendance_totals_for_period(ps.employee, ps.period_month)
            ps.days_absent = days_absent
            ps.late_minutes = late_minutes
            ps.save(update_fields=['days_absent', 'late_minutes'])
            messages.success(request, "تم تحديث الغياب والتأخير من سجلات الحضور.")
        return redirect('financial:payslip_detail', pk=pk)

    # Auto-sync late_minutes with الغياب والتأخير on every view of a draft payslip —
    # the initial pull in _get_or_create_payslip only happens once, at creation time, so
    # if a payslip gets created early in the month (e.g. from the "دفع" quick-pay button)
    # and attendance for that employee gets entered afterward, the payslip kept showing
    # "خصم التأخير (0 دقيقة)" forever unless someone remembered to click "تحديث الحضور".
    # Only late_minutes auto-syncs here (never days_absent) — days_absent has a manual
    # override field (action='set_absence') an admin may have deliberately typed over
    # what attendance says, and silently re-overwriting that on every page load would
    # defeat the override. late_minutes has no such manual editor, so there's nothing to
    # clobber — it's always meant to equal what الغياب والتأخير currently says.
    if ps.status != 'paid':
        _, live_late_minutes = _attendance_totals_for_period(ps.employee, ps.period_month)
        if live_late_minutes != ps.late_minutes:
            ps.late_minutes = live_late_minutes
            ps.save(update_fields=['late_minutes'])

    accounts = _exclude_dead_coded_accounts(Account.objects.filter(is_active=True)).order_by('name')
    return render(request, 'financial/payslip_detail.html', {
        'ps': ps, 'accounts': accounts, 'kinds': PayslipAdjustment.KIND_CHOICES,
    })


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'manage')
def payslip_pay(request, pk):
    from .payroll_models import Payslip
    ps = get_object_or_404(Payslip, pk=pk)
    if request.method != 'POST':
        return redirect('financial:payslip_detail', pk=pk)
    if ps.status == 'paid':
        messages.error(request, "القسيمة مدفوعة بالفعل.")
        return redirect('financial:payslip_detail', pk=pk)

    from .models import PeriodLock
    if PeriodLock.is_locked(timezone.now()) and not has_permission(request.user, 'financial', 'manage'):
        messages.error(request, "الفترة المحاسبية الحالية مغلقة، لا يمكن صرف القسيمة.")
        return redirect('financial:payslip_detail', pk=pk)

    account = get_object_or_404(Account, id=request.POST.get('account_id'))
    ok, message, net = _pay_payslip(ps, account, request.user)
    if ok:
        messages.success(request, message)
    else:
        messages.error(request, message)
    return redirect('financial:payslip_detail', pk=pk)


@login_required
@require_granular_action('financial', 'salaries', 'financial', 'view')
def payslip_print(request, pk):
    from .payroll_models import Payslip
    ps = get_object_or_404(Payslip, pk=pk)
    return render(request, 'financial/payslip_print.html', {'ps': ps})


@login_required
@require_granular_action('financial', 'advances', 'financial', 'view')
def advance_list(request):
    from .payroll_models import EmployeeAdvance
    advances = EmployeeAdvance.objects.select_related('employee').all()
    return render(request, 'financial/advance_list.html', {'advances': advances})


@login_required
@require_granular_action('financial', 'advances', 'financial', 'manage')
def advance_create(request):
    from decimal import Decimal

    from django.contrib.auth.models import User
    from django.db import transaction as db_tx

    from .payroll_models import EmployeeAdvance

    accounts = _exclude_dead_coded_accounts(Account.objects.filter(is_active=True)).order_by('name')
    if request.method == 'POST':
        try:
            emp = get_object_or_404(User, pk=request.POST.get('employee'))
            amount = Decimal(str(request.POST.get('amount')))
            account = get_object_or_404(Account, id=request.POST.get('account_id'))
            if account.balance < amount:
                messages.error(request, f"رصيد {account.name} ({account.balance} ج.م) لا يكفي لصرف سلفة بقيمة {amount} ج.م.")
                raise ValueError('insufficient balance')

            with db_tx.atomic():
                advance = EmployeeAdvance.objects.create(
                    employee=emp,
                    amount=amount,
                    per_period_deduction=Decimal(str(request.POST.get('per_period_deduction') or 0)),
                    notes=request.POST.get('notes', ''),
                    source_account=account,
                )
                # Logged to سجل المصروفات (category='advance') purely so the payout is
                # visible there the same way a salary payout is. See EXPENSE_CATEGORIES
                # for why it's excluded from every "إجمالي المصروفات" total — an advance
                # is a receivable, not a real cost.
                # البند (title) is kept generic — no employee name — per سجل المصروفات
                # wanting a plain "سلفة موظف" line; التصنيف already says "سلفة موظفين"
                # and the employee is still named in this row's description.
                _emp_name = emp.get_full_name() or emp.username
                _notes = request.POST.get('notes', '')
                from sales.models import Expense
                expense = Expense.objects.create(
                    title='سلفة موظف',
                    category='advance', amount=amount,
                    description=f"الموظف: {_emp_name}" + (f" — {_notes}" if _notes else ''),
                    payment_method=_expense_payment_method(account),
                    user=request.user,
                )
                # WITHDRAWAL, not EXPENSE: the money isn't spent, it's a receivable the
                # employee will repay through payroll deductions — an EXPENSE transaction
                # would also count it as an operating cost in the P&L, overstating it.
                # _pay_payslip already posts the correct, smaller EXPENSE when the salary
                # is later paid net of the installment, so nothing else needs to change
                # there for the books to balance.
                # Linked via expense= so editing this row's amount/payment method later in
                # سجل المصروفات (sales.expense_edit) reverses/reapplies the SAME balance
                # change any other expense edit does — same mechanism as the salary
                # payout above. NOTE: this only corrects the money movement; it does NOT
                # touch EmployeeAdvance.amount/remaining, so a real change to the loan
                # itself (not just a data-entry fix) still belongs on صفحة السلف.
                from sales.utils import get_active_shift
                txn = Transaction.objects.create(
                    shift=get_active_shift(),
                    account=account, transaction_type='WITHDRAWAL', amount=amount,
                    description=f"سلفة موظف: {emp.get_full_name() or emp.username} (تُخصم من الراتب)",
                    expense=expense,
                    created_by=request.user,
                )
                # advance_edit uses this link to correct the ACTUAL money movement when
                # قيمة السلفة changes, instead of only ever updating this row's numbers.
                advance.transaction = txn
                advance.save(update_fields=['transaction'])
            messages.success(request, f"تم تسجيل سلفة للموظف {emp.username} وخصم {amount} ج.م من {account.name}.")
            return redirect('financial:advance_list')
        except ValueError:
            pass
        except Exception as e:
            messages.error(request, f"تعذّر الحفظ: {e}")
    employees = User.objects.filter(is_active=True).order_by('username')
    return render(request, 'financial/advance_form.html', {'employees': employees, 'accounts': accounts})


@login_required
@require_granular_action('financial', 'advances', 'financial', 'manage')
def advance_edit(request, pk):
    from .payroll_models import EmployeeAdvance
    from decimal import Decimal
    from django.contrib.auth.models import User

    advance = get_object_or_404(EmployeeAdvance, pk=pk)
    if request.method == 'POST':
        try:
            old_amount = advance.amount
            old_remaining = advance.remaining
            repaid_so_far = old_amount - old_remaining

            new_amount = Decimal(str(request.POST.get('amount')))
            posted_remaining = Decimal(str(request.POST.get('remaining') or 0))

            advance.employee = get_object_or_404(User, pk=request.POST.get('employee'))
            advance.per_period_deduction = Decimal(str(request.POST.get('per_period_deduction') or 0))

            # "المتبقي" tracks automatically with a قيمة السلفة change as long as it was
            # left showing what the page loaded with (not deliberately retyped) —
            # preserving whatever's already been repaid rather than resetting it to the
            # full new amount. Nothing repaid yet (remaining == old amount) simply
            # becomes remaining = new amount.
            if posted_remaining == old_remaining and new_amount != old_amount:
                advance.remaining = max(new_amount - repaid_so_far, Decimal('0.00'))
            else:
                advance.remaining = posted_remaining

            # Correct the ACTUAL money moved — extra خصم from (or رد to) the SAME
            # account the advance was originally paid from, exactly like editing any
            # other expense's amount. Only when the amount actually changed and there's
            # a real transaction to correct (an advance entered with no source_account,
            # or from before this link existed, has none — nothing here to adjust).
            if new_amount != old_amount and advance.transaction_id:
                txn = advance.transaction
                txn.amount = new_amount
                txn.save(update_fields=['amount'])
                if txn.expense_id:
                    txn.expense.amount = new_amount
                    txn.expense.save(update_fields=['amount'])

            advance.amount = new_amount
            date_taken = request.POST.get('date_taken')
            if date_taken:
                advance.date_taken = date_taken
            advance.notes = request.POST.get('notes', '')
            advance.is_settled = advance.remaining <= 0
            advance.save()
            messages.success(request, f"تم تعديل سلفة الموظف {advance.employee.username}.")
            return redirect('financial:advance_list')
        except Exception as e:
            messages.error(request, f"تعذّر الحفظ: {e}")
    employees = User.objects.filter(is_active=True).order_by('username')
    return render(request, 'financial/advance_form.html', {'employees': employees, 'advance': advance})


# User-Facing Deals & Promotions Views
@login_required
@require_granular_action('financial', 'deals', 'financial', 'view')
def deal_list(request):
    from .payroll_models import DealDiscount
    deals = DealDiscount.objects.all()
    return render(request, 'financial/deal_list.html', {'deals': deals})


@login_required
@require_permission('financial', 'view')
def deal_report(request):
    """Promotions performance (Phase 6.7): per-promo usage count + total discount given."""
    from django.db.models import Count, Sum
    from django.db.models.functions import Coalesce
    from decimal import Decimal
    from sales.models import Order

    df = request.GET.get('date_from') or None
    dt = request.GET.get('date_to') or None
    orders = Order.objects.active().filter(applied_deal__isnull=False)
    if df:
        orders = orders.filter(created_at__date__gte=df)
    if dt:
        orders = orders.filter(created_at__date__lte=dt)

    # شيفتات اليوم — Order carries a real `shift` FK, so this is a direct filter.
    from datetime import datetime as _datetime
    from financial.models import get_business_date
    shift_id = request.GET.get('shift')
    _single_day = None
    if df and dt and df == dt:
        try:
            _single_day = _datetime.strptime(df, '%Y-%m-%d').date()
        except ValueError:
            _single_day = None
    elif not df and not dt:
        _single_day = get_business_date()
    today_shifts = (DailyShift.objects.filter(start_time__date=_single_day)
                     .select_related('employee').order_by('start_time')
                     if _single_day else DailyShift.objects.none())
    if shift_id:
        orders = orders.filter(shift_id=shift_id)

    rows = (orders.values('applied_deal', 'applied_deal__name', 'applied_deal__promo_type')
            .annotate(times_used=Count('id'),
                      total_discount=Coalesce(Sum('discount'), Decimal('0.00')),
                      total_sales=Coalesce(Sum('total_amount'), Decimal('0.00')))
            .order_by('-total_discount'))

    totals = {
        'times': sum(r['times_used'] for r in rows),
        'discount': sum((r['total_discount'] for r in rows), Decimal('0.00')),
        'sales': sum((r['total_sales'] for r in rows), Decimal('0.00')),
    }
    return render(request, 'financial/deal_report.html', {
        'title': 'أداء العروض والخصومات', 'rows': rows, 'totals': totals,
        'date_from': df or '', 'date_to': dt or '',
        'today_shifts': today_shifts, 'selected_shift': int(shift_id) if shift_id else None,
    })


@login_required
@require_permission('financial', 'manage')
def deal_create(request):
    from .payroll_models import DealDiscount
    from .forms import DealDiscountForm
    from products.models import Product
    import json
    if request.method == 'POST':
        form = DealDiscountForm(request.POST)
        if form.is_valid():
            deal = form.save()
            messages.success(request, f"تم إنشاء العرض الترويجي «{deal.name}» بنجاح.")
            return redirect('financial:deal_list')
    else:
        form = DealDiscountForm()
        
    # Prices (+ owning category, for the JS "filter products by selected category" live
    # filter) for the dynamic frontend preview. Menu items only, never raw materials —
    # matches DealDiscountForm's own product querysets.
    available_products = Product.objects.filter(is_active=True, is_raw_material=False)

    prices_dict = {str(p.id): {'name': p.name, 'price': float(p.price_retail), 'category_id': p.category_id}
                   for p in available_products}
    product_prices_json = json.dumps(prices_dict)

    return render(request, 'financial/deal_form.html', {
        'form': form,
        'product_prices_json': product_prices_json,
        'is_edit': False
    })


@login_required
@require_permission('financial', 'manage')
def deal_edit(request, pk):
    from .payroll_models import DealDiscount
    from .forms import DealDiscountForm
    from products.models import Product
    import json

    deal = get_object_or_404(DealDiscount, pk=pk)

    if request.method == 'POST':
        form = DealDiscountForm(request.POST, instance=deal)
        if form.is_valid():
            deal = form.save()
            messages.success(request, f"تم تحديث العرض الترويجي «{deal.name}» بنجاح.")
            return redirect('financial:deal_list')
    else:
        form = DealDiscountForm(instance=deal)

    available_products = Product.objects.filter(is_active=True, is_raw_material=False)

    prices_dict = {str(p.id): {'name': p.name, 'price': float(p.price_retail), 'category_id': p.category_id}
                   for p in available_products}
    product_prices_json = json.dumps(prices_dict)
        
    return render(request, 'financial/deal_form.html', {
        'form': form,
        'product_prices_json': product_prices_json,
        'is_edit': True,
        'deal': deal
    })


@login_required
@require_permission('financial', 'manage')
def deal_delete(request, pk):
    from .payroll_models import DealDiscount
    
    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة.")
        return redirect('financial:deal_list')
        
    deal = get_object_or_404(DealDiscount, pk=pk)
    name = deal.name
    deal.delete()
    
    messages.success(request, f"تم حذف العرض الترويجي «{name}» بنجاح. ستعود أسعار المنتجات إلى طبيعتها للعمليات القادمة.")
    return redirect('financial:deal_list')


# ──────────────────────────────────────────────
#  FINANCIAL STATEMENTS (Phase 4.6) — from the general journal
# ──────────────────────────────────────────────
def _parse_date(s):
    from datetime import datetime
    if not s:
        return None
    try:
        return datetime.strptime(s, '%Y-%m-%d').date()
    except (ValueError, TypeError):
        return None


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
def trial_balance_view(request):
    from .reports import trial_balance
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    data = trial_balance(date_from, date_to)
    return render(request, 'financial/trial_balance.html', {
        'title': 'ميزان المراجعة',
        'tb': data,
        'date_from': request.GET.get('date_from', ''),
        'date_to': request.GET.get('date_to', ''),
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
@require_profit_view
def balance_sheet_view(request):
    from .reports import balance_sheet
    as_of = _parse_date(request.GET.get('as_of')) or timezone.localdate()
    return render(request, 'financial/balance_sheet.html', {
        'title': 'الميزانية العمومية', 'bs': balance_sheet(as_of), 'as_of': as_of,
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
@require_profit_view
def income_statement_view(request):
    from .reports import income_statement
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    data = income_statement(date_from, date_to)
    return render(request, 'financial/income_statement.html', {
        'title': 'قائمة الدخل (الأرباح والخسائر)',
        'pnl': data,
        'date_from': request.GET.get('date_from', ''),
        'date_to': request.GET.get('date_to', ''),
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
@require_profit_view
def cash_flow_view(request):
    """Cash in / cash out, fixed vs variable expenses and the break-even point."""
    from django.utils import timezone
    from .reports import cash_flow
    today = timezone.localdate()
    date_from = _parse_date(request.GET.get('date_from')) or today.replace(day=1)
    date_to = _parse_date(request.GET.get('date_to')) or today
    if date_to < date_from:
        date_from, date_to = date_to, date_from
    return render(request, 'financial/cash_flow.html', {
        'title': 'التدفقات النقدية ونقطة التعادل',
        'r': cash_flow(date_from, date_to),
        'date_from': date_from.strftime('%Y-%m-%d'), 'date_to': date_to.strftime('%Y-%m-%d'),
    })


@login_required
@require_permission('financial', 'manage')
def period_lock_view(request):
    """Set or clear the accounting period lock (Phase 4.5)."""
    from .models import PeriodLock
    lock = PeriodLock.get_solo()
    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'lock':
            lock_date = _parse_date(request.POST.get('locked_up_to'))
            if not lock_date:
                messages.error(request, "يرجى اختيار تاريخ صحيح للإغلاق.")
            else:
                lock.locked_up_to = lock_date
                lock.locked_by = request.user
                lock.locked_at = timezone.now()
                lock.note = request.POST.get('note', '')
                lock.save()
                messages.success(request, f"تم إغلاق الفترة المحاسبية حتى {lock_date}.")
        elif action == 'unlock':
            lock.locked_up_to = None
            lock.locked_by = request.user
            lock.locked_at = timezone.now()
            lock.save()
            messages.success(request, "تم فتح الفترة المحاسبية (إلغاء الإغلاق).")
        return redirect('financial:period_lock')

    return render(request, 'financial/period_lock.html', {
        'title': 'إغلاق الفترة المحاسبية',
        'lock': lock,
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
def daily_summary_view(request):
    """ملخص الحركة اليومية — one printable page for a given day (Phase 9.1)."""
    from .reports import daily_summary
    from financial.models import get_business_date
    # get_business_date(), not timezone.localdate() — this is the "end of day"/shift
    # summary, and a shift open past midnight must not have "اليوم" roll over on it
    # mid-shift (see get_business_date's own docstring).
    day = _parse_date(request.GET.get('day')) or get_business_date()
    data = daily_summary(day)
    return render(request, 'financial/daily_summary.html', {
        'title': f'ملخص الحركة اليومية — {day}',
        'd': data,
        'day': day.strftime('%Y-%m-%d'),
        'print_mode': request.GET.get('print') == '1',
    })


@login_required
@require_granular_action('financial', 'shift_report', 'pos', 'view')
def shift_x_report(request):
    """X report — read-only mid-shift drawer snapshot (Phase 4.10). Does NOT close the
    shift; cashiers can pull it any time to count the drawer against the system."""
    shift = DailyShift.objects.filter(is_closed=False).last()
    if not shift:
        messages.info(request, "لا يوجد شيفت مفتوح حالياً.")
        return redirect('financial:dashboard')

    end_t = timezone.now()
    txns = shift.transactions.filter(account__account_type='CASH_DRAWER')
    cash_sales = Order.objects.filter(
        created_at__range=(shift.start_time, end_t)
    ).exclude(status='void').aggregate(s=Sum('cash_paid'))['s'] or Decimal('0.00')
    # Exclude _open_shift()'s own opening reconciliation entry — see close_shift for why.
    cash_in = txns.filter(transaction_type__in=['DEPOSIT', 'INCOME']).exclude(description__startswith='تسوية افتتاحية للشيفت').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    refunds = txns.filter(transaction_type='REFUND').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    expenses = txns.filter(transaction_type='EXPENSE').exclude(description__startswith='عجز افتتاحي في الشيفت').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    withdrawals = txns.filter(transaction_type='WITHDRAWAL').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    supplier_pay = txns.filter(transaction_type='SUPPLIER_PAYMENT').aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
    start_bal = shift.start_balance or Decimal('0.00')
    expected = start_bal + cash_sales + cash_in - refunds - expenses - withdrawals - supplier_pay

    return render(request, 'financial/shift_x_report.html', {
        'title': f'تقرير X — شيفت #{shift.id}',
        'shift': shift,
        'now': end_t,
        'start_bal': start_bal,
        'cash_sales': cash_sales,
        'cash_in': cash_in,
        'refunds': refunds,
        'expenses': expenses,
        'withdrawals': withdrawals,
        'supplier_pay': supplier_pay,
        'expected': expected,
        'print_mode': request.GET.get('print') == '1',
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
@require_profit_view
def profitability_view(request):
    """Profitability by product/category for a period (Phase 9.3)."""
    from .reports import profitability
    group = request.GET.get('group', 'product')
    if group not in ('product', 'category'):
        group = 'product'
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    rows, totals = profitability(date_from, date_to, group)
    if request.GET.get('export') == 'csv':
        from .reports import csv_response
        header = ['الصنف/القسم', 'الكمية', 'المبيعات', 'التكلفة', 'الربح', 'هامش %']
        data = [[r['name'], r['qty'], r['revenue'], r['cogs'], r['profit'], round(r['margin'], 1)] for r in rows]
        return csv_response('profitability', header, data)
    return render(request, 'financial/profitability.html', {
        'title': 'تقرير الربحية', 'rows': rows, 'totals': totals, 'group': group,
        'date_from': request.GET.get('date_from', ''), 'date_to': request.GET.get('date_to', ''),
        'print_mode': request.GET.get('print') == '1',
    })


@login_required
@require_permission('financial', 'view')
def system_health(request):
    """Operational integrity dashboard (Phase 9.9): live invariant checks."""
    from decimal import Decimal
    from django.db.models import Sum
    from products.models import WarehouseStock, StockBatch
    from financial.models import JournalLine
    from crm.models import Customer

    # 1) Stock invariant: Σ batches == warehouse stock
    stock_bad = 0
    for ws in WarehouseStock.objects.all():
        bsum = StockBatch.objects.filter(product=ws.product, warehouse=ws.warehouse).aggregate(s=Sum('current_quantity'))['s'] or Decimal('0')
        if abs(Decimal(str(bsum)) - (ws.quantity or Decimal('0'))) > Decimal('0.01'):
            stock_bad += 1

    # 2) Journal balanced
    agg = JournalLine.objects.aggregate(d=Sum('debit'), c=Sum('credit'))
    jd = agg['d'] or Decimal('0'); jc = agg['c'] or Decimal('0')
    journal_ok = abs(jd - jc) < Decimal('0.01')

    # 3) Customer statement closing == get_balance
    from crm.statements import build_customer_statement
    stmt_bad = 0
    for c in Customer.objects.all():
        try:
            if abs(build_customer_statement(c)['closing'] - c.get_balance()) > Decimal('0.01'):
                stmt_bad += 1
        except Exception:
            stmt_bad += 1

    checks = [
        {'name': 'تطابق المخزون (الدفعات = رصيد المخزن)', 'ok': stock_bad == 0, 'detail': f'{stock_bad} صنف غير متطابق'},
        {'name': 'توازن دفتر اليومية (مدين = دائن)', 'ok': journal_ok, 'detail': f'مدين {jd} / دائن {jc}'},
        {'name': 'تطابق كشوف حسابات العملاء', 'ok': stmt_bad == 0, 'detail': f'{stmt_bad} عميل غير متطابق'},
    ]
    return render(request, 'financial/system_health.html', {
        'title': 'صحة النظام', 'checks': checks, 'all_ok': all(c['ok'] for c in checks),
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
def vat_report_view(request):
    """VAT report (Phase 4.8)."""
    from .reports import vat_report
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    data = vat_report(date_from, date_to)
    return render(request, 'financial/vat_report.html', {
        'title': 'تقرير ضريبة القيمة المضافة', 'v': data,
        'date_from': request.GET.get('date_from', ''), 'date_to': request.GET.get('date_to', ''),
        'print_mode': request.GET.get('print') == '1',
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
@require_profit_view
def sales_analytics_view(request):
    """Sales analytics dashboard (Phase 9.6)."""
    from .reports import sales_analytics
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    data = sales_analytics(date_from, date_to)
    return render(request, 'financial/sales_analytics.html', {
        'title': 'تحليلات المبيعات', 'a': data,
        'date_from': request.GET.get('date_from', ''), 'date_to': request.GET.get('date_to', ''),
    })


@login_required
@require_granular_action('financial', 'reports', 'financial', 'view')
def financial_position_view(request):
    """Consolidated financial position (Phase 9.4)."""
    from .reports import financial_position
    date_from = _parse_date(request.GET.get('date_from'))
    date_to = _parse_date(request.GET.get('date_to'))
    data = financial_position(date_from, date_to)
    return render(request, 'financial/financial_position.html', {
        'title': 'المركز المالي', 'p': data,
        'date_from': request.GET.get('date_from', ''), 'date_to': request.GET.get('date_to', ''),
        'print_mode': request.GET.get('print') == '1',
    })


@login_required
@require_POST
def export_tables_excel(request):
    """Turn the tables a report page is showing into an .xlsx file (one sheet per table,
    right-to-left, numbers kept as numbers). The page sends exactly what the user sees —
    same filters, same figures — so the file always matches the screen. Only reached
    from a report page the user could already open."""
    import re
    from io import BytesIO
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    from django.http import HttpResponse

    try:
        payload = json.loads(request.body or b'{}')
    except ValueError:
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)
    title = (str(payload.get('title') or 'تقرير'))[:80]
    tables = payload.get('tables') or []
    if not isinstance(tables, list) or not tables:
        return JsonResponse({'status': 'error', 'message': 'لا توجد جداول في هذه الصفحة'}, status=400)

    num_re = re.compile(r'^-?[\d,]+(\.\d+)?$')

    def cell_value(text):
        t = str(text or '').strip()
        plain = t.replace('ج.م', '').replace('ج', '').replace('%', '').replace(' ', ' ').strip()
        if plain and num_re.match(plain.replace(' ', '')):
            try:
                n = float(plain.replace(',', '').replace(' ', ''))
                return int(n) if n.is_integer() and '.' not in plain else n
            except ValueError:
                pass
        return t

    wb = Workbook()
    wb.remove(wb.active)
    used = set()
    for i, tbl in enumerate(tables[:30]):
        name = re.sub(r'[\[\]\*\?/\:]', ' ', str(tbl.get('name') or '') or f'جدول {i + 1}')[:28].strip() or f'جدول {i + 1}'
        while name in used:
            name = (name[:24] + f' {i + 1}')
        used.add(name)
        ws = wb.create_sheet(name)
        ws.sheet_view.rightToLeft = True
        head_fill = PatternFill('solid', fgColor='E5E7EB')
        widths = {}
        for r, row in enumerate((tbl.get('rows') or [])[:20000], start=1):
            is_head = bool(row.get('head')) if isinstance(row, dict) else False
            cells = row.get('cells') if isinstance(row, dict) else row
            for c, text in enumerate(cells or [], start=1):
                cell = ws.cell(row=r, column=c, value=cell_value(text) if not is_head else str(text or '').strip())
                cell.alignment = Alignment(horizontal='right', vertical='center', wrap_text=False)
                if is_head:
                    cell.font = Font(bold=True)
                    cell.fill = head_fill
                widths[c] = max(widths.get(c, 0), min(60, len(str(text or '')) + 2))
        for c, w in widths.items():
            ws.column_dimensions[get_column_letter(c)].width = max(10, w)
        ws.freeze_panes = 'A2'

    out = BytesIO()
    wb.save(out)
    resp = HttpResponse(out.getvalue(),
                        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    from urllib.parse import quote
    fname = f"{title} {timezone.localdate().isoformat()}.xlsx"
    resp['Content-Disposition'] = "attachment; filename=\"report.xlsx\"; filename*=UTF-8''" + quote(fname)
    return resp

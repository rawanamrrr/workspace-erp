"""
Financial statements derived purely from the general journal (Phase 4.6).

These read JournalLine only — never Account.balance — so they are true double-entry
reports. A correct journal guarantees the trial balance's debit and credit columns are
equal.
"""
from decimal import Decimal

from django.db.models import Sum
from django.db.models.functions import Coalesce

from .models import Account, JournalLine

ZERO = Decimal('0.00')


def csv_response(filename, header, rows):
    """Build a UTF-8 (BOM) CSV download — opens cleanly in Excel incl. Arabic (Phase 9.8)."""
    import csv
    from django.http import HttpResponse
    resp = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    resp['Content-Disposition'] = f'attachment; filename="{filename}.csv"'
    resp.write('﻿')  # BOM so Excel detects UTF-8
    writer = csv.writer(resp)
    writer.writerow(header)
    for r in rows:
        writer.writerow(r)
    return resp

# Account types whose natural balance is a debit (assets/expenses) vs credit.
DEBIT_NATURE = {'ASSET', 'EXPENSE', 'CASH_DRAWER', 'SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY'}


def _lines(date_from=None, date_to=None):
    qs = JournalLine.objects.select_related('account', 'entry')
    if date_from:
        qs = qs.filter(entry__posted_at__date__gte=date_from)
    if date_to:
        qs = qs.filter(entry__posted_at__date__lte=date_to)
    return qs


def account_balances(date_from=None, date_to=None):
    """Return per-account totals: list of dicts with debit, credit and signed balance
    (positive = debit-side). Only accounts with movement are included."""
    rows = (
        _lines(date_from, date_to)
        .values('account_id', 'account__name', 'account__code', 'account__account_type')
        .annotate(
            debit=Coalesce(Sum('debit'), ZERO),
            credit=Coalesce(Sum('credit'), ZERO),
        )
        .order_by('account__code', 'account__name')
    )
    out = []
    for r in rows:
        debit = r['debit'] or ZERO
        credit = r['credit'] or ZERO
        out.append({
            'id': r['account_id'],
            'code': r['account__code'] or '',
            'name': r['account__name'],
            'type': r['account__account_type'],
            'debit': debit,
            'credit': credit,
            'balance': debit - credit,  # signed: + = net debit
        })
    return out


def trial_balance(date_from=None, date_to=None):
    """Trial balance: each account's net shown in the debit or credit column, with
    column totals that must be equal."""
    rows = account_balances(date_from, date_to)
    tb = []
    total_debit = ZERO
    total_credit = ZERO
    for r in rows:
        bal = r['balance']
        debit_col = bal if bal > 0 else ZERO
        credit_col = -bal if bal < 0 else ZERO
        total_debit += debit_col
        total_credit += credit_col
        tb.append({**r, 'debit_col': debit_col, 'credit_col': credit_col})
    return {
        'rows': tb,
        'total_debit': total_debit,
        'total_credit': total_credit,
        'balanced': (total_debit - total_credit).copy_abs() < Decimal('0.01'),
    }


def month_targets(today=None):
    """This month's progress against the targets set in system settings: revenue from
    paid invoices (net of VAT, the same figure the dashboard shows) and the number of
    subscriptions/packages sold. None when no target is set."""
    import calendar
    from django.utils import timezone
    from settings.policies import get_policy
    from sales.models import Order
    from workspace.models import Subscription
    today = today or timezone.localdate()
    try:
        rev_target = Decimal(str(get_policy('targets.monthly_revenue') or '0'))
    except Exception:
        rev_target = ZERO
    sub_target = int(get_policy('targets.monthly_subscriptions') or 0)
    if rev_target <= 0 and sub_target <= 0:
        return None
    first = today.replace(day=1)
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    days_left = days_in_month - today.day + 1
    orders = Order.objects.active().filter(is_completed=True, created_at__date__gte=first, created_at__date__lte=today)
    revenue = sum((Decimal(str(o.total_amount or 0)) - Decimal(str((o.vat_breakdown() or {}).get('tax') or 0))
                   for o in orders), ZERO)
    subs = Subscription.objects.filter(created_at__date__gte=first, created_at__date__lte=today).count()

    def pct(done, goal):
        return min(100, int(done * 100 / goal)) if goal else 0
    return {
        'revenue': revenue, 'revenue_target': rev_target, 'revenue_pct': pct(revenue, rev_target),
        'revenue_left': max(ZERO, rev_target - revenue),
        'revenue_per_day': (max(ZERO, rev_target - revenue) / days_left).quantize(Decimal('1')) if rev_target else ZERO,
        'subs': subs, 'subs_target': sub_target, 'subs_pct': pct(subs, sub_target),
        'month_pct': int(today.day * 100 / days_in_month), 'days_left': days_left,
    }


CASH_TYPES = ('CASH_DRAWER', 'SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY')


def balance_sheet(as_of=None):
    """Balance sheet (الميزانية العمومية) at the end of `as_of` (None = today), straight
    from the journal: what the business owns (assets), what it owes (liabilities) and
    what belongs to the owner (equity + profit not yet closed). Double entry keeps
    assets = liabilities + equity; `balanced` says whether it does."""
    rows = account_balances(None, as_of)
    assets, liabilities, equity = [], [], []
    earnings = ZERO
    for r in rows:
        t, bal = r['type'], r['balance']
        if t in ('REVENUE', 'EXPENSE'):
            earnings += -bal          # revenue is credit-natured, expenses debit
            continue
        if bal == 0:
            continue
        if t == 'ASSET' or t in CASH_TYPES:
            assets.append({**r, 'amount': bal, 'is_cash': t in CASH_TYPES})
        elif t == 'LIABILITY':
            liabilities.append({**r, 'amount': -bal})
        else:
            equity.append({**r, 'amount': -bal})
    total_assets = sum((a['amount'] for a in assets), ZERO)
    total_liabilities = sum((l['amount'] for l in liabilities), ZERO)
    total_equity = sum((e['amount'] for e in equity), ZERO) + earnings
    return {
        'assets': assets, 'liabilities': liabilities, 'equity': equity, 'earnings': earnings,
        'cash_total': sum((a['amount'] for a in assets if a['is_cash']), ZERO),
        'total_assets': total_assets, 'total_liabilities': total_liabilities, 'total_equity': total_equity,
        'total_le': total_liabilities + total_equity,
        'balanced': (total_assets - total_liabilities - total_equity).copy_abs() < Decimal('0.01'),
    }


def financial_position(date_from=None, date_to=None):
    """Consolidated position (Phase 9.4): cash/bank balances, total AR, total AP,
    inventory value, and expenses by category for the period. Read-only."""
    from django.db.models import Count
    from .models import Account
    from crm.models import Customer
    from products.models import Supplier, StockBatch
    from sales.models import Expense

    # Cash & bank operational accounts.
    cash_types = ['CASH_DRAWER', 'SAFE', 'BANK', 'VODAFONE_CASH', 'INSTAPAY']
    cash_rows = list(Account.objects.filter(account_type__in=cash_types)
                     .values('name', 'account_type', 'balance').order_by('account_type'))
    cash_total = sum((Decimal(str(r['balance'] or 0)) for r in cash_rows), ZERO)

    # Receivables (customers who owe us) and payables (suppliers we owe).
    ar = ZERO
    for c in Customer.objects.all():
        bal = c.get_balance()
        if bal and bal > 0:
            ar += bal
    ap = ZERO
    for s in Supplier.objects.all():
        bal = getattr(s, 'outstanding_balance', ZERO) or ZERO
        if bal > 0:
            ap += bal

    # Inventory value at cost.
    inv_value = ZERO
    for b in StockBatch.objects.filter(current_quantity__gt=0).only('current_quantity', 'purchase_price'):
        inv_value += (b.current_quantity or ZERO) * (b.purchase_price or ZERO)

    # Expenses by category for the period. "سلفة موظفين" excluded — it's an auto-logged
    # receivable (see sales.Expense.EXPENSE_CATEGORIES), not a real operating cost, and
    # counting it here would overstate this box's total.
    exp = Expense.objects.exclude(category='advance')
    if date_from:
        exp = exp.filter(date__gte=date_from)
    if date_to:
        exp = exp.filter(date__lte=date_to)
    exp_rows = list(exp.values('category').annotate(total=Coalesce(Sum('amount'), ZERO), n=Count('id')).order_by('-total'))
    cat_labels = dict(Expense.EXPENSE_CATEGORIES)
    for r in exp_rows:
        r['label'] = cat_labels.get(r['category'], r['category'] or 'أخرى')
    exp_total = sum((r['total'] for r in exp_rows), ZERO)

    return {
        'cash_rows': cash_rows, 'cash_total': cash_total,
        'ar': ar, 'ap': ap, 'inventory_value': inv_value,
        'net_worth_est': cash_total + ar + inv_value - ap,
        'exp_rows': exp_rows, 'exp_total': exp_total,
    }


def sales_analytics(date_from=None, date_to=None):
    """Sales analytics (Phase 9.6): best sellers, profit leaders, and breakdowns by hour,
    weekday, cashier and payment method. Read-only."""
    from django.db.models import Count, F, DecimalField, ExpressionWrapper
    from django.db.models.functions import ExtractHour, ExtractWeekDay
    from sales.models import Order, OrderItem

    orders = Order.objects.active()
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)

    summary = orders.aggregate(
        invoices=Count('id'),
        total=Coalesce(Sum('total_amount'), ZERO),
    )
    inv = summary['invoices'] or 0
    avg_basket = (summary['total'] / inv) if inv else ZERO

    rev = ExpressionWrapper(F('quantity') * F('price'), output_field=DecimalField(max_digits=14, decimal_places=2))
    items = OrderItem.objects.filter(order__in=orders, is_void=False)

    best_qty = list(items.values('product__name').annotate(
        qty=Coalesce(Sum('quantity'), ZERO), revenue=Coalesce(Sum(rev), ZERO)
    ).order_by('-qty')[:10])
    top_rev = list(items.values('product__name').annotate(
        qty=Coalesce(Sum('quantity'), ZERO), revenue=Coalesce(Sum(rev), ZERO)
    ).order_by('-revenue')[:10])

    # Profit leaders (COGS-based), added up in the database.
    from sales.models import line_cogs_expr
    prof = {}
    for r in items.values('product__name').annotate(
            rv=Coalesce(Sum(rev), ZERO), cg=Sum(line_cogs_expr())).order_by():
        name = r['product__name'] or 'صنف محذوف'
        prof[name] = prof.get(name, ZERO) + (Decimal(str(r['rv'] or 0)) - Decimal(str(r['cg'] or 0))).quantize(Decimal('0.01'))
    top_profit = sorted(({'name': k, 'profit': v} for k, v in prof.items()), key=lambda r: r['profit'], reverse=True)[:10]

    by_hour = {h: ZERO for h in range(24)}
    for r in orders.annotate(h=ExtractHour('created_at')).values('h').annotate(t=Coalesce(Sum('total_amount'), ZERO)):
        by_hour[r['h']] = r['t']
    hour_rows = [{'label': f'{h:02d}:00', 'total': by_hour[h]} for h in range(24)]
    hour_max = max(by_hour.values()) or ZERO

    wd_names = {1: 'الأحد', 2: 'الإثنين', 3: 'الثلاثاء', 4: 'الأربعاء', 5: 'الخميس', 6: 'الجمعة', 7: 'السبت'}
    by_wd = {i: ZERO for i in range(1, 8)}
    for r in orders.annotate(w=ExtractWeekDay('created_at')).values('w').annotate(t=Coalesce(Sum('total_amount'), ZERO)):
        by_wd[r['w']] = r['t']
    wd_rows = [{'label': wd_names[i], 'total': by_wd[i]} for i in range(1, 8)]
    wd_max = max(by_wd.values()) or ZERO

    by_cashier = list(orders.values('user__username').annotate(
        invoices=Count('id'), total=Coalesce(Sum('total_amount'), ZERO)).order_by('-total')[:15])

    by_payment = orders.aggregate(
        cash=Coalesce(Sum('cash_paid'), ZERO), wallet=Coalesce(Sum('wallet_paid'), ZERO),
        instapay=Coalesce(Sum('instapay_paid'), ZERO), visa=Coalesce(Sum('visa_paid'), ZERO))

    return {
        'summary': summary, 'avg_basket': avg_basket,
        'best_qty': best_qty, 'top_rev': top_rev, 'top_profit': top_profit,
        'hour_rows': hour_rows, 'hour_max': hour_max,
        'wd_rows': wd_rows, 'wd_max': wd_max,
        'by_cashier': by_cashier, 'by_payment': by_payment,
    }


def vat_report(date_from=None, date_to=None):
    """VAT summary (Phase 4.8) — output VAT on sales minus input VAT on confirmed
    purchases = net VAT payable.

    Each order's own vat_amount/vat_breakdown() is used instead of re-deriving VAT
    from its gross total_amount — that total also carries service charge and (in
    "not included" mode) an already-separate VAT add-on, so blindly running the
    VAT-inclusive extraction formula (gross * rate / (100 + rate)) against the whole
    total double-counts the service charge as if it were part of the VATable price
    and, for "not included" orders, re-derives a VAT figure that doesn't match what
    was actually charged. Using vat_breakdown() reuses the exact per-order snapshot
    (rate/mode locked in at checkout) that the invoice/refund/dashboard already rely on.

    Touches no checkout logic; if the configured rate is 0 the report simply shows zeros.

    Only orders that have actually been paid (Order.is_completed=True) count — a
    waiter's open dine-in tab (sent to the kitchen but not yet closed/paid) must
    not show up as sales/VAT before any money
    has actually changed hands.
    """
    from settings.policies import get_policy
    from sales.models import Order, ReturnInvoice
    from products.models import PurchaseInvoiceItem

    rate = Decimal(str(get_policy('tax.vat_rate') or 0))

    orders = Order.objects.active().filter(is_completed=True)
    returns = ReturnInvoice.objects.all()
    pitems = PurchaseInvoiceItem.objects.filter(invoice__status='CONFIRMED')
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
        returns = returns.filter(created_at__date__gte=date_from)
        pitems = pitems.filter(invoice__created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)
        returns = returns.filter(created_at__date__lte=date_to)
        pitems = pitems.filter(invoice__created_at__date__lte=date_to)

    sales_gross = orders.aggregate(s=Coalesce(Sum('total_amount'), ZERO))['s']
    returns_gross = returns.aggregate(s=Coalesce(Sum('total_refund_amount'), ZERO))['s']
    net_sales = sales_gross - returns_gross

    output_vat_sales = sum(
        (vb['tax'] for vb in (o.vat_breakdown() for o in orders) if vb),
        ZERO,
    )
    output_vat_returns = returns.aggregate(s=Coalesce(Sum('vat_amount'), ZERO))['s']
    output_vat = output_vat_sales - output_vat_returns
    net_sales_ex = net_sales - output_vat

    input_vat = pitems.aggregate(s=Coalesce(Sum('tax_amount'), ZERO))['s']

    return {
        'rate': rate,
        'vat_number': get_policy('tax.vat_number') or '',
        'sales_gross': sales_gross,
        'returns_gross': returns_gross,
        'net_sales': net_sales,
        'net_sales_ex': net_sales_ex,
        'output_vat': output_vat,
        'input_vat': input_vat,
        'net_payable': output_vat - input_vat,
    }


def profitability(date_from=None, date_to=None, group='product'):
    """Profitability by product or category over a period (Phase 9.3), COGS-based."""
    from django.db.models import Count
    from sales.models import Order, OrderItem

    orders = Order.objects.active()
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)

    from sales.models import line_revenue_expr, line_cogs_expr
    items = OrderItem.objects.filter(order__in=orders, is_void=False)
    if group == 'category':
        key_field, missing = 'product__category__name', 'بدون قسم'
    else:
        key_field, missing = 'product__name', 'صنف محذوف'
    buckets = {}
    for r in (items.values(key_field)
              .annotate(qty=Sum('quantity'), revenue=Sum(line_revenue_expr()), cogs=Sum(line_cogs_expr()))
              .order_by()):
        key = r[key_field] or missing
        b = buckets.setdefault(key, {'name': key, 'qty': Decimal('0'), 'revenue': Decimal('0.00'), 'cogs': Decimal('0.00')})
        b['qty'] += Decimal(str(r['qty'] or 0))
        b['revenue'] += Decimal(str(r['revenue'] or 0)).quantize(Decimal('0.01'))
        b['cogs'] += Decimal(str(r['cogs'] or 0)).quantize(Decimal('0.01'))

    rows = []
    tot_rev = tot_cogs = Decimal('0.00')
    for b in buckets.values():
        profit = b['revenue'] - b['cogs']
        margin = (profit / b['revenue'] * 100) if b['revenue'] > 0 else Decimal('0')
        rows.append({**b, 'profit': profit, 'margin': margin})
        tot_rev += b['revenue']
        tot_cogs += b['cogs']
    rows.sort(key=lambda r: r['profit'], reverse=True)
    tot_profit = tot_rev - tot_cogs
    totals = {'revenue': tot_rev, 'cogs': tot_cogs, 'profit': tot_profit,
              'margin': (tot_profit / tot_rev * 100) if tot_rev > 0 else Decimal('0')}
    return rows, totals


def _movement_summary(orders, returns, txn_qs, receipts_qs, supplier_pay_qs):
    """Shared shape for a movement summary — sales/returns/cash in-out/net — built from
    already-scoped querysets. Used both for a single day (daily_summary) and for one
    shift within that day (_shift_summary), so the two render with the same template.
    """
    from django.db.models import Count

    o = orders.aggregate(
        count=Count('id'),
        total=Coalesce(Sum('total_amount'), ZERO),
        cash=Coalesce(Sum('cash_paid'), ZERO),
        wallet=Coalesce(Sum('wallet_paid'), ZERO),
        instapay=Coalesce(Sum('instapay_paid'), ZERO),
        visa=Coalesce(Sum('visa_paid'), ZERO),
        received=Coalesce(Sum('received_amount'), ZERO),
    )
    credit_sales = (o['total'] or ZERO) - (o['received'] or ZERO)

    r = returns.aggregate(count=Count('id'), total=Coalesce(Sum('total_refund_amount'), ZERO))
    cash_refunds = returns.filter(refund_method='cash').aggregate(
        t=Coalesce(Sum('total_refund_amount'), ZERO))['t']

    def _txn_sum(ttype):
        return txn_qs.filter(transaction_type=ttype).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

    # سلفة موظف posts as a WITHDRAWAL (financial.advance_create — it's a receivable, not
    # a real cost, so it must stay out of the P&L's EXPENSE-only siblings) but on ملخص
    # اليوم it belongs under مصروفات alongside صرف راتب (a genuine EXPENSE), not lumped
    # into "سحوبات" next to actual owner drawings — same reclassification as
    # financial.views.close_shift's total_expenses_display/advance_display.
    advance_amount = txn_qs.filter(
        transaction_type='WITHDRAWAL', expense__category='advance'
    ).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

    expenses = _txn_sum('EXPENSE') + advance_amount
    withdrawals = _txn_sum('WITHDRAWAL') - advance_amount
    other_income = _txn_sum('INCOME')

    receipts = receipts_qs.aggregate(count=Count('id'), total=Coalesce(Sum('amount'), ZERO))
    supplier_pay = supplier_pay_qs.aggregate(count=Count('id'), total=Coalesce(Sum('amount'), ZERO))

    cash_in = (o['cash'] or ZERO) + (receipts['total'] or ZERO) + other_income
    cash_out = (cash_refunds or ZERO) + expenses + withdrawals + (supplier_pay['total'] or ZERO)

    return {
        'sales': o,
        'credit_sales': credit_sales,
        'returns': r,
        'cash_refunds': cash_refunds,
        'expenses': expenses,
        'withdrawals': withdrawals,
        'other_income': other_income,
        'receipts': receipts,
        'supplier_pay': supplier_pay,
        'cash_in': cash_in,
        'cash_out': cash_out,
        'net_cash': cash_in - cash_out,
    }


def _shift_summary(shift):
    """Same breakdown as daily_summary, scoped to one شيفت instead of a calendar day.

    Order/Transaction carry a real `shift` FK (set at checkout/expense-entry time), so
    those are scoped precisely. ReturnInvoice/CustomerPayment/SupplierPayment don't
    (Phase 9.1 never added one) — those fall back to the shift's own time window,
    open-ended at `now()` for a still-open shift.
    """
    from django.utils import timezone
    from sales.models import Order, ReturnInvoice
    from financial.models import Transaction
    from crm.models import CustomerPayment
    from products.models import SupplierPayment

    start = shift.start_time
    end = shift.end_time or timezone.now()

    orders = Order.objects.active().filter(shift=shift)
    returns = ReturnInvoice.objects.filter(created_at__range=(start, end))
    txn_qs = Transaction.objects.filter(shift=shift)
    receipts_qs = CustomerPayment.objects.filter(
        transaction_type='payment', created_at__range=(start, end)
    ).exclude(payment_method__in=['return_credit', 'return_cash_payout'])
    supplier_pay_qs = SupplierPayment.objects.filter(date__range=(start, end))

    summary = _movement_summary(orders, returns, txn_qs, receipts_qs, supplier_pay_qs)
    summary['shift'] = shift
    return summary


def daily_summary(day):
    """One-day movement summary (Phase 9.1): sales, returns, receipts, expenses,
    withdrawals, supplier payments, and the net cash position — all for `day` — plus
    the same breakdown per individual شيفت that started that day."""
    from sales.models import Order, ReturnInvoice
    from financial.models import Transaction, DailyShift
    from crm.models import CustomerPayment
    from products.models import SupplierPayment

    orders = Order.objects.active().filter(created_at__date=day)
    returns = ReturnInvoice.objects.filter(created_at__date=day)
    txn_qs = Transaction.objects.filter(created_at__date=day)
    receipts_qs = CustomerPayment.objects.filter(transaction_type='payment', created_at__date=day).exclude(
        payment_method__in=['return_credit', 'return_cash_payout'])
    supplier_pay_qs = SupplierPayment.objects.filter(date__date=day)

    summary = _movement_summary(orders, returns, txn_qs, receipts_qs, supplier_pay_qs)
    summary['day'] = day
    summary['shifts'] = [
        _shift_summary(s) for s in
        DailyShift.objects.filter(start_time__date=day).order_by('start_time')
    ]
    return summary


def income_statement(date_from=None, date_to=None):
    """Profit & loss from the journal, by nominal code."""
    rows = {r['code']: r for r in account_balances(date_from, date_to)}

    def credit_bal(code):
        r = rows.get(code)
        return (-r['balance']) if r else ZERO  # revenue is credit-natured

    def debit_bal(code):
        r = rows.get(code)
        return r['balance'] if r else ZERO

    sales_revenue = credit_bal('4100')
    sales_returns = debit_bal('4110')   # contra-revenue (natural debit)
    other_income = credit_bal('4200')
    cogs = debit_bal('5100')
    opex = debit_bal('5200')

    net_revenue = sales_revenue - sales_returns
    gross_profit = net_revenue - cogs
    net_profit = gross_profit + other_income - opex

    return {
        'sales_revenue': sales_revenue,
        'sales_returns': sales_returns,
        'net_revenue': net_revenue,
        'cogs': cogs,
        'gross_profit': gross_profit,
        'other_income': other_income,
        'opex': opex,
        'net_profit': net_profit,
    }


FIXED_EXPENSE_CATEGORIES = ('rent', 'salary', 'electricity', 'internet')


def cash_flow(date_from, date_to):
    """Cash that came in and went out between two dates, the expenses split into fixed
    (rent, salaries, utilities, internet) and variable, and the break-even point: the
    revenue needed in this period to cover the fixed costs.

    Revenue, profit and cash are deliberately three different numbers here: revenue is
    what was invoiced, profit is revenue minus costs, and cash is what was actually
    collected and paid out."""
    from sales.models import Order, ReturnInvoice, Expense
    from financial.models import Transaction
    from crm.models import CustomerPayment
    from products.models import SupplierPayment

    rng = dict(created_at__date__gte=date_from, created_at__date__lte=date_to)
    orders = Order.objects.active().filter(**rng)
    returns = ReturnInvoice.objects.filter(**rng)
    txn_qs = Transaction.objects.filter(**rng)
    receipts_qs = CustomerPayment.objects.filter(transaction_type='payment', **rng).exclude(
        payment_method__in=['return_credit', 'return_cash_payout'])
    supplier_pay_qs = SupplierPayment.objects.filter(date__date__gte=date_from, date__date__lte=date_to)
    flow = _movement_summary(orders, returns, txn_qs, receipts_qs, supplier_pay_qs)

    labels = dict(Expense.EXPENSE_CATEGORIES)
    fixed_rows, variable_rows = [], []
    fixed = variable = ZERO
    for row in (Expense.objects.filter(date__gte=date_from, date__lte=date_to).exclude(category='advance')
                .values('category').annotate(total=Coalesce(Sum('amount'), ZERO)).order_by('-total')):
        item = {'label': labels.get(row['category'], row['category']), 'total': row['total']}
        if row['category'] in FIXED_EXPENSE_CATEGORIES:
            fixed_rows.append(item)
            fixed += row['total']
        else:
            variable_rows.append(item)
            variable += row['total']

    pnl = income_statement(date_from, date_to)
    revenue = pnl['net_revenue']
    variable_costs = pnl['cogs'] + variable
    margin = revenue - variable_costs
    ratio = (margin / revenue) if revenue > 0 else None
    break_even = (fixed / ratio) if ratio and ratio > 0 else None
    days = (date_to - date_from).days + 1
    return {
        'flow': flow, 'pnl': pnl,
        'non_cash_in': (flow['sales']['wallet'] or ZERO) + (flow['sales']['instapay'] or ZERO) + (flow['sales']['visa'] or ZERO),
        'fixed_rows': fixed_rows, 'variable_rows': variable_rows, 'fixed': fixed, 'variable': variable,
        'revenue': revenue, 'variable_costs': variable_costs, 'margin': margin,
        'ratio_percent': (ratio * 100) if ratio is not None else None,
        'break_even': break_even,
        'break_even_daily': (break_even / days) if break_even is not None and days > 0 else None,
        'reached': break_even is not None and revenue >= break_even,
        'gap': (break_even - revenue) if break_even is not None else None,
        'progress': min(100, int(revenue * 100 / break_even)) if break_even else 0,
        'days': days,
    }

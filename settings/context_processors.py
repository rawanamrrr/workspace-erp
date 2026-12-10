from .models import SystemSetting
from .market_profiles import WORKSPACE_KEY, WORKSPACE_PROFILE


def system_settings(request):
    try:
        settings_obj = SystemSetting.objects.first()
    except Exception:
        settings_obj = None

    try:
        from products.models import Product
        unit_choices = Product.get_combined_unit_choices()
    except Exception:
        unit_choices = []

    return {
        'sys_settings': settings_obj,
        'unit_choices': unit_choices,
    }


def system_policies(request):
    """Expose the resolved Layer-2 policy map to every template.

    Keys are dotted (`sales.show_profit_on_invoice`); Django templates can't resolve dotted
    dict keys, so we nest them by group: templates read `policies.sales.show_profit_on_invoice`.
    Backend code uses settings.policies.get_policy('sales.show_profit_on_invoice') instead.
    """
    try:
        from .policies import resolved_policies
        nested = {}
        for key, val in resolved_policies().items():
            group, _, name = key.partition('.')
            nested.setdefault(group, {})[name] = val
        return {'policies': nested}
    except Exception:
        return {'policies': {}}


def user_capabilities(request):
    """Expose resolved per-user operational capabilities to every template (Phase 3.2).

    `can_view_profit` — templates wrap profit columns/figures in `{% if can_view_profit %}`.
    `can_edit_price` — controls whether the POS cart's inline price field is editable; the
    backend already silently overrides the price server-side when this is False (see
    submit_order_ajax), but the input stayed editable in the UI regardless, which is
    confusing — the cashier could type a different price and only find out at checkout
    that it didn't actually apply.
    Master/superuser always pass (see UserProfile helpers). Anonymous/profile-less users
    default to False (most restrictive).
    """
    can_view_profit = False
    can_edit_price = False
    can_change_unit = True
    try:
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            prof = getattr(user, 'profile', None)
            if prof is not None:
                can_view_profit = prof.allows_view_profit()
                can_edit_price = prof.allows_price_edit()
                can_change_unit = prof.allows_change_unit()
            elif user.is_superuser:
                can_view_profit = True
                can_edit_price = True
                can_change_unit = True
    except Exception:
        can_view_profit = False
        can_edit_price = False
        can_change_unit = True

    # Two shift actions the sidebar used to offer unconditionally inside the vault menu.
    # Opening a shift needs its own per-user flag, and the X report is gated on
    # financial:shift_report falling back to pos.view — so an accountant, who has neither,
    # was shown both links and got "ممنوع" on each. The menu now asks the same questions
    # the views do.
    can_open_shift = False
    can_see_shift_report = False
    try:
        from accounts.permissions import cashier_can_open_shift, has_granular_action
        user = getattr(request, 'user', None)
        if user is not None and user.is_authenticated:
            can_open_shift = cashier_can_open_shift(user)
            can_see_shift_report = has_granular_action(
                user, 'financial', 'shift_report', 'pos', 'view')
    except Exception:
        can_open_shift = False
        can_see_shift_report = False

    return {
        'can_view_profit': can_view_profit,
        'can_edit_price': can_edit_price,
        'can_change_unit': can_change_unit,
        'can_open_shift': can_open_shift,
        'can_see_shift_report': can_see_shift_report,
    }


def market_profile(request):
    """Expose the fixed store profile to every template.

    `mp`          -> the profile dict (terms/show/features), e.g. mp.terms.cost_label.
    `market_type` -> always 'workspace' (kept for older templates/scripts).
    """
    return {'mp': WORKSPACE_PROFILE, 'market_type': WORKSPACE_KEY}


def business_date(request):
    """Expose "يوم العمل" (see financial.models.get_business_date) to every template as
    `business_date_str` (YYYY-MM-DD) — base.html renders it into `window.BUSINESS_DATE`
    so the shared setRange() quick-filter buttons ("اليوم"/"أمس"/...) build their range
    from the shift-defined business day instead of the browser's own wall-clock date,
    matching every server-side "اليوم" default (dashboard, KDS, reports...) which already
    uses get_business_date() instead of the real calendar date.
    """
    try:
        from financial.models import get_business_date
        return {'business_date_str': get_business_date().strftime('%Y-%m-%d')}
    except Exception:
        from django.utils import timezone
        return {'business_date_str': timezone.localdate().strftime('%Y-%m-%d')}


# Report pages that get the «Excel / PDF» export buttons (templates/includes/report_export.html).
REPORT_VIEWS = {
    'financial:trial_balance', 'financial:income_statement', 'financial:balance_sheet',
    'financial:cash_flow', 'financial:daily_summary', 'financial:profitability',
    'financial:vat_report', 'financial:sales_analytics', 'financial:financial_position',
    'financial:shift_history', 'financial:all_transactions', 'financial:dashboard',
    'financial:salary_list', 'financial:advance_list', 'financial:deal_report', 'financial:account_detail',
    'financial:attendance_daily',
    'sales:order_list', 'sales:order_report', 'sales:expense_list', 'sales:expense_report',
    'crm:customer_list', 'crm:ar_aging', 'crm:customer_report',
    'products:low_stock_report', 'products:stock_valuation', 'products:expiry_report', 'products:ap_aging',
    'products:inventory_insights', 'products:sold_items_list', 'products:sold_items_report',
    'products:transaction_list', 'products:product_list', 'products:raw_material_list',
    'products:supplier_list', 'products:purchase_invoice_list',
    'workspace:reports', 'workspace:history', 'workspace:subscriptions', 'workspace:subscription_detail',
}


def report_export(request):
    match = getattr(request, 'resolver_match', None)
    return {'report_export': bool(match and match.view_name in REPORT_VIEWS)}

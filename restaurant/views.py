import json
import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction as db_transaction
from django.db.models import Exists as _Exists, OuterRef as _OuterRef, Prefetch as _Prefetch, Sum
from django.db.models.functions import Length as _Length
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.dateparse import parse_datetime
from django.views.decorators.http import require_POST

from django.core.exceptions import PermissionDenied
from accounts.permissions import has_permission, require_permission
from products.models import Category, Product, Warehouse
from sales.models import Order, OrderItem
from sales.services import deduct_item_recipe, restore_item_stock
from sales.utils import get_active_shift

from .consumers import push_event
from .models import (
    MenuModifier, MenuModifierGroup, Recipe, RecipeItem, Section,
    SubRecipe, SubRecipeItem, Table, compatible_units,
)

logger = logging.getLogger(__name__)


def _recompute_order_totals(order):
    """Recalculate subtotal/service-charge/total from current non-void items.

    Shared by add-items and void-item so a void always re-derives the service charge
    from the surviving subtotal instead of leaving a stale (too-high) charge behind.
    Caller is responsible for order.save(update_fields=[...]).
    """
    from sales.services import compute_dine_in_service_charge, compute_vat_amount

    order.subtotal_amount = sum((i.subtotal for i in order.items.filter(is_void=False)), Decimal('0'))
    # VAT and the service charge are each an independent percentage of the same
    # post-discount subtotal, added side by side — not compounded on top of each other.
    # Service charge used to be computed on the raw subtotal_amount (before discount),
    # so a discounted dine-in order still paid full service charge on the un-discounted
    # amount while VAT correctly used the discounted base.
    discounted_subtotal = max(Decimal('0'), order.subtotal_amount - Decimal(str(order.discount)))
    order.service_charge = compute_dine_in_service_charge(discounted_subtotal, order.order_type)
    # Pinned to the rate this order was actually opened under (vat_rate_snapshot), not
    # whatever the store's live VAT setting happens to be right now — otherwise a rate
    # change would silently re-price an already-open table's VAT on every add-item/void.
    order.vat_amount = compute_vat_amount(discounted_subtotal, order.vat_rate_snapshot, order.vat_included_snapshot)
    order.total_amount = discounted_subtotal + order.service_charge + order.vat_amount


def _open_workspace_session(order):
    """The workspace visit this invoice belongs to while that visit is still open, else None."""
    if order.order_type != Order.ORDER_TYPE_WORKSPACE:
        return None
    from workspace.models import Session
    return Session.objects.filter(order=order, status__in=Session.OPEN_STATUSES).select_related('space').first()


def _active_branch(request):
    """Resolve the branch (Warehouse) the current user is working in.

    Mirrors the POS warehouse-selection logic: honor ?branch_id, else the user's
    first allowed sales-point warehouse.
    """
    warehouses = Warehouse.objects.filter(is_active=True, is_sales_point=True)
    if not request.user.is_superuser:
        profile = getattr(request.user, 'profile', None)
        if profile and profile.allowed_warehouses.exists():
            warehouses = warehouses.filter(id__in=profile.allowed_warehouses.all())
    branch_id = request.GET.get('branch_id')
    if branch_id:
        b = warehouses.filter(id=branch_id).first()
        if b:
            return b, warehouses
    return warehouses.first(), warehouses


# ─────────────────────────────────────────────
#  SETUP — sections/tables (manager-facing, no Django admin needed)
# ─────────────────────────────────────────────



# ─────────────────────────────────────────────
#  WAITER SCREEN — table map
# ─────────────────────────────────────────────

def _waiter_only_user(user):
    """A user whose access is limited to the waiter module (no other module) has no
    use for the top navbar/sidebar — they can never navigate anywhere else with it
    anyway — so hiding it gives the tables grid / order screen the extra room. Same
    treatment as kitchen_only_user (kds_view below) and cashier_only_user
    (sales/views.py pos_view). Master/superuser always keep the normal chrome even if
    their profile has no explicit role permissions recorded.
    """
    prof = getattr(user, 'profile', None)
    if user.is_superuser or getattr(prof, 'is_master', False) or prof is None:
        return False
    granted_modules = {m for m, actions in prof.get_all_permissions().items() if actions}
    return granted_modules == {'waiter'}








def _waiter_menu_context(order):
    """Modifier/variant pickers + the current cart snapshot — identical whether the
    order being built belongs to a table or not (table-less takeaway orders reuse
    this exact same building UI).
    """
    from .services import build_modifier_map

    categories = Category.objects.filter(is_active=True).prefetch_related('products').order_by('name')
    modifier_map = build_modifier_map()

    # Same "اختر المقاس" mechanism as POS — a product with sizes (ProductVariant,
    # color='') must have one picked before it can be added to the cart at all.
    variant_map = {}
    for p in Product.objects.filter(is_active=True, has_variants=True).prefetch_related('variants'):
        variants = [{'id': v.id, 'label': v.label, 'price': float(v.price)}
                    for v in p.variants.filter(is_active=True, color='')]
        if variants:
            variant_map[p.id] = variants

    order_json = None
    if order:
        vat = order.vat_breakdown()
        svc = order.service_charge_breakdown()
        order_json = json.dumps({
            'id': order.id,
            'customer_id': order.customer_id,
            'notes': order.notes or '',
            'kitchen_status': order.kitchen_status,
            'is_open': order.is_open,
            'subtotal_amount': float(order.subtotal_amount),
            'service_charge': float(svc['amount']) if svc else 0,
            'service_charge_included': svc['included'] if svc else False,
            'vat_amount': float(vat['tax']) if vat else 0,
            'vat_included': vat['included'] if vat else False,
            'total_amount': float(order.total_amount),
            'items': [{
                'id': it.id,
                'product_id': it.product_id,
                'product_name': it.product.name if it.product else '',
                'variant_label': it.variant.label if it.variant_id else '',
                'quantity': float(it.quantity),
                'price': float(it.price),
                'subtotal': float(it.subtotal),
                'is_void': it.is_void,
                'note': it.note,
                'modifiers': it.modifiers or [],
            } for it in order.items.all()],
        })

    # Calories/allergens/serve-temperature per product — looked up by the cart's "ℹ️"
    # info button (see showItemInfo in waiter_order.html) for both pending and
    # already-sent lines, without a round trip per click.
    product_specs = {}
    for cat in categories:
        for p in cat.products.all():
            product_specs[p.id] = {
                'name': p.name,
                'calories': p.calories,
                'allergens': p.allergens,
                'serve_temperature': p.get_serve_temperature_display() if p.serve_temperature else '',
            }

    # Customer list for the آجل/partial-payment close — lets the waiter attach the
    # unpaid remainder to a customer's balance instead of it vanishing into credit_paid
    # with no ledger trace (see close_check).
    from crm.models import Customer
    customers_json = json.dumps([
        {'id': c.id, 'name': (f"{c.first_name} {c.last_name}").strip(), 'phone': c.phone or ''}
        for c in Customer.objects.all().order_by('first_name', 'last_name')
    ])

    from sales.views import _recipe_product_ids
    return {
        'categories': categories,
        'order_json': order_json,
        'modifier_map_json': json.dumps(modifier_map),
        'variant_map_json': json.dumps(variant_map),
        'product_specs_json': json.dumps(product_specs),
        'customers_json': customers_json,
        # Same purpose as sales/views.py pos_view's identical context var — lets the
        # waiter cart skip the recipe-stock check round trip for products that have no
        # recipe at all (most of the menu).
        'recipe_product_ids_json': json.dumps(list(_recipe_product_ids())),
    }


def _add_items_to_order(request, order, items, branch):
    """Append cart lines to an already-existing order (table-bound or not) — the
    shared core of waiter_open_or_append / waiter_add_items_no_table.
    """
    from products.inventory_services import issue_stock

    new_items = []
    for it in items:
        product = Product.objects.filter(id=it.get('product_id'), is_active=True).first()
        if not product:
            continue
        qty = Decimal(str(it.get('quantity', 1)))
        modifiers = it.get('modifiers') or []

        # A size (ProductVariant, color='') carries its OWN full price — same "اختر
        # المقاس before it's added" mechanism as POS, just via the waiter cart instead.
        variant = None
        variant_id = it.get('variant_id')
        if variant_id:
            variant = product.variants.filter(id=variant_id, color='').first()

        price = variant.price if variant else product.price_retail
        for m in modifiers:
            try:
                price += Decimal(str(m.get('price_delta', 0)))
            except (TypeError, ValueError):
                pass

        # Menu-category items (cafe drinks/food, prepared on demand) never carry a real
        # stock count — mirrors sales.services.issue_cart_items's exact same exemption so
        # a waiter-rung sale doesn't print a false "exceeded available stock" warning.
        # A product flagged track_stock_no_recipe (bought ready-made, not prepared from
        # a recipe) is excluded from this exemption — it needs the real stock check.
        if product.category_id and product.category.is_menu_category and not product.track_stock_no_recipe:
            shortfall = Decimal('0')
        else:
            from products.inventory_services import available_quantity
            available = available_quantity(product, branch)
            shortfall = max(Decimal('0'), qty - available)

        # A waiter-added item previously only deducted its recipe's ingredients (below)
        # and never issued stock for the sold product itself — meaning it never created
        # a StockTransaction row at all, silently undercounting every stock/revenue report
        # built from StockTransaction (dashboard revenue, sold-items report, stock levels)
        # for every table/takeaway order ever rung up through the waiter screen.
        item_cost_price = issue_stock(
            product, branch, qty,
            user=request.user, reference=str(order.id),
            note=f"طلب ويتر {'(مقاس: ' + variant.label + ') ' if variant else ''}#{order.id}",
            transaction_type='OUT',
            unit_price=price,
            allow_negative=True,
        )

        new_item = OrderItem.objects.create(
            order=order, product=product, variant=variant, quantity=qty, price=price,
            cost_price=item_cost_price, shortfall_qty=shortfall,
            modifiers=modifiers, note=(it.get('note') or '').strip(),
        )
        new_items.append(new_item)
        deduct_item_recipe(new_item, request.user)     # ingredients go at the moment of sale


    _recompute_order_totals(order)
    update_fields = ['subtotal_amount', 'service_charge', 'vat_amount', 'total_amount']
    # New items just went in — the ticket needs (re-)preparing even if the cashier had
    # already marked it ready/delivered for the items sent earlier. Skipped when the
    # incoming-orders screen is switched off in ثوابت النظام: Order.save() deliberately
    # creates every new order already PREP_DELIVERED while that's the case (so it never
    # enters that screen's unbounded backlog at all) — pushing it back to PREP_PENDING
    # here the moment the very first items are added would silently undo that on every
    # single order, and it would sit "pending" forever since nobody uses the screen that
    # would ever advance it again.
    from settings.policies import get_policy
    if (new_items and order.kitchen_status in (Order.PREP_READY, Order.PREP_DELIVERED)
            and get_policy('kitchen.enable_incoming_orders_screen')):
        order.kitchen_status = Order.PREP_PENDING
        update_fields.append('kitchen_status')
    # Whoever is actually adding items owns the "waiter" credit for this order — it was
    # otherwise locked in forever to whichever waiter first touched the table (even just
    # to attach a customer via waiter_ensure_order, before any food was ever added), so
    # e.g. hana taking over a table rawan had only opened/assigned a customer to still
    # showed the whole order as rawan's on مبيعات كل ويتر. Last waiter to add items wins.
    if new_items and order.waiter_id != request.user.id:
        order.waiter = request.user
        update_fields.append('waiter')
    order.save(update_fields=update_fields)
    if new_items:
        # an ended visit's bill: the member's cafe discount covers these items too
        from workspace.services import refresh_member_cafe_discount
        refresh_member_cafe_discount(order)

    push_event('kds', branch.id, {
        'event': 'order_updated', 'order_id': order.id,
        'table': order.table.number if order.table_id else None,
    })
    push_event('cashier', branch.id, {
        'event': 'order_updated', 'order_id': order.id,
    })
    if order.table_id:
        push_event('waiter', branch.id, {
            'event': 'table_status', 'table_id': order.table_id, 'status': order.table.status,
        })

    # Whether a ticket actually reached a printer decides if the browser still needs to
    # show the ticket preview — see _print_kitchen_tickets.
    printed_directly = _print_kitchen_tickets(request, order, new_items)
    return new_items, printed_directly






def _shift_required_error():
    """Same rule the cashier POS already enforces (شفتات ← "إلزام فتح وردية قبل
    البيع"): a NEW order must not be created with no shift open, so its sales land in
    someone's shift and count on the right shift report. Returns a JsonResponse to send
    back when blocked, or None when it's fine to proceed.

    Only gates creating a brand-new order — adding items to a table's ALREADY-open tab
    is never blocked by this, since that order started validly and the shift may simply
    have been closed and not yet reopened since.
    """
    from settings.policies import get_policy
    if get_policy('shifts.require_open_shift_before_sales') and get_active_shift() is None:
        return JsonResponse({'status': 'error',
                             'message': 'لا يمكن إنشاء طلب جديد بدون فتح وردية أولاً. يرجى فتح وردية من لوحة التحكم أو الخزنة.'},
                            status=400)
    return None


def _get_or_create_table_order(table, request, branch, shift):
    """The table's open tab, creating an empty one if none exists yet. Shared by
    waiter_open_or_append (which then adds items on top) and waiter_ensure_order (called
    when a waiter wants to attach a customer to a still-empty table, before any item has
    been ordered — see waiter_order.html's "إضافة عميل" button)."""
    order = table.open_order
    created = False
    if order is None:
        from sales.services import current_vat_snapshot
        _vat_rate_snap, _vat_included_snap = current_vat_snapshot()
        order = Order.objects.create(
            user=request.user,
            shift=shift,
            warehouse=branch,
            order_type=Order.ORDER_TYPE_DINE_IN,
            table=table,
            table_seats_snapshot=table.seats,
            waiter=request.user,
            is_open=True,
            is_completed=False,
            vat_rate_snapshot=_vat_rate_snap,
            vat_included_snapshot=_vat_included_snap,
        )
        table.status = Table.STATUS_BUSY
        table.save(update_fields=['status'])
        created = True
    return order, created










@login_required
@require_permission('waiter', 'create')
@require_POST
def waiter_add_items_no_table(request, order_id):
    """Append cart lines to an existing table-less order — same mechanics as
    waiter_open_or_append, minus the table lookup/creation."""
    order = get_object_or_404(Order, pk=order_id, table__isnull=True)
    try:
        data = json.loads(request.body)
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)

    items = data.get('items') or []
    if not items:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد أصناف لإضافتها'}, status=400)

    branch = order.warehouse
    if not branch:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)

    # Recipe stock is checked at add-to-cart time instead — see waiter_open_or_append.

    with db_transaction.atomic():
        new_items, printed_directly = _add_items_to_order(request, order, items, branch)

    return JsonResponse({'status': 'ok', 'order_id': order.id, 'created': False,
                         'total_amount': float(order.total_amount),
                         'printed_directly': printed_directly,
                         'new_item_ids': [i.id for i in new_items]})






def _print_kitchen_tickets(request, order, items):
    """Print a kitchen ticket for newly-sent items, straight to the kitchen printer.

    Routing, most specific first:
      1. The item's category → KitchenStation.printer_target, when set. Lets a branch
         with separate stations (grill / drinks / desserts) send each station's items to
         its own printer, one ticket per station.
      2. Otherwise everything goes on ONE ticket to the printer configured in
         إعدادات النظام → طابعة المطبخ.

    Printing is server-side and asynchronous (restaurant/direct_print.py) — it does not
    go through a browser, so it needs nobody to click anything and can target a printer
    other than the one the invoice uses. Entirely best-effort: the order is already saved
    by the time this runs, and a jammed or offline printer must never break the flow.

    Returns True when at least one ticket was actually handed to a printer. The caller
    passes that back to the browser so it can skip opening the ticket preview: with direct
    printing working, showing the page too means the ticket is both printed AND put on
    screen for someone to print a second time. When this returns False — no printer
    configured, or a machine without the Windows printing libraries, e.g. a waiter's
    tablet — the preview is still the only way the ticket gets printed at all, so it must
    keep appearing.
    """
    from collections import defaultdict

    from settings.models import SystemSetting
    from settings.policies import get_policy

    from .direct_print import is_available, print_kitchen_ticket_async

    # ثوابت النظام → شاشة المطبخ → "طباعة تذكرة المطبخ عند إرسال الطلب".
    # Off means no ticket exists for this order at all — nothing printed here, and the
    # browser is told not to show the preview either.
    if not get_policy('kitchen.print_ticket_on_order'):
        return False

    # ثوابت النظام → شاشة المطبخ → "طباعة تذكرة المطبخ تلقائياً".
    # Printing straight to the kitchen printer IS the automatic behaviour, so it must not
    # happen while the shop has asked for tickets to wait for a press of طباعة. With this
    # off the ticket still gets made — it just goes to the preview instead.
    if not get_policy('kitchen.auto_print_ticket'):
        return False

    if not is_available():
        return False

    dispatched = False
    try:
        by_station = defaultdict(list)
        for item in items:
            station = item.product.category.station if (item.product and item.product.category) else None
            by_station[station].append(item)

        settings_obj = SystemSetting.objects.first()
        default_printer = (getattr(settings_obj, 'kitchen_printer_name', '') or '').strip()

        # Items whose station has no printer of its own are merged onto one ticket for
        # the default kitchen printer, rather than silently not printing at all (which is
        # what happened before — station-less items were skipped entirely).
        fallback_items = []
        for station, station_items in by_station.items():
            if station and station.printer_target:
                print_kitchen_ticket_async(
                    order, station_items, station_name=station.name,
                    printer_override=station.printer_target)
                dispatched = True
            else:
                fallback_items.extend(station_items)

        if fallback_items and default_printer:
            print_kitchen_ticket_async(order, fallback_items)
            dispatched = True
        elif fallback_items:
            # Items with nowhere to go: no station printer and no default kitchen printer
            # set. Nothing was printed for them, so the browser preview must still open —
            # otherwise those items reach the kitchen on no ticket at all.
            dispatched = False
    except Exception:
        logger.warning('kitchen ticket printing failed', exc_info=True)
        return False

    return dispatched


@login_required
@require_permission('waiter', 'void')
@require_POST
def void_order_item(request, item_id):
    """Cancel one line of an open/active check (void item) — or, for a line with
    quantity > 1, just PART of it ("cancel 2 of the 3")."""
    from decimal import Decimal, InvalidOperation

    item = get_object_or_404(OrderItem, pk=item_id)
    order = item.order
    if order.is_void:
        return JsonResponse({'status': 'error', 'message': 'الفاتورة ملغاة بالفعل'}, status=400)
    # Workspace time / plan lines are written by the system, not ordered from the menu.
    if hasattr(item, 'workspace_line'):
        return JsonResponse({'status': 'error', 'message': 'هذا بند وقت الجلسة — لتعديله أعد فتح الجلسة من شاشتها.'}, status=400)
    ws = _open_workspace_session(order)
    if ws is not None and (not ws.is_running or (item.product and (item.product.sku or '').startswith('WS-'))):
        return JsonResponse({'status': 'error', 'message': 'احذف الصنف من نافذة حساب الزائر في شاشة الاستقبال.'}, status=400)
    # is_open=False means this is a FINALIZED POS sale (sales.views.submit_order_ajax
    # never opens a tab — a walk-in checkout is done the moment it's rung up, whether
    # paid in full or on آجل credit), not a waiter's still-being-built table tab. Either
    # way it already has a real invoice number and its own recorded Transaction/customer
    # debt, and it usually never even reaches kitchen_status READY/DELIVERED (a walk-in
    # sale isn't routed through the kitchen workflow the same way a waiter's tab is), so
    # the check right below this one would never have caught it: voiding one of its
    # lines silently wrote off real revenue (or misstated a customer's debt) with no
    # trace. Checked first so it can't be bypassed by a shop that has the incoming-
    # orders screen switched off.
    if not order.is_open:
        return JsonResponse({
            'status': 'error',
            'message': 'هذا الطلب مُقفل بالفعل (فاتورة منتهية) — لا يمكن إلغاء صنف منه.',
        }, status=400)
    # Same rule as void_order (whole check) — once the kitchen has actually finished
    # cooking it, an individual line can't be cancelled away either. Only trusted while
    # the incoming-orders screen is ON: when it's OFF, Order.save() marks every order
    # PREP_DELIVERED at creation purely so it never enters that screen's backlog — that
    # is bookkeeping, not a real "this food was actually cooked" signal, and treating it
    # as one here would permanently refuse to cancel ANY item for a shop that has simply
    # switched the screen off.
    from settings.policies import get_policy
    if (order.kitchen_status in (Order.PREP_READY, Order.PREP_DELIVERED)
            and get_policy('kitchen.enable_incoming_orders_screen')):
        return JsonResponse({
            'status': 'error',
            'message': 'لا يمكن إلغاء صنف بعد أن جهّز المطبخ الطلب بالكامل.',
        }, status=400)

    reason = ''
    requested_qty = None
    if request.body:
        try:
            payload = json.loads(request.body)
            reason = payload.get('reason', '')
            requested_qty = payload.get('quantity')
        except (ValueError, json.JSONDecodeError):
            pass

    qty = None
    if requested_qty is not None:
        try:
            qty = Decimal(str(requested_qty))
        except InvalidOperation:
            return JsonResponse({'status': 'error', 'message': 'كمية غير صالحة'}, status=400)
        if qty <= 0:
            return JsonResponse({'status': 'error', 'message': 'كمية غير صالحة'}, status=400)

    table_freed = False
    with db_transaction.atomic():
        from sales.services import cancel_line
        cancel_line(item, qty, request.user, reason)

        _recompute_order_totals(order)
        update_fields = ['subtotal_amount', 'service_charge', 'vat_amount', 'total_amount']

        # Cancelling the last remaining item leaves this tab genuinely empty — same as a
        # table nobody ever ordered on, so it should go back to free rather than sitting
        # busy over nothing. Only when the table has no OTHER still-open order (normally
        # true — a table only ever has one open tab at a time via table.open_order — but
        # checked explicitly rather than assumed); if one exists, that order keeps the
        # table occupied and this order alone doesn't get to free it.
        # (A visit's invoice stays open: the time still has to go on it.)
        if order.is_open and ws is None and not order.items.filter(is_void=False).exists():
            other_open = Order.objects.filter(
                table_id=order.table_id, is_open=True
            ).exclude(id=order.id).exists() if order.table_id else False
            if not other_open:
                order.is_open = False
                update_fields.append('is_open')
                if order.table_id:
                    Table.objects.filter(pk=order.table_id).update(status=Table.STATUS_FREE)
                    table_freed = True

        order.save(update_fields=update_fields)

    if order.warehouse_id:
        push_event('kds', order.warehouse_id, {
            'event': 'item_voided', 'order_id': order.id, 'item_id': item.id,
        })
        if table_freed:
            push_event('waiter', order.warehouse_id, {
                'event': 'table_status', 'table_id': order.table_id, 'status': Table.STATUS_FREE,
            })

    return JsonResponse({'status': 'ok', 'total_amount': float(order.total_amount), 'table_freed': table_freed})


@login_required
@require_permission('waiter', 'void')
@require_POST
def void_order(request, order_id):
    """Void the whole check (existing Order.STATUS_VOID lifecycle) and free its table."""
    order = get_object_or_404(Order, pk=order_id)
    if _open_workspace_session(order) is not None:
        return JsonResponse({'status': 'error', 'message': 'هذه فاتورة جلسة — ألغِ الجلسة من شاشة الجلسة.'}, status=400)
    # Same reasoning as void_order_item: is_open=False means this is a FINALIZED POS sale
    # (paid in full or on آجل credit — either way already invoiced and recorded), not a
    # waiter's still-open tab. Checked first, and unconditionally (unlike the
    # kitchen_status check below), since a walk-in sale usually never even reaches
    # kitchen_status READY/DELIVERED and so would otherwise slip straight past it.
    if not order.is_open:
        return JsonResponse({
            'status': 'error',
            'message': 'هذا الطلب مُقفل بالفعل (فاتورة منتهية) — لا يمكن إلغاؤه من هنا.',
        }, status=400)
    # Once the kitchen has actually finished making it (جاهز/تم التسليم), the food is
    # real — cancelling the whole check at that point would silently write off cooked
    # food/ingredients with no trace. A still-preparing (or not-yet-sent) check is fine
    # to cancel outright; anything already voided line-by-line down to nothing never
    # reaches here since void_order_item auto-closes it instead (see table_freed above).
    #
    # Only trusted while the incoming-orders screen is ON — see the matching comment in
    # void_order_item for why PREP_DELIVERED alone isn't proof anything was ever cooked.
    from settings.policies import get_policy
    if (order.kitchen_status in (Order.PREP_READY, Order.PREP_DELIVERED)
            and get_policy('kitchen.enable_incoming_orders_screen')):
        return JsonResponse({
            'status': 'error',
            'message': 'لا يمكن إلغاء الشيك بعد أن جهّزه المطبخ بالكامل — أَلغِ الأصناف المطلوبة يدوياً إن لزم.',
        }, status=400)
    reason = ''
    if request.body:
        try:
            reason = json.loads(request.body).get('reason', '')
        except (ValueError, json.JSONDecodeError):
            pass

    with db_transaction.atomic():
        order.status = Order.STATUS_VOID
        order.voided_by = request.user
        order.void_reason = reason
        order.voided_at = timezone_now()
        order.is_open = False
        order.save(update_fields=['status', 'voided_by', 'void_reason', 'voided_at', 'is_open'])
        for line in order.items.filter(is_void=False).select_related('product', 'variant'):
            restore_item_stock(line, line.quantity, request.user, reason)

        if order.table_id:
            Table.objects.filter(pk=order.table_id).update(status=Table.STATUS_FREE)

    if order.warehouse_id:
        push_event('kds', order.warehouse_id, {'event': 'order_voided', 'order_id': order.id})
        push_event('waiter', order.warehouse_id, {
            'event': 'table_status', 'table_id': order.table_id, 'status': Table.STATUS_FREE,
        })

    return JsonResponse({'status': 'ok'})


def timezone_now():
    from django.utils import timezone
    return timezone.now()




# ─────────────────────────────────────────────
#  CASHIER DASHBOARD — incoming orders queue (order-level workflow)
# ─────────────────────────────────────────────





# ─────────────────────────────────────────────
#  KDS — kitchen display
# ─────────────────────────────────────────────





def _deduct_recipe_for_item(item, user):
    """Kept for older callers — see sales.services.deduct_item_recipe."""
    deduct_item_recipe(item, user)










# ─────────────────────────────────────────────
#  CASH CUSTODY (وديعة) — settle to cashier drawer
# ─────────────────────────────────────────────



# ─────────────────────────────────────────────
#  Check close type (Cash / Visa / CL)
# ─────────────────────────────────────────────

def _refuse_credit(request, order, customer, debt):
    """The cashier's rules for selling on account, for a bill closed at reception: not to a
    blacklisted customer, and not past the credit limit unless a manager agrees (their name
    and password come with the request). None when it may go on the customer's account."""
    from accounts import approvals
    from accounts.permissions import has_permission
    from crm.models import Customer
    from settings.policies import get_policy
    customer = Customer.objects.select_for_update().get(pk=customer.pk)
    if customer.is_blacklisted:
        return JsonResponse({'status': 'error', 'message':
                             'هذا العميل في القائمة السوداء — غير مسموح بتسجيل الباقي عليه. يجب دفع الحساب كاملاً.'}, status=400)
    limit = customer.credit_limit or 0
    if limit <= 0 or not get_policy('customers.enforce_credit_limit'):
        return None
    owed = customer.get_balance()
    if order.customer_id == customer.pk and not order.is_void and order.items.exists():
        owed -= order.total_amount - (order.received_amount or 0)     # this very bill is already counted
    if owed + debt <= limit:
        return None
    user = request.user
    if user.is_superuser or has_permission(user, 'financial', 'manage'):
        return None
    name, password = request.POST.get('approver_username'), request.POST.get('approver_password')
    approver = approvals.authorize_inline(name, password, user)
    if approver is None:
        message = 'تجاوز حد الدين للعميل: الحد %.2f ج، وعليه الآن %.2f ج، والمطلوب تسجيله %.2f ج.' % (limit, max(owed, 0), debt)
        if name or password:
            message = 'اسم المدير أو كلمة المرور غير صحيحة، أو ليست له صلاحية الموافقة.'
        return JsonResponse({'status': 'error', 'needs_manager': True, 'message': message}, status=400)
    approvals.record_approvals(user, approver, [{
        'kind': approvals.OVER_CREDIT_LIMIT,
        'message': 'تجاوز حد الدين: %s %s — فاتورة #%s' % (customer.first_name, customer.last_name or '', order.pk),
        'detail': {'customer_id': customer.pk, 'order_id': order.pk, 'debt': float(debt), 'owed': float(owed)},
    }])
    return None


@login_required
@require_permission('waiter', 'edit')
@require_POST
def close_check(request, order_id):
    """Close an open tab as cash / visa / CL (آجل), optionally partial.

    A dine-in table order never had a customer attached before — so an آجل close (or a
    partial cash/visa/wallet/instapay payment) had nowhere to record the unpaid الباقي:
    it just sat in order.credit_paid with no link to anyone's account, invisible on any
    customer statement. Now: any close with received < total requires customer_id, so
    the shortfall shows up on that customer's بdiscoun (order.customer + total_amount vs
    received_amount is exactly what crm.statements.build_customer_statement already
    reads for every other order type).
    """
    from decimal import Decimal, InvalidOperation
    order = get_object_or_404(Order, pk=order_id)
    close_type = request.POST.get('close_type')
    if close_type not in dict(Order.CLOSE_TYPE_CHOICES):
        return JsonResponse({'status': 'error', 'message': 'طريقة قفل غير صالحة'}, status=400)

    # Guard against double-closing: record_sale_transaction() below creates a brand new
    # Transaction (and re-posts the journal) every time it's called, so calling this twice
    # on the same order would double the cash-drawer balance and double-book revenue.
    # close_type alone doesn't catch every already-settled order — a table paid in full
    # at POS (sales.views.submit_order_ajax) is created with is_open=False but usually
    # close_type='' (only ever set there for an آجل sale), so it's checked too.
    if order.close_type or not order.is_open:
        return JsonResponse({'status': 'error', 'message': 'الشيك مُقفل بالفعل'}, status=400)
    ws = _open_workspace_session(order)
    if ws is not None and ws.is_running:
        return JsonResponse({'status': 'error', 'message': 'الجلسة ما زالت جارية — أنهِ الجلسة أولاً ليُضاف وقتها إلى الفاتورة.'}, status=400)

    total = order.total_amount
    if close_type == Order.CLOSE_TYPE_CL:
        received = Decimal('0.00')
    else:
        raw_received = request.POST.get('received_amount')
        try:
            received = Decimal(str(raw_received)) if raw_received not in (None, '') else total
        except InvalidOperation:
            return JsonResponse({'status': 'error', 'message': 'المبلغ المستلم غير صالح'}, status=400)
        received = max(Decimal('0.00'), min(received, total))

    remaining = total - received
    customer_id = request.POST.get('customer_id') or None
    if remaining > Decimal('0.01'):
        if not customer_id:
            return JsonResponse({'status': 'error', 'message': 'يجب اختيار عميل لتسجيل الباقي كمديونية عليه'}, status=400)
        from crm.models import Customer
        customer = Customer.objects.filter(pk=customer_id).first()
        if not customer:
            return JsonResponse({'status': 'error', 'message': 'العميل غير موجود'}, status=400)
    else:
        customer = None

    with db_transaction.atomic():
        if customer:
            refused = _refuse_credit(request, order, customer, remaining)
            if refused is not None:
                return refused
        order.close_type = close_type
        order.is_open = False
        order.is_completed = True
        if customer:
            order.customer = customer
        if close_type == Order.CLOSE_TYPE_CASH:
            order.cash_paid = received
        elif close_type == Order.CLOSE_TYPE_VISA:
            order.visa_paid = received
        elif close_type == Order.CLOSE_TYPE_WALLET:
            order.wallet_paid = received
        elif close_type == Order.CLOSE_TYPE_INSTAPAY:
            order.instapay_paid = received
        elif close_type == Order.CLOSE_TYPE_CL:
            # آجل: not collected as cash — tracked as credit, excluded from cash reconciliation.
            order.credit_paid = total
        order.received_amount = received
        update_fields = ['close_type', 'is_open', 'is_completed', 'cash_paid',
                          'visa_paid', 'wallet_paid', 'instapay_paid', 'received_amount',
                          'credit_paid', 'customer']
        # Closing/paying a check never used to touch kitchen_status at all — it stayed
        # stuck at whatever the kitchen last set it to (or 'pending' if the kitchen never
        # touched it), forever, on cashier_dashboard's "الطلبات الواردة" queue (that view
        # only ever excludes PREP_DELIVERED). A customer paying and leaving IS the order
        # being fully done regardless of whether anyone remembered to click "تم التسليم"
        # separately, so mirror mark_order_delivered's effect here too.
        if order.kitchen_status != Order.PREP_DELIVERED:
            from django.utils import timezone as _tz
            order.kitchen_status = Order.PREP_DELIVERED
            order.delivered_at = _tz.now()
            update_fields += ['kitchen_status', 'delivered_at']
        order.save(update_fields=update_fields)
        if order.table_id:
            Table.objects.filter(pk=order.table_id).update(status=Table.STATUS_FREE)

        # Post the sale to the cash drawer / bank account and the general journal —
        # without this, a waiter-closed check never touches Account.balance or the
        # JournalEntry/trial-balance/income-statement/VAT reports at all (the shift's
        # own expected-balance math happens to read Order.cash_paid directly so it isn't
        # affected, but every other financial report that reads Account/Journal would
        # silently miss every dine-in sale).
        from sales.utils import record_sale_transaction
        record_sale_transaction(order, request.user)

    if order.warehouse_id:
        push_event('waiter', order.warehouse_id, {
            'event': 'table_status', 'table_id': order.table_id, 'status': Table.STATUS_FREE,
        })
        push_event('cashier', order.warehouse_id, {
            'event': 'order_status', 'order_id': order.id, 'status': Order.PREP_DELIVERED,
        })

    # Closing a check prints the customer's receipt, exactly like the cashier's
    # "دفع وطباعة". Printed here, server-side, for the same reason: the desktop app runs
    # the page in WebView2, which ignores window.print(), so the browser route put
    # nothing on paper. The waiter screen falls back to its own preview when this is
    # False (no printer configured, or a phone that cannot print directly).
    from sales.views import _auto_print_invoice
    return JsonResponse({'status': 'ok',
                         'invoice_printed_directly': _auto_print_invoice(order)})






@login_required
@require_permission('waiter', 'edit')
@require_POST
def split_order_pay(request, order_id):
    """تقسيم الفاتورة — pay for a subset of an order's items now (e.g. تشاي only),
    leaving the rest open on the original check for later. Same permission gate as
    close_check (waiter:edit) — available to both the waiter and cashier screens, since
    both render this same order screen for a dine-in/takeaway ticket.

    Payload: {"item_quantities": {"1": "2", "2": "6", ...}, "payments": {"cash": "10.00", ...}}
    — each value is how much of that line to split off; omit an item entirely to
    leave all of it on the original check. `item_ids: [1,2,...]` (no quantities) is
    still accepted for old clients/cached pages — each listed id splits off in full,
    same as before partial-quantity splitting existed.
    """
    from decimal import Decimal, InvalidOperation
    from sales.services import split_order_and_pay

    order = get_object_or_404(Order, pk=order_id)
    try:
        data = json.loads(request.body or b'{}')
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)

    raw_quantities = data.get('item_quantities')
    item_quantities = {}
    try:
        if raw_quantities is not None:
            for item_id, qty in raw_quantities.items():
                item_quantities[int(item_id)] = Decimal(str(qty))
        else:
            # Legacy shape: a bare list of ids, each meaning "split off the whole line".
            for item_id in (data.get('item_ids') or []):
                item_quantities[int(item_id)] = None
    except (TypeError, ValueError, InvalidOperation):
        return JsonResponse({'status': 'error', 'message': 'أصناف غير صالحة'}, status=400)

    raw_payments = data.get('payments') or {}
    payments = {}
    for method in ('cash', 'wallet', 'instapay', 'visa'):
        try:
            payments[method] = Decimal(str(raw_payments.get(method) or 0))
        except InvalidOperation:
            return JsonResponse({'status': 'error', 'message': 'مبلغ غير صالح'}, status=400)

    try:
        with db_transaction.atomic():
            new_order = split_order_and_pay(order, item_quantities, payments, request.user)
    except ValueError as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=400)

    return JsonResponse({
        'status': 'ok',
        'split_order_id': new_order.id,
        'split_invoice_number': new_order.display_number,
        'remaining_total': float(order.total_amount),
        'remaining_items_count': order.items.filter(is_void=False).count(),
        'order_still_open': order.is_open,
    })


# ─────────────────────────────────────────────
#  Reports: sales per waiter / per product
# ─────────────────────────────────────────────



@login_required
@require_permission('financial', 'view')
def product_sales_report(request):
    """Per-product sales for a period (today/yesterday/week/month/all/custom) — quantity
    sold, revenue, and a best-sellers ranking, as distinct from category_sales_report's
    rollup by category. Same period-filter convention as that page (see its docstring).
    """
    from datetime import timedelta
    from django.utils import timezone

    branch, _ = _active_branch(request)
    from financial.models import get_business_date
    today = get_business_date()
    period = request.GET.get('period', 'today')
    date_from = date_to = None

    if period == 'today':
        date_from = date_to = today
    elif period == 'yesterday':
        date_from = date_to = today - timedelta(days=1)
    elif period == 'week':
        date_from, date_to = today - timedelta(days=7), today
    elif period == 'month':
        date_from, date_to = today - timedelta(days=30), today
    elif period == 'custom':
        raw_from = request.GET.get('date_from')
        raw_to = request.GET.get('date_to')
        try:
            date_from = timezone.datetime.strptime(raw_from, '%Y-%m-%d').date() if raw_from else None
            date_to = timezone.datetime.strptime(raw_to, '%Y-%m-%d').date() if raw_to else None
        except ValueError:
            date_from = date_to = None
        if date_from is None and date_to is None:
            period = 'today'
            date_from = date_to = today
    else:
        period = 'all'
        date_from = date_to = None

    from financial.models import DailyShift, get_business_date
    shift_id = request.GET.get('shift')
    today_shifts = DailyShift.objects.filter(
        start_time__date=today
    ).select_related('employee').order_by('start_time')

    items = (OrderItem.objects
             .filter(is_void=False)
             .exclude(order__status='void')
             .select_related('product', 'product__category', 'variant__size'))
    # Time and plan lines on reception invoices are not cafe items: leave them out of
    # this cafe page (they stay in the profitability and analytics reports).
    # Only the system's own lines (sku WS-…): an item staff add to the «خدمات مساحة العمل»
    # section themselves (printing, a locker…) is sold like any item and counts here.
    items = items.exclude(product__sku__startswith='WS-')
    if branch:
        items = items.filter(order__warehouse=branch)
    if date_from:
        items = items.filter(order__created_at__date__gte=date_from)
    if date_to:
        items = items.filter(order__created_at__date__lte=date_to)
    if shift_id:
        items = items.filter(order__shift_id=shift_id)

    # Group by (product, variant/size) — size is a primary dimension in reporting.
    # Added up in the database: a year of lines is far too many to load one by one.
    from sales.models import line_revenue_expr
    from products.models import Product as _Product, ProductVariant as _Variant
    grouped = list(items.filter(product__isnull=False).values('product_id', 'variant_id')
                   .annotate(q=Sum('quantity'), r=Sum(line_revenue_expr())).order_by())
    products = _Product.objects.select_related('category').in_bulk({g['product_id'] for g in grouped})
    variants = _Variant.objects.select_related('size').in_bulk({g['variant_id'] for g in grouped if g['variant_id']})
    rows_by_key = {}
    for g in grouped:
        v = variants.get(g['variant_id']) if g['variant_id'] else None
        rows_by_key[(g['product_id'], g['variant_id'])] = {
            'product': products[g['product_id']],
            'size_label': v.label if v else '',
            'quantity': Decimal(str(g['q'] or 0)),
            'revenue': Decimal(str(g['r'] or 0)).quantize(Decimal('0.01')),
        }

    # Grouped by category for the page, not just one flat best-sellers list — each
    # category's own rows are still ranked by revenue internally, categories
    # themselves ordered by their own total revenue (busiest section first).
    cats_by_id = {}
    for row in rows_by_key.values():
        cat = row['product'].category
        key = cat.id if cat else 0
        bucket = cats_by_id.setdefault(key, {
            'category': cat, 'name': cat.name if cat else 'بدون قسم',
            'rows': [], 'total_revenue': Decimal('0'),
        })
        bucket['rows'].append(row)
        bucket['total_revenue'] += row['revenue']

    categories = sorted(cats_by_id.values(), key=lambda c: c['total_revenue'], reverse=True)
    for cat in categories:
        cat['rows'].sort(key=lambda r: r['revenue'], reverse=True)

    return render(request, 'restaurant/product_sales_report.html', {
        'branch': branch, 'categories': categories, 'period': period,
        'date_from': date_from, 'date_to': date_to,
        'today_shifts': today_shifts, 'selected_shift': int(shift_id) if shift_id else None,
    })


@login_required
@require_permission('financial', 'view')
def category_sales_report(request):
    """Sales rolled up by category (via each item's Category FK). Each category's
    reserved code range (e.g. عصائر = 1-1000) is shown alongside for reference — items
    are expected to be coded within their category's range, but grouping here still
    uses the FK, since that's what OrderItem actually links.

    Period filter — same today/week/month/all convention as product_sales_report, plus
    'yesterday' (a single day, not just "everything from N days ago") and an explicit
    'custom' range via ?date_from=&date_to= for anything those presets don't cover.
    """
    from datetime import timedelta
    from django.utils import timezone

    branch, _ = _active_branch(request)
    from financial.models import get_business_date
    today = get_business_date()
    period = request.GET.get('period', 'today')
    date_from = date_to = None

    if period == 'today':
        date_from = date_to = today
    elif period == 'yesterday':
        date_from = date_to = today - timedelta(days=1)
    elif period == 'week':
        date_from, date_to = today - timedelta(days=7), today
    elif period == 'month':
        date_from, date_to = today - timedelta(days=30), today
    elif period == 'custom':
        raw_from = request.GET.get('date_from')
        raw_to = request.GET.get('date_to')
        try:
            date_from = timezone.datetime.strptime(raw_from, '%Y-%m-%d').date() if raw_from else None
            date_to = timezone.datetime.strptime(raw_to, '%Y-%m-%d').date() if raw_to else None
        except ValueError:
            date_from = date_to = None
        # A custom range with neither bound actually filled in isn't really "custom" —
        # falls back to today so the page still shows something instead of "كل الفترة"
        # by silent accident.
        if date_from is None and date_to is None:
            period = 'today'
            date_from = date_to = today
    else:
        period = 'all'
        date_from = date_to = None

    items = (OrderItem.objects
             .filter(is_void=False)
             .exclude(order__status='void')
             .select_related('product', 'product__category'))
    if branch:
        items = items.filter(order__warehouse=branch)
    if date_from:
        items = items.filter(order__created_at__date__gte=date_from)
    if date_to:
        items = items.filter(order__created_at__date__lte=date_to)

    categories = Category.objects.filter(is_active=True).order_by('name')
    # One grouped query for every category instead of loading each sold line.
    from sales.models import line_revenue_expr
    per_cat = {g['product__category_id']: g for g in
               items.values('product__category_id').annotate(q=Sum('quantity'), r=Sum(line_revenue_expr())).order_by()}
    rows = []
    for cat in categories:
        g = per_cat.get(cat.id) or {}
        revenue = Decimal(str(g.get('r') or 0)).quantize(Decimal('0.01'))
        qty = Decimal(str(g.get('q') or 0))
        rows.append({
            'category': cat, 'quantity': qty, 'revenue': revenue,
            'code_range': (f"{cat.code_range_start}-{cat.code_range_end}"
                          if cat.code_range_start and cat.code_range_end else '—'),
        })
    rows.sort(key=lambda r: r['revenue'], reverse=True)

    return render(request, 'restaurant/category_sales_report.html', {
        'branch': branch, 'rows': rows, 'period': period,
        'date_from': date_from, 'date_to': date_to,
    })


# ─────────────────────────────────────────────
#  RECIPE (BOM) — optional per product. Most cafe items sell with no recipe at all
#  (no ingredient stock deduction); this screen only matters for the few items an
#  owner *does* want to auto-deduct raw ingredients for.
# ─────────────────────────────────────────────

@login_required
@require_permission('products', 'view')
def menu_recipe_list(request):
    """"الوصفة" tab under إدارة المنيو: every menu-category item in one list — with its
    sizes and their prices right there — instead of having to open each product's own
    detail page one by one just to reach its recipe."""
    # Raw materials (خامات) are ingredients, not sellable menu items — they never belong
    # in this list even if someone left them in a menu-flagged category by mistake (they
    # get picked as ingredients *inside* a recipe, not as the product a recipe is for).
    products = (Product.objects.filter(is_active=True, is_raw_material=False, category__is_menu_category=True)
                .select_related('category')
                .prefetch_related('variants__size')
                .order_by('category__name', 'name'))

    rows = []
    for p in products:
        sizes = [{'id': v.id, 'size_id': v.size_id, 'name': v.size.name if v.size_id else 'عام',
                  'price': float(v.price)} for v in p.variants.filter(color='', is_active=True)]
        recipe_size_ids = set(Recipe.objects.filter(product=p, is_active=True).values_list('size_id', flat=True))
        rows.append({
            'product': p,
            'sizes': sizes,
            'has_base_recipe': None in recipe_size_ids,
            'sized_recipe_count': len([s for s in recipe_size_ids if s is not None]),
        })

    return render(request, 'restaurant/menu_recipe_list.html', {'rows': rows})


@login_required
@require_permission('products', 'edit')
def recipe_edit(request, product_id):
    product = get_object_or_404(Product, pk=product_id)

    # Sizes this menu item is actually sold in (its ProductVariants) — each can carry its
    # own recipe. size_id=None ("عام"/base) is always available as a fallback tab, used
    # as-is for items with no sizes and as the default for any size left uncovered.
    sizes = [{'id': None, 'size_id': None, 'label': 'عام (كل الأحجام)', 'price': float(product.price_retail)}]
    for v in product.variants.filter(color='', is_active=True).select_related('size').order_by('size__sort_order'):
        if v.size_id:
            sizes.append({'id': v.id, 'size_id': v.size_id, 'label': v.size.name, 'price': float(v.price)})

    requested_size_id = request.POST.get('size_id') if request.method == 'POST' else request.GET.get('size_id')
    try:
        active_size_id = int(requested_size_id) if requested_size_id else None
    except (TypeError, ValueError):
        active_size_id = None
    if active_size_id not in [s['size_id'] for s in sizes]:
        active_size_id = None

    recipe = Recipe.objects.filter(product=product, size_id=active_size_id).first()

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'remove_recipe':
            if recipe:
                recipe.delete()
                messages.success(request, "تم إلغاء الوصفة — سيُباع الصنف دون خصم أي خامة من المخزون.")
            return redirect(f"{reverse('restaurant:recipe_edit', args=[product.id])}?size_id={active_size_id or ''}")

        # action == 'save' (create the recipe on first save, or update its items)
        if recipe is None:
            recipe = Recipe.objects.create(product=product, size_id=active_size_id)

        recipe.notes = request.POST.get('notes', '').strip()
        recipe.is_active = request.POST.get('is_active') == 'on'
        recipe.save(update_fields=['notes', 'is_active'])

        recipe.items.all().delete()
        row_types = request.POST.getlist('row_type')
        ingredient_ids = request.POST.getlist('ingredient_id')
        sub_recipe_ids = request.POST.getlist('sub_recipe_id')
        quantities = request.POST.getlist('quantity')
        units = request.POST.getlist('unit')
        for row_type, ing_id, sr_id, qty, unit in zip(row_types, ingredient_ids, sub_recipe_ids, quantities, units):
            if not qty:
                continue
            try:
                qty_val = Decimal(str(qty))
            except Exception:
                continue
            if qty_val <= 0:
                continue

            if row_type == 'sub_recipe':
                if not sr_id:
                    continue
                sub_recipe = SubRecipe.objects.filter(id=sr_id).first()
                if not sub_recipe:
                    continue
                RecipeItem.objects.create(recipe=recipe, sub_recipe=sub_recipe, quantity=qty_val, unit='')
            else:
                if not ing_id:
                    continue
                ingredient = Product.objects.filter(id=ing_id).first()
                if not ingredient:
                    continue
                # A unit outside this ingredient's convertible family (see compatible_units)
                # is meaningless — fall back to the ingredient's own unit rather than save
                # something base_quantity can't convert.
                valid_units = {u for u, _ in compatible_units(ingredient.unit_measure)}
                if unit not in valid_units:
                    unit = ingredient.unit_measure
                RecipeItem.objects.create(recipe=recipe, ingredient=ingredient, quantity=qty_val, unit=unit)

        messages.success(request, "تم حفظ الوصفة بنجاح.")
        return redirect(f"{reverse('restaurant:recipe_edit', args=[product.id])}?size_id={active_size_id or ''}")

    # Only raw materials show as pickable ingredients — a recipe consumes خامات, not
    # other sellable menu items (which get their own "إضافة منتج" flow).
    ingredients = (Product.objects.filter(is_active=True, is_raw_material=True).exclude(id=product.id)
                   .order_by('name').only('id', 'name', 'sku', 'unit_measure'))
    sub_recipes = SubRecipe.objects.filter(is_active=True).order_by('name')
    recipe_items = recipe.items.select_related('ingredient', 'sub_recipe').all() if recipe else []

    # Per ingredient: which units a recipe line may be entered in (its own unit, plus
    # any unit convertible to it — e.g. an ingredient tracked in KG also accepts G).
    # base_quantity converts whatever's chosen back into the ingredient's own unit before
    # stock is actually deducted, so choosing "G" for a KG-tracked ingredient is safe.
    ingredient_unit_choices = {
        ing.id: [{'value': u, 'label': label} for u, label in compatible_units(ing.unit_measure)]
        for ing in ingredients
    }
    ingredient_base_units = {ing.id: ing.unit_measure for ing in ingredients}

    # Which sizes already have their own recipe — shown as a dot/badge on their tab.
    covered_size_ids = set(Recipe.objects.filter(product=product, is_active=True).values_list('size_id', flat=True))

    return render(request, 'restaurant/recipe_edit.html', {
        'product': product, 'recipe': recipe, 'recipe_items': recipe_items,
        'ingredients': ingredients, 'sub_recipes': sub_recipes,
        'sizes': sizes, 'active_size_id': active_size_id, 'covered_size_ids': covered_size_ids,
        'ingredient_unit_choices_json': json.dumps(ingredient_unit_choices),
        'ingredient_base_units_json': json.dumps(ingredient_base_units),
    })


@login_required
@require_permission('products', 'edit')
def modifier_recipe_edit(request, modifier_id):
    """Wosfa (raw-material ingredients) for a single الإضافات option — e.g. "شوت إضافي"
    consumes one extra shot of coffee beans. Reuses Recipe/RecipeItem exactly like a
    product's recipe_edit above, just without the per-size tabs or sub-recipe rows an
    add-on option doesn't need. Deducted at kitchen-ready time alongside the base
    product's own recipe — see _deduct_recipe_for_item.
    """
    modifier = get_object_or_404(MenuModifier, pk=modifier_id)
    recipe = Recipe.objects.filter(modifier=modifier).first()

    if request.method == 'POST':
        action = request.POST.get('action')

        if action == 'remove_recipe':
            if recipe:
                recipe.delete()
                messages.success(request, "تم إلغاء وصفة الإضافة — لن يُخصم أي خامة عند اختيارها.")
            return redirect('restaurant:modifier_recipe_edit', modifier_id=modifier.id)

        if recipe is None:
            recipe = Recipe.objects.create(modifier=modifier)

        recipe.notes = request.POST.get('notes', '').strip()
        recipe.is_active = request.POST.get('is_active') == 'on'
        recipe.save(update_fields=['notes', 'is_active'])

        recipe.items.all().delete()
        ingredient_ids = request.POST.getlist('ingredient_id')
        quantities = request.POST.getlist('quantity')
        units = request.POST.getlist('unit')
        for ing_id, qty, unit in zip(ingredient_ids, quantities, units):
            if not ing_id or not qty:
                continue
            try:
                qty_val = Decimal(str(qty))
            except Exception:
                continue
            if qty_val <= 0:
                continue
            ingredient = Product.objects.filter(id=ing_id).first()
            if not ingredient:
                continue
            valid_units = {u for u, _ in compatible_units(ingredient.unit_measure)}
            if unit not in valid_units:
                unit = ingredient.unit_measure
            RecipeItem.objects.create(recipe=recipe, ingredient=ingredient, quantity=qty_val, unit=unit)

        messages.success(request, "تم حفظ وصفة الإضافة بنجاح.")
        return redirect('restaurant:modifier_recipe_edit', modifier_id=modifier.id)

    ingredients = (Product.objects.filter(is_active=True, is_raw_material=True)
                   .order_by('name').only('id', 'name', 'sku', 'unit_measure'))
    recipe_items = recipe.items.select_related('ingredient').all() if recipe else []
    ingredient_unit_choices = {
        ing.id: [{'value': u, 'label': label} for u, label in compatible_units(ing.unit_measure)]
        for ing in ingredients
    }
    ingredient_base_units = {ing.id: ing.unit_measure for ing in ingredients}

    return render(request, 'restaurant/modifier_recipe_edit.html', {
        'modifier': modifier, 'recipe': recipe, 'recipe_items': recipe_items,
        'ingredients': ingredients,
        'ingredient_unit_choices_json': json.dumps(ingredient_unit_choices),
        'ingredient_base_units_json': json.dumps(ingredient_base_units),
    })


# ─────────────────────────────────────────────
#  SUB-RECIPES (وصفات فرعية) — reusable batch recipes (e.g. عجينة) pulled into one or
#  more product recipes as a single line, instead of repeating the same ingredients in
#  every product/size recipe that uses them.
# ─────────────────────────────────────────────

@login_required
@require_permission('products', 'view')
def subrecipe_list(request):
    sub_recipes = SubRecipe.objects.all().order_by('name')
    return render(request, 'restaurant/subrecipe_list.html', {'sub_recipes': sub_recipes})


@login_required
@require_permission('products', 'edit')
def subrecipe_edit(request, pk=None):
    sub_recipe = get_object_or_404(SubRecipe, pk=pk) if pk else None

    if request.method == 'POST':
        if request.POST.get('action') == 'delete' and sub_recipe:
            if sub_recipe.used_in_recipes.exists():
                messages.error(request, "لا يمكن حذف هذه الوصفة الفرعية — مستخدمة في وصفة صنف واحد أو أكثر.")
                return redirect('restaurant:subrecipe_edit', pk=sub_recipe.pk)
            sub_recipe.delete()
            messages.success(request, "تم حذف الوصفة الفرعية.")
            return redirect('restaurant:subrecipe_list')

        name = request.POST.get('name', '').strip()
        if not name:
            messages.error(request, "اسم الوصفة الفرعية مطلوب.")
        else:
            if sub_recipe is None:
                sub_recipe = SubRecipe.objects.create(name=name)
            else:
                sub_recipe.name = name
            sub_recipe.notes = request.POST.get('notes', '').strip()
            sub_recipe.is_active = request.POST.get('is_active') == 'on'
            sub_recipe.save()

            sub_recipe.items.all().delete()
            ingredient_ids = request.POST.getlist('ingredient_id')
            quantities = request.POST.getlist('quantity')
            units = request.POST.getlist('unit')
            for ing_id, qty, unit in zip(ingredient_ids, quantities, units):
                if not ing_id or not qty:
                    continue
                try:
                    qty_val = Decimal(str(qty))
                except Exception:
                    continue
                if qty_val <= 0:
                    continue
                ingredient = Product.objects.filter(id=ing_id).first()
                if not ingredient:
                    continue
                valid_units = {u for u, _ in compatible_units(ingredient.unit_measure)}
                if unit not in valid_units:
                    unit = ingredient.unit_measure
                SubRecipeItem.objects.create(sub_recipe=sub_recipe, ingredient=ingredient, quantity=qty_val, unit=unit)

            messages.success(request, "تم حفظ الوصفة الفرعية.")
            return redirect('restaurant:subrecipe_edit', pk=sub_recipe.pk)

    ingredients = (Product.objects.filter(is_active=True, is_raw_material=True)
                   .order_by('name').only('id', 'name', 'sku', 'unit_measure'))
    sub_recipe_items = sub_recipe.items.select_related('ingredient').all() if sub_recipe else []
    ingredient_unit_choices = {
        ing.id: [{'value': u, 'label': label} for u, label in compatible_units(ing.unit_measure)]
        for ing in ingredients
    }

    return render(request, 'restaurant/subrecipe_edit.html', {
        'sub_recipe': sub_recipe, 'sub_recipe_items': sub_recipe_items,
        'ingredients': ingredients,
        'ingredient_unit_choices_json': json.dumps(ingredient_unit_choices),
    })


# ─────────────────────────────────────────────
#  RAW MATERIAL USAGE REPORT — per ingredient: how much has been consumed via recipes
#  (i.e. sold away inside finished menu items) vs. how much stock is left, plus which
#  menu items actually use it.
# ─────────────────────────────────────────────

@login_required
@require_permission('products', 'view')
def raw_material_usage_report(request):
    from datetime import timedelta

    from django.db.models import Sum
    from django.utils import timezone

    from products.models import StockTransaction

    period = request.GET.get('period', 'all')
    from financial.models import get_business_date
    today = get_business_date()
    if period == 'today':
        date_from = today
    elif period == 'week':
        date_from = today - timedelta(days=7)
    elif period == 'month':
        date_from = today - timedelta(days=30)
    else:
        period = 'all'
        date_from = None

    materials = Product.objects.filter(is_raw_material=True).order_by('name')

    # Recipe consumption is logged by issue_stock() with this exact note prefix (see
    # waiter_open_or_append) — the only way to isolate "used inside a recipe" from other
    # stock movements (purchases, manual adjustments, stocktakes...) on the same ledger.
    consumption_qs = StockTransaction.objects.filter(
        transaction_type='OUT', note__startswith='استهلاك وصفة',
    )
    if date_from:
        consumption_qs = consumption_qs.filter(created_at__date__gte=date_from)

    consumed_by_product = {
        row['product_id']: row['total']
        for row in consumption_qs.values('product_id').annotate(total=Sum('quantity'))
    }

    # Which menu items use each raw material, and how much of it per unit sold —
    # so an owner can see e.g. "بن: 30G goes into كل turkish coffee, كل spanish latte".
    # A recipe line can be a direct ingredient OR a sub_recipe (see RecipeItem) — a
    # sub_recipe row is expanded into ITS ingredients (scaled by batches-per-item) so a
    # raw material only used inside e.g. "عجينة" still shows up here.
    unit_labels = dict(Product.UNIT_CHOICES)
    recipe_items = (RecipeItem.objects.select_related('recipe__product', 'ingredient', 'sub_recipe')
                    .prefetch_related('sub_recipe__items__ingredient')
                    .filter(recipe__is_active=True))
    used_in_by_ingredient = {}
    for ri in recipe_items:
        product_label = ri.recipe.product.name + (f" ({ri.recipe.size.name})" if ri.recipe.size_id else "")
        if ri.ingredient_id:
            unit_code = ri.unit or ri.ingredient.unit_measure
            used_in_by_ingredient.setdefault(ri.ingredient_id, []).append({
                'product_name': product_label,
                'quantity': ri.quantity, 'unit': unit_labels.get(unit_code, unit_code),
            })
        elif ri.sub_recipe_id:
            for sub_item in ri.sub_recipe.items.all():
                unit_code = sub_item.unit or sub_item.ingredient.unit_measure
                used_in_by_ingredient.setdefault(sub_item.ingredient_id, []).append({
                    'product_name': f"{product_label} (عبر: {ri.sub_recipe.name})",
                    'quantity': sub_item.quantity * ri.quantity, 'unit': unit_labels.get(unit_code, unit_code),
                })

    rows = []
    for m in materials:
        rows.append({
            'material': m,
            'consumed': consumed_by_product.get(m.id, Decimal('0')),
            'remaining': m.stock_quantity,
            'used_in': used_in_by_ingredient.get(m.id, []),
        })

    return render(request, 'restaurant/raw_material_usage_report.html', {
        'rows': rows, 'period': period,
    })


# ─────────────────────────────────────────────
#  MODIFIER GROUPS (مستوى السكر، الحجم، إضافات...) — fixed-choice options for a menu
#  item, so a waiter/cashier taps a button instead of typing the same note every time.
# ─────────────────────────────────────────────

@login_required
@require_permission('products', 'view')
def modifier_group_list(request):
    groups = (MenuModifierGroup.objects.prefetch_related('options', 'products', 'categories')
              .order_by('sort_order', 'name'))
    return render(request, 'restaurant/modifier_group_list.html', {'groups': groups})


@login_required
@require_permission('products', 'edit')
def modifier_group_create(request):
    return _modifier_group_form(request, group=None)


@login_required
@require_permission('products', 'edit')
def modifier_group_update(request, pk):
    group = get_object_or_404(MenuModifierGroup, pk=pk)
    return _modifier_group_form(request, group=group)


def _modifier_group_form(request, group):
    all_products = Product.objects.filter(is_active=True, is_raw_material=False).order_by('name')
    all_categories = Category.objects.filter(is_active=True).order_by('name')

    if request.method == 'POST':
        name = (request.POST.get('name') or '').strip()
        if not name:
            messages.error(request, "اسم المجموعة مطلوب.")
        else:
            if group is None:
                group = MenuModifierGroup.objects.create(name=name)
            else:
                group.name = name
            group.is_required = request.POST.get('is_required') == 'on'
            group.show_on_receipt = request.POST.get('show_on_receipt') == 'on'
            try:
                group.min_select = int(request.POST.get('min_select') or 0)
            except ValueError:
                group.min_select = 0
            try:
                group.max_select = int(request.POST.get('max_select') or 1)
            except ValueError:
                group.max_select = 1
            group.save()

            group.products.set(request.POST.getlist('product_ids'))
            group.categories.set(request.POST.getlist('category_ids'))

            # Update existing options in place (matched by option_id) instead of
            # delete-all-recreate — recreating them handed out a brand new MenuModifier.id
            # on every save, which silently orphaned/CASCADE-deleted any Recipe already
            # linked to that option (see Recipe.modifier) the next time someone just
            # renamed the group or tweaked another option.
            ids = request.POST.getlist('option_id')
            names = request.POST.getlist('option_name')
            deltas = request.POST.getlist('option_price_delta')
            kept_ids = set()
            for i, (opt_id, opt_name, delta) in enumerate(zip(ids, names, deltas)):
                opt_name = opt_name.strip()
                if not opt_name:
                    continue
                try:
                    delta_val = Decimal(str(delta or 0))
                except (InvalidOperation, TypeError):
                    delta_val = Decimal('0')
                existing = group.options.filter(pk=opt_id).first() if opt_id else None
                if existing:
                    existing.name = opt_name
                    existing.price_delta = delta_val
                    existing.sort_order = i
                    existing.save(update_fields=['name', 'price_delta', 'sort_order'])
                    kept_ids.add(existing.pk)
                else:
                    new_opt = MenuModifier.objects.create(group=group, name=opt_name, price_delta=delta_val, sort_order=i)
                    kept_ids.add(new_opt.pk)
            group.options.exclude(pk__in=kept_ids).delete()

            messages.success(request, "تم حفظ مجموعة الاختيارات بنجاح.")
            return redirect('restaurant:modifier_group_list')

    return render(request, 'restaurant/modifier_group_form.html', {
        'group': group,
        'title': 'تعديل مجموعة اختيارات' if group else 'إضافة مجموعة اختيارات',
        'all_products': all_products,
        'all_categories': all_categories,
        'selected_product_ids': list(group.products.values_list('id', flat=True)) if group else [],
        'selected_category_ids': list(group.categories.values_list('id', flat=True)) if group else [],
        'options': list(group.options.order_by('sort_order').annotate(
            has_recipe=_Exists(Recipe.objects.filter(modifier_id=_OuterRef('pk')))
        ).values('id', 'name', 'price_delta', 'has_recipe')) if group else [],
    })


@login_required
@require_permission('products', 'edit')
@require_POST
def modifier_group_delete(request, pk):
    group = get_object_or_404(MenuModifierGroup, pk=pk)
    group.delete()
    messages.success(request, "تم حذف مجموعة الاختيارات.")
    return redirect('restaurant:modifier_group_list')


@login_required
def live_token(request):
    """Cheap "has anything on this screen changed?" fingerprint, polled by the realtime
    fallback in base.html (window.LiveRefresh).

    The websocket layer (restaurant/consumers.py) is the PRIMARY realtime mechanism and is
    instant — but it silently does nothing whenever the socket can't connect, and there is
    no way for the page to tell "nothing happened" apart from "my connection is dead".
    That failure mode is invisible and total: the kitchen simply never sees new orders.
    This endpoint makes freshness not depend on that single point of failure — the screen
    polls it, and reloads only when the fingerprint actually changes, so a broken socket
    costs a few seconds of latency instead of breaking the whole workflow.

    Returns a hash, not the data itself, so the poll payload stays tiny regardless of how
    busy the branch is.
    """
    import datetime
    import hashlib

    from django.core.cache import cache
    from django.utils import timezone as _tz

    screen = (request.GET.get('screen') or '').strip()
    branch, _ = _active_branch(request)
    if not branch:
        return JsonResponse({'token': ''})

    # A screen switched off in ثوابت النظام gets no fingerprint work done for it either —
    # an empty token simply never changes, so any page still polling stays quiet.
    from .consumers import screen_enabled
    if not screen_enabled(screen):
        return JsonResponse({'token': ''})

    # Every device showing the same screen for the same branch computes the exact same
    # fingerprint, so without this each extra tablet multiplied the scan below — 4 devices
    # on the kitchen screen meant 4 identical full scans of the day's items every few
    # seconds. The token is shared, so one scan can answer all of them.
    #
    # 2 seconds only: this is the FALLBACK path (the websocket is what makes these screens
    # instant), and its own poll interval is already several seconds — so this can't add
    # meaningful latency, while collapsing near-simultaneous polls from every device in
    # the shop into a single query.
    cache_key = f'live_token:{screen}:{branch.id}'
    cached = cache.get(cache_key)
    if cached is not None:
        return JsonResponse({'token': cached})

    # Bounded window: an all-time scan would grow unboundedly for a store that's been
    # running for months, and nothing older than a day is ever on these live screens.
    since = _tz.now() - datetime.timedelta(hours=24)

    if screen == 'kds':
        rows = list(OrderItem.objects.filter(
            order__warehouse=branch, order__created_at__gte=since,
        ).order_by('id').values_list(
            'id', 'kitchen_status', 'is_void', 'kitchen_void_acknowledged'))
    elif screen == 'cashier':
        rows = list(Order.objects.filter(
            warehouse=branch, created_at__gte=since,
        ).order_by('id').values_list('id', 'kitchen_status', 'status', 'is_open'))
    elif screen == 'waiter':
        # is_active is part of the fingerprint on purpose: deleting a table is a soft
        # delete, so without it the token wouldn't change and open waiter screens would
        # keep showing the deleted table until someone refreshed by hand.
        rows = list(Table.objects.filter(branch=branch).order_by('id')
                    .values_list('id', 'status', 'is_active'))
        rows += list(Order.objects.filter(
            warehouse=branch, created_at__gte=since,
        ).order_by('id').values_list('id', 'kitchen_status', 'is_open'))
    else:
        return JsonResponse({'token': ''})

    token = hashlib.md5(repr(rows).encode('utf-8')).hexdigest()
    cache.set(cache_key, token, 2)
    return JsonResponse({'token': token})

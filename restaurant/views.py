import json
import logging
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction as db_transaction
from django.db.models import Exists as _Exists, OuterRef as _OuterRef, Prefetch as _Prefetch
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
from sales.utils import get_active_shift

from .consumers import push_event
from .models import (
    CashCustody, Driver, MenuModifier, MenuModifierGroup, Recipe, RecipeItem, Section,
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
    pre_extras_total = discounted_subtotal + Decimal(str(order.delivery_cost))
    # Pinned to the rate this order was actually opened under (vat_rate_snapshot), not
    # whatever the store's live VAT setting happens to be right now — otherwise a rate
    # change would silently re-price an already-open table's VAT on every add-item/void.
    # Excludes delivery_cost from the base, same as compute_discount_and_total() — the
    # delivery fee is a flat pass-through charge, not part of the taxable sale.
    order.vat_amount = compute_vat_amount(discounted_subtotal, order.vat_rate_snapshot, order.vat_included_snapshot)
    order.total_amount = pre_extras_total + order.service_charge + order.vat_amount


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
#  SETUP — sections/tables/drivers (manager-facing, no Django admin needed)
# ─────────────────────────────────────────────

@login_required
@require_permission('settings', 'view')
def restaurant_setup(request):
    branch, warehouses = _active_branch(request)
    if not branch:
        messages.error(request, "لا يوجد فرع نشط متاح لك.")
        return redirect('dashboard')

    if request.method == 'POST':
        action = request.POST.get('action')
        if action == 'add_section':
            name = request.POST.get('name', '').strip()
            if name:
                Section.objects.create(branch=branch, name=name)
                messages.success(request, f"تمت إضافة الصالة: {name}")
        elif action == 'add_table':
            number = request.POST.get('number', '').strip()
            section_id = request.POST.get('section_id') or None
            seats = request.POST.get('seats') or 4
            if number:
                section = Section.objects.filter(id=section_id, branch=branch).first() if section_id else None
                table, created = Table.objects.get_or_create(branch=branch, number=number, defaults={
                    'section': section, 'seats': seats,
                })
                if not created:
                    # Deleting a table only soft-deletes it (is_active=False), so the row
                    # for this number still exists and get_or_create quietly returns it —
                    # `defaults` apply on CREATE only. Without this, re-adding a table you
                    # previously deleted reported "تمت إضافة الترابيزة" and then nothing
                    # appeared, because the row stayed is_active=False. Revive it (and
                    # apply the section/seats just entered) instead.
                    table.is_active = True
                    table.section = section
                    try:
                        table.seats = int(seats)
                    except (TypeError, ValueError):
                        pass
                    table.save(update_fields=['is_active', 'section', 'seats'])
                messages.success(request, f"تمت إضافة الترابيزة: {number}")
        elif action == 'add_driver':
            name = request.POST.get('name', '').strip()
            phone = request.POST.get('phone', '').strip()
            if name:
                Driver.objects.create(branch=branch, name=name, phone=phone)
                messages.success(request, f"تمت إضافة الطيار: {name}")
        elif action == 'edit_section':
            section = get_object_or_404(Section, id=request.POST.get('id'), branch=branch)
            name = request.POST.get('name', '').strip()
            if name:
                section.name = name
                section.save(update_fields=['name'])
                messages.success(request, "تم تعديل الصالة.")
        elif action == 'delete_section':
            # Soft-delete (is_active=False), not a hard delete — tables already reference
            # this section by FK (on_delete=SET_NULL only fires on row deletion, and a
            # hard delete here would also silently detach every table in it). Every list
            # already filters is_active=True, so this simply drops it from view.
            section = get_object_or_404(Section, id=request.POST.get('id'), branch=branch)
            section.is_active = False
            section.save(update_fields=['is_active'])
            messages.success(request, "تم حذف الصالة.")
        elif action == 'edit_table':
            table = get_object_or_404(Table, id=request.POST.get('id'), branch=branch)
            number = request.POST.get('number', '').strip()
            section_id = request.POST.get('section_id') or None
            seats = request.POST.get('seats') or table.seats
            if number:
                table.number = number
                table.section = Section.objects.filter(id=section_id, branch=branch).first() if section_id else None
                try:
                    table.seats = int(seats)
                except (TypeError, ValueError):
                    pass
                table.save(update_fields=['number', 'section', 'seats'])
                messages.success(request, "تم تعديل الترابيزة.")
        elif action == 'delete_table':
            # Soft-delete — a busy/reserved table (or one with historical orders pointing
            # at it via Order.table) must not be hard-deleted out from under those orders.
            table = get_object_or_404(Table, id=request.POST.get('id'), branch=branch)
            table.is_active = False
            table.save(update_fields=['is_active'])
            messages.success(request, "تم حذف الترابيزة.")
        elif action == 'edit_driver':
            driver = get_object_or_404(Driver, id=request.POST.get('id'), branch=branch)
            name = request.POST.get('name', '').strip()
            phone = request.POST.get('phone', '').strip()
            if name:
                driver.name = name
                driver.phone = phone
                driver.save(update_fields=['name', 'phone'])
                messages.success(request, "تم تعديل بيانات الطيار.")
        elif action == 'delete_driver':
            # Soft-delete — historical orders/custodies keep a FK to this driver.
            driver = get_object_or_404(Driver, id=request.POST.get('id'), branch=branch)
            driver.is_active = False
            driver.save(update_fields=['is_active'])
            messages.success(request, "تم حذف الطيار.")
        return redirect(f"{request.path}?branch_id={branch.id}")

    # Same is_active filter on the prefetch as waiter_table_map — see the comment there.
    # setup.html happens to render from the filtered `tables` list below rather than
    # `section.tables.all`, but leaving the unfiltered prefetch here is a trap for the
    # next person who reaches for section.tables in this template.
    sections = Section.objects.filter(branch=branch, is_active=True).prefetch_related(
        _Prefetch('tables', queryset=Table.objects.filter(is_active=True).select_related('section')
                  .annotate(_number_len=_Length('number')).order_by('_number_len', 'number'))
    )
    tables = (Table.objects.filter(branch=branch, is_active=True).select_related('section')
              .annotate(_number_len=_Length('number')).order_by('section', '_number_len', 'number'))
    drivers = Driver.objects.filter(branch=branch, is_active=True)

    return render(request, 'restaurant/setup.html', {
        'branch': branch, 'warehouses': warehouses,
        'sections': sections, 'tables': tables, 'drivers': drivers,
        'tables_free': tables.filter(status=Table.STATUS_FREE).count(),
        'tables_busy': tables.filter(status=Table.STATUS_BUSY).count(),
        'tables_reserved': tables.filter(status=Table.STATUS_RESERVED).count(),
    })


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


@login_required
@require_permission('waiter', 'view')
def waiter_table_map(request):
    branch, warehouses = _active_branch(request)
    if not branch:
        messages.error(request, "لا يوجد فرع نشط متاح لك.")
        return redirect('dashboard')

    # The prefetch MUST filter is_active too. Deleting a table is a soft delete
    # (setup view's 'delete_table' sets is_active=False so historical orders keep their
    # FK), and waiter_tables.html renders a section's tables via `section.tables.all` —
    # a plain prefetch_related('tables') returns EVERY table including the deleted ones,
    # so a deleted table stayed on the waiter map forever. Only tables with no section
    # vanished correctly, because those render from the filtered `tables` list below.
    sections = Section.objects.filter(branch=branch, is_active=True).prefetch_related(
        _Prefetch('tables', queryset=Table.objects.filter(is_active=True).select_related('section')
                  .annotate(_number_len=_Length('number')).order_by('_number_len', 'number'))
    )
    tables = (Table.objects.filter(branch=branch, is_active=True).select_related('section')
              .annotate(_number_len=_Length('number')).order_by('section', '_number_len', 'number'))

    # Table-less orders (started via "طلب جديد بدون ترابيزة") stay open/in-progress just
    # like a table's tab — list them here too, or a waiter has no way back to one once
    # they navigate away from it.
    no_table_orders = (Order.objects.filter(warehouse=branch, table__isnull=True, is_open=True)
                       .exclude(status='void').select_related('waiter').order_by('-created_at'))

    # Orders the kitchen has already finished, still sitting there unpicked-up — the
    # "طلب جاهز" banner used to be pure in-memory JS state (a websocket push appends a
    # <div>), so it vanished on every navigation/refresh even if the waiter never
    # actually dismissed it, on a page where nearly every click reloads. Rendering the
    # SAME banners server-side from the real kitchen_status here means the banner
    # survives navigation exactly like the table-card ribbon already does — it only
    # goes away when the waiter closes it (tracked client-side, see waiter_tables.html)
    # or the order stops being "ready" (served/closed).
    ready_orders = list(
        Order.objects.filter(warehouse=branch, kitchen_status=Order.PREP_READY)
        .exclude(status='void').select_related('table').order_by('ready_at')
    )
    ready_orders_json = json.dumps([
        {'order_id': o.id, 'display_number': o.display_number,
         'table': o.table.number if o.table_id else None}
        for o in ready_orders
    ])

    return render(request, 'restaurant/waiter_tables.html', {
        'branch': branch,
        'warehouses': warehouses,
        'sections': sections,
        # Tables not assigned to any صالة. The template used to render these ONLY as the
        # {% empty %} fallback of the sections loop — i.e. only when the branch had no
        # sections at all — so as soon as one section existed, every section-less table
        # silently vanished from the waiter map (including any table re-added without
        # picking a صالة). They now get their own group, always.
        'unsectioned_tables': tables.filter(section__isnull=True),
        'tables': tables,
        'waiter_only_user': _waiter_only_user(request.user),
        'no_table_orders': no_table_orders,
        'ready_orders_json': ready_orders_json,
    })


@login_required
@require_permission('waiter', 'edit')
@require_POST
def reserve_table(request, table_id):
    """Mark a free table 'محجوزة' with the reserving guest's details — a table can only
    be reserved while it's free; an already-open (busy) table has a live order on it and
    reservation doesn't apply.
    """
    table = get_object_or_404(Table, id=table_id)
    if table.status == Table.STATUS_BUSY:
        return JsonResponse({'status': 'error', 'message': 'الترابيزة مشغولة بطلب حالياً — لا يمكن حجزها.'})

    table.status = Table.STATUS_RESERVED
    table.reserved_name = (request.POST.get('name') or '').strip()[:100]
    table.reserved_phone = (request.POST.get('phone') or '').strip()[:30]
    table.reserved_notes = (request.POST.get('notes') or '').strip()[:200]
    party_size = request.POST.get('party_size')
    try:
        table.reserved_party_size = int(party_size) if party_size else None
    except ValueError:
        table.reserved_party_size = None
    time_str = request.POST.get('time')
    if time_str:
        parsed = parse_datetime(time_str)
        table.reserved_time = parsed
    else:
        table.reserved_time = None
    table.save()

    push_event('waiter', table.branch_id, {'event': 'table_status', 'table_id': table.id, 'status': table.status})
    return JsonResponse({'status': 'ok'})


@login_required
@require_permission('waiter', 'edit')
@require_POST
def unreserve_table(request, table_id):
    """Release a reserved table back to free — the guest didn't show, or the reservation
    was made in error.
    """
    table = get_object_or_404(Table, id=table_id)
    if table.status == Table.STATUS_RESERVED:
        table.status = Table.STATUS_FREE
        table.reserved_name = ''
        table.reserved_phone = ''
        table.reserved_notes = ''
        table.reserved_party_size = None
        table.reserved_time = None
        table.save()
        push_event('waiter', table.branch_id, {'event': 'table_status', 'table_id': table.id, 'status': table.status})
    return JsonResponse({'status': 'ok'})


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

        # Recipe ingredients are NOT deducted here — the kitchen hasn't actually made the
        # item yet. They're deducted once, when kitchen_status is set to "جاهز" (see
        # kds_set_status/kds_set_order_status below), so raw material stock reflects
        # what's actually been consumed, not what's merely been ordered.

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


@login_required
@require_permission('waiter', 'edit')
@require_POST
def set_table_seats(request, table_id):
    """Update how many chairs are set at this table (Table.seats) — an inline +/-
    stepper on the waiter order screen, separate from the full إعدادات المطعم table
    editor. Same permission bar as reserve_table/unreserve_table (login only, no extra
    RBAC gate) since it's a physical-setup detail, not an order/payment action.
    """
    table = get_object_or_404(Table, pk=table_id)
    try:
        data = json.loads(request.body or b'{}')
        seats = int(data.get('seats'))
    except (ValueError, TypeError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'قيمة غير صالحة'}, status=400)
    if seats < 1 or seats > 50:
        return JsonResponse({'status': 'error', 'message': 'عدد الكراسي يجب أن يكون بين 1 و50'}, status=400)
    table.seats = seats
    table.save(update_fields=['seats'])
    return JsonResponse({'status': 'ok', 'seats': table.seats})


@login_required
@require_permission('waiter', 'view')
def waiter_order_screen(request, table_id):
    """Build/edit the open check for a table: category grid + running cart."""
    branch, _ = _active_branch(request)
    table = get_object_or_404(Table, pk=table_id)
    order = table.open_order

    # A cashier ringing up a table directly at POS pays it in full immediately — that
    # order is never "open" (is_open=False from creation, see sales.views.
    # submit_order_ajax), it just marks the table BUSY until someone frees it (see
    # restaurant.views.free_table). table.open_order above never finds it, so this
    # screen used to render as if the table had nothing on it at all — a busy table
    # with an invisible order, and no way to see what was actually sold on it. Fall
    # back to the table's most recent (non-void) order in that specific case, and the
    # template renders it read-only (see order.is_open in order_json / orderIsPaid).
    if order is None and table.status == Table.STATUS_BUSY:
        order = table.orders.exclude(status=Order.STATUS_VOID).order_by('-created_at').first()

    context = _waiter_menu_context(order)
    # "نقل لترابيزة تانية" picker — every other active table in this branch, with its
    # current status, so the waiter can see at a glance which ones are free vs. already
    # occupied (occupied ones still show — move_order_table asks to confirm a merge).
    other_tables_json = json.dumps([
        {'id': t.id, 'number': t.number, 'status': t.status}
        for t in Table.objects.filter(branch=branch, is_active=True).exclude(pk=table.id)
                  .annotate(_number_len=_Length('number')).order_by('_number_len', 'number')
    ]) if branch else '[]'
    context.update({'branch': branch, 'table': table, 'order': order,
                    'waiter_only_user': _waiter_only_user(request.user),
                    'other_tables_json': other_tables_json})
    return render(request, 'restaurant/waiter_order.html', context)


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
def waiter_open_or_append(request, table_id):
    """Create the table's open tab if none exists, then append submitted items to it.

    Payload: {"items": [{"product_id": 1, "quantity": 2, "modifiers": [...]}]}
    """
    table = get_object_or_404(Table, pk=table_id)
    try:
        data = json.loads(request.body)
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)

    items = data.get('items') or []
    if not items:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد أصناف لإضافتها'}, status=400)

    if table.open_order is None:
        blocked = _shift_required_error()
        if blocked:
            return blocked

    # The table already pins the branch — don't re-guess it from the request (which has
    # no ?branch_id on this POST and would silently fall back to the wrong warehouse).
    branch = table.branch
    if not branch:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)

    # Recipe stock is checked (and warned about, non-blocking) at add-to-cart time
    # instead — see sales.views.api_check_recipe_stock, called from the waiter cart the
    # moment a recipe-bearing product/variant is added. Checking again here at
    # "send to kitchen" would just re-show the same warning for an item the waiter
    # already confirmed adding despite the shortage.

    shift = get_active_shift()

    with db_transaction.atomic():
        order, created = _get_or_create_table_order(table, request, branch, shift)
        new_items, printed_directly = _add_items_to_order(request, order, items, branch)

    return JsonResponse({'status': 'ok', 'order_id': order.id, 'created': created,
                         'total_amount': float(order.total_amount),
                         'printed_directly': printed_directly,
                         # Only these lines belong on the ticket — see kitchen_ticket_preview.
                         'new_item_ids': [i.id for i in new_items]})


@login_required
@require_permission('waiter', 'add_customer')
@require_POST
def waiter_ensure_order(request, table_id):
    """Open (or return) this table's empty tab with no items yet — lets a waiter attach a
    customer to a table BEFORE anything has been ordered (see waiter_order.html's
    "إضافة عميل" button, which used to only appear once an order already existed).
    """
    table = get_object_or_404(Table, pk=table_id)
    branch = table.branch
    if not branch:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)

    if table.open_order is None:
        blocked = _shift_required_error()
        if blocked:
            return blocked

    shift = get_active_shift()
    with db_transaction.atomic():
        order, created = _get_or_create_table_order(table, request, branch, shift)

    # Same live-update the item-adding path already fires (_add_items_to_order) — so the
    # table map (waiter_tables.html), if open in another tab/window, flips this table to
    # "مشغولة" over the WebSocket immediately, no manual refresh needed anywhere.
    if created:
        push_event('waiter', branch.id, {
            'event': 'table_status', 'table_id': table.id, 'status': table.status,
        })
    return JsonResponse({'status': 'ok', 'order_id': order.id, 'created': created})


@login_required
@require_permission('waiter', 'create')
@require_POST
def waiter_new_order_no_table(request):
    """Start a table-less order taken by a waiter — each click creates its own
    brand-new, independent Order; it's never shared/merged with any other table-less
    order the way a table's open tab is shared across repeat visits.

    Defaults to dine-in (not takeaway) — a waiter serving a customer without an assigned
    table number (bar seating, standing customers, overflow) is still a Dine-in guest and
    should get the same service charge a seated table does; the cashier/waiter can still
    switch it to تيك أواي afterward if it's actually a takeaway/collection order.
    """
    branch, _ = _active_branch(request)
    if not branch:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد فرع نشط'}, status=400)

    blocked = _shift_required_error()
    if blocked:
        return blocked

    shift = get_active_shift()
    from sales.services import current_vat_snapshot
    _vat_rate_snap, _vat_included_snap = current_vat_snapshot()
    order = Order.objects.create(
        user=request.user,
        shift=shift,
        warehouse=branch,
        order_type=Order.ORDER_TYPE_DINE_IN,
        table=None,
        waiter=request.user,
        is_open=True,
        is_completed=False,
        vat_rate_snapshot=_vat_rate_snap,
        vat_included_snapshot=_vat_included_snap,
    )
    return JsonResponse({'status': 'ok', 'order_id': order.id})


@login_required
@require_permission('waiter', 'view')
def waiter_order_screen_no_table(request, order_id):
    """Same building UI as waiter_order_screen, for an order with no table (takeaway
    order started via waiter_new_order_no_table)."""
    branch, _ = _active_branch(request)
    order = get_object_or_404(Order, pk=order_id, table__isnull=True)

    context = _waiter_menu_context(order)
    context.update({'branch': branch, 'table': None, 'order': order,
                    'waiter_only_user': _waiter_only_user(request.user)})
    return render(request, 'restaurant/waiter_order.html', context)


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


@login_required
@require_permission('waiter', 'add_customer')
@require_POST
def waiter_set_order_customer(request, order_id):
    """Attach a customer to a waiter-taken order — a gated action (صلاحيات ← الويتر ←
    "إضافة عميل جديد") since not every waiter role should be able to register new
    customers; a role without it simply never sees the button (see waiter_order.html).
    The customer itself is created/looked-up via the same crm quick-create/lookup
    endpoints the cashier's phone-first delivery-client modal already uses — this view
    just does the last step of linking whichever customer id the waiter ended up with
    onto the current order.
    """
    order = get_object_or_404(Order, pk=order_id)
    try:
        data = json.loads(request.body or b'{}')
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)

    customer_id = data.get('customer_id')
    if not customer_id:
        return JsonResponse({'status': 'error', 'message': 'لم يتم تحديد عميل'}, status=400)

    from crm.models import Customer
    customer = Customer.objects.filter(pk=customer_id).first()
    if not customer:
        return JsonResponse({'status': 'error', 'message': 'العميل غير موجود'}, status=404)

    order.customer = customer
    order.save(update_fields=['customer'])

    # Notify any open table map (waiter_tables.html) live — covers the case where the
    # order already existed (waiter_ensure_order's own push only fires when it had to
    # create a brand new order; re-attaching/changing the customer on an order that was
    # already there otherwise left every OTHER open tab showing stale table info until
    # manually refreshed).
    if order.table_id and order.warehouse_id:
        push_event('waiter', order.warehouse_id, {
            'event': 'table_status', 'table_id': order.table_id, 'status': order.table.status,
        })
    # Plain name only — Customer.__str__() appends "(قطاعي/جملة/...)", which reads fine
    # in an admin list but is just noise next to a name on the waiter's own screens.
    display_name = f"{customer.first_name} {customer.last_name}".strip()
    return JsonResponse({'status': 'ok', 'customer': {'id': customer.id, 'name': display_name}})


@login_required
@require_permission('waiter', 'view')
@require_POST
def waiter_set_order_note(request, order_id):
    """Save a free-text note on the CURRENT open order for a table (e.g. "extra napkins",
    "allergic to nuts") — a waiter-only scratchpad for this table's live order, not a
    kitchen ticket note. Lives on Order.notes, so it disappears on its own once the order
    closes and the table frees up: the next order opened on that table is a fresh row
    with an empty notes field. Deliberately NOT shown on the table-map grid
    (_table_card.html) — that view is a shared glance-and-go screen for every waiter, and
    a scribbled note there would visually compete with the far more load-bearing
    waiter/customer labels already on each busy card.
    """
    order = get_object_or_404(Order, pk=order_id)
    try:
        data = json.loads(request.body or b'{}')
    except (ValueError, json.JSONDecodeError):
        return JsonResponse({'status': 'error', 'message': 'بيانات غير صالحة'}, status=400)

    order.notes = (data.get('note') or '').strip()
    order.save(update_fields=['notes'])
    return JsonResponse({'status': 'ok', 'note': order.notes})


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
        if qty is not None and qty < item.quantity:
            # Partial cancel: carve the cancelled quantity into its OWN voided row
            # (same "split a whole row off" approach as sales.services._split_order_item,
            # just landing straight in is_void=True instead of a new order) — leaves the
            # rest of this line active and completely untouched.
            OrderItem.objects.create(
                order=item.order, product=item.product, variant=item.variant,
                quantity=qty, price=item.price, sell_unit=item.sell_unit,
                serial_number=item.serial_number, cost_price=item.cost_price,
                price_tier=item.price_tier, modifiers=item.modifiers, note=item.note,
                kitchen_status=item.kitchen_status, printed=item.printed,
                recipe_deducted=item.recipe_deducted,
                is_void=True, void_reason=reason, voided_by=request.user, voided_at=timezone_now(),
            )
            item.quantity = item.quantity - qty
            item.save(update_fields=['quantity'])
        else:
            item.is_void = True
            item.void_reason = reason
            item.voided_by = request.user
            item.voided_at = timezone_now()
            item.save(update_fields=['is_void', 'void_reason', 'voided_by', 'voided_at'])

        _recompute_order_totals(order)
        update_fields = ['subtotal_amount', 'service_charge', 'vat_amount', 'total_amount']

        # Cancelling the last remaining item leaves this tab genuinely empty — same as a
        # table nobody ever ordered on, so it should go back to free rather than sitting
        # busy over nothing. Only when the table has no OTHER still-open order (normally
        # true — a table only ever has one open tab at a time via table.open_order — but
        # checked explicitly rather than assumed); if one exists, that order keeps the
        # table occupied and this order alone doesn't get to free it.
        if order.is_open and not order.items.filter(is_void=False).exists():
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


@login_required
@require_permission('waiter', 'edit')
@require_POST
def move_order_table(request, order_id):
    """Move a waiter's whole open tab to a different table — table 1's order lands on
    table 2 in the exact same state (kitchen_status, items, notes...), table 2 becomes
    busy, and table 1 frees up. If table 2 already has its own open order, the caller
    must explicitly ask to merge (POST `merge=1`) — otherwise this returns
    status='occupied' so the waiter screen can show a confirm prompt first, instead of
    silently overwriting or blocking outright.

    Merging re-parents every OrderItem row onto the target order — same items, same
    kitchen_status, no re-cooking/re-printing — and moves the matching StockTransaction
    rows (keyed by reference_number = str(order.id), see sales.views/dashboard.views)
    over too, so stock/revenue reporting stays attributed correctly once the now-empty
    source order is voided for its own audit trail.
    """
    order = get_object_or_404(Order, pk=order_id)
    if not order.is_open:
        return JsonResponse({'status': 'error',
                             'message': 'هذا الطلب مُقفل بالفعل (فاتورة منتهية) — لا يمكن نقله.'}, status=400)
    if not order.table_id:
        return JsonResponse({'status': 'error', 'message': 'هذا الطلب غير مرتبط بترابيزة.'}, status=400)

    try:
        data = json.loads(request.body) if request.body else {}
    except (ValueError, json.JSONDecodeError):
        data = {}
    target_table_id = data.get('target_table_id') or request.POST.get('target_table_id')
    merge = bool(data.get('merge') or request.POST.get('merge'))
    if not target_table_id:
        return JsonResponse({'status': 'error', 'message': 'يجب اختيار ترابيزة.'}, status=400)

    source_table = order.table
    target_table = get_object_or_404(Table, pk=target_table_id, branch=order.warehouse)
    if target_table.id == source_table.id:
        return JsonResponse({'status': 'error', 'message': 'الطلب أصلاً على هذه الترابيزة.'}, status=400)

    target_open_order = target_table.open_order

    if target_open_order and not merge:
        return JsonResponse({
            'status': 'occupied',
            'message': f'ترابيزة {target_table.number} مشغولة بطلب آخر — هل تريد دمج الطلبين في طلب واحد؟',
        })

    with db_transaction.atomic():
        if target_open_order:
            from products.models import StockTransaction
            order.items.update(order=target_open_order)
            StockTransaction.objects.filter(reference_number=str(order.id)).update(
                reference_number=str(target_open_order.id))
            _recompute_order_totals(target_open_order)
            target_open_order.save(update_fields=['subtotal_amount', 'service_charge', 'vat_amount', 'total_amount'])

            # Voided so every existing "exclude void orders" check across the app
            # (revenue/reports/order lists) correctly drops it without needing to touch
            # each one — its items/stock/value all moved to target_open_order already, so
            # nothing is lost or double-counted. The `MERGE_VOID_REASON_PREFIX` marker
            # lets the two "count/show as a cancelled invoice" DISPLAYS (voided_orders_
            # register, waiter_sales_report's voided_count) recognize and skip this case
            # specifically — a merge is not a cancellation, and showing it as one would
            # wrongly make a waiter/cashier look like they voided a sale they simply moved.
            order.status = Order.STATUS_VOID
            order.voided_by = request.user
            order.void_reason = f'{Order.MERGE_VOID_REASON_PREFIX} {target_table.number}'
            order.voided_at = timezone_now()
            order.is_open = False
            # Zeroed too — its own total_amount/subtotal are now stale (the real value
            # lives on target_open_order), and a voided invoice showing a leftover
            # non-zero total elsewhere in the admin would be confusing.
            order.subtotal_amount = 0
            order.service_charge = 0
            order.vat_amount = 0
            order.total_amount = 0
            order.save(update_fields=['status', 'voided_by', 'void_reason', 'voided_at', 'is_open',
                                       'subtotal_amount', 'service_charge', 'vat_amount', 'total_amount'])
            landing_order_id = target_open_order.id
        else:
            order.table = target_table
            order.table_seats_snapshot = target_table.seats
            order.save(update_fields=['table', 'table_seats_snapshot'])
            target_table.status = Table.STATUS_BUSY
            target_table.save(update_fields=['status'])
            landing_order_id = order.id

        source_table.status = Table.STATUS_FREE
        source_table.save(update_fields=['status'])

    if order.warehouse_id:
        db_transaction.on_commit(lambda: push_event('waiter', order.warehouse_id, {
            'event': 'table_status', 'table_id': source_table.id, 'status': Table.STATUS_FREE,
        }))
        db_transaction.on_commit(lambda: push_event('waiter', order.warehouse_id, {
            'event': 'table_status', 'table_id': target_table.id, 'status': Table.STATUS_BUSY,
        }))
        db_transaction.on_commit(lambda: push_event('kds', order.warehouse_id, {
            'event': 'order_updated', 'order_id': landing_order_id,
        }))

    return JsonResponse({
        'status': 'success',
        'merged': bool(target_open_order),
        'redirect_url': reverse('restaurant:waiter_order', args=[target_table.id]),
    })


# ─────────────────────────────────────────────
#  CASHIER DASHBOARD — incoming orders queue (order-level workflow)
# ─────────────────────────────────────────────

@login_required
@require_permission('pos', 'view')
def cashier_dashboard(request):
    """Queue of order tickets (not per-item, unlike the station-scoped KDS) with the
    Pending -> Preparing -> Ready -> Delivered workflow buttons a cashier drives by hand.
    """
    branch, _ = _active_branch(request)
    if not branch:
        messages.error(request, "لا يوجد فرع نشط متاح لك.")
        return redirect('dashboard')

    # Switched off in ثوابت النظام: bail out BEFORE the query below, which is the whole
    # point of the switch — this queue is unbounded by date, so in a shop that never
    # presses "تم التسليم" it walks every order the shop has ever taken.
    from settings.policies import get_policy
    if not get_policy('kitchen.enable_incoming_orders_screen'):
        return render(request, 'restaurant/screen_disabled.html', {
            'screen_name': 'شاشة الطلبات الواردة',
            'policy_label': 'تفعيل شاشة الطلبات الواردة',
        })

    # Every Order defaults kitchen_status='pending' regardless of what's in it — without
    # this filter, a pure-retail POS sale (e.g. a coffee machine, no kitchen item at all)
    # would sit in this queue forever since nobody ever advances a status nothing needs.
    orders = (Order.objects
              .filter(warehouse=branch, items__product__category__is_menu_category=True)
              .exclude(status=Order.STATUS_VOID)
              .exclude(kitchen_status=Order.PREP_DELIVERED)
              .select_related('table', 'waiter')
              .prefetch_related('items', 'items__product')
              .distinct()
              .order_by('created_at'))

    return render(request, 'restaurant/cashier_dashboard.html', {'branch': branch, 'orders': orders})


@login_required
@require_permission('pos', 'edit')
@require_POST
def cashier_set_order_status(request, order_id):
    """Advance an order's ticket-wide kitchen_status. Notifies the waiter screen when an
    order becomes ready so they know to go pick it up from the counter/station.
    """
    from django.utils import timezone

    order = get_object_or_404(Order, pk=order_id)
    new_status = request.POST.get('status') or (json.loads(request.body or b'{}').get('status') if request.body else None)
    valid = dict(Order.PREP_STATUS_CHOICES)
    if new_status not in valid:
        return JsonResponse({'status': 'error', 'message': 'حالة غير صالحة'}, status=400)

    update_fields = ['kitchen_status']
    order.kitchen_status = new_status
    now = timezone.now()
    if new_status == Order.PREP_PREPARING and not order.prep_started_at:
        order.prep_started_at = now
        update_fields.append('prep_started_at')
    elif new_status == Order.PREP_READY:
        order.ready_at = now
        update_fields.append('ready_at')
    elif new_status == Order.PREP_DELIVERED:
        order.delivered_at = now
        update_fields.append('delivered_at')
    order.save(update_fields=update_fields)

    if order.warehouse_id:
        push_event('cashier', order.warehouse_id, {
            'event': 'order_status', 'order_id': order.id, 'status': new_status,
        })
        if new_status == Order.PREP_READY:
            push_event('waiter', order.warehouse_id, {
                'event': 'order_ready', 'order_id': order.id, 'display_number': order.display_number,
                'table': order.table.number if order.table_id else None,
            })

    return JsonResponse({'status': 'ok'})


# ─────────────────────────────────────────────
#  KDS — kitchen display
# ─────────────────────────────────────────────

@login_required
@require_permission('kitchen', 'view')
def kds_view(request):
    """One ticket card per ORDER (table), not per item — a table with 2 coffees is a
    single ticket the kitchen preps together, not two separate cards.
    """
    from django.utils import timezone
    from financial.models import get_business_date

    branch, _ = _active_branch(request)
    if not branch:
        messages.error(request, "لا يوجد فرع نشط متاح لك.")
        return redirect('dashboard')

    # Switched off in ثوابت النظام — skip the whole ticket scan below.
    from settings.policies import get_policy
    if not get_policy('kitchen.enable_kds_screen'):
        return render(request, 'restaurant/screen_disabled.html', {
            'screen_name': 'شاشة المطبخ',
            'policy_label': 'تفعيل شاشة المطبخ',
        })

    # A user whose access is limited to the kitchen screen (no other module) has no use
    # for the sidebar/header — they can never navigate anywhere else with it anyway — so
    # hiding it gives the ticket grid the extra vertical room to render taller cards.
    # Master/superuser always keep the normal chrome even if their profile has no
    # explicit role permissions recorded.
    kitchen_only_user = False
    prof = getattr(request.user, 'profile', None)
    if not request.user.is_superuser and not getattr(prof, 'is_master', False) and prof is not None:
        perms = prof.get_all_permissions()
        granted_modules = {m for m, actions in perms.items() if actions}
        kitchen_only_user = granted_modules == {'kitchen'}

    # `order__is_open` only means "waiter's running dine-in tab" — a cashier walk-in sale
    # (rung up and paid immediately at POS) is never "open" yet still needs the kitchen to
    # prepare it. Scope by "today, not yet served" instead, and only for menu-category
    # items — a retail sale (e.g. an espresso machine) has nothing for the kitchen to do.
    items = (OrderItem.objects
             .filter(order__warehouse=branch, is_void=False,
                     order__created_at__date__gte=get_business_date(),
                     product__category__is_menu_category=True)
             .exclude(order__status='void')
             .exclude(kitchen_status=OrderItem.KITCHEN_SERVED)
             .select_related('order', 'order__table', 'product')
             .order_by('order__created_at', 'id'))

    tickets = []
    tickets_by_order = {}
    for it in items:
        ticket = tickets_by_order.get(it.order_id)
        if ticket is None:
            ticket = {'order': it.order, 'items': []}
            tickets_by_order[it.order_id] = ticket
            tickets.append(ticket)
        ticket['items'].append(it)

    # One-step workflow: a ticket is either still pending or it's done — no more
    # new/preparing/ready staging. The single "تم التحضير" button on the card marks
    # every item served at once (see kds_set_order_status), which also drops it off
    # this screen since the query below excludes served items.
    for ticket in tickets:
        ticket['status'] = 'pending'
        ticket['is_cancelled'] = False

    # A waiter/cashier cancelling an item (or the whole order) AFTER it was already sent
    # to the kitchen used to just make it vanish from this screen mid-prep — the chef had
    # no idea it was cancelled, only that the card disappeared. Instead, keep showing it
    # here as its own red "ملغي" notice until the chef explicitly dismisses it (remove
    # button, or the order-number+Enter shortcut) via kds_ack_void below.
    from django.db.models import Q
    cancelled_items = (OrderItem.objects
                        .filter(order__warehouse=branch,
                                order__created_at__date__gte=get_business_date(),
                                product__category__is_menu_category=True,
                                kitchen_void_acknowledged=False)
                        .filter(Q(is_void=True) | Q(order__status='void'))
                        .exclude(kitchen_status=OrderItem.KITCHEN_SERVED)
                        .select_related('order', 'order__table', 'product')
                        .order_by('order__created_at', 'id'))

    cancelled_by_order = {}
    for it in cancelled_items:
        ticket = cancelled_by_order.get(it.order_id)
        if ticket is None:
            ticket = {'order': it.order, 'items': [], 'status': 'cancelled', 'is_cancelled': True}
            cancelled_by_order[it.order_id] = ticket
            tickets.append(ticket)
        ticket['items'].append(it)

    # A ticket with a lot of items no longer scrolls inside its own card, and the card
    # itself never grows past what fits on screen without a page scroll either — instead
    # the ticket splits across multiple same-sized cards (each labeled #<order> — جزء
    # N/M). Split purely by count (not by whether an item happens to have modifiers/a
    # note) — the card's item padding/spacing is tuned so MAX_ITEMS_PER_CARD items fit
    # regardless of content, so there's no real place left over that a complexity
    # weighting would be protecting; that only forced a split earlier than actually
    # needed whenever an item had a note.
    MAX_ITEMS_PER_CARD = 4

    split_tickets = []
    for ticket in tickets:
        items_list = ticket['items']
        chunks = [items_list[i:i + MAX_ITEMS_PER_CARD] for i in range(0, len(items_list), MAX_ITEMS_PER_CARD)]

        if len(chunks) <= 1:
            ticket['part_num'] = 1
            ticket['total_parts'] = 1
            split_tickets.append(ticket)
            continue
        for idx, chunk in enumerate(chunks, start=1):
            split_tickets.append({
                'order': ticket['order'], 'items': chunk, 'status': ticket['status'],
                'is_cancelled': ticket.get('is_cancelled', False),
                'part_num': idx, 'total_parts': len(chunks),
            })
    tickets = split_tickets

    from settings.policies import get_policy
    from django.core.paginator import Paginator

    # Real pagination — "عدد الطلبات الظاهرة قبل الحاجة للتمرير" is now literally the
    # page size: only that many tickets render at once, with page 1/2/3 controls instead
    # of one long scrolling list (this replaced an earlier "scroll only, never paginate"
    # design per a later request from the store owner).
    try:
        orders_per_page = int(get_policy('kitchen.orders_per_page') or 12)
    except (TypeError, ValueError):
        orders_per_page = 12
    paginator = Paginator(tickets, orders_per_page)
    page_number = request.GET.get('page') or 1
    try:
        page_obj = paginator.page(page_number)
    except Exception:
        page_obj = paginator.page(1)
    tickets = list(page_obj.object_list)
    # Tailwind class strings per size tier — resolved here (not in the template) since
    # Django's {% with %}/{% if %} tags can't share one {% endwith %} across separate
    # {% if %}/{% elif %}/{% else %} branches. One entry per dropdown choice (not banded
    # into 3 buckets) — banding used to make 8/12 render identically and 16/20 render
    # identically, so picking a different option from the settings page appeared to do
    # nothing for those pairs.
    # `cols` is chosen to EXACTLY divide orders_per_page (rows = orders_per_page / cols,
    # no remainder) so the grid's real capacity (rows*cols) matches the number the admin
    # picked — cols=6 for the "8" tier used to leave a half-empty 2nd row capable of
    # holding 12, so up to 12 tickets rendered with no scroll needed even though the
    # setting said 8. Within that constraint, cols is picked as high as reasonable so the
    # card still lands taller than wide (fewer rows for a given height = taller cards).
    CARD_SIZE_CLASSES = {
        4: dict(card_pad='p-5', item_pad='px-3.5 py-2', qty_size='text-base min-w-[2.5rem] px-2 py-1',
                name_size='text-base', size_size='text-xs px-2.5 py-1.5', note_size='text-sm',
                btn_pad='py-3 text-base', gap='gap-3', cols=4, card_h='436px'),
        8: dict(card_pad='p-4', item_pad='px-3 py-1', qty_size='text-sm min-w-[2.25rem] px-2 py-1',
                name_size='text-sm', size_size='text-xs px-2 py-1', note_size='text-sm',
                btn_pad='py-2.5 text-sm', gap='gap-2', cols=4, card_h='225px'),
        12: dict(card_pad='p-3.5', item_pad='px-2.5 py-1', qty_size='text-sm min-w-[2rem] px-1.5 py-0.5',
                 name_size='text-sm', size_size='text-[11px] px-2 py-1', note_size='text-xs',
                 btn_pad='py-2 text-sm', gap='gap-2', cols=6, card_h='218px'),
        16: dict(card_pad='p-3', item_pad='px-2 py-1', qty_size='text-xs min-w-[1.875rem] px-1.5 py-0.5',
                 name_size='text-xs', size_size='text-[11px] px-1.5 py-0.5', note_size='text-xs',
                 btn_pad='py-1.5 text-xs', gap='gap-1.5', cols=8, card_h='218px'),
        20: dict(card_pad='p-2.5', item_pad='px-2 py-0.5', qty_size='text-xs min-w-[1.75rem] px-1 py-0.5',
                 name_size='text-xs', size_size='text-[10px] px-1.5 py-0.5', note_size='text-[11px]',
                 btn_pad='py-1.5 text-xs', gap='gap-1.5', cols=10, card_h='218px'),
    }
    card_size = CARD_SIZE_CLASSES.get(orders_per_page) or min(
        CARD_SIZE_CLASSES.items(), key=lambda kv: abs(kv[0] - orders_per_page))[1]

    return render(request, 'restaurant/kds.html', {
        'branch': branch, 'tickets': tickets, 'cs': card_size, 'orders_per_page': orders_per_page,
        'page_obj': page_obj, 'paginator': paginator, 'kitchen_only_user': kitchen_only_user,
    })


@login_required
def kitchen_ticket_preview(request, order_id):
    """Browser-printable ticket for one order (window.print() fallback) — for stations
    with no printer_target wired up yet, or a manual reprint of the whole check.

    ?items=1,2,3 restricts the ticket to just those lines. That is what the waiter screen
    passes after sending, because a second round on the same table must produce a ticket
    for the coffee that was just added — NOT for the tea that went to the kitchen twenty
    minutes ago and is already on the customer's table. Without the parameter the whole
    check is printed, which is what a manual reprint wants.

    A line may also carry a quantity, as ?items=7:2 — "two more of line 7". Editing a
    cashier invoice can raise an existing line from 1 to 3, and the kitchen needs to make
    the two extra, not all three; the id alone cannot say that.

    Open to anyone who can take an order, not just kitchen staff. This page is a printed
    artifact of the sale the person just made — it is the second half of "confirm the
    order", reached automatically by the print chain. Gating it on 'kitchen.view' meant
    every real cashier and waiter (who hold 'pos' and 'waiter', never 'kitchen') hit a 403
    the instant they confirmed a sale, so neither the ticket NOR the invoice ahead of it
    in the chain ever printed. Only the owner and the kitchen screen accounts could print
    at all, which is why it looked fine in testing.
    """
    if not any(has_permission(request.user, module, 'view')
               for module in ('kitchen', 'pos', 'sales', 'waiter', 'cashier', 'delivery')):
        raise PermissionDenied('لا تمتلك صلاحية عرض تذكرة المطبخ.')

    order = get_object_or_404(Order, pk=order_id)
    items = order.items.filter(is_void=False).select_related('product')

    requested = (request.GET.get('items') or '').strip()
    if requested:
        wanted = {}
        for part in requested.split(','):
            piece, _, qty = part.strip().partition(':')
            if not piece.isdigit():
                continue
            wanted[int(piece)] = qty.strip() or None

        if wanted:
            items = list(items.filter(pk__in=wanted.keys()))
            for item in items:
                override = wanted.get(item.pk)
                if override:
                    try:
                        # In memory only — the check itself still holds the real quantity.
                        item.quantity = Decimal(override)
                    except (InvalidOperation, TypeError):
                        pass
    return render(request, 'restaurant/kitchen_ticket.html', {
        'order': order, 'items': items,
        'station': {'name': 'تذكرة المطبخ'},
    })


def _deduct_recipe_for_item(item, user):
    """Consume a ready item's recipe ingredients — called the moment the kitchen marks
    it "جاهز", not when it was originally ordered (see _add_items_to_order /
    sales.services.issue_cart_items, which deliberately no longer do this). Idempotent
    via recipe_deducted, since kds_set_status/kds_set_order_status can re-fire "ready"
    on an item that's already been deducted (e.g. toggled back to preparing and forward
    again) without double-consuming its ingredients.
    """
    if item.recipe_deducted or item.is_void or not item.product_id or not item.order.warehouse_id:
        return
    from sales.services import _deduct_recipe
    recipe = Recipe.for_product(item.product, size_id=item.variant.size_id if item.variant_id else None)
    if recipe:
        _deduct_recipe(recipe, item.quantity, item.order.warehouse, user, item.order, item.product.name)

    # Selected أضافات can carry their own recipe too (e.g. "شوت إضافي" consumes an extra
    # shot of coffee beans) — deducted alongside the base product's, same trigger point
    # (kitchen-ready) and same idempotency guard (recipe_deducted below covers both).
    # item.modifiers is the cart snapshot saved at order time (sales/services.py
    # issue_cart_items) — each entry only has a modifier `id` if it was picked through a
    # picker built after this feature shipped; older/legacy entries without an id are
    # silently skipped rather than erroring.
    for mod in (item.modifiers or []):
        mod_id = mod.get('id') if isinstance(mod, dict) else None
        if not mod_id:
            continue
        mod_recipe = Recipe.for_modifier(mod_id)
        if mod_recipe:
            _deduct_recipe(mod_recipe, item.quantity, item.order.warehouse, user, item.order,
                           f"{item.product.name} — {mod.get('option', '')}")

    item.recipe_deducted = True
    item.save(update_fields=['recipe_deducted'])


@login_required
@require_permission('kitchen', 'edit')
@require_POST
def kds_set_status(request, item_id):
    item = get_object_or_404(OrderItem, pk=item_id)
    new_status = request.POST.get('status') or (json.loads(request.body or b'{}').get('status') if request.body else None)
    valid = dict(OrderItem.KITCHEN_STATUS_CHOICES)
    if new_status not in valid:
        return JsonResponse({'status': 'error', 'message': 'حالة غير صالحة'}, status=400)

    item.kitchen_status = new_status
    item.save(update_fields=['kitchen_status'])

    if new_status == OrderItem.KITCHEN_READY:
        _deduct_recipe_for_item(item, request.user)

    if item.order.warehouse_id:
        push_event('kds', item.order.warehouse_id, {
            'event': 'item_status', 'item_id': item.id, 'status': new_status,
        })

    return JsonResponse({'status': 'ok'})


@login_required
@require_permission('kitchen', 'edit')
@require_POST
def kds_set_order_status(request, order_id):
    """Advance every non-void, non-served item of a ticket together — the KDS screen
    groups a table's items into one card, so one button preps/readies the whole order.
    """
    order = get_object_or_404(Order, pk=order_id)
    new_status = request.POST.get('status') or (json.loads(request.body or b'{}').get('status') if request.body else None)
    valid = dict(OrderItem.KITCHEN_STATUS_CHOICES)
    if new_status not in valid:
        return JsonResponse({'status': 'error', 'message': 'حالة غير صالحة'}, status=400)

    # Captured BEFORE mutating anything below — used to tell "this call just finished
    # the order" apart from "the order was already finished and this call changed
    # nothing" (e.g. a double-click, or the same order appearing on more than one
    # per-station KDS ticket and getting marked done from each one). Without this, every
    # redundant call would re-push the waiter notification for an order that was
    # already ready, which is exactly why it was showing up twice.
    was_already_ready = order.kitchen_status in (Order.PREP_READY, Order.PREP_DELIVERED)

    items_qs = order.items.filter(is_void=False).exclude(kitchen_status=OrderItem.KITCHEN_SERVED)
    if new_status in (OrderItem.KITCHEN_READY, OrderItem.KITCHEN_SERVED):
        # Per-item save (not a bulk .update()) so each one can deduct its own recipe.
        # The KDS screen is now a single "تم التحضير" button that jumps straight from
        # new → served (no separate "ready" step anymore) — recipe ingredients still
        # need deducting right here, or they'd never get deducted at all.
        for item in items_qs.select_related('product', 'variant'):
            item.kitchen_status = new_status
            item.save(update_fields=['kitchen_status'])
            _deduct_recipe_for_item(item, request.user)
    else:
        items_qs.update(kitchen_status=new_status)

    if order.warehouse_id:
        push_event('kds', order.warehouse_id, {
            'event': 'order_items_status', 'order_id': order.id, 'status': new_status,
        })

        # The KDS screen (this view) and the waiter's table screen/grid track kitchen
        # progress in two SEPARATE fields — OrderItem.kitchen_status (per line, what
        # this view sets above) and Order.kitchen_status (ticket-wide, what the waiter
        # screen/table grid reads). Nothing synced them before, so a kitchen finishing a
        # table's order here never showed up for the waiter at all. Mirror the
        # ticket-wide status onto Order.kitchen_status the moment every item is served,
        # and notify the waiter exactly like cashier_set_order_status already does for
        # its own (separate, less-used) queue.
        if (new_status == OrderItem.KITCHEN_SERVED and not was_already_ready
                and not order.items.filter(is_void=False).exclude(
                    kitchen_status=OrderItem.KITCHEN_SERVED).exists()):
            from django.utils import timezone as _tz
            # A cashier/counter sale (submit_order_ajax) is paid in full at checkout and
            # is never opened as a tab at all (is_open=False from creation) — unlike a
            # waiter/table order, which opens a tab (is_open=True) that only closes later
            # via close_check. For an already-paid order there's no future close_check
            # call coming that would ever bump it to PREP_DELIVERED, so "الطلبات الواردة"
            # would otherwise show it stuck at "جاهز" forever, needing a separate manual
            # "تم التسليم" click on cashier_dashboard even though it was already paid.
            # Waiter/table orders still stop at PREP_READY and wait for the real payment.
            if order.is_open:
                order.kitchen_status = Order.PREP_READY
                order.ready_at = _tz.now()
                order.save(update_fields=['kitchen_status', 'ready_at'])
            else:
                order.kitchen_status = Order.PREP_DELIVERED
                order.ready_at = _tz.now()
                order.delivered_at = _tz.now()
                order.save(update_fields=['kitchen_status', 'ready_at', 'delivered_at'])
            push_event('cashier', order.warehouse_id, {
                'event': 'order_status', 'order_id': order.id, 'status': order.kitchen_status,
            })
            push_event('waiter', order.warehouse_id, {
                'event': 'order_ready', 'order_id': order.id, 'display_number': order.display_number,
                'table': order.table.number if order.table_id else None,
                'table_id': order.table_id,
            })

    return JsonResponse({'status': 'ok'})


@login_required
@require_permission('kitchen', 'edit')
@require_POST
def kds_ack_void(request, order_id):
    """Dismiss a ticket's red "ملغي" cancellation notice from the KDS screen — called
    when the chef taps its remove button, or types its order number + Enter (see
    kds.html). Marks every voided item of this order as acknowledged so kds_view's
    cancelled-items query stops surfacing it; doesn't touch is_void/order.status.
    """
    from django.db.models import Q
    order = get_object_or_404(Order, pk=order_id)
    updated = order.items.filter(
        Q(is_void=True) | Q(order__status='void'),
        kitchen_void_acknowledged=False,
    ).update(kitchen_void_acknowledged=True)

    if order.warehouse_id:
        push_event('kds', order.warehouse_id, {
            'event': 'order_void_acked', 'order_id': order.id,
        })

    return JsonResponse({'status': 'ok', 'updated': updated})


# ─────────────────────────────────────────────
#  DELIVERY
# ─────────────────────────────────────────────

def _delivery_orders_payload(branch):
    """Today's delivery orders for the branch, serialized for the tabbed dashboard
    (All/Assigned/Unassigned) and its websocket-driven incremental refresh."""
    from django.utils import timezone
    from financial.models import get_business_date

    orders = (Order.objects
              .filter(warehouse=branch, order_type=Order.ORDER_TYPE_DELIVERY,
                      created_at__date__gte=get_business_date())
              .exclude(status='void')
              .select_related('driver', 'customer')
              .order_by('-created_at'))

    payload = []
    for o in orders:
        payload.append({
            'id': o.id,
            'display_number': o.display_number,
            'customer_name': str(o.customer) if o.customer_id else '—',
            'address': o.shipping_address or (o.customer.address if o.customer_id else '') or '',
            'total_amount': float(o.total_amount),
            'delivery_cost': float(o.delivery_cost or 0),
            'outstanding': float(max(Decimal('0'), Decimal(str(o.total_amount)) - Decimal(str(o.received_amount or 0)))),
            'driver_id': o.driver_id,
            'driver_name': o.driver.name if o.driver_id else None,
            'driver_assigned_at': o.driver_assigned_at.isoformat() if o.driver_assigned_at else None,
            'is_completed': bool(o.driver_settled_at),
        })
    return payload


def _delivery_drivers_payload(branch):
    drivers = Driver.objects.filter(branch=branch, is_active=True)
    return [{'id': d.id, 'name': d.name, 'phone': d.phone, 'owed': float(d.owed_today())} for d in drivers]


@login_required
@require_permission('delivery', 'view')
def delivery_dashboard(request):
    branch, _ = _active_branch(request)
    if not branch:
        messages.error(request, "لا يوجد فرع نشط متاح لك.")
        return redirect('dashboard')

    drivers = list(Driver.objects.filter(branch=branch, is_active=True))
    for d in drivers:
        d.owed = d.owed_today()

    return render(request, 'restaurant/delivery.html', {
        'branch': branch, 'drivers': drivers,
        'orders_json': json.dumps(_delivery_orders_payload(branch)),
        'drivers_json': json.dumps(_delivery_drivers_payload(branch)),
    })


@login_required
@require_permission('delivery', 'view')
def delivery_orders_feed(request):
    """JSON feed backing the dashboard's websocket-triggered incremental refresh (no
    full page reload, so running timers on other cards don't restart). Includes both
    orders and drivers (with their live owed balance) since assigning/settling an
    order or clearing a driver's account can change either."""
    branch, _ = _active_branch(request)
    if not branch:
        return JsonResponse({'orders': [], 'drivers': []})
    return JsonResponse({
        'orders': _delivery_orders_payload(branch),
        'drivers': _delivery_drivers_payload(branch),
    })


@login_required
@require_permission('delivery', 'edit')
@require_POST
def assign_driver(request, order_id):
    from django.utils import timezone

    order = get_object_or_404(Order, pk=order_id)
    driver_id = request.POST.get('driver_id')
    driver = get_object_or_404(Driver, pk=driver_id)
    order.driver = driver
    order.order_type = Order.ORDER_TYPE_DELIVERY
    order.driver_assigned_at = timezone.now()
    order.save(update_fields=['driver', 'order_type', 'driver_assigned_at'])

    if order.warehouse_id:
        push_event('delivery', order.warehouse_id, {
            'event': 'order_assigned', 'order_id': order.id, 'driver_id': driver.id,
            'driver_assigned_at': order.driver_assigned_at.isoformat(),
        })
    return JsonResponse({
        'status': 'ok',
        'print_url': reverse('restaurant:delivery_check_preview', args=[order.id]),
    })


@login_required
@require_permission('delivery', 'view')
def delivery_check_preview(request, order_id):
    """Browser-printable handoff check for the flyer: order id, customer name/phone/
    address, and the item list — printed the moment a driver is assigned."""
    order = get_object_or_404(Order, pk=order_id)
    items = order.items.filter(is_void=False).select_related('product')
    return render(request, 'restaurant/delivery_check.html', {'order': order, 'items': items})


@login_required
@require_permission('delivery', 'edit')
@require_POST
def driver_return_settle(request, order_id):
    """Driver came back: mark delivered, and open a CashCustody for the cash they collected.

    Cash-on-delivery orders are typically created unpaid (order.cash_paid == 0 — the
    payment doesn't exist yet at order time, only once the driver actually collects it
    at the door). But a delivery order can also have been paid in full up front (card/
    wallet at POS, no COD) — in that case there's nothing left for the flyer to collect,
    and crediting them here anyway would double the customer's payment on record.

    So the amount actually collected at the door is capped at the order's outstanding
    balance (total - what's already been received), never blindly re-added on top of an
    already-settled order. Of whatever was actually collected, the flyer keeps
    delivery_cost as their own earning — only the remainder is money they owe back to
    the owner (the CashCustody amount).
    """
    order = get_object_or_404(Order, pk=order_id)
    if not order.driver_id:
        return JsonResponse({'status': 'error', 'message': 'لا يوجد طيار مرتبط بهذا الطلب'}, status=400)

    outstanding = Decimal(str(order.total_amount)) - Decimal(str(order.received_amount or 0))
    if outstanding < 0:
        outstanding = Decimal('0')

    collected_raw = request.POST.get('collected_amount')
    if collected_raw not in (None, ''):
        try:
            collected = Decimal(str(collected_raw))
        except Exception:
            return JsonResponse({'status': 'error', 'message': 'مبلغ غير صالح'}, status=400)
    else:
        collected = outstanding
    # Can never collect more from the customer than what's actually still owed on the
    # invoice — this is the guard that prevents double-counting a prepaid order.
    if collected > outstanding:
        collected = outstanding
    if collected < 0:
        collected = Decimal('0')

    owed_to_owner = collected - Decimal(str(order.delivery_cost or 0))
    if owed_to_owner < 0:
        owed_to_owner = Decimal('0')

    custody = None
    if owed_to_owner > 0:
        custody = CashCustody.objects.create(
            branch=order.warehouse, kind=CashCustody.KIND_DRIVER,
            holder_name=order.driver.name, driver=order.driver,
            amount=owed_to_owner, created_by=request.user,
        )
        custody.orders.add(order)

    # Mark the order paid/complete now that the driver has actually collected the money
    # (for COD orders this is the first time any payment exists on the order at all).
    # Deliberately does NOT call record_sale_transaction()/post a CASH_DRAWER Transaction
    # here — the cash is physically with the driver, not in the drawer yet. It only hits
    # CASH_DRAWER once via CashCustody.settle() when the driver hands it over to the
    # cashier. Posting it here too would double-count that cash on top of the settle
    # deposit. The order's revenue was already posted to the journal (as an AR debit) by
    # post_sale() when it was first created unpaid — CashCustody.settle()'s DEPOSIT
    # transaction now clears that AR leg via post_cash_transaction (financial/posting.py),
    # so the journal/VAT/income-statement do end up reflecting it, just at settlement time.
    from django.utils import timezone

    order.cash_paid = (order.cash_paid or Decimal('0')) + collected
    order.received_amount = (order.received_amount or Decimal('0')) + collected
    order.is_completed = True
    order.driver_settled_at = timezone.now()
    order.save(update_fields=['cash_paid', 'received_amount', 'is_completed', 'driver_settled_at'])

    if order.warehouse_id:
        push_event('delivery', order.warehouse_id, {
            'event': 'order_returned', 'order_id': order.id,
            'custody_id': custody.id if custody else None,
        })

    return JsonResponse({'status': 'ok', 'custody_id': custody.id if custody else None})


@login_required
@require_permission('financial', 'edit')
@require_POST
def driver_account_settle(request, driver_id):
    """"تخليص حساب" / partial payment from the delivery dashboard's driver header.

    Settles the driver's held custodies (oldest first) up to `amount`. Omit `amount`
    (or send it >= what's owed) for a full "تخليص حساب" — every held custody is
    settled and the driver's owed balance drops to zero. A smaller amount only
    settles that much: it fully settles as many of the oldest custodies as it covers,
    then splits the next one into a settled portion (this payment) and a remaining
    held portion (still owed), so the balance is reduced by exactly `amount` rather
    than only in whole-custody increments.

    Scoped to TODAY's held custodies only, matching Driver.owed_today() — the exact
    figure shown on the driver's card/modal ("معاه اليوم"). Settling used to sweep
    every held custody regardless of age, so an old un-settled delivery from days/weeks
    earlier (one the cashier had simply forgotten about) got silently bundled into
    "تخليص حساب" on top of the amount actually shown, adding far more cash to the
    drawer than the cashier saw on screen and expected. Older un-settled custodies are
    left untouched here and need a separate, explicit reconciliation.
    """
    driver = get_object_or_404(Driver, pk=driver_id)
    shift = get_active_shift()
    from financial.models import get_business_date
    held = list(CashCustody.objects.filter(
        driver=driver, status=CashCustody.STATUS_HELD, created_at__date__gte=get_business_date(),
    ).order_by('created_at'))
    owed = sum((c.amount for c in held), Decimal('0'))

    amount_raw = request.POST.get('amount')
    if amount_raw not in (None, ''):
        try:
            amount = Decimal(str(amount_raw))
        except Exception:
            return JsonResponse({'status': 'error', 'message': 'مبلغ غير صالح'}, status=400)
    else:
        amount = owed

    if amount <= 0:
        return JsonResponse({'status': 'error', 'message': 'المبلغ يجب أن يكون أكبر من صفر'}, status=400)
    if amount > owed:
        amount = owed

    remaining = amount
    try:
        with db_transaction.atomic():
            for custody in held:
                if remaining <= 0:
                    break
                if custody.amount <= remaining:
                    remaining -= custody.amount
                    custody.settle(settled_by=request.user, shift=shift)
                else:
                    paid_portion = CashCustody.objects.create(
                        branch=custody.branch, kind=custody.kind, holder_name=custody.holder_name,
                        driver=custody.driver, amount=remaining, created_by=request.user,
                        note=f"دفعة جزئية من الوديعة #{custody.id}",
                    )
                    paid_portion.orders.set(custody.orders.all())
                    paid_portion.settle(settled_by=request.user, shift=shift)
                    custody.amount = custody.amount - remaining
                    custody.save(update_fields=['amount'])
                    remaining = Decimal('0')
    except ValueError as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=400)

    return JsonResponse({'status': 'ok', 'settled_amount': float(amount), 'owed_after': float(driver.owed_today())})


# ─────────────────────────────────────────────
#  CASH CUSTODY (وديعة) — settle to cashier drawer
# ─────────────────────────────────────────────

@login_required
@require_permission('financial', 'view')
def custody_list(request):
    branch, _ = _active_branch(request)
    custodies = CashCustody.objects.filter(branch=branch).select_related('driver') if branch else CashCustody.objects.none()
    return render(request, 'restaurant/custody_list.html', {'branch': branch, 'custodies': custodies})


@login_required
@require_permission('financial', 'view')
def reconciliation_report(request):
    """Unified daily جرد: cash in / visa in / who's still holding a وديعة — one screen
    instead of stitching together the shift X-report and the custody list separately.
    """
    from datetime import datetime as _dt

    from financial.reports import daily_summary

    branch, _ = _active_branch(request)
    day_str = request.GET.get('day')
    if day_str:
        try:
            day = _dt.strptime(day_str, '%Y-%m-%d').date()
        except ValueError:
            day = None
    else:
        day = None
    if day is None:
        from financial.models import get_business_date
        day = get_business_date()

    summary = daily_summary(day)

    custody_qs = CashCustody.objects.filter(created_at__date=day)
    if branch:
        custody_qs = custody_qs.filter(branch=branch)
    held = custody_qs.filter(status=CashCustody.STATUS_HELD).select_related('driver')
    settled = custody_qs.filter(status=CashCustody.STATUS_SETTLED).select_related('driver')
    held_total = sum((c.amount for c in held), Decimal('0'))
    settled_total = sum((c.amount for c in settled), Decimal('0'))

    return render(request, 'restaurant/reconciliation_report.html', {
        'branch': branch,
        'day': day,
        'summary': summary,
        'held': held,
        'settled': settled,
        'held_total': held_total,
        'settled_total': settled_total,
    })


@login_required
@require_permission('financial', 'edit')
@require_POST
def custody_settle(request, custody_id):
    custody = get_object_or_404(CashCustody, pk=custody_id)
    shift = get_active_shift()
    try:
        custody.settle(settled_by=request.user, shift=shift)
    except ValueError as e:
        return JsonResponse({'status': 'error', 'message': str(e)}, status=400)
    return JsonResponse({'status': 'ok'})


# ─────────────────────────────────────────────
#  Check close type (Cash / Visa / CL)
# ─────────────────────────────────────────────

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
def mark_order_delivered(request, order_id):
    """"استلمت الطلب" — a waiter acknowledging they've picked up a kitchen-ready order
    from the pass. Order.kitchen_status otherwise sits at PREP_READY forever once the
    kitchen sets it (there was previously no "waiter picked it up" step anywhere in the
    app), which is exactly how the ready-order banner list on the tables screen ends up
    silently piling up real orders indefinitely — see waiter_table_map's ready_orders
    query. Same permission gate as close_check/split_order_pay (waiter:edit) since this
    is a normal part of running a ticket, not a kitchen-side or admin action.
    """
    from django.utils import timezone as _tz
    order = get_object_or_404(Order, pk=order_id)
    if order.kitchen_status != Order.PREP_READY:
        return JsonResponse({'status': 'error', 'message': 'الطلب ليس في حالة "جاهز" حالياً'}, status=400)

    order.kitchen_status = Order.PREP_DELIVERED
    order.delivered_at = _tz.now()
    order.save(update_fields=['kitchen_status', 'delivered_at'])

    if order.warehouse_id:
        push_event('cashier', order.warehouse_id, {
            'event': 'order_status', 'order_id': order.id, 'status': Order.PREP_DELIVERED,
        })
        push_event('waiter', order.warehouse_id, {
            'event': 'order_delivered', 'order_id': order.id, 'table_id': order.table_id,
        })

    return JsonResponse({'status': 'ok'})


@login_required
@require_permission('waiter', 'edit')
@require_POST
def free_table(request, table_id):
    """Manually free a table that was marked busy by a cashier ringing up a dine-in
    order at POS and paying in full immediately — that flow has no "open tab" to close
    (payment already posted at checkout, see sales.views.submit_order_ajax), so there's
    nothing for close_check to do. Refuses to touch a table that still has a genuine open
    tab (table.open_order) — that one must go through close_check so payment is recorded.
    """
    table = get_object_or_404(Table, pk=table_id)
    if table.open_order:
        return JsonResponse({'status': 'error', 'message': 'الترابيزة عليها شيك مفتوح — يجب إقفاله أولاً'}, status=400)
    table.status = Table.STATUS_FREE
    table.save(update_fields=['status'])
    if table.branch_id:
        push_event('waiter', table.branch_id, {
            'event': 'table_status', 'table_id': table.id, 'status': Table.STATUS_FREE,
        })
    return JsonResponse({'status': 'ok'})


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
#  Reports: sales per waiter / per driver EOD owed
# ─────────────────────────────────────────────

@login_required
@require_permission('financial', 'view')
def waiter_sales_report(request):
    """Sales per waiter for a period (today/yesterday/week/month/all/custom) — same
    period-filter convention as product_sales_report. Picking a single specific day
    (today/yesterday/a one-day custom range) also lists that day's own shifts, so a
    manager can narrow further to one shift within it — a multi-day range has no single
    "day" to list shifts for, so the shift picker is empty/hidden then.
    """
    from datetime import timedelta
    from decimal import Decimal
    from django.contrib.auth.models import User
    from django.db.models import Sum, Count, Q, F
    from django.db.models.functions import Coalesce
    from django.utils import timezone
    from financial.models import DailyShift, get_business_date

    branch, _ = _active_branch(request)
    today = get_business_date()
    # Defaults to "كل الفترة" (all-time), not "اليوم" — this report has always been an
    # overall waiter-performance leaderboard (not a daily one), and defaulting to today
    # would make it look broken/empty the moment someone opens it on a slow day.
    period = request.GET.get('period', 'all')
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
            period = 'all'
    else:
        period = 'all'
        date_from = date_to = None

    # "الويتر" هنا = صاحب الأوردر الفعلي، سواء كان ويتر حقيقي (Order.waiter) أو كاشير
    # سجّل بيع مباشر من شاشة الكاشير (لا waiter عنده، بس Order.user هو الكاشير نفسه) —
    # يعني الكاشير بيتحسب "ويتر" في التقرير ده وتظهر مبيعاته بنفس الطريقة. لأوردر
    # الويتر الحقيقي user وwaiter نفس الشخص أصلاً، فـ COALESCE مش بيغيّر حاجة هناك.
    orders_all = Order.objects.filter(Q(waiter__isnull=False) | Q(user__isnull=False))
    if branch:
        orders_all = orders_all.filter(warehouse=branch)
    if date_from:
        orders_all = orders_all.filter(created_at__date__gte=date_from)
    if date_to:
        orders_all = orders_all.filter(created_at__date__lte=date_to)

    shift_id = request.GET.get('shift')
    if shift_id:
        orders_all = orders_all.filter(shift_id=shift_id)
    # Only a single, specific day has a meaningful "shifts of that day" list — a
    # week/month/all-time range spans many days' worth of shifts, which wouldn't narrow
    # anything down usefully.
    if date_from and date_to and date_from == date_to:
        today_shifts = DailyShift.objects.filter(
            start_time__date=date_from
        ).select_related('employee').order_by('start_time')
    else:
        today_shifts = DailyShift.objects.none()

    staffed = orders_all.exclude(status='void').annotate(staff_id=Coalesce('waiter_id', 'user_id'))
    rows = (staffed.values('staff_id')
            .annotate(total_sales=Sum('total_amount'), orders_count=Count('id'),
                      completed_orders=Count('id', filter=Q(is_completed=True)))
            .order_by('-total_sales'))

    # Voided orders aren't in `rows` at all (excluded above) — count them separately per
    # staff member so a manager can see "أحمد: 25 طلب، منهم 2 ملغى" instead of the void
    # simply vanishing from the report with no trace.
    # A table-to-table merge (move_order_table) also voids the emptied-out source order
    # for bookkeeping — that is not a cancellation, so it must not inflate this count.
    voided_qs = (orders_all.filter(status='void')
                 .exclude(void_reason__startswith=Order.MERGE_VOID_REASON_PREFIX)
                 .annotate(staff_id=Coalesce('waiter_id', 'user_id'))
                 .values('staff_id').annotate(c=Count('id')))
    voided_counts = {v['staff_id']: v['c'] for v in voided_qs}

    staff_map = {u.id: u for u in User.objects.filter(id__in=[r['staff_id'] for r in rows if r['staff_id']])}
    for r in rows:
        staff = staff_map.get(r['staff_id'])
        r['waiter__id'] = r['staff_id']
        r['waiter__username'] = staff.username if staff else ''
        r['waiter__first_name'] = staff.first_name if staff else ''
        r['waiter__last_name'] = staff.last_name if staff else ''
        # SQLite's SUM() does its arithmetic in floating point internally, so a single
        # order's total (e.g. 226.80) can come back as 226.800000000004 once it's passed
        # through Sum() — quantize immediately or those noise digits print verbatim.
        r['total_sales'] = Decimal(str(r['total_sales'] or 0)).quantize(Decimal('0.01'))
        r['avg_order_value'] = (r['total_sales'] / r['orders_count']).quantize(Decimal('0.01')) if r['orders_count'] else Decimal('0.00')
        r['voided_count'] = voided_counts.get(r['staff_id'], 0)
    return render(request, 'restaurant/waiter_sales_report.html', {
        'branch': branch, 'rows': rows, 'period': period,
        'date_from': date_from, 'date_to': date_to,
        'today_shifts': today_shifts, 'selected_shift': int(shift_id) if shift_id else None,
    })


@login_required
@require_permission('financial', 'view')
def waiter_sales_detail(request, waiter_id):
    """Per-product breakdown for one waiter — "قهوة: 12 كوب، عصير برتقال: 6 أكواب...".
    Drill-down from waiter_sales_report, same period filter as product_sales_report.
    """
    from datetime import timedelta

    from django.contrib.auth.models import User
    from django.db.models import Sum, Q
    from django.utils import timezone

    waiter = get_object_or_404(User, pk=waiter_id)
    branch, _ = _active_branch(request)

    from financial.models import DailyShift, get_business_date
    today = get_business_date()
    period = request.GET.get('period', 'all')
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
            period = 'all'
    else:
        period = 'all'
        date_from = date_to = None

    shift_id = request.GET.get('shift')
    if date_from and date_to and date_from == date_to:
        today_shifts = DailyShift.objects.filter(
            start_time__date=date_from
        ).select_related('employee').order_by('start_time')
    else:
        today_shifts = DailyShift.objects.none()

    # Matches waiter_sales_report's own "الكاشير = ويتر" treatment: a POS sale rung up
    # directly by this person has no Order.waiter, only Order.user.
    items = (OrderItem.objects
             .filter(Q(order__waiter=waiter) | Q(order__waiter__isnull=True, order__user=waiter),
                     is_void=False)
             .exclude(order__status='void')
             .select_related('product', 'variant__size'))
    if branch:
        items = items.filter(order__warehouse=branch)
    if date_from:
        items = items.filter(order__created_at__date__gte=date_from)
    if date_to:
        items = items.filter(order__created_at__date__lte=date_to)
    if shift_id:
        items = items.filter(order__shift_id=shift_id)

    # Group by (product, variant/size) so each size appears as its own row.
    rows_by_key = {}
    for it in items:
        if not it.product_id:
            continue
        size_label = it.variant.label if it.variant_id else ''
        key = (it.product_id, it.variant_id)
        row = rows_by_key.setdefault(key, {
            'product': it.product,
            'size_label': size_label,
            'quantity': Decimal('0'),
            'revenue': Decimal('0'),
        })
        row['quantity'] += it.quantity
        row['revenue'] += it.subtotal
    rows = sorted(rows_by_key.values(), key=lambda r: r['revenue'], reverse=True)

    return render(request, 'restaurant/waiter_sales_detail.html', {
        'branch': branch, 'waiter': waiter, 'rows': rows, 'period': period,
        'date_from': date_from, 'date_to': date_to,
        'today_shifts': today_shifts, 'selected_shift': int(shift_id) if shift_id else None,
    })


@login_required
@require_permission('financial', 'view')
def waiter_orders_detail(request, waiter_id):
    """Per-order breakdown for one waiter — one row per invoice (not per product, see
    waiter_sales_detail) so a manager can see exactly which orders/tables/times make up
    the totals on waiter_sales_report, including how many chairs each order's table had
    at the time this report is viewed (Table.seats is live, not a per-order snapshot).
    Same period filter convention as waiter_sales_detail/product_sales_report.
    """
    from datetime import timedelta

    from django.contrib.auth.models import User
    from django.db.models import Q
    from django.utils import timezone

    waiter = get_object_or_404(User, pk=waiter_id)
    branch, _ = _active_branch(request)

    from financial.models import DailyShift, get_business_date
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
    elif period == 'all':
        date_from = date_to = None
    else:
        period = 'today'
        date_from = date_to = today

    shift_id = request.GET.get('shift')
    if date_from and date_to and date_from == date_to:
        today_shifts = DailyShift.objects.filter(
            start_time__date=date_from
        ).select_related('employee').order_by('start_time')
    else:
        today_shifts = DailyShift.objects.none()

    # Matches waiter_sales_report's "الكاشير = ويتر" treatment (see waiter_sales_detail).
    orders = (Order.objects.filter(Q(waiter=waiter) | Q(waiter__isnull=True, user=waiter))
              .exclude(status='void')
              .select_related('table', 'customer')
              .order_by('-created_at'))
    if branch:
        orders = orders.filter(warehouse=branch)
    if date_from:
        orders = orders.filter(created_at__date__gte=date_from)
    if date_to:
        orders = orders.filter(created_at__date__lte=date_to)
    if shift_id:
        orders = orders.filter(shift_id=shift_id)

    return render(request, 'restaurant/waiter_orders_detail.html', {
        'branch': branch, 'waiter': waiter, 'orders': orders, 'period': period,
        'date_from': date_from, 'date_to': date_to,
        'today_shifts': today_shifts, 'selected_shift': int(shift_id) if shift_id else None,
    })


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
    if branch:
        items = items.filter(order__warehouse=branch)
    if date_from:
        items = items.filter(order__created_at__date__gte=date_from)
    if date_to:
        items = items.filter(order__created_at__date__lte=date_to)
    if shift_id:
        items = items.filter(order__shift_id=shift_id)

    # Group by (product, variant/size) — size is a primary dimension in reporting.
    rows_by_key = {}
    for it in items:
        if not it.product_id:
            continue
        size_label = it.variant.label if it.variant_id else ''
        key = (it.product_id, it.variant_id)
        row = rows_by_key.setdefault(key, {
            'product': it.product,
            'size_label': size_label,
            'quantity': Decimal('0'),
            'revenue': Decimal('0'),
        })
        row['quantity'] += it.quantity
        row['revenue'] += it.subtotal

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
def driver_owed_report(request):
    branch, _ = _active_branch(request)
    drivers = Driver.objects.filter(branch=branch, is_active=True) if branch else Driver.objects.none()
    rows = [{'driver': d, 'owed': d.owed_today()} for d in drivers]
    return render(request, 'restaurant/driver_owed_report.html', {'branch': branch, 'rows': rows})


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
    rows = []
    for cat in categories:
        cat_items = items.filter(product__category=cat)
        # subtotal (quantity * price) computed per-row in Python — Sum('price') alone
        # would ignore quantity and Django can't multiply two annotated fields here
        # without an extra annotate() pass, so this stays simple.
        revenue = sum((it.subtotal for it in cat_items), Decimal('0'))
        qty = sum((it.quantity for it in cat_items), Decimal('0'))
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
                messages.success(request, "تم إلغاء الوصفة — الصنف هيتباع من غير خصم أي خامة من المخزون.")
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
    elif screen == 'delivery':
        rows = list(Order.objects.filter(
            warehouse=branch, created_at__gte=since,
            order_type=Order.ORDER_TYPE_DELIVERY,
        ).order_by('id').values_list('id', 'kitchen_status', 'driver_id', 'is_open'))
    else:
        return JsonResponse({'token': ''})

    token = hashlib.md5(repr(rows).encode('utf-8')).hexdigest()
    cache.set(cache_key, token, 2)
    return JsonResponse({'token': token})

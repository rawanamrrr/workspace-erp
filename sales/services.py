"""
sales/services.py — shared order logic (Phase 2.2).

Both POS checkout (submit_order_ajax) and invoice edit (edit_order_ajax) used to carry
their own near-identical copies of "issue stock for each line" and "compute discount +
total". They had already drifted apart (e.g. edit clamped totals to zero). Centralising them here gives ONE validated path, so create and edit can
never disagree again, and the future REST/mobile layer reuses the same code.

These functions assume they run inside an open transaction.atomic() block (the callers
provide it) and that the Order row already exists (items need order_id).
"""
from decimal import Decimal

from django.db import transaction as db_transaction

from products.models import Product
from products.inventory_services import issue_stock, available_quantity
from .models import OrderItem


def cart_product_id(line):
    """The product a cart line refers to, whichever key the caller used.

    The cashier screen sends 'product_id' when creating an invoice and 'id' when editing
    one — two names for the same thing in the same screen. Most readers already coped by
    trying both, but not all of them: the edit path's stock pre-check took line['id']
    outright and raised a bare KeyError('id') on anything that used the other spelling,
    surfacing to the cashier as "خطأ: 'id'" on a sale they had already taken payment for.

    One definition, used everywhere, so the two spellings can never disagree again. New
    code should send 'product_id'; 'id' stays accepted because saved drafts and any POS
    page a browser still has cached are full of it.
    """
    if not isinstance(line, dict):
        return None
    return line.get('product_id') or line.get('id')


def _deduct_recipe(recipe, qty, warehouse, user, order, product_name):
    """Issue stock for every ingredient a recipe needs to make `qty` units of the menu
    item — expanding any SubRecipe rows (e.g. "عجينة") into their own ingredients too,
    scaled by both the sub-recipe's quantity-per-item and the line quantity sold.
    Never blocks the sale: a cafe still serves the item even if an ingredient runs short.
    Returns the total cost of the ingredients used.
    """
    total_cost = Decimal('0')
    for amount, ingredient, note in _recipe_needs(recipe, qty, product_name):
        try:
            unit_cost = issue_stock(ingredient, warehouse, amount, user=user, reference=str(order.id),
                                    note=note, allow_negative=True)
            total_cost += (unit_cost or Decimal('0')) * amount
        except ValueError:
            pass
    return total_cost


def _recipe_needs(recipe, qty, product_name):
    """(amount, ingredient, note) for every ingredient `qty` units of a recipe use,
    with sub-recipes expanded."""
    for ri in recipe.items.select_related('ingredient', 'sub_recipe').all():
        if ri.ingredient_id:
            yield ri.base_quantity * qty, ri.ingredient, f"استهلاك وصفة: {product_name}"
        elif ri.sub_recipe_id:
            for sub_item in ri.sub_recipe.items.select_related('ingredient').all():
                yield (sub_item.base_quantity * ri.quantity * qty, sub_item.ingredient,
                       f"استهلاك وصفة فرعية ({ri.sub_recipe.name}): {product_name}")


def _item_recipes(item):
    """The recipe of the item itself plus those of its chosen add-ons, with a label each."""
    from restaurant.models import Recipe
    recipe = Recipe.for_product(item.product, size_id=item.variant.size_id if item.variant_id else None)
    if recipe:
        yield recipe, item.product.name
    for mod in (item.modifiers or []):
        mod_id = mod.get('id') if isinstance(mod, dict) else None
        mod_recipe = Recipe.for_modifier(mod_id) if mod_id else None
        if mod_recipe:
            yield mod_recipe, f"{item.product.name} — {mod.get('option', '')}"


def deduct_item_recipe(item, user):
    """Consume a sold item's recipe ingredients (and those of its add-ons) at the moment
    of sale. There is no kitchen screen any more to do it on «جاهز», so this runs when the
    line is added to the invoice. Idempotent via recipe_deducted. When the item has no cost
    of its own (made to order), its cost becomes the ingredients' cost, so the profit
    reports and the cost-of-goods entry are right."""
    if item.recipe_deducted or item.is_void or not item.product_id or not item.order.warehouse_id:
        return
    cost = Decimal('0')
    for recipe, label in _item_recipes(item):
        cost += _deduct_recipe(recipe, item.quantity, item.order.warehouse, user, item.order, label)
    item.recipe_deducted = True
    fields = ['recipe_deducted']
    if cost > 0 and not item.cost_price and item.quantity:
        item.cost_price = (cost / item.quantity).quantize(Decimal('0.01'))
        fields.append('cost_price')
    item.save(update_fields=fields)


def restore_item_stock(item, qty, user, reason=''):
    """Put back what selling `qty` of this line took out: the product itself and, when
    it was made from a recipe, its ingredients. Used when a line or an invoice is cancelled."""
    from products.inventory_services import restore_stock
    warehouse = item.order.warehouse
    if not warehouse or not item.product_id or not qty:
        return
    ref = str(item.order_id)
    note = f"إلغاء صنف من الفاتورة #{item.order_id}" + (f" — {reason}" if reason else '')
    restore_stock(item.product, warehouse, qty, user=user, reference=ref, note=note)
    if item.variant_id:
        item.variant.stock_quantity = item.variant.stock_quantity + qty
        item.variant.save(update_fields=['stock_quantity'])
    restore_item_recipe(item, qty, user, note)


def cancel_line(item, qty, user, reason=''):
    """Cancel an ordered line, or `qty` of it, and return its stock. A part is split off as
    its own cancelled line, so the rest stays untouched. The caller recomputes the totals."""
    from django.utils import timezone
    from .models import OrderItem
    now = timezone.now()
    if qty is not None and qty < item.quantity:
        OrderItem.objects.create(
            order=item.order, product=item.product, variant=item.variant,
            quantity=qty, price=item.price, sell_unit=item.sell_unit,
            serial_number=item.serial_number, cost_price=item.cost_price,
            price_tier=item.price_tier, modifiers=item.modifiers, note=item.note,
            kitchen_status=item.kitchen_status, printed=item.printed,
            recipe_deducted=item.recipe_deducted,
            is_void=True, void_reason=reason, voided_by=user, voided_at=now,
        )
        item.quantity = item.quantity - qty
        item.save(update_fields=['quantity'])
    else:
        qty = item.quantity
        item.is_void = True
        item.void_reason = reason
        item.voided_by = user
        item.voided_at = now
        item.save(update_fields=['is_void', 'void_reason', 'voided_by', 'voided_at'])
    restore_item_stock(item, qty, user, reason)


def restore_item_recipe(item, qty, user, note):
    """Return the ingredients selling `qty` of this line used (only if they were taken)."""
    from products.inventory_services import restore_stock
    warehouse = item.order.warehouse
    if not item.recipe_deducted or not warehouse or not qty:
        return
    for recipe, label in _item_recipes(item):
        for amount, ingredient, _ in _recipe_needs(recipe, qty, label):
            restore_stock(ingredient, warehouse, amount, user=user, reference=str(item.order_id), note=note)


def _to_decimal(v, default='0'):
    try:
        return Decimal(str(v if v is not None else default))
    except Exception:
        return Decimal(default)


def preview_recipe_shortages(cart_items, warehouse):
    """Read-only pre-check: for every cart line whose product has a recipe, sum up how
    much of each ingredient the whole cart would need (across all lines, expanding
    SubRecipe rows same as _deduct_recipe) and compare against what's actually
    available right now. Returns a list of shortage dicts, empty if everything's covered.

    Deliberately does NOT touch stock — recipe ingredients are only ever deducted later,
    when the kitchen marks the item ready (see restaurant/views.py
    _deduct_recipe_for_item). This just lets the cashier/waiter screen warn upfront that
    an item they're about to sell may not actually be makeable, with a chance to cancel
    or confirm anyway before the order is placed.
    """
    from restaurant.models import Recipe
    from products.models import ProductVariant

    needed = {}  # ingredient_id -> {'product': Product, 'qty': Decimal}
    for item in cart_items:
        prod_id = cart_product_id(item)
        if not prod_id:
            continue
        product = Product.objects.filter(id=prod_id).first()
        if not product:
            continue
        qty = _to_decimal(item.get('quantity') or item.get('qty', 1), '1')

        size_id = None
        variant_id = item.get('variant_id')
        if variant_id:
            variant = ProductVariant.objects.filter(id=variant_id).first()
            size_id = variant.size_id if variant else None

        recipe = Recipe.for_product(product, size_id=size_id)
        if not recipe:
            continue

        for ri in recipe.items.select_related('ingredient', 'sub_recipe').all():
            if ri.ingredient_id:
                entry = needed.setdefault(ri.ingredient_id, {'product': ri.ingredient, 'qty': Decimal('0')})
                entry['qty'] += ri.base_quantity * qty
            elif ri.sub_recipe_id:
                for sub_item in ri.sub_recipe.items.select_related('ingredient').all():
                    if not sub_item.ingredient_id:
                        continue
                    entry = needed.setdefault(sub_item.ingredient_id, {'product': sub_item.ingredient, 'qty': Decimal('0')})
                    entry['qty'] += sub_item.base_quantity * ri.quantity * qty

    shortages = []
    for entry in needed.values():
        ingredient = entry['product']
        available = available_quantity(ingredient, warehouse)
        if entry['qty'] > available:
            shortages.append({
                'ingredient': ingredient.name,
                'needed': float(entry['qty']),
                'available': float(available),
                'unit': ingredient.get_unit_measure_display(),
            })
    return shortages


def issue_cart_items(order, cart_items, warehouse, user, applied_deal=None, note_prefix="فاتورة مبيعات",
                      allow_negative_stock=False):
    """Issue stock for every cart line and create its OrderItem (with COGS).

    Returns (subtotal, qualified_subtotal) where qualified_subtotal is the portion of
    the subtotal eligible for `applied_deal` (used for percentage/scoped promotions).

    Stock is removed via the central inventory service (FEFO + WarehouseStock + COGS +
    OUT log), so this is the single place sales touch stock. `allow_negative_stock` mirrors
    the Layer 2 'sales.allow_negative_stock' policy (or a per-user override) already checked
    by the caller's pre-check — it must be threaded through here too, since issue_stock()
    does its own authoritative stock validation independent of that pre-check.
    """
    subtotal = Decimal('0')
    qualified_subtotal = Decimal('0')

    # Pre-resolve the deal's product scope once (avoids a query per line). Scope is
    # explicit products UNION every product in the deal's selected categories.
    deal_all = bool(applied_deal and applied_deal.apply_to_all)
    deal_product_ids = set()
    if applied_deal and not deal_all:
        deal_product_ids = applied_deal.get_scoped_product_ids() or set()

    for item in cart_items:
        prod_id = cart_product_id(item)
        product = Product.objects.get(id=prod_id)
        qty = _to_decimal(item.get('quantity') or item.get('qty', 1), '1')
        price = _to_decimal(item.get('price', 0))
        sell_unit = item.get('sell_unit', 'box')
        strips_per_box = item.get('strips_per_box') or product.strips_per_box or 1
        price_tier = item.get('price_tier')
        if price_tier not in ('retail', 'semi_wholesale', 'wholesale'):
            price_tier = 'retail'

        # Fashion: a variant line's real availability constraint is the VARIANT's own
        # stock, not the product's warehouse/batch total (those are two separate
        # ledgers — see ProductVariant docstring). But the product-level ledger still
        # needs to move too, or Product.stock_quantity (and the dashboard revenue,
        # which sums StockTransaction OUT rows) silently ignore every variant sale.
        # So: deduct the variant counter (the authoritative check) AND issue_stock()
        # the product/warehouse side (allow_negative=True — the variant check already
        # gated this sale; a batch-level shortfall here is a pre-existing ledger drift,
        # not a reason to block a sale already validated against real per-size stock).
        variant_id = item.get('variant_id')
        if variant_id:
            from products.models import ProductVariant
            variant = ProductVariant.objects.select_for_update().get(id=variant_id, product=product)
            # A menu-category size variant (e.g. "قهوة - كبير") is prepared on demand just
            # like the plain product — its stock isn't real, so it must never compute a
            # false shortfall (same exemption as the non-variant branch below). A product
            # flagged track_stock_no_recipe (bought ready-made) is excluded from this
            # exemption — its stock is real and must be checked.
            is_menu_item = bool(product.category_id and product.category.is_menu_category
                                 and not product.track_stock_no_recipe)
            variant_shortfall = Decimal('0') if is_menu_item else max(Decimal('0'), qty - variant.stock_quantity)
            variant.stock_quantity = variant.stock_quantity - qty
            variant.save(update_fields=['stock_quantity'])

            item_cost_price = issue_stock(
                product, warehouse, qty,
                user=user,
                reference=str(order.id),
                note=f"{note_prefix} (مقاس: {variant.label}) #{order.id}",
                transaction_type='OUT',
                unit_price=price,
                allow_negative=True,
            )

            sold = OrderItem.objects.create(
                order=order, product=product, variant=variant, quantity=qty, price=price,
                sell_unit=sell_unit, cost_price=item_cost_price,
                serial_number=(item.get('serial_number') or '')[:100],
                shortfall_qty=variant_shortfall, price_tier=price_tier,
                modifiers=item.get('modifiers') or [],
                note=(item.get('note') or '').strip(),
            )
            deduct_item_recipe(sold, user)     # ingredients go at the moment of sale

            line_total = qty * price
            subtotal += line_total
            if applied_deal and (deal_all or product.id in deal_product_ids):
                qualified_subtotal += line_total
            continue

        # Strips are stored as fractional boxes for deduction.
        deduction_qty = qty
        if sell_unit == 'strip' and strips_per_box and int(strips_per_box) > 1:
            deduction_qty = qty / Decimal(str(strips_per_box))

        # Layer 2 'sales.allow_negative_stock': issue_stock() floors batch deduction at 0
        # rather than going negative, so the shortfall must be captured here — before the
        # deduction — or it's lost (see OrderItem.shortfall_qty docstring).
        # Menu-category items (cafe drinks/food, prepared on demand) never carry a real
        # stock count — every sale would otherwise compute against ~0 available and print
        # a false "exceeded available stock" warning on every single invoice. A product
        # flagged track_stock_no_recipe (bought ready-made) is excluded from this
        # exemption — its stock is real and must be checked.
        is_menu_item = bool(product.category_id and product.category.is_menu_category
                            and not product.track_stock_no_recipe)
        if is_menu_item:
            shortfall = Decimal('0')
        else:
            available = available_quantity(product, warehouse)
            shortfall = max(Decimal('0'), deduction_qty - available)

        # allow_negative for a made-to-order item, for the same reason the variant branch
        # above already does it: the item is prepared on demand, so its finished-good count
        # is always ~0 and means nothing. Its real cost comes out of the recipe ingredients,
        # which are deducted later when the kitchen marks it جاهز. Without this the sale of
        # every menu item with no stock row was refused outright —
        # "الكمية غير متوفرة ... (المتاح: 0.00)" — even though the two checks either side of
        # this call both already recognise the item as one that is never stocked.
        item_cost_price = issue_stock(
            product, warehouse, deduction_qty,
            user=user,
            reference=str(order.id),
            note=f"{note_prefix} {sell_unit} #{order.id}",
            transaction_type='OUT',
            unit_price=price,
            allow_negative=allow_negative_stock or is_menu_item,
        )

        sold = OrderItem.objects.create(
            order=order, product=product, quantity=qty, price=price,
            sell_unit=sell_unit, cost_price=item_cost_price,
            serial_number=(item.get('serial_number') or '')[:100],
            shortfall_qty=shortfall, price_tier=price_tier,
            modifiers=item.get('modifiers') or [],
            note=(item.get('note') or '').strip(),
        )
        deduct_item_recipe(sold, user)     # ingredients go at the moment of sale

        line_total = qty * price
        subtotal += line_total
        if applied_deal and (deal_all or product.id in deal_product_ids):
            qualified_subtotal += line_total

    return subtotal, qualified_subtotal


def allocate_line_discounts(order, applied_discount, subtotal):
    """Back-fill StockTransaction.discount for this order's lines, once the order's total
    discount is known — issue_cart_items() runs BEFORE compute_discount_and_total() (it
    doesn't need the discount to move stock), so at StockTransaction-creation time there's
    no discount amount to log yet, and every sale showed "الخصم: 0.00" on
    products/sales/list/ regardless of whether the order actually had a discount.

    Discount here is order-level, not per-line (no per-line discount field exists on
    OrderItem), so each line is credited a PROPORTIONAL share of the total discount by its
    share of the subtotal — e.g. a 10 ج.م discount on a 40/60 split order logs 4/6 ج.م on
    the two lines. Purely a reporting allocation; doesn't change what was actually charged.

    Matches OrderItem rows to the StockTransaction rows issue_cart_items() just created for
    them by POSITION (both are created in the same order, one-for-one, inside the same
    atomic block) rather than by product — a cart can legitimately have the same product on
    two separate lines (different modifiers/notes), which would make matching by product
    alone ambiguous.
    """
    if not applied_discount or applied_discount <= 0 or not subtotal or subtotal <= 0:
        return
    from products.models import StockTransaction

    items = list(order.items.filter(is_void=False).order_by('id'))
    txns = list(StockTransaction.objects.filter(
        reference_number=str(order.id), transaction_type='OUT',
    ).order_by('id'))
    if len(items) != len(txns):
        return  # shape mismatch (e.g. a variant/recipe edge case) — skip rather than guess

    for item, txn in zip(items, txns):
        line_total = item.price * item.quantity
        txn.discount = (applied_discount * line_total / subtotal).quantize(Decimal('0.01'))
        txn.save(update_fields=['discount'])


def _expand_units(cart_items, product_ids, *, deal_all=False):
    """Expand cart lines into a flat list of per-unit prices, for lines whose product is in
    `product_ids` (or every line when deal_all). Quantities are floored to whole units —
    quantity-based promos (BOGO / N-for-price) operate on whole pieces."""
    units = []
    for it in cart_items or []:
        pid = cart_product_id(it)
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            continue
        if deal_all or pid in product_ids:
            price = _to_decimal(it.get('price', 0))
            qty = int(_to_decimal(it.get('quantity') or it.get('qty', 1)))
            units.extend([price] * max(0, qty))
    return units


def compute_deal_discount(applied_deal, cart_items, qualified_subtotal):
    """Discount amount for ANY promo type (Phase 6.7 fix).

    - discount         : %/fixed on the eligible (qualified) subtotal — original behaviour.
    - buy_x_get_y       : for every X bought (per Y free), the cheapest eligible units are free.
                          Free items come from `get_products` if set, else from the buy scope
                          (in which case the group size is X+Y so the freebie isn't double-counted).
    - buy_n_for_price   : every N eligible units cost `for_price` instead of their sum; the
                          saving per group (dearest units grouped first, customer-favourable) is the discount.
    Returns a Decimal, never exceeding the eligible subtotal.
    """
    promo = getattr(applied_deal, 'promo_type', 'discount') or 'discount'
    deal_all = bool(applied_deal.apply_to_all)
    buy_ids = set() if deal_all else (applied_deal.get_scoped_product_ids() or set())

    if promo == 'buy_x_get_y' and applied_deal.buy_x_qty > 0 and applied_deal.get_y_qty > 0:
        x, y = applied_deal.buy_x_qty, applied_deal.get_y_qty
        buy_units = _expand_units(cart_items, buy_ids, deal_all=deal_all)
        free_ids = set(applied_deal.get_products.values_list('id', flat=True))
        if free_ids:
            groups = len(buy_units) // x
            free_pool = sorted(_expand_units(cart_items, free_ids))
        else:
            groups = len(buy_units) // (x + y)          # freebie comes from the same scope
            free_pool = sorted(buy_units)
        num_free = min(groups * y, len(free_pool))
        return sum(free_pool[:num_free], Decimal('0'))

    if promo == 'buy_n_for_price' and applied_deal.buy_n_qty > 0:
        n = applied_deal.buy_n_qty
        units = sorted(_expand_units(cart_items, buy_ids, deal_all=deal_all), reverse=True)
        discount = Decimal('0')
        for g in range(len(units) // n):
            group = units[g * n:(g + 1) * n]
            discount += max(Decimal('0'), sum(group, Decimal('0')) - applied_deal.for_price)
        return discount

    # Plain discount (default / promo_type == 'discount')
    if applied_deal.discount_type == 'PERCENTAGE':
        return (qualified_subtotal * applied_deal.value) / Decimal('100')
    return min(applied_deal.value, qualified_subtotal)


def current_vat_snapshot():
    """(rate, included) as currently configured — call ONCE at order creation time and
    store on Order.vat_rate_snapshot/vat_included_snapshot, so a later change to the
    store's VAT settings never silently rewrites the VAT on a past invoice, a refund of
    it, or a historical report (see Order.vat_breakdown()).
    """
    from settings.policies import get_policy
    rate = Decimal(str(get_policy('tax.vat_rate') or 0))
    included = bool(get_policy('tax.vat_included_in_price'))
    return rate, included


def compute_vat_amount(base_amount, rate=None, included=None):
    """VAT amount to add on top of `base_amount` — 0 when unset or configured as "included
    in price" (already baked into the entered prices, nothing more to add).

    Mirrors compute_dine_in_service_charge(): the store's setting decides whether VAT is
    a real amount added to what's collected, or purely an informational split of an
    already-inclusive total (see Order.vat_breakdown(), which reads the *result* of this —
    total_amount — rather than recomputing independently).

    Pass `rate`/`included` explicitly (an existing order's own vat_rate_snapshot/
    vat_included_snapshot) when recomputing totals for an ALREADY-CREATED order (editing
    items, voiding one) — otherwise a VAT rate change between checkout and a later edit
    would silently re-price that invoice's VAT at the new rate instead of the one it was
    actually opened under. Omit both to fall back to the live policy (a brand-new order,
    which hasn't been snapshotted yet at the point this is first called).
    """
    from settings.policies import get_policy

    if included is None:
        included = bool(get_policy('tax.vat_included_in_price'))
    if included:
        return Decimal('0')
    if rate is None:
        rate = Decimal(str(get_policy('tax.vat_rate') or 0))
    if rate <= 0:
        return Decimal('0')
    return (_to_decimal(base_amount) * rate / Decimal('100')).quantize(Decimal('0.01'))


def compute_dine_in_service_charge(subtotal, order_type):
    """Service-charge amount to add on top for a new/edited order — dine-in only, and 0
    when the store's rate is unset or configured as "included in price" (in that case the
    charge is already baked into the subtotal; Order.service_charge_breakdown() extracts
    an informational portion for the receipt instead of adding anything here).

    Shared by both submit_order_ajax and edit_order_ajax so a cashier-created dine-in
    order gets exactly the same treatment the waiter flow already applies.
    """
    from .models import Order
    from settings.policies import get_policy

    if order_type != Order.ORDER_TYPE_DINE_IN:
        return Decimal('0')
    if get_policy('tax.service_charge_included_in_price'):
        return Decimal('0')
    pct = Decimal(str(get_policy('tax.service_charge_percent') or 0))
    if pct <= 0:
        return Decimal('0')
    return (_to_decimal(subtotal) * pct / Decimal('100')).quantize(Decimal('0.01'))


def compute_discount_and_total(subtotal, qualified_subtotal, *, discount, discount_type,
                               applied_deal,
                               order_type=None, vat_rate=None, vat_included=None,
                               cart_items=None):
    """Resolve the discount amount and final total for an order.

    Returns a dict:
        applied_discount, total, discount, discount_type, applied_deal, service_charge
    where (discount, discount_type, applied_deal) are the NORMALISED values to persist
    on the Order. Raises ValueError if a deal's minimum-order-value isn't met.

    `order_type` drives the dine-in service charge (compute_dine_in_service_charge — 0
    for takeaway, or when the store's rate is configured as "included in
    price"). Like VAT, it's computed on the subtotal AFTER any discount/offer — the
    caller used to pass in a ready-made service_charge amount computed on the raw
    pre-discount subtotal, which meant a "buy X get Y" or "N for price" deal reduced the
    VAT but not the service charge added on top of it. Both taxes/surcharges now share
    the exact same post-discount base.

    Total is clamped at zero (a discount larger than the subtotal never goes negative).
    """
    subtotal = _to_decimal(subtotal)
    qualified_subtotal = _to_decimal(qualified_subtotal)
    discount = _to_decimal(discount)

    if applied_deal:
        if subtotal < applied_deal.minimum_order_value:
            raise ValueError(
                f"قيمة الفاتورة ({subtotal}) أقل من الحد الأدنى لتطبيق هذا العرض "
                f"({applied_deal.minimum_order_value})"
            )
        applied_discount = compute_deal_discount(applied_deal, cart_items, qualified_subtotal)
        norm_discount = applied_discount
        norm_type = 'fixed'
    else:
        if discount_type == 'percent':
            applied_discount = (subtotal * discount) / Decimal('100')
        else:
            applied_discount = discount
        norm_discount = discount
        norm_type = discount_type

    # Never let the discount drive the line subtotal below zero.
    applied_discount = min(applied_discount, subtotal)
    discounted_subtotal = max(Decimal('0'), subtotal - applied_discount)

    # VAT and the service charge are each an independent percentage of the same
    # post-discount subtotal, added side by side — NOT compounded (VAT must not also
    # apply to the service charge amount, or vice versa). E.g. 100 + 12% service + 14%
    # VAT = 126, not 100 * 1.12 * 1.14. Both are 0 when configured as "included in price".
    service_charge = compute_dine_in_service_charge(discounted_subtotal, order_type)
    vat_amount = compute_vat_amount(discounted_subtotal, vat_rate, vat_included)
    total = discounted_subtotal + service_charge + vat_amount

    return {
        'applied_discount': applied_discount,
        'total': total,
        'discount': norm_discount,
        'discount_type': norm_type,
        'applied_deal': applied_deal,
        'service_charge': service_charge,
        'vat_amount': vat_amount,
    }


def _split_order_item(item, qty):
    """Split one OrderItem of quantity N into two whole rows: a NEW row of quantity
    `qty` (returned, still on the same order for now — split_order_and_pay moves it)
    and the original row reduced to (N - qty). Lets "pay for 2 of the 6" reuse the
    exact same whole-row move logic split_order_and_pay already has, instead of that
    logic having to understand partial rows.

    Also splits the matching stock-out StockTransaction the same way (matched by
    product/quantity/unit_price the same way split_order_and_pay's own re-stamping
    does — StockTransaction has no FK to OrderItem), so the 1-OUT-row-per-item
    assumption downstream still holds and revenue/stock don't drift after the split.
    """
    from .models import OrderItem
    from products.models import StockTransaction

    remaining_qty = item.quantity - qty
    new_item = OrderItem.objects.create(
        order=item.order, product=item.product, variant=item.variant,
        quantity=qty, price=item.price, sell_unit=item.sell_unit,
        serial_number=item.serial_number, cost_price=item.cost_price,
        price_tier=item.price_tier, modifiers=item.modifiers, note=item.note,
        kitchen_status=item.kitchen_status, printed=item.printed,
        recipe_deducted=item.recipe_deducted,
    )
    item.quantity = remaining_qty
    item.save(update_fields=['quantity'])

    txn = StockTransaction.objects.filter(
        reference_number=str(item.order_id), transaction_type='OUT',
        product_id=item.product_id, quantity=item.quantity + qty,
        unit_price=item.price,
    ).order_by('id').first()
    if txn:
        share = (qty / (remaining_qty + qty)) if (remaining_qty + qty) else Decimal('0')
        split_discount = (txn.discount * share).quantize(Decimal('0.01'))
        StockTransaction.objects.create(
            product=txn.product, warehouse=txn.warehouse, transaction_type='OUT',
            quantity=qty, unit_price=txn.unit_price, cost_price=txn.cost_price,
            discount=split_discount, reference_number=txn.reference_number,
            created_by=txn.created_by,
        )
        txn.quantity = remaining_qty
        txn.discount = txn.discount - split_discount
        txn.save(update_fields=['quantity', 'discount'])

    return new_item


def split_order_and_pay(order, item_quantities, payments, user):
    """تقسيم الفاتورة — pay for a subset of an open order's items now (e.g. the tea)
    while the rest (the coffee) stays on the original check, still unpaid, for later.

    The split-off items become a brand new, fully independent Order — its own invoice
    number, its own receipt, its own VAT/service-charge breakdown computed from ONLY
    those items via the exact same compute_discount_and_total() every normal checkout
    uses (so a split invoice's tax math is provably the same code path as a regular
    sale, not a parallel reimplementation of it). The original order keeps whatever
    items weren't selected, with its own totals recomputed the same way.

    Any order-level discount already locked in on `order` (whether typed in by hand or
    normalized from a promo at checkout — compute_discount_and_total always reduces a
    deal to a plain currency amount on Order.discount) is divided between the two sides
    PROPORTIONALLY by each side's share of the subtotal — a 10 ج.م discount on a 40/60
    item split becomes 4/6 ج.م.

    `item_quantities` = {item_id: qty} — qty may be the item's FULL quantity (moves
    the whole row, same as before) or LESS than it ("pay for 2 of the 6") — a partial
    pick is first carved off into its own whole OrderItem row by _split_order_item, so
    everything below still only ever deals with whole rows.

    `payments` = {'cash': Decimal, 'wallet': Decimal, 'instapay': Decimal, 'visa': Decimal}
    — must sum to (at least) the split invoice's total; the split invoice is always
    fully paid, matching "processed normally as an independent invoice" — partial
    payment on a split-off invoice isn't supported (split it further instead).

    Returns the new split Order. Raises ValueError on any validation failure — callers
    run this inside their own db_transaction.atomic() and translate the message to the
    request's error response.
    """
    from .models import Order, OrderItem, DocumentSequence
    from financial.posting import post_sale
    from .utils import record_sale_transaction, get_active_shift

    if order.is_void:
        raise ValueError("لا يمكن تقسيم فاتورة ملغاة.")

    # Whether the original order already had a real "SALE-{id}" journal entry sitting
    # in the books — true only if it had already been closed once (close_check sets
    # close_type and posts it). A still-open, never-closed tab has NEVER been posted
    # (see restaurant.views._get_or_create_table_order / close_check — a dine-in tab is
    # only posted when it's actually closed, not at creation), so there is nothing to
    # "correct" for it below; posting one now would recognize revenue/AR for the
    # remaining, still-unpaid items before any money for them has actually been received.
    was_already_posted = bool(order.close_type)

    all_items = list(order.items.filter(is_void=False).select_related('product').order_by('id'))
    items_by_id = {it.id: it for it in all_items}
    split_item_ids = set()
    for item_id, qty in (item_quantities or {}).items():
        item = items_by_id.get(int(item_id))
        if not item:
            continue
        qty = _to_decimal(qty) if qty is not None else item.quantity
        if qty <= 0:
            continue
        if qty >= item.quantity:
            split_item_ids.add(item.id)
        else:
            new_item = _split_order_item(item, qty)
            split_item_ids.add(new_item.id)

    # Re-fetch: a partial pick above added a row (and shrank another), so `all_items`
    # from before the loop no longer reflects what's actually on the order.
    all_items = list(order.items.filter(is_void=False).select_related('product').order_by('id'))
    split_items = [it for it in all_items if it.id in split_item_ids]
    if not split_items:
        raise ValueError("لم يتم اختيار أي أصناف للتقسيم.")
    # Selecting every remaining item is allowed — it's the natural way an order that's
    # been split down piece by piece (تاي paid earlier, قهوة now) eventually finishes:
    # the last split invoice pays it off entirely and the original auto-closes below.
    remaining_items = [it for it in all_items if it.id not in split_item_ids]

    subtotal = order.subtotal_amount or Decimal('0')
    split_subtotal = sum((it.price * it.quantity for it in split_items), Decimal('0'))
    remaining_subtotal = subtotal - split_subtotal

    # The order's stored discount/discount_type is already the NORMALIZED result of
    # whatever was applied at checkout (manual or a resolved deal) — reduce it to one
    # plain currency amount here, then prorate that amount, rather than re-running deal
    # logic against a subset of items (which could fail a deal's minimum_order_value on
    # the smaller half for no good reason — the discount was already earned).
    if order.discount_type == 'percent':
        applied_discount = (subtotal * order.discount / Decimal('100')) if subtotal > 0 else Decimal('0')
    else:
        applied_discount = order.discount or Decimal('0')
    applied_discount = min(applied_discount, subtotal) if subtotal > 0 else Decimal('0')

    share = (split_subtotal / subtotal) if subtotal > 0 else Decimal('0')
    split_discount = (applied_discount * share).quantize(Decimal('0.01'))
    remaining_discount = (applied_discount - split_discount).quantize(Decimal('0.01'))

    split_result = compute_discount_and_total(
        split_subtotal, split_subtotal,
        discount=split_discount, discount_type='fixed', applied_deal=None,
        order_type=order.order_type,
        vat_rate=order.vat_rate_snapshot, vat_included=order.vat_included_snapshot,
    )
    remaining_result = compute_discount_and_total(
        remaining_subtotal, remaining_subtotal,
        discount=remaining_discount, discount_type='fixed', applied_deal=None,
        order_type=order.order_type,
        vat_rate=order.vat_rate_snapshot, vat_included=order.vat_included_snapshot,
    )

    split_total = split_result['total']
    payments = {k: _to_decimal(v) for k, v in (payments or {}).items()}
    paid_total = sum(payments.values(), Decimal('0'))
    if paid_total + Decimal('0.01') < split_total:
        raise ValueError(f"المبلغ المدفوع ({paid_total} ج.م) أقل من إجمالي الفاتورة المقسّمة ({split_total} ج.م).")

    cash = payments.get('cash', Decimal('0'))
    wallet = payments.get('wallet', Decimal('0'))
    instapay = payments.get('instapay', Decimal('0'))
    visa = payments.get('visa', Decimal('0'))
    if cash > 0:
        dominant_method, close_type = 'cash', Order.CLOSE_TYPE_CASH
    elif visa > 0:
        dominant_method, close_type = 'visa', Order.CLOSE_TYPE_VISA
    elif wallet > 0:
        dominant_method, close_type = 'wallet', Order.CLOSE_TYPE_WALLET
    elif instapay > 0:
        dominant_method, close_type = 'instapay', Order.CLOSE_TYPE_INSTAPAY
    else:
        dominant_method, close_type = 'cash', Order.CLOSE_TYPE_CASH

    new_order = Order.objects.create(
        user=user, waiter=order.waiter, shift=get_active_shift(),
        customer=order.customer, warehouse=order.warehouse,
        order_type=order.order_type, table=order.table,
        table_seats_snapshot=order.table_seats_snapshot,
        is_open=False, is_completed=True,
        split_from=order,
        subtotal_amount=split_subtotal,
        discount=split_discount, discount_type='fixed',
        service_charge=split_result['service_charge'],
        vat_amount=split_result['vat_amount'],
        total_amount=split_total,
        vat_rate_snapshot=order.vat_rate_snapshot,
        vat_included_snapshot=order.vat_included_snapshot,
        cash_paid=cash, wallet_paid=wallet, instapay_paid=instapay, visa_paid=visa,
        received_amount=paid_total,
        payment_method=dominant_method, close_type=close_type,
        kitchen_status=order.kitchen_status,
    )
    # Already numbered by Order.save() when the split order was created — see
    # sales/models.py. Re-assigning here would give it a second, different number.

    OrderItem.objects.filter(id__in=[it.id for it in split_items]).update(order=new_order)

    # StockTransaction has no FK to OrderItem/Order — issue_cart_items() stamps each line's
    # stock-out row with reference_number=str(order.id) at the moment it's added, and that's
    # the ONLY link dashboard/revenue widgets have back to "which order is this sale worth
    # counting under" (see dashboard.views._exclude_unpaid_orders_q). Moving the OrderItem
    # to new_order above does nothing to that stamp — left alone, a split-and-paid item's
    # revenue stays filed under the ORIGINAL order, which (if anything's still left on it)
    # is still is_completed=False and gets excluded as "unpaid", so a partial split showed
    # only the split invoice's service_charge and none of its actual item revenue. Re-stamp
    # the matching rows onto new_order.
    from products.models import StockTransaction
    original_txns = list(StockTransaction.objects.filter(
        reference_number=str(order.id), transaction_type='OUT',
    ).order_by('id'))
    split_ids = {si.id for si in split_items}
    moved_txn_ids = []

    # Primary match: one OUT row per OrderItem EVER added to this order, created together
    # at add-time — including items later voided (void_order_item only flags the item, it
    # never touches the StockTransaction), so voided items must stay in this list too or
    # every item after one gets matched one position off. This must line up exactly for a
    # normal order; a shape mismatch below only happens for edge cases issue_cart_items
    # itself calls out (e.g. a variant line whose stock move takes a different path).
    all_items_ever = list(order.items.all().order_by('id'))
    if len(original_txns) == len(all_items_ever):
        moved_txn_ids = [txn.id for item, txn in zip(all_items_ever, original_txns) if item.id in split_ids]
    else:
        # Fallback: match by (product, quantity, unit price) instead of position — each
        # split item claims one still-unclaimed same-product/qty/price row. Ambiguous only
        # when two lines share the exact same product+qty+price (then it doesn't matter
        # which specific row is claimed — they're financially identical either way).
        unclaimed = list(original_txns)
        for it in split_items:
            for txn in unclaimed:
                if (txn.product_id == it.product_id and Decimal(str(txn.quantity)) == Decimal(str(it.quantity))
                        and Decimal(str(txn.unit_price or 0)) == Decimal(str(it.price or 0))):
                    moved_txn_ids.append(txn.id)
                    unclaimed.remove(txn)
                    break

    if moved_txn_ids:
        StockTransaction.objects.filter(id__in=moved_txn_ids).update(reference_number=str(new_order.id))

    order.subtotal_amount = remaining_subtotal
    order.discount = remaining_discount
    order.discount_type = 'fixed'
    order.applied_deal = None
    order.service_charge = remaining_result['service_charge']
    order.vat_amount = remaining_result['vat_amount']
    order.total_amount = remaining_result['total']
    update_fields = ['subtotal_amount', 'discount', 'discount_type', 'applied_deal',
                     'service_charge', 'vat_amount', 'total_amount']

    table_freed = False
    if not remaining_items:
        # Nothing left unpaid on the original check — auto-close it (nothing owed, no
        # cash was collected FOR IT directly since that all belongs to the split
        # invoice) and free the table, same as a normal close_check.
        order.is_open = False
        order.is_completed = True
        update_fields += ['is_open', 'is_completed']
        if order.table_id:
            from restaurant.models import Table
            Table.objects.filter(pk=order.table_id).update(status=Table.STATUS_FREE)
            table_freed = True

    order.save(update_fields=update_fields)

    # Financial posting: the split invoice is a real new sale — post its Transaction(s)
    # (drawer/wallet/bank impact) and its own journal entry. The original order is only
    # re-posted (post_sale is idempotent per reference_number "SALE-{order.id}", so this
    # replaces rather than duplicates its entry) if it already had one to correct — i.e.
    # it was already closed before this split (was_already_posted), or it just auto-
    # closed above because nothing remains unpaid on it (table_freed). A still-open
    # remaining tab stays exactly as unposted as any other open tab, same as before.
    record_sale_transaction(new_order, user)
    if was_already_posted or not remaining_items:
        post_sale(order)

    if order.warehouse_id:
        # on_commit, NOT inline. Callers run this whole function inside their own
        # transaction.atomic() (see restaurant.views.split_order_pay), and push_event goes
        # through async_to_sync — which BLOCKS the calling thread until the event loop
        # picks it up. Broadcasting from in here therefore held every row lock this split
        # took (the درج الكاشير Account row above all) for the duration of a network-ish
        # call, which is how a busy till froze instead of merely slowing down. Deferring to
        # commit also means a failed broadcast can't roll back a split that already
        # happened. Django runs these immediately when there is no active transaction, so
        # a non-atomic caller behaves exactly as before.
        from restaurant.consumers import push_event
        _wid, _oid = order.warehouse_id, order.id
        _tid = order.table_id
        _tstatus = 'free' if table_freed else (order.table.status if order.table_id else None)
        def _broadcast_split():
            push_event('kds', _wid, {'event': 'order_updated', 'order_id': _oid})
            push_event('cashier', _wid, {'event': 'order_updated', 'order_id': _oid})
            if _tid:
                push_event('waiter', _wid, {
                    'event': 'table_status', 'table_id': _tid, 'status': _tstatus,
                })
        db_transaction.on_commit(_broadcast_split)

    return new_order

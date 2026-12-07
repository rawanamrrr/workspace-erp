from decimal import Decimal

from django.contrib.auth.models import User
from django.db import models


# Branch = products.Warehouse (is_sales_point=True). Reused instead of a new model so
# stock, POS warehouse-restrictions and reporting all stay scoped the same way.


class Section(models.Model):
    """A floor area of a branch (indoor/outdoor/terrace…) that tables belong to."""
    branch = models.ForeignKey('products.Warehouse', on_delete=models.CASCADE,
                               related_name='restaurant_sections', verbose_name="الفرع")
    name = models.CharField(max_length=100, verbose_name="اسم الصالة")
    is_active = models.BooleanField(default=True, verbose_name="نشط")

    class Meta:
        verbose_name = "صالة"
        verbose_name_plural = "الصالات"
        ordering = ['branch', 'name']

    def __str__(self):
        return f"{self.branch.name} - {self.name}"


class Table(models.Model):
    STATUS_FREE = 'free'
    STATUS_BUSY = 'busy'
    STATUS_RESERVED = 'reserved'
    STATUS_CHOICES = [
        (STATUS_FREE, 'متاحة'),
        (STATUS_BUSY, 'مشغولة'),
        (STATUS_RESERVED, 'محجوزة'),
    ]

    branch = models.ForeignKey('products.Warehouse', on_delete=models.CASCADE,
                               related_name='tables', verbose_name="الفرع")
    section = models.ForeignKey(Section, on_delete=models.SET_NULL, null=True, blank=True,
                                related_name='tables', verbose_name="الصالة")
    number = models.CharField(max_length=20, verbose_name="رقم الترابيزة")
    seats = models.PositiveIntegerField(default=4, verbose_name="عدد الكراسي")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_FREE,
                              db_index=True, verbose_name="الحالة")
    is_active = models.BooleanField(default=True, verbose_name="نشطة")
    reserved_name = models.CharField(max_length=100, blank=True, default='', verbose_name="اسم صاحب الحجز")
    reserved_phone = models.CharField(max_length=30, blank=True, default='', verbose_name="رقم الهاتف")
    reserved_party_size = models.PositiveIntegerField(null=True, blank=True, verbose_name="عدد الأفراد")
    reserved_time = models.DateTimeField(null=True, blank=True, verbose_name="موعد الحجز")
    reserved_notes = models.CharField(max_length=200, blank=True, default='', verbose_name="ملاحظات")

    class Meta:
        verbose_name = "ترابيزة"
        verbose_name_plural = "الترابيزات"
        unique_together = ('branch', 'number')
        ordering = ['branch', 'section', 'number']

    def __str__(self):
        return f"ترابيزة {self.number} ({self.branch.name})"

    @property
    def open_order(self):
        return self.orders.filter(is_open=True).exclude(status='void').first()


class KitchenStation(models.Model):
    """A prep station (مطبخ رئيسي / بار العصائر …). Categories route their items here."""
    branch = models.ForeignKey('products.Warehouse', on_delete=models.CASCADE,
                               related_name='kitchen_stations', verbose_name="الفرع")
    name = models.CharField(max_length=100, verbose_name="اسم المحطة")
    printer_target = models.CharField(max_length=200, blank=True, default='',
                                      verbose_name="اسم/عنوان الطابعة")
    is_active = models.BooleanField(default=True, verbose_name="نشطة")

    class Meta:
        verbose_name = "محطة تحضير"
        verbose_name_plural = "محطات التحضير"
        ordering = ['branch', 'name']

    def __str__(self):
        return f"{self.name} ({self.branch.name})"


class MenuModifierGroup(models.Model):
    """A set of choices for a menu item, e.g. 'مستوى السكر' or 'الحجم'."""
    name = models.CharField(max_length=100, verbose_name="اسم المجموعة")
    products = models.ManyToManyField('products.Product', blank=True, related_name='modifier_groups',
                                      verbose_name="الأصناف")
    categories = models.ManyToManyField('products.Category', blank=True, related_name='modifier_groups',
                                        verbose_name="الأقسام")
    is_required = models.BooleanField(default=False, verbose_name="إجباري")
    show_on_receipt = models.BooleanField(default=True, verbose_name="يُطبع على فاتورة العميل")
    min_select = models.PositiveIntegerField(default=0, verbose_name="أقل عدد اختيارات")
    max_select = models.PositiveIntegerField(default=1, verbose_name="أقصى عدد اختيارات")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")

    class Meta:
        verbose_name = "مجموعة اختيارات"
        verbose_name_plural = "مجموعات الاختيارات"
        ordering = ['sort_order', 'name']

    def __str__(self):
        return self.name


class MenuModifier(models.Model):
    """A single option within a modifier group, e.g. 'سكر زيادة' (+0), 'شوت إضافي' (+5)."""
    group = models.ForeignKey(MenuModifierGroup, on_delete=models.CASCADE, related_name='options',
                              verbose_name="المجموعة")
    name = models.CharField(max_length=100, verbose_name="اسم الاختيار")
    price_delta = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'),
                                      verbose_name="فرق السعر")
    is_active = models.BooleanField(default=True, verbose_name="نشط")
    sort_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")

    class Meta:
        verbose_name = "اختيار"
        verbose_name_plural = "الاختيارات"
        ordering = ['sort_order', 'name']

    def __str__(self):
        return f"{self.group.name}: {self.name}"


class Recipe(models.Model):
    """Optional bill-of-materials for a menu item (hybrid: not every item needs one).

    When present, selling the linked product deducts each RecipeItem's ingredient
    quantity from stock via the existing inventory service.

    `size` lets a menu item with dimensions (ProductVariant sizes, e.g. "صغير/كبير")
    carry a DIFFERENT recipe per size — a small pizza's dough recipe isn't the large
    one's. `size=None` is the item's single/base recipe (no sizes, or "applies to
    every size" when nothing more specific exists) — see `Recipe.for_product`.
    """
    # Nullable so the same model/RecipeItem machinery can also back a MenuModifier's
    # ingredients (e.g. "شوت إضافي" consumes an extra shot of coffee beans) — exactly one
    # of product/modifier is set, enforced below. Modifier recipes don't need a `size`
    # (an add-on isn't sold in sizes), so `size` only ever applies to the product case.
    product = models.ForeignKey('products.Product', on_delete=models.CASCADE, null=True, blank=True,
                                related_name='recipes', verbose_name="الصنف")
    modifier = models.OneToOneField('MenuModifier', on_delete=models.CASCADE, null=True, blank=True,
                                    related_name='recipe', verbose_name="الإضافة")
    size = models.ForeignKey('products.Size', on_delete=models.CASCADE, null=True, blank=True,
                             related_name='+', verbose_name="الحجم")
    notes = models.TextField(blank=True, verbose_name="ملاحظات التحضير")
    is_active = models.BooleanField(default=True, verbose_name="نشطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "وصفة تحضير"
        verbose_name_plural = "وصفات التحضير"
        unique_together = ('product', 'size')
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(product__isnull=False, modifier__isnull=True) |
                    models.Q(product__isnull=True, modifier__isnull=False)
                ),
                name='recipe_exactly_one_of_product_or_modifier',
            ),
        ]

    def __str__(self):
        if self.modifier_id:
            return f"وصفة إضافة: {self.modifier.name}"
        return f"وصفة: {self.product.name}" + (f" ({self.size.name})" if self.size_id else "")

    @classmethod
    def for_product(cls, product, size_id=None):
        """The recipe that applies when selling `product` at `size_id` (None = no size
        picked). Prefers an exact size match; falls back to the item's base (size=None)
        recipe so a product doesn't need every single size covered to have *a* recipe.
        """
        qs = cls.objects.filter(product=product, is_active=True)
        if size_id:
            exact = qs.filter(size_id=size_id).first()
            if exact:
                return exact
        return qs.filter(size__isnull=True).first()

    @classmethod
    def for_modifier(cls, modifier_id):
        return cls.objects.filter(modifier_id=modifier_id, is_active=True).first()


# Conversion factor FROM the key unit TO the value unit's family base, e.g. 1 G = 0.001 KG.
# Only unit *pairs within the same physical family* are convertible — you can't convert
# PCS to KG. Families: weight (KG/G), volume (L/ML). Anything else must match exactly.
UNIT_CONVERSION = {
    ('G', 'KG'): Decimal('0.001'),
    ('KG', 'G'): Decimal('1000'),
    ('ML', 'L'): Decimal('0.001'),
    ('L', 'ML'): Decimal('1000'),
}
UNIT_FAMILIES = {
    'KG': {'KG', 'G'}, 'G': {'KG', 'G'},
    'L': {'L', 'ML'}, 'ML': {'L', 'ML'},
}


def compatible_units(base_unit):
    """Units a recipe line may be entered in for an ingredient whose stock is tracked in
    `base_unit` — its own unit, plus any unit convertible to it (e.g. base KG -> KG or G).
    Falls back to just the base unit for families with no defined conversion (PCS, BOX...).
    """
    from products.models import Product
    choices = dict(Product.UNIT_CHOICES)
    allowed = UNIT_FAMILIES.get(base_unit, {base_unit})
    return [(u, choices[u]) for u in choices if u in allowed]


def convert_quantity(quantity, entered_unit, base_unit):
    """Shared by RecipeItem.base_quantity and SubRecipeItem.base_quantity — converts an
    entered quantity/unit into the ingredient's own tracked unit."""
    entered_unit = entered_unit or base_unit
    if entered_unit == base_unit:
        return quantity
    factor = UNIT_CONVERSION.get((entered_unit, base_unit))
    if factor is None:
        # Incompatible/unknown pair — safest fallback is to treat it as already in the
        # base unit rather than silently deducting a wildly wrong amount.
        return quantity
    return quantity * factor


class SubRecipe(models.Model):
    """A reusable "batch" recipe (e.g. عجينة البيتزا) that isn't sold on its own — it's
    pulled into one or more product Recipes as a single RecipeItem row, on top of that
    product's own direct ingredients. Keeps repeated prep steps defined once instead of
    copy-pasted into every product/size recipe that uses them.
    """
    name = models.CharField(max_length=150, unique=True, verbose_name="اسم الوصفة الفرعية")
    notes = models.TextField(blank=True, verbose_name="ملاحظات التحضير")
    is_active = models.BooleanField(default=True, verbose_name="نشطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "وصفة فرعية"
        verbose_name_plural = "الوصفات الفرعية"
        ordering = ['name']

    def __str__(self):
        return self.name


class SubRecipeItem(models.Model):
    sub_recipe = models.ForeignKey(SubRecipe, on_delete=models.CASCADE, related_name='items',
                                   verbose_name="الوصفة الفرعية")
    ingredient = models.ForeignKey('products.Product', on_delete=models.PROTECT,
                                   related_name='used_in_subrecipes', verbose_name="الخامة")
    quantity = models.DecimalField(max_digits=10, decimal_places=3, verbose_name="الكمية")
    unit = models.CharField(max_length=10, blank=True, default='', verbose_name="وحدة الكمية")

    class Meta:
        verbose_name = "مكوّن وصفة فرعية"
        verbose_name_plural = "مكوّنات الوصفات الفرعية"
        unique_together = ('sub_recipe', 'ingredient')

    def __str__(self):
        return f"{self.ingredient.name} x{self.quantity}"

    @property
    def base_quantity(self):
        return convert_quantity(self.quantity, self.unit, self.ingredient.unit_measure)


class RecipeItem(models.Model):
    """One line of a Recipe: either a raw-material ingredient OR a SubRecipe (exactly
    one of the two must be set) — e.g. a pizza's recipe can pull in the "عجينة" sub-recipe
    plus its own direct "جبنة" ingredient line side by side.
    """
    recipe = models.ForeignKey(Recipe, on_delete=models.CASCADE, related_name='items', verbose_name="الوصفة")
    ingredient = models.ForeignKey('products.Product', on_delete=models.PROTECT, null=True, blank=True,
                                   related_name='used_in_recipes', verbose_name="الخامة")
    sub_recipe = models.ForeignKey(SubRecipe, on_delete=models.PROTECT, null=True, blank=True,
                                   related_name='used_in_recipes', verbose_name="الوصفة الفرعية")
    # For an ingredient row: the quantity, in `unit`. For a sub_recipe row: how many
    # batches of that sub-recipe go in (e.g. 0.5 = half a batch of dough) — `unit` is
    # unused/blank, since a sub-recipe isn't tracked in a stock unit of its own.
    quantity = models.DecimalField(max_digits=10, decimal_places=3, verbose_name="الكمية")
    # The unit `quantity` was actually entered in — may differ from the ingredient's own
    # tracked unit (e.g. a recipe calling for "30 G" of an ingredient whose stock is kept
    # in KG). Blank/unset means "same as the ingredient's unit", so old rows keep working.
    unit = models.CharField(max_length=10, blank=True, default='', verbose_name="وحدة الكمية")

    class Meta:
        verbose_name = "مكوّن وصفة"
        verbose_name_plural = "مكوّنات الوصفات"
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(ingredient__isnull=False, sub_recipe__isnull=True) |
                    models.Q(ingredient__isnull=True, sub_recipe__isnull=False)
                ),
                name='recipeitem_exactly_one_of_ingredient_or_subrecipe',
            ),
        ]

    def __str__(self):
        name = self.ingredient.name if self.ingredient_id else self.sub_recipe.name
        return f"{name} x{self.quantity}"

    @property
    def base_quantity(self):
        """`quantity` converted into the ingredient's own unit — this is what actually
        gets deducted from stock (issue_stock always works in the ingredient's unit).
        Meaningless for a sub_recipe row (each of ITS ingredients gets its own
        conversion) — callers should expand sub_recipe rows via `.sub_recipe.items`
        instead of reading base_quantity on them.
        """
        if not self.ingredient_id:
            return self.quantity
        return convert_quantity(self.quantity, self.unit, self.ingredient.unit_measure)


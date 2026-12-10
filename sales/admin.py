from django.contrib import admin
from .models import (
    Order, OrderItem, 
    Expense, 
    ReturnInvoice, ReturnItem, 
    OtherIncome, 
    CashSettlement
)

# --- Order Admin ---
class OrderItemInline(admin.TabularInline):
    """
    Inline editor for products within an order.
    Allows editing quantity and price directly.
    """
    model = OrderItem
    extra = 0 # Don't show extra empty rows by default
    fields = ('product', 'quantity', 'price', 'subtotal')
    readonly_fields = ('subtotal',) 
    verbose_name = "منتج"
    verbose_name_plural = "محتويات الفاتورة"
    can_delete = True
    
    # Use autocomplete for product selection if you have many products
    # autocomplete_fields = ['product'] 

    def has_add_permission(self, request, obj=None):
        return True

@admin.register(Order)
class OrderAdmin(admin.ModelAdmin):
    list_display = ('id', 'get_customer', 'total_amount', 'get_payment_method', 'created_at', 'is_completed')
    list_filter = ('created_at', 'payment_method', 'is_completed', 'user')
    search_fields = ('id', 'customer__first_name', 'customer__last_name', 'customer__phone', 'notes')
    
    # Use autocomplete for customer to handle large lists easily
    autocomplete_fields = ['customer'] 
    
    readonly_fields = ('created_at', 'subtotal_display', 'remaining_display')
    inlines = [OrderItemInline]
    date_hierarchy = 'created_at'
    list_per_page = 20
    ordering = ('-created_at',)
    
    # Save buttons on top as well
    save_on_top = True

    fieldsets = (
        ('بيانات الفاتورة الأساسية', {
            'fields': (
                ('id', 'created_at'),
                ('user', 'customer'),
                'is_completed',
            )
        }),
        ('التفاصيل المالية (يمكن التعديل)', {
            'fields': (
                ('subtotal_amount', 'discount'),
                ('total_amount', 'received_amount'),
                'payment_method',
            ),
            'description': 'يرجى توخي الحذر عند تعديل القيم المالية يدوياً.'
        }),
        ('تفاصيل السداد (Split Payment)', {
             'fields': (('cash_paid', 'wallet_paid', 'instapay_paid', 'visa_paid'),),
             'classes': ('collapse',),
        }),
        ('الملاحظات', {
            'fields': ('notes',)
        }),
    )

    def has_add_permission(self, request):
        # Invoices are only ever created by the reception / cashier screens, which also
        # post them to the drawer and the books; one typed in here would skip all of that
        # (and the blank form crashed on its empty item rows anyway).
        return False

    def get_readonly_fields(self, request, obj=None):
        # The id is never typed in (an auto number) — listing it as an editable field on
        # the «add» page crashed that page, so it is read-only there too.
        return self.readonly_fields + ('id',)

    def get_customer(self, obj):
        if obj.customer:
            return f"{obj.customer.first_name} {obj.customer.last_name}"
        return "عميل نقدي/غير مسجل"
    get_customer.short_description = "العميل"
    get_customer.admin_order_field = 'customer'

    PAYMENT_LABELS = {'cash': 'كاش', 'visa': 'فيزا', 'wallet': 'محفظة', 'instapay': 'إنستا باي',
                      'cl': 'آجل', 'credit': 'آجل', 'split': 'مقسّم'}

    def get_payment_method(self, obj):
        # Order.payment_method is a plain text field (no choices), so there is no
        # get_payment_method_display() — calling it crashed the whole orders list.
        return self.PAYMENT_LABELS.get(obj.payment_method, obj.payment_method or '—')
    get_payment_method.short_description = "طريقة الدفع"
    get_payment_method.admin_order_field = 'payment_method'

    def subtotal_display(self, obj):
        return obj.subtotal_amount
    subtotal_display.short_description = "المجموع الفرعي (محسوب)"

    def remaining_display(self, obj):
        return obj.remaining_amount
    remaining_display.short_description = "المبلغ المتبقي"


# --- Return/Refund Admin ---
class ReturnItemInline(admin.TabularInline):
    model = ReturnItem
    extra = 0
    fields = ('product', 'quantity', 'refund_price')
    readonly_fields = ('refund_price',) # Price usually fixed based on original order
    can_delete = False
    verbose_name = "منتج مرتجع"
    verbose_name_plural = "المنتجات المرتجعة"

@admin.register(ReturnInvoice)
class ReturnInvoiceAdmin(admin.ModelAdmin):
    list_display = ('id', 'original_order', 'customer', 'total_refund_amount', 'created_at', 'user')
    list_filter = ('created_at', 'user')
    search_fields = ('id', 'original_order__id', 'customer__phone')
    autocomplete_fields = ['original_order', 'customer']
    inlines = [ReturnItemInline]
    date_hierarchy = 'created_at'
    verbose_name = "مرتجع"
    verbose_name_plural = "المرتجعات"


# --- Expense Admin ---
@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ('title', 'category', 'amount', 'date', 'user')
    list_filter = ('category', 'date', 'user')
    search_fields = ('title', 'description')
    date_hierarchy = 'date'
    list_per_page = 25
    verbose_name = "مصروف"
    verbose_name_plural = "المصروفات"


# --- Other Income Admin ---
@admin.register(OtherIncome)
class OtherIncomeAdmin(admin.ModelAdmin):
    list_display = ('title', 'amount', 'date', 'user')
    list_filter = ('date', 'user')
    search_fields = ('title', 'description')
    date_hierarchy = 'date'
    verbose_name = "إيراد آخر"
    verbose_name_plural = "إيرادات أخرى"


# --- Cash Settlement Admin ---
@admin.register(CashSettlement)
class CashSettlementAdmin(admin.ModelAdmin):
    list_display = ('id', 'date', 'expected_cash', 'actual_cash', 'difference', 'user')
    list_filter = ('date', 'user')
    readonly_fields = ('date', 'difference', 'expected_cash') 
    verbose_name = "جرد نقدية"
    verbose_name_plural = "جرد النقدية اليومي"
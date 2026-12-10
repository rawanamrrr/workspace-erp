"""Café menu, stock and purchasing."""
from assistant.lesson import click, fill, lesson, look

PRODUCTS = 'product_list'
PURCHASE = 'purchase_invoice_create'

LESSONS = [
    lesson('add-product', 'إضافة صنف جديد للمنيو', '''اضيف مشروب
        منتج جديد
        ضيف قهوة للمنيو
        اضافة صنف للكافيه''', 'product_create', [
        fill('@name', 'اكتب اسم الصنف كما سيظهر في الكاشير.', 'product_create'),
        fill('@category', 'اختر القسم.', dynamic=True),
        look('#hasSizesCheckbox', 'إذا كان له أكثر من حجم (صغير، وسط، كبير) فعّل هذا الاختيار واكتب سعر كل حجم.', optional=True, also='#sizesRowsWrap'),
        fill('@price_retail', 'اكتب سعر البيع.', optional=True),
        click('#submitBtn', 'اضغط «حفظ المنتج».'),
    ], 'اكتب الاسم واختر القسم والسعر ثم «حفظ المنتج». كود المنتج يُولَّد تلقائياً، وباقي الخانات اختيارية.\n'
       '- هذه الصفحة لتعريف الصنف فقط. الكميات تُضاف من فاتورة الشراء أو حركة المخزون.',
        see=('recipe', 'modifiers', 'purchase'), popular=55),

    lesson('edit-product', 'تعديل سعر صنف', '''اغير سعر القهوة
        غير سعر منتج
        تعديل صنف
        رفع السعر''', PRODUCTS, [
        fill('@search', 'اكتب اسم الصنف.', PRODUCTS),
        click('تصفية', 'اضغط «تصفية».'),
        click('>product_update', 'اضغط رمز التعديل أمام الصنف.', dynamic=True),
        fill('@price_retail', 'اكتب السعر الجديد.', 'product_update', dynamic=True),
        click('#submitBtn', 'اضغط «حفظ المنتج».', dynamic=True),
    ], 'ابحث عن الصنف واضغط رمز التعديل وغيّر السعر واحفظ. الفواتير القديمة لا تتغير.', needs='product_update', see=('bulk-price',), popular=48),

    lesson('bulk-price', 'تغيير أسعار كل الأصناف مرة واحدة', '''ازود الاسعار كلها
        رفع اسعار المنيو
        زيادة ١٠ في المية''', 'bulk_price_manage', [
        fill('@category', 'اختر قسماً إذا أردت تغيير قسم واحد فقط.', 'bulk_price_manage', optional=True),
        fill('#ruleValue', 'اكتب القيمة بالجنيه.'),
        click('!applyRule(', 'اختر «زيادة» أو «نقصان» أو «تثبيت السعر». الأسعار تتغير في الجدول ولم تُحفظ بعد.'),
        click('!saveAllPrices()', 'راجع الأسعار ثم «حفظ التعديلات».'),
    ], 'من «إدارة المنتجات» ثم «الأسعار»: اكتب القيمة واختر زيادة أو نقصان وراجع الجدول ثم «حفظ التعديلات».\n- القيمة بالجنيه وليست نسبة مئوية: «5» تزيد كل صنف خمسة جنيهات.', see=('edit-product',)),

    lesson('delete-product', 'حذف صنف أو إيقاف بيعه', '''امسح منتج
        اخفي صنف من الكاشير
        صنف مش بنبيعه تاني''', PRODUCTS, [
        fill('@search', 'اكتب اسم الصنف.', PRODUCTS),
        click('تصفية', 'اضغط «تصفية».'),
        click('>product_update', 'اضغط رمز التعديل أمام الصنف.', dynamic=True),
        look('@is_active', 'ألغِ تحديد «نشط» ليختفي من الكاشير مع بقاء فواتيره السابقة.', 'product_update', dynamic=True),
        click('#submitBtn', 'اضغط «حفظ المنتج».', dynamic=True),
    ], 'الأفضل إيقاف الصنف بدلاً من حذفه: من التعديل ألغِ «نشط» واحفظ، فيختفي من الكاشير وتبقى تقاريره صحيحة.\n- يوجد أيضاً زر حذف في قائمة الأصناف، وإذا كان للصنف فواتير سابقة فالنظام يوقفه بدلاً من حذفه.', needs='product_update'),

    lesson('import-products', 'استيراد الأصناف من إكسيل', '''ارفع المنيو من اكسيل
        عندي ملف منتجات''', PRODUCTS, [
        click('خيارات إضافية', 'افتح «خيارات إضافية».', PRODUCTS),
        click('استيراد منتجات', 'اضغط «استيراد منتجات».'),
        look('قالب Excel', 'نزّل القالب واملأه بنفس الأعمدة.', dynamic=True),
        fill('@excel_file', 'اختر الملف.', dynamic=True),
        click('رفع واستيراد', 'اضغط «رفع واستيراد».', dynamic=True),
    ], 'من «إدارة المنتجات» ثم «خيارات إضافية» ثم «استيراد منتجات»: نزّل القالب واملأه ثم ارفعه.', needs='import_products_excel'),

    lesson('export-products', 'تصدير الأصناف إلى إكسيل', '''نزل المنيو اكسيل
        قايمة الاسعار ملف''', PRODUCTS, [
        click('خيارات إضافية', 'افتح «خيارات إضافية».', PRODUCTS),
        click('!exportData(', 'اختر نوع الملف: Excel أو CSV أو PDF.'),
    ], 'من «إدارة المنتجات» ثم «خيارات إضافية» اختر «تصدير Excel» أو CSV أو PDF.', needs='export_products_excel'),

    lesson('print-barcode', 'طباعة باركود للأصناف', '''ملصق باركود
        اطبع استيكر''', PRODUCTS, [
        look('#selectAll', 'حدد الأصناف المطلوبة من المربعات بجانبها.', PRODUCTS),
        click('!printBarcodes()', 'اضغط «طباعة باركود».', dynamic=True),
        click('!printNow()', 'اختر نوع الورق وما يظهر على الملصق ثم «طباعة الآن».', 'barcode_generator', dynamic=True, also='@printer_format || #chk-name || #chk-barcode || #chk-price || #chk-size || #products-list'),
    ], 'من «إدارة المنتجات» حدد الأصناف ثم «طباعة باركود»، واختر نوع الورق ثم اطبع.', needs='barcode_generator'),

    lesson('add-category', 'إضافة قسم للمنيو', '''قسم جديد في الكافيه
        فئة جديدة''', 'category_create', [
        fill('@name', 'اكتب اسم القسم.', 'category_create'),
        look('@is_menu_category', 'فعّله إذا كانت أصناف القسم تُحضَّر عند الطلب (مثل المشروبات) فلا يُحسب لها رصيد.'),
        click('حفظ', 'اضغط «حفظ».'),
    ], 'اكتب اسم القسم، وفعّل «قسم منيو» إذا كانت أصنافه تُحضَّر عند الطلب، ثم «حفظ».', see=('add-product',)),

    lesson('sizes', 'إضافة حجم أو مقاس', '''حجم كبير جديد
        مقاس جديد''', 'size_list', [
        fill('@name', 'اكتب اسم الحجم.', 'size_list'),
        click('إضافة', 'اضغط «إضافة». ثم استخدمه من صفحة الصنف بتفعيل الأحجام.'),
    ], 'أضف الحجم من «الأحجام»، ثم من صفحة الصنف فعّل أن له أحجاماً واكتب سعر كل حجم.'),

    lesson('add-unit', 'إضافة وحدة قياس', '''وحدة جديدة كرتونة''', 'unit_list', [
        fill('@name', 'اكتب اسم الوحدة.', 'unit_list'),
        fill('@abbreviation', 'اكتب اختصارها.'),
        click('إضافة', 'اضغط «إضافة».'),
    ], 'اكتب اسم الوحدة واختصارها ثم «إضافة».'),

    lesson('modifiers', 'إضافة اختيارات للصنف (سكر، حليب، إضافات)', '''مستوى السكر
        اختيار نوع اللبن
        اضافة شوت بسعر زيادة''', 'restaurant:modifier_group_create', [
        fill('@name', 'اكتب اسم المجموعة، مثل «مستوى السكر».', 'restaurant:modifier_group_create'),
        look('@is_required', 'فعّل «إجباري» إذا كان يجب الاختيار قبل إضافة الصنف.'),
        click('+ إضافة خيار', 'اضغط «+ إضافة خيار».'),
        fill('@option_name', 'اكتب اسم الخيار وفرق السعر إن وجد، وكرر «+ إضافة خيار» لكل خيار آخر.', dynamic=True, also='@option_price_delta || + إضافة خيار'),
        click('حفظ المجموعة', 'حدد الأصناف أو الأقسام التي تظهر لها ثم «حفظ المجموعة».', also='form'),
    ], 'أنشئ مجموعة وخياراتها وأسعارها واربطها بالأصناف أو الأقسام، فتظهر تلقائياً عند الطلب في الكاشير والاستقبال.'),

    lesson('recipe', 'عمل وصفة لصنف', '''مكونات القهوة
        عايز الخامات تتخصم لوحدها
        ربط الصنف بالخامات''', 'restaurant:menu_recipe_list', [
        click('>restaurant:recipe_edit', 'اختر الصنف.', 'restaurant:menu_recipe_list', dynamic=True),
        click("!addRow('ingredient')", 'اضغط «+ إضافة خامة» لكل مكوّن.', 'restaurant:recipe_edit', dynamic=True),
        fill('@ingredient_id', 'اختر الخامة واكتب الكمية التي يستهلكها صنف واحد ووحدتها.', dynamic=True, also='@quantity || @unit'),
        click('حفظ الوصفة', 'اضغط «حفظ الوصفة».', dynamic=True),
    ], 'أضف الخامات أولاً من «المواد الخام»، ثم من «الوصفات» اختر الصنف وأضف مكوناته وكمياتها. '
       'بعدها تُخصم الخامات من المخزون تلقائياً مع كل بيع. الوصفة اختيارية.',
        needs='restaurant:recipe_edit', see=('add-raw', 'page:restaurant:raw_material_usage_report')),

    lesson('add-raw', 'إضافة مادة خام', '''اضيف بن
        خامة جديدة
        تعريف لبن وسكر''', 'raw_material_create', [
        fill('@name', 'اكتب اسم الخامة.', 'raw_material_create'),
        fill('@unit_measure', 'اختر وحدة القياس.'),
        fill('@low_stock_threshold', 'اكتب الكمية التي ينبهك النظام عند الوصول إليها.', optional=True),
        click('حفظ', 'اضغط «حفظ».'),
    ], 'اكتب اسم الخامة ووحدتها وحد التنبيه ثم «حفظ». الكمية تُضاف بفاتورة شراء.', see=('purchase', 'recipe')),

    lesson('purchase', 'تسجيل فاتورة شراء', '''اشتريت بضاعة
        وصلت بضاعة من المورد
        ادخل مشتريات
        ازود كمية صنف
        اضيف كمية للمخزون
        شراء بن ولبن''', PURCHASE, [
        fill('#supplierSelect', 'اختر المورد.', PURCHASE),
        fill('#warehouseSelect', 'اختر المخزن الذي ستدخله البضاعة.'),
        fill('#productSearch', 'ابحث عن الصنف أو الخامة واختره، ثم اكتب الكمية وسعر الشراء في الجدول. وكرر لباقي الأصناف.', also='#cartItems'),
        click('#btnCash', 'اختر «نقدي» إذا دفعت الآن، أو «آجل» إذا سيُسجَّل ديناً للمورد.', instead='#btnCredit'),
        fill('#accountSelect', 'في النقدي اختر الحساب الذي دُفع منه.', optional=True),
        click('#submitBtn', 'راجع الإجمالي ثم «تأكيد الفاتورة».', needs='api_purchase_invoice_submit'),
    ], 'اختر المورد والمخزن، وأضف الأصناف بكمياتها وأسعارها، وحدد نقدي أو آجل، ثم «تأكيد الفاتورة». المخزون يزيد والتكلفة تتحدث تلقائياً.\n'
       '- «حفظ كمسودة» يحفظها دون أن تزيد المخزون حتى تؤكدها.',
        needs='api_purchase_invoice_submit', see=('add-supplier', 'pay-supplier', 'purchase-return'), popular=46),

    lesson('purchase-return', 'إرجاع بضاعة لمورد', '''بضاعة تالفة ارجعها للمورد
        مرتجع مشتريات''', 'purchase_return_create', [
        fill('#supplierSelect', 'اختر المورد.', 'purchase_return_create'),
        fill('#warehouseSelect', 'اختر المخزن.'),
        fill('#productSearch', 'ابحث عن الصنف واكتب الكمية المرتجعة.', also='#returnItems'),
        click('#submitBtn', 'حدد طريقة استرداد المبلغ ثم «تأكيد المرتجع».', also='#accountSelect'),
    ], 'من «مرتجع شراء» اختر المورد والمخزن والأصناف وطريقة الاسترداد ثم أكّد. المخزون ينقص ودين المورد يقل أو يُرد المبلغ.'),

    lesson('po', 'عمل أمر شراء واستلامه', '''اطلب بضاعة من المورد
        استلام بضاعة
        طلبية للمورد''', 'purchase_order_create', [
        fill('@supplier', 'اختر المورد.', 'purchase_order_create'),
        fill('@destination_warehouse', 'اختر المخزن الذي ستستلم فيه.'),
        click('!addRow()', 'اضغط «إضافة صنف» لكل صنف تطلبه.'),
        click('حفظ أمر الشراء', 'اختر كل صنف واكتب كميته وسعره، ثم اضغط «حفظ أمر الشراء». وعند وصول البضاعة افتح الأمر واضغط «استلام».', also='form'),
    ], 'اكتب الأمر واحفظه وأكّده. عند وصول البضاعة افتحه من «أوامر الشراء» ثم «استلام»، فيزيد المخزون بما استلمته. أمر الشراء وحده لا يزيد المخزون.', see=('purchase',)),

    lesson('add-supplier', 'إضافة مورد', '''مورد جديد
        تسجيل تاجر''', 'supplier_create', [
        fill('@name', 'اكتب اسم المورد أو الشركة.', 'supplier_create'),
        fill('@phone', 'اكتب رقم الهاتف.'),
        fill('@opening_balance', 'إذا كان له عليك مبلغ سابق فاكتبه هنا.', optional=True),
        click('حفظ المورد', 'اضغط «حفظ المورد».'),
    ], 'اكتب اسم المورد وهاتفه، وما له عليك من قبل إن وجد، ثم «حفظ المورد».', see=('purchase',)),

    lesson('pay-supplier', 'سداد مبلغ لمورد', '''ادفع للمورد
        سداد دين المورد
        دفعت للتاجر''', 'supplier_list', [
        click('>supplier_profile', 'افتح ملف المورد.', 'supplier_list', dynamic=True),
        click('#openPayModal || !openPayModal(', 'اضغط زر السداد.', 'supplier_profile', dynamic=True),
        fill('@amount', 'اكتب المبلغ المدفوع.', dynamic=True),
        click('#paySubmitBtn', 'اختر الحساب الذي تدفع منه ثم أكّد.', dynamic=True, also='form'),
    ], 'افتح ملف المورد ثم زر السداد، واكتب المبلغ والحساب الذي دُفع منه ثم أكّد.', needs='supplier_add_payment', see=('page:ap_aging',)),

    lesson('stock-move', 'إضافة كمية أو تسجيل هالك يدوياً', '''صنف اتكسر
        هالك
        صرف من المخزن
        بضاعة تلفت
        زود كمية من غير فاتورة''', 'transaction_create', [
        fill('@warehouse', 'اختر المخزن.', 'transaction_create'),
        fill('#productSearch', 'ابحث عن الصنف واختره.'),
        click("!selectType('", 'اختر نوع الحركة: إضافة أو صرف أو مرتجع. للهالك اختر «صرف».'),
        fill('@quantity', 'اكتب الكمية.'),
        fill('@note', 'اكتب السبب، مثل «تالف».', optional=True),
        click('حفظ الحركة', 'اضغط «حفظ الحركة».'),
    ], 'من «إضافة حركة مخزون» اختر المخزن والصنف والنوع والكمية واكتب السبب. لما اشتريته من مورد استخدم فاتورة الشراء لتُحسب التكلفة.', see=('purchase', 'stocktake')),

    lesson('stocktake', 'عمل جرد للمخزون', '''اجرد المخزن
        عد البضاعة
        جرد اخر الشهر
        المخزون مش مظبوط''', 'stocktake_list', [
        fill('@warehouse_id', 'اختر المخزن.', 'stocktake_list'),
        click('+ بدء جرد جديد', 'اضغط «+ بدء جرد جديد».', needs='stocktake_create'),
        look('حفظ الجرد', 'اكتب الكمية التي عددتها فعلاً أمام كل صنف، ثم «حفظ الجرد». يمكنك الحفظ والعودة لاحقاً.', 'stocktake_detail', dynamic=True, also='form'),
        click('اعتماد الجرد وتسوية المخزون', 'راجع الفروق ثم اضغط «اعتماد الجرد وتسوية المخزون».', dynamic=True, needs='stocktake_apply',
              warn='بعد الاعتماد يتغير رصيد المخزون إلى الأرقام التي كتبتها، ولا يمكن تعديل هذا الجرد.'),
    ], 'ابدأ جرداً جديداً للمخزن، واكتب الكمية الفعلية أمام كل صنف واحفظ، ثم راجع الفروق و«اعتماد الجرد وتسوية المخزون».',
        needs='stocktake_create', see=('stock-move', 'page:bulk_audit'), popular=44),

    lesson('add-warehouse', 'إضافة مخزن', '''مخزن تاني
        فرع تخزين جديد''', 'warehouse_create', [
        fill('@name', 'اكتب اسم المخزن.', 'warehouse_create'),
        look('@is_sales_point', 'فعّله إذا كان البيع يتم منه مباشرة.'),
        click('حفظ المخزن', 'اضغط «حفظ المخزن».'),
    ], 'اكتب اسم المخزن ونوعه، وحدد هل هو نقطة بيع، ثم «حفظ المخزن».', see=('stock-transfer',)),

    lesson('stock-transfer', 'نقل بضاعة بين مخزنين', '''تحويل مخزون
        انقل من المخزن للكافيه''', 'stock_transfer_single', [
        fill('@from_warehouse', 'اختر المخزن الذي تخرج منه البضاعة.', 'stock_transfer_single'),
        fill('@to_warehouse', 'اختر المخزن الذي تدخل إليه.'),
        fill('@product', 'اختر الصنف.'),
        fill('@quantity', 'اكتب الكمية.'),
        click('تأكيد التحويل', 'اضغط «تأكيد التحويل».'),
    ], 'اختر المخزنين والصنف والكمية ثم «تأكيد التحويل». ولأكثر من صنف استخدم «تحويل مخزون مجمع» من صفحة المخازن.', see=('page:stock_transfer',)),
]

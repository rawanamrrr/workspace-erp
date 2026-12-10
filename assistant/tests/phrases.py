"""Questions the way staff really type them -> the entries that count as a right answer.
None of these is copied from the content files; slips of the finger are on purpose."""
PHRASES = '''
ازاي اسجل دخول زبون | checkin
عميل جديد وصل اعمل ايه | checkin add-customer
ازاى ادخل واحد يقعد | checkin
الزبون عايز يحاسب ويمشي | finish-visit
ازاي اقفل حساب عميل | finish-visit
عايزه احاسب الزبون | finish-visit
ازاي اعمل حجز لبكره | book
عايز احزج قاعه | book
حجز غرفه اجتماعات الاسبوع الجاي | book
صاحب الحجز جه | booking-arrived
الحجز مجاش | booking-noshow cancel-booking
ازاي الغي حجز | cancel-booking
اغير معاد الحجز | edit-booking
اخد عربون من العميل | booking-deposit
زبون قاعد عايز قهوه | cafe-order
اضيف مشروب لحد قاعد | cafe-order
العميل عايز يقعد ساعه زياده | extend
ازاي اوقف الوقت لعميل خرج يصلي | pause
انقل عميل من مكان لمكان | move
واحد صاحبه جه يقعد معاه | add-person
نسيت اقفل جلسه من امبارح | late-checkout
دخلت عميل بالغلط | cancel-visit
كل واحد هيدفع لوحده | split-bill
ازاي ابيع باقه | sell-sub
عميل عايز اشتراك شهري | sell-sub
الباقه بتاعت العميل خلصت عايز يجدد | renew-sub
اجمد اشتراك عميل | freeze-sub
عايز ازود ساعات لعميل | adjust-sub
ازاي اعمل كود خصم | add-code
العميل معاه كود خصم | use-code
كود الخصم مش شغال | fix-code
اضيف غرفه جديده | add-space
اغير سعر الساعه | edit-space time-prices
سعر مختلف يوم الجمعه | time-prices
اعمل باقه جديده | add-plan
ازاي افتح شيفت | open-shift
ازاي افتح الورديه | open-shift
اقفل الشيفت ازاي | close-shift
تقفيل الورديه | close-shift
عايز اعرف الدرج فيه كام من غير ما اقفل | x-report
فيه عجز في الدرج | why-shortage
الدرج ناقص فلوس | why-shortage
ابيع مشروب من الكاشير | sell
اعمل خصم على فاتوره | pos-discount
العميل هيدفع جزء كاش وجزء فيزا | pos-split-pay
بيع بالاجل | pos-credit
اطبع فاتوره قديمه | reprint
الفاتوره مطبعتش | fix-print
الطابعه مش بتطبع | fix-print
الطباعه مش شغاله | fix-print
ازاي اعمل مرتجع | refund
زبون عايز يرجع حاجه | refund
ازاي احذف فاتوره | void-invoice
الغاء فاتوره | void-invoice
اسجل مصروف | expense
صرفت فلوس على نظافه | expense
اضيف عميل | add-customer
عميل عليه فلوس وجاي يدفعها | customer-pay
كشف حساب عميل | customer-statement page:customer_statement
مين عليه فلوس | page:ar_aging
صاحب المكان سحب فلوس | withdraw
احول فلوس من الدرج للخزنه | transfer-money
اصرف مرتب موظف | pay-salary
اخصم يوم من مرتب موظف | payslip
سلفه لموظف | advance
اسجل غياب | attendance
جهاز البصمه مش بيسحب | sync-device
اضيف منتج | add-product
ضيف مشروب جديد للمنيو | add-product
اغير سعر القهوه | edit-product
عايز ازود الاسعار كلها | bulk-price
اعمل وصفه للقهوه | recipe
اشتريت بن ازاي اسجله | purchase
فاتوره شرا جديده | purchase
ازاي اعمل جرد | stocktake
المخزون غلط | fix-stock-wrong stocktake
حاجه اتكسرت اشيلها من المخزن | stock-move
ادفع لمورد | pay-supplier
اضافه مورد | add-supplier
ايه الاصناف اللي قربت تخلص | page:low_stock_report page:stock_alerts low-threshold
اعمل يوزر لموظف جديد | add-user
موظف نسي كلمه السر | reset-password fix-login
عايز اغير الباسورد | change-password reset-password
امنع الكاشير يشوف الارباح | user-menu edit-role
اغير لوجو المكان | shop-info
اخد باك اب | backup
نسخه احتياطيه | backup
ارجع نسخه احتياطيه قديمه | restore
افتح السيستم من الموبايل | phone-access
الموبايل مش راضي يفتح السيستم | fix-phone
السيستم بطئ | fix-slow
عايز تقرير المبيعات | page:workspace:reports page:order_list page:financial:daily_summary page:sold_items_report
الربح الشهر ده كام | page:financial:profitability page:financial:income_statement profit-how
يعني ايه نقطه التعادل | break-even
الوقت بيتحسب ازاي | how-time
الفرق بين الدرج والخزنه | drawer-safe
يعني ايه ورديه | shift-meaning
الضريبه بتتحسب ازاي | vat-how
باسورد الواي فاي للزبون | wifi-visitor
النت قاطع السيستم هيشتغل | offline
مش لاقي صفحه العملاء | fix-menu-missing page:customer_list
بيقولي لا توجد ورديه مفتوحه | fix-no-shift
بيقول العميل لديه جلسه مفتوحه | fix-open-session
الاشتراك مش ظاهر عند الدخول | fix-sub-missing
مين حذف الفاتوره | who-did page:voided_register page:audit_log
اختصارات الكاشير | shortcuts
السيستم طالب تفعيل | activate fix-locked
ابعت اشعار للموظفين | broadcast
اغير لون السيستم | colors
ازاي اخلي الكاشير يقفل الورديه | set:shifts.cashier_can_close_shift edit-role
تقريب الوقت كل كام دقيقه | set:workspace.rounding_minutes how-time
كام واحد موجود دلوقتي | page:workspace:bookings page:dashboard page:workspace:board
اطلع بره الحساب | logout-how
اشوف زيارات عميل قديمه | page:workspace:history page:customer_detail
حضور عميل معاه اشتراك | checkin-sub
how to open shift | open-shift
close shift | close-shift
refund | refund
add customer | add-customer
backup | backup
'''

NONSENSE = '''
مين كسب الماتش امبارح
عاصمه فرنسا ايه
احكيلي نكته
الجو عامل ايه النهارده
اطبخ مكرونه ازاي
asdfgh qwerty
'''


def phrases():
    for line in PHRASES.strip().splitlines():
        q, keys = line.split('|')
        yield q.strip(), set(keys.split())

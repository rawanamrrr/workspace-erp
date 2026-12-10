"""Everyday questions and the entries that answer them (- : not ours). The right one must be
answered or offered, and none may be answered with something else."""
EVERYDAY = '''
بنتين جم يذاكروا اعملهم ايه على السيستم | checkin
الزبونة دي عندها عشر ساعات مدفوعة قبل كده احسبلها منهم | checkin-sub
هات لي كوباية شاي على حساب اللي في القاعة الكبيرة | cafe-order
اللي في الروم خلصوا ورايحين | finish-visit
عايزين يدفعوا كل واحد لوحده | split-bill
حد منهم قام مشي وسابهم | person-leaves
صاحبته جت قعدت معاه | add-person checkin
بيصلي وراجع خليه ما يتحسبش | pause
غيروا رايهم وعايزين اوضة اكبر | move
عايز يزود ساعة على وقته | extend
سجلت واحد بالغلط امسحه | cancel-visit void-invoice
قفلت عليه وهو لسه ما مشيش | reopen-visit late-checkout
نسيت اقفل زبون من امبارح بالليل | late-checkout
شركة عايزة تاخد القاعة يوم السبت الصبح | book
دفعولي تحت حساب القاعة | booking-deposit part-pay
الناس اللي حاجزين وصلوا | booking-arrived
محدش جه في ميعاده | booking-noshow
عايز يخلي حجزه بعد بكرة بدل بكرة | edit-booking
لغوا حجز القاعة | cancel-booking
القاعات فاضية النهارده ولا لا | page:workspace:bookings page:workspace:board
اشتراك جديد لطالبة | sell-sub
خلصت ساعاتها وعايزة زيهم تاني | renew-sub
هتسافر اسبوعين وقف اشتراكها | freeze-sub
نعوض المشترك بيومين | adjust-sub
عايز يلغي اشتراكه | stop-sub
فاضل لها كام ساعة | page:workspace:subscriptions
عايز اعمل اشتراك اسبوعي | add-plan sell-sub
الباقة الشهرية سعرها زاد | edit-plan
كود بخمسين جنيه خصم | add-code
عندنا روم جديدة فتحناها | add-space
الساعة كانت ب 20 وبقت 25 | edit-space
بعد الساعة 6 السعر يزيد | time-prices
قعد 70 دقيقة هيدفع كام | how-time
ليه حسبله ساعتين وهو قاعد ساعة ونص | how-time
الباسورد بتاع النت يا فندم | wifi-visitor
النت وقف عند الزبون ومحتاج كود | fix-wifi wifi-visitor
هبدأ شغلي دلوقتي | open-shift
خلصت شغل وماشي | close-shift logout-how
معايا كام في الدرج المفروض | x-report expected-drawer
الدرج ناقص ميت جنيه | why-shortage
اتنين شغالين مع بعض نفتح شيفتين | one-shift
واحد خد لاتيه ومشي | sell
الزبون عايز يتشال له عشرة جنيه من الحساب | pos-discount
معاه نص المبلغ كاش والباقي كارت | pos-split-pay
حطها على الحساب لحد اخر الشهر | pos-credit pay-credit
سيب الطلب ده معلق شوية | pos-draft
اللبن بيقولي مفيش وهو موجود | fix-out-of-stock fix-stock-wrong
محتاج نسخة من فاتورة الاسبوع اللي فات | reprint page:order_list
كتبت كابتشينو وهو لاتيه بعد ما حفظت | edit-invoice
الفاتورة دي اتعملت مرتين | void-invoice
رجعله فلوس القهوة | refund
اشترينا لمبات للمكان | expense
السباك خد 100 جنيه | expense
كتبت المصروف برقم غلط | edit-expense
صاحب الشغل خد الفين جنيه من الكاش | withdraw
ودينا ايراد الاسبوع البنك | transfer-money
حطينا 500 فكة في الدرج | deposit-money
عايز اعرف امبارح دخل كام | page:financial:daily_summary page:order_list page:dashboard page:workspace:reports
الشهر ده احسن ولا اللي فات | page:financial:sales_analytics
احنا كسبانين ولا خسرانين | page:financial:profitability page:financial:income_statement
انهي مشروب ماشي اكتر | page:restaurant:product_sales_report
كام لاتيه بعناه الاسبوع ده | page:sold_items_list page:sold_items_report page:restaurant:product_sales_report
انزل التقرير ده على الجهاز اكسيل | export-reports
زود ضريبة القيمة المضافة على الفواتير | set:tax.vat_rate
مش عايز حد يلعب في حسابات الشهر اللي فات | lock-period
زبون جديد رقمه 010 | add-customer
نمرة الزبون اتغيرت | edit-customer
الزبون ده دايما بياخد خصم 10 | customer-discount
محمد سدد الدين اللي عليه | customer-pay
مين لسه ما دفعش | page:ar_aging
حساب احمد وصل كام | page:customer_detail customer-statement page:customer_statement finish-visit
ابعتله على الواتس حسابه | whatsapp
مش عايزه يستلف اكتر من 300 | credit-limit
نزلنا موهيتو في المنيو | add-product
الاسبريسو سعره بقى 35 | edit-product
كل حاجة في المنيو تزيد خمسة جنيه | bulk-price
مبقيناش نبيع كيك شيله | delete-product
القهوة وسط وكبير | sizes
عايز اختار لبن نباتي مع القهوة | modifiers
كل فنجان ينقص 18 جرام بن | recipe
وصلت بضاعة من التاجر | purchase
البضاعة طلعت بايظة رجعتها | purchase-return
كلم المورد يبعت 10 كيلو بن | po
ادينا المورد 1000 جنيه من حسابه | pay-supplier
احنا مديونين لمين | page:ap_aging
كوباية اتكسرت | stock-move
عديت البن لقيته اقل | stocktake fix-stock-wrong
محتاجين نشتري ايه النهارده | page:low_stock_report page:stock_alerts
السكر قرب يخلص نبهني | low-threshold
بنت جديدة هتشتغل ريسبشن | add-user
واحد ساب الشغل | edit-user
الموظف مش فاكر الرقم السري | reset-password fix-login
مش عايز الكاشير يشوف المكسب | user-menu edit-role
الكاشير ما يخصمش من غيري | no-discount
مين اللي مسح الفاتورة | who-did page:voided_register page:audit_log
احمد عايز 500 من مرتبه بدري | advance
اديله بونص 200 | payslip
سارة ما جتش النهارده | attendance
الموظف اتاخر نص ساعة | attendance page:financial:attendance_settings
البصمة ما سحبتش النهارده | sync-device
العنوان اللي على الفاتورة غلط | shop-info
اكتب انستجرامنا تحت الفاتورة | receipt-text
الورق بيطلع فاضي من الطابعة | fix-print
مفيش حاجة بتتطبع | fix-print
عندي طابعة جديدة اعرفها عليه | printer
خايف كل حاجة تتمسح | backup data-safe
جبت لابتوب جديد عايز الشغل عليه | new-pc phone-access
افتحه على تليفوني | phone-access
اشوف المحل وانا في البيت | from-home
النت مقطوع نشتغل عادي | offline
بيقولي الترخيص انتهى | fix-locked activate
محتاج حد من الدعم | support
البرنامج واقف ومش بيتحرك | fix-slow
عايز اطلع من حسابي | logout-how
ليه كل شوية يطلب الباسورد | auto-logout
مش شايف المخزون عندي في القايمة | fix-menu-missing
الايجار كل شهر اعمله ازاي | repeat-expense expense
النور قطع والزباين قاعدين | power-cut
الزبون بيكلمني بقلة ادب مش عايزه تاني | customer-block
عندي جهازين بلايستيشن عايز احسبهم | games-space
زبون بيشتكي ان الحساب غالي | how-time finish-visit
ازاي اخلي العملاء يحجزوا من النت | api-what
ينفع اغير وقت دخوله | entry-time
حطيت عصير على حساب واحد بالغلط | wrong-item
تقرير الشيفت يوصلني على الميل | email-setup
اشغل السكانر | scan
قيمة البضاعة اللي في المخزن | page:stock_valuation
عايز اوقف السيستم واروح | close-app close-shift
احسن مطعم في القاهرة | -
مين رئيس الجمهورية | -
تذكرة طيران لدبي | -
ايه رايك في الزمالك | -
اكتبلي رسالة حب | -
وصفة المكرونة بالبشاميل | -
فيه جروب داخل خمس افراد | checkin
واحدة عايزة تقعد تشتغل على اللابتوب | checkin
زبون بيسأل الساعة بكام |  edit-space how-time page:workspace:board
واحد من المشتركين وصل | checkin-sub
الناس اللي جوه عايزين اندومي | cafe-order
واحد من القاعة عايز مية | cafe-order
خلاص هما قايمين يمشوا | finish-visit
الحساب لو سمحت للي قاعد في الغرفة | finish-visit
هيدفع دلوقتي ويفضل قاعد | part-pay
عايزين فاتورتين منفصلتين | split-bill
زميله لحق بيه وقعد | add-person checkin
اربعة قاعدين وواحد مشي | person-leaves
راح يجيب اكل وهيرجع | pause
مكيف القاعة عطل عايز انقلهم | move
هيكملوا لحد الساعة 9 | extend
دخلت الزبون على مكان غلط | move cancel-visit
حاسبت واحد وهو لسه قاعد | reopen-visit
لقيت واحد مفتوح من يومين | late-checkout
مدرس عايز القاعة كل يوم تلات | book
اكدلي الحجز بتاع بكرة | confirm-booking
اخدت من العميل 300 عربون | booking-deposit
صاحبة الحجز جت | booking-arrived
الحجز معاده عدى ومجاش | booking-noshow
اخر الحجز ساعة | edit-booking
مش عايزين الحجز خلاص | cancel-booking
عايز العربون بتاعه بعد ما لغى | cancel-booking booking-deposit
في اوضة فاضية الساعة 4 | page:workspace:bookings page:workspace:board
باقة العشرين ساعة لواحد | sell-sub
مشترك بقاله شهر وخلص عايز يكمل | renew-sub
وقفلي اشتراك احمد لحد ما يرجع | freeze-sub
الاشتراك اتخصم منه ساعة بالغلط | adjust-sub
مش عايز الاشتراك ورجعوله فلوسه | stop-sub
باقي كام يوم في اشتراك منى | page:workspace:subscriptions page:workspace:subscription_detail page:customer_detail
نعمل باقة رمضان | add-plan
عايز اعمل كود للجامعة | add-code
الكود مش شغال عند العميل | fix-code fix-wifi
عندنا غرفتين جداد | add-space
غرفة الاجتماعات بقت ب 150 في الساعة | edit-space
يوم الجمعة ارخص | time-prices
قعد ربع ساعة بس | how-time
الواي فاي بتاع الزباين | wifi-visitor
بداية الوردية الصبح | open-shift
زميلي جاي يستلم مني | close-shift
محصلين كام من الصبح | x-report page:financial:daily_summary page:dashboard
الكاش طلع زيادة 50 | why-shortage
بيع ازازة مية بره | sell
نزل للزبون 15 في المية | pos-discount
فيزا وكاش مع بعض | pos-split-pay
الزبون هيعدي يدفع بعدين | pos-credit pay-credit
الفاتورة ضاعت من العميل | reprint
سجلتها فيزا وهي كاش | edit-invoice
عملت اوردر بالغلط وحفظته | void-invoice edit-invoice
العصير طلع وحش ورجعه | refund
دفعنا النت 400 | expense
جبنا منظفات | expense
الشريك خد نصيبه | withdraw
حولنا من فودافون كاش للخزنة | transfer-money
كام في الخزنة دلوقتي | page:financial:dashboard page:financial:account_list
حصلنا كام امبارح | page:financial:daily_summary page:order_list page:financial:shift_history
عايز اشوف المكسب الصافي | page:financial:income_statement page:financial:profitability profit-how
اكتر يوم بيكون زحمة | page:workspace:reports
اطبع التقرير | export-reports
اشيل الضريبة من الفواتير | set:tax.vat_rate
سجل بنت جديدة اول مرة تيجي | add-customer checkin
اسم العميلة غلط | edit-customer
دفعت اللي كان عليها | customer-pay
عايز كشف بكل اللي اشتراه | customer-statement page:customer_detail page:customer_statement
فكره يدفع على الواتساب | whatsapp
عملنا ساندوتش جديد | add-product
الشاي غلي | edit-product
عايز اعلي الاسعار شوية | bulk-price edit-product
الكيك خلص من المنيو مش هنعمله تاني | delete-product
قهوة دبل وسنجل | sizes
سكر زيادة على المشروب | modifiers
اللاتيه بياخد لبن قد ايه | recipe
جبت 5 كيلو سكر | purchase
التاجر عايز فلوسه | pay-supplier page:ap_aging
رجعنا للتاجر كرتونة | purchase-return
كرتونة لبن حمضت | stock-move
عايز اعد المخزن كله | stocktake
ايه الحاجات اللي خلصت | page:low_stock_report page:stock_alerts
الولد الجديد عايز يدخل على السيستم | add-user
الكاشير القديم مشي امنعه يدخل | edit-user
هند نسيت الباسورد | reset-password fix-login
عايز اغير الرقم السري بتاعي | change-password
خلي الريسبشن ما يشوفش الحسابات | user-menu edit-role
مين عمل الحركة دي | who-did page:audit_log
اقبض الناس | pay-salary
واحد خد سلفة 300 | advance
اخصم منه يومين | payslip
النهارده اجازة احمد | attendance
الصورة اللي فوق الفاتورة اغيرها | shop-info
الطابعة بتعمل صوت ومش بتطبع | fix-print
احفظ الشغل كله على فلاشة | backup
رجع الداتا القديمة | restore
التابلت يفتح عليه ازاي | phone-access
اتابع الشغل وانا مسافر | from-home
من غير نت ينفع | offline
السيستم قافل وعايز كود | fix-locked activate
مين اكلمه لو فيه عطل | support
كل حاجة بطيئة | fix-slow
غير المستخدم | logout-how edit-user
ازاي اخرج من السيستم | logout-how close-app
الكهربا رجعت هل الوقت اتحسب | power-cut
جالي مصروف ايجار | expense repeat-expense
البلياردو بكام الساعة | games-space edit-space
عايز ميزة الحجز اون لاين | api-what
صورة القهوة في المنيو | product-photo
ترجم السيستم انجليزي | dark-lang
نقاط للعميل كل زيارة | loyalty
اربط الباركود ريدر | scan
الموظف يعمل خصم لحد كام | no-discount
مين كسب الدوري | -
كام الساعة في امريكا | -
عايز اتجوز | -
احسن موبايل اشتريه | -
سعر الدولار كام | - currency
ازاي اخس | -
زباين جداد على الباب | checkin
دكتور معاه كارت اشتراك | checkin-sub
زود واحد نسكافيه لترابيزة محمد | cafe-order
خلص مذاكرة وعايز يمشي | finish-visit
هما تلاتة وكل واحد معاه فلوسه | split-bill
العداد لسه ماشي وهو طلع يشرب سيجارة | pause
يتنقل جنب الشباك | move
عايز نص ساعة زيادة في الروم | extend
لسه مسجل واحد ولقيته مش عايز يقعد | cancel-visit
محاضرة يوم الحد من 2 ل 6 | book
حجز قاعة التدريب اتأجل | edit-booking
الحجز اتلغى | cancel-booking
عايز اشتراك شهري | sell-sub
كام مشترك شغال دلوقتي | page:workspace:subscriptions
وقف الاشتراك عشان عنده عملية | freeze-sub
سعر جديد للقاعة الكبيرة | edit-space
سعر ليلي للمكان | time-prices
الساعة والربع بتتحسب ساعة ونص | how-time
باسورد الواي فاي كام | wifi-visitor
هستلم من زميلي الصبح | open-shift
عايز اقفل واروح | close-shift close-app
الدرج مش مظبوط خمسين جنيه | why-shortage
اتنين سبريسو تيك اواي | sell
انزل للزبون شوية | pos-discount
الزبون معاه 30 بس والحساب 50 | pay-credit pos-credit
عايز اطبع فاتورة رقم 120 | reprint page:order_list
اعدل فاتورة امبارح | edit-invoice
زبونة عايزة ترجع الكيكة | refund
اشترينا كراسي جديدة | expense
اسجل فاتورة الغاز | expense
المدير سحب من الخزنة | withdraw
رحت حطيت الفلوس في البنك | transfer-money
عايز اعرف مبيعات يوم التلات | page:order_list page:financial:daily_summary page:financial:sales_analytics
ربحنا كام في مايو | page:financial:profitability page:financial:income_statement
اعدل تليفون عميلة | edit-customer
زبون كان عليه 200 ودفعهم | customer-pay
مين عليه اكتر من الف | page:ar_aging
ادخل كرواسون في المنيو | add-product
العصير بقى ب 45 | edit-product
كوباية لارج | sizes
عايز احدد البن في كل كوباية | recipe
وصلنا لبن من المورد | purchase
رجعت للمورد لبن بايظ | purchase-return
فنجان وقع واتكسر | stock-move
فيه فرق في عدد العصاير | stocktake fix-stock-wrong
البن هيخلص امتى | page:raw_material_list page:low_stock_report page:stock_alerts low-threshold
اعمل اكونت للكاشير | add-user
الكاشير مش بيفتحله الباسورد | reset-password fix-login
موظفة الاستقبال بتشوف الارباح | user-menu edit-role who-sees
مين لغى الحجز ده | who-did page:audit_log
سجل ان كريم مجاش | attendance
مرتب كريم الشهر ده | pay-salary payslip page:financial:salary_list edit-salary
خصم غياب يوم | payslip page:financial:attendance_settings attendance
اللوجو مش حلو على الفاتورة | shop-info
الطابعة فصلت | fix-print
نقل البيانات على هارد | backup new-pc
اشغل السيستم على كمبيوتر تاني | phone-access new-pc
ليه السيستم بطيء كده | fix-slow
الاشتراك السنوي للبرنامج | activate page:license_activation
مش لاقي صفحة الموردين | fix-menu-missing page:supplier_list
رسالة غريبة طلعت على الشاشة | fix-page-error
شطرنج بالساعة | games-space
مين هيكسب الانتخابات | -
اغنية حلوة | -
درجة الحرارة كام | -
ازاي اتعلم انجليزي | -
'''

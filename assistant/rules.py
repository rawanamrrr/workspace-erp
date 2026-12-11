"""The simple, important questions, understood by what is wanted rather than by likeness.

«ازود قهوة على حساب الشخص» and «احط طلب للزبون» share no word, yet both are: ADD + CAFE +
PERSON. Each word is given its idea (IDEAS); a RULE names the ideas that must be there
(`A/B` either one, `!A` must not be there, `?A` may be there). The first rule that fits wins,
so the particular ones stand above the general ones; `~` after the keys means the words can be
meant in either way, so both are offered.

A question that also speaks of something the rule does not know is not answered outright:
the rule's entry is then only offered first.
"""
from functools import lru_cache

from .text import STOP, near, negated, normalize

IDEAS = '''
ADD: كتبت اربط ازود زود يزود نزود تزويد زودلي اضيف ضيف ضيفلي يضيف نضيف اضافه اضفت ضفت بتتضاف تتضاف يتضاف احط حط حطيت نحط انزل نزل ننزل اسجل سجل سجلي تسجيل يسجل ابعت اركب
NEW: جديد جديده جداد
BEGIN_FOR: اعمله اعمل اعملي نعمل عمل
REMOVE: حزف احزف اشيل شيل شيلي نشيل يشيل يتشال امسح مسح يمسح احذف حذف يحذف الغي يلغي الغاء لغي لغت كنسل ازاله
WRONG: غلط بالغلط غلطت خطا
CHANGE: اغير غير يغير تغيير اعدل عدل تعديل يعدل ابدل بدل اتغير اتغيرت اصلح اظبط
WHO: مين
TOGETHER: لوحده لوحدهم لوحدها
SEE: اشوف شوف نشوف اعرض عرض اعرف فين وين منين ادور الاقي قايمه تقرير وريني
PLACE: كافيه
CAFE: لبن بن سكر كافيه كافيهات كافتيريا مشروب مشروبات مشاريب اكل اكله اكلات قهوه شاي عصير نسكافيه كابتشينو لاتيه مياه ميه كيك كيكه ساندوتش سندوتش اسبريسو نسكافه بيبسي موكا كولا برجر بيتزا توست حلويات مشروبه اندومي كرواسون شيبسي
SOFT: ادي اديله شويه صافي القديمه قديمه قديم معايا معاه كلمه كلمة اللي فات اطلع طلع اتضاف ليست دول لسه المفروض احدد المحل كله كلها نص ربع بكره بعدين اتنين تلاته عند بيه فيها جنيه اكتب اكتبها اجيب رصيد كهربا كهربه نظافه ايجار غاز صيانه زاد زادت حاجات عندي يومي 
STATEMENT: كشف
GROUP_ALL: ناس
THING: حاجه حاجات
ORDER: طلب طلبات طلبيه اوردر اوردرات طلباته
ITEM: صنف اصناف منتج منتجات
MENU: منيو
PERSON: شخص اشخاص زبون زبونه زباين عميل عميله عملاء زاير زوار ضيف راجل بنت واحد واحده حد ناس طالب طالبه
SITTING: ترابيزه طاوله قاعد قاعده قاعدين جوه موجود موجودين
MORE_PEOPLE: صاحبهم صاحبه فرد افراد مجموعه انضم
SESSION: جلسه جلسات
BILL: فاتوره فواتير فاتورته
ACCOUNT: حساب حسابه حسابها حسابات
SETTLE: احاسب يحاسب نحاسب حاسب احسب محاسبه
END: اقفل قفل يقفل نقفل انهي ينهي انهاء اخلص اغلق اغلاق تقفيل
OPEN: افتح فتح يفتح نفتح افتحله
START: اشغل يشغل تشغيل ابدا يبدا بدا ابداله بدايه
COME: جه جت جاي جايه وصل وصلت داخل داخله
ENTER: ادخل دخول ادخال دخل يدخل دخلت
LEAVE: ماشي ماشيه يمشي هيمشي مشي خارج خروج
SIT: يقعد تقعد اقعد قعد يقعدوا
TIME: وقت الوقت عداد مده
HOURS: ساعات
HOUR: ساعه ساعات
EXTEND: يطول اطول امد مد تمديد يمد
STOP_IT: اوقف وقف ايقاف يوقف
MOVE: حول يحول انقل نقل ينقل يتنقل
ROOM: غرفه غرف اوضه اوض قاعه قاعات روم مكان
FREE: فاضي فاضيه فاضيين
SPLIT: اقسم تقسيم نقسم يقسم
BOOK: احجز حجز حجوزات يحجز حاجز حاجزين حجزه نحجز
DATE: ميعاد معاد موعد
SUB: اشتراك اشتراكات اشتراكه يشترك اشترك مشترك مشتركين باقه باقات باقته
RENEW: اجدد تجديد يجدد جدد اجدده
LEFT: باقي فاضل متبقي هيخلص يخلص خلص خلصت انتهي
PRICE: سعر اسعار تسعيره
SHIFT: وريده شفت شيفت ورديه ورديات شيفتات
DRAWER: درج
SAFE: خزنه خزينه
MONEY: فلوس مبلغ فلوسه كاش
INCOME: بعت جبنا اتباع حققنا جبنا_فلوس ايراد ايرادات ايرادنا مبيعات دخلي دخلنا دخلها حصيله حصلنا لمينا بعنا بيعنا عملنا عملت جابلنا جابت
PROFIT: ربح ارباح ارباحي مكسب مكاسب كسبت كسبنا كسب بيكسب نكسب
TODAY: النهارده النهاره انهارده نهارده النهاردا اليوم امبارح يومي
PERIOD: شهر اسبوع سنه شهور
COUNT: كام كم اجمالي مجموع قدايه
SPENT: مصروف مصاريف مصروفات صرفت صرفنا
PAID: دفعت دفعنا اشتريت اشترينا جبت جبنا
PAY: ادفع يدفع دفع اسدد يسدد سداد تسديد
DEBT: دين ديون مديون مديونين مديونيه مديونيات
OWES: عليه عليها عليهم
CUSTOMER_COUNT: كامعميل
CUSTOMERS: عملاء زباين زبائن عملا
PHONE: رقم تليفون نمره موبايل
NAME: اسم
LOGO: لوجو شعار
DATA: بيانات شغل شغلي داتا
KEEP: احفظ حفظ يحفظ
BACKUP: نسخه احتياطيه باكاب باك
PRINT: اطبع طباعه يطبع
PRINTER: طابعه برنتر
GIVEBACK: ارجع يرجع رد ارجاع مرتجع
DISCOUNT: خصم تخفيض
QUANTITY: كميه مخزون بضاعه مخزن ستوك
LOW: ناقص نواقص الناقص
SELL: ابيع نبيع بيع
CASHIER: كاشير
USE: استخدم استخدام استعمل اشتغل
MOST: اكتر احسن اكثر افضل اعلي
SOLD: بيتباع بتتباع اتباع مبيعا مبيع
EMPLOYEE: موظف موظفه موظفين
USER: يوزر مستخدم اكونت
RIGHTS: صلاحيه صلاحيات
FORBID: امنع منع بلاك بلوك
SALARY: مرتب مرتبات راتب رواتب اقبض قبض
PASSWORD: باسورد سر السري مرور
INTERNET: نت واي فاي وايفاي واي_فاي انترنت wifi
CODE: كود
TAKE: اسحب سحب خدت اخدت
MYSELF: لنفسي نفسي ليا لصاحب المالك
VISITS: زيارات زياره تاريخ مره مرات
COST: مورد موردين تاجر تاجرين شراء تكلفه ضريبه عربون وصفه جرد ارضيه
'''

# Who or how, not what: never stands in the way.
NEUTRAL = {'PERSON', 'SEE', 'COUNT', 'ADD', 'NEW', 'COME', 'SITTING', 'MONEY', 'ACCOUNT', 'WRONG', 'START', 'OPEN', 'WHO', 'THING', 'SOFT', 'GROUP_ALL', 'HOURS', 'BEGIN_FOR'}

RULES = '''
who-did | WHO REMOVE/CHANGE/ADD !PERSON !EMPLOYEE
split-bill | TOGETHER PAY/SETTLE !ADD
customer-statement page:customer_statement | STATEMENT ACCOUNT PERSON !COST
change-password | CHANGE PASSWORD !EMPLOYEE !INTERNET !PERSON
wifi-visitor | INTERNET CODE/PERSON/PASSWORD !CHANGE
backup | BACKUP KEEP/ADD/TAKE/BACKUP !GIVEBACK !BILL !PRINT !OPEN !LOW
backup | KEEP DATA !PERSON
printer | CHANGE/ADD PRINTER
shop-info | LOGO ?CAFE ?CHANGE ?BILL ?ROOM
shop-info | CHANGE NAME ROOM/PLACE !PRICE ?CAFE !ITEM
shop-info | CHANGE PHONE BILL
customer-block | FORBID PERSON !EMPLOYEE !CASHIER !DISCOUNT
user-menu edit-role | FORBID EMPLOYEE !DISCOUNT
edit-role edit-user | RIGHTS EMPLOYEE/CHANGE ?ADD ?CASHIER
user-menu edit-role | END THING EMPLOYEE/CASHIER !SHIFT
add-user | ADD/OPEN/NEW EMPLOYEE/USER/CASHIER !SALARY !BILL !CAFE !ITEM !SHIFT !DISCOUNT !BOOK !TODAY
add-user | ACCOUNT EMPLOYEE !SEE !CHANGE
pay-salary | SALARY PAY !DEBT
pay-salary add-salary ~ | SALARY ADD !DISCOUNT !DEBT
wrong-item | REMOVE/WRONG CAFE/ORDER PERSON/ACCOUNT/BILL/ADD/SESSION !MENU !EMPLOYEE ?ITEM
wrong-item | REMOVE WRONG CAFE !MENU
wrong-item | REMOVE/WRONG ORDER !BILL !MENU !CHANGE
delete-product | REMOVE ITEM/CAFE !ACCOUNT !BILL !PERSON !SESSION !ADD !ORDER !WRONG
cafe-order | ADD THING BILL/ACCOUNT PERSON !CHANGE !REMOVE !NEW !PRICE !DISCOUNT !QUANTITY !HOUR !TIME !SUB !BOOK
cafe-order | ADD CAFE/ORDER/ITEM PERSON/SITTING/ACCOUNT/SESSION/BILL !NEW !PRICE !MENU !REMOVE !QUANTITY !BOOK !SUB !CUSTOMERS !WRONG !TODAY !PAID !CASHIER !COST !DISCOUNT ?ROOM ?ITEM
add-product | ADD/NEW CAFE/ITEM NEW !PRICE !QUANTITY !CHANGE !REMOVE !ACCOUNT !BILL !SITTING !SESSION !SUB !WRONG !ORDER !TODAY !DISCOUNT !LEAVE !COME
wrong-item | GIVEBACK ORDER PERSON
refund | GIVEBACK CAFE/MONEY PERSON !DEBT !BOOK !SUB !TODAY !EMPLOYEE
cafe-order | CAFE/ORDER PERSON/SITTING SITTING/ORDER/ACCOUNT/ROOM !CHANGE !NEW !PRICE !MENU !REMOVE !QUANTITY !BOOK !SUB !WRONG !TODAY !PAID !GIVEBACK !SEE !LEAVE !SOLD !MONEY !PRINT ?ROOM
add-product | ADD/NEW ITEM/CAFE/MENU !PRICE !QUANTITY !CHANGE !REMOVE !PERSON !ACCOUNT !BILL !SITTING !SESSION !PAID !SUB !WRONG !ORDER !TODAY !ROOM !COST !DISCOUNT !PHONE !SOLD
edit-product | CHANGE/ADD PRICE/NAME ITEM/CAFE !BILL !HOUR !ROOM !PERSON !ORDER !COST !WRONG
edit-product | CHANGE ITEM !BILL !PERSON !ACCOUNT !COUNT
edit-space | CHANGE PRICE HOUR/ROOM !SUB !BOOK
edit-space | CHANGE/ADD/WRONG PRICE HOUR/ROOM !SUB !TIME !TODAY !NEW !BOOK
page:restaurant:product_sales_report page:sold_items_list | MOST SOLD ?ITEM ?CAFE
cancel-booking | REMOVE BOOK !WRONG
edit-booking | CHANGE BOOK/DATE ?TIME !ROOM !NAME !PHONE
page:workspace:bookings page:workspace:board | BOOK TODAY/SEE !ADD !PAY !LEFT !EMPLOYEE !REMOVE !COME !PERIOD !HOUR ?COUNT
page:workspace:bookings page:workspace:board | FREE ROOM !BOOK !PRICE !HOUR
page:workspace:bookings page:workspace:board | SITTING SEE/COUNT !ACCOUNT !CAFE !MONEY !BILL !OWES !SETTLE !TIME !HOUR !TODAY !PERIOD !ADD !DRAWER !SAFE !ORDER !ITEM
book | BOOK !CHANGE !REMOVE !SEE !COME !PAY !MONEY !LEFT !EXTEND !WRONG !COUNT !TODAY !END !SUB !HOUR !LEAVE !GIVEBACK !PRICE !EMPLOYEE !INTERNET !CODE !MOST !FREE ?ROOM ?NEW
renew-sub | RENEW SUB/PERSON !SHIFT !PRICE ?LEFT
page:workspace:subscriptions | WHO SUB !ADD !REMOVE !CHANGE
page:workspace:subscriptions | SUB LEFT/SEE/COUNT !ADD !CHANGE !PRICE !PAY !NEW !REMOVE !WRONG !ENTER !HOUR !DISCOUNT !TODAY !MONEY !SIT
page:workspace:subscriptions | LEFT HOUR COUNT ?SUB !SIT !ROOM !BOOK
sell-sub | SUB HOURS PERSON !ADD !REMOVE !LEFT !COUNT !SEE !WRONG !CHANGE !COME !ENTER !DISCOUNT !STOP_IT !GIVEBACK !TAKE !TIME !BOOK
sell-sub | SUB BEGIN_FOR !NEW !CHANGE !REMOVE !STOP_IT !PRICE !WRONG !RENEW !COUNT !ADD !DISCOUNT
sell-sub | SUB PERSON !CHANGE !REMOVE !STOP_IT !LEFT !COME !ENTER !SEE !PRICE !WRONG !PAY !GIVEBACK !HOUR !DISCOUNT !COUNT !SITTING !TIME !ACCOUNT !FORBID !MONEY !TODAY !PRINT !NAME
open-shift | OPEN/START SHIFT !FORBID !EMPLOYEE !CASHIER !SEE !LEFT !GIVEBACK !WRONG !BILL !MONEY !CHANGE
close-shift | END/LEFT SHIFT !FORBID !EMPLOYEE !CASHIER !SEE !GIVEBACK !WRONG !CHANGE !BILL
x-report | DRAWER COUNT/SEE !LOW !WRONG !ADD !TAKE !SAFE !MOVE !PAID !TODAY
page:financial:dashboard page:financial:account_list | SAFE COUNT/SEE !ADD !TAKE !MOVE !LOW !DRAWER !PAID !TODAY
withdraw | TAKE MONEY MYSELF ?DRAWER ?SAFE
page:expense_list page:financial:daily_summary | SPENT COUNT/SEE/TODAY/PERIOD !ADD !PAID !CHANGE !REMOVE !WRONG !SALARY
expense | SPENT MONEY ADD
expense | SPENT ADD !CHANGE !REMOVE !WRONG
expense | PAID ADD !QUANTITY !COST !PERSON !DEBT !BOOK !SUB !BILL !CAFE
page:financial:daily_summary page:dashboard x-report | TODAY INCOME/PROFIT !SUB !SPENT !EMPLOYEE !CAFE !ITEM !BOOK !PERIOD !LEAVE !SHIFT !DISCOUNT !WRONG !LOW !ORDER !BILL ?ROOM !WHO
page:financial:daily_summary page:dashboard x-report | TODAY MONEY/ENTER COUNT/SEE !SUB !SPENT !EMPLOYEE !CAFE !ITEM !BOOK !PERIOD !LEAVE !SHIFT !PERSON !DRAWER !SAFE !OWES !DISCOUNT !SITTING !PAY !PAID !LOW !DEBT ?ROOM !WHO
page:financial:daily_summary page:dashboard x-report | TODAY ACCOUNT/COUNT SEE/COUNT !SUB !SPENT !EMPLOYEE !CAFE !ITEM !BOOK !PERIOD !SHIFT !PERSON !DRAWER !SAFE !OWES !SITTING !HOUR !COME !BILL !CUSTOMERS !PAY !PAID !LOW !MOST !DEBT !VISITS !QUANTITY !ENTER !NEW !SALARY !ROOM !WHO
page:financial:income_statement page:financial:profitability | PROFIT !TODAY !ITEM !CAFE !FORBID !SUB !BILL !EMPLOYEE !CASHIER !QUANTITY !MOST !DISCOUNT ?PERIOD ?ROOM
page:financial:income_statement page:workspace:reports page:financial:sales_analytics | PERIOD INCOME/ENTER !TODAY !ITEM !CAFE !FORBID !SUB !EMPLOYEE !PERSON !QUANTITY !MOST !SPENT ?ROOM
page:ar_aging | OWES CUSTOMER_COUNT !PAY
page:ar_aging | OWES CUSTOMERS !PAY !ADD !COME !COST !SITTING !PRINT !DISCOUNT !SUB !COUNT
page:ar_aging | DEBT CUSTOMERS/SEE !PAY !ADD !COME !COST !SITTING !PRINT !DISCOUNT !SUB
page:ar_aging | OWES MONEY !PAY !COME !PAID !ADD !SITTING !DISCOUNT !COST !COUNT !SUB !ACCOUNT !LEAVE !PRINT
customer-pay | PAID/PAY DEBT/OWES !COST !SEE !EMPLOYEE !BOOK !SUB
refund | GIVEBACK MONEY/CAFE !DEBT !BOOK !SUB !COST !TODAY !SAFE !DRAWER !EMPLOYEE !BILL !SALARY !SHIFT
split-bill | SPLIT !DEBT !SHIFT
void-invoice | REMOVE BILL !CAFE !ORDER !ITEM !COST !DISCOUNT !EMPLOYEE !SEE !PAY !CHANGE !LOGO
edit-invoice | CHANGE/WRONG BILL !COST !LOGO !PHONE !NAME !PRINT !PRINTER !DISCOUNT !ADD !REMOVE !PRICE
reprint | PRINT BILL !WRONG !COST !CHANGE !LOGO ?NEW
page:order_list | SEE BILL !ADD !PRINT !COST !CHANGE !REMOVE !DISCOUNT !ACCOUNT !ORDER !PROFIT !LOGO !CAFE !ITEM ?TODAY
page:order_list | BILL TODAY !ADD !PRINT !COST !CHANGE !REMOVE !DISCOUNT !WRONG !CAFE
pos-discount | DISCOUNT !WHO !SALARY !EMPLOYEE !FORBID !CODE !SUB !SEE !COUNT !CASHIER !CHANGE !SIT !NEW !HOUR !LEFT !DEBT !WRONG !PRICE ?BILL
move | MOVE/CHANGE PERSON/SITTING ROOM !PRICE !BOOK !SUB !NAME !COST
move | MOVE PERSON !BOOK !SUB !DEBT !ACCOUNT !PHONE
adjust-sub extend ~ | ADD HOURS PERSON !SUB !BOOK !PRICE !ENTER
adjust-sub | ADD HOUR/TIME SUB !PRICE !NEW !SEE
extend | ADD/EXTEND HOUR/TIME PERSON/SITTING/ROOM/SESSION !PRICE !SUB !BOOK !ENTER !START !COME !WRONG !LEAVE ?NEW !CHANGE
extend | EXTEND TIME/HOUR/PERSON !BOOK !SUB
extend | SIT MOST ?PERSON !PHONE !PRICE
pause | STOP_IT TIME !SUB !END !BOOK !SETTLE !LEAVE !MONEY !ROOM
add-person | ADD/COME MORE_PEOPLE !ENTER !PRICE !BOOK !SUB !CAFE !ORDER !ITEM !LEAVE !BILL !QUANTITY !ACCOUNT ?SESSION
add-person | ADD PERSON SESSION !CAFE !ORDER !ITEM !BOOK !SUB !HOUR !TIME !LEAVE !NEW !DISCOUNT
add-person | MORE_PEOPLE MORE_PEOPLE NEW !PRICE !BOOK
finish-visit | END SESSION/ACCOUNT/TIME !SHIFT !COME !WRONG !PERIOD !LEFT !SITTING !TODAY !USER !PERSON ?MONEY
finish-visit | END SESSION/ACCOUNT/TIME PERSON !SHIFT !COME !WRONG !SITTING !TODAY ?MONEY
finish-visit | SETTLE PERSON !COST !SUB !LEAVE !EMPLOYEE !SITTING !HOUR !TIME !COME !MORE_PEOPLE !WRONG
finish-visit | PAY PERSON !DEBT !OWES !COST !SUB !BOOK !COME !EMPLOYEE !BILL !MONEY !SALARY !LEFT !SPLIT !SITTING !CAFE !SHIFT !GIVEBACK !DISCOUNT
finish-visit | PAY ACCOUNT PERSON !DEBT !OWES !COST !SUB !BOOK !EMPLOYEE !LEFT
finish-visit | ACCOUNT PERSON COUNT/SEE !CAFE !ADD !OPEN !CHANGE !PHONE !NAME !DEBT !PRINT !USER !EMPLOYEE !SUB !TODAY !PERIOD !CUSTOMERS
finish-visit | OWES PERSON COUNT !DEBT !MOST !CUSTOMERS !SUB !COME !HOUR
finish-visit | LEAVE PERSON !WRONG !MORE_PEOPLE !CAFE !ORDER !SELL !SITTING !LEFT !GIVEBACK !EMPLOYEE !CASHIER !HOUR ?MONEY !TODAY !SUB
checkin | BEGIN_FOR ENTER !ROOM !EMPLOYEE !USER !TODAY !PERIOD !MONEY !SUB !BOOK
checkin | BEGIN_FOR SESSION PERSON !END !WRONG !REMOVE !SEE !CHANGE !SUB !LEFT !COUNT
checkin | OPEN/START SESSION/TIME !GIVEBACK !WRONG !END !SUB !BOOK !CHANGE !SHIFT !STOP_IT !SEE !LEFT !COUNT !ROOM ?NEW
checkin | OPEN/START ACCOUNT PERSON/TIME !EMPLOYEE !USER !CASHIER !SEE !GIVEBACK !WRONG !DEBT
checkin | COME/ENTER/SIT/SITTING PERSON ADD/ENTER/START/SIT !CAFE !ORDER !BOOK !SUB !LEAVE !WRONG !MOST !HOUR !MORE_PEOPLE !PAY !EMPLOYEE !CHANGE !CUSTOMERS !PHONE !DEBT !CODE !FORBID !TODAY !DATA !ITEM !GIVEBACK !LEFT !RENEW !COUNT !ROOM !MONEY !STOP_IT !REMOVE !SEE !TIME
checkin | START/SETTLE TIME PERSON !LEAVE !SUB !BOOK !END !STOP_IT !WRONG !COUNT !CHANGE
edit-customer | CHANGE PHONE/NAME/DATA PERSON !EMPLOYEE !BILL !ROOM !PASSWORD
add-customer | ADD/NEW PERSON DATA/NEW !EMPLOYEE !CAFE !ORDER !ITEM !SUB !BOOK !SESSION !COME !ROOM !PHONE !MORE_PEOPLE !DEBT !TIME !HOUR !DISCOUNT !ENTER !SIT !TODAY !CHANGE
page:customer_detail page:workspace:history | VISITS PERSON !ADD !TODAY !PRICE !CUSTOMERS !LEFT !BOOK !SUB ?COUNT ?COME
page:customer_detail page:workspace:history | VISITS CUSTOMERS !ADD !TODAY !PRICE !BOOK !SUB
page:customer_list | CUSTOMER_COUNT !OWES !DEBT !SITTING !SUB !TODAY !PERIOD !BOOK !COME !LEAVE
page:customer_list | CUSTOMERS SEE !ADD !PHONE !DEBT !OWES !MONEY !ACCOUNT !SUB !BOOK !SITTING !ORDER !CAFE !LEAVE !TODAY !MOST !DISCOUNT !COUNT !INTERNET !HOUR !TIME !PRINT !CHANGE
page:low_stock_report page:stock_alerts page:product_list | LEFT QUANTITY !ADD !COUNT !PERSON
page:low_stock_report page:stock_alerts page:product_list | LOW QUANTITY !DRAWER !ADD !WRONG
page:low_stock_report page:stock_alerts page:product_list | LOW SEE !DRAWER !MONEY !SHIFT !SAFE
stock-move purchase | ADD QUANTITY !PERSON !COST !PRICE !WRONG !NEW ?ITEM ?CAFE
purchase stock-move | COME/PAID QUANTITY ADD/SEE ?CAFE !COST !WRONG
sell | SELL CAFE !COUNT !PRICE !SEE !WRONG !SUB !REMOVE ?LEAVE
sell | USE CASHIER
'''


@lru_cache(maxsize=1)
def _lexicon():
    words = {}
    for line in IDEAS.strip().splitlines():
        idea, rest = line.split(':')
        for w in rest.split():
            words.setdefault(normalize(w), set()).add(idea)
    return words


@lru_cache(maxsize=1)
def _rules():
    out = []
    for line in RULES.strip().splitlines():
        keys, parts = line.split('|')
        need, never, may = [], set(), set()
        for p in parts.split():
            if p[0] == '!':
                never.add(p[1:])
            elif p[0] == '?':
                may.add(p[1:])
            else:
                need.append(frozenset(p.split('/')))
        # An idea that is asked for elsewhere in the rule is not forbidden by it.
        out.append((tuple(keys.split()), tuple(need), frozenset(never), frozenset(may)))
    return out


_FRONT = ('وال', 'فال', 'بال', 'كال', 'هال', 'لل', 'ال', 'و', 'ف', 'ب', 'ل', 'ه', 'ع')
_BACK = ('لهم', 'له', 'لها', 'لي', 'هم', 'ها', 'نا', 'ه', 'ي', 'ك')


def _forms(w):
    """The word, then the word with what is joined to it taken off."""
    yield w
    heads = [w] + [w[len(p):] for p in _FRONT if w.startswith(p) and len(w) - len(p) >= 2]
    yield from heads[1:]
    for h in heads:
        for s in _BACK:
            if h.endswith(s) and len(h) - len(s) >= 3:
                yield h[:-len(s)]
                yield h[:-len(s)] + 'ه'
        if h.endswith('تين') and len(h) >= 6:       # «قهوتين» two of them
            yield h[:-3] + 'ه'


def _ideas_of(word, known_word):
    words = _lexicon()
    for f in _forms(word):
        if f in words:
            return words[f]
    if word in STOP or any(f in STOP for f in _forms(word)):
        return set()
    if len(word) >= 5 and word.isalpha() and not known_word(word):       # one slip of the finger
        for f in list(_forms(word))[:3]:
            for known, ideas in words.items():
                if len(known) >= 5 and near(f, known) and abs(len(f) - len(known)) <= 1:
                    return ideas
    return None


# These ask for a reason, a meaning or a cure: not for the rules.
_OTHER = {normalize(w) for w in '''ليه لماذا ليش يعني معني معناها الفرق فرق رساله مشكله بيقولي بيقول مش مو مرفوض رافض بيتحسب
 بتتحسب يتحسب تتحسب اتحسب لو نسيت نسي'''.split()}


def read(raw, known_word):
    """(ideas in the question, how much of it is left unexplained), or (None, 0). A word the
    catalogue knows as something else weighs double: it is likely the point of the question."""
    text = ' ' + normalize(raw) + ' '
    text = text.replace(' قد ايه ', ' قدايه ').replace(' واي فاي ', ' وايفاي ').replace(' الواي فاي ', ' وايفاي ')
    text = text.replace(' كام عميل ', ' كامعميل ').replace(' كام زبون ', ' كامعميل ')
    words = text.split()
    if set(words) & _OTHER or any(negated(w) for w in words):
        return None, 0
    ideas, unknown = [], 0
    for w in words:
        got = _ideas_of(w, known_word)
        if got is None:
            unknown += 2 if known_word(w) else 1
        else:
            ideas.append(got)
    return ideas, unknown


def match(raw, known_word=lambda w: False):
    """(keys, sure): the entries that answer it, the best first, and whether nothing in the
    question was left unexplained. (None, False) when no rule speaks of it."""
    ideas, unknown = read(raw, known_word)
    if not ideas:
        return None, False
    here = set().union(*ideas)
    for keys, need, never, may in _rules():
        asked = frozenset().union(*need)
        if (here & never) - asked or not all(here & n for n in need):
            continue
        extra = here - asked - may - NEUTRAL
        return tuple(k for k in keys if k != '~'), '~' not in keys and unknown + len(extra) <= (1 if len(need) > 1 else 0)
    return None, False

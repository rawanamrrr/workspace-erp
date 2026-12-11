"""Understanding a typed question without any AI: plain, offline, predictable.

Arabic is normalised (hamzas, ة/ه, ى/ي, diacritics), filler words are dropped, prefixes and
suffixes are peeled off, and words that mean the same thing at the counter are folded into
one (SYNONYMS). A word that is still unknown is compared with the words the assistant does
know, so one wrong letter does not lose the question.
"""
import re
from functools import lru_cache

_DIACRITICS = re.compile('[ؐ-ًؚ-ٰٟـ]')
_NOT_WORD = re.compile(r'[^0-9a-zء-ي]+')
_MAP = str.maketrans({'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ٱ': 'ا', 'ى': 'ي', 'ة': 'ه', 'ؤ': 'و', 'ئ': 'ي', 'ء': '',
                      'گ': 'ك', 'چ': 'ج', 'پ': 'ب', 'ڤ': 'ف',
                      **{chr(0x660 + i): str(i) for i in range(10)}, **{chr(0x6f0 + i): str(i) for i in range(10)}})


def normalize(text):
    text = _DIACRITICS.sub('', str(text or '').lower()).translate(_MAP)
    text = re.sub(r'(.)\1{2,}', r'\1', text)            # «ازاااي» → «ازاي»
    return ' '.join(_NOT_WORD.sub(' ', text).split())


def _words(text):
    return frozenset(normalize(text).split())


# The assistant's name, as people type it.
NAMES = {normalize(x) for x in ('ديڤو', 'ديفو', 'دفيو', 'ديفوو', 'دييفو', 'ديفوا', 'divo', 'devo')}


def without_name(text):
    """«يا ديڤو ازاي احجز؟» -> «ازاي احجز؟». The name is dropped only where it calls him: first,
    last or after «يا»; not in «مين ديڤو» or «زرار اسأل ديڤو»."""
    words, out = str(text or '').split(), []
    about = {'مين', 'من', 'يعني', 'ايه', 'هو', 'اسال', 'زرار', 'زر', 'كلمه', 'اسم', 'فين', 'who', 'is'}
    for i, w in enumerate(words):
        before = normalize(words[i - 1]) if i else ''
        after = normalize(words[i + 1]) if i + 1 < len(words) else ''
        if normalize(w) in NAMES and before not in about and not (len(words) <= 3 and after in about) \
                and (i in (0, len(words) - 1) or before in ('يا', 'hi', 'hey')):
            if before == 'يا':
                out.pop()
            continue
        out.append(w)
    return ' '.join(out)


# Words that say *how* something is asked, not *what* about.
STOP = _words('''
 في من على عن الى ل ب ك و او ثم مع هل ما ماذا لما لو اذا ان انا انت احنا نحن هو هي هم ده دي دا دول هذا هذه ذلك تلك
 اللي الذي التي كان كانت يكون تكون قد لقد كل بعض اي ايه اية اي كيف ازاي ازي كيفية طريقة طريقه خطوات شرح اشرح اشرحلي علمني عايز عايزه عاوز
 عاوزه اريد ابغي ابي محتاج محتاجه نفسي ممكن يمكن اقدر قادر استطيع لازم يجب اعمل اعملي نعمل يعمل تعمل عمل بيعمل اسوي فين وين اين منين
 متي امتي ليه لماذا ليش يعني معني معناه معناها قولي قول قل لي ليا وريني ورني لو سمحت فضلك الان دلوقتي حاليا بس كمان ايضا تاني
 بتاع بتاعت بتاعه بتاعي حق الخاص خاص عند عندي عندنا عندك عنده فيه فيها به بها له لها عليه عليها منه منها غير بدون شي شيء حاجه حاجة
 اخد اخذ خد ياخد حد واحد النهارده انهارده السيستم سيستم النظام نظام البرنامج برنامج تبع خلال بين كده كدا هنا هناك يا طيب ok the a to how do i what is
 يتم تم اجل شغل عشان علشان لان لاجل حتي لحد عباره وصف استخدم استخدام اسخدم
 رايك الناس يقدر تقدر يعرف اعرف تعرف نعرف عارف عارفه مش مو ليس لا لم بقي خلاص حصل يحصل بيحصل
'''.replace('\n', ' '))

# Each line is one idea; its first word stands for all of them. Multi-word entries are
# matched as phrases before the sentence is split.
SYNONYMS = '''
دخول تسجيل_دخول دخل ادخل يدخل ندخل ادخال بدء_الان يبدا ابدا نبدا وصل وصول استقبل تشيك_ان check_in checkin حضر استقبال_عميل حضور_عميل حضور_زاير
زاير قاعد قاعدين يقعد قعد اقعد زوار زياره زيارات ضيف ضيوف
عميل زبون الزبونه زبونه زباين عملاء كاستمر customer زبائن
خروج خرج يخرج يمشي ماشي مشي غادر مغادره يغادر check_out checkout
انهاء انهي ينهي ننهي خلص يخلص اقفل_الجلسه قفل_الجلسه اقفال_الجلسه
جلسه جلسات قعده سيشن session
حجز حجوزات احجز يحجز بوكينج booking محجوز محجوزه ميعاد مواعيد
عربون عربونات ديبوزت deposit مقدم رعبون مقدمه
دفع ادفع يدفع سداد تسديد يسدد اسدد تحصيل احصل حصل_فلوس pay payment دفعات مدفوعات
فاتوره فواتير شيك حساب_العميل invoice بون ايصال وصل_الدفع ريسيت receipt ايصالات
طباعه مطبعتش اطبع يطبع تطبع بطبع print برنت طبع بيطبع
طابعه برنتر printer طابعات
كاشير الكاشير pos نقطه_البيع نقطه_بيع شاشه_البيع
بيع ابيع يبيع نبيع مبيعات بيعه sales sell المباعه مباعه مبيع
شراء اشتري يشتري مشتريات شرا purchase نشتري
ورديه وريده وردييه شفت شيفت ورديات شيفتات shift
فتح افتح يفتح نفتح open تفتح
اغلاق اقفل قفل تقفيل اغلق يقفل اقفال close تسكير
درج الدرج درج_الكاشير drawer
خزنه خزينه خزاين خزن safe الخزانه خزنات
خصم خصومات تخفيض discount خصومات
كود اكواد كوبون كوبونات برومو promo coupon
عرض_ترويجي عروض برومشن العروض عرض_جديد اوفر offer
اشتراك اشتراكات عضويه ميمبرشيب membership subscription مشترك مشتركين
باقه باقات package بكج
خطه خطط plan plans
تجميد اجمد يجمد فريز freeze جمد
استكمال استئناف استيناف فك_التجميد resume كمل اكمل
تجديد اجدد يجدد renew جدد
مساحه مساحات غرفه غرف قاعه قاعات مكتب مكاتب اوضه اوض روم room ميتينج اماكن مكان space
سعر اسعار تسعير تسعيره price بكام تمن
ساعه ساعات الساعه hour
وقت زمن مده time
صنف منتج منتجات اصناف سلعه سلع product item بضاعه
منيو قايمه_الكافيه menu
قسم اقسام فيه_المنتج فيات كاتيجوري category الفيات الفئه الفئات
خامه خامات مواد_خام ماده_خام مكونات مكون ingredients
وصفه وصفات ريسبي recipe بوم bom
مخزون ستوك رصيد_الصنف stock
مخزن مخازن مستودع مستودعات warehouse
جرد اجرد نجرد stocktake عد_المخزون
تسويه اعتماد_الجرد ضبط_المخزون
نواقص ناقص نقص خلصان نفد نفاد ناقصه
مورد موردين تاجر supplier مورده
ديون مديون مديونين دين مديونيه مديونيات عليه_فلوس اجل الاجل اجله متاخرات مستحقات credit
حساب يتحسب بيتحسب بتتحسب تتحسب تحسب يحسب احسب محسوب اتحسب حسابات
رصيد balance ليه_فلوس ارصده
مصروف مصاريف مصروفات صرفت expense نفقات
راتب مرتب رواتب مرتبات قبض اجر salary اجور
سلفه سلف advance
غياب غايب حضور_الموظفين انصراف attendance تاخير متاخر
بصمه جهاز_البصمه فينجر fingerprint
موظف موظفين عمال employee staff
مستخدم يوزر user مستخدمين يوزرات حسابات_الموظفين
صلاحيه صلاحيات permission permissions اذن_الدخول تصريح
دور ادوار role roles
كلمه_السر باسورد الباسورد كلمه_المرور password الرقم_السري كلمه_سر كلمه_مرور
اسم name تسميه
مرتجع مرتجعات ارجاع رجع يرجع استرجاع استرداد refund return ارجع
الغاء لغي لغوا لغت الغوا الغي يلغي كنسل cancel الغا ملغي ملغاه ملغيه
حذف احذف حزف احزف يحزف امسح مسح يمسح delete شيل اشيل ازاله
تعديل اتغير اتغيرت اعدل يعدل تغيير اغير يغير غير_السعر عدل edit change بدل تبديل
اضافه اضيف يضيف ضيف جديد جديده add انشاء انشي اسجل تسجيل سجل_جديد new
بحث ابحث دور_علي الاقي search ادور القي الاقيه
تقرير تقارير report reports كشف
ربح ارباح مكسب مكاسب كسبت profit ربحيه
ايراد ايرادات دخل_المكان revenue
خساره خساير loss
تحويل احول يحول نقل_الفلوس transfer
نقل انقل ينقل move
ايداع اودع deposit_money
سحب اسحب يسحب مسحوبات withdraw
عجز ناقص_الدرج shortage
زياده زايد فايض
ضريبه ضرايب vat tax قيمه_مضافه
واي_فاي wifi نت انترنت الواي وايفاي wi_fi
راوتر router ميكروتيك mikrotik
موبايل نمره نمرته تليفون هاتف تابلت phone تلفون جوال ايباد
نسخه_احتياطيه باك_اب باكاب backup نسخ_احتياطي باكب النسخه_الاحتياطيه النسخ_الاحتياطي
استرجاع_نسخه استعاده_نسخه استعاده_البيانات restore
تصدير اكسل اكسيل excel export
استيراد رفع_ملف import استورد
لوجو شعار logo
لون الوان ثيم theme
اشعار اشعارات تنبيه تنبيهات notification جرس alert
ترخيص تفعيل license activation توكن token
خطا مشكله error ايرور عطل بايظ
تقسيم اقسم يقسم split قسم_الفاتوره
باركود barcode
مقاس مقاسات حجم احجام size
لوحده لوحدي لوحدها لوحدهم منفصل
وحده_قياس وحدات_قياس وحدات وحده unit
اضافات_الصنف اختيارات سكر_زياده modifiers
مفضله مفضلات favorites اختصار اختصارات shortcut
بروفايل ملفي ملفي_الشخصي profile
صوره صور image photo
ترابيزه طاوله ترابيزات طاولات table
تيك_اواي تيكاواي takeaway
مسوده مسودات draft معلقه معلق
كاش نقدي cash نقد
فيزا visa بطاقه كارت
محفظه فودافون_كاش wallet فودافون
انستا انستاباي instapay انستا_باي
تمديد امدد يمدد مدد extend زود_الوقت
ايقاف_موقت بوز pause وقف_الوقت ايقاف وقف يوقف
فرد بنتين شباب افراد شخص اشخاص ناس مرافق
مقعد كرسي كراسي مقاعد سعه
اجهزه جهاز device
هدف تارجت target اهداف
فتره_محاسبيه قفل_الفتره
تذكره ticket تذاكر
واتساب واتس whatsapp
تكلفه تكاليف cost
انتهاء صلاحيه_المنتج expiry منتهيه
قيد قيود يوميه
قديم_الفاتوره سجل سجلات history تاريخ ارشيف
مستلم الباقي فكه
سياره عربيه عربيات
صلاه مصلي
ماتش مباراه دوري
'''

_PREFIX = ('وال', 'فال', 'بال', 'كال', 'لل', 'ال')
_IMPERFECT = ('هي', 'هت', 'هن', 'بي', 'بت', 'بن', 'ا', 'ي', 'ت', 'ن')   # «بيطلع/يطلع/اطلع» -> طلع
_VERB_PREFIX = ('هن', 'هي', 'هت', 'بن', 'بي', 'بت', 'ه', 'ب', 'و', 'ل', 'ف')
_SUFFIX = ('هات', 'كم', 'هم', 'ها', 'نا', 'ات', 'ين', 'ون', 'يه', 'ته', 'تي', 'ني', 'وا', 'ه', 'ي', 'ك', 'ت')


def stem(word):
    """Light stemmer: enough that «الفواتير/فواتير» or «حجزي/حجزه» meet."""
    if word.isascii():
        return word[:-1] if len(word) > 4 and word.endswith('s') else word
    for p in _PREFIX:
        if word.startswith(p) and len(word) - len(p) >= 3:
            word = word[len(p):]
            break
    else:
        for p in _IMPERFECT:
            if word.startswith(p) and len(word) - len(p) >= 3:
                word = word[len(p):]
                break
    for s in _SUFFIX:
        if word.endswith(s) and len(word) - len(s) >= 3:
            word = word[:-len(s)]
            break
    return word


@lru_cache(maxsize=1)
def _synonyms():
    single, phrases = {}, []
    for line in SYNONYMS.strip().splitlines():
        words = line.split()
        if not words:
            continue
        head = '=' + normalize(words[0].replace('_', ' ')).replace(' ', '_')
        for w in words:
            w = normalize(w.replace('_', ' '))
            if ' ' in w:
                phrases.append((w, head))
            else:
                # An idea's first word always belongs to that idea.
                if w == normalize(words[0]) or w not in single:
                    single[w] = head
    stems = {}
    for w, head in single.items():
        stems.setdefault(stem(w), head)
    phrases.sort(key=lambda p: -len(p[0]))
    return single, stems, phrases


def tokens(text):
    """The ideas in a sentence, in order, without repeats."""
    single, stems, phrases = _synonyms()
    s = ' ' + normalize(text) + ' '
    out = []
    for phrase, head in phrases:
        for form in (phrase, 'ال' + phrase.replace(' ', ' ال'), 'ال' + phrase):
            if ' %s ' % form in s:
                s = s.replace(' %s ' % form, ' %s ' % head)
                break
    for w in s.split():
        if w.startswith('='):
            t = w
        else:
            t = None
            candidates = [w]
            for p in _PREFIX + _VERB_PREFIX:
                if w.startswith(p) and len(w) - len(p) >= 2:
                    candidates.append(w[len(p):])
            if negated(w):          # «مطبعتش» is about printing
                candidates += [w[1:-1], w[1:-2]]
            for c in candidates:
                if c in single:
                    t = single[c]
                    break
            if t is None:
                if w.isdigit():         # «الشيفت 2» is not «الشيفت 1»
                    if w not in out:
                        out.append(w)
                    continue
                if w in STOP or len(w) < 2:
                    continue
                for c in candidates[1:]:
                    if c in STOP:
                        break
                else:
                    c = None
                if c is not None:
                    continue
                t = stems.get(stem(w)) or stem(w)
        if t not in out:
            out.append(t)
    return out


# How a question is opened or closed, whatever it is about.
_FRAME = _words('''ازاي ازي كيف كيفيه طريقه طريقة خطوات شرح اشرح اشرحلي علمني عايز عايزه عاوز عاوزه اريد ابغي ابي محتاج محتاجه نفسي
 ممكن اقدر هل ايه هو هي ما اي لو سمحت فضلك من قولي قوللي وريني ورني دلوقتي الان يا انا السيستم سيستم النظام في علي اعمل'''.replace('\n', ' '))


def plain_words(text):
    """The words themselves, only ال and the like peeled off: tells apart two entries that
    speak of the same ideas."""
    return frozenset(stem(w) for w in normalize(text).split() if w not in _FRAME)


def phrase_key(text):
    """The same wording asked with or without «ازاي» and «لو سمحت»."""
    words = normalize(text).split()
    return ' '.join(w for w in words if w not in _FRAME) or ' '.join(words)


# …and how a button or a screen is asked about: «زرار التصفية بيعمل ايه»، «فين صفحة الموردين».
BUTTON, SCREEN = _words('زر زرار الزر الزرار زراير الزراير button كلمه علامه مكتوب'), _words('صفحه الصفحه شاشه الشاشه page قايمه القايمه قسم القسم')
_ABOUT = _FRAME | BUTTON | SCREEN | _words('''بيعمل بتعمل يعمل تعمل بيعملوا فايده فايدته فايدتها لازمه لازمته لازمتها وظيفه وظيفته يعني معني معناه معناها
 الاقي الاقيه الاقيها القي مكان مكانه مكانها وديني افتحلي هاتلي اوصل ادوس اضغط دوس فين وين اين منين بتاع بتاعت اللي ده دي دا استخدم بستخدم نستخدم
 استخدمه استخدمها استعمل اشوف شوف نشوف اشوفها اعرض بيفيد موجود موجوده موجودين عليه عليها فيه فيها امتي ليه هنا بعرف اعرف افهم فهمني احكيلي عن بخصوص واللي بيظهر بتظهر لايه بايه بالظبط لزومه لزمته نفسه بتاعتنا بتاعي عندنا عندي طلعلي ظهرلي قدامي'''.replace('\n', ' '))


def bare(word):
    """A word without ال and what is joined before it."""
    for p in ('وال', 'بال', 'فال', 'لال', 'لل', 'ال'):
        if word.startswith(p) and len(word) - len(p) >= 2:
            return word[len(p):]
    return word


# «وديني على»، «اوصل لـ»، «عايز اشوف»: they want to be taken to it.
GO = _words('فين وين منين وديني افتحلي هاتلي اوصل اشوف نشوف لاقي لاقيه اعرض')
LOST = (' مش لاقي ', ' مش لاقيه ', ' مش لاقيها ', ' مش عارف ', ' مش فاهم ', ' مش فاهمه ', ' مش عارفه ')


def _cuts(text):
    s = ' %s ' % normalize(text)
    for lost in LOST:
        s = s.replace(lost, ' ')
    words = s.split()
    return tuple(tuple(bare(w) for w in words if w not in drop) for drop in (_ABOUT, _ABOUT - SCREEN, ()) )


def name_key(text):
    """What is left of the question when only the thing it names is kept."""
    return next(k for k in _cuts(text) if k or not normalize(text))


def name_keys(text):
    """name_key, and what it may be without the «ل» joined to it: «اوصل للخزنة»."""
    out = [name_key(text)]
    m = re.search(r' اوصل (ل+)(?=\S\S)', ' ' + normalize(text))
    if m:
        s = ' ' + normalize(text)
        for n in range(len(m[1]), 0, -1):
            out.append(name_key(s[:m.start(1)] + s[m.start(1) + n:]))
    return [k for k in dict.fromkeys(out) if k]


def negated(word):
    return len(word) >= 5 and word.startswith('م') and word.endswith('ش')


# Letters typed for one another.
LOOKALIKE = [set(s) for s in ('جحخ', 'دذز', 'سشص', 'صض', 'طظت', 'تث', 'قفغ', 'عغ', 'كق')]


def near(a, b):
    """Are these the same word with a slip of the finger? (one edit, two for long words)"""
    if min(len(a), len(b)) < 5:
        # Short words have too many neighbours («حمام» / «تمام»): only swapped letters
        # («حزج» / «حجز») or a letter struck twice («طلبب» / «طلب»).
        return a != b and min(len(a), len(b)) >= 3 and (
            len(a) == len(b) and a[0] == b[0] and sorted(a) == sorted(b)
            or len(a) == len(b) == 4 and any({x, y} <= s for x, y in zip(a, b) if x != y for s in LOOKALIKE)
            and sum(x != y for x, y in zip(a, b)) == 1
            or re.sub(r'(.)\1+', r'\1', a) == re.sub(r'(.)\1+', r'\1', b))
    limit = 2 if min(len(a), len(b)) >= 7 else 1
    if abs(len(a) - len(b)) > limit or min(len(a), len(b)) < 4:
        return False
    prev2, prev = None, list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            if prev2 is not None and j > 1 and ca == b[j - 2] and a[i - 2] == cb:
                cost = min(cost, prev2[j - 2] + 1)     # swapped neighbours: «حزج» / «حجز»
            cur.append(cost)
        if min(cur) > limit:
            return False
        prev2, prev = prev, cur
    return prev[-1] <= limit


def correct(token, vocabulary):
    """The known word a mistyped one most likely stands for, or the word itself."""
    if token.startswith('=') or token in vocabulary or token.isdigit():
        return token
    single, _stems, _phrases = _synonyms()
    for cut in (1, 2):                                  # «لبكره» -> «بكره»
        if token[:cut] in ('ل', 'ب', 'و', 'ف', 'ه', 'لل', 'وب', 'ول') and len(token) - cut >= 3 and token[cut:] in vocabulary:
            return token[cut:]
    for known, head in single.items():
        if head in vocabulary and near(token, known):
            return head
    for known in vocabulary:
        if not known.startswith('=') and near(token, known):
            return known
    return token

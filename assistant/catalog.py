"""Everything the assistant can talk about, and finding the right part of it.

A question is matched by the ideas in it (text.tokens), rarer ideas counting for more.
Permissions are applied here, on the server: what a person may not do is never sent to
their browser — the only thing they are told is that it is beyond their permissions.
"""
import math
from collections import Counter
from dataclasses import replace
from functools import lru_cache

from django.urls import NoReverseMatch, reverse

from accounts.permissions import has_permission
from settings.policies import POLICY_GROUPS, POLICY_REGISTRY

from . import access
from .lesson import Entry, Step, FILL
from .text import correct, negated, normalize, phrase_key, plain_words, tokens

SURE, MAYBE = 0.60, 0.33      # score needed to answer outright / to offer as «هل تقصد؟»
CLEAR_LEAD = 0.07             # and how far ahead of the next one it must be


def pages_of(value):
    return [p for p in (value or '').split('|') if p]


def _settings():
    """One entry per rule in «ثوابت النظام», taken from the registry itself."""
    from .content.settings_words import SETTINGS_ASK
    for key, meta in POLICY_REGISTRY.items():
        group = meta.get('group', '')
        payroll = key.startswith('payroll.')
        where = 'إعدادات الحضور والرواتب' if payroll else 'ثوابت النظام» ← «%s' % POLICY_GROUPS.get(group, '')
        page = 'financial:attendance_settings' if payroll else 'policies_view'
        field = '@' + key.replace('.', '__')
        yield Entry(
            'set:' + key, 'setting', 'إعداد: ' + meta['label'], (meta['label'],) + SETTINGS_ASK.get(key, ()),
            '%s\nتجده في «%s».' % (meta.get('help', ''), where), page,
            (Step(field, 'هذا هو الإعداد: «%s». غيّره إذا أردت.' % meta['label'], FILL, page, dynamic=True),
             Step('حفظ', 'اضغط زر الحفظ أسفل الصفحة حتى يُطبَّق التغيير.', page=page)),
            group=group)


@lru_cache(maxsize=1)
def entries():
    from .content import facts, lessons_business, lessons_stock, lessons_workspace, pages
    from .content.more_words import more
    out = {}
    for source in (lessons_workspace.LESSONS, lessons_business.LESSONS, lessons_stock.LESSONS,
                   facts.FACTS, pages.PAGES, _settings()):
        for e in source:
            if e.key in out:
                raise ValueError('assistant: duplicate key %r' % e.key)
            out[e.key] = e
    for key, asks in more().items():
        out[key] = replace(out[key], ask=tuple(dict.fromkeys(out[key].ask + tuple(asks))))
    return out


class Index:
    def __init__(self, items):
        self.items = list(items)
        self.phrases, self.titles, self.body = {}, {}, {}
        self.exact, self.wording = {}, {}
        seen = Counter()
        for e in self.items:
            phrases = [tokens(p) for p in (e.title,) + tuple(e.ask)]
            self.phrases[e.key] = [p for p in phrases if p]
            self.titles[e.key] = set(phrases[0])
            self.wording[e.key] = [plain_words(p) for p in (e.title,) + tuple(e.ask)]
            for p in (e.title,) + tuple(e.ask):
                for k in {normalize(p), phrase_key(p)}:
                    same = self.exact.setdefault(k, [])
                    if e not in same:
                        same.append(e)
            self.body[e.key] = set(tokens(e.text)) | {t for s in e.steps for t in tokens(s.note)}
            seen.update({t for p in phrases for t in p})
        n = max(len(self.items), 1)
        self.idf = {t: math.log(1 + n / c) for t, c in seen.items()}
        self.rare = math.log(1 + n)
        self.vocabulary = set(self.idf).union(*self.body.values()) if self.items else set()

    def weigh(self, words):
        return sum(self.idf.get(t, self.rare) for t in words)

    def literal(self, raw, e):
        """0..1: how alike the very words are (both sides)."""
        q = plain_words(raw)
        return max((2 * len(q & p) / (len(q) + len(p)) for p in self.wording[e.key] if q or p), default=0)

    def score(self, query, e):
        total = self.weigh(query)
        if not total:
            return 0
        q = set(query)
        best, union = 0, set()
        for phrase in self.phrases[e.key]:
            p = set(phrase)
            hit = q & p
            union |= hit
            if hit:
                got = self.weigh(hit)
                # asking all of it, and asking nothing but it
                best = max(best, 0.72 * got / total + 0.28 * got / self.weigh(p))
        if not union:
            # Only mentioned in passing in the explanation.
            return 0.4 * self.weigh(q & self.body[e.key]) / total
        rest = (q & self.body[e.key]) - union
        return 0.78 * best + 0.22 * (self.weigh(union) + 0.5 * self.weigh(rest)) / total


@lru_cache(maxsize=1)
def index():
    return Index(entries().values())


def _custom():
    """Answers the owner wrote to questions the assistant did not know."""
    from .models import Question
    return [Entry('q:%d' % q.pk, 'custom', q.text, (), q.answer,
                  needs=('managers',) if q.audience == Question.AUDIENCE_MANAGERS else ())
            for q in Question.objects.exclude(answer='').order_by('-last_at')[:500]]


def _intent(raw):
    """What kind of answer the wording asks for."""
    words = set(normalize(raw).split())
    if words & {'يعني', 'معني', 'معناها', 'معناه', 'الفرق', 'فرق', 'بيتحسب', 'تتحسب', 'يتحسب', 'تحسب', 'يحسب'}:
        return {'fact': 0.10, 'fix': -0.06}
    if words & {'ليه', 'لماذا', 'ليش', 'مش', 'مبيشتغلش', 'مابيشتغلش', 'رساله', 'خطا', 'مشكله', 'بيقولي',
                'بيقول', 'بيطلع', 'مبيطلعش', 'مرفوض', 'رافض', 'لا', 'مو', 'لم'} or any(map(negated, words)):
        return {'fix': 0.10, 'fact': 0.04}
    if words & {'فين', 'وين', 'اين', 'منين', 'الاقي', 'صفحه', 'شاشه', 'تقرير', 'كشف', 'اشوف', 'اعرف', 'كام', 'مين'}:
        return {'page': 0.07, 'fix': -0.06}
    if words & {'اعداد', 'اعدادات', 'ثوابت', 'خيار'}:
        return {'setting': 0.12}
    return {'lesson': 0.10, 'fix': -0.06}


def can_see(user, e):
    if e.page and not any(access.can_open(user, p) for p in pages_of(e.page)):
        return False
    for need in e.needs:
        if need == 'managers':
            if not (access.is_owner(user) or has_permission(user, 'settings', 'view')):
                return False
        elif not access.allowed(user, need):
            return False
    return all(s.optional or step_allowed(user, s) for s in e.steps)


def step_allowed(user, s):
    if s.page and not any(access.can_open(user, p) for p in pages_of(s.page)):
        return False
    return access.allowed_all(user, s.needs)


def search(raw, limit=8):
    """[(score, entry)] best first, whoever is asking."""
    idx, extra = index(), _custom()
    own = Index(extra) if extra else None
    known = idx.vocabulary | (own.vocabulary if own else set())
    query = []
    for t in tokens(raw):
        t = correct(t, known)
        if t not in query:
            query.append(t)
    if not query:
        return []
    bonus = _intent(raw)
    found = []
    for source, plus in ((idx, 0), (own, 0.08)):
        if source is None:
            continue
        for e in source.items:
            # One scale for both: weigh the words by the main catalogue.
            if source is own:
                own.idf, own.rare = idx.idf, idx.rare
            s = source.score(query, e)
            if s <= 0:
                continue
            if s >= MAYBE:
                s += bonus.get(e.kind, 0) + plus
                s += 0.10 * source.literal(raw, e)
            if e.kind == 'setting' and 'setting' not in bonus:
                s -= 0.04
            found.append((s, e))
    found.sort(key=lambda x: (-x[0], -x[1].popular))
    return found[:limit]


# Two entries under one wording: the steps first, then the explanation, then the screen.
ORDER = ('custom', 'lesson', 'fact', 'fix', 'page', 'setting')


def exact(raw):
    for e in _custom():
        if phrase_key(e.title) == phrase_key(raw):
            return [e]
    known = index().exact
    same = known.get(normalize(raw)) or known.get(phrase_key(raw)) or []
    return sorted(same, key=lambda e: ORDER.index(e.kind))


def is_plain(raw, score, e):
    """Sure enough to answer outright. A wrong answer said with confidence costs more than one
    extra click, so the words themselves must be alike too, not only the ideas behind them."""
    alike = index().literal(raw, e) if e.key in index().wording else 1
    return alike >= 0.6 or (alike >= 0.5 and score >= 0.75)


def ask(user, raw):
    """('answer', entry) | ('choose', [entries]) | ('denied', None) | ('unknown', [near ones])"""
    same = exact(raw)
    if same:                  # asked in the very words it is written under
        mine = [e for e in same if can_see(user, e)]
        return ('answer', mine[0]) if mine else ('denied', None)
    found = search(raw, limit=30)
    mine = [(s, e) for s, e in found if can_see(user, e)]
    top = found[0][0] if found else 0
    best = mine[0][0] if mine else 0
    if top >= SURE and not can_see(user, found[0][1]) and best < max(SURE, top - CLEAR_LEAD):
        return 'denied', None
    maybe = [e for s, e in mine if s >= MAYBE]
    if maybe:
        close = [e for s, e in mine if s >= best - CLEAR_LEAD and s >= SURE]
        if best >= SURE and is_plain(raw, best, mine[0][1]) and (len(close) == 1 or best >= 0.9):
            return 'answer', mine[0][1]
        return 'choose', maybe[:5]
    return 'unknown', [e for _s, e in mine[:3]]


def twin(name):
    """Editing something is the same form as adding it: `deal_edit` -> `deal_create`."""
    for end in ('_update', '_edit', '_form'):
        if name.endswith(end):
            for other in ('_create', '_add', '_list'):
                if 'page:' + name[:-len(end)] + other in entries():
                    return name[:-len(end)] + other
    return name


# ── what is sent to the browser ─────────────────────────────────────────────

def url_of(name):
    try:
        return reverse(name)
    except NoReverseMatch:
        return ''             # a record's page: reached by clicking the record


def brief(e):
    return {'key': e.key, 'title': e.title, 'kind': e.kind}


def full(user, e):
    related = [entries()[k] for k in e.see if k in entries()]
    places = [p for p in pages_of(e.page) if access.can_open(user, p)]
    url = next((u for u in map(url_of, places) if u), '')
    return dict(brief(e), text=e.text, steps=[s['note'] for s in steps_for(user, e)],
                url=url if e.kind != 'lesson' else '', tour=bool(e.steps) or bool(url),
                see=[brief(r) for r in related if can_see(user, r)])


def steps_for(user, e):
    out, here = [], pages_of(e.page)
    for s in e.steps:
        if not step_allowed(user, s):
            continue          # only optional ones get here (see can_see)
        here = pages_of(s.page) or here
        places = [p for p in here if access.can_open(user, p)]
        out.append({
            'instead': [client_target(t) for t in s.instead.split(' || ')] if s.instead else [],
            'target': [client_target(t) for t in s.target.split(' || ')], 'note': s.note, 'do': s.do,
            'also': [client_target(t) for t in s.also.split(' || ')] if s.also else [],
            'optional': s.optional, 'warn': s.warn, 'many': s.dynamic,
            'pages': [{'name': p, 'url': url_of(p), 'title': page_title(p)} for p in places],
        })
    return out


def client_target(t):
    """`>customer_detail` becomes a pattern the browser can test links with."""
    t = t.strip()
    return '>' + access.route_regex(t[1:]) if t.startswith('>') else t


def page_title(name):
    e = entries().get('page:' + name) or entries().get('page:' + twin(name))
    return e.title if e else ''


def tour(user, e):
    steps = steps_for(user, e)
    if not steps:             # a screen: just take them there
        places = [p for p in pages_of(e.page) if access.can_open(user, p)]
        steps = [{'target': [], 'note': 'هذه هي صفحة «%s».' % page_title(places[0]), 'do': 'info', 'optional': False, 'many': False,
                  'warn': '', 'pages': [{'name': p, 'url': url_of(p), 'title': page_title(p)} for p in places]}] \
            if places else []
    return {'key': e.key, 'title': e.title, 'steps': steps}


def suggestions(user, page, limit=6):
    """This screen's lessons first, then what people ask about most."""
    mine = [e for e in entries().values() if e.kind in ('lesson', 'fix', 'fact') and can_see(user, e)]
    here = sorted((e for e in mine if page and page in pages_of(e.page) and e.kind == 'lesson'),
                  key=lambda e: -e.popular)
    rest = sorted((e for e in mine if e.popular and e not in here), key=lambda e: -e.popular)
    top = here[:limit - 1]
    return [brief(e) for e in (top + rest)[:limit]]

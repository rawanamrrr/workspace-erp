"""The explanations must keep matching the program: a renamed button, a removed field or a
new page without an explanation fails here, before a member of staff is sent to look for it."""
import inspect
import re
from datetime import timedelta

from bs4 import BeautifulSoup
from django.contrib.auth.models import User
from django.template.loader import get_template
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from licensing.models import SystemLicense
from django.utils import timezone

from products.models import Warehouse
from workspace.models import Space

from assistant import access, catalog

# Links whose address is filled in by the page's own script.
SCRIPTED = {'workspace:session': ':href="s.url"'}

# Addresses that are not screens of their own.
NOT_SCREENS = re.compile(
    r'(^|[:_])(ajax|api|delete|export|download|print|pdf|json|template|thermal|toggle|search|check|favicon|public|token)($|[_])'
    r'|^admin|^assistant:|^restaurant:modifier_recipe_edit$|_alias$|_(ajax|api|pdf|json|excel|csv|delete)$')


def view_of(name):
    view = access._views()[name][0]
    return getattr(view, 'view_class', None) or inspect.unwrap(view)


def template_source(name, seen=None):
    """The text of every template a page is made of (the shared frame left out)."""
    seen = set() if seen is None else seen
    if name in seen or name == 'base.html':
        return ''
    seen.add(name)
    try:
        path = get_template(name).origin.name
    except Exception:
        return ''
    with open(path, encoding='utf-8-sig') as f:
        text = f.read()
    for inner in re.findall(r"{%\s*(?:include|extends)\s+['\"]([^'\"]+)['\"]", text):
        text += template_source(inner, seen)
    return text


def templates_of(page):
    view = view_of(page)
    source = inspect.getsource(view)
    module = inspect.getmodule(view)
    names = set(re.findall(r"['\"]([\w/]+\.html)['\"]", source))
    for helper in set(re.findall(r'\breturn (_?\w+)\(', source)):       # «return _form(request, ...)»
        fn = getattr(module, helper, None)
        if inspect.isfunction(fn) and fn.__module__.startswith(view.__module__.split('.')[0]):
            names |= set(re.findall(r"['\"]([\w/]+\.html)['\"]", inspect.getsource(fn)))
    if inspect.isclass(view):
        names.add(getattr(view, 'template_name', '') or '')
    return names


def open_for_business(user):
    """A signed-in user on a licensed, already set-up system."""
    SystemLicense.objects.get_or_create(
        pk=1, defaults={'subscription_expires_at': timezone.now() + timedelta(days=90)})
    if hasattr(user, 'profile'):
        user.profile.onboarding_completed = True
        user.profile.save()
    return user


flat = lambda s: re.sub(r'\s+', ' ', s or '').strip()


class ContentTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        branch = Warehouse.objects.first() or Warehouse.objects.create(name='Main')
        Space.objects.create(branch=branch, name='Open', space_type=Space.TYPE_OPEN, capacity=10, hourly_rate=20)
        cls.owner = open_for_business(User.objects.create_superuser('assistant_owner', password='x'))

    def setUp(self):
        self.client.force_login(self.owner)
        self.pages, self.sources = {}, {}

    def soup(self, page):
        if page not in self.pages:
            response = self.client.get(reverse(page), follow=True)
            self.pages[page] = (response.status_code, BeautifulSoup(response.content, 'html.parser'))
        return self.pages[page]

    def source(self, page):
        if page not in self.sources:
            self.sources[page] = '\n'.join(template_source(t) for t in templates_of(page) if t)
        return self.sources[page]

    def on_page(self, soup, t):
        k, v = t[0], t[1:]
        if k == '#':
            return soup.find(id=v)
        if k == '@':
            return soup.find(attrs={'name': v}, type=lambda x: x != 'hidden')
        if k == '.':
            return soup.find(class_=v)
        if k == '~':
            return soup.find(lambda n: any(a.startswith('x-model') and x == v for a, x in n.attrs.items()))
        if k == '!':
            return soup.find(lambda n: any(
                (a == 'onclick' or re.match('(@|x-on:)(click|change)', a)) and v in str(x) for a, x in n.attrs.items()))
        if k == '>':
            pattern = re.compile(access.route_regex(v))
            return any(pattern.match(a['href'].split('?')[0]) for a in soup.find_all('a', href=True))
        return soup.find(lambda n: n.name in ('button', 'a', 'label', 'summary', 'h2', 'h3', 'input') and (
            t in flat(n.get_text(' ')) or t in flat(n.get('title')) or t in flat(n.get('value'))))

    def in_source(self, text, t):
        k, v = t[0], t[1:]
        if k == '#':
            return re.search(r'''id=["']%s["']''' % re.escape(v), text)
        if k == '@':
            return re.search(r'''name=["']%s["']|{{ ?form\.%s\b|render_field form\.%s\b''' % ((re.escape(v),) * 3), text)
        if k == '.':
            return re.search(r'[\w-]*%s\b' % re.escape(v), text) or v.startswith('swal2')
        if k == '~':
            return re.search(r'''x-model[\w.]*=["']%s["']''' % re.escape(v), text)
        if k == '!':
            return v in text
        if k == '>':
            return SCRIPTED.get(v, '\0') in text or re.search(r'''{%%\s*url\s+["']%s["']''' % re.escape(v), text)
        return t in flat(text)

    def test_everything_named_exists(self):
        entries = catalog.entries()
        wrong = []
        for key, e in entries.items():
            wrong += ['%s -> see %s' % (key, s) for s in e.see if s not in entries]
            named = catalog.pages_of(e.page) + [p for s in e.steps for p in catalog.pages_of(s.page)]
            named += [t[1:] for s in e.steps for t in s.target.split(' || ') if t.startswith('>')]
            named += [n for n in e.needs + tuple(x for s in e.steps for x in s.needs)
                      if '.' not in n and n not in access.RIGHTS]
            wrong += ['%s -> page %s' % (key, p) for p in named if not access.exists(p)]
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

    def test_every_screen_is_explained(self):
        entries = catalog.entries()
        missing = []
        for name in access._views():
            if NOT_SCREENS.search(name) or 'page:' + catalog.twin(name) in entries:
                continue
            view = view_of(name)
            if not view.__module__.split('.')[0] in ('workspace', 'sales', 'products', 'crm', 'accounts', 'financial',
                                                     'restaurant', 'settings', 'dashboard', 'licensing',
                                                     'attendance_devices', 'search_system'):
                continue
            if templates_of(name) and any("{% extends 'base.html' %}" in template_source(t) or
                                          '{% extends "base.html" %}' in template_source(t) for t in templates_of(name)):
                missing.append(name)
        self.assertFalse(missing, '\n' + '\n'.join(missing))

    def test_every_button_and_field_is_really_there(self):
        wrong = []
        for e in catalog.entries().values():
            here = catalog.pages_of(e.page)
            for s in e.steps:
                here = catalog.pages_of(s.page) or here
                if not s.target:
                    continue
                targets = [t.strip() for t in s.target.split(' || ')]
                for page in here:
                    ok = False
                    try:
                        reverse(page)
                        needs_record = False
                    except NoReverseMatch:
                        needs_record = True
                    if not s.dynamic and not needs_record:
                        status, soup = self.soup(page)
                        if status != 200:
                            wrong.append('%s: %s answered %s' % (e.key, page, status))
                            continue
                        ok = any(self.on_page(soup, t) for t in targets)
                    elif e.kind == 'setting':
                        ok = self.on_page(self.soup(page)[1], targets[0])
                    else:
                        ok = any(self.in_source(self.source(page), t) for t in targets)
                        if not ok:
                            try:
                                ok = any(self.on_page(self.soup(page)[1], t) for t in targets)
                            except NoReverseMatch:
                                pass
                    # the other parts lit with it: somewhere in the page's source
                    for t in filter(None, s.also.split(' || ') + s.instead.split(' || ')):
                        if t != 'form' and not self.in_source(self.source(page), t) and not (
                                not needs_record and self.on_page(self.soup(page)[1], t)):
                            wrong.append('%s: beside %r not found on %s' % (e.key, t, page))
                    if not ok:
                        wrong.append('%s: %r not found on %s' % (e.key, s.target, page))
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

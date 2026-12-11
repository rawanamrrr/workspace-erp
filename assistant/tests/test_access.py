"""What the assistant thinks a person may open is what the program really lets them open, and
nothing beyond it ever reaches their browser."""
import json
import logging
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import NoReverseMatch, reverse

from accounts.models import Role
from assistant import access, catalog, rules, views
from assistant.models import Question

from .test_content import open_for_business
from . import simple
from .everyday import EVERYDAY
from .phrases import NONSENSE, phrases

ROLES = {
    'reception': {'workspace': ['view', 'checkin', 'checkout', 'bookings', 'sell'], 'waiter': ['view', 'create', 'edit'],
                  'crm': ['view']},
    'cashier': {'pos': ['view', 'create']},
    'stock': {'products': ['view', 'create', 'edit']},
    'nothing': {},
}


class AccessTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = open_for_business(User.objects.create_superuser('asst_owner', password='x'))
        cls.staff = {}
        for name, permissions in ROLES.items():
            user = User.objects.create_user('asst_' + name, password='x')
            role = Role.objects.create(name='asst ' + name, permissions=permissions)
            user.profile.roles.add(role)
            cls.staff[name] = open_for_business(User.objects.get(pk=user.pk))

    def setUp(self):
        logging.disable(logging.WARNING)          # hundreds of expected refusals
        self.addCleanup(logging.disable, logging.NOTSET)

    def post(self, name, **body):
        return self.client.post(reverse('assistant:' + name), json.dumps(body), content_type='application/json')

    def test_agrees_with_the_real_pages(self):
        wrong = []
        for who, user in self.staff.items():
            self.client.force_login(user)
            for e in catalog.entries().values():
                # The licence page lets anyone in on purpose, but it is the owner's business.
                if e.kind != 'page' or e.page == 'license_activation':
                    continue
                try:
                    url = reverse(e.page)
                except NoReverseMatch:
                    continue
                status = self.client.get(url).status_code
                if access.can_open(user, e.page) and status not in (200, 302):
                    wrong.append('%s is offered %s but gets %s' % (who, e.page, status))
                if not access.can_open(user, e.page) and status == 200:
                    wrong.append('%s can open %s but is not told' % (who, e.page))
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

    def test_nothing_forbidden_is_sent(self):
        """Every entry, asked for directly by its key and by its own title."""
        for who, user in self.staff.items():
            self.client.force_login(user)
            for e in catalog.entries().values():
                ok = catalog.can_see(user, e)
                r = self.post('entry', key=e.key, tour=True)
                self.assertEqual(r.status_code, 200 if ok else 403, (who, e.key))
                if not ok:
                    self.assertNotIn('tour', r.json())
                    self.assertNotIn('entry', r.json())
                found = self.post('ask', text=e.title).json()
                sent = [i['key'] for i in found.get('items', [])]
                if 'entry' in found:
                    sent += [found['entry']['key']] + [s['key'] for s in found['entry']['see']]
                for key in sent:
                    if not key.startswith('q:'):
                        self.assertTrue(catalog.can_see(user, catalog.entries()[key]), (who, e.title, key))

    def test_refusal_gives_no_details(self):
        self.client.force_login(self.staff['cashier'])
        d = self.post('ask', text='ازاي اصرف مرتب موظف').json()
        self.assertEqual(set(d), {'type', 'text', 'mood'})
        self.assertIn('خارج صلاحياتك', d['text'])

    def test_optional_steps_beyond_permission_are_dropped(self):
        viewer = self.staff['stock']
        for e in catalog.entries().values():
            if catalog.can_see(viewer, e):
                shown = {s['note'] for s in catalog.steps_for(viewer, e)}
                for s in e.steps:
                    if not catalog.step_allowed(viewer, s):
                        self.assertNotIn(s.note, shown)

    def test_signed_out(self):
        self.client.logout()
        self.assertEqual(self.post('ask', text='x').status_code, 302)

    def test_owner_page(self):
        self.client.force_login(self.staff['reception'])
        self.assertEqual(self.client.get(reverse('assistant:questions')).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse('assistant:questions')).status_code, 200)

    def test_a_rule_does_not_open_what_the_person_may_not_see(self):
        for q in ('دخلنا كام النهارده', 'ايراد الشهر كام', 'صافي الربح كام', 'اصرف المرتبات'):
            kind, got = catalog.ask(self.staff['nothing'], q)
            self.assertEqual(kind, 'denied', q)


class MatchingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = open_for_business(User.objects.create_superuser('asst_owner2', password='x'))
        cls.clerk = open_for_business(User.objects.create_user('asst_clerk', password='x'))

    def ask(self, text, user=None):
        self.client.force_login(user or self.owner)
        return self.client.post(reverse('assistant:ask'), json.dumps({'text': text}), content_type='application/json').json()

    def test_the_way_people_really_ask(self):
        wrong, choose = [], 0
        for q, keys in phrases():
            kind, found = catalog.ask(self.owner, q)
            if kind == 'answer' and found.key in keys:
                continue
            if kind == 'choose' and any(e.key in keys for e in found):
                choose += 1
                continue
            wrong.append('%s -> %s %s' % (q, kind, found.key if kind == 'answer' else [e.key for e in found or []]))
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))
        self.assertLess(choose, 20)

    def test_never_sure_about_what_it_does_not_know(self):
        for q in NONSENSE.strip().splitlines():
            self.assertNotEqual(catalog.ask(self.owner, q)[0], 'answer', q)

    def test_unknown_is_kept_once_and_the_owner_answer_is_used(self):
        for _ in range(2):
            d = self.ask('فيه ركن للصلاه عندكم')
            self.assertNotIn('entry', d)
        q = Question.objects.get()
        self.assertEqual(q.times, 2)
        self.client.force_login(self.owner)
        self.client.post(reverse('assistant:question_save', args=[q.pk]),
                         {'action': 'save', 'answer': 'نعم، بجوار المدخل.', 'audience': 'managers'})
        self.assertEqual(self.ask('ركن الصلاه فيه ولا لا')['entry']['text'], 'نعم، بجوار المدخل.')
        self.assertNotIn('entry', self.ask('ركن الصلاه فيه ولا لا', self.clerk))
        Question.objects.update(audience='all')
        self.assertIn('entry', self.ask('ركن الصلاه فيه ولا لا', self.clerk))

    def test_small_talk_and_rubbish(self):
        for q in ('شكرا', 'السلام عليكم', '', '؟؟؟', '<script>'):
            self.assertNotIn('entry', self.ask(q))
        self.client.force_login(self.owner)
        for body in ('[]', 'x', '{"text": 5}', '{"text": null}'):
            r = self.client.post(reverse('assistant:ask'), body, content_type='application/json')
            self.assertEqual(r.status_code, 200)

    def test_everyday_questions_are_never_answered_with_something_else(self):
        wrong = []
        for line in EVERYDAY.strip().splitlines():
            q, keys = (x.strip() for x in line.split('|'))
            kind, got = catalog.ask(self.owner, q)
            got = [got.key] if kind == 'answer' else [e.key for e in got or []]
            if '-' in keys.split():
                if kind == 'answer' and q != 'ازاي اتعلم انجليزي':      # «english» is a wording of its own
                    wrong.append('%s -> %s' % (q, got))
            elif not set(got) & set(keys.split()):
                wrong.append('%s -> %s %s' % (q, kind, got))
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

    def test_simple_questions_are_answered(self):
        wrong, asked, straight = [], 0, 0
        for text in (simple.SIMPLE, simple.FRESH, simple.LAST, simple.BLIND, simple.FINAL,
                     simple.PLACES, simple.PLACES_BLIND):
            for q, keys in simple.pairs(text):
                kind, got = catalog.ask(self.owner, q)
                got = [got.key] if kind == 'answer' else [e.key for e in got or []]
                if '-' in keys:
                    if kind == 'answer' and q != 'الساعة كام':          # small talk, answered before the search
                        wrong.append('%s -> %s' % (q, got))
                    continue
                asked += 1
                straight += kind == 'answer'
                if not set(got) & keys:
                    wrong.append('%s -> %s %s' % (q, kind, got))
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))
        self.assertGreater(straight / asked, 0.9)

    def test_the_rules_name_real_entries_and_ideas(self):
        ideas = set().union(*rules._lexicon().values())
        for keys, need, never, may in rules._rules():
            for k in keys:
                self.assertTrue(k == '~' or k in catalog.entries(), k)
            self.assertFalse((set().union(*need) | never | may) - ideas, keys)

    def test_the_written_wording_finds_its_own_entry(self):
        for e in catalog.entries().values():
            for words in (e.title,) + tuple(e.ask):
                self.assertIn(e, catalog.exact(words), words)
                kind, got = catalog.ask(self.owner, words)
                self.assertEqual(kind, 'answer', words)
                self.assertIn(got, catalog.exact(words), words)

    def test_divo_answers_to_his_name(self):
        self.client.force_login(self.owner)
        plain = self.post('ask', text='ازاي احجز غرفة').json()
        for q in ('يا ديڤو ازاي احجز غرفة', 'ديفو ازاي احجز غرفة', 'ازاي احجز غرفة يا ديفو؟', 'divo ازاي احجز غرفة'):
            self.assertEqual(self.post('ask', text=q).json(), plain, q)
        self.assertEqual(self.post('ask', text='ديفو').json()['mood'], 'greeting')
        for q in ('مين ديڤو', 'مين ديفو؟', 'انت مين', 'اسمك ايه'):
            self.assertEqual(self.post('ask', text=q).json()['entry']['key'], 'assistant-self', q)

    def test_every_face_has_its_picture(self):
        root = Path(settings.BASE_DIR) / 'static' / 'assistant'
        script = (root / 'assistant.js').read_text(encoding='utf-8')
        faces = set(re.findall(r"(\w+): '", script.split('const SAYS = {')[1].split('};')[0])) | {'celebrating', 'head'}
        sent = set(re.findall(r"'mood': '(\w+)'", (Path(settings.BASE_DIR) / 'assistant' / 'views.py').read_text(encoding='utf-8')))
        self.assertGreater(len(faces), 10)
        self.assertFalse((sent | {row[2] for row in views.SMALL_TALK}) - faces)
        for face in faces:
            self.assertTrue((root / 'divo' / (face + '.webp')).is_file(), face)

    def post(self, name, **body):
        return self.client.post(reverse('assistant:' + name), json.dumps(body), content_type='application/json')

"""Every screen and every button is known to the assistant, by several names and however it is
asked about. A new button or screen fails here until it is named in content/buttons.py or
content/page_words.py."""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth.models import User
from django.test import TestCase

from assistant import catalog
from assistant.text import name_key, normalize

from .test_content import open_for_business

NOT_SCREENS = ('emails/', 'registration/', '_print', 'print_', 'receipt', '404', '500')
# Written by the record itself, not the program: prices, codes, invoice numbers.
DATA = {normalize(x) for x in ('فاتورة #', 'ج.م', 'كود: ج.م', 'فاتورة # ج.م')}
BUTTON_ASKED = ('%s', 'زرار %s بيعمل ايه', 'فين زرار %s', 'يعني ايه %s', 'زر %s فايدته ايه', 'مش لاقي زرار %s', 'امتى ادوس على %s')
PAGE_ASKED = ('%s', 'فين صفحة %s', 'افتحلي %s', 'شاشة %s بتعمل ايه', 'عايز اشوف %s')


def _clean(s):
    return ' '.join(re.sub(r'\{%.*?%\}|\{\{.*?\}\}|\{#.*?#\}|<[^>]*>|&#?\w+;', ' ', s, flags=re.S).split())


def buttons():
    """{label: template}"""
    out, root = {}, Path(settings.BASE_DIR) / 'templates'
    for f in root.rglob('*.html'):
        name = f.relative_to(root).as_posix()
        if any(x in name for x in NOT_SCREENS):
            continue
        t = re.sub(r'\{% comment %\}.*?\{% endcomment %\}|<!--.*?-->', '', f.read_text(encoding='utf-8'), flags=re.S)
        labels = []
        for m in re.finditer(r'''<(button|a|summary)\b((?:"[^"]*"|'[^']*'|[^>"'])*)>(.*?)</\1>''', t, re.S):
            label, tip = _clean(m[3]), re.search(r'\btitle="([^"]*)"', m[2])
            if not re.search('[ء-ي]', label) and tip:
                label = _clean(tip[1])
            labels.append(label)
        labels += re.findall(r"(?:confirmButtonText|denyButtonText)\s*:\s*'([^']+)'", t)
        for label in labels:
            if re.search('[ء-ي]', label) and len(label) < 60 and '${' not in label and normalize(label) not in DATA:
                out.setdefault(label, name)
    return out


class ButtonTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = open_for_business(User.objects.create_superuser('asst_btn', password='x'))

    def _wrong(self, frames, names):
        idx, wrong = catalog.index(), []
        for name in names:
            mine = {e.key for e in idx.exact.get(normalize(name), []) + idx.names.get(name_key(name), [])}
            for frame in frames:
                kind, got = catalog.ask(self.owner, frame % name)
                got = [got] if kind == 'answer' else got or []
                if not {e.key for e in got} & mine:
                    wrong.append('%s -> %s' % (frame % name, [e.key for e in got]))
        return wrong

    def test_every_button_is_explained_however_it_is_asked_about(self):
        found = buttons()
        self.assertGreater(len(found), 500)
        known = catalog.index().exact
        missing = ['%s (%s)' % x for x in found.items() if not known.get(normalize(x[0]))]
        self.assertFalse(missing, '\n' + '\n'.join(missing))
        wrong = self._wrong(BUTTON_ASKED, found)
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

    def test_every_entry_has_several_names(self):
        few = [(e.key, len(e.ask)) for e in catalog.entries().values()
               if len({normalize(a) for a in e.ask}) < (4 if e.kind == 'setting' else 6)]
        self.assertFalse(few)

    def test_every_screen_is_found_however_it_is_asked_about(self):
        names = [n for e in catalog.entries().values() if e.kind == 'page' for n in (e.title,) + tuple(e.ask)]
        wrong = self._wrong(PAGE_ASKED, names)
        self.assertFalse(wrong, '\n' + '\n'.join(wrong))

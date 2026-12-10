from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from assistant import guide
from assistant.tests.test_content import open_for_business


class GuideTests(TestCase):
    def test_every_entry_has_a_section(self):
        names = {name for name, *_ in guide.SECTIONS}
        lost = [k for k, s in guide.section_of().items() if s not in names]
        self.assertEqual(lost, [])
        for _n, _t, _i, keys in guide.SECTIONS:          # a renamed entry would shift everything after it
            for key in keys:
                self.assertIn(key, guide.section_of())

    def test_shows_only_what_the_reader_may_do(self):
        owner = User.objects.create_superuser('guide_owner', password='x')
        open_for_business(owner)
        plain = User.objects.create_user('guide_plain', password='x')
        self.client.force_login(owner)
        page = self.client.get(reverse('user_guide')).content.decode()
        self.assertIn('data-assistant-show="refund"', page)
        self.assertNotIn('الويتر', page)
        open_for_business(plain)
        self.client.force_login(plain)
        page = self.client.get(reverse('user_guide')).content.decode()
        for key in ('refund', 'withdraw', 'add-user', 'add-product', 'sell'):
            self.assertNotIn('data-assistant-show="%s"' % key, page)

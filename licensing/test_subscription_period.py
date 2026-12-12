"""A token for N days gives exactly N days, the screens warn before the end, and the
system really locks once the grace days are over."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from licensing.models import SystemLicense
from licensing.utils import generate_token


class SubscriptionPeriodTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_superuser('owner', '', 'x')
        self.user.profile.onboarding_completed = True
        self.user.profile.save()
        self.client = Client(SERVER_NAME='localhost')
        self.client.force_login(self.user)

    def license(self, ends_in, **extra):
        SystemLicense.objects.all().delete()
        lic = SystemLicense(store_id='STORE-T',
                            subscription_expires_at=(timezone.now() + ends_in) if ends_in is not None else None, **extra)
        lic.save()
        return lic

    def extend(self, days):
        token = generate_token('STORE-T', 'EXTEND_SUBSCRIPTION', str(days))
        r = self.client.post(reverse('license_activation'), {'token': token})
        self.assertTrue(r.json().get('success'), r.json())
        return SystemLicense.objects.get(pk='STORE-T')

    def days_left(self, lic):
        return round((lic.subscription_expires_at - timezone.now()).total_seconds() / 86400)

    def page(self):
        return self.client.get('/workspace/bookings/')

    def test_a_new_install_has_no_free_time(self):
        self.license(None)                                    # what a fresh install starts with
        r = self.page()
        self.assertEqual(r.status_code, 302)
        self.assertIn('status=inactive', r['Location'])
        page = self.client.get(r['Location'])
        self.assertContains(page, 'النظام غير مفعّل بعد')

    def test_first_token_gives_exactly_its_days(self):
        for days in (30, 7, 90):
            self.license(None)
            self.assertEqual(self.days_left(self.extend(days)), days)
            self.assertEqual(self.page().status_code, 200)

    def test_owner_account_token_with_days(self):
        self.license(None)
        token = generate_token('STORE-T', 'CREATE_MASTER_USER', 'client_owner|Pass-1234||30')
        self.assertTrue(self.client.post(reverse('license_activation'), {'token': token}).json().get('success'))
        lic = SystemLicense.objects.get(pk='STORE-T')
        self.assertEqual(self.days_left(lic), 30)
        self.assertEqual(self.days_left(self.extend(30)), 60, 'the next token is a renewal on top')

    def test_renewal_adds_to_the_time_left(self):
        self.license(timedelta(days=10), paid_extensions=1)
        self.assertEqual(self.days_left(self.extend(30)), 40)

    def test_late_renewal_still_gives_a_whole_month(self):
        self.license(-timedelta(days=3), paid_extensions=1)
        self.assertEqual(self.days_left(self.extend(30)), 30)

    def test_no_warning_with_plenty_of_time(self):
        self.license(timedelta(days=20))
        self.assertNotContains(self.page(), 'ينتهي الاشتراك خلال')

    def test_warning_in_the_last_week(self):
        self.license(timedelta(days=5))
        r = self.page()
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'ينتهي الاشتراك خلال')

    def test_grace_days_work_but_say_it_has_ended(self):
        self.license(-timedelta(hours=1))
        for _ in range(3):                    # stays usable on later requests too
            r = self.page()
            self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'انتهى الاشتراك — سيُقفل النظام بعد')

    def test_locks_after_the_grace_days_and_says_expired(self):
        lic = self.license(-timedelta(days=6))
        lic.grace_period_started_at = lic.subscription_expires_at
        lic.save()
        for _ in range(2):
            r = self.page()
            self.assertEqual(r.status_code, 302)
            self.assertIn('status=expired', r['Location'])
        lic.refresh_from_db()
        self.assertTrue(lic.system_locked)
        self.assertTrue(lic.is_signature_valid())

    def test_renewing_unlocks(self):
        lic = self.license(-timedelta(days=6), paid_extensions=1)
        lic.grace_period_started_at = lic.subscription_expires_at
        lic.save()
        self.page()                                       # locks
        self.extend(30)
        self.assertEqual(self.page().status_code, 200)


class BannerAdminOnlyTests(SubscriptionPeriodTests):
    def test_staff_without_admin_do_not_see_it(self):
        self.license(timedelta(days=5))
        clerk = User.objects.create_user('clerk', password='x')
        clerk.profile.onboarding_completed = True
        clerk.profile.save()
        c = Client(SERVER_NAME='localhost'); c.force_login(clerk)
        self.assertNotIn('ينتهي الاشتراك خلال', c.get('/workspace/bookings/', follow=True).content.decode())
        self.assertContains(self.page(), 'ينتهي الاشتراك خلال')  # admin does


class ActivationPageHeaderTests(SubscriptionPeriodTests):
    """Opened from the login screen nobody is signed in: a plain bar with the way back,
    not the system's empty menu bar. Signed in, the normal bar stays."""

    def test_signed_out_gets_the_plain_bar(self):
        self.license(timedelta(days=30))
        html = Client(SERVER_NAME='localhost').get(reverse('license_activation')).content.decode()
        self.assertIn('العودة لتسجيل الدخول', html)
        self.assertNotIn('id="topnav-items"', html)

    def test_signed_in_keeps_the_menu(self):
        self.license(timedelta(days=30))
        html = self.client.get(reverse('license_activation')).content.decode()
        self.assertIn('id="topnav-items"', html)
        self.assertNotIn('العودة لتسجيل الدخول', html)
        self.assertIn('assistant/assistant.css', html[:html.index('</head>')])

"""
The two things every single request used to pay for, and no longer does:

* a session row rewritten on EVERY request (SESSION_SAVE_EVERY_REQUEST) — now only when
  the session changes, plus a "still active" touch at most every 5 minutes;
* the policy / licence rows re-read on every lookup — now once per request.

These tests pin the behaviour that must not be lost while saving that work: an active user
is not logged out, and a setting saved in the middle of a request is seen immediately.
"""
import time

from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.http import HttpResponse
from django.test import RequestFactory, TestCase

from accounts.middleware import SessionTouchMiddleware
from settings.models import SystemPolicy
from settings.policies import get_policy
from textile_pos import request_cache
from textile_pos.request_cache import RequestCacheMiddleware


class SessionTouchTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user('touch', password='x')
        self.client.force_login(self.user)

    def _expiry(self):
        return Session.objects.get(pk=self.client.session.session_key).expire_date

    def test_first_request_stamps_the_session(self):
        self.client.get('/accounts/login/')
        self.assertIn(SessionTouchMiddleware.KEY, self.client.session)

    def test_request_soon_after_does_not_rewrite_the_session(self):
        self.client.get('/accounts/login/')
        before = self._expiry()
        self.client.get('/accounts/login/')
        self.assertEqual(self._expiry(), before)

    def test_request_after_the_interval_pushes_the_expiry_forward(self):
        self.client.get('/accounts/login/')
        session = self.client.session
        session[SessionTouchMiddleware.KEY] = int(time.time()) - SessionTouchMiddleware.TOUCH_EVERY - 5
        session.save()
        Session.objects.filter(pk=session.session_key).update(
            expire_date=self._expiry().replace(year=2000))
        self.client.get('/accounts/login/')
        self.assertGreater(self._expiry().year, 2000)

    def test_anonymous_visitor_gets_no_session_row(self):
        self.client.logout()
        Session.objects.all().delete()
        self.client.get('/accounts/login/')
        self.assertNotIn(SessionTouchMiddleware.KEY, self.client.session)


class RequestCacheTests(TestCase):
    KEY = 'sales.show_profit_on_invoice'

    def _policy(self, value):
        obj, _ = SystemPolicy.objects.get_or_create(pk=1)
        obj.values = {self.KEY: value}
        obj.save()

    def _in_request(self, view):
        return RequestCacheMiddleware(view)(RequestFactory().get('/'))

    def test_outside_a_request_nothing_is_cached(self):
        self._policy(True)
        with self.assertNumQueries(2):
            get_policy(self.KEY)
            get_policy(self.KEY)

    def test_inside_a_request_the_row_is_read_once(self):
        self._policy(True)

        def view(request):
            with self.assertNumQueries(1):
                for _ in range(50):
                    get_policy(self.KEY)
            return HttpResponse('ok')

        self._in_request(view)

    def test_saving_the_policy_mid_request_is_seen_immediately(self):
        self._policy(True)
        seen = []

        def view(request):
            seen.append(get_policy(self.KEY))
            self._policy(False)
            seen.append(get_policy(self.KEY))
            return HttpResponse('ok')

        self._in_request(view)
        self.assertEqual(seen, [True, False])

    def test_nothing_leaks_into_the_next_request(self):
        self._policy(True)
        self._in_request(lambda request: HttpResponse(str(get_policy(self.KEY))))
        SystemPolicy.objects.filter(pk=1).update(values={self.KEY: False})  # no signal fired
        seen = []
        self._in_request(lambda request: seen.append(get_policy(self.KEY)) or HttpResponse('ok'))
        self.assertEqual(seen, [False])
        self.assertIsNone(request_cache._store.get())

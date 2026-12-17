import hashlib
import json
from unittest import mock

from django.test import TestCase

from licensing import updater
from licensing.models import SystemLicense
from licensing.utils import generate_token

URL = updater.ALLOWED_PREFIX + '12345'


def info(**kw):
    d = {'v': '9.0.0', 'url': URL, 'sha256': 'a' * 64, 'size': 10, 'gh': 'x'}
    d.update(kw)
    return d


class UpdaterTests(TestCase):
    def setUp(self):
        SystemLicense.objects.create(store_id='STORE-UPD')
        updater._set(status='idle', done=0, total=0, version='', error='', path='')

    def code(self, value, store='STORE-UPD', action='INSTALL_UPDATE'):
        return generate_token(store, action, json.dumps(value) if isinstance(value, dict) else value)

    def apply(self, token):
        return self.client.post('/licensing/update/apply/', {'token': token})

    def test_versions(self):
        self.assertTrue(updater.is_newer('1.0.10', '1.0.9'))
        self.assertFalse(updater.is_newer('1.0.0', '1.0.0'))
        self.assertFalse(updater.is_newer('0.9', '1.0.0'))

    def test_rejects_other_hosts_and_old_versions(self):
        with mock.patch('sys.frozen', True, create=True):
            self.assertIn('غير مسموح', updater.check(info(url='https://evil.example/x.exe')))
            self.assertIn('غير مسموح', updater.check(info(url=updater.ALLOWED_PREFIX + '1/../../x')))
            self.assertIn('مثبّت بالفعل', updater.check(info(v=updater.current_version())))
            self.assertEqual(updater.check(info()), '')

    def test_code_for_another_copy_is_refused(self):
        r = self.apply(self.code(info(), store='STORE-OTHER'))
        self.assertIn('لنسخة أخرى', r.json()['message'])

    def test_boxes_do_not_mix(self):
        r = self.client.post('/licensing/activate/', {'token': self.code(info())})
        self.assertIn('تحديث البرنامج', r.json()['message'])
        r = self.apply(self.code('30', action='EXTEND_SUBSCRIPTION'))
        self.assertIn('ليس رمز تحديث', r.json()['message'])

    def test_good_code_starts_download_once_and_leaves_licence_alone(self):
        before = SystemLicense.objects.get(pk='STORE-UPD').subscription_expires_at
        tok = self.code(info())
        with mock.patch('sys.frozen', True, create=True), mock.patch.object(updater, 'start') as start:
            self.assertTrue(self.apply(tok).json()['success'])
            start.assert_called_once()
            self.assertIn('مستخدم بالفعل', self.apply(tok).json()['message'])
        self.assertEqual(SystemLicense.objects.get(pk='STORE-UPD').subscription_expires_at, before)

    def test_download_checks_fingerprint(self):
        body = b'installer-bytes'

        class Resp:
            headers = {'Content-Length': str(len(body))}
            def __init__(self): self.left = body
            def read(self, n):
                out, self.left = self.left[:n], self.left[n:]
                return out
            def __enter__(self): return self
            def __exit__(self, *a): pass

        with mock.patch('urllib.request.urlopen', return_value=Resp()):
            updater._download(info(sha256='b' * 64))
        self.assertEqual(updater.state()['status'], 'error')
        with mock.patch('urllib.request.urlopen', return_value=Resp()):
            updater._download(info(sha256=hashlib.sha256(body).hexdigest()))
        self.assertEqual(updater.state()['status'], 'ready')

    def test_page_and_status(self):
        r = self.client.get('/licensing/activate/')
        self.assertContains(r, 'تحديث البرنامج')
        self.assertContains(r, 'الإصدار الحالي')
        self.assertEqual(self.client.get('/licensing/update/status/').json()['status'], 'idle')
        self.assertEqual(self.client.get('/licensing/update/install/').status_code, 405)

"""Visitors' internet codes (workspace/wifi.py), against a small stand-in for the router."""
import re
from decimal import Decimal
from unittest import mock

from django.contrib.auth.models import User

from . import services, wifi
from .models import Session
from .tests import WorkspaceDbTestCase

GB = wifi.GB
SETTINGS = {'wifi.enabled': True, 'wifi.router_url': 'http://router', 'wifi.profile': 'digispace',
            'wifi.gb_per_person': Decimal('3'), 'wifi.code_hours': 12, 'wifi.devices_per_person': 2}


class FakeRouter:
    """Answers the few REST calls wifi.py makes, and counts the way RouterOS does."""

    def __init__(self):
        self.down, self.n = False, 0
        self.tables = {'user': [], 'active': [], 'cookie': []}
        self.uptime, self.hosts = '2h5m1s', []
        self.profiles = {n: {'name': n, 'shared-users': k, 'rate-limit': '3M/10M'} for n, k in
                         (('default', '1'), ('digispace', '2'), ('digispace-2', '4'), ('digispace-4', '8'))}

    def call(self, method, path, payload=None):
        if self.down:
            raise OSError('no route')
        if path.startswith('/ip/hotspot/user/profile'):
            if method == 'PUT':
                self.profiles[payload['name']] = payload
            name = path.partition('?name=')[2]
            return [p for p in self.profiles.values() if not name or p['name'] == name]
        if path == '/ip/dhcp-server/lease':
            return [{'mac-address': 'AA', 'host-name': 'iPhone'}]
        if path == '/system/identity':
            return {'name': 'Cafe'}
        if path == '/system/resource':
            return {'uptime': self.uptime}
        if path == '/ip/hotspot/host':
            return [{'mac-address': m, 'address': '10.77.2.9', 'authorized': 'false'} for m in self.hosts]
        if path == '/ip/hotspot/active/login':
            return self.connect(payload['user'], payload['mac-address'])
        table, rest = re.match(r'/ip/hotspot/(user|active|cookie)(.*)$', path).groups()
        rows = self.tables[table]
        if method == 'GET':
            key, _, value = rest.lstrip('?').partition('=')
            return [dict(r) for r in rows if not key or r.get(key) == value]
        if method == 'PUT':
            self.n += 1
            rows.append({'.id': '*%X' % self.n, 'bytes-in': '0', 'bytes-out': '0', **payload})
            return rows[-1]
        row = next(r for r in rows if r['.id'] == rest.lstrip('/'))
        if method == 'PATCH':
            row.update(payload)
        elif method == 'DELETE':
            rows.remove(row)
            if table == 'active':       # what it used is added to the code's own count
                for u in self.tables['user']:
                    if u['name'] == row['user']:
                        for k in ('bytes-in', 'bytes-out'):
                            u[k] = str(int(u[k]) + int(row[k]))

    def user(self, code):
        return next((u for u in self.tables['user'] if u['name'] == code), None)

    def connect(self, code, mac):
        self.n += 1
        self.tables['active'].append({'.id': '*%X' % self.n, 'user': code, 'mac-address': mac,
                                      'address': '10.77.1.' + str(self.n), 'bytes-in': '0', 'bytes-out': '0'})
        return []

    def download(self, mac, amount):
        row = next(r for r in self.tables['active'] if r['mac-address'] == mac)
        row['bytes-out'] = str(int(row['bytes-out']) + amount)

    def devices(self, code):
        return [r['mac-address'] for r in self.tables['active'] if r['user'] == code]

    def power_cut(self):                # what connected devices used since signing in is lost
        self.tables['active'].clear()


class VisitorInternetTests(WorkspaceDbTestCase):
    def setUp(self):
        super().setUp()
        self.router = FakeRouter()
        wifi._reading, wifi._saved_at, wifi._profiles = None, 0.0, (0.0, frozenset())
        wifi._uptime = 0
        wifi._samples.clear(), wifi._signed_out.clear(), wifi._known.clear()
        for p in (mock.patch.object(wifi, 'get_policy', side_effect=SETTINGS.get),
                  mock.patch.object(wifi, '_call', side_effect=self.router.call)):
            p.start()
            self.addCleanup(p.stop)

    def visit(self, people=1, name='Mona', devices=None):
        with self.captureOnCommitCallbacks(execute=True):
            s = services.check_in(branch=self.branch, space=self.open_space, user=self.user,
                                  guest_name=name, people=people, devices=devices)
        return s

    def do(self, fn, *args, **kw):
        with self.captureOnCommitCallbacks(execute=True):
            return fn(*args, **kw)

    def fresh(self, s):
        return Session.objects.get(pk=s.pk)

    def test_each_visitor_gets_a_different_code_with_its_own_limit(self):
        a, b = self.visit(), self.visit(name='Ali')
        self.assertRegex(a.wifi_user, r'^[2-9]{9}$')
        self.assertNotEqual(a.wifi_user, b.wifi_user)
        user = self.router.user(a.wifi_user)
        self.assertEqual((user['password'], user['limit-bytes-total'], user['profile']),
                         (a.wifi_user, str(3 * GB), 'digispace'))

    def test_a_group_shares_one_code_with_everyones_internet(self):
        s = self.visit(people=2)
        user = self.router.user(s.wifi_user)
        self.assertEqual((user['limit-bytes-total'], user['profile']), (str(6 * GB), 'digispace-2'))
        self.do(services.add_seat, s, self.user)       # no profile for 6 devices on this router: it is made
        user = self.router.user(s.wifi_user)
        self.assertEqual((user['limit-bytes-total'], user['profile']), (str(9 * GB), 'digispace-x6'))
        made = self.router.profiles['digispace-x6']
        self.assertEqual((made['shared-users'], made['rate-limit']), ('6', '3M/10M'))

    def test_code_for_one_device_is_locked_to_the_first_device(self):
        s = self.visit(devices=1)
        user = self.router.user(s.wifi_user)
        self.assertEqual((user['profile'], user['limit-uptime']), ('digispace-x1', '12h'))
        self.assertEqual(self.router.profiles['digispace-x1']['shared-users'], '1')
        self.router.connect(s.wifi_user, 'AA')
        wifi.refresh()
        self.assertEqual(self.router.user(s.wifi_user)['mac-address'], 'AA')

    def test_reception_allows_a_second_device_and_takes_it_back(self):
        s = self.visit(devices=1)
        self.router.connect(s.wifi_user, 'AA')
        wifi.refresh()
        self.do(wifi.set_devices, s, 2)
        user = self.router.user(s.wifi_user)
        self.assertEqual((user['profile'], user['mac-address']), ('digispace', wifi.ANY_DEVICE))
        self.router.connect(s.wifi_user, 'BB')
        wifi.refresh()
        self.assertEqual(self.router.devices(s.wifi_user), ['AA', 'BB'])
        self.do(wifi.set_devices, s, 1)
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])
        self.assertEqual(self.router.user(s.wifi_user)['mac-address'], 'AA')

    def test_visitor_still_gets_a_code_when_the_router_refuses_a_new_profile(self):
        real = self.router.call
        def refuse(method, path, payload=None):
            if method == 'PUT' and path.endswith('/profile'):
                raise ValueError('no')
            return real(method, path, payload)
        with mock.patch.object(wifi, '_call', side_effect=refuse):
            s = self.visit(devices=1)
        self.assertEqual(self.router.user(s.wifi_user)['profile'], 'digispace')

    def test_usage_is_saved_and_two_devices_are_cut_off_together_at_the_limit(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        self.router.connect(s.wifi_user, 'BB')
        self.router.download('AA', 2 * GB)
        live = wifi.refresh()['codes'][s.wifi_user]
        self.assertEqual((live['used'], live['full'], len(live['devices'])), (2 * GB, False, 2))
        self.assertEqual(live['devices'][0]['name'], 'iPhone')
        self.assertEqual(self.fresh(s).wifi_used, 2 * GB)
        self.router.download('BB', 1 * GB + 5)         # neither device passed 3 GB on its own
        self.assertTrue(wifi.refresh()['codes'][s.wifi_user]['full'])
        self.assertEqual(self.router.devices(s.wifi_user), [])
        self.assertTrue(wifi.last_seen(self.fresh(s))['full'])

    def test_more_internet_lets_the_same_devices_carry_on(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        self.router.download('AA', 3 * GB)
        wifi.refresh()
        self.assertEqual(self.router.devices(s.wifi_user), [])
        wifi.add_allowance(s, 1)
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])
        self.assertEqual(self.router.user(s.wifi_user)['limit-bytes-total'], str(4 * GB))
        self.assertEqual(self.fresh(s).wifi_used, 3 * GB)

    def test_device_the_router_cut_off_by_itself_is_let_back_in_too(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        wifi.refresh()
        self.router.download('AA', 3 * GB)              # the router reaches the limit first
        self.router.call('DELETE', '/ip/hotspot/active/' + self.router.tables['active'][0]['.id'])
        wifi.refresh()
        wifi.add_allowance(s, 1)
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])

    def test_power_cut_does_not_give_the_visitor_free_internet(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        self.router.download('AA', 2 * GB)
        wifi.refresh()
        self.router.power_cut()
        self.router.connect(s.wifi_user, 'AA')
        self.router.download('AA', GB // 2)
        wifi.refresh()
        self.assertEqual(self.fresh(s).wifi_used, 2 * GB)      # counted once more is seen than was lost
        self.assertEqual(int(self.router.user(s.wifi_user)['limit-bytes-total']), 3 * GB - (2 * GB - GB // 2))
        self.router.download('AA', GB)
        wifi.refresh()
        self.assertEqual(self.fresh(s).wifi_used, 3 * GB)
        self.assertEqual(self.router.devices(s.wifi_user), [])

    def test_after_a_power_cut_phones_are_signed_in_again_by_themselves(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        wifi.refresh()
        self.router.power_cut()
        self.router.down = True
        wifi.refresh()
        self.router.down, self.router.uptime = False, '40s'
        wifi.refresh()                                  # the router is back, the phone isn't yet
        self.assertEqual(self.router.devices(s.wifi_user), [])
        self.router.hosts = ['AA', 'STRANGER']
        wifi.refresh()
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])

    def test_router_wiped_during_the_day_gets_its_codes_back(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        self.router.download('AA', GB)
        wifi.refresh()
        self.router.tables['user'].clear()
        self.router.power_cut()
        wifi.refresh()
        self.assertEqual(self.router.user(s.wifi_user)['limit-bytes-total'], str(2 * GB))

    def test_router_off_never_stops_the_reception_and_catches_up_later(self):
        self.router.down = True
        s = self.visit()
        self.assertTrue(s.wifi_user)                   # the ticket still carries a code
        self.assertFalse(wifi.refresh()['ok'])
        self.assertIn('لا يرد', wifi.refresh()['error'])
        self.router.down = False
        wifi.refresh()
        self.assertIsNotNone(self.router.user(s.wifi_user))
        self.router.down = True
        self.do(services.checkout, s, self.user)
        self.assertIsNotNone(self.router.user(s.wifi_user))
        self.router.down = False
        wifi.refresh()
        self.assertIsNone(self.router.user(s.wifi_user))

    def test_code_stops_when_the_visit_ends_and_returns_if_it_is_reopened(self):
        s = self.visit()
        self.router.connect(s.wifi_user, 'AA')
        self.router.download('AA', GB)
        self.do(services.checkout, s, self.user)
        self.assertIsNone(self.router.user(s.wifi_user))
        self.assertEqual(self.router.devices(s.wifi_user), [])
        self.assertEqual(self.fresh(s).wifi_used, GB)
        self.do(services.reopen, self.fresh(s), self.user)
        self.assertEqual(self.router.user(s.wifi_user)['limit-bytes-total'], str(2 * GB))
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])

    def test_cancelled_visit_loses_its_code(self):
        s = self.visit()
        self.do(services.cancel, s, self.user, 'mistake')
        self.assertIsNone(self.router.user(s.wifi_user))

    def test_codes_made_by_hand_or_by_another_computer_are_left_alone(self):
        for name, comment in (('777', 'staff, no limit'), ('888', 'workspace visit #1 @ANOTHER-PC'), ('999', '')):
            self.router.call('PUT', '/ip/hotspot/user', {'name': name, 'comment': comment})
        wifi.refresh()
        self.assertEqual([u['name'] for u in self.router.tables['user']], ['777', '888', '999'])

    def test_no_limit_when_the_setting_is_zero(self):
        with mock.patch.dict(SETTINGS, {'wifi.gb_per_person': Decimal('0')}):
            s = self.visit()
            self.router.connect(s.wifi_user, 'AA')
            self.router.download('AA', 50 * GB)
            wifi.refresh()
        self.assertEqual(self.router.user(s.wifi_user)['limit-bytes-total'], '0')
        self.assertEqual(self.router.devices(s.wifi_user), ['AA'])

    def test_switched_off_means_no_calls(self):
        with mock.patch.dict(SETTINGS, {'wifi.enabled': False}), mock.patch.object(wifi, '_call') as call:
            s = self.visit()
            self.assertTrue(wifi.refresh()['off'])
            self.do(services.checkout, s, self.user)
        call.assert_not_called()
        self.assertEqual(s.wifi_user, '')


class InternetScreenTests(WorkspaceDbTestCase):
    def setUp(self):
        super().setUp()
        self.router = FakeRouter()
        wifi._reading, wifi._saved_at, wifi._uptime = None, 0.0, 0
        wifi._samples.clear(), wifi._signed_out.clear(), wifi._known.clear()
        for p in (mock.patch.object(wifi, 'get_policy', side_effect=SETTINGS.get),
                  mock.patch.object(wifi, '_call', side_effect=self.router.call),
                  mock.patch('workspace.views._branch', return_value=self.branch)):
            p.start()
            self.addCleanup(p.stop)
        with self.captureOnCommitCallbacks(execute=True):
            self.s = services.check_in(branch=self.branch, space=self.open_space, user=self.user, guest_name='Mona')
        self.router.connect(self.s.wifi_user, 'AA')
        self.router.download('AA', 1500 * 1000 ** 2)
        User.objects.filter(pk=self.user.pk).update(is_superuser=True)
        self.client.force_login(User.objects.get(pk=self.user.pk))

    def data(self):
        wifi._reading = None
        return self.client.get('/workspace/internet/data/').json()

    def test_screen_shows_who_uses_what(self):
        page = self.client.get('/workspace/internet/')
        self.assertContains(page, 'إنترنت الزوار')
        d = self.data()
        row = d['rows'][0]
        self.assertEqual((d['ok'], d['devices'], row['name'], row['code'], row['used'], row['full']),
                         (True, 1, 'Mona', self.s.wifi_user, 1500 * 1000 ** 2, False))
        self.assertEqual(d['today'], 1500 * 1000 ** 2)
        board = self.client.get('/workspace/api/board/').json()
        card = next(c for sp in board['spaces'] for c in sp['sessions'] if c['id'] == self.s.pk)
        self.assertEqual((card['wifi'], card['net']['used'], card['net']['devices']), (self.s.wifi_user, 1500 * 1000 ** 2, 1))

    def test_reception_changes_the_devices_from_the_screen(self):
        r = self.client.post('/workspace/session/%d/devices/' % self.s.pk, {'devices': 3}, content_type='application/json')
        self.assertEqual(r.json()['status'], 'ok')
        row = self.data()['rows'][0]
        self.assertEqual((row['allowed'], row['total'], self.router.user(self.s.wifi_user)['profile']), (3, 3, 'digispace-x3'))
        self.assertContains(self.client.get('/workspace/bookings/'), 'أجهزة الإنترنت لكل فرد')
        self.assertContains(self.client.get('/workspace/session/%d/ticket/' % self.s.pk), 'الكود يعمل على 3 أجهزة')

    def test_screen_opens_and_says_why_when_the_router_is_off(self):
        self.data()
        self.router.down = True
        d = self.data()
        self.assertFalse(d['ok'])
        self.assertIn('لا يرد', d['error'])
        self.assertEqual(d['rows'][0]['used'], 1500 * 1000 ** 2)      # the last known figure stays
        self.assertEqual(self.client.get('/workspace/internet/').status_code, 200)

    def test_manager_adds_internet_and_it_is_noted(self):
        post = lambda gb: self.client.post('/workspace/session/%d/more-internet/' % self.s.pk, {'gb': gb}, content_type='application/json')
        self.assertEqual(post(1).json()['status'], 'ok')
        self.assertEqual(self.data()['rows'][0]['limit'], 4 * GB)
        self.assertTrue(self.s.events.filter(detail__contains='زيادة باقة الإنترنت').exists())
        for bad in (0, -5, 999, 'x'):
            self.assertEqual(post(bad).status_code, 400, bad)

    def test_staff_without_the_right_cannot_add_internet(self):
        User.objects.filter(pk=self.user.pk).update(is_superuser=False)
        r = self.client.post('/workspace/session/%d/more-internet/' % self.s.pk, {'gb': 1}, content_type='application/json')
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(Session.objects.get(pk=self.s.pk).wifi_limit, 3 * GB)

    def test_ticket_can_be_printed_again(self):
        r = self.client.post('/workspace/session/%d/reprint-ticket/' % self.s.pk, {}, content_type='application/json').json()
        self.assertIn('/ticket/', r['ticket_url'])
        with mock.patch('workspace.ticket_print.printer_ready', return_value=True), \
                mock.patch('workspace.ticket_print.print_entry_ticket_async') as printed:
            r = self.client.post('/workspace/session/%d/reprint-ticket/' % self.s.pk, {}, content_type='application/json').json()
        self.assertIsNone(r['ticket_url'])
        printed.assert_called_once()


class PaperTests(WorkspaceDbTestCase):
    def test_the_80_mm_roll_is_picked_from_the_drivers_papers(self):
        from restaurant.direct_print import _widest_roll
        papers = [(1, 2100, 2970), (101, 580, 2100), (102, 800, 2970), (103, 800, 32760), (104, 1000, 1500)]
        self.assertEqual(_widest_roll(papers), (103, 800, 32760))
        self.assertIsNone(_widest_roll(papers[:2]))

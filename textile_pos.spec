# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the POS desktop build (onedir).

Build with:  pyinstaller textile_pos.spec --noconfirm
Output:      dist/POS/POS.exe  (ship the whole dist/POS folder)
"""
import os
from PyInstaller.utils.hooks import collect_submodules, collect_data_files, collect_all

# Python 3.10.0 has a stdlib `dis` bug (fixed in 3.10.1) that raises IndexError while
# disassembling some modules (e.g. bottle, pulled in by pywebview), crashing PyInstaller's
# import scan. Guard `_get_const_info` so a broken const yields a placeholder instead of
# crashing the whole build. Self-contained — affects only this build run.
import dis as _dis
_orig_const_info = _dis._get_const_info
def _safe_get_const_info(*args, **kwargs):
    try:
        return _orig_const_info(*args, **kwargs)
    except IndexError:
        return ('<unknown>', '<unknown>')
_dis._get_const_info = _safe_get_const_info

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'textile_pos.production_settings')

LOCAL_APPS = [
    'textile_pos', 'products', 'crm', 'accounts', 'sales', 'settings',
    'search_system', 'dashboard', 'financial',
    'notifications', 'licensing', 'widget_tweaks',
    # Added after this spec was first written — the cafe/restaurant module (waiter,
    # kitchen KDS, cashier queue, tables) and fingerprint-device attendance sync. Missing
    # these means PyInstaller's static import scan never sees their view/model/signal
    # modules, so the compiled EXE would ImportError or silently 500 on nearly every
    # restaurant page the moment it's opened.
    'restaurant', 'workspace', 'attendance_devices', 'assistant',
]

hiddenimports = []
for app in LOCAL_APPS:
    hiddenimports += collect_submodules(app)
# Dynamically-imported infrastructure PyInstaller can't see by following imports.
hiddenimports += [
    'django.contrib.admin', 'django.contrib.auth', 'django.contrib.contenttypes',
    'django.contrib.sessions', 'django.contrib.messages', 'django.contrib.staticfiles',
    'django.contrib.humanize', 'django.db.backends.sqlite3',
    # Postgres is a documented supported path for multi-cashier customer setups
    # (docs/BUILD_EXE.md -> POSTGRES_CUTOVER.md) via DJANGO_DB_ENGINE=postgres — without
    # bundling the driver, any install that sets that env var crashes immediately with
    # "Error loading psycopg2 or psycopg module" instead of connecting.
    'django.db.backends.postgresql', 'psycopg2',
    'whitenoise', 'whitenoise.middleware', 'whitenoise.storage',
    'waitress', 'openpyxl', 'PIL', 'PIL.Image',
    # Direct kitchen-ticket printing (restaurant/direct_print.py): PIL draws the ticket,
    # win32ui/win32print push it through the printer driver, and reshaper+bidi are what
    # make Arabic render as joined right-to-left text instead of reversed loose letters.
    'PIL.ImageWin', 'PIL.ImageDraw', 'PIL.ImageFont',
    # The receipt QR is drawn locally (settings/templatetags/qr_tags.py) instead of being
    # fetched from api.qrserver.com, which printed a broken image on every offline till.
    # Named explicitly because that import sits inside a function, in a templatetags module
    # Django loads by name — and if it went missing the QR would quietly stop printing
    # rather than fail loudly.
    'qrcode', 'qrcode.image.pil', 'qrcode.constants',
    'win32ui', 'win32con', 'win32gui', 'arabic_reshaper', 'bidi', 'bidi.algorithm',
    # ZKTeco fingerprint-device sync (attendance_devices/adapters/zkteco_tcp.py) imports
    # `zk` lazily inside connect() (so a server with no device configured never needs it
    # installed) — that import sits inside a try/except ImportError, so PyInstaller's
    # static scan silently never follows it and the EXE shipped with no zk/pyzk files at
    # all. Every sync then failed at import time with "مكتبة pyzk غير مثبتة على
    # السيرفر", even with the correct device IP and a healthy network path — the
    # adapter's own network-reachability check further down never even ran.
    'zk', 'zk.base', 'zk.user', 'zk.finger', 'zk.attendance', 'zk.const', 'zk.exception',
    # ASGI + websockets (realtime KDS/waiter/cashier screens) — see the collect_all loop
    # below for the rest of the twisted stack these pull in dynamically.
    'daphne', 'daphne.server', 'daphne.endpoints', 'channels', 'channels.layers',
    'channels.auth', 'channels.routing', 'channels.generic.websocket',
    'textile_pos.asgi', 'restaurant.routing', 'restaurant.consumers',
    'twisted.internet.reactor', 'twisted.internet.asyncioreactor',
    # asymmetric token verification
    'ecdsa',
    # pywebview (native window) + WebView2/.NET backend
    'webview', 'webview.platforms.edgechromium', 'webview.platforms.winforms',
    'clr', 'proxy_tools', 'bottle',
]

# Non-Python files Django reads at runtime.
datas = [
    ('templates', 'templates'),
    ('staticfiles', 'staticfiles'),
]
datas += collect_data_files('django.contrib.admin')      # admin templates/static
datas += collect_data_files('widget_tweaks')

# pywebview + pythonnet ship native DLLs (WebBrowserInterop, Python.Runtime) — bundle them all.
# psycopg2-binary similarly ships its own libpq/openssl DLLs (psycopg2_binary.libs) that a
# plain hiddenimport doesn't pull in — collect_all grabs those too, not just the .py files.
#
# daphne/twisted/autobahn/channels are the ASGI + websocket stack the app now serves with
# (see pos_launcher._serve_forever). twisted in particular loads big chunks of itself
# dynamically (its plugin system + reactor selection), so PyInstaller's static import scan
# alone misses them — collect_all is what makes websockets work at all in the frozen build.
binaries = []
for _pkg in ('webview', 'pythonnet', 'clr_loader', 'psycopg2',
             'daphne', 'twisted', 'autobahn', 'channels', 'txaio',
             'constantly', 'incremental', 'hyperlink', 'zope.interface',
             # arabic_reshaper reads a bundled default-config.ini at runtime — a plain
             # hiddenimport copies the .py files but NOT that data file, so it imports
             # and then fails the moment it's used. collect_all takes the data too.
             'arabic_reshaper', 'bidi'):
    try:
        _d, _b, _h = collect_all(_pkg)
        datas += _d
        binaries += _b
        hiddenimports += _h
    except Exception:
        pass

a = Analysis(
    ['pos_launcher.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=['weasyprint', 'tkinter', 'matplotlib', 'pytest'],
    noarchive=False,
)

# Never ship a database, a backup of one, or a secret. Something in the analysis picks up
# loose files from the project folder (old db.sqlite3 and its .bak copies went into
# _internal/ once) — the customer's data lives in data/ beside the exe, created on first run.
import fnmatch as _fn
_NEVER_SHIP = ('db.sqlite3*', '*.sqlite3', '*.sqlite3-*', '*.bak*', '*.dump', '*.pem',
               '.env', 'data_backup*.json', 'installer_log.txt', '*.pdf')
def _shippable(dest):
    name = os.path.basename(dest.replace('\\', '/'))
    if name == 'cacert.pem':          # certifi's public CA list — needed for HTTPS
        return True
    return not any(_fn.fnmatch(name, pat) for pat in _NEVER_SHIP)
a.datas = [d for d in a.datas if _shippable(d[0])]

pyz = PYZ(a.pure)

exe = EXE(
    pyz, a.scripts, [],
    exclude_binaries=True,
    name='DigiSpace',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    icon='app_icon.ico',
)

coll = COLLECT(
    exe, a.binaries, a.datas,
    strip=False, upx=False, name='DigiSpace',
)

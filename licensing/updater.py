"""Install a new version from an update code (INSTALL_UPDATE).

The code is signed with the developer's private key, so its contents can be trusted. It says:
  v      the new version ("1.0.3")
  url    the GitHub API address of the installer file (private releases repo only)
  sha256 the installer's fingerprint: the download is thrown away if it doesn't match
  size   the installer's size in bytes (for the progress bar)
  gh     a read-only GitHub key for the releases repos

The download runs in a background thread; the page polls `state()`. `install()` starts the
installer quietly (/UPDATE=1 keeps the database settings as they are) and closes this program
so its files can be replaced; the installer opens the program again when it finishes.
"""
import hashlib
import os
import sys
import tempfile
import threading
import urllib.request

# Only installers from this repo are ever downloaded, whatever a code says.
ALLOWED_PREFIX = 'https://api.github.com/repos/rawanamrrr/digispace-releases/releases/assets/'
INSTALLER_ARGS = '/SILENT /SUPPRESSMSGBOXES /NORESTART /CLOSEAPPLICATIONS /UPDATE=1'
FILE_NAME = 'DigiSpace-Setup-%s.exe'

_lock = threading.Lock()
_state = {'status': 'idle', 'done': 0, 'total': 0, 'version': '', 'error': '', 'path': ''}


def current_version():
    from textile_pos.version import APP_VERSION
    return APP_VERSION


def _parts(v):
    try:
        return tuple(int(x) for x in str(v).strip().split('.'))
    except ValueError:
        return None


def is_newer(new, old):
    a, b = _parts(new), _parts(old)
    return a is not None and b is not None and a > b


def state():
    with _lock:
        return dict(_state, path='')


def _set(**kw):
    with _lock:
        _state.update(kw)


def check(info):
    """Return an error message if this update can't be used, else ''."""
    if not isinstance(info, dict):
        return 'رمز التحديث غير صالح.'
    v, url, sha = info.get('v'), info.get('url', ''), info.get('sha256', '')
    if not _parts(v):
        return 'رمز التحديث غير صالح.'
    if not url.startswith(ALLOWED_PREFIX) or not url[len(ALLOWED_PREFIX):].isdigit():
        return 'رابط التحديث غير مسموح به.'
    if len(sha) != 64:
        return 'رمز التحديث غير صالح.'
    if not is_newer(v, current_version()):
        return 'هذا الإصدار (%s) مثبّت بالفعل أو أقدم من الإصدار الحالي (%s).' % (v, current_version())
    if not getattr(sys, 'frozen', False):
        return 'التحديث يعمل فقط في نسخة البرنامج المثبّتة.'
    with _lock:
        if _state['status'] == 'downloading':
            return 'يوجد تحديث قيد التنزيل بالفعل.'
    return ''


def start(info):
    _set(status='downloading', done=0, total=int(info.get('size') or 0), version=info['v'], error='', path='')
    threading.Thread(target=_download, args=(info,), daemon=True).start()


def _download(info):
    try:
        folder = os.path.join(tempfile.gettempdir(), 'DigiSpaceUpdate')
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, FILE_NAME % info['v'])
        req = urllib.request.Request(info['url'], headers={
            'Accept': 'application/octet-stream',
            'Authorization': 'Bearer ' + info.get('gh', ''),
            'X-GitHub-Api-Version': '2022-11-28',
            'User-Agent': 'DigiSpace-Updater',
        })
        h = hashlib.sha256()
        with urllib.request.urlopen(req, timeout=60) as r, open(path, 'wb') as out:
            total = int(r.headers.get('Content-Length') or 0)
            if total:
                _set(total=total)
            done = 0
            while True:
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                _set(done=done)
        if h.hexdigest().lower() != info['sha256'].lower():
            os.remove(path)
            _set(status='error', error='الملف الذي تم تنزيله لا يطابق التحديث. لم يتم تثبيت شيء.')
            return
        _set(status='ready', path=path)
    except Exception as e:
        msg = str(e)
        if '401' in msg or '403' in msg or '404' in msg:
            msg = 'تعذّر الوصول إلى ملف التحديث (قد يكون مفتاح التنزيل منتهياً). اطلب رمز تحديث جديد.'
        else:
            msg = 'تعذّر تنزيل التحديث. تأكد من الاتصال بالإنترنت ثم أدخل الرمز مرة أخرى. (%s)' % msg
        _set(status='error', error=msg)


def install():
    """Start the downloaded installer, then close this program. Returns an error or ''."""
    with _lock:
        path, status = _state['path'], _state['status']
    if status != 'ready' or not path or not os.path.exists(path):
        return 'التحديث غير جاهز بعد.'
    import ctypes
    # ShellExecute (not subprocess) so Windows shows its "allow changes?" prompt. It returns
    # only after that prompt: <= 32 means it didn't start (e.g. the user pressed No).
    rc = ctypes.windll.shell32.ShellExecuteW(None, 'open', path, INSTALLER_ARGS, None, 1)
    if rc <= 32:
        return 'لم يبدأ التثبيت. اضغط «تثبيت الآن» مرة أخرى ووافق على رسالة Windows.'
    _set(status='installing')
    threading.Timer(1.5, os._exit, args=(0,)).start()
    return ''

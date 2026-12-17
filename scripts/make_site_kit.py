"""Builds the folder that goes on the flash drive for a workspace's network: site-kit/

    python scripts/make_site_kit.py                  first time: makes new random passwords
    python scripts/make_site_kit.py                  again: same passwords, fresh files
    python scripts/make_site_kit.py --new-passwords  throws the old passwords away

What comes out (site-kit/ is never committed, it holds the passwords of a real place):
    digispace-router.rsc   the whole router setup, ready to run on an empty MikroTik hEX
    EVERY-STEP.html, .pdf  every step of the visit, with the real passwords in place
    PASSWORDS.html, .pdf   one page to print for the owner
    COMMANDS.txt           every command, for copying
    passwords.json         the passwords, kept so that a second run writes the same ones
Add to it by hand: DigiSpace-Setup.exe, WinBox, the RouterOS .npk named in the guide, and
ACTIVATION-CODE.txt with the code that opens the system.
"""
import argparse
import base64
import html
import json
import os
import pathlib
import re
import secrets
import shutil
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
ROUTER = ROOT / 'router'
KIT = ROOT / 'site-kit'

# No 0/O, 1/l/I: these are read off paper and typed by hand.
LOWER, UPPER, DIGITS = 'abcdefghjkmnpqrstuvwxyz', 'ABCDEFGHJKMNPQRSTUVWXYZ', '23456789'


def password(groups=4, size=4):
    """Groups of mixed characters, like Kx7m-Qp4t-Wz9n-Rb3c: strong, and easy to copy."""
    def group():
        chars = [secrets.choice(LOWER), secrets.choice(UPPER), secrets.choice(DIGITS)]
        chars += [secrets.choice(LOWER + UPPER + DIGITS) for _ in range(size - len(chars))]
        secrets.SystemRandom().shuffle(chars)
        return ''.join(chars)
    return '-'.join(group() for _ in range(groups))


def wifi_password():
    """What a visitor types on a laptop: small letters and digits only."""
    return '-'.join(''.join(secrets.choice(LOWER + DIGITS) for _ in range(5)) for _ in range(2))


def make_passwords():
    return {
        'place': 'DigiSpace', 'wifi_name': 'DigiSpace', 'wifi_password': wifi_password(),
        'router_admin_user': 'digiadmin', 'router_admin_password': password(),
        'system_user': 'digispace', 'system_password': password(5),
        'tenda_password': password(3), 'we_internet_password': password(3),
        'we_second_password': password(3),
        'staff_code': ''.join(secrets.choice(DIGITS) for _ in range(9)),
    }


def ros_string(text):
    """Text as it has to be written between quotes in a RouterOS script. Arabic goes in as
    hex bytes, so the file itself is plain ASCII and survives any editor or USB stick."""
    out = []
    for byte in text.replace('\r', '').encode('utf-8'):
        char = chr(byte)
        if char in '\\"$':
            out.append('\\' + char)
        elif char == '\n':
            out.append('\\n')
        elif 32 <= byte < 127:
            out.append(char)
        else:
            out.append(f'\\{byte:02X}')
    return ''.join(out)


def fill(name, values, escape):
    """A template from router/ with the @@WORDS@@ replaced."""
    text = (ROUTER / name).read_text(encoding='utf-8')
    for word, key in (('PLACE', 'place'), ('WIFI_NAME', 'wifi_name'), ('WIFI_PASSWORD', 'wifi_password'),
                      ('ADMIN_USER', 'router_admin_user'), ('ADMIN_PASSWORD', 'router_admin_password'),
                      ('SYSTEM_USER', 'system_user'), ('SYSTEM_PASSWORD', 'system_password'),
                      ('TENDA_PASSWORD', 'tenda_password'), ('WE_INTERNET_PASSWORD', 'we_internet_password'),
                      ('WE_SECOND_PASSWORD', 'we_second_password'), ('STAFF_CODE', 'staff_code')):
        text = text.replace(f'@@{word}@@', escape(values[key]))
    picture = lambda m: 'data:image/jpeg;base64,' + base64.b64encode((ROUTER / 'guide-images' / f'{m[1]}.jpg').read_bytes()).decode()
    return re.sub(r'@@IMG:(\w+)@@', picture, text)


def print_pdf(page):
    """The same page as a PDF, for a phone. Uses Edge, which every Windows has."""
    edge = next((p for p in (pathlib.Path(os.environ.get(v, ''), 'Microsoft/Edge/Application/msedge.exe')
                             for v in ('ProgramFiles(x86)', 'ProgramFiles')) if p.is_file()), None)
    pdf = page.with_suffix('.pdf')
    if edge is None:
        return print(f'no Edge here: open {page.name} and print it as {pdf.name}')
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as work:
        made = pathlib.Path(work, pdf.name)
        subprocess.run([edge, '--headless=new', '--disable-gpu', f'--user-data-dir={work}/edge', '--no-pdf-header-footer',
                        f'--print-to-pdf={made}', page.as_uri()], capture_output=True, timeout=90)
        for _ in range(60):
            if made.is_file() and made.stat().st_size:
                break
            time.sleep(0.5)
        else:
            raise SystemExit(f'{pdf.name} was not made')
        try:
            shutil.copyfile(made, pdf)
        except PermissionError:
            print(f'{pdf.name} is open in another program, so it is still the old one: close it and run this again')


def router_script(values):
    text = fill('digispace-router.template.rsc', values, ros_string)

    def part(name):
        return (ROUTER / name).read_text(encoding='utf-8')

    # The pages travel as base64, so quotes, $ and Arabic need no escaping inside the script.
    pages = '\n'.join(
        f'    /file/add name="$web/{p.name}" contents=[:convert "{base64.b64encode(p.read_bytes().replace(bytes([13]), b"")).decode()}" from=base64 to=raw]'
        for p in sorted((ROUTER / 'login-page').iterdir()))
    text = text.replace('@@PAGES@@', ros_string(part('pages.rsc').replace('@@LOGIN_PAGES@@', pages)))
    text = text.replace('@@LEASE@@', ros_string(part('lease.rsc')))
    text = text.replace('@@CHECK@@', ros_string(part('check.rsc')))
    text = text.replace('@@SERVER@@', ros_string(part('server.rsc')))
    left = re.findall(r'@@[^@\s]+@@', text.split('\n{\n', 1)[-1])
    if left:
        raise SystemExit(f'template words with no value: {left}')
    head, body = text.split('\n{\n', 1)
    head = ('# DigiSpace router setup - made by scripts/make_site_kit.py. PRIVATE: holds passwords.\n'
            '# Runs on an EMPTY router; the guide shows the one command that starts it.')
    return head + '\n{\n' + body


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--new-passwords', action='store_true')
    parser.add_argument('--out', default=str(KIT))
    parser.add_argument('--place', help='name shown on the login page')
    parser.add_argument('--wifi-name', help='name of the Wi-Fi network')
    args = parser.parse_args()
    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    store = out / 'passwords.json'
    values = make_passwords()
    if store.exists() and not args.new_passwords:
        values.update(json.loads(store.read_text(encoding='utf-8')))
    if args.place:
        values['place'] = args.place
    if args.wifi_name:
        values['wifi_name'] = args.wifi_name
    store.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding='utf-8')

    (out / 'digispace-router.rsc').write_text(router_script(values), encoding='ascii', newline='\n')
    for template, name, escape in (('guide.template.html', 'EVERY-STEP.html', html.escape),
                                   ('passwords.template.html', 'PASSWORDS.html', html.escape),
                                   ('commands.template.txt', 'COMMANDS.txt', str)):
        text = fill(template, values, escape)
        if '@@' in text:
            raise SystemExit(f'{template}: a word with no value is left')
        (out / name).write_text(text, encoding='utf-8')
        if name.endswith('.html'):
            print_pdf(out / name)
    print(f'ready: {out}')


if __name__ == '__main__':
    main()

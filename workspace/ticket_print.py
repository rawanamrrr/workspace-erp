"""Entry ticket printed straight to the shop's receipt printer.

The desktop app shows pages inside WebView2, which ignores window.print(), so the old
route (print the ticket page from a hidden frame) put nothing on paper there. Like the
cashier receipt, the ticket is drawn as a bitmap here and sent to the printer set in
the settings («الطابعة الأساسية»). A browser on another device still gets the page.
"""
import logging
import threading

from django.utils import timezone

logger = logging.getLogger(__name__)


def shift_number(session):
    """The visit's number within its shift: 1, 2, 3… starting again with every new shift.
    (The shift open when the visit started; the whole day if there was none.)"""
    from financial.models import DailyShift
    from .models import Session
    shift = (DailyShift.objects.filter(start_time__lte=session.started_at)
             .exclude(is_closed=True, end_time__lt=session.started_at)
             .order_by('-start_time').first())
    since = shift.start_time if shift else timezone.localtime(session.started_at).replace(
        hour=0, minute=0, second=0, microsecond=0)
    return Session.objects.filter(branch_id=session.branch_id, started_at__gte=since,
                                  started_at__lte=session.started_at, pk__lte=session.pk).count()


def phone_of(session):
    """The visitor's phone: the customer's, or the one typed on the booking."""
    if session.customer_id and (session.customer.phone or '').strip():
        return session.customer.phone.strip()
    booking = getattr(session, 'booking', None) if session.booking_id else None
    return (getattr(booking, 'contact_phone', '') or '').strip()


def wifi_qr_text(session=None):
    """«Join this network» for a phone camera (the standard WIFI: format), or ''."""
    from settings.policies import get_policy
    ssid = (get_policy('wifi.ssid') or '').strip()
    if not ssid:
        return ''
    esc = lambda v: ''.join('\\' + c if c in '\;,:"' else c for c in v)
    pw = (get_policy('wifi.network_password') or '').strip()
    return 'WIFI:T:%s;S:%s;%s;' % ('WPA' if pw else 'nopass', esc(ssid), ('P:%s;' % esc(pw)) if pw else '')


def _qr_image(text, size):
    import qrcode
    q = qrcode.QRCode(border=1, error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=10)
    q.add_data(text)
    q.make(fit=True)
    return q.make_image(fill_color='black', back_color='white').convert('L').resize((size, size))


def render_entry_ticket_image(session, sys_settings=None):
    from PIL import Image, ImageDraw
    from restaurant.direct_print import TICKET_MARGIN_PX as M, TICKET_WIDTH_PX as W, _fit_font, _load_font, _shape
    from restaurant.receipt_print import _decode_logo

    img = Image.new('L', (W, 2600), 255)
    d = ImageDraw.Draw(img)
    y = 14

    def centered(text, font, gap=10, fill=0, latin=False):
        nonlocal y
        s = str(text) if latin else _shape(text)
        d.text(((W - d.textlength(s, font=font)) / 2, y), s, font=font, fill=fill)
        y += font.size + gap

    def dashed(gap=10):
        nonlocal y
        y += 4
        for x in range(M, W - M, 18):
            d.line((x, y, min(x + 10, W - M), y), fill=0, width=3)
        y += gap

    shop = (getattr(sys_settings, 'shop_name', '') or '').strip()
    logo = _decode_logo(sys_settings) if sys_settings else None
    if logo is not None:
        r = min(170 / logo.width, 80 / logo.height, 1)
        lg = logo.resize((max(1, int(logo.width * r)), max(1, int(logo.height * r))))
        bg = Image.new('L', lg.size, 255)
        bg.paste(lg.convert('L'), mask=lg.split()[3] if lg.mode == 'RGBA' else None)
        img.paste(bg, (int((W - bg.width) / 2), y))
        y += bg.height + 4
    if shop:
        centered(shop, _fit_font(d, _shape(shop), 28), gap=2)
    centered('تذكرة دخول', _load_font(22), gap=8)

    # the visit number, white on a black band
    num = str(session.number)
    f_num = _load_font(64)
    band_h = f_num.size + 44
    d.rounded_rectangle((M, y, W - M, y + band_h), radius=22, fill=0)
    lab = _shape('رقم الزيارة')
    f_lab = _load_font(22)
    d.text(((W - d.textlength(lab, font=f_lab)) / 2, y + 5), lab, font=f_lab, fill=255)
    d.text(((W - d.textlength(num, font=f_num)) / 2, y + 26), num, font=f_num, fill=255)
    y += band_h + 10

    centered(session.display_name, _fit_font(d, _shape(session.display_name), 32), gap=8)

    # details: label on the right, value on the left
    f_l, f_v = _load_font(23), _load_font(25)
    started = timezone.localtime(session.started_at)
    rows = [('المكان', _shape(session.space.name), False)]
    if session.party_size > 1:
        rows.append(('عدد الأفراد', str(session.party_size), True))
    rows.append(('التاريخ', started.strftime('%Y/%m/%d'), True))
    rows.append(('وقت الدخول', started.strftime('%I:%M ') + ('م' if started.hour >= 12 else 'ص'), False))
    phone = phone_of(session)
    if phone:
        rows.append(('الهاتف', phone, True))
    for label, value, latin in rows:
        lb = _shape(label)
        val = value if latin else _shape(value) if label == 'وقت الدخول' else value
        d.text((W - M - d.textlength(lb, font=f_l), y + 2), lb, font=f_l, fill=0)
        d.text((M, y), val, font=f_v, fill=0)
        y += f_v.size + 7

    qr = wifi_qr_text(session)
    if session.wifi_user or qr:
        dashed()
        centered('الواي فاي', _load_font(25), gap=6)
        if qr:
            q = _qr_image(qr, 190)
            img.paste(q, (int((W - q.width) / 2), y))
            y += q.height + 4
            centered('صوّر الرمز بكاميرا الموبايل للاتصال بالشبكة', _fit_font(d, _shape('صوّر الرمز بكاميرا الموبايل للاتصال بالشبكة'), 20), gap=8)
        if session.wifi_user:
            f_code = _load_font(34)
            for label, value in (('اسم المستخدم', session.wifi_user), ('كلمة المرور', session.wifi_password)):
                box_h = f_code.size + 14
                d.rounded_rectangle((M, y, W - M, y + box_h), radius=14, outline=0, width=3)
                lb = _shape(label)
                d.text((W - M - 16 - d.textlength(lb, font=f_l), y + (box_h - f_l.size) / 2 - 2), lb, font=f_l, fill=0)
                d.text((M + 14, y + 5), str(value), font=f_code, fill=0)
                y += box_h + 7

    dashed()
    centered('نتمنى لك وقتاً ممتعاً', _load_font(23), gap=4)
    y += 20
    return img.crop((0, 0, W, min(y, img.height))).convert('1')


def printer_ready():
    from restaurant.receipt_print import receipt_printer_ready
    try:
        return receipt_printer_ready()
    except Exception:
        return False


def print_entry_ticket_async(session):
    """Fire-and-forget: a busy printer must not hold up «بدء الآن»."""
    from settings.models import SystemSetting
    from restaurant.direct_print import print_image

    def _run():
        try:
            settings_obj = SystemSetting.objects.first()
            printer = (getattr(settings_obj, 'printer_name', '') or '').strip()
            print_image(printer, render_entry_ticket_image(session, settings_obj), doc_name='Entry Ticket #%s' % session.pk)
        except Exception:
            logger.warning('entry ticket print failed', exc_info=True)

    threading.Thread(target=_run, daemon=True).start()

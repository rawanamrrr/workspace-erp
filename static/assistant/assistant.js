/* The offline help assistant: a chat panel, and the on-screen guide that darkens everything
   except the one thing to press next. It never presses anything itself.

   Everything it knows comes from the server, already filtered by the user's permissions
   (assistant/catalog.py). The notation of a step's target is described in assistant/lesson.py. */
(function () {
    'use strict';
    const root = document.getElementById('asst-root');
    if (!root) return;
    const cfg = root.dataset;
    const $ = (id) => document.getElementById(id);

    // ── what must survive moving between pages ────────────────────────────
    const KEY = 'asst';
    let st = { user: cfg.user, open: false, log: [], tour: null, ended: '' };
    try {
        const saved = JSON.parse(sessionStorage.getItem(KEY) || 'null');
        if (saved && saved.user === cfg.user) st = Object.assign(st, saved);
    } catch (e) { /* unreadable: start clean */ }
    function save() {
        try { sessionStorage.setItem(KEY, JSON.stringify(st)); } catch (e) { /* storage full */ }
    }

    function el(tag, cls, text) {
        const n = document.createElement(tag);
        if (cls) n.className = cls;
        if (text !== undefined) n.textContent = text;
        return n;
    }
    function button(cls, text, fn) {
        const b = el('button', cls, text);
        b.type = 'button';
        b.addEventListener('click', fn);
        return b;
    }
    async function post(url, body) {
        const r = await fetch(url, {
            method: 'POST', credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-CSRFToken': cfg.csrf },
            body: JSON.stringify(Object.assign({ page: cfg.page }, body)),
        });
        if (r.redirected) throw new Error('signed out');
        return r.json();
    }

    // ── ديڤو: his face follows what is going on (when to use which: his character sheet) ──
    const SAYS = {
        greeting: 'أهلاً بك!', happy: 'أنا هنا لمساعدتك', thinking: 'أبحث عن الإجابة...', unsure: 'أيها تقصد؟',
        explaining: 'إليك الشرح', confident: 'وجدت الإجابة', working: 'هذه الصفحة تفيدك', wink: 'في خدمتك دائماً',
        sad: 'لم أجدها هذه المرة', surprised: 'هذا يحتاج إلى المدير', sleepy: 'أستريح قليلاً...', error: 'تعذر الاتصال',
    };
    const divo = $('asst-divo'), said = $('asst-mood');
    let nap = null, turning = null;
    const pic = (mood) => cfg.divo + mood + '.webp';
    const tile = (mood) => { const i = el('img', 'asst-tile'); i.src = pic(mood); i.alt = ''; return i; };
    function feel(mood) {
        if (!SAYS[mood]) mood = 'happy';
        clearTimeout(nap);
        if (mood !== 'sleepy') nap = setTimeout(() => { if (st.open) feel('sleepy'); }, 180000);
        if (st.mood === mood && said.textContent === SAYS[mood] && divo.src.endsWith('/' + mood + '.webp')) return;
        st.mood = mood; save();
        said.textContent = SAYS[mood];
        divo.classList.add('asst-turn');
        clearTimeout(turning);
        turning = setTimeout(() => {
            divo.onload = divo.onerror = () => divo.classList.remove('asst-turn');
            divo.src = pic(mood);
        }, 160);
    }
    let dressed = false;
    function dress() {                                          // fetched once, so a change of face never blinks
        if (dressed) return;
        dressed = true;
        Object.keys(SAYS).forEach((m) => { new Image().src = pic(m); });
    }
    function moodOf(d) {
        if (d.mood) return d.mood;
        if (!d.entry) return 'happy';
        return d.entry.steps.length ? 'explaining' : d.entry.kind === 'page' ? 'working' : 'confident';
    }

    // ── chat ──────────────────────────────────────────────────────────────
    const panel = $('asst-panel'), list = $('asst-log'), input = $('asst-input');
    let asked = '';

    // Pages such as the cashier listen for Enter/Delete/F-keys on the whole document.
    ['keydown', 'keyup', 'keypress', 'click', 'mousedown', 'input', 'change'].forEach((t) =>
        root.addEventListener(t, (e) => {
            if (t === 'keydown' && e.key === 'Escape' && st.open) toggle(false);
            e.stopPropagation();
        }));

    function toggle(on) {
        st.open = on;
        panel.classList.toggle('asst-on', on);
        panel.setAttribute('aria-hidden', on ? 'false' : 'true');
        save();
        if (on) {
            dress();
            feel(st.mood && st.mood !== 'sleepy' ? st.mood : st.log.length ? 'happy' : 'greeting');
            if (!list.childElementCount) start();
            list.scrollTop = list.scrollHeight;
            if (window.innerWidth > 700) input.focus();
        }
    }

    function remember(msg) {
        st.log.push(msg);
        st.log = st.log.slice(-30);
        save();
        draw(msg);
        list.scrollTop = list.scrollHeight;
    }

    function paragraphs(box, text) {
        let ul = null;
        (text || '').split('\n').forEach((line) => {
            if (line.startsWith('- ')) {
                if (!ul) { ul = el('ul'); box.append(ul); }
                ul.append(el('li', '', line.slice(2)));
            } else if (line.trim()) {
                ul = null;
                box.append(el('p', '', line));
            }
        });
    }

    function choices(box, items) {
        const wrap = el('div', 'asst-items');
        (items || []).forEach((i) => wrap.append(button('asst-item', i.title, () => openEntry(i))));
        if (wrap.childElementCount) box.append(wrap);
    }

    function draw(msg) {
        if (msg.me) { list.append(el('div', 'asst-msg asst-me', msg.me)); return; }
        const box = el('div', 'asst-msg asst-bot');
        const e = msg.entry;
        if (!e) {
            paragraphs(box, msg.text);
            choices(box, msg.items);
            if (msg.none) box.append(report('لا شيء منها', msg.q));
        } else {
            box.append(el('strong', 'asst-title', e.title));
            paragraphs(box, e.text);
            const acts = el('div', 'asst-acts');
            if (e.tour) {
                acts.append(button('asst-go', e.steps.length ? 'أرِني على الشاشة' : 'افتح الصفحة',
                    () => e.steps.length ? startTour(e.key) : goTo(e.url)));
            }
            if (e.kind === 'lesson' && e.steps.length) {
                const ol = el('ol', 'asst-steps');
                e.steps.forEach((s) => ol.append(el('li', '', s)));
                ol.hidden = true;
                acts.append(button('asst-link', 'الخطوات مكتوبة', () => {
                    ol.hidden = !ol.hidden;
                    if (!ol.hidden) ol.scrollIntoView({ block: 'nearest' });
                }));
                box.append(acts, ol);
            } else if (acts.childElementCount) box.append(acts);
            if (e.see.length) {
                box.append(el('div', 'asst-also', 'قد يفيدك أيضاً'));
                choices(box, e.see);
            }
            box.append(report('الإجابة لم تُفد', msg.q || e.title));
        }
        list.append(box);
    }

    /* Tells the owner about a question that was not really answered. */
    function report(label, question) {
        const b = button('asst-bad', label, async () => {
            b.disabled = true;
            b.textContent = 'سُجّل سؤالك ليراه المدير';
            try { await post(cfg.feedback, { text: question }); } catch (err) { /* not worth bothering them */ }
        });
        return b;
    }

    async function start() {
        st.log.forEach(draw);
        if (st.log.length) return;
        let items = [];
        try {
            const r = await fetch(cfg.suggest + '?page=' + encodeURIComponent(cfg.page), { credentials: 'same-origin' });
            items = (await r.json()).items;
        } catch (e) { /* the greeting alone will do */ }
        feel('greeting');
        remember({ text: 'أهلاً بك! أنا ديڤو، مساعدك الذكي. اسألني عن أي شيء في النظام بطريقتك العادية، أو اختر من هذه الأسئلة:', items: items });
    }

    async function talk(promise, q) {
        const wait = el('div', 'asst-msg asst-bot asst-wait', 'لحظة...');
        list.append(wait);
        list.scrollTop = list.scrollHeight;
        feel('thinking');
        const seen = new Promise((r) => setTimeout(r, 450));    // long enough to see him think
        let d;
        try { d = await promise; } catch (e) { d = { text: 'تعذر الاتصال بالنظام. حاول مرة أخرى، أو حدّث الصفحة.', mood: 'error' }; }
        await seen;
        wait.remove();
        feel(moodOf(d));
        remember(d.entry ? { entry: d.entry, q: q } : { text: d.text || '', items: d.items, none: d.none, q: q });
    }
    function openEntry(i) {
        remember({ me: i.title });
        return talk(post(cfg.entry, { key: i.key }), asked);
    }
    $('asst-form').addEventListener('submit', (e) => {
        e.preventDefault();
        const q = input.value.trim();
        if (!q) return;
        input.value = '';
        asked = q;
        remember({ me: q });
        talk(post(cfg.ask, { text: q }), q);
    });
    $('asst-close').addEventListener('click', () => toggle(false));
    input.addEventListener('input', () => { if (st.mood === 'sleepy') feel('happy'); });
    $('asst-new').addEventListener('click', () => { st.log = []; list.textContent = ''; start(); });
    document.addEventListener('click', (e) => {
        if (e.target.closest && e.target.closest('[data-assistant-open]')) { e.preventDefault(); toggle(!st.open); }
        const show = e.target.closest && e.target.closest('[data-assistant-show]');       // «أرِني» in the written guide
        if (show) { e.preventDefault(); startTour(show.dataset.assistantShow); }
    });

    function goTo(url) { if (url) window.location.href = url; }

    // ── the on-screen guide ───────────────────────────────────────────────
    const shades = ['t', 'r', 'b', 'l'].map(() => { const d = el('div', 'asst-shade'); d.hidden = true; root.append(d); return d; });
    const ring = el('div', 'asst-ring'); ring.hidden = true; root.append(ring);
    const note = el('div', 'asst-note'); note.hidden = true; note.setAttribute('role', 'dialog'); root.append(note);
    let timer = null, since = 0, scrolled = false, drawn = '', matches = [], found = false, forward = true, wrong = null, pulled = 0, leaving = 0;

    async function startTour(key) {
        let d;
        try { d = await post(cfg.entry, { key: key, tour: true }); } catch (e) { d = {}; }
        if (!d.tour || !d.tour.steps.length) { toggle(true); remember({ text: d.text || 'تعذر بدء الشرح الآن. حاول مرة أخرى.' }); return; }
        st.tour = { title: d.tour.title, steps: d.tour.steps, i: 0 };
        toggle(false);
        begin();
    }
    function begin() {
        since = Date.now(); scrolled = false; drawn = ''; matches = []; found = false; wrong = null;
        save();
        if (!timer) timer = setInterval(tick, 120);
        tick();
    }
    function go(to) {
        forward = to >= st.tour.i;
        if (to >= st.tour.steps.length) return finish(true);
        st.tour.i = Math.max(0, to);
        begin();
    }
    function finish(done) {
        const title = st.tour && st.tour.title;
        st.tour = null;
        st.ended = done ? title : '';
        clearInterval(timer); timer = null;
        hide();
        save();
        if (done) setTimeout(sayEnded, 700);
    }
    function sayEnded() {
        if (!st.ended) return;
        const t = el('div', 'asst-toast');
        t.append(tile('celebrating'), el('span', '', 'أحسنت! انتهت خطوات «' + st.ended + '». تأكد من ظهور نتيجتها على الشاشة.'),
            button('', 'اسأل عن شيء آخر', () => { t.remove(); toggle(true); }),
            button('', 'إغلاق', () => t.remove()));
        st.ended = ''; save();
        root.append(t);
        setTimeout(() => t.remove(), 9000);
    }
    function hide() {
        shades.forEach((s) => { s.hidden = true; });
        ring.hidden = true; note.hidden = true; drawn = '';
    }

    // ── finding things on the screen ──
    const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
    function visible(n) {
        if (!n.isConnected || root.contains(n)) return false;
        const r = n.getBoundingClientRect();
        if (r.width < 3 || r.height < 3) return false;
        const c = getComputedStyle(n);
        return c.visibility !== 'hidden' && c.display !== 'none' && c.opacity !== '0';
    }
    /* Radio buttons and the like are often drawn by their label, the input itself being hidden. */
    function shown(n) {
        if (visible(n)) return /^(radio|checkbox)$/.test(n.type || '') && n.closest('label') ? n.closest('label') : n;
        const label = n.closest('label') || (n.id && document.querySelector('label[for="' + CSS.escape(n.id) + '"]'));
        if (label && visible(label)) return label;
        // A list replaced by a nicer one (Choices.js)
        const box = n.closest('.choices');
        return box && visible(box) ? box : null;
    }
    const PRESS = 'button,a,label,summary,input[type=submit],input[type=button],[role=button],[onclick],h2,h3';
    function raw(t) {
        const k = t[0], v = t.slice(1);
        if (k === '#') return [document.getElementById(v)].filter(Boolean);
        if (k === '.') return [...document.querySelectorAll(t)];
        if (k === '@') return [...document.querySelectorAll('[name="' + v + '"]')].filter((n) => n.type !== 'hidden' && !n.closest('#topnav'));
        if (k === '~') return [...document.querySelectorAll('input,select,textarea')].filter((n) =>
            [...n.attributes].some((a) => a.name.startsWith('x-model') && a.value === v));
        if (k === '!') return [...document.querySelectorAll('button,a,div,tr,td,label,span,input,select,[onclick]')].filter((n) =>
            [...n.attributes].some((a) => (a.name === 'onclick' || /^(@|x-on:)(click|change)/.test(a.name)) && a.value.includes(v)));
        if (k === '>') {
            const re = new RegExp(v);
            return [...document.querySelectorAll('a[href]')].filter((n) => n.origin === location.origin && re.test(decodeURI(n.pathname))
                && !n.closest('#topnav,.tnav-dropdown-menu'));
        }
        const all = [...document.querySelectorAll(PRESS)].filter((n) => !n.closest('#topnav,.tnav-dropdown-menu'));
        const says = (n) => [clean(n.textContent), clean(n.title), clean(n.value && n.tagName === 'INPUT' ? n.value : '')];
        const exact = all.filter((n) => says(n).includes(t));
        return exact.length ? exact : all.filter((n) => says(n).some((s) => s.includes(t)))
            .sort((a, b) => a.textContent.length - b.textContent.length);
    }
    /* Is it really in front, or behind an open window? (null = off screen, cannot tell) */
    function inFront(n) {
        const r = n.getBoundingClientRect();
        const x = r.left + r.width / 2, y = r.top + r.height / 2;
        if (x < 0 || y < 0 || x > innerWidth || y > innerHeight) return null;
        const top = document.elementsFromPoint(x, y).find((e) => !root.contains(e));
        return !!top && (n.contains(top) || top.contains(n));
    }
    let covered = null;
    function locate(step) {
        covered = null;
        for (const t of step.target) {
            let hits = [...new Set(raw(t).map(shown).filter(Boolean))];
            const all = hits;
            hits = hits.filter((n) => inFront(n) !== false);
            if (!hits.length) { covered = covered || all[0]; continue; }
            const isText = !'#.@~!>'.includes(t[0]);
            if (isText && hits.length > 1) {
                const same = clean(hits[0].textContent);
                hits = hits.filter((n) => clean(n.textContent) === same);
                if (!step.many) hits = hits.slice(0, 1);
            }
            return hits.slice(0, 60);
        }
        return [];
    }
    /* The other parts this step talks about. */
    function beside(step) {
        return (step.also || []).flatMap((t) => t === 'form'
            ? [matches[0].closest('form,[role=dialog],.fixed')]
            : raw(t).map(shown)).filter((n) => n && visible(n) && inFront(n) !== false);
    }
    /* The list of results that drops under a search box: it must stay lit and pressable. */
    function dropped(nodes) {
        const out = [];
        nodes.slice(0, 3).forEach((n) => {
            for (let up = n, i = 0; up && i < 4 && !/^(FORM|MAIN|BODY)$/.test(up.tagName); up = up.parentElement, i++) {
                for (const c of up.children) {
                    if (c === n || c.contains(n) || !/^(absolute|fixed)$/.test(getComputedStyle(c).position)) continue;
                    const r = c.getBoundingClientRect(), f = n.getBoundingClientRect();
                    if (r.height > 24 && r.top >= f.bottom - 8 && r.top < f.bottom + 40 && visible(c)) out.push(c);
                }
            }
        });
        return out;
    }
    function popup() {
        const p = document.querySelector('.swal2-container .swal2-popup:not(.swal2-toast)');
        return p && visible(p) ? p : null;
    }

    // ── one look at the screen, several times a second ──
    function tick() {
        const T = st.tour;
        if (!T) return;
        const step = T.steps[T.i], late = Date.now() - since;
        const here = !step.pages.length || step.pages.some((p) => p.name === cfg.page);
        if (!here) return elsewhere(step, late);
        T.sent = '';

        const pop = popup();
        if (pop && !locate(step).some((n) => pop === n || pop.contains(n))) {
            return light([pop], 'msg', { note: 'اقرأ هذه الرسالة واختر منها لتكمل.' }, []);
        }
        if (wrong) {                                            // the form refused: show which field stopped it
            const field = shown(wrong);
            if (field && !wrong.checkValidity()) {
                if (inFront(field) !== true) field.scrollIntoView({ block: 'center' });
                return light([field], 'msg', { note: 'هذه الخانة مطلوبة، أو ما كُتب فيها غير صحيح. صححها ثم أكمل.' },
                    [['تم', () => { wrong = null; tick(); }]]);
            }
            wrong = null;
        }
        if (!step.target.length) return light([], 'info', step, nextButtons(step));

        matches = locate(step);
        if (matches.length) {
            matches = matches.concat((step.instead || []).flatMap((t) => raw(t).map(shown)).filter((n) => n && inFront(n) !== false));
            found = true;
            if (!scrolled) {
                scrolled = true;
                const r = matches[0].getBoundingClientRect();
                if (r.top < 70 || r.bottom > innerHeight - 40) matches[0].scrollIntoView({ block: 'center' });
            }
            // Not pressable yet: something before it is missing, so leave the screen usable.
            if (step.do === 'click' && matches.every((n) => n.disabled)) {
                return light(matches, 'waiting', Object.assign({}, step, { extra: 'هذا الزر غير مفعّل بعد. أكمل الاختيارات المطلوبة قبله أولاً.' }), []);
            }
            return light(matches.concat(beside(step), step.do === 'fill' ? dropped(matches) : []), 'step', step, nextButtons(step));
        }
        if (covered && !scrolled && late > 400) {                 // under a fixed bar: bring it to the middle
            scrolled = true;
            covered.scrollIntoView({ block: 'center' });
            return;
        }
        if (step.optional && late > 1500) return forward ? go(T.i + 1) : go(T.i - 1);
        if (late < 4000) return found ? undefined : hide();
        light([], 'missing', {
            note: step.note,
            extra: 'هذا الجزء غير ظاهر على الشاشة الآن. قد يحتاج إلى خطوة قبله، أو إلى بيانات مسجلة أولاً.',
        }, [['تخطي هذه الخطوة', () => go(T.i + 1), true]]);
    }

    function send(url) { st.tour.sent = url; leaving = Date.now(); save(); goTo(url); }

    function nextButtons(step) {
        const i = st.tour.i, last = i === st.tour.steps.length - 1;
        if (step.do === 'click') return step.optional || step.many ? [['تخطي', () => go(i + 1), true]] : [];
        return [[last ? 'تم' : 'التالي', () => go(i + 1)]];
    }

    /* The step is on another page: show the way through the menu. */
    function elsewhere(step, late) {
        const page = step.pages.find((p) => p.url);
        if (!page) {
            // A record's page: pressing the record (the step before) is what opens it.
            if (late < 4000) return hide();
            if (st.tour.steps.slice(st.tour.i).every((s) => s.optional)) return finish(true);
            return light([], 'lost', { note: 'هذه الخطوة في «' + step.pages[0].title + '»، ولم تُفتح بعد.' },
                [['ارجع للخطوة السابقة', () => go(st.tour.i - 1)]]);
        }
        if (st.tour.i > 0 && late < 2500) return hide();      // the last press may still be opening it
        if (st.tour.sent === page.url) {
            if (late < 600 || Date.now() - leaving < 8000) return hide();       // still on its way
            return light([], 'lost', {
                note: 'لم تُفتح صفحة «' + page.title + '».',
                extra: 'اقرأ الرسالة الظاهرة على الشاشة إن وجدت. ربما تمت هذه الخطوة من قبل، مثل وردية مفتوحة بالفعل.',
            }, [['حاول مرة أخرى', () => { st.tour.sent = ''; begin(); }]]);
        }
        const direct = [['افتح الصفحة مباشرة', () => send(page.url), true]];
        const links = [...document.querySelectorAll('a[href]')].filter((a) =>
            !root.contains(a) && a.origin === location.origin && a.pathname === page.url);
        const seen = links.find((a) => visible(a) && inFront(a));
        if (seen) return light([seen], 'nav', { note: 'اضغط «' + (clean(seen.textContent) || page.title) + '» لفتح الصفحة.' }, direct);
        for (const a of links) {
            const menu = a.closest('.tnav-dropdown-menu');
            const owner = menu && (menu.dataset.ddOwner ? $(menu.dataset.ddOwner) : menu.closest('.tnav-dropdown'));
            const trigger = owner && owner.querySelector(':scope > button');
            if (trigger && visible(trigger) && inFront(trigger)) {
                if (menu.style.display === 'block' && since !== pulled) {   // open, but the link is further down the list
                    pulled = since;
                    a.scrollIntoView({ block: 'center' });
                    return;
                }
                return light([trigger], 'nav', { note: 'افتح قائمة «' + (clean(trigger.textContent) || 'حسابك') + '» من الأعلى.' }, direct);
            }
        }
        light([], 'nav', { note: 'افتح صفحة «' + page.title + '» أولاً.' }, [[direct[0][0], direct[0][1]]]);
    }

    /* Darken everything but `nodes`, and write the note beside them. */
    function light(nodes, mode, step, buttons) {
        const W = innerWidth, H = innerHeight, pad = 6;
        let box = null;
        nodes.forEach((n) => {
            const r = n.getBoundingClientRect();
            if (r.bottom < 0 || r.top > H || r.right < 0 || r.left > W) return;
            box = box ? { l: Math.min(box.l, r.left), t: Math.min(box.t, r.top), r: Math.max(box.r, r.right), b: Math.max(box.b, r.bottom) }
                : { l: r.left, t: r.top, r: r.right, b: r.bottom };
        });
        if (!box && nodes.length) {                            // scrolled away: bring it back on request
            buttons = [['أرِني مكانه', () => nodes[0].scrollIntoView({ block: 'center' })]].concat(buttons);
        }
        const dark = !['missing', 'lost', 'waiting'].includes(mode);
        if (box) {
            box = { l: Math.max(0, Math.floor(box.l - pad)), t: Math.max(0, Math.floor(box.t - pad)), r: Math.min(W, Math.ceil(box.r + pad)), b: Math.min(H, Math.ceil(box.b + pad)) };
            const at = [[0, 0, W, box.t], [box.r, box.t, W - box.r, box.b - box.t], [0, box.b, W, H - box.b], [0, box.t, box.l, box.b - box.t]];
            shades.forEach((s, i) => {
                s.hidden = !dark;
                s.classList.remove('asst-full');
                s.style.cssText = 'left:' + at[i][0] + 'px;top:' + at[i][1] + 'px;width:' + at[i][2] + 'px;height:' + at[i][3] + 'px';
            });
            ring.hidden = false;
            ring.classList.toggle('asst-dark', dark);
            ring.style.cssText = 'left:' + box.l + 'px;top:' + box.t + 'px;width:' + (box.r - box.l) + 'px;height:' + (box.b - box.t) + 'px';
        } else {
            ring.hidden = true;
            shades.forEach((s, i) => { s.hidden = !dark || i > 0 || nodes.length > 0; s.style.cssText = 'inset:0'; s.classList.add('asst-full'); });
        }

        const T = st.tour;
        const sign = [mode, T.i, step.note, step.extra, buttons.map((b) => b[0])].join('|');
        if (sign !== drawn) {
            drawn = sign;
            note.textContent = '';
            const head = el('div', 'asst-note-head');
            head.append(el('span', '', T.title), el('span', 'asst-count', (T.i + 1) + ' من ' + T.steps.length));
            const body = el('div', 'asst-note-body'), words = el('div');
            words.append(el('p', 'asst-note-text', step.note));
            if (step.warn) words.append(el('p', 'asst-warn', 'انتبه: ' + step.warn));
            if (step.extra) words.append(el('p', 'asst-extra', step.extra));
            body.append(tile({ msg: 'surprised', missing: 'unsure', lost: 'unsure', waiting: 'thinking' }[mode] || 'explaining'), words);
            note.append(head, body);
            const acts = el('div', 'asst-note-acts');
            buttons.forEach((b) => acts.append(button(b[2] ? 'asst-link' : 'asst-go', b[0], b[1])));
            if (T.i > 0 && mode === 'step') acts.append(button('asst-link', 'السابق', () => go(T.i - 1)));
            acts.append(button('asst-link asst-end', 'إنهاء الشرح', () => finish(false)));
            note.append(acts);
        }
        note.hidden = false;
        place(box);
    }

    function place(box) {
        const W = innerWidth, H = innerHeight, w = note.offsetWidth, h = note.offsetHeight, gap = 14;
        let x, y;
        if (!box) { x = (W - w) / 2; y = H - h - 24; } else {
            x = Math.min(Math.max((box.l + box.r) / 2 - w / 2, 10), W - w - 10);
            if (box.b + gap + h < H) y = box.b + gap;
            else if (box.t - gap - h > 0) y = box.t - gap - h;
            else {
                y = Math.min(Math.max((box.t + box.b) / 2 - h / 2, 10), H - h - 10);
                if (box.l - gap - w > 0) x = box.l - gap - w;
                else if (box.r + gap + w < W) x = box.r + gap;
                else y = H - h - 10;                           // a target as large as the screen
            }
        }
        note.style.left = Math.round(x) + 'px';
        note.style.top = Math.round(y) + 'px';
    }

    // The dark part must not stop people scrolling the page under it.
    shades.forEach((s) => s.addEventListener('wheel', (e) => {
        let n = matches[0] || document.querySelector('main') || document.body;
        while (n && n !== document.body && !(n.scrollHeight > n.clientHeight + 2 && /auto|scroll/.test(getComputedStyle(n).overflowY))) n = n.parentElement;
        (n && n !== document.body ? n : window).scrollBy(0, e.deltaY);
    }, { passive: true }));
    shades.forEach((s) => s.addEventListener('click', () => {
        note.classList.remove('asst-shake'); void note.offsetWidth; note.classList.add('asst-shake');
    }));

    // ── noticing that the step was done ──
    document.addEventListener('click', (e) => {
        const T = st.tour;
        if (!T || root.contains(e.target)) return;
        const step = T.steps[T.i], link = e.target.closest('a[href]');
        if (link && step.pages.some((p) => p.url === link.pathname)) { T.sent = link.pathname; leaving = Date.now(); save(); }
        if (step.do === 'fill' && dropped(matches).some((d) => d.contains(e.target) && d !== e.target)) {
            const i = T.i;                                      // a result was chosen: let the page take it first
            setTimeout(() => { if (st.tour === T && T.i === i) go(i + 1); }, 350);
            return;
        }
        if (step.do !== 'click') return;
        const hit = matches.find((n) => n.contains(e.target));
        if (!hit || hit.disabled) return;
        const b = e.target.closest('button,input[type=submit]');
        const form = b && b.form;
        if (form && b.type === 'submit' && !form.noValidate && !form.checkValidity()) {
            wrong = form.querySelector('input:invalid,select:invalid,textarea:invalid');
            return;
        }
        go(T.i + 1);                                            // saved now: the page may be about to change
    }, true);
    document.addEventListener('change', (e) => {
        const T = st.tour;
        if (!T || T.steps[T.i].do !== 'fill' || !matches.some((n) => n.contains(e.target))) return;
        if (/^(select-one|file|radio)$/.test(e.target.type) && e.target.value) go(T.i + 1);
    }, true);

    document.addEventListener('submit', (e) => {                // Enter in a search box
        const T = st.tour;
        if (!T || T.steps[T.i].do !== 'fill' || !matches.some((n) => e.target.contains(n))) return;
        const next = T.steps[T.i + 1];
        const sends = next && next.do === 'click' && locate(next).some((n) => e.target.contains(n) && (n.type === 'submit' || n.tagName === 'BUTTON'));
        go(T.i + (sends ? 2 : 1));
    }, true);

    /* They got to a later step's page another way (pressing the row, say): carry on from there. */
    function catchUp() {
        const T = st.tour, on = (i) => T.steps[i] && T.steps[i].pages.some((p) => p.name === cfg.page);
        if (on(T.i) || !T.steps[T.i].pages.length) return;
        for (let i = T.i + 1; i < T.steps.length; i++) if (on(i)) { T.i = i; return; }
    }

    if (st.ended) sayEnded();
    if (st.open) toggle(window.innerWidth > 700);               // on a phone the chat would hide the page just opened
    if (st.tour) { catchUp(); begin(); }
})();

"""The building blocks the content files are written with.

Targets (what gets lit up on the screen) use a small notation, so that the same words are
understood by the browser and by the tests that check the button still exists:

    'بدء الآن'            a button/link/label whose visible text contains this
    '#payModal'           an element by id
    '@phone'              a field by name
    '~f.contact_name'     a field bound to this Alpine value (x-model)
    '!openBill('          an element whose onclick/@click contains this
    '>customer_detail'    a link/button leading to this page (URL name)
    '.swal2-popup'        an element by class
Several, separated by ' || ', mean "whichever of these is on the screen".
"""
from dataclasses import dataclass, field

CLICK, FILL, INFO = 'click', 'fill', 'info'


@dataclass(frozen=True)
class Step:
    target: str
    note: str
    do: str = CLICK
    page: str = ''            # URL name the step happens on ('' = same as the step before)
    needs: tuple = ()         # extra requirements (see access.allowed)
    optional: bool = False    # may be missing from the screen, or beyond the user's permission
    warn: str = ''            # shown in red: this step cannot be undone
    also: str = ''            # lit together with the target: the other parts this step talks about
                              # (same notation, all of them; 'form' = the whole form around the target)
    instead: str = ''         # other choices that complete the step just as well (pay by card, not cash)
    dynamic: bool = False     # drawn by JavaScript / only with certain data: tests check the
                              # template source instead of the rendered page


@dataclass
class Entry:
    key: str
    kind: str                 # lesson | page | fact | fix | setting | custom
    title: str
    ask: tuple = ()           # other ways people ask for it
    text: str = ''            # the answer (paragraphs; '- ' starts a bullet)
    page: str = ''            # page it belongs to; its permission guards the whole entry
    steps: tuple = ()
    needs: tuple = ()
    see: tuple = ()           # keys of related entries offered under the answer
    group: str = ''
    popular: int = 0          # larger = offered earlier among the suggestions
    words: frozenset = field(default=frozenset(), repr=False)


def _tuple(v):
    return (v,) if isinstance(v, str) else tuple(v or ())


def click(target, note, page='', **kw):
    kw['needs'] = _tuple(kw.get('needs'))
    return Step(target, note, CLICK, page, **kw)


def fill(target, note, page='', **kw):
    kw['needs'] = _tuple(kw.get('needs'))
    return Step(target, note, FILL, page, **kw)


def look(target, note, page='', **kw):
    kw['needs'] = _tuple(kw.get('needs'))
    return Step(target, note, INFO, page, **kw)


def lesson(key, title, ask, page, steps, text='', needs=(), see=(), popular=0):
    """`ask`: other wordings, one per line."""
    return Entry(key, 'lesson', title, _lines(ask), text, page, tuple(steps), _tuple(needs), _tuple(see),
                 popular=popular)


def fact(key, title, ask, text, page='', needs=(), see=(), popular=0):
    return Entry(key, 'fact', title, _lines(ask), text, page, (), _tuple(needs), _tuple(see), popular=popular)


def fix(key, title, ask, text, page='', needs=(), see=(), popular=0):
    """A problem and what to do about it."""
    return Entry(key, 'fix', title, _lines(ask), text, page, (), _tuple(needs), _tuple(see), popular=popular)


def page(name, title, ask, text, see=(), needs=()):
    return Entry('page:' + name, 'page', title, _lines(ask), text, name, (), _tuple(needs), _tuple(see))


def _lines(v):
    if isinstance(v, str):
        return tuple(x.strip() for x in v.splitlines() if x.strip())
    return tuple(v or ())

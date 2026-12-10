"""Time-charge maths for workspace visits. Pure functions: no database access here.

Rules (all configurable in ثوابت النظام → مساحة العمل):

* rounding step  — chargeable minutes are rounded UP to a multiple of this (15 → quarter hours).
* grace          — minutes past a step that are forgiven (65 min with 15/5 → 60, 66 → 75).
* minimum        — a paid visit is never charged for less than this many minutes.
* daily cap      — a space may carry a maximum charge per day (this is what a walk-in
                   "day pass" price is): once the hourly total reaches it, it stops growing.
* subscription   — a member's plan pays for the member's own time. Covered time is deducted
                   by the actual minute (never rounded up against the member); whatever the
                   plan cannot cover is charged at the normal rate with the rules above.
"""
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from math import ceil

CENT = Decimal('0.01')


@dataclass(frozen=True)
class Rules:
    rounding_minutes: int = 15
    grace_minutes: int = 5
    min_minutes: int = 30


@dataclass(frozen=True)
class Segment:
    start: object            # datetime
    end: object              # datetime
    per_person: bool
    hourly_rate: Decimal
    day_rate: object = None  # Decimal or None
    space_type: str = ''
    space_name: str = ''

    @property
    def key(self):
        return (self.space_name, self.space_type, self.per_person, self.hourly_rate, self.day_rate)


@dataclass
class ChargePart:
    """Time spent at one rate, after coverage and rounding."""
    space_name: str
    space_type: str
    hourly_rate: Decimal
    raw_minutes: int = 0        # actual minutes present
    covered_minutes: int = 0    # paid by the subscription
    billed_minutes: int = 0     # charged (after rounding / minimum)
    amount: Decimal = Decimal('0.00')
    capped: bool = False        # the daily cap applied
    day_rate: object = None


@dataclass
class SeatCharge:
    parts: list = field(default_factory=list)

    @property
    def raw_minutes(self):
        return sum(p.raw_minutes for p in self.parts)

    @property
    def covered_minutes(self):
        return sum(p.covered_minutes for p in self.parts)

    @property
    def billed_minutes(self):
        return sum(p.billed_minutes for p in self.parts)

    @property
    def amount(self):
        return sum((p.amount for p in self.parts), Decimal('0.00'))


def overlap_seconds(a_start, a_end, b_start, b_end):
    """Seconds shared by two time ranges."""
    start = max(a_start, b_start)
    end = min(a_end, b_end)
    if end <= start:
        return 0.0
    return (end - start).total_seconds()


def _whole_minutes(seconds):
    """A started minute counts as a minute."""
    return int(ceil(seconds / 60.0 - 1e-9)) if seconds > 0 else 0


def overlap_minutes(a_start, a_end, b_start, b_end):
    """Whole minutes shared by two time ranges (partial minutes count as started)."""
    return _whole_minutes(overlap_seconds(a_start, a_end, b_start, b_end))


def round_minutes(minutes, rules, apply_minimum=True):
    """Chargeable minutes after grace, rounding up to the step, and the minimum."""
    minutes = int(minutes)
    if minutes <= 0:
        return 0
    step = max(int(rules.rounding_minutes or 0), 1)
    grace = max(int(rules.grace_minutes or 0), 0)
    if step > 1:
        whole, extra = divmod(minutes, step)
        if extra and not (whole >= 1 and extra <= grace):
            whole += 1
        minutes = whole * step
    if apply_minimum:
        minutes = max(minutes, int(rules.min_minutes or 0))
    return minutes


def price(minutes, hourly_rate):
    return (Decimal(minutes) * Decimal(hourly_rate) / Decimal(60)).quantize(CENT, rounding=ROUND_HALF_UP)


def compute_seat_charge(seat_start, seat_end, segments, rules, *, include_flat=True,
                        coverage_minutes=0, covered_types=None):
    """Charge for one person present from seat_start to seat_end.

    segments          the visit's Segment list (pauses are simply the gaps between them).
    include_flat      whole-space segments (rooms) are charged once per visit, to the visit's
                      main seat only; pass False for everyone else.
    coverage_minutes  minutes the member's subscription can still pay for; None = unlimited,
                      0 = no subscription.
    covered_types     space types the subscription is valid for (empty/None = all).
    """
    # 1) time present in each rate group, in the order they happened. Seconds are summed
    #    first and turned into minutes once for the whole visit: every pause or move splits
    #    the visit into more segments, and rounding each one up on its own would add a
    #    minute per split (and bill a one-second stop in another space as a full minute).
    groups, seconds = {}, {}
    for seg in segments:
        if not seg.per_person and not include_flat:
            continue
        secs = overlap_seconds(seat_start, seat_end, seg.start, seg.end)
        if secs <= 0:
            continue
        if seg.key not in groups:
            groups[seg.key] = ChargePart(seg.space_name, seg.space_type, Decimal(seg.hourly_rate),
                                         day_rate=seg.day_rate)
            seconds[seg.key] = 0.0
        seconds[seg.key] += secs
    parts, running = [], 0.0
    for key, part in groups.items():
        before = _whole_minutes(running)
        running += seconds[key]
        part.raw_minutes = _whole_minutes(running) - before
        if part.raw_minutes > 0:
            parts.append(part)
    if not parts:
        return SeatCharge([])

    # 2) the subscription pays first, minute for minute
    remaining = coverage_minutes
    for part in parts:
        if remaining == 0:
            break
        if covered_types and part.space_type not in covered_types:
            continue
        take = part.raw_minutes if remaining is None else min(part.raw_minutes, remaining)
        part.covered_minutes = take
        if remaining is not None:
            remaining -= take
    any_covered = any(p.covered_minutes for p in parts)

    # 3) round what is left as one total, and put the rounding difference on the last part
    payable = [p for p in parts if p.raw_minutes - p.covered_minutes > 0]
    uncovered_total = sum(p.raw_minutes - p.covered_minutes for p in payable)
    rounded_total = round_minutes(uncovered_total, rules, apply_minimum=not any_covered)
    delta = rounded_total - uncovered_total
    for part in payable:
        part.billed_minutes = part.raw_minutes - part.covered_minutes
    # Rounding up lands on the last part; forgiven (grace) minutes come off the end of the
    # visit, reaching back into earlier parts if the last one is shorter than the grace.
    for part in reversed(payable):
        if delta >= 0:
            part.billed_minutes += delta
            break
        take = min(part.billed_minutes, -delta)
        part.billed_minutes -= take
        delta += take
        if delta == 0:
            break

    # 4) price each part, then apply the daily cap per space (a space priced differently at
    #    some hours shows up as several parts, but its day price caps them together)
    for part in payable:
        part.amount = price(part.billed_minutes, part.hourly_rate)
    by_space = {}
    for part in payable:
        if part.day_rate is not None and Decimal(part.day_rate) > 0:
            by_space.setdefault((part.space_name, Decimal(part.day_rate)), []).append(part)
    for (_name, day_rate), group in by_space.items():
        raw = sum(p.raw_minutes for p in group)
        days = max(1, int(ceil(raw / 1440.0)))
        cap = (day_rate * days).quantize(CENT)
        total = sum((p.amount for p in group), Decimal('0.00'))
        if total > cap:
            left = cap
            for i, p in enumerate(group):
                share = left if i == len(group) - 1 else (cap * p.amount / total).quantize(CENT)
                p.amount = share
                left -= share
                p.capped = True
    return SeatCharge(parts)


def format_minutes(minutes):
    """'2:05' style hours:minutes."""
    minutes = int(minutes or 0)
    return '%d:%02d' % divmod(minutes, 60)


def estimate(seats, segments, rules, *, coverage_minutes=0, covered_types=None):
    """Charges for every seat of a visit. `seats` is a list of
    (start, end, is_main, uses_subscription) tuples. Returns a list of SeatCharge."""
    out = []
    for start, end, is_main, uses_sub in seats:
        out.append(compute_seat_charge(
            start, end, segments, rules, include_flat=is_main,
            coverage_minutes=coverage_minutes if uses_sub else 0,
            covered_types=covered_types))
    return out

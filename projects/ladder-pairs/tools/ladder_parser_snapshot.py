"""Frozen original ladder parser; missing years are blocked by audit_ladder_pairs."""
import calendar
import re
UP = re.compile('\\b(above|over|more than|at least|or more|or higher|or above|higher than|exceed|greater than)\\b|\\+', re.I)
DOWN = re.compile('\\b(below|under|less than|fewer than|lower than|at most|or less|or lower|dip|fall|drop)\\b|\\(low\\)', re.I)
HIT = re.compile('\\b(hit|reach)\\b', re.I)
BY = re.compile('\\b(by|before)\\b', re.I)
EXACT = re.compile('\\b(between|exactly)\\b', re.I)
MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december']
MRE = re.compile('\\b(' + '|'.join(MONTHS) + ')\\b(?:\\s+(\\d{1,2})(?!\\d))?(?:,?\\s+(\\d{4}))?', re.I)

def date_key(q):
    """Parse the month, day, and four-digit year from the question. Default to month end when the day is absent. Return None when the month is absent."""
    m = MRE.search(q or '')
    if not m:
        return None
    mo = MONTHS.index(m.group(1).lower()) + 1
    y = int(m.group(3) or 2026)
    d = int(m.group(2)) if m.group(2) and 1 <= int(m.group(2)) <= 31 else calendar.monthrange(y, mo)[1]
    return y * 10000 + mo * 100 + d

def direction(q, kind):
    """Return +1 when YES becomes more likely as the key rises, -1 for the reverse, or None when the outcomes are not clearly nested."""
    if kind == 'd':
        return 1 if BY.search(q) and (not DOWN.search(q)) and (not EXACT.search(q)) else None
    if EXACT.search(q):
        return None
    up = bool(UP.search(q))
    down = bool(DOWN.search(q))
    if up == down:
        return None
    return -1 if up else 1

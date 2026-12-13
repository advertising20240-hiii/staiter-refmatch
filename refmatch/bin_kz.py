"""Kazakhstan BIN / IIN (12 digits) check-digit validation."""
from __future__ import annotations

import re

W1 = list(range(1, 12))
W2 = [3, 4, 5, 6, 7, 8, 9, 10, 11, 1, 2]


def clean_bin(raw: str | None) -> str:
    if raw is None:
        return ""
    s = str(raw).strip()
    m = re.fullmatch(r"(\d+)[.,](\d+)[eE]\+?(\d+)", s)      # Excel scientific notation: 1.60241909341E+11
    if m:
        digits, exp = m.group(1) + m.group(2), int(m.group(3))
        if exp >= len(m.group(2)):
            s = digits + "0" * (exp - len(m.group(2)))
    if re.search(r"[^\d\s\-.]", s):
        return re.sub(r"\s", "", s)          # letters inside: not a BIN; keep as typed so it fails the check
    s = re.sub(r"\D", "", s)
    # Excel often drops the leading zero of a 12-digit number stored as a number.
    if len(s) == 11:
        s = "0" + s
    return s


def check_digit(first11: str) -> int | None:
    d = [int(c) for c in first11]
    r = sum(a * b for a, b in zip(d, W1)) % 11
    if r == 10:
        r = sum(a * b for a, b in zip(d, W2)) % 11
        if r == 10:
            return None
    return r


def is_valid_bin(raw: str | None) -> bool:
    s = clean_bin(raw)
    if len(s) != 12 or not s.isdigit():
        return False
    cd = check_digit(s[:11])
    return cd is not None and cd == int(s[11])

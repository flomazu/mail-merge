"""Check every row before anything is sent.

Each row ends up as `ok`, `skipped` (with a reason) or `already_sent`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from mail_merge.reader import Row

OK = "ok"
SKIPPED = "skipped"
ALREADY_SENT = "already_sent"

# Why a row was skipped, as a code, so callers such as the web form can word it in
# their own language. `reason` keeps the English text for the report and the log.
EMPTY_EMAIL = "empty_email"
INVALID_EMAIL = "invalid_email"
DUPLICATE = "duplicate"
MISSING_VALUE = "missing_value"

# Deliberately simple: catches typos, does not check whether the address exists.
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@dataclass
class RowResult:
    row: int
    email: str
    values: dict[str, str]
    status: str
    reason: str = ""
    code: str = ""  # one of the codes above when skipped
    detail: str = ""  # duplicate: row of the first occurrence; missing_value: the columns
    greeting: str = ""
    subject: str = ""


def _skip(result: RowResult, code: str, reason: str, detail: str = "") -> None:
    result.status, result.code, result.reason, result.detail = SKIPPED, code, reason, detail


def is_valid_email(address: str) -> bool:
    return bool(_EMAIL.match(address))


def precheck(
    rows: list[Row],
    email_column: str,
    required_columns: set[str],
    already_sent: set[str],
) -> list[RowResult]:
    """Classify rows. `already_sent` holds lowercase addresses from the send log."""
    results: list[RowResult] = []
    first_seen: dict[str, int] = {}
    for row in rows:
        email = row.values.get(email_column, "").strip()
        key = email.lower()
        result = RowResult(row=row.number, email=email, values=row.values, status=OK)

        if not email:
            _skip(result, EMPTY_EMAIL, "email address is empty")
        elif not is_valid_email(email):
            _skip(result, INVALID_EMAIL, "invalid email format")
        elif key in first_seen:
            first = str(first_seen[key])
            _skip(result, DUPLICATE, f"duplicate address (first in row {first})", first)
        else:
            first_seen[key] = row.number
            missing = ", ".join(sorted(c for c in required_columns if not row.values.get(c)))
            if missing:
                _skip(result, MISSING_VALUE, "missing value for " + missing, missing)
            elif key in already_sent:
                result.status, result.reason = ALREADY_SENT, "in send log"
        results.append(result)
    return results

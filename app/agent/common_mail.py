"""The ONLY door to the mailbox, shared by agent009 (answers to your applications) and the mail-alert source of
agent002 (offers sent to you by job sites). Moved out of agent009 on 2026-12-01 (modularity: agents never import each
other). MAIL_READ_ONLY (rule of the user): EXAMINE, UID SEARCH and UID FETCH with BODY.PEEK only."""
from __future__ import annotations

import email.header
import imaplib
import re


class ReadOnlyMailbox:
    """MAIL_READ_ONLY: the only door to the mailbox. Allowed: login, EXAMINE (select readonly), UID SEARCH,
    UID FETCH with BODY.PEEK / headers, logout. Anything else raises PermissionError before reaching the server."""

    def __init__(self, conn):
        self._c = conn

    def login(self, user, password):
        return self._c.login(user, password)

    def examine(self, mailbox="INBOX"):
        return self._c.select(mailbox, readonly=True)

    def search_since(self, day: str):
        if not re.fullmatch(r"\d{2}-[A-Z][a-z]{2}-\d{4}", day):
            raise ValueError("bad IMAP date")
        return self._c.uid("SEARCH", None, f"SINCE {day}")

    def search_uids_from(self, first: int):
        """MAIL_CURSOR: the UIDs from `first` on (only the mails not examined yet); a search, read-only."""
        return self._c.uid("SEARCH", None, f"UID {int(first)}:*")

    def uidvalidity(self) -> str:
        """The mailbox's UIDVALIDITY given by EXAMINE (a change means the UIDs were renumbered)."""
        try:
            typ, data = self._c.response("UIDVALIDITY")
        except (AttributeError, imaplib.IMAP4.error):     # no UIDVALIDITY: the cursor is simply not used
            return ""
        return (data[-1].decode() if data and data[-1] else "") if isinstance(data, list) else ""

    def search_from_since(self, sender: str, day: str):
        """MAIL_ALERTS (2026-12-01): the UIDs of one sender's mails since a day; a search, read-only."""
        if not re.fullmatch(r"\d{2}-[A-Z][a-z]{2}-\d{4}", day):
            raise ValueError("bad IMAP date")
        if not re.fullmatch(r"(?:[\w.+-]+@)?[\w-]+(?:\.[\w-]+)+", sender):     # an address, or a domain (jobs2web.com)
            raise ValueError("bad sender address")
        return self._c.uid("SEARCH", None, f'FROM "{sender}" SINCE {day}')

    def fetch_whole_peek(self, uid: bytes | str):
        """MAIL_ALERTS: the whole message of a job alert, read with BODY.PEEK (never marked as read)."""
        uid = uid.decode() if isinstance(uid, bytes) else uid
        if not re.fullmatch(r"\d+", uid):
            raise ValueError("bad uid")
        return self._c.uid("FETCH", uid, "(BODY.PEEK[])")

    def fetch_peek(self, uid: bytes | str, excerpt: int):
        uid = uid.decode() if isinstance(uid, bytes) else uid
        if not re.fullmatch(r"\d+", uid):
            raise ValueError("bad uid")
        return self._c.uid("FETCH", uid, f"(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID IN-REPLY-TO REFERENCES)] "
                                         f"BODY.PEEK[TEXT]<0.{int(excerpt)}>)")

    def logout(self):
        try:
            return self._c.logout()
        except Exception:  # noqa: BLE001 - closing only
            return None

    def __getattr__(self, name):            # store, copy, move, expunge, append, uid('STORE'...)...
        raise PermissionError(f"MAIL_READ_ONLY: '{name}' is not allowed")


def decode_header(value: str | None) -> str:
    if not value:
        return ""
    parts = []
    # RAW_8BIT_HEADER (test case 2026-11-21: a UTF-8 subject not encoded per RFC 2047 gave 'unknown-8bit' and stopped
    # the whole inbox run): unknown encodings fall back to UTF-8 with replacement.
    for text, enc in email.header.decode_header(value):
        if isinstance(text, bytes):
            try:
                text = text.decode(enc or "utf-8", errors="replace")
            except LookupError:
                text = text.decode("utf-8", errors="replace")
        parts.append(text)
    return re.sub(r"\s+", " ", "".join(parts)).strip()

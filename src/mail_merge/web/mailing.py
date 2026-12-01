"""Mailings for the web form: folders, uploads, check and send on top of the core.

Two folders, which may lie in different places (given at start):
    <templates>/<name>/template.yaml + text.txt   prepared by whoever runs the form
    <mailings>/<name>/mailing.yaml + text.txt + recipients.xlsx|.csv + attachment
                     + send_log.csv + reports/

A folder name is the name of its template or mailing. Template texts and the text
in the form have no greeting line; it is added when a mailing's text is saved, so
mailing.yaml is a normal config that the CLI can run as well.

Messages of MailingError are shown to end users and are therefore in German.
This module does not import Flask.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import threading
from dataclasses import dataclass, replace
from email import policy
from email.parser import BytesParser
from pathlib import Path
from typing import Any, Iterator

import yaml
from openpyxl import Workbook

from mail_merge.adapters.base import Mailer
from mail_merge.adapters.smtp import smtp_mailer_from_env
from mail_merge.config import MODES, Config, ConfigError, load_config, parse_input
from mail_merge.precheck import (
    DUPLICATE,
    EMPTY_EMAIL,
    INVALID_EMAIL,
    MISSING_VALUE,
    SKIPPED,
    RowResult,
)
from mail_merge.reader import read_rows
from mail_merge.run import RunResult, run
from mail_merge.sendlog import read_sent
from mail_merge.template import (
    GREETING,
    NOT_IN_BCC,
    UNKNOWN_COLUMN,
    placeholder_problems,
    placeholders,
)

LIST_TYPES = (".xlsx", ".csv")
ATTACHMENT_TYPES = (".pdf", ".docx", ".xlsx", ".pptx", ".jpg", ".png", ".txt")
MAX_ATTACHMENT_MB = 10
FORBIDDEN_CHARACTERS = '<>:"/\\|?*'
# Names Windows does not allow for files or folders.
WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
                    *(f"LPT{i}" for i in range(1, 10))}

TEMPLATE_FILE = "template.yaml"
MAILING_FILE = "mailing.yaml"
TEXT_FILE = "text.txt"
LIST_NAME = "recipients"  # stored as recipients.xlsx or recipients.csv
SEND_LOG = "send_log.csv"
REPORTS = "reports"
GREETING_LINE = "{greeting}"
# Notes shown in the form (edit and check page).
ATTACHMENT_MISSING = "Die Datei fehlt im Ordner des Mailings. Bitte entfernen oder neu hochladen."
TEXT_CHANGED = "In diesem Mailing wurde bereits eine frühere Fassung des Textes an {sent} Empfänger gesendet."
RESERVED_FILES = {MAILING_FILE, TEXT_FILE, SEND_LOG, *(LIST_NAME + t for t in LIST_TYPES)}

# Mailings that are sending right now; protects against a second send or a rename.
_busy: set[str] = set()
_busy_lock = threading.Lock()


class MailingError(Exception):
    """A problem the user can fix. The message is shown in the form."""


class UnknownMailing(MailingError):
    """The mailing folder does not exist (any more)."""


@dataclass
class Template:
    name: str
    mode: str
    subject: str
    body: str


@dataclass
class Mailing:
    name: str
    status: str
    mode: str
    subject: str
    body: str  # without the greeting line
    greeting: str
    greeting_fallback: str
    greeting_columns: list[str]  # columns the greeting pattern uses
    email_column: str
    sample_columns: list[str]  # columns of the sample list to download
    list_rows: int | None  # None while no readable list is uploaded
    list_error: str | None  # the list file exists but cannot be read
    columns: list[str]  # columns of the uploaded list
    attachment: str | None  # file name
    attachment_note: str | None  # set when the file named in mailing.yaml is gone
    attachment_mb: float
    sent: int
    text_changed_note: str | None  # set when the text differs from the last sent one


# ---------- reading ----------

def list_templates(templates: Path) -> list[Template]:
    found = []
    for folder in _subfolders(templates):
        mail = _read_yaml(folder / TEMPLATE_FILE).get("mail", {})
        found.append(Template(
            name=folder.name,
            mode=mail.get("mode", "individual"),
            subject=mail.get("subject", ""),
            body=_read_text(folder / TEXT_FILE),
        ))
    return found


def list_mailings(mailings: Path) -> list[tuple[str, str]]:
    """(name, status) of every mailing."""
    return [(folder.name, _status(folder)) for folder in _subfolders(mailings)]


def open_mailing(mailings: Path, name: str) -> Mailing:
    folder = _mailing_folder(mailings, name)
    raw = _read_yaml(folder / MAILING_FILE)
    mail = raw["mail"]
    body = _without_greeting(_read_text(folder / TEXT_FILE))
    columns, rows, list_error = [], None, None
    if _list_file(folder):
        try:
            columns, rows = _read_list(folder)
        except MailingError as exc:  # e.g. the list was edited by hand on the share
            list_error = str(exc)
    sent = len(read_sent(folder / SEND_LOG))
    attachment = _attachment_path(folder, raw)
    attachment_exists = attachment is not None and attachment.is_file()
    return Mailing(
        name=name,
        status=_status(folder),
        mode=mail.get("mode", "individual"),
        subject=mail.get("subject", ""),
        body=body,
        greeting=mail.get("greeting", ""),
        greeting_fallback=mail.get("greeting_fallback", ""),
        greeting_columns=sorted(placeholders(mail.get("greeting", ""))),
        email_column=raw["columns"]["email"],
        sample_columns=_sample_columns(raw, mail.get("subject", "") + "\n" + body),
        list_rows=rows,
        list_error=list_error,
        columns=columns,
        attachment=attachment.name if attachment else None,
        attachment_note=ATTACHMENT_MISSING if attachment and not attachment_exists else None,
        attachment_mb=round(attachment.stat().st_size / 1024 / 1024, 1) if attachment_exists else 0,
        sent=sent,
        text_changed_note=TEXT_CHANGED.format(sent=sent) if _text_changed_since_send(folder) else None,
    )


def list_path(mailings: Path, name: str) -> Path:
    """The mailing's recipient list, for download."""
    return _existing(_list_file(_mailing_folder(mailings, name)))


def attachment_path(mailings: Path, name: str) -> Path:
    """The mailing's attachment, for download."""
    folder = _mailing_folder(mailings, name)
    return _existing(_attachment_path(folder, _read_yaml(folder / MAILING_FILE)))


def report_path(mailings: Path, name: str, filename: str) -> Path:
    """A file in the mailing's reports folder; only plain file names are accepted."""
    if Path(filename).name != filename:
        raise MailingError("Die Datei ist nicht vorhanden.")
    return _existing(_mailing_folder(mailings, name) / REPORTS / filename)


def preview(result: RunResult) -> dict[str, str] | None:
    """Recipient, subject, attachment and text of the first email of a dry run."""
    if not result.summary.get("preview"):
        return None
    message = BytesParser(policy=policy.default).parsebytes(
        Path(result.summary["preview"]).read_bytes()
    )
    recipients = message["Bcc"] or message["To"]
    attachments = [part.get_filename() for part in message.iter_attachments()]
    return {
        "to": f"{message['To']} (BCC: {recipients})" if message["Bcc"] else str(recipients),
        "subject": str(message["Subject"]),
        "attachment": ", ".join(attachments),
        "body": message.get_body(preferencelist=("plain",)).get_content(),
    }


def skipped_rows(result: RunResult) -> list[tuple[RowResult, str]]:
    """Rows the core skipped, each with the reason in German (the report keeps English)."""
    return [(row, _skip_text(row)) for row in result.rows if row.status == SKIPPED]


def _skip_text(row: RowResult) -> str:
    texts = {
        EMPTY_EMAIL: "E-Mail-Adresse fehlt",
        INVALID_EMAIL: "ungültige E-Mail-Adresse",
        DUPLICATE: f"doppelt in der Empfängerliste (zuerst in Zeile {row.detail})",
        MISSING_VALUE: f"fehlender Wert: {row.detail}",
    }
    return texts.get(row.code, row.reason)


def _problem_texts(problems: dict[str, str]) -> dict[str, str]:
    """German text for each reason returned by the core's placeholder rule."""
    reasons = {
        UNKNOWN_COLUMN: "keine Spalte mit diesem Namen in der Empfängerliste",
        NOT_IN_BCC: "bei „Eine E-Mail an alle“ nicht möglich",
    }
    return {name: reasons[reason] for name, reason in sorted(problems.items())}


def sample_list(mailings: Path, name: str) -> bytes:
    """An empty .xlsx with the columns this mailing needs, as a starting point."""
    columns = open_mailing(mailings, name).sample_columns
    workbook = Workbook()
    workbook.active.title = "Empfänger"
    workbook.active.append(columns)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def check_placeholders(mailings: Path, name: str, mode: str, subject: str, body: str) -> dict[str, str]:
    """Placeholders that cannot be filled with the current list, mapped to the core's reason code."""
    folder = _mailing_folder(mailings, name)
    mail = _read_yaml(folder / MAILING_FILE)["mail"]
    columns = _read_list(folder)[0] if _list_file(folder) else []
    return placeholder_problems(subject + "\n" + body, columns, mode, mail.get("greeting", ""))


def placeholder_status(
    mailings: Path, name: str, mode: str, subject: str, body: str
) -> list[tuple[str, str | None]]:
    """For the live check: each placeholder in use, plus those the greeting needs,
    with its problem in German or None. Empty while no list is uploaded."""
    if not _list_file(_mailing_folder(mailings, name)):
        return []
    try:
        problems = _problem_texts(check_placeholders(mailings, name, mode, subject, body))
    except MailingError:  # unreadable list; the edit page shows why
        return []
    used = placeholders(subject + "\n" + body) - {GREETING}
    return [(p, problems.get(p)) for p in sorted(used | set(problems))]


# ---------- changing ----------

def create_mailing(templates: Path, mailings: Path, template: str, name: str) -> str:
    """New mailing folder with mailing.yaml and text.txt copied from the template."""
    # Only names offered in the form: the value comes from the browser and must not
    # become a path elsewhere (e.g. "..\\x" or a network share with its own SMTP server).
    if template not in {t.name for t in list_templates(templates)}:
        raise MailingError("Diese Vorlage gibt es nicht.")
    name = _valid_name(name)
    folder = mailings / name
    if folder.exists():
        raise MailingError(f"Ein Mailing „{name}“ gibt es schon.")
    source = templates / template
    raw = _read_yaml(source / TEMPLATE_FILE)
    raw["mail"]["template"] = TEXT_FILE
    raw["mail"].pop("attachment", None)
    raw.setdefault("input", {}).pop("file", None)
    raw["output_dir"] = REPORTS
    raw["send_log"] = SEND_LOG
    folder.mkdir(parents=True)
    _write_yaml(folder / MAILING_FILE, raw)
    _write_text(folder, _read_text(source / TEXT_FILE))
    return name


def save_mailing(mailings: Path, name: str, mode: str, subject: str, body: str) -> None:
    if mode not in MODES:
        raise MailingError("Unbekannte Versandart.")
    folder = _mailing_folder(mailings, name)
    raw = _read_yaml(folder / MAILING_FILE)
    raw["mail"]["mode"] = mode
    raw["mail"]["subject"] = subject.strip()
    _write_yaml(folder / MAILING_FILE, raw)
    _write_text(folder, body)


def save_list(mailings: Path, name: str, filename: str, data: bytes) -> list[str]:
    """Store a new recipient list. Returns the columns the text uses but the list lacks."""
    suffix = Path(filename).suffix.lower()
    if suffix not in LIST_TYPES:
        raise MailingError(
            f"„{filename}“ ist keine Empfängerliste. Bitte eine Excel- (.xlsx) oder CSV-Datei hochladen."
        )
    folder = _mailing_folder(mailings, name)
    raw = _read_yaml(folder / MAILING_FILE)
    old = _list_file(folder)
    new = folder / (LIST_NAME + suffix)
    # Write under a temporary name first, so an unreadable file never replaces a good one.
    temporary = folder / ("upload" + suffix)
    temporary.write_bytes(data)
    try:
        _read_list(folder, temporary)
        if old:
            old.unlink()
        temporary.replace(new)
    finally:
        temporary.unlink(missing_ok=True)
    raw["input"]["file"] = new.name
    _write_yaml(folder / MAILING_FILE, raw)

    mail = raw["mail"]
    body = _without_greeting(_read_text(folder / TEXT_FILE))
    problems = check_placeholders(mailings, name, mail.get("mode", "individual"), mail.get("subject", ""), body)
    return sorted(p for p, reason in problems.items() if reason == UNKNOWN_COLUMN)


def save_attachment(mailings: Path, name: str, filename: str, data: bytes) -> None:
    filename = Path(filename).name
    suffix = Path(filename).suffix.lower()
    if suffix not in ATTACHMENT_TYPES:
        raise MailingError(
            f"Dateien vom Typ {suffix or '(ohne Endung)'} können nicht angehängt werden. "
            f"Erlaubt: {', '.join(ATTACHMENT_TYPES)}."
        )
    if len(data) > MAX_ATTACHMENT_MB * 1024 * 1024:
        raise MailingError(
            f"Der Anhang ist größer als {MAX_ATTACHMENT_MB} MB. "
            "Bitte verkleinern oder einen Link in den Text schreiben."
        )
    if filename.lower() in RESERVED_FILES:
        raise MailingError(f"Der Dateiname „{filename}“ ist reserviert. Bitte die Datei umbenennen.")
    remove_attachment(mailings, name)
    folder = _mailing_folder(mailings, name)
    (folder / filename).write_bytes(data)
    raw = _read_yaml(folder / MAILING_FILE)
    raw["mail"]["attachment"] = filename
    _write_yaml(folder / MAILING_FILE, raw)


def remove_attachment(mailings: Path, name: str) -> None:
    folder = _mailing_folder(mailings, name)
    raw = _read_yaml(folder / MAILING_FILE)
    attachment = _attachment_path(folder, raw)
    if attachment:
        attachment.unlink(missing_ok=True)
        del raw["mail"]["attachment"]
        _write_yaml(folder / MAILING_FILE, raw)


def rename_mailing(mailings: Path, name: str, new_name: str) -> str:
    folder = _mailing_folder(mailings, name)
    new_name = _valid_name(new_name)
    target = mailings / new_name
    # On Windows "kundentag" and "Kundentag" are the same folder: a case-only change is allowed.
    if target.exists() and not target.samefile(folder):
        raise MailingError(f"Ein Mailing „{new_name}“ gibt es schon.")
    with _not_busy(folder, "Das Mailing wird gerade gesendet und kann nicht umbenannt werden."):
        try:
            folder.rename(target)
        except PermissionError as exc:
            raise MailingError(
                "Das Mailing kann gerade nicht umbenannt werden, weil eine seiner Dateien "
                "geöffnet ist, z. B. in Excel."
            ) from exc
    return new_name


# ---------- check and send ----------

def dry_run(mailings: Path, name: str) -> tuple[RunResult, str]:
    """Run the check. Returns the result and a checksum that send() requires."""
    folder = _mailing_folder(mailings, name)
    _ready_to_run(mailings, name)
    result = _run(_config(folder))
    return result, _checksum(folder)


def send(mailings: Path, name: str, checked: str, mailer: Mailer | None = None) -> RunResult:
    """Send what was checked. Refuses if anything changed since the check.

    Without a mailer, SMTP is used with SMTP_USER / SMTP_PASSWORD from the environment.
    """
    folder = _mailing_folder(mailings, name)
    with _not_busy(folder, "Das Mailing wird bereits gesendet."):
        if _checksum(folder) != checked:
            raise MailingError("Das Mailing wurde nach der Prüfung geändert. Bitte erneut prüfen.")
        config = _config(folder)
        # Read before sending: the text may be saved again while a long send runs.
        sent_text = (folder / TEXT_FILE).read_bytes()
        result = _run(config, execute=True, mailer=mailer or smtp_mailer_from_env(config.smtp))
        # Keep the text that was sent next to its report, e.g. report_..._sent.txt.
        Path(result.summary["report"]).with_suffix(".txt").write_bytes(sent_text)
    return result


def _checksum(folder: Path) -> str:
    """Fingerprint of everything a run depends on: config, text, list and attachment."""
    raw = _read_yaml(folder / MAILING_FILE)
    files = [folder / MAILING_FILE, folder / TEXT_FILE, _list_file(folder), _attachment_path(folder, raw)]
    digest = hashlib.sha256()
    for path in files:
        if path and path.is_file():
            digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()


# ---------- helpers ----------

def _ready_to_run(mailings: Path, name: str) -> None:
    """German messages for the problems a user can cause in the form.

    These are not extra rules: the core checks the same and would abort with an
    English message (subject: config.load_config, attachment: compose.load_attachment).
    """
    mailing = open_mailing(mailings, name)
    if mailing.list_error:
        raise MailingError(mailing.list_error)
    if mailing.list_rows is None:
        raise MailingError("Bitte zuerst die Empfängerliste hochladen.")
    if not mailing.subject:
        raise MailingError("Bitte einen Betreff eingeben.")
    if mailing.attachment_note:
        raise MailingError(f"Anhang „{mailing.attachment}“: {mailing.attachment_note}")
    problems = check_placeholders(mailings, name, mailing.mode, mailing.subject, mailing.body)
    if problems:
        raise MailingError(_problem_text(problems))


def _run(config: Config, **kwargs: Any) -> RunResult:
    """run() with every config error turned into a message for the form."""
    try:
        return run(config, **kwargs)
    except ConfigError as exc:
        raise MailingError(f"Fehler in den Einstellungen oder Dateien des Mailings: {exc}") from exc


def _problem_text(problems: dict[str, str]) -> str:
    return "; ".join(f"{{{name}}}: {text}" for name, text in _problem_texts(problems).items())


def _config(folder: Path) -> Config:
    try:
        config = load_config(folder / MAILING_FILE)
    except ConfigError as exc:
        raise MailingError(f"Die Einstellungen des Mailings sind fehlerhaft: {exc}") from exc
    # The report names the mailing by its folder, not by the file name "mailing".
    return replace(config, name=folder.name)


def _read_list(folder: Path, path: Path | None = None) -> tuple[list[str], int]:
    """Columns and number of rows of the recipient list.

    Uses only the input settings, so a list can be read while the rest of the
    mailing is still incomplete (e.g. no subject yet).
    """
    raw = _read_yaml(folder / MAILING_FILE)
    email_column = raw["columns"]["email"]
    try:
        headers, rows = read_rows(parse_input(raw.get("input", {}), path or _list_file(folder)))
    except ConfigError as exc:
        raise MailingError(f"Die Empfängerliste konnte nicht gelesen werden: {exc}") from exc
    if email_column not in headers:
        raise MailingError(f"Die Empfängerliste hat keine Spalte „{email_column}“.")
    return headers, len(rows)


def _existing(path: Path | None) -> Path:
    if path is None or not path.is_file():
        raise MailingError("Die Datei ist nicht vorhanden.")
    return path


def _attachment_path(folder: Path, raw: dict[str, Any]) -> Path | None:
    """Where the attachment named in mailing.yaml lives; None if none is set."""
    attachment = raw["mail"].get("attachment")
    return folder / attachment if attachment else None


def _list_file(folder: Path) -> Path | None:
    for suffix in LIST_TYPES:
        if (folder / (LIST_NAME + suffix)).is_file():
            return folder / (LIST_NAME + suffix)
    return None


def _sample_columns(raw: dict[str, Any], text: str) -> list[str]:
    """Email column, then the greeting's columns, then the ones used in subject and body."""
    email = raw["columns"]["email"]
    greeting = sorted(placeholders(raw["mail"].get("greeting", "")))
    used = sorted(placeholders(text) - {GREETING})
    return list(dict.fromkeys([email, *greeting, *used]))


def _status(folder: Path) -> str:
    sent = len(read_sent(folder / SEND_LOG))
    if sent:
        return f"an {sent} Empfänger gesendet"
    if not _list_file(folder):
        return "angelegt, noch keine Empfängerliste"
    if any((folder / REPORTS).glob("*_dryrun.xlsx")):
        return "geprüft, noch nicht gesendet"
    return "Empfängerliste hochgeladen"


def _text_changed_since_send(folder: Path) -> bool:
    sent_texts = sorted((folder / REPORTS).glob("*_sent.txt"))
    if not sent_texts:
        return False
    return sent_texts[-1].read_bytes() != (folder / TEXT_FILE).read_bytes()


def _valid_name(name: str) -> str:
    name = name.strip()
    if not name:
        raise MailingError("Bitte einen Namen eingeben.")
    forbidden = [c for c in FORBIDDEN_CHARACTERS if c in name]
    if forbidden:
        raise MailingError(f"Der Name darf diese Zeichen nicht enthalten: {' '.join(forbidden)}")
    if name.endswith(".") or name.upper() in WINDOWS_RESERVED:
        raise MailingError(f"„{name}“ ist als Name nicht möglich.")
    return name


def _mailing_folder(mailings: Path, name: str) -> Path:
    folder = mailings / name
    if not (folder / MAILING_FILE).is_file():
        raise UnknownMailing(f"Das Mailing „{name}“ gibt es nicht.")
    return folder


@contextlib.contextmanager
def _not_busy(folder: Path, message: str) -> Iterator[None]:
    key = str(folder.resolve()).lower()
    with _busy_lock:
        if key in _busy:
            raise MailingError(message)
        _busy.add(key)
    try:
        yield
    finally:
        with _busy_lock:
            _busy.discard(key)


def _without_greeting(text: str) -> str:
    first, _, rest = text.partition("\n")
    return rest.lstrip("\n") if first.strip() == GREETING_LINE else text


def _write_text(folder: Path, body: str) -> None:
    body = body.replace("\r\n", "\n").strip("\n")
    (folder / TEXT_FILE).write_text(f"{GREETING_LINE}\n\n{body}\n", encoding="utf-8")


def _subfolders(path: Path) -> list[Path]:
    return sorted(p for p in path.iterdir() if p.is_dir()) if path.is_dir() else []


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig") if path.is_file() else ""


def _read_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _write_yaml(path: Path, raw: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(raw, allow_unicode=True, sort_keys=False), encoding="utf-8")

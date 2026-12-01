"""Mailing folders of the web form, without Flask: examples/web as the mailings folder."""

from __future__ import annotations

import io
import shutil

import pytest
import yaml
from openpyxl import load_workbook

from mail_merge.adapters.smtp import SmtpMailer
from mail_merge.config import load_config
from mail_merge.web import mailing as m

from conftest import EXAMPLES

CSV_WITHOUT_FIRMA = "E-Mail;Name\nanna@example.com;Anna\n".encode("utf-8-sig")


@pytest.fixture
def templates(tmp_path):
    """Templates in one place (e.g. where only the administrator has access) ..."""
    target = tmp_path / "admin" / "templates"
    shutil.copytree(EXAMPLES / "web" / "templates", target)
    return target


@pytest.fixture
def mailings(tmp_path):
    """... and mailings in another (e.g. a share the end users can open)."""
    target = tmp_path / "share" / "mailings"
    target.mkdir(parents=True)
    return target


@pytest.fixture
def kundentag(templates, mailings):
    """Mailing "Kundentag 2026" with the example list uploaded."""
    m.create_mailing(templates, mailings, "Kundentag", "Kundentag 2026")
    m.save_list(mailings, "Kundentag 2026", "liste.xlsx", (EXAMPLES / "recipients.xlsx").read_bytes())
    return "Kundentag 2026"


def _use_test_server(mailings, name, port):
    path = mailings / name / "mailing.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["smtp"].update(host="127.0.0.1", port=port, pause_seconds=0)
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")


def _mailer(mailings, name):
    config = load_config(mailings / name / "mailing.yaml")
    return SmtpMailer(config.smtp, None, None)


def test_templates_are_listed(templates):
    found = {t.name: t for t in m.list_templates(templates)}
    assert set(found) == {"Kundentag", "Newsletter", "Freier Text"}
    assert found["Newsletter"].mode == "bcc"
    assert "{greeting}" not in found["Kundentag"].body


def test_new_mailing_is_a_copy_of_its_template(templates, mailings):
    m.create_mailing(templates, mailings, "Kundentag", "Kundentag 2026")
    folder = mailings / "Kundentag 2026"
    raw = yaml.safe_load((folder / "mailing.yaml").read_text(encoding="utf-8"))
    assert "file" not in raw["input"]
    assert raw["output_dir"] == "reports" and raw["send_log"] == "send_log.csv"
    assert (folder / "text.txt").read_text(encoding="utf-8").startswith("{greeting}\n\n")

    mailing = m.open_mailing(mailings, "Kundentag 2026")
    assert mailing.body.startswith("wir laden {Firma}")
    assert mailing.list_rows is None
    assert mailing.status == "angelegt, noch keine Empfängerliste"
    assert mailing.sample_columns == ["E-Mail", "Name", "Firma"]
    assert m.list_mailings(mailings) == [("Kundentag 2026", mailing.status)]


@pytest.mark.parametrize("name, message", [
    ("", "Bitte einen Namen eingeben."),
    ("Kunden/tag", "nicht enthalten: /"),
    ("CON", "nicht möglich"),
])
def test_invalid_names_are_rejected(templates, mailings, name, message):
    with pytest.raises(m.MailingError, match=message):
        m.create_mailing(templates, mailings, "Kundentag", name)


def test_duplicate_name_is_rejected(templates, mailings):
    m.create_mailing(templates, mailings, "Kundentag", "Kundentag 2026")
    with pytest.raises(m.MailingError, match="gibt es schon"):
        m.create_mailing(templates, mailings, "Newsletter", "Kundentag 2026")


def test_sample_list_has_the_needed_columns(templates, mailings):
    m.create_mailing(templates, mailings, "Kundentag", "Kundentag 2026")
    sheet = load_workbook(io.BytesIO(m.sample_list(mailings, "Kundentag 2026"))).active
    assert [cell.value for cell in sheet[1]] == ["E-Mail", "Name", "Firma"]


def test_list_upload(mailings, kundentag):
    mailing = m.open_mailing(mailings, kundentag)
    assert mailing.list_rows == 7
    assert mailing.columns == ["E-Mail", "Name", "Firma"]
    assert m.list_path(mailings, kundentag).name == "recipients.xlsx"


def test_wrong_list_type_is_rejected(mailings, kundentag):
    with pytest.raises(m.MailingError, match="keine Empfängerliste"):
        m.save_list(mailings, kundentag, "notizen.docx", b"x")


def test_new_list_reports_missing_columns_and_replaces_the_old_one(mailings, kundentag):
    missing = m.save_list(mailings, kundentag, "neu.csv", CSV_WITHOUT_FIRMA)
    assert missing == ["Firma"]
    folder = mailings / kundentag
    assert (folder / "recipients.csv").is_file()
    assert not (folder / "recipients.xlsx").exists()


def test_unreadable_list_keeps_the_old_one(mailings, kundentag):
    with pytest.raises(m.MailingError, match="keine Spalte „E-Mail“"):
        m.save_list(mailings, kundentag, "falsch.csv", "Adresse\nx@example.com\n".encode())
    assert m.open_mailing(mailings, kundentag).list_rows == 7


def test_attachment_rules(mailings, kundentag):
    with pytest.raises(m.MailingError, match="Typ .exe"):
        m.save_attachment(mailings, kundentag, "tool.exe", b"x")
    with pytest.raises(m.MailingError, match="größer als 10 MB"):
        m.save_attachment(mailings, kundentag, "gross.pdf", b"x" * (10 * 1024 * 1024 + 1))
    with pytest.raises(m.MailingError, match="reserviert"):
        m.save_attachment(mailings, kundentag, "text.txt", b"x")

    m.save_attachment(mailings, kundentag, "agenda.pdf", (EXAMPLES / "agenda.pdf").read_bytes())
    assert m.open_mailing(mailings, kundentag).attachment == "agenda.pdf"
    m.remove_attachment(mailings, kundentag)
    assert m.open_mailing(mailings, kundentag).attachment is None
    assert not (mailings / kundentag / "agenda.pdf").exists()


def test_live_check_uses_the_core_rule(mailings, kundentag):
    assert m.check_placeholders(mailings, kundentag, "individual", "Für {Firm}", "") == {
        "Firm": "unknown_column"
    }
    assert m.check_placeholders(mailings, kundentag, "bcc", "Für {Firma}", "") == {
        "Firma": "not_in_bcc"
    }


def test_check_needs_a_subject(templates, mailings):
    m.create_mailing(templates, mailings, "Freier Text", "Info")
    m.save_list(mailings, "Info", "liste.xlsx", (EXAMPLES / "recipients.xlsx").read_bytes())
    with pytest.raises(m.MailingError, match="Betreff"):
        m.dry_run(mailings, "Info")


def test_check_explains_placeholder_problems_in_german(mailings, kundentag):
    m.save_mailing(mailings, kundentag, "bcc", "Einladung für {Firma}", "Text")
    with pytest.raises(m.MailingError, match="nicht möglich"):
        m.dry_run(mailings, kundentag)


def test_check_send_and_send_again(mailings, kundentag, smtp_server):
    _use_test_server(mailings, kundentag, smtp_server.port)
    result, checked = m.dry_run(mailings, kundentag)
    assert result.summary["counts"]["would_send"] == 4
    assert m.open_mailing(mailings, kundentag).status == "geprüft, noch nicht gesendet"

    result = m.send(mailings, kundentag, checked, _mailer(mailings, kundentag))
    assert result.summary["counts"]["sent"] == 4
    assert len(smtp_server.handler.envelopes) == 4
    reports = mailings / kundentag / "reports"
    assert len(list(reports.glob("*_sent.txt"))) == 1
    assert m.open_mailing(mailings, kundentag).status == "an 4 Empfänger gesendet"

    result, _ = m.dry_run(mailings, kundentag)
    assert result.summary["counts"]["already_sent"] == 4
    assert result.summary["counts"]["would_send"] == 0


def test_send_refuses_changes_after_the_check(mailings, kundentag, smtp_server):
    _use_test_server(mailings, kundentag, smtp_server.port)
    _, checked = m.dry_run(mailings, kundentag)
    m.save_mailing(mailings, kundentag, "individual", "Neuer Betreff für {Firma}", "Text")
    with pytest.raises(m.MailingError, match="nach der Prüfung geändert"):
        m.send(mailings, kundentag, checked, _mailer(mailings, kundentag))
    assert smtp_server.handler.envelopes == []


def test_text_change_after_sending_is_noticed(mailings, kundentag, smtp_server):
    _use_test_server(mailings, kundentag, smtp_server.port)
    _, checked = m.dry_run(mailings, kundentag)
    m.send(mailings, kundentag, checked, _mailer(mailings, kundentag))
    assert m.open_mailing(mailings, kundentag).text_changed_note is None

    mailing = m.open_mailing(mailings, kundentag)
    m.save_mailing(mailings, kundentag, mailing.mode, mailing.subject, mailing.body + "\nNeu.")
    assert "frühere Fassung" in m.open_mailing(mailings, kundentag).text_changed_note


def test_rename(templates, mailings, kundentag):
    assert m.rename_mailing(mailings, kundentag, "Kundentag Mai 2026") == "Kundentag Mai 2026"
    assert [name for name, _ in m.list_mailings(mailings)] == ["Kundentag Mai 2026"]
    # Changing only upper/lower case is allowed although Windows sees the same folder.
    m.rename_mailing(mailings, "Kundentag Mai 2026", "kundentag mai 2026")

    m.create_mailing(templates, mailings, "Newsletter", "Newsletter Juni")
    with pytest.raises(m.MailingError, match="gibt es schon"):
        m.rename_mailing(mailings, "Newsletter Juni", "kundentag mai 2026")


def test_mailing_yaml_runs_with_the_cli(mailings, kundentag):
    """mailing.yaml is a normal config: relative paths, text with greeting line."""
    config = load_config(mailings / kundentag / "mailing.yaml")
    assert config.input.file.name == "recipients.xlsx"
    assert config.mail.template.read_text(encoding="utf-8").startswith("{greeting}")


def test_missing_attachment_file_is_reported_not_crashed(mailings, kundentag):
    m.save_attachment(mailings, kundentag, "agenda.pdf", (EXAMPLES / "agenda.pdf").read_bytes())
    (mailings / kundentag / "agenda.pdf").unlink()  # e.g. deleted by hand in the folder
    mailing = m.open_mailing(mailings, kundentag)
    assert mailing.attachment == "agenda.pdf" and mailing.attachment_note == m.ATTACHMENT_MISSING
    with pytest.raises(m.MailingError, match="fehlt im Ordner"):
        m.dry_run(mailings, kundentag)


def test_core_config_errors_become_mailing_errors(mailings, kundentag):
    """Whatever the core rejects while running ends up as a message, never as a crash."""
    path = mailings / kundentag / "mailing.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["mail"]["template"] = "fehlt.txt"
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")
    with pytest.raises(m.MailingError, match="Fehler in den Einstellungen oder Dateien"):
        m.dry_run(mailings, kundentag)


def test_broken_xlsx_upload_is_rejected_and_leaves_nothing_behind(mailings, kundentag):
    with pytest.raises(m.MailingError, match="password-protected"):
        m.save_list(mailings, kundentag, "geschuetzt.xlsx", b"no zip, e.g. encrypted")
    folder = mailings / kundentag
    assert not (folder / "upload.xlsx").exists()
    assert m.open_mailing(mailings, kundentag).list_rows == 7  # old list kept


def test_unreadable_list_in_the_folder_keeps_the_mailing_usable(mailings, kundentag):
    # e.g. someone renamed the email column while editing the list on the share
    (mailings / kundentag / "recipients.xlsx").unlink()
    (mailings / kundentag / "recipients.csv").write_text("Adresse\nx@example.com\n", encoding="utf-8")
    mailing = m.open_mailing(mailings, kundentag)
    assert mailing.list_rows is None and "keine Spalte" in mailing.list_error
    assert m.placeholder_status(mailings, kundentag, "individual", "{Firma}", "") == []
    with pytest.raises(m.MailingError, match="keine Spalte"):
        m.dry_run(mailings, kundentag)


def test_live_check_is_empty_without_a_list(templates, mailings):
    m.create_mailing(templates, mailings, "Kundentag", "Ohne Liste")
    assert m.placeholder_status(mailings, "Ohne Liste", "individual", "{Firma}", "") == []


def test_no_second_send_or_rename_while_sending(mailings, kundentag, monkeypatch):
    monkeypatch.setattr(m, "_busy", {str((mailings / kundentag).resolve()).lower()})
    _, checked = m.dry_run(mailings, kundentag)
    with pytest.raises(m.MailingError, match="bereits gesendet"):
        m.send(mailings, kundentag, checked)
    with pytest.raises(m.MailingError, match="gerade gesendet"):
        m.rename_mailing(mailings, kundentag, "Anders")


@pytest.mark.parametrize("template", ["..", "../templates/Kundentag", "..\\x", "/etc", "\\\\server\\share\\t"])
def test_only_offered_templates_can_be_used(templates, mailings, template):
    with pytest.raises(m.MailingError, match="Vorlage gibt es nicht"):
        m.create_mailing(templates, mailings, template, "Versuch")
    assert not (mailings / "Versuch").exists()

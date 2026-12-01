"""The web form through Flask's test client: pages, uploads, check and send."""

from __future__ import annotations

import io
import re
import shutil

import pytest
import yaml

from mail_merge.web.app import create_app, main

from conftest import EXAMPLES

NAME = "Kundentag 2026"
URL = "/m/Kundentag%202026"


@pytest.fixture
def folders(tmp_path):
    templates = tmp_path / "templates"
    shutil.copytree(EXAMPLES / "web" / "templates", templates)
    return templates, tmp_path / "mailings"


@pytest.fixture
def client(folders, monkeypatch):
    monkeypatch.delenv("SMTP_USER", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    return create_app(*folders).test_client()


@pytest.fixture
def with_list(client):
    """Mailing "Kundentag 2026" with the example list uploaded."""
    client.post("/", data={"template": "Kundentag", "name": NAME})
    upload(client, "list", "liste.xlsx", (EXAMPLES / "recipients.xlsx").read_bytes())
    return client


def upload(client, field, filename, data):
    return client.post(URL, data={"action": field, field: (io.BytesIO(data), filename)},
                       content_type="multipart/form-data", follow_redirects=True)


def text(response):
    return response.get_data(as_text=True)


def form(**fields):
    return {"mode": "individual", "subject": "Einladung zum Kundentag für {Firma}",
            "body": "wir laden {Firma} herzlich ein.", **fields}


def test_start_page_lists_templates(client):
    page = text(client.get("/"))
    for template in ("Kundentag", "Newsletter", "Freier Text"):
        assert f'<option value="{template}">' in page


def test_create_opens_the_edit_page(client):
    response = client.post("/", data={"template": "Kundentag", "name": NAME}, follow_redirects=True)
    page = text(response)
    assert "<h1>Kundentag 2026</h1>" in page
    assert "Bitte zuerst die Empfängerliste hochladen" in page
    assert "Spalten: E-Mail, Name, Firma" in page


def test_invalid_name_is_shown_on_the_start_page(client):
    response = client.post("/", data={"template": "Kundentag", "name": "A/B"})
    assert response.status_code == 400
    assert "nicht enthalten: /" in text(response)


def test_list_upload_enables_the_text(with_list):
    page = text(with_list.get(URL))
    assert "Aktuelle Empfängerliste (7 Zeilen)" in page
    assert "<fieldset >" in page
    assert 'data-placeholder="{Firma}"' in page


def test_wrong_upload_shows_the_reason(with_list):
    response = upload(with_list, "list", "notizen.docx", b"x")
    assert response.status_code == 400
    assert "keine Empfängerliste" in text(response)
    response = upload(with_list, "attachment", "tool.exe", b"x")
    assert "Typ .exe" in text(response)


def test_list_without_a_used_column_is_reported(with_list):
    response = upload(with_list, "list", "neu.csv", "E-Mail;Name\na@example.com;A\n".encode("utf-8-sig"))
    assert "fehlen in der neuen Empfängerliste" in text(response)
    assert "Firma" in text(response)


def test_live_check(with_list):
    response = with_list.post(f"{URL}/placeholders", json={
        "mode": "individual", "subject": "Für {Firm}", "body": "{Firma}"})
    assert {"name": "Firm", "problem": "keine Spalte mit diesem Namen in der Empfängerliste"} in response.json
    assert {"name": "Firma", "problem": None} in response.json


def test_check_error_stays_on_the_edit_page(with_list):
    response = with_list.post(URL, data=form(action="check", mode="bcc"))
    assert response.status_code == 400
    assert "{Firma}: bei „Eine E-Mail an alle“ nicht möglich" in text(response)


def test_check_and_send(with_list, folders, smtp_server):
    path = folders[1] / NAME / "mailing.yaml"
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    raw["smtp"].update(host="127.0.0.1", port=smtp_server.port, pause_seconds=0)
    path.write_text(yaml.safe_dump(raw, allow_unicode=True), encoding="utf-8")

    page = text(with_list.post(URL, data=form(action="check")))
    assert "Freigeben und 4 E-Mails senden" in page
    assert "max.mustermann@firma" in page  # skipped row is listed ...
    assert "ungültige E-Mail-Adresse" in page  # ... with the reason in German
    assert "doppelt in der Empfängerliste (zuerst in Zeile 2)" in page
    assert "fehlender Wert: Firma" in page
    assert "Guten Tag Anna Schmidt," in page  # preview of the first email
    checked = re.search(r'name="checked" value="([0-9a-f]+)"', page).group(1)

    page = text(with_list.post(f"{URL}/send", data={"checked": checked}))
    assert "4 Empfänger angeschrieben" in page
    assert len(smtp_server.handler.envelopes) == 4

    report = re.search(r'/reports/([^"]+)"', page).group(1)
    assert with_list.get(f"{URL}/reports/{report}").status_code == 200


def test_send_refuses_changes_after_the_check(with_list):
    page = text(with_list.post(URL, data=form(action="check")))
    checked = re.search(r'name="checked" value="([0-9a-f]+)"', page).group(1)
    with_list.post(URL, data=form(action="save", subject="Geändert für {Firma}"))
    response = with_list.post(f"{URL}/send", data={"checked": checked})
    assert response.status_code == 409
    assert "nach der Prüfung geändert" in text(response)


def test_rename(with_list):
    response = with_list.post(URL, data={"action": "rename", "new_name": "Kundentag Mai"},
                              follow_redirects=True)
    assert "<h1>Kundentag Mai</h1>" in text(response)


def test_downloads(with_list):
    assert with_list.get(f"{URL}/sample.xlsx").status_code == 200
    assert with_list.get(f"{URL}/list").status_code == 200
    response = with_list.get(f"{URL}/attachment")  # no attachment: message on the edit page
    assert response.status_code == 404 and "nicht vorhanden" in text(response)


def test_unknown_mailing_shows_the_start_page(client):
    response = client.get("/m/Gibt%20es%20nicht")
    assert response.status_code == 404
    assert "gibt es nicht" in text(response)


@pytest.fixture
def started(monkeypatch):
    """Run main() without starting a server; returns what create_app and run got."""
    calls = {}
    import mail_merge.web.app as web_app

    class FakeApp:
        def run(self, host, port):
            calls.update(host=host, port=port)

    def fake_create_app(templates, mailings, trusted_hosts):
        calls.update(templates=templates, mailings=mailings, trusted_hosts=trusted_hosts)
        return FakeApp()

    monkeypatch.setattr(web_app, "create_app", fake_create_app)
    return calls


def test_start_with_setup_folder(tmp_path, started):
    (tmp_path / "templates").mkdir()
    main(["--setup", str(tmp_path)])
    assert started == {"templates": tmp_path / "templates", "mailings": tmp_path / "mailings",
                       "trusted_hosts": ["127.0.0.1", "localhost"], "host": "127.0.0.1", "port": 8000}


def test_single_folder_overrides_setup(tmp_path, started):
    (tmp_path / "templates").mkdir()
    main(["--setup", str(tmp_path), "--mailings", str(tmp_path / "share"), "--port", "8080"])
    assert started["templates"] == tmp_path / "templates"
    assert started["mailings"] == tmp_path / "share"
    assert started["port"] == 8080


@pytest.mark.parametrize("args", [[], ["--templates", "x"], ["--setup", "does-not-exist"]])
def test_start_needs_existing_folders(args, started):
    with pytest.raises(SystemExit) as exc:
        main(args)
    assert exc.value.code == 2


def test_missing_attachment_shows_a_message(with_list, folders):
    upload(with_list, "attachment", "agenda.pdf", (EXAMPLES / "agenda.pdf").read_bytes())
    (folders[1] / NAME / "agenda.pdf").unlink()
    assert "Die Datei fehlt im Ordner des Mailings" in text(with_list.get(URL))
    response = with_list.post(URL, data=form(action="check"))
    assert response.status_code == 400
    assert "Die Prüfung kann nicht durchgeführt werden: Anhang „agenda.pdf“: Die Datei fehlt" in text(response)


def test_broken_xlsx_upload_shows_a_message(with_list):
    response = upload(with_list, "list", "geschuetzt.xlsx", b"not a workbook")
    assert response.status_code == 400
    assert "password-protected" in text(response)


def test_too_large_upload_stays_on_the_edit_page(with_list, monkeypatch):
    with_list.application.config["MAX_CONTENT_LENGTH"] = 100
    response = upload(with_list, "attachment", "gross.pdf", b"x" * 200)
    assert response.status_code == 413
    assert "<h1>Kundentag 2026</h1>" in text(response)
    assert "höchstens 10 MB" in text(response)


def test_live_check_of_a_missing_mailing_returns_json(client):
    response = client.post("/m/Gibt%20es%20nicht/placeholders",
                           json={"mode": "individual", "subject": "", "body": ""})
    assert response.status_code == 404 and "error" in response.json


@pytest.mark.parametrize("headers", [
    {"Origin": "https://evil.example"},
    {"Sec-Fetch-Site": "cross-site"},
])
def test_requests_from_foreign_websites_are_rejected(client, folders, headers):
    response = client.post("/", data={"template": "Kundentag", "name": "Fremd"}, headers=headers)
    assert response.status_code == 403
    assert "nicht vom Formular selbst" in text(response)
    assert not (folders[1] / "Fremd").exists()


def test_requests_from_the_own_page_are_accepted(client, folders):
    headers = {"Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"}
    response = client.post("/", data={"template": "Kundentag", "name": "Eigen"}, headers=headers)
    assert response.status_code == 302
    assert (folders[1] / "Eigen").is_dir()


def test_unknown_host_names_are_rejected(folders):
    client = create_app(*folders, trusted_hosts=["127.0.0.1", "localhost"]).test_client()
    assert client.get("/", headers={"Host": "localhost:8000"}).status_code == 200
    assert client.get("/", headers={"Host": "rebind.evil.example"}).status_code == 400


def test_network_start_does_not_restrict_host_names(tmp_path, started):
    (tmp_path / "templates").mkdir()
    main(["--setup", str(tmp_path), "--host", "0.0.0.0"])
    assert started["trusted_hosts"] is None

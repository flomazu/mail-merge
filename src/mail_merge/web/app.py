"""Flask app of the web form: pages and form actions only, plus the start command.

Every rule lives in mailing.py or in the core; this module turns requests into
calls and results into pages.
"""

from __future__ import annotations

import argparse
import io
import logging
from pathlib import Path

from flask import Flask, jsonify, redirect, render_template, request, send_file, url_for

from mail_merge.cli import load_env_file, setup_logging
from mail_merge.web import mailing as m

log = logging.getLogger(__name__)

# Upper limit for one request, so nobody can fill the disk; the 10 MB attachment
# rule itself is in mailing.py.
MAX_REQUEST_MB = 25


def create_app(templates: Path, mailings: Path, trusted_hosts: list[str] | None = None) -> Flask:
    """`trusted_hosts`: host names the form may be reached by; None accepts any.

    Limiting them blocks DNS rebinding, where a foreign website makes the browser
    treat the form as part of that website.
    """
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_REQUEST_MB * 1024 * 1024
    app.config["TRUSTED_HOSTS"] = trusted_hosts
    mailings.mkdir(parents=True, exist_ok=True)

    @app.before_request
    def only_own_pages():
        """Changes must come from the form's own pages, never from a foreign website (CSRF)."""
        if request.method != "POST":
            return None
        site = request.headers.get("Sec-Fetch-Site")
        origin = request.headers.get("Origin")
        cross_site = site not in (None, "same-origin", "none") or (
            origin is not None and origin.rstrip("/") != request.host_url.rstrip("/")
        )
        if cross_site:
            return start_page(error="Diese Anfrage kam nicht vom Formular selbst und wurde abgelehnt.",
                              status=403)
        return None

    def start_page(error: str | None = None, name: str = "", status: int = 200):
        page = render_template(
            "start.html",
            templates=m.list_templates(templates),
            mailings=m.list_mailings(mailings),
            error=error,
            name=name,
            forbidden_characters=m.FORBIDDEN_CHARACTERS,
        )
        return page, status

    def edit_page(name: str, error: str | None = None, notice: str | None = None,
                  where: str = "actions", status: int = 200):
        mailing = m.open_mailing(mailings, name)
        return render_template(
            "edit.html",
            mailing=mailing,
            used=m.placeholder_status(mailings, name, mailing.mode, mailing.subject, mailing.body),
            error=error,
            notice=notice,
            where=where,
            forbidden_characters=m.FORBIDDEN_CHARACTERS,
            list_types=m.LIST_TYPES,
            attachment_types=m.ATTACHMENT_TYPES,
            max_attachment_mb=m.MAX_ATTACHMENT_MB,
        ), status

    @app.errorhandler(m.UnknownMailing)
    def unknown_mailing(exc: m.UnknownMailing):
        return start_page(error=str(exc), status=404)

    @app.errorhandler(m.MailingError)
    def mailing_error(exc: m.MailingError):
        """Any other problem on a mailing page (e.g. a download that is gone): show it there."""
        return edit_page(request.view_args["name"], error=str(exc), status=404)

    @app.errorhandler(413)
    def too_large(_exc):
        error = f"Die Datei ist zu groß. Anhänge dürfen höchstens {m.MAX_ATTACHMENT_MB} MB groß sein."
        if request.view_args and "name" in request.view_args:
            return edit_page(request.view_args["name"], error=error, status=413)
        return start_page(error=error, status=413)

    @app.get("/")
    def start():
        return start_page()

    @app.post("/")
    def create():
        try:
            name = m.create_mailing(templates, mailings, request.form["template"], request.form["name"])
        except m.MailingError as exc:
            return start_page(error=str(exc), name=request.form["name"], status=400)
        return redirect(url_for("edit", name=name))

    @app.get("/m/<name>")
    def edit(name: str):
        return edit_page(name, notice=request.args.get("notice"), where=request.args.get("where", "actions"))

    @app.post("/m/<name>")
    def edit_action(name: str):
        """One form: text fields are saved first, then the chosen action runs."""
        form, files = request.form, request.files
        action = form.get("action", "save")
        where = {"list": "list", "attachment": "attachment", "remove_attachment": "attachment",
                 "rename": "title"}.get(action, "actions")
        try:
            # The text fields are only sent once a recipient list exists.
            if "subject" in form:
                m.save_mailing(mailings, name, form["mode"], form["subject"], form["body"])
            notice = "Gespeichert."
            if action == "list":
                upload = files["list"]
                missing = m.save_list(mailings, name, upload.filename, upload.read())
                notice = "Empfängerliste hochgeladen."
                if missing:
                    notice += (" Diese Spalten fehlen in der neuen Empfängerliste, werden aber im Text "
                               f"verwendet: {', '.join(missing)}.")
            elif action == "attachment":
                upload = files["attachment"]
                m.save_attachment(mailings, name, upload.filename, upload.read())
                notice = "Anhang gespeichert."
            elif action == "remove_attachment":
                m.remove_attachment(mailings, name)
                notice = "Anhang entfernt."
            elif action == "rename":
                name = m.rename_mailing(mailings, name, form["new_name"])
                notice = "Umbenannt."
            elif action == "check":
                result, checked = m.dry_run(mailings, name)
                return render_template(
                    "check.html",
                    mailing=m.open_mailing(mailings, name),
                    result=result,
                    skipped=m.skipped_rows(result),
                    preview=m.preview(result),
                    checked=checked,
                    report_name=Path(result.summary["report"]).name,
                )
        except m.MailingError as exc:
            error = f"Die Prüfung kann nicht durchgeführt werden: {exc}" if action == "check" else str(exc)
            return edit_page(name, error=error, where=where, status=400)
        return redirect(url_for("edit", name=name, notice=notice, where=where))

    @app.post("/m/<name>/send")
    def send(name: str):
        try:
            result = m.send(mailings, name, request.form["checked"])
        except m.MailingError as exc:
            return edit_page(name, error=str(exc), status=409)
        except Exception as exc:  # technical, e.g. mail server unreachable
            log.exception("Sending %s failed", name)
            return edit_page(name, error=f"Der Versand ist fehlgeschlagen: {exc}", status=500)
        return render_template("done.html", mailing=m.open_mailing(mailings, name), result=result,
                               report_name=Path(result.summary["report"]).name)

    @app.post("/m/<name>/placeholders")
    def live_check(name: str):
        data = request.get_json()
        try:
            status = m.placeholder_status(mailings, name, data["mode"], data["subject"], data["body"])
        except m.MailingError as exc:  # e.g. renamed in another tab; the page ignores it
            return jsonify({"error": str(exc)}), 404
        return jsonify([{"name": p, "problem": problem} for p, problem in status])

    @app.get("/m/<name>/sample.xlsx")
    def sample(name: str):
        return send_file(io.BytesIO(m.sample_list(mailings, name)), as_attachment=True,
                         download_name=f"Empfängerliste {name}.xlsx")

    @app.get("/m/<name>/list")
    def download_list(name: str):
        return send_file(m.list_path(mailings, name), as_attachment=True)

    @app.get("/m/<name>/attachment")
    def download_attachment(name: str):
        return send_file(m.attachment_path(mailings, name), as_attachment=True)

    @app.get("/m/<name>/reports/<filename>")
    def report(name: str, filename: str):
        return send_file(m.report_path(mailings, name, filename), as_attachment=True)

    return app


def main(argv: list[str] | None = None) -> None:
    """Start the form: `mail-merge-web --setup <folder>` or `--templates ... --mailings ...`."""
    args = _parser().parse_args(argv)
    setup_logging()
    if args.env_file:
        load_env_file(Path(args.env_file))
    templates, mailings = _folders(args)
    log.info("Templates: %s", templates.resolve())
    log.info("Mailings:  %s", mailings.resolve())
    log.info("Form: http://%s:%d", args.host, args.port)
    # On this machine only, the form answers only to its local names. On other hosts
    # the name users type is not known here, so it is not restricted.
    local = args.host in ("127.0.0.1", "localhost")
    trusted_hosts = ["127.0.0.1", "localhost"] if local else None
    create_app(templates, mailings, trusted_hosts).run(host=args.host, port=args.port)


def _folders(args: argparse.Namespace) -> tuple[Path, Path]:
    """--templates / --mailings win over the folders inside --setup."""
    setup = Path(args.setup) if args.setup else None
    templates = Path(args.templates) if args.templates else setup and setup / "templates"
    mailings = Path(args.mailings) if args.mailings else setup and setup / "mailings"
    if templates is None or mailings is None:
        _parser().error("give --setup, or both --templates and --mailings")
    if not templates.is_dir():
        _parser().error(f"templates folder not found: {templates}")
    return templates, mailings


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mail-merge-web",
        description="Web form for mail-merge. Run it on your own machine or in a trusted "
        "internal network only: no login, no HTTPS.",
    )
    parser.add_argument("--setup", help="folder containing templates/ and mailings/")
    parser.add_argument("--templates", help="folder with the mailing templates (overrides --setup)")
    parser.add_argument("--mailings", help="folder for the mailings (overrides --setup)")
    parser.add_argument("--host", default="127.0.0.1",
                        help="address to listen on (default 127.0.0.1 = this machine only)")
    parser.add_argument("--port", type=int, default=8000, help="port (default 8000)")
    parser.add_argument("--env-file", help="file with SMTP_USER/SMTP_PASSWORD (optional)")
    return parser

# SPEC: mail-merge (v1)

## Goal
Send one prepared email text to all recipients in an Excel/CSV list, without copying addresses or text by hand.

## Input
- Recipient list: .xlsx or .csv.
  Required: one column with email addresses.
  Any other column can be used as a placeholder in subject and body, e.g. {Company}.
- Body template: .txt or .docx with placeholders, e.g. `template.docx`.
  From .docx only the text is used in v1 (no formatting).
- Config (YAML): input file, sheet, column mapping, subject, template path, mode, attachment, SMTP settings (without password), path of the send log, output folder.
- CSV: delimiter and encoding come from the config (defaults `;` and `utf-8-sig`, matching a German Excel export).

## Modes
- `individual` (default): one email per recipient, placeholders filled per row.
- `bcc`: one email with all recipients in BCC.
  The visible To address is configurable (default: the sender's own address).
  No per-row placeholders; the fallback greeting is used.
  Split into several emails if the number of recipients exceeds `bcc_batch_size` (configurable).
  If subject or body contain any placeholder other than `{greeting}`, the run aborts before sending (exit 2) with a clear message.

## Greeting
The list needs no salutation column.
The greeting is built from a pattern in the config, e.g. `greeting: "Guten Tag {Name},"` and `greeting_fallback: "Sehr geehrte Damen und Herren,"`.
Subject and body use the reserved placeholder `{greeting}`.
If any value used in the pattern is empty, the fallback is used and the email is still sent.

## Pre-check (before anything is sent)
Skip and report rows with: invalid email format, duplicate address within the list, missing values for placeholders used in subject or body.
A column is only required if its placeholder appears in subject or body (the greeting pattern is exempt, see Greeting).

## Attachment
Optional: one file attached to every email (path in config).

## Adapter (v1)
SMTP.
Config: host, port, security (`starttls` | `ssl` | `none`), sender address and name.
Credentials via environment variables `SMTP_USER` and `SMTP_PASSWORD` (both optional, e.g. for a local test server), optionally loaded from a local `.env` file (listed in .gitignore; `.env.example` in the repo; read without an extra dependency).
Configurable pause between emails.

## Dry run and execution
- Default: dry run.
  Nothing is sent.
  - Terminal: short summary (counts, first few recipients, skipped rows).
  - Report: every recipient with the greeting used and the final subject (placeholders filled in).
    File name ends in `_dryrun` (or `_sent` with `--execute`); the mode is also stated at the top of the sheet.
  - Preview: the first email as an .eml file in the output folder, which opens in any mail program as a normal email view.
- `--execute` sends.

## No double sending
Write a send log (CSV, one per config): only successfully sent emails, with address and timestamp.
Each address is written right after the server accepted it, so an interrupted run can be resumed.
On start, skip addresses already in the log (status `already_sent`, not an error).
Failed emails, and addresses the server refused in a BCC batch, are not logged; they appear as `failed` in the report and are retried on the next run.
Duplicates within one list are handled by the pre-check.

## Output
All files go to the configured output folder (`output_dir`, overridable with `--output-dir`).
Report (.xlsx, timestamped: sent / skipped + reason), send log, JSON summary with `--json`, exit codes as defined in CLAUDE.md.
Exit code 1 if any row was skipped by the pre-check or failed to send; `already_sent` is not an error.
Exit code 1 means "completed with notes", not failure; the README says so for callers such as n8n.
The JSON summary carries `"schema_version": 1`, increased on changes that break readers; the README lists its fields.

## Runtime
Python 3.11 or newer for pip installs.
The Docker image uses Python 3.14.

## Web form (optional, v1.1)
A browser form for end users on top of the same core (`run.run`); no second implementation of any rule.
Optional extra `mail-merge[web]` (Flask), started with `mail-merge-web --templates <folder> --mailings <folder> [--host 127.0.0.1] [--port 8000]`.
`--setup <folder>` is a shortcut for `<folder>/templates` and `<folder>/mailings`; `--templates` or `--mailings` given as well override that part.
The form logs both folders it uses at start.
Docker: target `web` in the same Dockerfile; `compose.yaml` runs it with both folders mounted and the port bound to 127.0.0.1.
Credentials come from environment variables; a `.env` file only via `--env-file`.

Two folders, which may lie in different places (e.g. templates where only the administrator has access, mailings on a share the end users can open):
```
<templates>/<name>/template.yaml + text.txt
<mailings>/<name>/mailing.yaml + text.txt + recipient list + attachment
                 + send_log.csv + reports/
```
- A template is a normal config without input file and attachment; its text has no `{greeting}` line.
  The folder name is the template's name.
- A mailing is created from a template.
  The folder name is the mailing's name (characters not allowed in Windows folder names are rejected with a clear message); it can be renamed in the form.
  `mailing.yaml` uses relative paths only, so renaming the folder by hand is safe.
  The form writes `{greeting}` in front of the text it saves.

Pages:
1. Start: create a mailing from a template (with a preview of subject, first lines and mode) or open an existing one (list with status).
2. Edit: recipient list (download a sample with the columns the template needs, upload `.xlsx` / `.csv`, download the current one), mode, subject, text, attachment (upload, download, remove).
   The text part is disabled until a list exists.
   Placeholders = columns of the uploaded list, insertable by click; a live check marks unknown placeholders and, in bcc mode, every placeholder.
   After a new list upload, missing columns that the text uses are named.
   "Save" stores everything; "Check" saves, then runs the dry run.
   If the check cannot run, the reason is shown on this page.
3. Check result (read-only): counts, skipped rows with reason, preview of the first email, report download; "Approve and send".
4. Done: result and report.

Rules:
- Sending only what was checked: the check result carries a checksum of config, text, list and attachment; sending is refused (back to Edit, with a message) if it changed.
- One send per mailing at a time; the send log prevents duplicates as in the CLI.
- Uploads: list `.xlsx` / `.csv`; attachment `.pdf .docx .xlsx .pptx .jpg .png .txt`, at most 10 MB.
  These limits apply to the form only.
- Each send stores a copy of the text in `reports/` with the report's timestamp; if the current text differs from the last sent one, Edit and Check say so.
- The placeholder rule used by the live check and by `run.run` is one public core function.
- Runs on the own machine or a trusted internal network: no login, no HTTPS, Flask's built-in server.

## Done when
- Dry run and sending to a local test SMTP server work with the files in examples/.
- Both modes and the pre-check are covered by tests; tests pass in GitHub Actions.
- Dockerfile builds and runs the same CLI.
- README is complete.
- v1.1: the web form works end to end with the files in `examples/web/` (Flask test client and a local test SMTP server); a second Docker target `web` builds and serves the form.

## Not in v1
HTML emails, personalised attachments per recipient, Outlook or Microsoft Graph adapter, scheduling.
Web form: login, HTTPS, saving a mailing as a template.

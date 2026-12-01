# mail-merge

Send one prepared email text to every recipient in an Excel or CSV list, with placeholders like `{Firma}` filled per recipient.
Dry run by default; nothing is sent without `--execute`.
An optional web form lets end users do the same in the browser.

One of several small, independent automation building blocks for business processes, often built around Excel and Microsoft 365.
It reads files and writes files, so it can be chained with other tools (e.g. n8n or a script) without depending on them.

## Problem

An invitation, a price update or an office-closure notice has to go to 100 contacts from an Excel list.
In practice that means copying addresses and names by hand, one email at a time, or pasting everyone into one CC field by mistake.
It is slow, error-prone, and hard to tell afterwards who actually got the email.

## Before / after

| | By hand | With mail-merge |
|---|---|---|
| 100 personalised emails | ~2–3 hours of copy and paste | ~10 minutes: check the dry run, then send |
| Typos in addresses, duplicates | noticed when mails bounce | listed in the report before sending |
| "Who already got it?" | search the sent folder | send log; a re-run never sends twice |

The times are rough estimates for a list of 100 contacts.

## Quickstart

Requires Python 3.11 or newer.

```bash
pip install git+https://github.com/FloMazu/mail-merge
mail-merge --config examples/config.yaml            # dry run: report + preview.eml
mail-merge --config examples/config.yaml --execute  # send
```

To try sending without a real mail account, start a local test server first, e.g. [Mailpit](https://github.com/axllent/mailpit) (web view at http://localhost:8025):

```bash
docker run --rm -p 1025:1025 -p 8025:8025 axllent/mailpit
```

For development (`pytest` needs no mail server):

```bash
git clone https://github.com/FloMazu/mail-merge && cd mail-merge
pip install -e ".[dev]"
pytest
```

### CLI

| Flag | Meaning |
|---|---|
| `--config PATH` | YAML config (required) |
| `--execute` | actually send; without it, only a dry run |
| `--json` | print a JSON summary to stdout (logs go to stderr) |
| `--input PATH` | override `input.file` |
| `--output-dir PATH` | override `output_dir` |
| `--mode individual\|bcc` | override `mail.mode` |
| `--env-file PATH` | file with SMTP credentials (default `.env`) |

Exit codes are listed under [Using it from scripts and n8n](#using-it-from-scripts-and-n8n).

## Config

One YAML file per mailing type, reused across runs.
[config.example.yaml](config.example.yaml) explains every option; [examples/](examples/) has two working setups (individual mode with Excel, bcc mode with CSV).
Relative paths are resolved against the config file's folder.

- **Placeholders**: any column name in curly braces, e.g. `{Firma}`, in subject or body.
  A column is only required if its placeholder is used; rows with an empty value for it are skipped.
- **Greeting**: the list needs no salutation column.
  `greeting: "Guten Tag {Name},"` builds the greeting per row and the template uses `{greeting}`; if the name is empty, `greeting_fallback` is used.
- **Modes**: `individual` sends one email per recipient.
  `bcc` sends one email per batch of `bcc_batch_size` recipients in BCC, visible To `bcc_to` (default: the sender); only `{greeting}` is allowed there.

### Credentials

The SMTP user and password are read only from the environment variables `SMTP_USER` and `SMTP_PASSWORD`, never from config files, the repo or the Docker image.
A `.env` file (see [.env.example](.env.example)) is meant for local tests.
In production, let the platform inject the variables (Docker or Compose secrets, a Windows service account) or use a mail relay that needs no password, and use a dedicated account that may only send.

## Input / output

Input files are only read, never modified.

| File | When | Content |
|---|---|---|
| Recipient list (`.xlsx` / `.csv`) | input | one column with email addresses, any others as placeholders |
| Template (`.txt` / `.docx`) | input | body text with placeholders; from `.docx` only the plain text |
| Attachment | input, optional | one file attached to every email |
| `report_<timestamp>_dryrun.xlsx` / `_sent.xlsx` | every run | every row with status, reason, greeting and final subject |
| `preview.eml` | dry run | the first email; opens in Outlook or Thunderbird |
| Send log (`.csv`) | `--execute` | address and time of every sent email; the tool's memory across runs |

Statuses: `would_send` (dry run), `sent`, `skipped` (invalid format, duplicate, missing placeholder value), `already_sent` (in the send log, not an error), `failed` (send error or refused by the server).

Each address is written to the send log right after the server accepted it.
A re-run skips those addresses and retries only the failed ones, so an interrupted run can simply be started again.

### Using it from scripts and n8n

The tool never asks questions, so it can run unattended.
A calling script or workflow should check the exit code and read the JSON summary.

| Exit code | Meaning | Treat as |
|---|---|---|
| `0` | completed, every row was sent (or would be sent) | success |
| `1` | completed with notes: some rows were skipped or failed, see the report | success with warnings, **not** a failure |
| `2` | aborted (config or technical error), see `error` in the JSON | failure |

n8n treats every non-zero exit code as an error by default; allow exit code 1 explicitly.

With `--json` the summary is printed to stdout and log lines go to stderr.
Fields (`schema_version` increases when they change in a way that breaks readers):

| Field | Content |
|---|---|
| `schema_version` | `1` |
| `status`, `exit_code` | `completed` or `aborted`; exit code as above |
| `mode`, `send_mode` | `dry_run` / `execute`; `individual` / `bcc` |
| `config` | config name (file name without extension) |
| `rows`, `emails` | data rows read; emails built (in bcc mode: batches) |
| `counts` | `would_send`, `sent`, `skipped`, `already_sent`, `failed` |
| `report`, `preview`, `send_log` | file paths (`preview` is `null` with `--execute`) |
| `error` | only when aborted; then only `schema_version`, `status`, `error` and `exit_code` are present |

## Web form (optional)

A browser form for end users on top of the same core: choose a mailing template, upload the recipient list, adjust text, subject, mode and attachment, check, then approve and send.
End users never see the SMTP settings or credentials.

```bash
pip install "mail-merge[web] @ git+https://github.com/FloMazu/mail-merge"
mail-merge-web --templates examples/web/templates --mailings mailings
```

Then open http://localhost:8000.

- **Mailing templates**: one folder per template with `template.yaml` (a normal config without input file and attachment) and `text.txt` (without the `{greeting}` line).
  See [examples/web/templates/](examples/web/templates/); put the real mail server into each `template.yaml`.
- **Mailings**: the form creates one folder per mailing with its config, text, list, attachment, reports and send log.
  The two folders may lie in different places, e.g. templates where only the administrator has access and mailings on a share the end users can open.
- **Start options**: `--setup <folder>` is a shortcut for `<folder>/templates` and `<folder>/mailings`; `--host` (default `127.0.0.1`), `--port` (default `8000`), `--env-file`.
- **Start by double-click** on Windows: a `.bat` file with the command, e.g.
  `mail-merge-web --templates D:\mail-merge\templates --mailings \\server\Mailings`.
- **Docker**: `docker compose up` with [compose.yaml](compose.yaml); adjust the two folders there.

## Variants

### Docker

The image brings its own Python (`python:3.14-slim`) and the tool, nothing else.
Config, list and output come from a mounted folder, credentials from environment variables at runtime.

```bash
docker build -t mail-merge .
docker run --rm -v "$PWD/examples:/data" mail-merge --config config.yaml
docker run --rm -v "$PWD/examples:/data" --env-file .env mail-merge --config config.yaml --execute
```

`docker build --target web -t mail-merge-web .` builds the web form image instead.

- Inside a container, `localhost` is the container itself; to reach Mailpit on your machine, use `smtp.host: host.docker.internal` (on Linux also `--add-host=host.docker.internal:host-gateway`).
- The containers run as user ID 1000; on Linux, mounted folders must be writable for it (or add `--user "$(id -u):$(id -g)"`).

## Limitations

- Plain-text emails only; formatting in `.docx` templates is ignored.
- The email check only catches obvious typos; it does not verify that an address exists.
- One attachment, the same for every recipient.
- Placeholders are matched by exact column name; literal curly braces in the text are not supported.
- If the tool stops between the server accepting an email and the send log entry being written, that one email may be sent again on the next run.
- In bcc mode the visible To address does not receive a copy.
- Web form: run it on your own machine or in a trusted internal network only, never exposed to the internet.
  It has no login and no HTTPS, so anyone who can reach the page can send.
  Requests from other websites are rejected; with `--host 0.0.0.0` (and in Docker) the host names the form answers to are not restricted.
- Web form: uploads are not virus-scanned by the tool; this relies on the endpoint protection and the mail servers.
- Web form: one SMTP account for all templates.

## Possible extensions

- HTML emails
- Microsoft Graph / Outlook adapter (sign-in without a password)
- Personalised attachments per recipient
- Greeting with a salutation column ("Sehr geehrter Herr Müller")
- `{signature}` placeholder from a `mail.signature` config value
- Scheduling, hosting and triggering via n8n
- Publishing on PyPI
- Web form for production: a production WSGI server, a reverse proxy with HTTPS and a login (e.g. company SSO)
- Web form: save a mailing as a template; create a mailing as a copy of another one
- Web form: show which text version each recipient got (the text copies are already in `reports/`)
- Web form: separate SMTP accounts or servers per template
- Credentials from the operating system's credential store (`keyring`)

## Dependencies and licenses

| Package | Purpose | License |
|---|---|---|
| [PyYAML](https://pypi.org/project/PyYAML/) | read the config | MIT |
| [openpyxl](https://pypi.org/project/openpyxl/) (+ et-xmlfile) | read and write .xlsx | MIT |
| [python-docx](https://pypi.org/project/python-docx/) (+ lxml, typing_extensions) | read .docx templates | MIT / BSD-3-Clause / PSF-2.0 |
| [setuptools](https://pypi.org/project/setuptools/) | build only | MIT |
| **Web form (`web` extra)** | | |
| [Flask](https://pypi.org/project/Flask/) (+ Werkzeug, Jinja2, MarkupSafe, itsdangerous, click, blinker) | web form | BSD-3-Clause / MIT |
| **Development only** | | |
| [pytest](https://pypi.org/project/pytest/) (+ pluggy, iniconfig, packaging, Pygments, colorama) | tests | MIT / Apache-2.0 / BSD |
| [aiosmtpd](https://pypi.org/project/aiosmtpd/) (+ atpublic, attrs) | SMTP test server | Apache-2.0 / MIT |
| **Optional tool, not a Python dependency** | | |
| [Mailpit](https://github.com/axllent/mailpit) | local test mail server with web UI | MIT |

CSV, email building, SMTP, `.eml` and `.env` reading use the Python standard library.

This project is licensed under the [MIT License](LICENSE).

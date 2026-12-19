# UniMailer

A local-first Python tool for preparing and sending individualized university enquiries. It supports PDF, Excel and CSV lists, mandatory rendered-message review, exact-word send approval, local delivery logs, and a localhost dashboard.

## Requirements

- Python 3.10+
- SMTP access for the sender account
- IMAP access if you want the dashboard to sync replies

## Install on Windows

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` with your own SMTP/IMAP credentials and sender identity. For Gmail, enable 2-Step Verification and create an App Password. Use that App Password for SMTP and IMAP; never use or share your normal Google password. Keep `.env` private.

For port 587 use `SMTP_SECURITY=starttls`; for an SSL SMTP port such as 465 use `SMTP_SECURITY=ssl`. Gmail inbox sync uses IMAP and the same App Password. The dashboard binds only to `127.0.0.1`.

## Personalize before use

The included `templates/` files are generic starter examples. Replace every bracketed placeholder with accurate information about yourself, your institution, program, term, and funding before sending. Review the exact rendered messages; the software does not validate those facts for you. The dashboard's reply composer is also a generic editable starting point and requires manual tailoring to each original response.

Use only recipient lists you are authorized to contact. Confirm each institution's program eligibility, deadlines, fees, document channel, and consent requirements. Do not attach passports, national identity documents, transcripts, or financial records unless the institution specifically requires them and you have verified its submission channel.

## Recipient files

PDF lines may contain `email — university name`; numbered lines and notes such as `(3 emails)` are ignored. CSV and Excel files need an email column and may include a university/name/institution column. Email addresses are deduplicated case-insensitively. Missing names are inferred and highlighted for review. University-name edits are written to `overrides.csv`.

Put addresses that must never be contacted in `blocklist.txt`, one per line. Use `--skip-file already-contacted.csv` for a one-time skip list. Review exclusions are stored in `exclude.txt`.

## CLI

```powershell
python mailer.py --input universities.pdf --review
python mailer.py --input universities.xlsx --dry-run
python mailer.py --input universities.csv --send --limit 20
python mailer.py --input universities.pdf --send --pilot 3
python mailer.py --input universities.pdf --resume --send
python mailer.py --input universities.pdf --test-email me@example.com
```

A real send always renders and opens the review step when the current recipient/template/attachment fingerprint has no approval. The review shows counts, recipients, sample full messages, and an interactive menu; all rendered files go into `review/`. Approval requires typing the exact word `SEND`, followed by another exact `SEND` at the send gate. There is no review bypass. `--dry-run` sends nothing. `--test-email` is intended only for a mailbox you control.

`--pilot N` sends up to N approved messages and then pauses for another exact `SEND` before continuing. Ctrl+C stops the batch; progress is stored locally. Resume with `--resume --send`, which requires review and confirmation again when needed. Delivery attempts are recorded in `sent_log.sqlite3`; CSV and XLSX summaries are exported after a completed batch.

## Local dashboard

```powershell
python -m dashboard.server
```

Open `http://127.0.0.1:8765`. It shows local delivery history, rendered messages, inbox replies, reply drafts, contact details found in replies, and settings. Reply drafts are editable; they are not sent automatically. Inbox sync searches Gmail All Mail read-only for the campaign subject. Local reply, ranking, and analysis JSON files under `dashboard/data/` are intentionally excluded from Git; a fresh clone starts without your inbox or campaign data. The optional QS ranking view remains empty until you provide a local ranking dataset compatible with the application.

## Files

- `mailer.py`: CLI, review flow, approval and send orchestration
- `parser.py`: PDF, CSV and Excel parsing
- `templating.py`: Jinja rendering and review exports
- `sender.py`: SMTP composition, throttling and retries
- `storage.py`: local SQLite state and report exports
- `dashboard/`: localhost web app and read-only IMAP sync
- `templates/`: generic editable sample templates

Do not commit `.env`, recipient lists, generated reviews, inbox exports, logs, or identity documents. If an SMTP App Password is ever exposed, revoke it and create a new one.

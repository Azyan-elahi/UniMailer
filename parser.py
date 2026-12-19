"""Input parsers for university contact lists."""
from __future__ import annotations
import csv
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

EMAIL_RE = re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+", re.I)
PDF_LINE_RE = re.compile(r"^\s*\d+[.)]?\s*")
NOTE_RE = re.compile(r"\s*\((?:\d+\s+emails?|listed\s+as\b)[^)]*\)", re.I)

@dataclass
class Recipient:
    email: str
    university_name: str
    name_source: str = "fallback"
    @property
    def key(self) -> str:
        return self.email.casefold()

@dataclass
class ParseResult:
    recipients: list[Recipient]
    duplicates: int
    invalid: list[str]

def fallback_university_name(email: str) -> str:
    """Use a conservative readable domain label, or a clearly marked fallback."""
    domain = email.rsplit("@", 1)[-1].lower().split(".")
    if len(domain) < 2:
        return "your university"
    label = domain[-2]
    # Avoid presenting infrastructure or generic mail providers as university names.
    generic = {"gmail", "outlook", "hotmail", "yahoo", "icloud", "mail", "google", "student"}
    if label in generic or len(label) < 3:
        return "your university"
    words = re.sub(r"[-_]+", " ", label).strip().title()
    return f"{words} University" if words else "your university"

def _clean_name(value: str) -> str:
    value = NOTE_RE.sub("", value).strip(" \t\r\n-–—;,")
    return value.strip()

def parse_pdf(path: str | Path) -> tuple[list[tuple[str, str]], list[str]]:
    try:
        import pdfplumber
    except ImportError as exc:
        raise RuntimeError("Install dependencies with: pip install -r requirements.txt") from exc
    rows, invalid = [], []
    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            for raw in (page.extract_text() or "").splitlines():
                line = PDF_LINE_RE.sub("", raw.strip())
                line = NOTE_RE.sub("", line)
                match = EMAIL_RE.search(line)
                if not match:
                    if "@" in line:
                        invalid.append(raw.strip())
                    continue
                name = ""
                if "—" in line or "–" in line:
                    name = line.split("—" if "—" in line else "–", 1)[1]
                elif " - " in line:
                    name = line.split(" - ", 1)[1]
                rows.append((match.group(0), _clean_name(name)))
    return rows, invalid

def _column(headers: Iterable[str], terms: tuple[str, ...]) -> str | None:
    normalized = {h: re.sub(r"[^a-z]", "", h.casefold()) for h in headers}
    for term in terms:
        for original, value in normalized.items():
            if value == term:
                return original
    for term in terms:
        for original, value in normalized.items():
            if term in value:
                return original
    return None

def parse_tabular(path: str | Path) -> tuple[list[tuple[str, str]], list[str]]:
    path = Path(path)
    if path.suffix.casefold() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as handle:
            reader = csv.DictReader(handle)
            if not reader.fieldnames:
                return [], []
            email_col = _column(reader.fieldnames, ("email", "emailaddress", "mail"))
            name_col = _column(reader.fieldnames, ("university", "universityname", "name", "institution"))
            if not email_col:
                raise ValueError("Could not find an email column in the CSV header.")
            rows = [(str(row.get(email_col) or "").strip(), str(row.get(name_col) or "").strip() if name_col else "") for row in reader]
    else:
        try:
            from openpyxl import load_workbook
        except ImportError as exc:
            raise RuntimeError("Install dependencies with: pip install -r requirements.txt") from exc
        book = load_workbook(path, read_only=True, data_only=True)
        sheet = book.active
        iterator = sheet.iter_rows(values_only=True)
        headers = [str(x or "").strip() for x in next(iterator, ())]
        email_col = _column(headers, ("email", "emailaddress", "mail"))
        name_col = _column(headers, ("university", "universityname", "name", "institution"))
        if not email_col:
            raise ValueError("Could not find an email column in the spreadsheet header.")
        ei, ni = headers.index(email_col), headers.index(name_col) if name_col else None
        rows = [(str(row[ei] or "").strip() if ei < len(row) else "", str(row[ni] or "").strip() if ni is not None and ni < len(row) else "") for row in iterator]
        book.close()
    invalid = [email for email, _ in rows if email and not EMAIL_RE.fullmatch(email)]
    return [(email, name) for email, name in rows if email and EMAIL_RE.fullmatch(email)], invalid

def parse_input(path: str | Path) -> ParseResult:
    path = Path(path)
    suffix = path.suffix.casefold()
    if not path.is_file():
        raise FileNotFoundError(path)
    if suffix == ".pdf":
        rows, invalid = parse_pdf(path)
    elif suffix in {".csv", ".xlsx", ".xlsm"}:
        rows, invalid = parse_tabular(path)
    else:
        raise ValueError("Input must be a .pdf, .xlsx, .xlsm, or .csv file.")
    seen, recipients = set(), []
    duplicates = 0
    for email, name in rows:
        if not EMAIL_RE.fullmatch(email):
            invalid.append(email)
            continue
        key = email.casefold()
        if key in seen:
            duplicates += 1
            continue
        seen.add(key)
        clean = _clean_name(name)
        recipients.append(Recipient(email=email, university_name=clean or fallback_university_name(email), name_source="provided" if clean else "fallback"))
    return ParseResult(recipients, duplicates, invalid)

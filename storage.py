"""SQLite-backed send history and approval records."""
from __future__ import annotations
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

class Storage:
    def __init__(self, path: str | Path = "sent_log.sqlite3"):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS sends(email TEXT PRIMARY KEY, university TEXT NOT NULL, status TEXT NOT NULL, timestamp TEXT, error TEXT);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        self.db.commit()

    def contacted(self) -> set[str]:
        return {r[0].casefold() for r in self.db.execute("SELECT email FROM sends WHERE status IN ('sent','failed')")}

    def status(self, email: str) -> str | None:
        row = self.db.execute("SELECT status FROM sends WHERE email=?", (email.casefold(),)).fetchone()
        return row[0] if row else None

    def record(self, email: str, university: str, status: str, error: str | None = None) -> None:
        stamp = datetime.now(timezone.utc).isoformat() if status in {"sent", "failed", "bounced"} else None
        self.db.execute("INSERT INTO sends(email,university,status,timestamp,error) VALUES(?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET university=excluded.university,status=excluded.status,timestamp=excluded.timestamp,error=excluded.error", (email.casefold(), university, status, stamp, error))
        self.db.commit()

    def sent_today(self) -> int:
        today = date.today()
        rows = self.db.execute("SELECT timestamp FROM sends WHERE status='sent' AND timestamp IS NOT NULL").fetchall()
        count = 0
        for (stamp,) in rows:
            try:
                if datetime.fromisoformat(stamp).astimezone().date() == today:
                    count += 1
            except ValueError:
                continue
        return count

    def approval(self, fingerprint: str) -> None:
        self.db.execute("INSERT INTO settings(key,value) VALUES('approval',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (fingerprint,))
        self.db.commit()

    def approved(self, fingerprint: str) -> bool:
        row = self.db.execute("SELECT value FROM settings WHERE key='approval'").fetchone()
        return bool(row and row[0] == fingerprint)

    def export_csv(self, path: str | Path = "sent_log.csv") -> None:
        import csv
        rows = self.db.execute("SELECT email,university,status,timestamp,error FROM sends ORDER BY email").fetchall()
        with Path(path).open("w", encoding="utf-8", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["email", "university", "status", "timestamp", "error"])
            writer.writerows([tuple(row) for row in rows])

    def export_xlsx(self, path: str | Path = "report.xlsx") -> None:
        from openpyxl import Workbook
        rows = self.db.execute("SELECT email,university,status,timestamp,error FROM sends ORDER BY email").fetchall()
        book = Workbook()
        sheet = book.active
        sheet.title = "Send report"
        sheet.append(["Email", "University", "Status", "Timestamp", "Error"])
        for row in rows:
            sheet.append(list(row))
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for col, width in {"A": 38, "B": 32, "C": 14, "D": 29, "E": 60}.items():
            sheet.column_dimensions[col].width = width
        book.save(path)

    def close(self) -> None:
        self.db.close()

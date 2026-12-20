"""Browser-driven campaign sending for the local dashboard.

Uses the same safeguards as the CLI: a rendered preview of every message, an
exact-word SEND confirmation, a pilot batch option, a daily cap, random delays
between messages, and a per-address send log that prevents duplicate mails.
"""
from __future__ import annotations

import base64
import os
import random
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from mailer import fingerprint, load_overrides, make_plan, read_addresses, save_override
from parser import EMAIL_RE, parse_input
from sender import MailSender, deliver_batch
from storage import Storage
from templating import TemplateRenderer, write_review

ROOT = Path(__file__).resolve().parents[1]
UPLOADS = ROOT / "campaign_uploads"
ALLOWED_SUFFIXES = {".csv", ".xlsx", ".xlsm", ".pdf"}
MAX_UPLOAD_BYTES = 8 * 1024 * 1024

_lock = threading.RLock()
_plan: dict | None = None
_run: dict = {}


def _reset_run() -> None:
    _run.clear()
    _run.update({"running": False, "state": "idle", "message": "", "target": 0, "done": 0,
                 "sent": 0, "failed": 0, "started": None, "stop": False, "log": []})


_reset_run()


def config() -> dict[str, str]:
    """Environment with all file paths resolved against the project folder."""
    cfg = dict(os.environ)
    cfg["SENT_LOG"] = str(ROOT / cfg.get("SENT_LOG", "sent_log.sqlite3"))
    for key, default in (("BLOCKLIST_FILE", "blocklist.txt"), ("EXCLUDE_FILE", "exclude.txt"),
                         ("OVERRIDES_FILE", "overrides.csv")):
        cfg[key] = str(ROOT / cfg.get(key, default))
    return cfg


def template_dir() -> Path:
    return (ROOT / os.getenv("TEMPLATE_DIR", "templates")).resolve()


def _delays(cfg: dict[str, str]) -> tuple[float, float]:
    lo = float(cfg.get("MIN_DELAY_SECONDS", "45"))
    hi = float(cfg.get("MAX_DELAY_SECONDS", "90"))
    return (lo, hi) if hi >= lo >= 0 else (45.0, 90.0)


def save_upload(filename: str, data_b64: str) -> dict:
    name = re.sub(r"[^A-Za-z0-9._-]", "_", Path(filename or "").name)
    if Path(name).suffix.casefold() not in ALLOWED_SUFFIXES:
        raise ValueError("Upload a .csv, .xlsx, .xlsm or .pdf file.")
    raw = base64.b64decode(data_b64 or "", validate=False)
    if not raw or len(raw) > MAX_UPLOAD_BYTES:
        raise ValueError("File is empty or larger than 8 MB.")
    UPLOADS.mkdir(exist_ok=True)
    (UPLOADS / name).write_bytes(raw)
    return {"ok": True, "filename": name, "bytes": len(raw)}


def preview(filename: str) -> dict:
    """Parse the list, apply skips/blocklist/overrides, render every message."""
    global _plan
    path = (UPLOADS / Path(filename or "").name).resolve()
    if UPLOADS.resolve() not in path.parents or not path.is_file():
        raise ValueError("Upload the recipient file first.")
    with _lock:
        if _run["running"]:
            raise ValueError("A campaign is running. Pause it before changing the list.")
    cfg = config()
    store = Storage(cfg["SENT_LOG"])
    try:
        parsed = parse_input(path)
        overrides = load_overrides(cfg["OVERRIDES_FILE"])
        excludes = read_addresses(cfg["EXCLUDE_FILE"])
        for r in parsed.recipients:
            if r.key in overrides:
                r.university_name, r.name_source = overrides[r.key], "override"
        plan, counts = make_plan(parsed.recipients, store, None, cfg, None, excludes)
        counts["excluded"] = sum(1 for r in parsed.recipients if r.key in excludes)
        renderer = TemplateRenderer(template_dir())
        rendered = [renderer.render(r) for r in plan]
        fp = fingerprint(plan, str(template_dir()), cfg.get("ATTACHMENTS", ""))
        sent_today = store.sent_today()
    finally:
        store.db.close()
    if rendered:
        write_review(rendered, ROOT / "review")
    lo, hi = _delays(cfg)
    with _lock:
        _plan = {"file": path.name, "rendered": rendered, "fp": fp, "attachments": cfg.get("ATTACHMENTS", "")}
    return {
        "ok": True, "file": path.name, "counts": counts, "duplicates": parsed.duplicates,
        "invalid": parsed.invalid[:50], "fingerprint": fp,
        "daily_cap": int(cfg.get("DAILY_CAP", "100")), "sent_today": sent_today,
        "min_delay": lo, "max_delay": hi,
        "est_minutes": round(len(rendered) * (lo + hi) / 2 / 60),
        "from_email": cfg.get("FROM_EMAIL") or cfg.get("SMTP_USER", ""),
        "recipients": [{"n": i, "email": e.recipient.email, "university": e.recipient.university_name,
                        "inferred": e.recipient.name_source == "fallback"}
                       for i, e in enumerate(rendered, 1)],
    }


def refresh() -> dict:
    with _lock:
        if not _plan:
            raise ValueError("Load a recipient list first.")
        filename = _plan["file"]
    return preview(filename)


def _find(email: str):
    with _lock:
        if not _plan:
            raise ValueError("Load a recipient list first.")
        key = (email or "").strip().casefold()
        item = next((e for e in _plan["rendered"] if e.recipient.key == key), None)
    if not item:
        raise ValueError("Recipient not found in the current list.")
    return item


def message(email: str) -> dict:
    e = _find(email)
    return {"ok": True, "email": e.recipient.email, "university": e.recipient.university_name,
            "subject": e.subject, "text": e.text, "html": e.html}


def exclude(email: str) -> dict:
    e = _find(email)
    path = Path(config()["EXCLUDE_FILE"])
    existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    if e.recipient.key not in {x.strip().casefold() for x in existing}:
        with path.open("a", encoding="utf-8") as f:
            f.write(e.recipient.email + "\n")
    return refresh()


def rename(email: str, name: str) -> dict:
    e = _find(email)
    name = (name or "").strip()
    if not name or len(name) > 200:
        raise ValueError("Enter a university name (up to 200 characters).")
    save_override(config()["OVERRIDES_FILE"], e.recipient.email, name)
    return refresh()


def test_send(to: str) -> dict:
    to = (to or "").strip()
    if not EMAIL_RE.fullmatch(to):
        raise ValueError("Enter a valid test email address.")
    with _lock:
        if not _plan or not _plan["rendered"]:
            raise ValueError("No eligible message to test. Load a list first.")
        sample = _plan["rendered"][0]
    MailSender(config()).send(sample, recipient_override=to)
    return {"ok": True, "message": f"Test mail for '{sample.recipient.university_name}' sent only to {to}."}


def _log(email: str, university: str, status: str, error: str | None = None) -> None:
    _run["log"].append({"time": datetime.now().strftime("%H:%M:%S"), "email": email,
                        "university": university, "status": status, "error": error or ""})
    del _run["log"][:-40]


def _sleep(seconds: float) -> bool:
    """Sleep in small steps; return False if a pause was requested."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if _run["stop"]:
            return False
        time.sleep(0.5)
    return not _run["stop"]


def _worker(rendered: list, target: int, cfg: dict[str, str]) -> None:
    store = None
    try:
        store = Storage(cfg["SENT_LOG"])
        sender = MailSender(cfg)
        cap = int(cfg.get("DAILY_CAP", "100"))
        lo, hi = _delays(cfg)
        todo = [e for e in rendered if store.status(e.recipient.email) not in {"sent", "failed", "sending"}]
        consecutive_failures = 0
        recent_failed: list[str] = []
        state = "finished"
        for index, e in enumerate(todo):
            if _run["done"] >= target:
                state = "batch_done"
                break
            if _run["stop"]:
                state = "paused"
                break
            if store.sent_today() >= cap:
                state = "cap_reached"
                break
            sent, failed = deliver_batch([e], sender, store, cap, 0, 0, lambda: _run["stop"])
            if sent + failed == 0:
                state = "paused" if _run["stop"] else "cap_reached"
                break
            row = store.db.execute("SELECT status,error FROM sends WHERE email=?", (e.recipient.email.casefold(),)).fetchone()
            with _lock:
                _run["done"] += 1
                _run["sent"] += sent
                _run["failed"] += failed
                _log(e.recipient.email, e.recipient.university_name, row[0] if row else "?", row[1] if row else "")
            consecutive_failures = consecutive_failures + 1 if failed else 0
            recent_failed = (recent_failed + [e.recipient.email.casefold()])[-3:] if failed else []
            if consecutive_failures >= 3:
                # Likely a login/connection problem, not three bad addresses: leave them unsent so they can be retried.
                store.db.executemany("DELETE FROM sends WHERE email=? AND status='failed'", [(x,) for x in recent_failed])
                store.db.commit()
                state = "stopped_errors"
                _run["message"] = "3 sends failed in a row (see the error in the log). Fix the SMTP settings, then start again. Those 3 addresses were not marked as contacted."
                break
            if index + 1 < len(todo) and _run["done"] < target:
                if not _sleep(random.uniform(lo, hi)):
                    state = "paused"
                    break
        _run["state"] = state
        store.export_csv(ROOT / "sent_log.csv")
        try:
            store.export_xlsx(ROOT / "report.xlsx")
        except Exception:
            pass
    except Exception as exc:  # keep the dashboard alive and report the problem
        _run["state"] = "error"
        _run["message"] = str(exc)[:300]
    finally:
        _run["running"] = False
        if store is not None:
            try:
                store.db.close()
            except Exception:
                pass


def start(count, confirm: str, fp: str) -> dict:
    with _lock:
        if _run["running"]:
            raise ValueError("A campaign is already running.")
        if not _plan or not _plan["rendered"]:
            raise ValueError("Load a recipient list and review the preview first.")
        if confirm != "SEND":
            raise ValueError("Type the exact word SEND to confirm.")
        if fp != _plan["fp"]:
            raise ValueError("The list changed since you reviewed it. Reload the preview.")
        rendered = _plan["rendered"]
        cfg = config()
        if fingerprint([e.recipient for e in rendered], str(template_dir()), _plan["attachments"]) != _plan["fp"]:
            raise ValueError("Templates or attachments changed after the preview. Reload the preview and review again.")
        if count == "all":
            target = len(rendered)
        else:
            try:
                target = int(count)
            except (TypeError, ValueError):
                raise ValueError("Pilot size must be a whole number.")
            if target < 1:
                raise ValueError("Pilot size must be at least 1.")
        store = Storage(cfg["SENT_LOG"])
        try:
            store.approval(fp)
        finally:
            store.db.close()
        _reset_run()
        _run.update({"running": True, "state": "running", "target": target,
                     "started": datetime.now().isoformat(timespec="seconds")})
        threading.Thread(target=_worker, args=(list(rendered), target, cfg), daemon=True).start()
    return {"ok": True, "target": target}


def pause() -> dict:
    with _lock:
        if _run["running"]:
            _run["stop"] = True
            _run["message"] = "Pausing after the current message…"
    return {"ok": True}


def status() -> dict:
    cfg = config()
    sent_today = 0
    try:
        store = Storage(cfg["SENT_LOG"])
        try:
            sent_today = store.sent_today()
        finally:
            store.db.close()
    except Exception:
        pass
    with _lock:
        out = {k: v for k, v in _run.items() if k != "stop"}
        out["log"] = list(_run["log"])
        out["has_plan"] = bool(_plan)
        out["daily_cap"] = int(cfg.get("DAILY_CAP", "100"))
        out["sent_today"] = sent_today
    return out

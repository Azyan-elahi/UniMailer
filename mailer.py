"""uni-mailer: review-first, personalized university email CLI."""
from __future__ import annotations
import argparse
import csv
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from rich import box
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table
from tqdm import tqdm

from parser import Recipient, parse_input
from sender import MailSender, deliver_batch
from storage import Storage
from templating import RenderedEmail, TemplateRenderer, write_review

console = Console()

def read_addresses(path: str) -> set[str]:
    p = Path(path)
    if not p.exists(): return set()
    values = set()
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        for token in line.replace(",", " ").split():
            if "@" in token: values.add(token.strip().casefold())
    return values

def load_overrides(path: str) -> dict[str, str]:
    p = Path(path)
    if not p.exists(): return {}
    with p.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return {r.get("email", "").strip().casefold(): r.get("university_name", "").strip() for r in reader if r.get("email") and r.get("university_name")}

def save_override(path: str, email: str, name: str) -> None:
    p = Path(path)
    rows = load_overrides(path)
    rows[email.casefold()] = name.strip()
    with p.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["email", "university_name"])
        writer.writerows(sorted(rows.items()))

def fingerprint(recipients: list[Recipient], template_dir: str, attachment_setting: str) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps([(r.email.casefold(), r.university_name) for r in recipients], ensure_ascii=False).encode())
    root = Path(template_dir)
    for p in sorted(root.glob("*")):
        if p.is_file():
            digest.update(p.name.encode()); digest.update(p.read_bytes())
    for raw in filter(None, (x.strip() for x in attachment_setting.split(","))):
        p = Path(raw).expanduser()
        digest.update(str(p.resolve()).encode())
        if p.is_file(): digest.update(p.read_bytes())
        else: digest.update(b"MISSING")
    return digest.hexdigest()

def identify(value: str, emails: list[RenderedEmail]) -> RenderedEmail | None:
    value = value.strip()
    if value.isdigit():
        i = int(value) - 1
        return emails[i] if 0 <= i < len(emails) else None
    return next((e for e in emails if e.recipient.email.casefold() == value.casefold()), None)

def show_email(email: RenderedEmail) -> None:
    console.print(f"\n[bold]To:[/bold] {email.recipient.email}\n[bold]Subject:[/bold] {email.subject}\n")
    console.print(email.text)

def show_initial(emails: list[RenderedEmail]) -> None:
    selected = emails[:3]
    rest = emails[3:]
    selected += random.sample(rest, min(3, len(rest)))
    if not selected: return
    console.rule("Rendered email samples")
    for e in selected:
        show_email(e)
        console.rule()

def make_plan(all_recipients: list[Recipient], storage: Storage, skip_file: str | None, cfg: dict[str, str], limit: int | None, exclude: set[str]) -> tuple[list[Recipient], dict[str, int]]:
    skip = read_addresses(skip_file) if skip_file else set()
    skip |= storage.contacted()
    block = read_addresses(cfg.get("BLOCKLIST_FILE", "blocklist.txt"))
    blocked_count = sum(1 for r in all_recipients if r.key in block)
    already_count = sum(1 for r in all_recipients if r.key in skip and r.key not in block)
    remaining = [r for r in all_recipients if r.key not in skip and r.key not in block and r.key not in exclude]
    if limit is not None: remaining = remaining[:limit]
    return remaining, {"total": len(all_recipients), "already": already_count, "blocked": blocked_count, "send": len(remaining)}

def summary(result, plan: list[Recipient], counts: dict[str, int]) -> None:
    table = Table(title="Recipient review", box=box.ROUNDED)
    for col in ("Metric", "Count"): table.add_column(col)
    table.add_row("Total valid recipients", str(counts["total"]))
    table.add_row("Duplicates removed", str(result.duplicates))
    table.add_row("Invalid emails skipped", str(len(result.invalid)))
    table.add_row("Already-contacted skipped", str(counts["already"]))
    table.add_row("Blocklisted skipped", str(counts["blocked"]))
    table.add_row("Excluded locally", str(counts["excluded"]))
    table.add_row("Final number to send", f"[bold]{counts['send']}[/bold]")
    console.print(table)
    if result.invalid:
        console.print("Invalid entries: " + ", ".join(result.invalid), style="yellow")
    if plan:
        names = Table(title="Recipients (yellow means inferred university name)")
        names.add_column("#"); names.add_column("Email"); names.add_column("University")
        for i, r in enumerate(plan, 1):
            style = "yellow" if r.name_source == "fallback" else ""
            names.add_row(str(i), r.email, r.university_name, style=style)
        console.print(names)

def review_menu(emails: list[RenderedEmail], cfg: dict[str, str], renderer: TemplateRenderer, storage: Storage) -> bool:
    while True:
        console.print("\n[v] view  [e] edit name  [x] exclude  [t] test email  [a] approve/send  [q] quit")
        choice = Prompt.ask("Review action", choices=["v", "e", "x", "t", "a", "q"], default="q")
        if choice == "q": return False
        if choice == "v":
            item = identify(Prompt.ask("Recipient email or number"), emails)
            if item: show_email(item)
            else: console.print("Recipient not found.", style="yellow")
        elif choice == "e":
            item = identify(Prompt.ask("Recipient email or number"), emails)
            if item:
                name = Prompt.ask("University name", default=item.recipient.university_name).strip()
                if name:
                    item.recipient.university_name = name
                    item.recipient.name_source = "override"
                    save_override(cfg.get("OVERRIDES_FILE", "overrides.csv"), item.recipient.email, name)
                    emails[:] = [renderer.render(e.recipient) for e in emails]
                    write_review(emails)
                    console.print("Saved override and re-rendered review files.", style="green")
            else: console.print("Recipient not found.", style="yellow")
        elif choice == "x":
            item = identify(Prompt.ask("Recipient email or number"), emails)
            if item:
                path = Path(cfg.get("EXCLUDE_FILE", "exclude.txt"))
                existing = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
                if item.recipient.email.casefold() not in {x.casefold() for x in existing}:
                    with path.open("a", encoding="utf-8") as f: f.write(item.recipient.email + "\n")
                emails.remove(item)
                write_review(emails)
                console.print("Excluded and refreshed review files.", style="green")
        elif choice == "t":
            item = identify(Prompt.ask("Rendered recipient email or number"), emails)
            destination = Prompt.ask("Your test destination email")
            if item:
                MailSender(cfg).send(item, recipient_override=destination)
                console.print(f"Test email sent to {destination}.", style="green")
            else: console.print("Recipient not found.", style="yellow")
        elif choice == "a":
            if not emails:
                console.print("No recipients to approve.", style="yellow"); continue
            console.print(f"This approves sending to {len(emails)} university recipients.", style="bold yellow")
            if Prompt.ask('Type the exact word SEND to approve', default="") != "SEND":
                console.print("Approval not recorded.", style="yellow"); continue
            return True

def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Review-first personalized university email sender")
    parser.add_argument("--input", required=True, help="PDF, XLSX, XLSM, or CSV recipient list")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--review", action="store_true", help="render and open interactive review")
    modes.add_argument("--dry-run", action="store_true", help="render and export without sending")
    modes.add_argument("--send", action="store_true", help="send only after current review approval")
    modes.add_argument("--test-email", metavar="ADDRESS", help="send one sample only to your own address")
    parser.add_argument("--pilot", type=int, metavar="N", help="after approval send N, then ask again")
    parser.add_argument("--limit", type=int, metavar="N")
    parser.add_argument("--resume", action="store_true", help="resume unsent recipients after a new confirmation")
    parser.add_argument("--skip-file", help="addresses to skip")
    parser.add_argument("--template-dir", default=os.getenv("TEMPLATE_DIR", "templates"))
    parser.add_argument("--review-dir", default="review", help="directory for rendered review files")
    args = parser.parse_args(argv)
    cfg = dict(os.environ)
    if args.pilot is not None and args.pilot < 1: parser.error("--pilot must be at least 1")
    if args.limit is not None and args.limit < 0: parser.error("--limit cannot be negative")
    store = Storage(cfg.get("SENT_LOG", "sent_log.sqlite3"))
    try:
        parsed = parse_input(args.input)
        overrides = load_overrides(cfg.get("OVERRIDES_FILE", "overrides.csv"))
        excludes = read_addresses(cfg.get("EXCLUDE_FILE", "exclude.txt"))
        for r in parsed.recipients:
            if r.key in overrides:
                r.university_name, r.name_source = overrides[r.key], "override"
        renderer = TemplateRenderer(args.template_dir)
        plan, counts = make_plan(parsed.recipients, store, args.skip_file, cfg, args.limit, excludes)
        counts["excluded"] = sum(1 for r in parsed.recipients if r.key in excludes)
        summary(parsed, plan, counts)
        rendered = [renderer.render(r) for r in plan]
        write_review(rendered, args.review_dir)
        console.print(f"Rendered messages saved in {args.review_dir}/ including review.html", style="green")
        if args.dry_run:
            show_initial(rendered)
            return 0
        if args.test_email:
            if not rendered: console.print("No eligible sample email.", style="yellow"); return 1
            MailSender(cfg).send(rendered[0], recipient_override=args.test_email)
            console.print(f"Test sent only to {args.test_email}.", style="green")
            return 0

        show_initial(rendered)
        fp = fingerprint(plan, args.template_dir, cfg.get("ATTACHMENTS", ""))
        approved = store.approved(fp)
        if args.review or not approved:
            if not review_menu(rendered, cfg, renderer, store):
                console.print("Review ended without sending.")
                return 0
            fp = fingerprint([e.recipient for e in rendered], args.template_dir, cfg.get("ATTACHMENTS", ""))
            store.approval(fp)
        elif args.send:
            console.print("A matching review approval was found.", style="green")
        else:
            console.print("No send requested. Use --review to approve, then --send.")
            return 0
        # Review is mandatory even if caller selected --send: invalid/missing approval opened menu above.
        if not args.send and not args.review:
            return 0
        # Recompute the candidate list and require the fingerprint to match after edits/exclusions.
        approved_emails = [e for e in rendered if e.recipient.key not in read_addresses(cfg.get("EXCLUDE_FILE", "exclude.txt"))]
        current_fp = fingerprint([e.recipient for e in approved_emails], args.template_dir, cfg.get("ATTACHMENTS", ""))
        if not store.approved(current_fp):
            console.print("Recipient/template/attachment state changed; review approval is invalid. Run --review again.", style="bold red")
            return 2
        if args.review:
            # The review menu's approval action continues sending for an explicit review invocation.
            pass
        cap = int(cfg.get("DAILY_CAP", "100"))
        available_today = max(0, cap - store.sent_today())
        batch = approved_emails[:available_today]
        if args.pilot:
            batch = batch[:args.pilot]
        if not batch:
            console.print("No remaining recipients within the daily cap.", style="yellow"); return 0
        sender = MailSender(cfg)
        console.print(f"Ready to send {len(batch)} messages; daily cap {cap}.", style="bold")
        confirmed = Prompt.ask("Type SEND again to begin this batch", default="") == "SEND"
        if not confirmed: console.print("No messages sent."); return 0
        sent = failed = 0
        for start in range(0, len(batch), 1):
            try:
                s, f = deliver_batch(batch[start:start+1], sender, store, cap, float(cfg.get("MIN_DELAY_SECONDS", "45")), float(cfg.get("MAX_DELAY_SECONDS", "90")))
                sent += s; failed += f
            except KeyboardInterrupt:
                console.print("Paused. Progress is saved; run --resume and complete review/approval before continuing.", style="yellow")
                return 130
            if start + 1 < len(batch):
                time.sleep(random.uniform(float(cfg.get("MIN_DELAY_SECONDS", "45")), float(cfg.get("MAX_DELAY_SECONDS", "90"))))
        store.export_csv()
        store.export_xlsx()
        console.print(f"Batch complete: {sent} sent, {failed} failed. Log exported to sent_log.csv.")
        if args.pilot and len(approved_emails) > sent + failed:
            remaining = [e for e in approved_emails if store.status(e.recipient.email) not in {"sent", "failed"}]
            if remaining and Prompt.ask("Pilot batch complete. Type SEND to continue", default="") == "SEND":
                s, f = deliver_batch(remaining[:available_today], sender, store, cap, float(cfg.get("MIN_DELAY_SECONDS", "45")), float(cfg.get("MAX_DELAY_SECONDS", "90")))
                store.export_csv(); store.export_xlsx(); console.print(f"Continuation: {s} sent, {f} failed.")
        return 0
    except (ValueError, FileNotFoundError, RuntimeError) as exc:
        console.print(f"Error: {exc}", style="bold red"); return 2
    finally:
        store.close()

if __name__ == "__main__":
    raise SystemExit(main())

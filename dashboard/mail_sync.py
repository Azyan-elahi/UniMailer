"""Read only Gmail IMAP sync for replies to the uni-mailer subject."""
from __future__ import annotations
import email
import html
import imaplib
import json
import os
import re
import socket
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(__file__).resolve().parent / "data"
CAMPAIGN_SUBJECT = "Request for Spring 2027 Visiting Undergraduate Placement"

class TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts=[]
    def handle_data(self, data):
        self.parts.append(data)

def _body(msg) -> str:
    plain=[]; rich=[]
    parts=msg.walk() if msg.is_multipart() else [msg]
    for part in parts:
        if part.get_content_disposition() == "attachment":
            continue
        ctype=part.get_content_type()
        if ctype not in {"text/plain", "text/html"}:
            continue
        try: content=part.get_content()
        except Exception:
            raw=part.get_payload(decode=True) or b""
            charset=part.get_content_charset() or "utf-8"
            content=raw.decode(charset, "replace")
        if ctype == "text/plain": plain.append(str(content))
        else:
            extractor=TextExtractor(); extractor.feed(str(content)); rich.append(" ".join(extractor.parts))
    text="\n".join(plain) if plain else "\n".join(rich)
    text=html.unescape(text).replace("\r", "")
    # Keep the fresh reply and remove long quoted history/signatures where possible.
    lines=[]
    for line in text.splitlines():
        if re.match(r"^\s*(On .{5,200}wrote:|From:\s|_{5,}|-{5,}\s*Original Message|>\s)", line, re.I):
            break
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()

def classify(msg, subj: str, body: str, sender: str) -> str:
    check=(subj+" "+body[:1200]).casefold()
    auto=msg.get("Auto-Submitted", "").casefold()
    local_part=sender.rsplit("@",1)[0].casefold()
    if any(x in check for x in ("undeliverable", "delivery status notification", "delivery has failed", "mail delivery subsystem", "could not be delivered", "address not found")) or "postmaster" in sender.casefold():
        return "bounce"
    if re.search(r"(?:no-?reply|do-?not-?reply)",local_part) or auto not in {"", "no"} or any(x in subj.casefold() for x in ("automatic reply", "auto reply", "out of office", "automatic response", "automated response")):
        return "automatic"
    if any(x in check for x in ("please do not send duplicate emails", "no need to email again", "we are currently processing applications", "we will respond to your email as soon as possible", "we will respond as soon as possible", "we will respond as soon as we can", "allow up to 48 hours for a response", "your request has been received. you will be notified of its progress", "thank you for your patience, and we're looking forward to connecting", "this is an automated message", "this is an automatic acknowledgement")) or ("office hours" in check and "respond" in check and "thank you for your patience" in check):
        return "automatic"
    if any(x in subj.casefold() for x in ("automatic reply", "auto reply", "out of office", "automatic response")):
        return "automatic"
    return "reply"

def sync_replies() -> dict:
    load_dotenv(ROOT / ".env")
    host=os.getenv("IMAP_HOST") or ("imap.gmail.com" if "gmail.com" in os.getenv("SMTP_HOST", "") else "")
    port=int(os.getenv("IMAP_PORT", "993"))
    user=os.getenv("IMAP_USER") or os.getenv("SMTP_USER", "")
    password=os.getenv("IMAP_PASSWORD") or os.getenv("SMTP_PASSWORD", "")
    if not host or not user or not password:
        raise RuntimeError("IMAP settings are not configured in .env")
    socket.setdefaulttimeout(int(os.getenv("IMAP_TIMEOUT", "25")))
    client=imaplib.IMAP4_SSL(host, port)
    try:
        client.login(user,password)
        # Gmail's All Mail also includes replies that were archived or filtered out of Inbox.
        default_folder="[Gmail]/All Mail" if "gmail.com" in host.casefold() else "INBOX"
        mailbox=os.getenv("IMAP_FOLDER", default_folder)
        typ,_=client.select(client._quote(mailbox), readonly=True)
        if typ != "OK": raise RuntimeError("Could not open inbox read-only")
        typ,result=client.search(None,"SUBJECT",f'"{CAMPAIGN_SUBJECT}"')
        ids=result[0].split() if typ == "OK" and result and result[0] else []
        # Include the user's earlier Istanbul Gelişim HEC/free-mover thread,
        # which used a different subject from the current campaign template.
        typ,extra=client.search(None,"FROM",'"gelisim.edu.tr"')
        if typ=="OK" and extra and extra[0]:
            ids=list(dict.fromkeys(ids+extra[0].split()))
        messages=[]
        for msg_id in ids:
            typ,data=client.fetch(msg_id,"(BODY.PEEK[])")
            raw=next((part[1] for part in (data or []) if isinstance(part,tuple)),None)
            if not raw: continue
            msg=BytesParser(policy=policy.default).parsebytes(raw)
            display_subject=str(msg.get("Subject", ""))
            name,sender=parseaddr(str(msg.get("From", "")))
            own_addresses={os.getenv(k,"").casefold() for k in ("SMTP_USER","FROM_EMAIL","REPLY_TO") if os.getenv(k)}
            if sender.casefold() in own_addresses:
                continue
            body=_body(msg)
            if CAMPAIGN_SUBJECT.casefold() not in display_subject.casefold():
                relevant_ig=(sender.casefold().endswith("@gelisim.edu.tr") and "hec" in (display_subject+" "+body[:1200]).casefold() and "semester exchange" in (display_subject+" "+body[:1200]).casefold())
                if not relevant_ig: continue
            try: received=parsedate_to_datetime(str(msg.get("Date"))).isoformat()
            except Exception: received=str(msg.get("Date", ""))
            messages.append({
                "message_id": str(msg.get("Message-ID", "")),
                "from_name": name,
                "from_email": sender,
                "to": str(msg.get("To", "")),
                "date": received,
                "subject": display_subject,
                "kind": classify(msg,display_subject,body,sender),
                "body": body[:12000],
            })
        messages.sort(key=lambda x:x.get("date", ""), reverse=True)
        DATA.mkdir(exist_ok=True)
        payload={"synced_at":datetime.now(timezone.utc).isoformat(),"query":CAMPAIGN_SUBJECT,"total":len(messages),"replies":messages}
        (DATA / "replies.json").write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding="utf-8")
        counts={kind:sum(1 for m in messages if m["kind"]==kind) for kind in ("reply","automatic","bounce")}
        return {"ok":True,"total":len(messages),"counts":counts,"synced_at":payload["synced_at"]}
    finally:
        try: client.logout()
        except Exception: pass

if __name__ == "__main__":
    print(json.dumps(sync_replies(),ensure_ascii=False))

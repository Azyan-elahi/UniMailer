"""Local-only dashboard for uni-mailer campaign history."""
from __future__ import annotations
import json
import os
import re
import smtplib
import sqlite3
import unicodedata
from datetime import date, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from dotenv import load_dotenv
from parser import Recipient
from templating import TemplateRenderer
from sender import MailSender
try:
    from .mail_sync import sync_replies
    from . import campaign
except ImportError:
    from mail_sync import sync_replies
    import campaign

ROOT=Path(__file__).resolve().parents[1]
DATA=Path(__file__).resolve().parent / "data"
load_dotenv(ROOT/".env")
TEMPLATE_DIR=(ROOT/os.getenv("TEMPLATE_DIR","templates")).resolve()
HTML=(ROOT/os.getenv("DASHBOARD_HTML","dashboard/index.html")).resolve()

def db_rows():
    path=ROOT/os.getenv("SENT_LOG","sent_log.sqlite3")
    if not path.exists(): return []
    with sqlite3.connect(path) as db:
        db.row_factory=sqlite3.Row
        return [dict(r) for r in db.execute("select email,university,status,timestamp,error from sends order by coalesce(timestamp,'') desc,email")]

def norm(s: str) -> str:
    s=unicodedata.normalize("NFKD",s or "").encode("ascii","ignore").decode().casefold()
    s=re.sub(r"\([^)]*\)"," ",s)
    s=s.replace("&"," and ")
    return " ".join(re.findall(r"[a-z0-9]+",s))

def qs_map():
    p=DATA/"qs2027.json"
    if not p.exists(): return {},{"edition":"QS World University Rankings 2027","items":[]}
    raw=json.loads(p.read_text(encoding="utf-8"))
    return {norm(x["name"]):x for x in raw.get("items",[])},raw

def reply_data():
    p=DATA/"replies.json"
    if not p.exists(): return {"synced_at":None,"total":0,"replies":[]}
    return json.loads(p.read_text(encoding="utf-8"))

def sent_reply_data():
    path=ROOT/os.getenv("SENT_LOG","sent_log.sqlite3")
    if not path.exists(): return []
    with sqlite3.connect(path,timeout=5) as db:
        db.row_factory=sqlite3.Row
        exists=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='reply_sends'").fetchone()
        if not exists: return []
        columns={r[1] for r in db.execute("PRAGMA table_info(reply_sends)")}
        body_expr="body" if "body" in columns else "'' AS body"
        sent=[dict(r) for r in db.execute(f"SELECT message_id,email,university,subject,status,timestamp,error,{body_expr} FROM reply_sends ORDER BY coalesce(timestamp,'') DESC")]
    recipients=db_rows(); replies={x.get("message_id"):x for x in reply_data().get("replies",[])}
    analyses={x.get("from_email","").casefold():x.get("university") for x in json.loads((DATA/"analysis.json").read_text(encoding="utf-8")).get("items",[])} if (DATA/"analysis.json").exists() else {}
    for item in sent:
        original=replies.get(item["message_id"],{})
        match=next((r for r in recipients if r["email"].casefold()==item["email"].casefold()),None)
        item["university"]=(match or {}).get("university") or analyses.get(original.get("from_email","").casefold()) or item.get("university") or "University not matched"
        item["original_from"]=original.get("from_email")
    return sent

def join_reply(reply, recipients):
    sender=(reply.get("from_email") or "").casefold()
    exact=[r for r in recipients if r["email"].casefold()==sender]
    if exact: return exact[0]["university"],"email match"
    host=sender.rsplit("@",1)[-1].casefold() if "@" in sender else ""
    aliases={
        "belhaven.edu":"Belhaven University",
        "csueastbay.edu":"California State University–East Bay",
        "bond.edu.au":"Bond University",
        "cmc.edu":"Claremont McKenna College",
        "berkeleycollege.edu":"Berkeley College",
        "cmich.edu":"Central Michigan University",
        "cslanet.calstatela.edu":"California State University, Los Angeles",
        "csun.edu":"California State University, Northridge",
        "csub.edu":"California State University–Bakersfield",
        "bellevue.edu":"Bellevue University",
        "ccny.cuny.edu":"City College of New York (CUNY)",
        "contacts.bham.ac.uk":"University of Birmingham",
        "hs-mittweida.de":"Hochschule Mittweida",
    }
    for suffix,name in aliases.items():
        if host==suffix or host.endswith("."+suffix): return name,"sender domain"
    reply_text=" ".join([reply.get("subject", ""),reply.get("body", "")[:1500]]).casefold()
    if "campusgroup.in" in host and ("cquniversity" in reply_text or "central queensland university" in reply_text):
        return "CQUniversity (via Campus Group)","institution named in reply"
    domain=[r for r in recipients if host and r["email"].rsplit("@",1)[-1].casefold()==host]
    if len(domain)==1: return domain[0]["university"],"domain match"
    hay=norm(" ".join([reply.get("from_name", ""),reply.get("subject", ""),reply.get("body", "")[:1500]]))
    named=[r for r in recipients if len(norm(r["university"]))>5 and norm(r["university"]) in hay]
    if len(named)==1: return named[0]["university"],"name in reply"
    return "Campaign reply (school not confirmed)","unmatched"

def contact_data():
    """Extract actionable alternate contacts from human replies only."""
    own={os.getenv(k,"").strip().casefold() for k in ("SMTP_USER","FROM_EMAIL","REPLY_TO") if os.getenv(k)}
    email_re=re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&'*+=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?(?:\.[A-Z0-9](?:[A-Z0-9-]{0,61}[A-Z0-9])?)+",re.I)
    phone_re=re.compile(r"(?<!\w)(?:\+?\d[\d\s()./-]{4,}\d)(?!\w)")
    recipients=db_rows(); grouped={}
    def add(kind,value,label,reply,school,context):
        normalized=re.sub(r"[^a-z0-9+]","",value.casefold()) if kind=="phone" else value.strip().casefold()
        if not normalized:return
        key=(school.casefold(),kind,normalized)
        item=grouped.get(key)
        if item is None:
            item={"type":kind,"value":value.strip(),"label":label or ("Email contact" if kind=="email" else "Phone contact"),"university":school,"source_from":reply.get("from_email",""),"subject":reply.get("subject",""),"date":reply.get("date",""),"context":context.strip(),"source_count":0,"source_message_ids":[]}
            grouped[key]=item
        item["source_count"]+=1
        if reply.get("message_id") and reply["message_id"] not in item["source_message_ids"]:
            item["source_message_ids"].append(reply["message_id"])
        if reply.get("date","")>item.get("date",""):
            item.update({"date":reply.get("date",""),"source_from":reply.get("from_email",""),"subject":reply.get("subject",""),"context":context.strip()})
    for reply in reply_data().get("replies",[]):
        if reply.get("kind")!="reply":
            continue
        body=str(reply.get("body", "")); school=join_reply(reply,recipients)[0]
        sender=(reply.get("from_email") or "").strip().casefold()
        for match in email_re.finditer(body):
            value=match.group(0).strip(".,;:<>[]()")
            if (value.casefold() in own or value.casefold()==sender or
                not re.search(r"\.[a-z]{2,}$",value,re.I) or
                re.match(r"(?:image|logo|signature)\d*\.",value.split("@",1)[0],re.I)):
                continue
            context=body[max(0,match.start()-100):min(len(body),match.end()+100)].replace("\n"," ")
            before=body[max(0,match.start()-90):match.start()]
            label_match=re.search(r"(?:email|e-mail|contact|write to|reach|admissions|international office)\s*[:\-]?\s*$",before,re.I)
            label=label_match.group(0).strip(" :-") if label_match else "Additional email in reply"
            add("email",value,label,reply,school,context)
        for match in phone_re.finditer(body):
            value=match.group(0).strip(" .,:;-/")
            digits=re.sub(r"\D","",value)
            if not 7<=len(digits)<=15:
                continue
            context=body[max(0,match.start()-90):min(len(body),match.end()+70)].replace("\n"," ")
            before=body[max(0,match.start()-80):match.start()]
            if re.search(r"(?:reference|ticket|case|student|application|account|tracking)\s*(?:number|no\.?|id)?\s*[:#-]?\s*$",before,re.I):
                continue
            label_match=re.search(r"(phone|telephone|tel\.?|mobile|whatsapp|fax|call(?:\s+me)?|contact(?:\s+number)?)\s*[:\-]?\s*$",before,re.I)
            if not label_match:
                continue
            add("phone",value,label_match.group(1),reply,school,context)
    return sorted(grouped.values(),key=lambda x:(x["university"].casefold(),x["type"],x["value"].casefold()))

def all_data():
    rows=db_rows(); ranked,rank_source=qs_map(); inbox=reply_data(); replies=inbox.get("replies",[])
    reply_counts={}
    for reply in replies:
        school,how=join_reply(reply,rows); reply["university_match"]=school; reply["match_basis"]=how
        rank=ranked.get(norm(school))
        reply["qs_rank"]=rank.get("rank") if rank else None
        reply["qs_rank_number"]=int(rank["rank_number"]) if rank and str(rank.get("rank_number"," ")).isdigit() else None
        reply["qs_url"]=("https://www.topuniversities.com"+rank["path"]) if rank and rank.get("path") else None
        reply_counts[school]=reply_counts.get(school,0)+1
    items=[]
    for r in rows:
        rank=ranked.get(norm(r["university"]))
        items.append({**r,"qs_rank":rank["rank"] if rank else None,"qs_rank_number":int(rank["rank_number"]) if rank and str(rank.get("rank_number","")).isdigit() else None,"qs_country":rank["country"] if rank else None,"qs_url":"https://www.topuniversities.com"+rank["path"] if rank and rank.get("path") else "https://www.topuniversities.com/qs-top-uni-wur","qs_match":"exact" if rank else "unmatched","reply_count":reply_counts.get(r["university"],0)})
    def sent_local_today(row):
        if row["status"] != "sent" or not row.get("timestamp"): return False
        try: return datetime.fromisoformat(row["timestamp"]).astimezone().date()==date.today()
        except ValueError: return False
    summary={"total":len(rows),"sent":sum(x["status"]=="sent" for x in rows),"failed":sum(x["status"]=="failed" for x in rows),"sending":sum(x["status"]=="sending" for x in rows),"replies":sum(x.get("kind")=="reply" for x in replies),"automatic":sum(x.get("kind")=="automatic" for x in replies),"bounces":sum(x.get("kind")=="bounce" for x in replies),"sent_today":sum(1 for x in rows if sent_local_today(x)),"daily_cap":int(os.getenv("DAILY_CAP","100")),"replies_synced_at":inbox.get("synced_at"),"qs_edition":rank_source.get("edition","QS World University Rankings 2027"),"qs_matched":sum(x["qs_rank"] is not None for x in items)}
    summary["mailer_state"]=(f"Daily cap exceeded by {summary['sent_today']-summary['daily_cap']}" if summary["sent_today"]>summary["daily_cap"] else "Daily cap reached" if summary["sent_today"]==summary["daily_cap"] else "Paused / waiting for review")
    return summary,items,replies,rank_source

def public_settings():
    template_dir=TEMPLATE_DIR
    attachments=[x.strip() for x in os.getenv("ATTACHMENTS","").split(",") if x.strip()]
    return {"smtp_host":os.getenv("SMTP_HOST","smtp.gmail.com"),"smtp_port":os.getenv("SMTP_PORT","587"),"smtp_security":os.getenv("SMTP_SECURITY","starttls"),"from_email":os.getenv("FROM_EMAIL",os.getenv("SMTP_USER","")),"from_name":os.getenv("FROM_NAME",""),"reply_to":os.getenv("REPLY_TO",""),"smtp_user_set":bool(os.getenv("SMTP_USER")),"smtp_password_set":bool(os.getenv("SMTP_PASSWORD")),"daily_cap":int(os.getenv("DAILY_CAP","100")),"min_delay":os.getenv("MIN_DELAY_SECONDS","45"),"max_delay":os.getenv("MAX_DELAY_SECONDS","90"),"attachments":attachments,"templates":{name:(template_dir/name).is_file() for name in ("subject.txt","body.txt","body.html")},"sent_log":os.getenv("SENT_LOG","sent_log.sqlite3"),"blocklist":os.getenv("BLOCKLIST_FILE","blocklist.txt"),"overrides":os.getenv("OVERRIDES_FILE","overrides.csv"),"exclude":os.getenv("EXCLUDE_FILE","exclude.txt")}

def analysis_data():
    p=DATA/"analysis.json"
    if not p.exists(): return {"summary":{},"items":[]}
    payload=json.loads(p.read_text(encoding="utf-8"))
    rows=db_rows(); ranked,_=qs_map(); replies=reply_data().get("replies",[])
    for item in payload.get("items",[]):
        rank=ranked.get(norm(item["university"]))
        item["qs_rank"]=rank.get("rank") if rank else None
        item["qs_url"]=("https://www.topuniversities.com"+rank["path"]) if rank and rank.get("path") else None
        item["qs_country"]=rank.get("country") if rank else None
        item["matched_reply"]=next((r for r in replies if (r.get("from_email") or "").casefold()==item.get("from_email","").casefold()),None)
    return payload

class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args):
        print("[dashboard] "+(fmt%args))
    def send_json(self,obj,status=200):
        data=json.dumps(obj,ensure_ascii=False).encode("utf-8")
        self.send_response(status); self.send_header("Content-Type","application/json; charset=utf-8"); self.send_header("Cache-Control","no-store"); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        path=urlparse(self.path).path
        if path.startswith("/api/campaign/"): self.campaign_get(path); return
        if path=="/":
            data=HTML.read_bytes(); self.send_response(200); self.send_header("Content-Type","text/html; charset=utf-8"); self.send_header("Content-Length",str(len(data))); self.end_headers(); self.wfile.write(data); return
        summary,items,replies,source=all_data()
        if path=="/api/summary": self.send_json(summary)
        elif path=="/api/recipients": self.send_json(items)
        elif path=="/api/replies": self.send_json({"synced_at":reply_data().get("synced_at"),"items":replies})
        elif path=="/api/contacts": self.send_json({"items":contact_data()})
        elif path=="/api/replies/sent": self.send_json({"items":sent_reply_data()})
        elif path=="/api/rankings": self.send_json({"edition":source.get("edition"),"source":source.get("source"),"mirror":source.get("mirror"),"items":[x for x in items if x["status"]=="sent"]})
        elif path=="/api/settings": self.send_json(public_settings())
        elif path=="/api/analysis": self.send_json(analysis_data())
        elif path.startswith("/api/email/"):
            key=unquote(path.removeprefix("/api/email/")).casefold(); found=next((x for x in items if x["email"].casefold()==key),None)
            if not found: self.send_json({"error":"Recipient not found"},404); return
            recipient=Recipient(found["email"],found["university"],"provided")
            rendered=TemplateRenderer(TEMPLATE_DIR).render(recipient)
            self.send_json({"email":found["email"],"university":found["university"],"status":found["status"],"timestamp":found["timestamp"],"error":found["error"],"subject":rendered.subject,"text":rendered.text,"html":rendered.html})
        else: self.send_json({"error":"Not found"},404)
    def do_POST(self):
        path=urlparse(self.path).path
        if path.startswith("/api/campaign/"): self.campaign_post(path); return
        if path=="/api/replies/send":
            self.send_reply(); return
        if path!="/api/replies/refresh": self.send_json({"error":"Not found"},404); return
        try: self.send_json(sync_replies())
        except Exception as exc: self.send_json({"ok":False,"error":str(exc)},502)
    def campaign_guard(self,post=False):
        """Local-only access; blocks other websites from driving the sender."""
        if not self.client_address[0].startswith(("127.","::1")):
            self.send_json({"error":"Local dashboard requests only"},403); return False
        port=os.getenv("DASHBOARD_PORT","8765"); hosts={f"127.0.0.1:{port}",f"localhost:{port}"}
        if self.headers.get("Host","") not in hosts:
            self.send_json({"error":"Unexpected host header"},403); return False
        origin=self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in hosts}:
            self.send_json({"error":"Cross-site request blocked"},403); return False
        if post and not self.headers.get("Content-Type","").startswith("application/json"):
            self.send_json({"error":"JSON required"},415); return False
        return True
    def campaign_get(self,path):
        if not self.campaign_guard(): return
        try:
            if path=="/api/campaign/status": self.send_json(campaign.status())
            elif path=="/api/campaign/message":
                email=(parse_qs(urlparse(self.path).query).get("email") or [""])[0]
                self.send_json(campaign.message(email))
            else: self.send_json({"error":"Not found"},404)
        except ValueError as exc: self.send_json({"ok":False,"error":str(exc)},400)
        except Exception as exc: self.send_json({"ok":False,"error":str(exc)[:300]},500)
    def campaign_post(self,path):
        if not self.campaign_guard(post=True): return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size<2 or size>12_000_000: raise ValueError("Invalid request size")
            body=json.loads(self.rfile.read(size))
            if not isinstance(body,dict): raise ValueError("Invalid request")
            if path=="/api/campaign/upload": out=campaign.save_upload(body.get("filename",""),body.get("data",""))
            elif path=="/api/campaign/preview": out=campaign.preview(body.get("filename",""))
            elif path=="/api/campaign/test": out=campaign.test_send(body.get("to",""))
            elif path=="/api/campaign/start": out=campaign.start(body.get("count"),body.get("confirm",""),body.get("fingerprint",""))
            elif path=="/api/campaign/pause": out=campaign.pause()
            elif path=="/api/campaign/exclude": out=campaign.exclude(body.get("email",""))
            elif path=="/api/campaign/rename": out=campaign.rename(body.get("email",""),body.get("name",""))
            else: self.send_json({"error":"Not found"},404); return
            self.send_json(out)
        except (ValueError,FileNotFoundError,json.JSONDecodeError) as exc: self.send_json({"ok":False,"error":str(exc)},400)
        except Exception as exc: self.send_json({"ok":False,"error":str(exc)[:300]},500)
    def send_reply(self):
        if not self.client_address[0].startswith(("127.","::1")):
            self.send_json({"error":"Local dashboard requests only"},403); return
        try:
            size=int(self.headers.get("Content-Length","0"))
            if size<1 or size>100000: raise ValueError("Invalid request size")
            payload=json.loads(self.rfile.read(size))
            message_id=str(payload.get("message_id","")).strip()
            subject=str(payload.get("subject","")).strip()
            body=str(payload.get("body","")).strip()
            if not message_id or len(subject)>500 or not subject or not body or len(body)>50000:
                raise ValueError("Subject and message are required (maximum message length 50,000 characters).")
            record=next((m for m in reply_data().get("replies",[]) if m.get("message_id")==message_id),None)
            if not record or record.get("kind")!="reply":
                self.send_json({"error":"Only a matched human reply can receive a follow-up from this portal."},400); return
            recipient=parseaddr(record.get("from_email", ""))[1].strip()
            if not re.fullmatch(r"[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+",recipient):
                self.send_json({"error":"The reply sender address is invalid."},400); return
            db_path=ROOT/os.getenv("SENT_LOG","sent_log.sqlite3")
            with sqlite3.connect(db_path,timeout=10) as db:
                db.execute("CREATE TABLE IF NOT EXISTS reply_sends(message_id TEXT PRIMARY KEY,email TEXT NOT NULL,university TEXT NOT NULL,subject TEXT NOT NULL,status TEXT NOT NULL,timestamp TEXT,error TEXT)")
                if "body" not in {column[1] for column in db.execute("PRAGMA table_info(reply_sends)")}:
                    db.execute("ALTER TABLE reply_sends ADD COLUMN body TEXT NOT NULL DEFAULT ''")
                prior=db.execute("SELECT status FROM reply_sends WHERE message_id=?",(message_id,)).fetchone()
                if prior and prior[0] in {"sent","sending"}:
                    self.send_json({"error":"A send is already recorded for this reply. Refresh the portal before retrying."},409); return
                university=join_reply(record,db_rows())[0]
                db.execute("INSERT INTO reply_sends(message_id,email,university,subject,status,timestamp,error,body) VALUES(?,?,?,?,?,?,NULL,?) ON CONFLICT(message_id) DO UPDATE SET email=excluded.email,university=excluded.university,subject=excluded.subject,status='sending',timestamp=excluded.timestamp,error=NULL,body=excluded.body",(message_id,recipient,university,subject,"sending",datetime.now().astimezone().isoformat(),body))
                db.commit()
            msg=EmailMessage()
            msg["To"]=recipient
            msg["From"]=f'{os.getenv("FROM_NAME", "")} <{os.getenv("FROM_EMAIL",os.getenv("SMTP_USER", ""))}>'
            msg["Subject"]=subject
            msg["Date"]=formatdate(localtime=True)
            msg["Message-ID"]=make_msgid()
            msg["In-Reply-To"]=message_id
            msg["References"]=message_id
            if os.getenv("REPLY_TO"): msg["Reply-To"]=os.getenv("REPLY_TO")
            msg.set_content(body)
            with MailSender(dict(os.environ))._connect() as client:
                client.send_message(msg)
            with sqlite3.connect(db_path,timeout=10) as db:
                db.execute("UPDATE reply_sends SET status='sent',timestamp=?,error=NULL WHERE message_id=?",(datetime.now().astimezone().isoformat(),message_id)); db.commit()
            self.send_json({"ok":True,"email":recipient,"university":record.get("university_match")})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json({"error":str(exc)},400)
        except (smtplib.SMTPException,OSError,TimeoutError) as exc:
            try:
                with sqlite3.connect(ROOT/os.getenv("SENT_LOG","sent_log.sqlite3"),timeout=2) as db:
                    db.execute("UPDATE reply_sends SET status='failed',error=? WHERE message_id=?",(str(exc)[:1000],message_id)); db.commit()
            except Exception: pass
            self.send_json({"error":"SMTP could not confirm delivery. Check sent mail before retrying to avoid a duplicate."},502)

def main():
    port=int(os.getenv("DASHBOARD_PORT","8765"))
    server=ThreadingHTTPServer(("127.0.0.1",port),Handler)
    print(f"uni-mailer dashboard: http://127.0.0.1:{port} (local only)")
    try: server.serve_forever()
    except KeyboardInterrupt: print("Dashboard stopped.")
    finally: server.server_close()

if __name__=="__main__": main()

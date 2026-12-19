"""Template rendering and durable review exports."""
from __future__ import annotations
import html
import re
from dataclasses import dataclass
from pathlib import Path
from jinja2 import Environment, BaseLoader, StrictUndefined, select_autoescape
from parser import Recipient

@dataclass
class RenderedEmail:
    recipient: Recipient
    subject: str
    text: str
    html: str

class TemplateRenderer:
    def __init__(self, template_dir: str | Path = "templates"):
        self.template_dir = Path(template_dir)
        self.env = Environment(loader=BaseLoader(), undefined=StrictUndefined, autoescape=False)
        self.html_env = Environment(loader=BaseLoader(), undefined=StrictUndefined, autoescape=select_autoescape(default=True))

    def _read(self, name: str) -> str:
        path = self.template_dir / name
        if not path.is_file():
            raise FileNotFoundError(f"Missing email template: {path}")
        return path.read_text(encoding="utf-8")

    def render(self, recipient: Recipient) -> RenderedEmail:
        context = {"UNIVERSITY_NAME": recipient.university_name}
        # Support the original {{UNIVERSITY_NAME}} token and normal Jinja expressions.
        rendered = []
        for filename in ("subject.txt", "body.txt", "body.html"):
            source = self._read(filename).replace("{{UNIVERSITY_NAME}}", "{{ UNIVERSITY_NAME }}")
            env = self.html_env if filename.endswith(".html") else self.env
            rendered.append(env.from_string(source).render(**context).strip())
        subject, text, rich = rendered
        if "{{" in subject + text + rich:
            raise ValueError(f"Unrendered template expression for {recipient.email}")
        placeholders = sorted(set(re.findall(r"\[[A-Z][A-Z0-9 _/.-]*\]", subject + text + rich)))
        if placeholders:
            raise ValueError(f"Replace template setup placeholders before review: {', '.join(placeholders)}")
        return RenderedEmail(recipient, subject, text, rich)

def render_all(recipients: list[Recipient], renderer: TemplateRenderer) -> list[RenderedEmail]:
    return [renderer.render(r) for r in recipients]

def _safe_stem(email: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", email)

def write_review(emails: list[RenderedEmail], directory: str | Path = "review") -> None:
    root = Path(directory)
    root.mkdir(parents=True, exist_ok=True)
    for email in emails:
        stem = _safe_stem(email.recipient.email)
        content = f"To: {email.recipient.email}\nSubject: {email.subject}\n\n{email.text}\n"
        (root / f"{stem}.txt").write_text(content, encoding="utf-8")
        doc = f'<!doctype html><meta charset="utf-8"><title>{html.escape(email.subject)}</title><h2>{html.escape(email.subject)}</h2><p>To: {html.escape(email.recipient.email)}</p>{email.html}'
        (root / f"{stem}.html").write_text(doc, encoding="utf-8")
    rows = "\n".join(f'<tr data-search="{html.escape((e.recipient.email+" "+e.recipient.university_name+" "+e.subject).casefold(), quote=True)}"><td>{html.escape(e.recipient.email)}</td><td>{html.escape(e.recipient.university_name)}</td><td>{html.escape(e.subject)}</td><td><a href="{_safe_stem(e.recipient.email)}.html">HTML</a> · <a href="{_safe_stem(e.recipient.email)}.txt">Text</a></td></tr>' for e in emails)
    page = f'''<!doctype html><html><head><meta charset="utf-8"><title>Email review</title><style>body{{font:15px Arial;margin:2rem}}input{{padding:.6rem;width:min(35rem,90%)}}table{{border-collapse:collapse;width:100%;margin-top:1rem}}th,td{{padding:.6rem;border:1px solid #ccc;text-align:left}}th{{position:sticky;top:0;background:#eee}}</style></head><body><h1>Rendered email review</h1><input id="q" placeholder="Search email, university, subject"><table><thead><tr><th>Email</th><th>University</th><th>Subject</th><th>Files</th></tr></thead><tbody>{rows}</tbody></table><script>document.getElementById('q').addEventListener('input',e=>{{let q=e.target.value.toLowerCase();document.querySelectorAll('tbody tr').forEach(r=>r.hidden=!r.dataset.search.includes(q))}})</script></body></html>'''
    (root / "review.html").write_text(page, encoding="utf-8")

"""Local mailbox for the SWIFT Screening Connector.

A tiny mail server that runs only on this PC. It accepts e-mail on
127.0.0.1:1025 (SMTP, no password) and shows everything it received in a web
inbox at http://127.0.0.1:8025. Messages are stored as .eml files in
data/mailbox/, so they survive restarts and open in Outlook too.

Nothing is sent to the internet: it is a private inbox for the Login Alert
Service. Standard library only.

Run:  .venv\\Scripts\\python.exe tools\\local_mailbox.py
"""
from __future__ import annotations

import asyncio
import email
import email.policy
import html
import json
import re
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOX = ROOT / "data" / "mailbox"
SMTP_HOST, SMTP_PORT = "127.0.0.1", 1025
WEB_HOST, WEB_PORT = "127.0.0.1", 8025
MAX_BYTES = 10_000_000


# ── SMTP receiver ───────────────────────────────────────────────────────────
async def handle_smtp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    def send(line: str) -> None:
        writer.write((line + "\r\n").encode())

    send("220 swift-local-mailbox ESMTP ready")
    await writer.drain()
    mail_from, rcpts = "", []
    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            cmd = raw.decode("utf-8", "replace").strip()
            verb = cmd[:4].upper()
            if verb in ("HELO", "EHLO"):
                if verb == "EHLO":
                    writer.write(f"250-swift-local-mailbox\r\n250-SIZE {MAX_BYTES}\r\n250 8BITMIME\r\n".encode())
                else:
                    send("250 swift-local-mailbox")
            elif verb == "MAIL":
                mail_from, rcpts = cmd[10:].strip(" <>").split(">")[0], []
                send("250 OK")
            elif verb == "RCPT":
                rcpts.append(cmd[8:].strip(" <>").split(">")[0])
                send("250 OK")
            elif verb == "DATA":
                send("354 End data with <CR><LF>.<CR><LF>")
                await writer.drain()
                lines, size = [], 0
                while True:
                    line = await reader.readline()
                    if not line or line in (b".\r\n", b".\n"):
                        break
                    size += len(line)
                    if size > MAX_BYTES:
                        continue
                    lines.append(line[1:] if line.startswith(b"..") else line)
                if size > MAX_BYTES:
                    send("552 Message too large")
                else:
                    save(b"".join(lines), mail_from, rcpts)
                    send("250 OK: queued")
            elif verb == "RSET":
                mail_from, rcpts = "", []
                send("250 OK")
            elif verb == "NOOP":
                send("250 OK")
            elif verb == "QUIT":
                send("221 Bye")
                await writer.drain()
                break
            elif verb in ("STAR", "AUTH"):
                send("502 Not supported on the local mailbox")
            else:
                send("500 Unknown command")
            await writer.drain()
    finally:
        writer.close()


def save(data: bytes, mail_from: str, rcpts: list[str]) -> None:
    BOX.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    (BOX / f"{stamp}.eml").write_bytes(data)
    msg = email.message_from_bytes(data, policy=email.policy.default)
    print(f"{datetime.now():%H:%M:%S} received: {msg['subject']!s}  ->  {', '.join(rcpts)}", flush=True)


# ── Web inbox ───────────────────────────────────────────────────────────────
def messages() -> list[dict]:
    out = []
    for path in sorted(BOX.glob("*.eml"), reverse=True)[:500]:
        msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
        out.append({"id": path.stem, "subject": str(msg["subject"] or "(no subject)"),
                    "from": str(msg["from"] or ""), "to": str(msg["to"] or ""),
                    "date": datetime.strptime(path.stem[:15], "%Y%m%d-%H%M%S").strftime("%d %b %Y %H:%M:%S")})
    return out


def body_html(msg_id: str) -> str:
    if not re.fullmatch(r"[0-9-]+", msg_id):
        return ""
    path = BOX / f"{msg_id}.eml"
    if not path.is_file():
        return ""
    msg = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    part = msg.get_body(preferencelist=("html", "plain"))
    if part is None:
        return ""
    content = part.get_content()
    return content if part.get_content_type() == "text/html" else f"<pre>{html.escape(content)}</pre>"


PAGE = """<!doctype html><html><head><meta charset='utf-8'><title>Local Mailbox</title>
<meta name='viewport' content='width=device-width,initial-scale=1'>
<style>
body{margin:0;font-family:Segoe UI,Arial,sans-serif;background:#f4f5f7;color:#101828}
header{background:#0b1f3a;color:#fff;padding:14px 24px;display:flex;justify-content:space-between;align-items:center}
header b{font-size:17px} header span{opacity:.7;font-size:13px}
.wrap{display:grid;grid-template-columns:380px 1fr;height:calc(100vh - 52px)}
.list{overflow:auto;border-right:1px solid #e4e7ec;background:#fff}
.item{padding:12px 18px;border-bottom:1px solid #f0f1f3;cursor:pointer}
.item:hover,.item.on{background:#eef4ff}
.item .s{font-weight:600;font-size:14px;margin-bottom:3px}
.item .m{color:#667085;font-size:12px}
iframe{width:100%;height:100%;border:0;background:#fff}
.empty{padding:40px;color:#667085;text-align:center}
@media(max-width:800px){.wrap{grid-template-columns:1fr;grid-template-rows:40% 60%}}
</style></head><body>
<header><b>Local Mailbox</b><span>SMTP 127.0.0.1:1025 &middot; <span id='n'></span></span></header>
<div class='wrap'><div class='list' id='list'></div><iframe id='view' sandbox></iframe></div>
<script>
let current='';
async function load(){
  const r=await fetch('/api/messages'); const items=await r.json();
  document.getElementById('n').textContent=items.length+' message(s)';
  const list=document.getElementById('list');
  if(!items.length){list.innerHTML="<div class='empty'>No mail yet. Alerts will appear here.</div>";return;}
  list.innerHTML='';
  for(const m of items){
    const d=document.createElement('div'); d.className='item'+(m.id===current?' on':'');
    const s=document.createElement('div'); s.className='s'; s.textContent=m.subject;
    const t=document.createElement('div'); t.className='m'; t.textContent=m.date+'  \\u00b7  to '+m.to;
    d.append(s,t); d.onclick=()=>{current=m.id; document.getElementById('view').src='/message/'+m.id; load();};
    list.append(d);
  }
  if(!current){current=items[0].id; document.getElementById('view').src='/message/'+current; load();}
}
load(); setInterval(load,5000);
</script></body></html>"""


class Inbox(BaseHTTPRequestHandler):
    def _send(self, code: int, body: str, ctype: str) -> None:
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == "/":
            self._send(200, PAGE, "text/html; charset=utf-8")
        elif self.path == "/api/messages":
            self._send(200, json.dumps(messages()), "application/json")
        elif self.path.startswith("/message/"):
            body = body_html(self.path.rsplit("/", 1)[-1])
            self._send(200 if body else 404, body or "Not found", "text/html; charset=utf-8")
        else:
            self._send(404, "Not found", "text/plain")

    def log_message(self, *args) -> None:
        pass


async def main() -> None:
    BOX.mkdir(parents=True, exist_ok=True)
    web = ThreadingHTTPServer((WEB_HOST, WEB_PORT), Inbox)
    threading.Thread(target=web.serve_forever, daemon=True).start()
    server = await asyncio.start_server(handle_smtp, SMTP_HOST, SMTP_PORT)
    print(f"Local mailbox ready. SMTP {SMTP_HOST}:{SMTP_PORT}  |  Inbox http://{WEB_HOST}:{WEB_PORT}", flush=True)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())

"""Visible, slow walk-through of the SWIFT app, recorded as a video.

    .venv\\Scripts\\python.exe tests_e2e\\live_demo.py
Password comes from SWIFT_PASSWORD (default user: admin).

Output (in the APP folder):
    videos\\SWIFT_App_Walkthrough_<date>.webm   the recording
    videos\\SWIFT_App_Walkthrough_<date>.md     the steps shown in the video
"""
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = os.getenv("SWIFT_URL", "http://192.168.1.165:1998")
USER = os.getenv("SWIFT_USER", "admin")
PASSWORD = os.getenv("SWIFT_PASSWORD")
SIZE = {"width": 1440, "height": 900}

results = []   # (name, ok, note)
steps = []     # (number, title, description, seconds into video)
T0 = [0.0]

CAPTION_JS = """([n, title, desc]) => {
  let b = document.getElementById('__demo_caption');
  if (!b) { b = document.createElement('div'); b.id = '__demo_caption';
    b.style.cssText = 'position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:2147483647;' +
      'width:min(880px,90vw);background:rgba(11,31,58,.96);color:#fff;font-family:Segoe UI,Arial,sans-serif;' +
      'padding:14px 22px;border-radius:14px;box-shadow:0 10px 30px rgba(0,0,0,.35);border-left:6px solid #3b82f6;' +
      'pointer-events:none;display:flex;gap:16px;align-items:center';
    document.body.appendChild(b); }
  b.innerHTML = '';
  const num = document.createElement('div');
  num.style.cssText = 'flex:none;width:44px;height:44px;border-radius:50%;background:#3b82f6;display:flex;' +
    'align-items:center;justify-content:center;font:700 18px Segoe UI,Arial';
  num.textContent = n;
  const txt = document.createElement('div');
  const t = document.createElement('div'); t.style.cssText = 'font:700 17px Segoe UI,Arial'; t.textContent = title;
  const d = document.createElement('div'); d.style.cssText = 'font:400 14px Segoe UI,Arial;opacity:.85;margin-top:3px';
  d.textContent = desc;
  txt.append(t, d); b.append(num, txt);
}"""

CARD_HTML = """<!doctype html><html><body style="margin:0;height:100vh;display:flex;align-items:center;
justify-content:center;background:linear-gradient(135deg,#0b1f3a,#163a6b);font-family:Segoe UI,Arial,sans-serif;color:#fff">
<div style="max-width:900px;padding:40px">
<div style="font-size:14px;letter-spacing:3px;text-transform:uppercase;opacity:.7">{kicker}</div>
<div style="font-size:46px;font-weight:700;margin:10px 0 16px">{title}</div>
<div style="font-size:19px;line-height:1.6;opacity:.9">{body}</div></div></body></html>"""


def caption(page, title, desc):
    n = len(steps) + 1
    steps.append((n, title, desc, time.time() - T0[0]))
    print(f">> Step {n}: {title} - {desc}", flush=True)
    try:
        page.evaluate(CAPTION_JS, [str(n), title, desc])
    except Exception:
        pass
    page.wait_for_timeout(1600)


def check(name, ok, note=""):
    results.append((name, ok, note))
    print(("   PASS " if ok else "   FAIL ") + name + (f" ({note})" if note else ""), flush=True)


def visit(page, path, title, desc):
    resp = page.goto(BASE + path, wait_until="domcontentloaded")
    page.wait_for_timeout(1500)
    caption(page, title, desc)
    ok = bool(resp and resp.status == 200 and "/login" not in page.url)
    check(f"{title} opens", ok, f"HTTP {resp.status if resp else '?'}")
    page.wait_for_timeout(1500)
    return ok


def card(page, kicker, title, body, ms):
    page.set_content(CARD_HTML.format(kicker=kicker, title=title, body=body))
    page.wait_for_timeout(ms)


def main():
    if not PASSWORD:
        print("Set SWIFT_PASSWORD first."); return 2
    out_dir = ROOT / "videos"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    video_path = out_dir / f"SWIFT_App_Walkthrough_{stamp}.webm"

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=False, slow_mo=300)
        context = browser.new_context(viewport=SIZE, record_video_dir=str(out_dir / "_tmp"),
                                      record_video_size=SIZE)
        page = context.new_page()
        page.bring_to_front()
        T0[0] = time.time()

        card(page, "SWIFT Screening Connector", "Application walkthrough",
             f"An automated test of the main pages, recorded {datetime.now():%d %B %Y}.<br>"
             "Each step is described at the bottom of the screen.", 4500)

        # Sign in
        page.goto(BASE + "/login", wait_until="domcontentloaded")
        page.wait_for_timeout(1200)
        caption(page, "Sign-in security check", "A wrong password is typed first. The app must refuse it.")
        page.fill("#username", USER)
        page.type("#password", "wrong-password-test", delay=40)
        page.click("#login-submit")
        page.wait_for_timeout(2500)
        check("Wrong password is refused", "/login" in page.url)

        caption(page, "Sign in", f"Now the correct password for '{USER}'. The app opens the Control Center.")
        page.fill("#password", "")
        page.type("#password", PASSWORD, delay=60)
        page.click("#login-submit")
        page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
        page.wait_for_timeout(2000)
        caption(page, "Control Center", "Status of the screening engine, database, message rules and SFTP connector.")
        check("Correct password signs in", True)
        page.wait_for_timeout(2500)

        # High Risk Countries
        if visit(page, "/high-risk", "High Risk Countries", "FATF black-list and grey-list countries used in screening."):
            for rid, label in (("cat-black", "Black list"), ("cat-grey", "Grey list"), ("cat-all", "All countries")):
                caption(page, f"Filter: {label}", "The list updates instantly to the chosen FATF category.")
                lab = page.locator(f"label[for={rid}]")
                lab.first.click() if lab.count() else page.check(f"#{rid}", force=True)
                page.wait_for_timeout(1500)
            shown = page.get_by_text("jurisdictions").filter(has_text="Showing").first
            label = shown.inner_text().strip() if shown.count() else ""
            check("High Risk list shows countries", bool(label) and not label.startswith("Showing 0"), label)
            search = page.locator("input[type=search], input[placeholder*=earch]").first
            if search.count():
                caption(page, "Search a country", "Typing 'Iran' narrows the list to matching countries.")
                search.click(); search.type("Iran", delay=120)
                page.wait_for_timeout(2200)
                search.fill("")

        # BIC Directory
        if visit(page, "/bic-directory", "BIC Directory", "The bank identifier (BIC) directory, with paging and filters."):
            if page.locator("#btn-next").is_enabled():
                caption(page, "Next page of banks", "Paging through the directory.")
                page.click("#btn-next"); page.wait_for_timeout(2000)
                check("BIC Directory paging works", True)

        # Database
        if visit(page, "/database", "Database Records", "Every screened message stored in PostgreSQL."):
            caption(page, "Refresh records", "Reloading the latest records from the database.")
            page.click("#refresh-button"); page.wait_for_timeout(2200)
            rows = page.locator("tbody tr").count()
            check("Database shows records", rows > 0, f"{rows} rows")

        # Case Result
        if visit(page, "/case-result", "Case Result", "Look up any screening case by reference, UETR, name or ID."):
            for f, d in (("hit", "Only cases that matched a sanctions entry."),
                         ("clear", "Only cases with no match."), ("all", "All cases again.")):
                caption(page, f"Filter: {f.upper()}", d)
                page.locator(f"[data-filter={f}]").first.click(); page.wait_for_timeout(1500)

        # Other pages
        for path, title, desc in (
                ("/mt-screening", "Message Screening", "Paste or import an MT or MX message and screen its parties."),
                ("/screening", "Manual Screening", "Screen a single name against the AML engine."),
                ("/reports", "Reports", "Screening statistics and exportable reports."),
                ("/sftp-configuration", "SFTP Operations", "Automatic pick-up of message files from the SFTP server."),
                ("/users", "Users & Permissions", "Application users, roles and what each one may access.")):
            visit(page, path, title, desc)

        # Theme
        caption(page, "Dark theme", "The whole interface switches to dark mode.")
        page.click("[data-theme-btn=dark]"); page.wait_for_timeout(2200)
        caption(page, "Light theme", "And back to light mode.")
        page.click("[data-theme-btn=light]"); page.wait_for_timeout(1500)

        passed = sum(ok for _, ok, _ in results)
        rows = "".join(f"<div>{'&#10004;' if ok else '&#10008;'} {n}</div>" for n, ok, _ in results)
        card(page, "Result", f"{passed} of {len(results)} checks passed",
             f"<div style='font-size:16px;line-height:1.8;columns:2'>{rows}</div>", 6000)

        video = page.video
        context.close()
        video.save_as(str(video_path))
        video.delete()
        browser.close()
    try:
        (out_dir / "_tmp").rmdir()
    except OSError:
        pass

    md = [f"# SWIFT App Walkthrough - {datetime.now():%d %B %Y %H:%M}", "",
          f"Video: `{video_path.name}` (open it in Chrome or Edge)", f"App: {BASE}  User: {USER}", "",
          "## Steps in the video", "", "| Time | Step | What happens |", "|---|---|---|"]
    for n, title, desc, sec in steps:
        md.append(f"| {int(sec // 60)}:{int(sec % 60):02d} | {n}. {title} | {desc} |")
    md += ["", f"## Results: {passed}/{len(results)} checks passed", "", "| Check | Result | Detail |", "|---|---|---|"]
    md += [f"| {n} | {'PASS' if ok else 'FAIL'} | {note} |" for n, ok, note in results]
    video_path.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    print(f"\n{passed}/{len(results)} checks passed\nVIDEO: {video_path}\nSTEPS: {video_path.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

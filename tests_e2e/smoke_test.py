"""Browser smoke test for the SWIFT Screening Connector.

Signs in, opens every page, records JavaScript errors and failed requests, and
saves a full-page screenshot of each page.

Usage (from the APP folder):
    $env:SWIFT_PASSWORD = '...'
    .venv\\Scripts\\python.exe tests_e2e\\smoke_test.py [--url http://192.168.1.165:1998] [--user admin] [--show]
Screenshots and report: logs\\smoke\\<timestamp>\\
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
# Redirects the app makes on purpose (page -> where it is now hosted).
EXPECTED_REDIRECTS = {"/mt-configuration": "/swift-configuration"}
# Requests that fail only because an outside system is down; reported as WARN.
EXTERNAL_CHECKS = {"/api/aml/test-connection": "AML matcher unreachable"}
PAGES = [
    ("Configuration", "/configuration"),
    ("Settings", "/settings"),
    ("MT Screening", "/mt-screening"),
    ("MT Configuration", "/mt-configuration"),
    ("SWIFT Configuration", "/swift-configuration"),
    ("Manual Screening", "/screening"),
    ("Database", "/database"),
    ("Case Result", "/case-result"),
    ("High Risk Countries", "/high-risk"),
    ("Users", "/users"),
    ("SFTP Configuration", "/sftp-configuration"),
    ("Reports", "/reports"),
    ("BIC Directory", "/bic-directory"),
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://192.168.1.165:1998")
    ap.add_argument("--user", default=os.getenv("SWIFT_USER", "admin"))
    ap.add_argument("--show", action="store_true", help="show the browser window")
    args = ap.parse_args()
    password = os.getenv("SWIFT_PASSWORD")
    if not password:
        print("Set the SWIFT_PASSWORD environment variable first.")
        return 2

    out = ROOT / "logs" / "smoke" / datetime.now().strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    base = args.url.rstrip("/")
    results = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show, slow_mo=150 if args.show else 0)
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        js_errors: list[str] = []
        bad_requests: list[str] = []
        page.on("pageerror", lambda e: js_errors.append(str(e).splitlines()[0][:200]))
        page.on("console", lambda m: m.type == "error" and js_errors.append(m.text[:200]))
        page.on("response", lambda r: r.status >= 400 and bad_requests.append(
            f"{r.status} {r.request.method} {r.url.replace(base, '')}"))

        # Sign in
        page.goto(f"{base}/login", wait_until="networkidle")
        page.fill("#username", args.user)
        page.fill("#password", password)
        page.click("#login-submit")
        try:
            page.wait_for_url(lambda u: "/login" not in u, timeout=15000)
        except Exception:
            page.screenshot(path=str(out / "00-login-failed.png"), full_page=True)
            msg = page.locator(".alert, [role=alert], .auth-error").first
            print("Sign-in FAILED:", (msg.inner_text() if msg.count() else "no error text shown").strip())
            browser.close()
            return 1
        print(f"Signed in as {args.user}; landed on {page.url.replace(base, '')}")

        for i, (name, path) in enumerate(PAGES, start=1):
            js_errors.clear(); bad_requests.clear()
            started = time.perf_counter()
            try:
                resp = page.goto(f"{base}{path}", wait_until="networkidle", timeout=30000)
                status = resp.status if resp else 0
            except Exception as exc:
                status = f"error: {type(exc).__name__}"
            ms = int((time.perf_counter() - started) * 1000)
            final = page.url.replace(base, "")
            shot = out / f"{i:02d}-{path.strip('/')}.png"
            page.screenshot(path=str(shot), full_page=True)
            landed = final.split("?")[0].split("#")[0]
            redirected = landed not in (path, EXPECTED_REDIRECTS.get(path))
            external = sorted({label for b in bad_requests for url, label in EXTERNAL_CHECKS.items() if url in b})
            real_bad = [b for b in bad_requests if not any(url in b for url in EXTERNAL_CHECKS)]
            real_js = [e for e in js_errors if "status of 502" not in e or real_bad]
            ok = status == 200 and not redirected and not real_js and not real_bad
            verdict = ("WARN" if external else "PASS") if ok else "FAIL"
            results.append((name, path, status, ms, final if redirected else "", real_js,
                            real_bad + [f"(external) {x}" for x in external], verdict, shot.name))
            print(f"{verdict}  {name:<22} {path:<22} {status} {ms:>5} ms"
                  + (f"  -> {final}" if redirected else "")
                  + (f"  JS errors: {len(real_js)}" if real_js else "")
                  + (f"  failed requests: {len(real_bad)}" if real_bad else "")
                  + (f"  ({', '.join(external)})" if external else ""))
        browser.close()

    lines = [f"# Smoke test {out.name}", "", f"Target: {base}  User: {args.user}", "",
             "| Result | Page | Path | HTTP | Load ms | Notes | Screenshot |", "|---|---|---|---|---|---|---|"]
    for name, path, status, ms, redir, errs, bad, verdict, shot in results:
        notes = "; ".join(([f"redirected to {redir}"] if redir else []) + [f"JS: {e}" for e in errs]
                          + [f"HTTP {b}" for b in bad]).replace("|", "/")
        lines.append(f"| {verdict} | {name} | {path} | {status} | {ms} | {notes} | {shot} |")
    passed = sum(r[7] != "FAIL" for r in results)
    warned = sum(r[7] == "WARN" for r in results)
    summary = f"{passed}/{len(results)} pages passed ({warned} with warnings from outside systems)."
    lines += ["", f"**{summary}**"]
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"\n{summary} Report and screenshots: {out}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())

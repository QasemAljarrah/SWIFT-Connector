"""Narrated walkthrough of the SWIFT app as a standard user, saved as MP4 with voice.

    $env:SWIFT_PASSWORD = '<password of the user>'
    .venv\\Scripts\\python.exe tests_e2e\\narrated_demo.py [--user test] [--voice "Microsoft Zira Desktop"]

Needs: Chrome, Playwright, imageio-ffmpeg (pip), Windows speech (built in).
Output: videos\\SWIFT_<user>_Walkthrough_<date>.mp4 and a matching .md with the steps.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import wave
from datetime import datetime
from pathlib import Path

import imageio_ffmpeg
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
BASE = os.getenv("SWIFT_URL", "http://192.168.1.165:1998")
SIZE = {"width": 1440, "height": 900}

# (title, caption line, spoken narration)
STEPS = {
    "intro": ("Welcome", "A guided tour of the SWIFT Screening Connector.",
              "Welcome. This is a guided tour of the SWIFT Screening Connector, "
              "seen through the eyes of a standard compliance officer."),
    "login": ("Sign in", "The officer signs in with their own account.",
              "First, the officer signs in with their own username and password."),
    "landing": ("Officer home page", "Standard users land on the pages their role allows.",
                "After signing in, the officer lands on the pages their role allows. "
                "Notice the menu only shows what this user may use."),
    "screening": ("Manual Screening", "Screen a single person or company name.",
                  "Manual screening checks a single person or company name against the sanctions engine."),
    "mt": ("Message Screening", "Paste or import a SWIFT MT or MX message to screen.",
           "Message screening takes a full SWIFT message, in MT or MX format, "
           "and screens every party in it."),
    "risk": ("High Risk Countries", "FATF black-list and grey-list jurisdictions.",
             "The high risk countries page lists the jurisdictions on the FATF black list and grey list."),
    "risk_black": ("Filter: Black list", "Countries under an FATF call for action.",
                   "Here is the black list: countries under an FATF call for action."),
    "risk_grey": ("Filter: Grey list", "Countries under increased monitoring.",
                  "And the grey list: countries under increased monitoring."),
    "risk_search": ("Search", "Typing a name narrows the list instantly.",
                    "The search box narrows the list as you type."),
    "bic": ("BIC Directory", "Look up banks by their BIC code.",
            "The BIC directory lets the officer look up any bank by its identifier code."),
    "cases": ("Case Result", "Review screening cases and their outcome.",
              "In case result, the officer reviews screening cases and their outcome."),
    "cases_hit": ("Filter: HIT", "Cases that matched a sanctions entry.",
                  "Filtering on hits shows only cases that matched a sanctions entry and need a decision."),
    "reports": ("Reports", "Screening statistics and exports.",
                "Reports summarise screening activity and can be exported."),
    "blocked": ("Access control", "Admin pages are blocked for this user.",
                "Finally, a security check. The officer tries to open the user administration page. "
                "Access is refused, because this role is not allowed there."),
    "logout": ("Sign out", "The session ends and the login page returns.",
               "The officer signs out, and the session ends."),
    "outro": ("Done", "End of the tour.",
              "That completes the tour. Thank you for watching."),
}

CAPTION_JS = """([n, title, desc]) => {
  let b = document.getElementById('__demo_caption');
  if (!b) { b = document.createElement('div'); b.id = '__demo_caption';
    b.style.cssText = 'position:fixed;left:50%;bottom:22px;transform:translateX(-50%);z-index:2147483647;' +
      'width:min(880px,90vw);background:rgba(11,31,58,.96);color:#fff;font-family:Segoe UI,Arial,sans-serif;' +
      'padding:14px 22px;border-radius:14px;box-shadow:0 10px 30px rgba(0,0,0,.35);border-left:6px solid #10b981;' +
      'pointer-events:none;display:flex;gap:16px;align-items:center';
    document.body.appendChild(b); }
  b.innerHTML = '';
  const num = document.createElement('div');
  num.style.cssText = 'flex:none;width:44px;height:44px;border-radius:50%;background:#10b981;display:flex;' +
    'align-items:center;justify-content:center;font:700 18px Segoe UI,Arial';
  num.textContent = n;
  const txt = document.createElement('div');
  const t = document.createElement('div'); t.style.cssText = 'font:700 17px Segoe UI,Arial'; t.textContent = title;
  const d = document.createElement('div'); d.style.cssText = 'font:400 14px Segoe UI,Arial;opacity:.85;margin-top:3px';
  d.textContent = desc;
  txt.append(t, d); b.append(num, txt);
}"""

CARD_HTML = """<!doctype html><html><body style="margin:0;height:100vh;display:flex;align-items:center;
justify-content:center;background:linear-gradient(135deg,#0b1f3a,#0f5132);font-family:Segoe UI,Arial,sans-serif;color:#fff">
<div style="max-width:900px;padding:40px">
<div style="font-size:14px;letter-spacing:3px;text-transform:uppercase;opacity:.7">{kicker}</div>
<div style="font-size:46px;font-weight:700;margin:10px 0 16px">{title}</div>
<div style="font-size:19px;line-height:1.6;opacity:.9">{body}</div></div></body></html>"""


def synthesize(voice: str, folder: Path) -> dict[str, float]:
    """Render every narration line to WAV with Windows speech; return durations in seconds."""
    jobs = [{"key": k, "text": v[2], "path": str(folder / f"{k}.wav")} for k, v in STEPS.items()]
    jobs_file = folder / "jobs.json"
    jobs_file.write_text(json.dumps(jobs), encoding="utf-8")
    ps = (
        "Add-Type -AssemblyName System.Speech;"
        f"$jobs = Get-Content -Raw -Encoding UTF8 '{jobs_file}' | ConvertFrom-Json;"
        "foreach ($j in $jobs) { $s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
        f"  $s.SelectVoice('{voice}'); $s.Rate = 0;"
        "  $s.SetOutputToWaveFile($j.path); $s.Speak($j.text); $s.Dispose() }"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    out = {}
    for j in jobs:
        with wave.open(j["path"]) as w:
            out[j["key"]] = w.getnframes() / w.getframerate()
    return out


class Recorder:
    def __init__(self, page, durations):
        self.page, self.durations = page, durations
        self.t0 = time.time()
        self.cues: list[tuple[str, float]] = []   # (step key, seconds into video)
        self.log: list[tuple[int, str, str, float]] = []
        self._end = 0.0

    def step(self, key: str, caption: bool = True) -> None:
        """Wait for the previous narration to finish, then start this one."""
        wait = self._end - time.time()
        if wait > 0:
            self.page.wait_for_timeout(int(wait * 1000))
        title, desc, _ = STEPS[key]
        at = time.time() - self.t0
        self.cues.append((key, at))
        self.log.append((len(self.log) + 1, title, desc, at))
        print(f">> {len(self.log):>2}. {title}", flush=True)
        if caption:
            try:
                self.page.evaluate(CAPTION_JS, [str(len(self.log)), title, desc])
            except Exception:
                pass
        self._end = time.time() + self.durations[key] + 0.6

    def finish(self) -> None:
        wait = self._end - time.time()
        if wait > 0:
            self.page.wait_for_timeout(int(wait * 1000) + 800)


def card(page, kicker, title, body):
    page.set_content(CARD_HTML.format(kicker=kicker, title=title, body=body))


def go(page, path, rec=None):
    if rec is not None:
        rec.finish()          # let the previous narration end before the screen changes
    resp = page.goto(BASE + path, wait_until="domcontentloaded")
    page.wait_for_timeout(1200)
    return resp


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--user", default=os.getenv("SWIFT_USER", "test"))
    ap.add_argument("--voice", default="Microsoft Zira Desktop")
    args = ap.parse_args()
    password = os.getenv("SWIFT_PASSWORD")
    if not password:
        print("Set SWIFT_PASSWORD to the password of the user first."); return 2

    out_dir = ROOT / "videos"
    out_dir.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    final = out_dir / f"SWIFT_{args.user}_Walkthrough_{stamp}.mp4"
    checks: list[tuple[str, bool, str]] = []

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        print("Generating narration...", flush=True)
        durations = synthesize(args.voice, tmp)

        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", headless=False, slow_mo=250)
            context = browser.new_context(viewport=SIZE, record_video_dir=str(tmp / "raw"), record_video_size=SIZE)
            page = context.new_page()
            page.bring_to_front()
            rec = Recorder(page, durations)

            card(page, "SWIFT Screening Connector", "Officer walkthrough",
                 f"Signed in as <b>{args.user}</b> &middot; {datetime.now():%d %B %Y}")
            rec.step("intro", caption=False)

            go(page, "/login", rec)
            rec.step("login")
            page.fill("#username", args.user)
            page.type("#password", password, delay=70)
            page.click("#login-submit")
            try:
                page.wait_for_url(lambda u: "/login" not in u, timeout=20000)
            except Exception:
                print("Sign-in failed: check the password."); browser.close(); return 1
            page.wait_for_timeout(1200)
            rec.step("landing")
            checks.append(("Officer signs in", True, page.url.replace(BASE, "")))

            for key, path in (("screening", "/screening"), ("mt", "/mt-screening")):
                resp = go(page, path, rec)
                rec.step(key)
                checks.append((STEPS[key][0] + " opens", bool(resp and resp.ok and "/login" not in page.url), ""))

            resp = go(page, "/high-risk", rec)
            rec.step("risk")
            checks.append(("High Risk Countries opens", bool(resp and resp.ok), ""))
            for key, rid in (("risk_black", "cat-black"), ("risk_grey", "cat-grey")):
                rec.step(key)
                page.locator(f"label[for={rid}]").first.click()
            rec.step("risk_search")
            page.locator(f"label[for=cat-all]").first.click()
            search = page.locator("input[type=search], input[placeholder*=earch]").first
            if search.count():
                search.click(); search.type("Iran", delay=140)

            resp = go(page, "/bic-directory", rec)
            rec.step("bic")
            checks.append(("BIC Directory opens", bool(resp and resp.ok), ""))

            resp = go(page, "/case-result", rec)
            rec.step("cases")
            checks.append(("Case Result opens", bool(resp and resp.ok), ""))
            rec.step("cases_hit")
            page.locator("[data-filter=hit]").first.click()

            resp = go(page, "/reports", rec)
            rec.step("reports")
            checks.append(("Reports opens", bool(resp and resp.ok), ""))

            rec.finish()
            resp = go(page, "/users", rec)
            rec.step("blocked")
            landed = page.url.replace(BASE, "")
            blocked = not landed.startswith("/users") or (resp is not None and resp.status in (401, 403))
            checks.append(("Users admin page is blocked for this user", blocked, f"sent to {landed}"))

            rec.finish()
            rec.step("logout")
            out = page.locator("#logout, #case-logout").first
            if out.count() and out.is_visible():
                out.click()
            else:
                page.goto(BASE + "/login")
            page.wait_for_timeout(1500)

            passed = sum(ok for _, ok, _ in checks)
            rows = "".join(f"<div>{'&#10004;' if ok else '&#10008;'} {n}</div>" for n, ok, _ in checks)
            rec.finish()
            card(page, "Result", f"{passed} of {len(checks)} checks passed",
                 f"<div style='font-size:16px;line-height:1.8'>{rows}</div>")
            rec.step("outro", caption=False)
            rec.finish()

            video = page.video
            context.close()
            raw = tmp / "walkthrough.webm"
            video.save_as(str(raw))
            browser.close()

        # Mix every narration clip at its cue time and encode MP4 (H.264 + AAC).
        print("Adding the voice track...", flush=True)
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        cmd = [ffmpeg, "-y", "-loglevel", "error", "-i", str(raw)]
        parts = []
        for i, (key, at) in enumerate(rec.cues, start=1):
            cmd += ["-i", str(tmp / f"{key}.wav")]
            ms = max(0, int(at * 1000))
            parts.append(f"[{i}:a]aresample=44100,adelay={ms}|{ms}[a{i}]")
        mix = "".join(f"[a{i}]" for i in range(1, len(rec.cues) + 1))
        parts.append(f"{mix}amix=inputs={len(rec.cues)}:normalize=0:dropout_transition=0,volume=1.3[aout]")
        cmd += ["-filter_complex", ";".join(parts), "-map", "0:v", "-map", "[aout]",
                "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "160k", "-shortest", "-movflags", "+faststart", str(final)]
        subprocess.run(cmd, check=True)

    md = [f"# SWIFT walkthrough as '{args.user}' - {datetime.now():%d %B %Y %H:%M}", "",
          f"Video: `{final.name}` (with narration, voice: {args.voice})", f"App: {BASE}", "",
          "## Steps", "", "| Time | Step | On screen | Narration |", "|---|---|---|---|"]
    for (n, title, desc, at), (key, _) in zip(rec.log, rec.cues):
        md.append(f"| {int(at // 60)}:{int(at % 60):02d} | {n}. {title} | {desc} | {STEPS[key][2]} |")
    md += ["", f"## Results: {passed}/{len(checks)} checks passed", "", "| Check | Result | Detail |", "|---|---|---|"]
    md += [f"| {n} | {'PASS' if ok else 'FAIL'} | {note} |" for n, ok, note in checks]
    final.with_suffix(".md").write_text("\n".join(md), encoding="utf-8")
    print(f"\n{passed}/{len(checks)} checks passed\nVIDEO: {final}\nSTEPS: {final.with_suffix('.md')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

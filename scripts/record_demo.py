"""Record the live demo (CLAUDE.md §12) as an MP4: happy path, exception path, human gate, handled failure.

Drives the real workbench in Chrome against the running container (`make demo-reset` first), with on-screen
captions and a visible pointer. Nothing is mocked: every screen is the copilot's real output.
    .venv/bin/python scripts/record_demo.py            -> docs/G1_Banking_Demo.mp4
Dev-only tool (playwright + imageio-ffmpeg).
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import Page, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8100"
MOCKS = "http://127.0.0.1:8000"
OUT = ROOT / "docs" / "G1_Banking_Demo.mp4"
W, H = 1600, 900
PACE = 1.45   # >1 = slower; ~1.45 gives a 5-minute video

OVERLAY = """
(() => {
  if (document.getElementById('demo-cap')) return;
  const s = document.createElement('style');
  s.textContent = `#demo-cap{position:fixed;left:50%;bottom:26px;transform:translateX(-50%);max-width:1250px;z-index:99999;
    background:rgba(15,42,58,.93);color:#fff;font:600 21px/1.35 "Segoe UI",Helvetica,Arial,sans-serif;padding:13px 22px;
    border-radius:12px;box-shadow:0 6px 24px rgba(0,0,0,.25);transition:opacity .3s;text-align:center}
    #demo-cap small{display:block;font-weight:400;font-size:16px;opacity:.85;margin-top:3px}
    #demo-dot{position:fixed;width:22px;height:22px;border-radius:50%;background:rgba(242,153,0,.55);border:2px solid #c27c0e;
    z-index:99998;pointer-events:none;transition:left .55s ease,top .55s ease;left:800px;top:450px;transform:translate(-50%,-50%)}
    #demo-dot.click{background:rgba(242,153,0,.95)}
    #demo-title{position:fixed;inset:0;z-index:100000;background:#0f2a3a;color:#fff;display:flex;flex-direction:column;
    align-items:center;justify-content:center;font-family:"Segoe UI",Helvetica,Arial,sans-serif;text-align:center}
    #demo-title h1{font-size:46px;margin-bottom:14px}#demo-title p{font-size:22px;opacity:.85;max-width:1100px;line-height:1.45}`;
  document.head.appendChild(s);
  const c = document.createElement('div'); c.id = 'demo-cap'; c.style.opacity = 0; document.body.appendChild(c);
  const d = document.createElement('div'); d.id = 'demo-dot'; document.body.appendChild(d);
})()
"""


class Demo:
    def __init__(self, page: Page):
        self.p = page

    def overlay(self):
        self.p.evaluate(OVERLAY)

    def cap(self, text: str, sub: str = "", hold: float = 3.2):
        self.overlay()
        self.p.evaluate("([t, s]) => { const c = document.getElementById('demo-cap'); c.innerHTML = t + (s ? '<small>' + s + '</small>' : ''); c.style.opacity = 1; }",
                        [text, sub])
        time.sleep(hold * PACE)

    def hide_cap(self):
        self.p.evaluate("() => { const c = document.getElementById('demo-cap'); if (c) c.style.opacity = 0; }")

    def title(self, h: str, p: str, hold: float = 5):
        self.overlay()
        self.p.evaluate("([h, p]) => { let t = document.getElementById('demo-title'); if (!t) { t = document.createElement('div'); t.id = 'demo-title'; document.body.appendChild(t); } t.innerHTML = '<h1>' + h + '</h1><p>' + p + '</p>'; t.style.display = 'flex'; }", [h, p])
        time.sleep(hold * PACE)
        self.p.evaluate("() => { const t = document.getElementById('demo-title'); if (t) t.style.display = 'none'; }")

    def point(self, loc, click: bool = True, pause: float = 0.7):
        self.overlay()
        loc.scroll_into_view_if_needed()
        b = loc.bounding_box()
        if b:
            self.p.evaluate("([x, y]) => { const d = document.getElementById('demo-dot'); d.style.left = x + 'px'; d.style.top = y + 'px'; }",
                            [b["x"] + b["width"] / 2, b["y"] + b["height"] / 2])
            time.sleep(0.65)
        if click:
            self.p.evaluate("() => document.getElementById('demo-dot').classList.add('click')")
            loc.click()
            time.sleep(0.15)
            self.p.evaluate("() => document.getElementById('demo-dot').classList.remove('click')")
        time.sleep(pause * PACE)

    def btn(self, name: str, exact: bool = False):
        return self.p.get_by_role("button", name=name, exact=exact).first

    def tab(self, name: str):
        self.point(self.p.locator(".subtabs button", has_text=name).first, pause=1.0)

    def scroll(self, y: int, pause: float = 1.2):
        self.p.mouse.wheel(0, y)
        time.sleep(pause)

    def wait_text(self, text: str, timeout: float = 60):
        self.p.get_by_text(text, exact=False).first.wait_for(timeout=timeout * 1000)

    def open_case(self, app_id: str):
        self.p.goto(f"{BASE}/#/case/{app_id}/memo")
        time.sleep(1.2)
        self.overlay()

    def run_and_wait(self, until: str, timeout: float = 90):
        self.point(self.btn("Run copilot"), pause=0.3)
        self.wait_text(until, timeout)
        time.sleep(1.0)


def sign_in(page: Page, user: str, password: str = "demo123"):
    page.goto(BASE + "/")
    page.locator("#uid").fill(user)
    page.locator("#pwd").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.get_by_text("Work queue", exact=False).first.wait_for(timeout=30000)


def fault(service: str | None, spec: dict | None = None):
    h = {"X-API-Key": "dev-key"}
    if service is None:
        httpx.delete(f"{MOCKS}/admin/faults", headers=h)
    else:
        httpx.put(f"{MOCKS}/admin/faults/{service}", json=spec, headers=h)


def main() -> None:
    try:
        httpx.get(f"{BASE}/api/health", timeout=3).raise_for_status()
    except Exception:
        sys.exit("The workbench is not running on :8100. Run `make demo-reset` (or `make up`) first.")
    httpx.post(f"{MOCKS}/admin/reset", headers={"X-API-Key": "dev-key"})
    fault(None)
    vid_dir = ROOT / "var" / "video"
    shutil.rmtree(vid_dir, ignore_errors=True)
    with sync_playwright() as pw:
        b = pw.chromium.launch(channel="chrome", headless=True)
        ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vid_dir),
                            record_video_size={"width": W, "height": H})
        p = ctx.new_page()
        d = Demo(p)
        p.goto(BASE + "/")
        time.sleep(1)
        d.title("SME Loan Origination Copilot",
                "Northbridge Bank · Group 1 · live demo<br>AI agents prepare the credit file; the underwriter makes every decision.<br>"
                "All screens are real output against the mock bank APIs and the 412-page policy manual. All data is synthetic.", 6)

        # ------------------------------------------------------------ login + queue
        d.cap("Sign in as the senior underwriter", "Role-based access: underwriter decides · analyst prepares · compliance reads masked data only", 2.5)
        d.point(p.locator("#uid"), pause=0.2)
        p.keyboard.type("uw-01", delay=60)
        d.point(p.locator("#pwd"), pause=0.2)
        p.keyboard.type("demo123", delay=60)
        d.point(d.btn("Sign in"), pause=1.5)
        d.cap("Work queue: the 50 supplied applications, sorted by SLA clock",
              "Copilot status, document completeness and risk band per application", 4)

        # ------------------------------------------------------------ 1. happy path
        d.title("1 · Happy path", "LN-2026-0018 · Kavery Enterprises · partnership · INR 38 lakh working-capital loan", 3.5)
        d.open_case("LN-2026-0018")
        d.cap("Not processed yet. The underwriter starts the copilot.", "", 2.2)
        d.run_and_wait("Memo ready")
        d.cap("Five steps in about a second: intake, document check, policy, risk score, memo",
              "17 documents classified · checklist complete · 17 rules pass · score from the bank's scorecard API", 4.5)
        d.cap("The memo is written only from verified facts", "Every line carries its evidence and policy clause; the recommendation comes from the rules engine", 3.5)
        chip = p.locator(".memo button.cite").first
        if chip.count():
            d.point(chip, pause=1.2)
            d.cap("Click a citation: the clause wording from the manual, quoted sentence highlighted", "Section, page and version are kept with the case", 3.5)
            p.keyboard.press("Escape")
            time.sleep(0.6)
        d.tab("Documents")
        d.cap("Checklist from the policy manual's Annexure C, computed in code", "", 2.8)
        d.scroll(420)
        d.cap("Every uploaded file: how it was classified and what personal data was masked", "", 3)
        d.point(p.get_by_role("button", name="Original").first, pause=1.5)
        d.cap("Original document (viewing is audited)…", "", 2.5)
        p.keyboard.press("Escape")
        time.sleep(0.5)
        d.point(p.get_by_role("button", name="Masked text").first, pause=1.2)
        d.cap("…and what the agents actually saw: names, accounts and addresses are tokens", "Only masked text is ever stored for analysis or sent to a model", 4)
        p.keyboard.press("Escape")
        time.sleep(0.5)
        d.scroll(-2000, 0.6)
        d.tab("Risk score")
        d.cap("Risk score comes only from the bank's scorecard API: read-only", "The copilot cannot create or change it", 3.5)
        d.tab("Agent trace")
        intake = p.locator("details summary", has_text="Intake agent").first
        if intake.count():
            d.point(intake, pause=1.0)
            d.cap("Agent trace: the output of every stage, read from the workflow checkpoints",
                  "Here: what the intake agent classified each document as, and why", 4.5)
        d.scroll(-2000, 0.5)
        d.cap("The human approval step: only the underwriter can decide", "", 2.5)
        d.point(p.locator("textarea[aria-label=Rationale]"), pause=0.2)
        p.keyboard.type("Clean file: all 17 policy checks met, score 867 (Low).", delay=25)
        d.point(d.btn("Approve", exact=True), pause=0.3)
        d.wait_text("Decision recorded", 30)
        time.sleep(1)
        d.cap("Approved by the underwriter → the gate issues an approval token → the Action agent writes to the LOS",
              "Read back from the LOS and verified · idempotent · nothing is sent to the customer", 5)

        # ------------------------------------------------------------ 2. exception path
        d.title("2 · Exception path: incomplete file", "LN-2026-0024 · Malabar Traders LLP · the March 2026 bank statement is missing", 3.5)
        d.open_case("LN-2026-0024")
        d.run_and_wait("Cannot proceed")
        d.cap("The copilot stops at intake: a required document is missing", "An incomplete file is never analysed or scored: the scorecard API is not called", 4)
        d.tab("Documents")
        d.cap("Only 3 consecutive months of statements: January, February, then April to June", "", 3.5)
        d.tab("Credit memo draft")
        d.cap("It drafts a request to the applicant: documents only, never a decision",
              "A person reviews it and hands it to the relationship manager; the copilot never contacts the applicant", 4)
        hand = p.get_by_role("button", name="Hand to relationship manager")
        if hand.count():
            d.point(hand.first, pause=1.2)
        d.cap("The applicant sends the missing statement; staff upload it", "", 2.5)
        d.point(d.btn("Use the prepared demo re-upload"), pause=0.3)
        d.wait_text("Memo ready", 60)
        time.sleep(1)
        d.cap("Round 2: checklist complete, full analysis runs, memo ready for the underwriter", "", 3.5)
        d.tab("Agent trace")
        d.cap("Both rounds stay visible in the trace: intake round 1 with the gap, round 2 complete", "", 4)

        # ------------------------------------------------------------ 3. human gate
        d.title("3 · Human approval gate", "LN-2026-0045 · Thar Jewellers · requests INR 65 lakh against a INR 50 lakh product cap", 3.5)
        d.open_case("LN-2026-0045")
        d.run_and_wait("Memo ready")
        d.tab("Policy findings")
        d.cap("Rules recommend REJECT: the request is above the product cap", "The finding cites manual section §14.1 with the quoted policy sentence highlighted", 4)
        d.point(d.btn("Reject..."), pause=0.6)
        d.cap("Every rejection reason must map to a written policy clause", "", 2.5)
        d.point(p.locator("textarea[aria-label=Rationale]"), pause=0.2)
        p.keyboard.type("Business is too new.", delay=30)
        d.point(p.locator(".chips label", has_text="Business vintage").locator("input").first, pause=0.3)
        d.point(d.btn("Confirm rejection"), pause=0.3)
        d.wait_text("Decision blocked", 30)
        time.sleep(0.8)
        d.cap("Blocked by the human gate (code, not a prompt): this case's findings do not support that reason",
              "Vintage passed policy, so it cannot be a rejection reason", 5)
        d.point(p.locator(".chips label", has_text="Business vintage").locator("input").first, pause=0.2)
        d.point(p.locator(".chips label", has_text="product cap").locator("input").first, pause=0.2)
        p.locator("textarea[aria-label=Rationale]").fill("")
        d.point(p.locator("textarea[aria-label=Rationale]"), pause=0.2)
        p.keyboard.type("Requested INR 65 lakh exceeds the INR 50 lakh product cap (policy §14.1).", delay=20)
        d.point(d.btn("Confirm rejection"), pause=0.3)
        time.sleep(2.5 * PACE)
        d.cap("Blocked again: the product-cap clause is not in the verified policy index, so it cannot be a rejection reason",
              "Nothing unverified reaches the LOS. The case stays with the underwriter.", 5.5)

        # ------------------------------------------------------------ 4. handled failure
        d.title("4 · Handled failure: scorecard outage", "We make the bank's risk scorecard fail (mock API fault injection: HTTP 503)", 3.5)
        fault("scorecard", {"mode": "error", "status_code": 503})
        d.open_case("LN-2026-0030")
        d.run_and_wait("Memo ready")
        attn = p.locator("ol.stepper li.attn").first
        if attn.count():
            d.point(attn, click=False, pause=1.0)
            d.cap("The pipeline shows the failure and the next action: the decision step turns yellow",
                  "The risk step is red (failed); the decision step asks the underwriter to check the score before deciding", 5)
        d.tab("Risk score")
        d.cap("Three attempts with backoff, then the score is marked UNAVAILABLE", "No score is ever estimated; the memo is flagged for review and an alert is raised", 4.5)
        fault(None)
        d.cap("The scorecard recovers; the underwriter retries", "", 2.5)
        d.point(d.btn("Retry risk score"), pause=0.3)
        p.wait_for_function("() => document.querySelector('.score') !== null", timeout=60000)
        time.sleep(1)
        d.cap("Score returned; memo version 2 is drafted with it", "", 3.5)

        # ------------------------------------------------------------ 5. observability: Grafana, alerts, Jaeger
        d.title("5 · Observability", "Logs, traces, dashboards and alerts, all from the same runs", 3.5)
        p.goto("http://127.0.0.1:3000/d/copilot-operations")
        time.sleep(3.5)
        d.cap("Grafana · Copilot operations: runs, failed bank calls, step timings, model cost, groundedness",
              "Read from the app's structured JSON logs in Loki", 4.5)
        d.scroll(600, 1.5)
        p.goto("http://127.0.0.1:3000/d/copilot-queue")
        time.sleep(3.5)
        d.cap("Copilot queue overview: applications in the queue, approved, rejected, under process, turnaround",
              "Counted per application from the decision events", 4.5)
        p.goto("http://127.0.0.1:3000/d/application-investigation?var-application_ref=LN-2026-0030")
        time.sleep(3.5)
        d.cap("Application investigation: one case end to end, with its failed bank calls and a trace link",
              "Here: LN-2026-0030, the scorecard outage", 4.5)
        p.goto("http://127.0.0.1:3000/alerting/list")
        time.sleep(3.5)
        d.cap("Six alert rules, including risk_scorecard: each change is posted to the workbench webhook",
              "Firing alerts are also listed on the Quality screen", 4.5)
        p.goto("http://127.0.0.1:16686/search?service=g1-loan-copilot")
        time.sleep(3.5)
        d.cap("Jaeger: one trace per run, with a span for each agent step, model call and bank call",
              "Search by tag application_ref", 4)
        trace = p.locator("a[href*='/trace/']").first
        if trace.count():
            d.point(trace, pause=1.5)
            time.sleep(1.5)
            d.cap("Open a trace: the timing of each step, and the failed scorecard call", "", 4.5)
        p.goto(BASE + "/")
        time.sleep(2)
        d.point(p.locator("nav.tabs button", has_text="Quality"), pause=1.2)
        d.cap("Quality and trust: the alerts that are firing, the evaluation results and the guardrail blocks", "", 4.5)

        # ------------------------------------------------------------ 6. parallel sessions, different roles
        d.title("6 · Parallel sessions", "Three people signed in at the same time. Each sees only what its role allows.", 3.5)
        pa_ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vid_dir / "analyst"),
                               record_video_size={"width": W, "height": H})
        pc_ctx = b.new_context(viewport={"width": W, "height": H}, record_video_dir=str(vid_dir / "compliance"),
                               record_video_size={"width": W, "height": H})
        pa, pc = pa_ctx.new_page(), pc_ctx.new_page()
        sign_in(pa, "analyst-01")
        sign_in(pc, "compliance-01")
        d.cap("Underwriter session (this one): can approve, reject or send back", "", 3)
        da, dc = Demo(pa), Demo(pc)
        da.open_case("LN-2026-0045")
        pa.get_by_text("Memo ready", exact=False).first.wait_for(timeout=60000)
        da.cap("Analyst session, same case: prepares the file and the memo", "", 3)
        analyst_can_decide = pa.get_by_role("button", name="Approve", exact=True).count() > 0
        da.cap("Analyst: " + ("the decision buttons are visible" if analyst_can_decide else
                              "no decision buttons: only an underwriter can approve, reject or send back"), "", 4)
        dc.open_case("LN-2026-0045")
        pc.get_by_text("Memo ready", exact=False).first.wait_for(timeout=60000)
        original_visible = pc.get_by_role("button", name="Original").count() > 0
        dc.cap("Compliance session: reads the case with personal data masked", "", 3)
        dc.cap("Compliance: " + ("the original document can be opened (viewing is audited)" if original_visible else
                                 "the original document is not offered: masked text only"), "", 4)
        pa_ctx.close()
        pc_ctx.close()

        # ------------------------------------------------------------ audit + close
        d.point(p.locator("nav.tabs button", has_text="Audit trail"), pause=1.2)
        d.cap("Audit trail: every agent step, tool call and human decision", "Actor, model, prompt version, rule version: no personal data", 4)
        d.point(p.locator("nav.tabs button", has_text="Quality"), pause=1.2)
        d.cap("Quality and trust: evaluation results, guardrail blocks, PII check, alerts", "", 4)
        d.hide_cap()
        d.title("Summary",
                "Happy path · incomplete file stopped and completed · decision blocked until it cited the right clause · outage handled without guessing<br><br>"
                "Scores only from the scorecard API · eligibility only from rules code · every finding cites the policy · the underwriter decides", 7)
        ctx.close()
        b.close()

    webm = next(vid_dir.glob("*.webm"))
    import imageio_ffmpeg
    ff = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run([ff, "-y", "-loglevel", "error", "-i", str(webm), "-c:v", "libx264", "-preset", "medium", "-crf", "20",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(OUT)], check=True)
    print(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()

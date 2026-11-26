"""Capture workbench screenshots for docs/screenshots (needs `make up` and Chrome; dev-only tool).
    uv run python scripts/screenshots.py"""
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8100"
OUT = Path(__file__).resolve().parents[1] / "docs" / "screenshots"
SHOTS = [("02_queue", "#/queue"), ("03_case_memo_happy_path", "#/case/LN-2026-0018/memo"),
         ("04_agent_trace_two_rounds", "#/case/LN-2026-0024/trace"), ("05_documents_missing_round1", "#/case/LN-2026-0003/memo"),
         ("06_policy_deviation_highlighted", "#/case/LN-2026-0004/policy"), ("07_reject_clause_mapped", "#/case/LN-2026-0045/memo"),
         ("08_risk_unavailable", "#/case/LN-2026-0030/risk"), ("09_documents_uploaded", "#/case/LN-2026-0019/docs"),
         ("10_audit_trail", "#/audit/LN-2026-0018"), ("11_quality_dashboard", "#/quality")]

with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1440, "height": 950})
    pg.goto(BASE + "/")
    time.sleep(1)
    OUT.mkdir(parents=True, exist_ok=True)
    pg.screenshot(path=str(OUT / "01_login.png"))
    pg.fill("input >> nth=0", "uw-01")
    pg.fill("input[type=password]", "demo123")
    pg.keyboard.press("Enter")
    time.sleep(1.2)
    for name, h in SHOTS:
        pg.goto(BASE + "/" + h)
        time.sleep(1.6)
        if "trace" in h:
            for d in pg.query_selector_all("details")[:3]:
                d.evaluate("e => e.open = true")
            time.sleep(0.3)
        pg.screenshot(path=str(OUT / f"{name}.png"), full_page=False)
        print("saved", name)
    b.close()

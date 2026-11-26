"""Render scripts/slides/*.html to docs/slides/*.png (3840x2160) for the deck. Dev-only (Chrome + playwright)."""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "slides"
OUT.mkdir(parents=True, exist_ok=True)
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=2)
    for f in sorted((ROOT / "scripts" / "slides").glob("*.html")):
        pg.goto(f.as_uri())
        over = pg.evaluate("() => { const pg=document.querySelector('.page'); return [...document.querySelectorAll('.box,.kpi')]"
                           ".filter(e => e.scrollHeight > e.clientHeight + 1 || e.getBoundingClientRect().bottom > 1040)"
                           ".map(e => (e.querySelector('h3,.l')||e).textContent.trim().slice(0,40)) }")
        pg.screenshot(path=str(OUT / f"{f.stem}.png"), clip={"x": 0, "y": 0, "width": 1920, "height": 1080})
        print(f.stem, "overflow:", over or "none")
    b.close()

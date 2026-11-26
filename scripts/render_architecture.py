"""Render scripts/architecture_diagram.html to slide-ready files in docs/ (16:9).
    uv run python scripts/render_architecture.py   (needs Chrome + playwright, dev-only)"""
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "scripts" / "architecture_diagram.html"
with sync_playwright() as p:
    b = p.chromium.launch(channel="chrome", headless=True)
    pg = b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=2)
    pg.goto(SRC.as_uri())
    pg.screenshot(path=str(ROOT / "docs" / "G1_Banking_Architecture.png"), clip={"x": 0, "y": 0, "width": 1920, "height": 1080})
    pg.pdf(path=str(ROOT / "docs" / "G1_Banking_Architecture.pdf"), width="1920px", height="1080px", print_background=True,
           page_ranges="1")
    over = pg.evaluate("() => [...document.querySelectorAll('.box,.step,.g')].filter(e => e.scrollHeight > e.clientHeight + 1)"
                       ".map(e => (e.querySelector('h3,h4,strong')||e).textContent.trim().slice(0,40))")
    print("overflowing boxes:", over or "none")
    b.close()
print("wrote docs/G1_Banking_Architecture.png (3840x2160) and .pdf")

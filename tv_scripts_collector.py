#!/usr/bin/env python3
"""
tv_scripts_collector.py
=======================
Erfasst öffentlich zugängliche Skripte von https://de.tradingview.com/scripts/
für angegebene Seitenbereiche (z. B. Pilot Seiten 1-2, später 1-42) und
extrahiert Open-Source-Pine-Quellcodes via Playwright Chromium in
knowledge_base/tv_scripts_pilot/.
"""

from __future__ import annotations

import argparse
import json
import re
import time
import urllib.request
from datetime import datetime, timezone
from html import unescape
from pathlib import Path
from typing import Any, Dict, List, Optional

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUT_DIR = BASE_DIR / "knowledge_base" / "tv_scripts_pilot"
HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux aarch64) AppleWebKit/537.36"}


def fetch_html(url: str, timeout: int = 15) -> str:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="ignore")


def build_catalog(start_page: int, end_page: int, out_dir: Path, delay_sec: float = 0.2) -> Dict[str, Any]:
    """Erfasst alle eindeutigen Skript-URLs der Seiten start_page..end_page."""
    out_dir.mkdir(parents=True, exist_ok=True)
    catalog: List[Dict[str, Any]] = []
    seen = set()

    for page_num in range(start_page, end_page + 1):
        url = (
            "https://de.tradingview.com/scripts/"
            if page_num == 1
            else f"https://de.tradingview.com/scripts/page-{page_num}/"
        )
        html_text = fetch_html(url)
        urls = sorted(set(re.findall(r'https://de\.tradingview\.com/script/([A-Za-z0-9]+-[^/"#]+)/', html_text)))
        for slug in urls:
            if slug in seen:
                continue
            seen.add(slug)
            catalog.append({
                "page": page_num,
                "slug": slug,
                "url": f"https://de.tradingview.com/script/{slug}/",
                "code_status": "PENDING",
            })
        time.sleep(delay_sec)

    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "start_page": start_page,
        "end_page": end_page,
        "stats": {"total_unique": len(catalog)},
        "scripts": catalog,
    }
    (out_dir / "catalog.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def extract_sources_with_playwright(out_dir: Path, limit: Optional[int] = None, delay_sec: float = 0.6) -> Dict[str, Any]:
    """Öffnet den öffentlichen Source-Code-Tab der Katalog-Skripte via Playwright Chromium."""
    from playwright.sync_api import sync_playwright

    cat_path = out_dir / "catalog.json"
    payload = json.loads(cat_path.read_text(encoding="utf-8"))
    src_dir = out_dir / "pine_sources"
    src_dir.mkdir(parents=True, exist_ok=True)

    scripts = payload.get("scripts", [])
    stats = {
        "total_unique": len(scripts),
        "extracted": 0,
        "closed_or_invite": 0,
        "no_code_found": 0,
        "error": 0,
    }

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE", viewport={"width": 1440, "height": 900})
        page = context.new_page()

        processed = 0
        for item in scripts:
            pfile = src_dir / f"{item['slug']}.pine"
            if pfile.exists() and pfile.stat().st_size > 20:
                item["code_status"] = "EXTRACTED"
                item["pine_file"] = str(pfile)
                stats["extracted"] += 1
                continue

            if limit is not None and processed >= limit:
                continue
            processed += 1

            try:
                page.goto(item["url"], wait_until="domcontentloaded", timeout=25000)
                page.wait_for_timeout(1500)

                item["title"] = page.title().replace(" — TradingView", "").strip()
                body_text = page.inner_text("body")
                is_open = ("OPEN-SOURCE SCRIPT" in body_text) or ("Quelloffen" in body_text)
                item["is_open_source"] = is_open

                code_tab = page.locator("#code")
                if code_tab.count() > 0:
                    code_tab.first.click()
                    page.wait_for_timeout(1200)

                # Extrahiere den Code-Block aus dem sichtbaren Code-Container
                code_text = page.evaluate("""() => {
                    const selectors = [
                        '[class*="tv-chart-view__script-text"]',
                        '[class*="codeBlock"]',
                        'pre code',
                        'pre'
                    ];
                    for (const sel of selectors) {
                        const els = document.querySelectorAll(sel);
                        for (const el of els) {
                            const t = (el.innerText || el.textContent || '').trim();
                            if (t.includes('//@version') || t.includes('indicator(') || t.includes('strategy(') || t.includes('study(')) {
                                return t;
                            }
                        }
                    }
                    return null;
                }""")

                if code_text and len(code_text) > 20:
                    pfile.write_text(code_text, encoding="utf-8")
                    item["code_status"] = "EXTRACTED"
                    item["pine_file"] = str(pfile)
                    item["lines"] = len(code_text.splitlines())
                    item["script_type"] = "strategy" if "strategy(" in code_text else "indicator"
                    stats["extracted"] += 1
                elif not is_open:
                    item["code_status"] = "CLOSED_OR_INVITE"
                    stats["closed_or_invite"] += 1
                else:
                    item["code_status"] = "NO_CODE_FOUND"
                    stats["no_code_found"] += 1
            except Exception as exc:
                item["code_status"] = f"ERROR: {exc}"
                stats["error"] += 1

            time.sleep(delay_sec)

        browser.close()

    payload["generated_at"] = datetime.now(timezone.utc).isoformat()
    payload["stats"] = stats
    cat_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return payload


def main() -> None:
    ap = argparse.ArgumentParser(description="TradingView Scripts Collector")
    ap.add_argument("--start-page", type=int, default=1)
    ap.add_argument("--end-page", type=int, default=2)
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    ap.add_argument("--fetch-code", action="store_true", help="Lädt Quellcodes per Playwright Chromium")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()

    if not (args.out_dir / "catalog.json").exists():
        build_catalog(args.start_page, args.end_page, args.out_dir)

    if args.fetch_code:
        res = extract_sources_with_playwright(args.out_dir, limit=args.limit)
        print("Extraction finished:", json.dumps(res["stats"], ensure_ascii=False))


if __name__ == "__main__":
    main()

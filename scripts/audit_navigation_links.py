#!/usr/bin/env python3
"""
Audit complet de navigation et de liens (Crawler + Playwright) sur tout le site ECOFUNDRIVE (dist/).
- Parcourt toutes les pages construites dans dist/ en suivant reellement les liens internes (BFS depuis /)
  + verifie les pages presentes dans sitemap-*.xml.
- Verifie chaque lien interne (<a href>), chaque ancre (#id), chaque hreflang, chaque tel:/mailto:
  et effectue un parcours utilisateur reel dans Chromium (Header FR/EN/IT/RU, Lang Switcher, Footer).
"""

import argparse
import functools
import http.server
import json
import re
import socketserver
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

from playwright.sync_api import sync_playwright


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def translate_path(self, path):
        parsed = urlparse(path).path
        base_dir = Path(self.directory)
        clean = parsed.lstrip("/")
        if not clean:
            return str(base_dir / "index.html")
        candidate = base_dir / clean
        if candidate.is_file():
            return str(candidate)
        if (candidate / "index.html").is_file():
            return str(candidate / "index.html")
        html_file = base_dir / f"{clean}.html"
        if html_file.is_file():
            return str(html_file)
        return super().translate_path(path)


class ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_server(dist_dir: Path):
    handler = functools.partial(QuietHandler, directory=str(dist_dir))
    server = ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}"


def normalize_route(path: str) -> str:
    p = urlparse(path).path or "/"
    if not p.startswith("/"):
        p = "/" + p
    if p != "/" and p.endswith("/"):
        p = p.rstrip("/")
    return p


def load_sitemap_routes(dist_dir: Path) -> set[str]:
    routes = set()
    for sm in dist_dir.glob("sitemap*.xml"):
        try:
            tree = ET.parse(sm)
            for elem in tree.getroot().iter():
                if elem.tag.endswith("loc") and elem.text:
                    loc = elem.text.strip()
                    if loc.endswith(".xml"):
                        continue
                    routes.add(normalize_route(loc))
        except Exception:
            pass
    return routes


def main():
    parser = argparse.ArgumentParser(description="Full-site navigation & link audit")
    parser.add_argument("--dist", default="dist", help="Path to built Astro dist directory")
    parser.add_argument("--out", default="playwright-nav-audit", help="Output report folder")
    args = parser.parse_args()

    dist_dir = Path(args.dist).resolve()
    out_dir = Path(args.out).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    sitemap_routes = load_sitemap_routes(dist_dir)
    server, base_url = start_server(dist_dir)
    t_start = time.time()

    visited = set()
    queue = deque(["/"])
    for r in sorted(sitemap_routes):
        if r not in queue:
            queue.append(r)

    broken_links = []
    broken_hashes = []
    broken_hreflangs = []
    http_errors = []
    bad_mailto_tel = []
    orphan_sitemap_routes = set(sitemap_routes)
    discovered_from_home = set()
    external_domains = set()
    nav_flow_results = {}

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()

            # 1. Parcours interactif reel (Header FR -> Flotte -> Tarifs -> Contact, puis Switcher EN -> Fleet -> Rates -> IT -> RU)
            def test_click_flow():
                flow_log = []
                page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=20000)
                page.wait_for_timeout(200)
                # Click Header nav links on FR
                for label, expected in [
                    ("Notre Flotte", "/notre-flotte"),
                    ("Nos Services", "/services"),
                    ("Excursions & Tours", "/excursions-tours"),
                    ("Tarifs & Devis", "/tarifs"),
                    ("Contact", "/contact"),
                ]:
                    link = page.locator(f"header nav.nav-links-desktop a:has-text('{label}')").first
                    link.click()
                    try:
                        page.wait_for_url(f"**{expected}*", timeout=10000)
                    except Exception:
                        pass
                    actual = normalize_route(page.url)
                    flow_log.append({"step": f"FR:{label}", "expected": expected, "actual": actual, "ok": actual == expected})

                # Switch to EN via Language Switcher
                page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=20000)
                page.locator(".lang-switcher .lang-current").first.click()
                page.locator(".lang-switcher .lang-option:has-text('English')").first.click()
                try:
                    page.wait_for_url("**/en*", timeout=10000)
                except Exception:
                    pass
                en_home = normalize_route(page.url)
                flow_log.append({"step": "Switch->EN", "expected": "/en", "actual": en_home, "ok": en_home == "/en"})

                for label, expected in [
                    ("Our Fleet", "/en/fleet"),
                    ("Excursions & Tours", "/en/tours"),
                    ("Rates & Quote", "/en/rates"),
                    ("Contact", "/en/contact"),
                ]:
                    link = page.locator(f"header nav.nav-links-desktop a:has-text('{label}')").first
                    link.click()
                    try:
                        page.wait_for_url(f"**{expected}*", timeout=10000)
                    except Exception:
                        pass
                    actual = normalize_route(page.url)
                    flow_log.append({"step": f"EN:{label}", "expected": expected, "actual": actual, "ok": actual == expected})

                # Switch to IT and RU
                page.locator(".lang-switcher .lang-current").first.click()
                page.locator(".lang-switcher .lang-option:has-text('Italiano')").first.click()
                try:
                    page.wait_for_url("**/it*", timeout=10000)
                except Exception:
                    pass
                it_home = normalize_route(page.url)
                flow_log.append({"step": "Switch->IT", "expected": "/it", "actual": it_home, "ok": it_home == "/it"})

                page.locator(".lang-switcher .lang-current").first.click()
                page.locator(".lang-switcher .lang-option:has-text('Русский')").first.click()
                try:
                    page.wait_for_url("**/ru*", timeout=10000)
                except Exception:
                    pass
                ru_home = normalize_route(page.url)
                flow_log.append({"step": "Switch->RU", "expected": "/ru", "actual": ru_home, "ok": ru_home == "/ru"})

                return flow_log

            nav_flow_results["clicks"] = test_click_flow()
            nav_flow_results["all_ok"] = all(x["ok"] for x in nav_flow_results["clicks"])

            # 2. Crawl complet de toutes les pages & verification de chaque lien interne + ancre #id
            page_ids_cache: dict[str, set[str]] = {}
            all_edges: list[tuple[str, str, str]] = []  # (source_route, target_route, target_hash)

            while queue:
                route = queue.popleft()
                if route in visited:
                    continue
                visited.add(route)
                if route in orphan_sitemap_routes:
                    orphan_sitemap_routes.discard(route)

                url = f"{base_url}{route if route != '/' else '/'}"
                try:
                    resp = page.goto(url, wait_until="domcontentloaded", timeout=20000)
                except Exception as exc:
                    http_errors.append({"route": route, "error": str(exc)})
                    continue

                status = resp.status if resp else 0
                if status >= 400 or status == 0:
                    http_errors.append({"route": route, "status": status})
                    continue

                data = page.evaluate("""() => {
                    const ids = Array.from(document.querySelectorAll('[id]')).map(el => el.id).filter(Boolean);
                    const anchors = Array.from(document.querySelectorAll('a[href]')).map(a => ({
                        href: a.getAttribute('href') || '',
                        text: (a.innerText || a.getAttribute('aria-label') || '').trim().slice(0, 50)
                    }));
                    const hreflangs = Array.from(document.querySelectorAll('link[rel="alternate"][hreflang]')).map(l => ({
                        lang: l.getAttribute('hreflang'),
                        href: l.getAttribute('href') || ''
                    }));
                    return { ids, anchors, hreflangs };
                }""")

                page_ids_cache[route] = set(data["ids"])

                for hl in data["hreflangs"]:
                    parsed_hl = urlparse(hl["href"])
                    hl_route = normalize_route(parsed_hl.path)
                    if hl_route not in visited and hl_route not in queue:
                        queue.append(hl_route)
                    all_edges.append((route, hl_route, ""))

                for a in data["anchors"]:
                    href = a["href"].strip()
                    if not href or href == "#" or href.startswith("javascript:"):
                        continue
                    if href.startswith("mailto:"):
                        if "@" not in href:
                            bad_mailto_tel.append({"source": route, "href": href})
                        continue
                    if href.startswith("tel:"):
                        if not re.search(r"\d{6,}", href):
                            bad_mailto_tel.append({"source": route, "href": href})
                        continue

                    parsed = urlparse(href)
                    if parsed.scheme in ("http", "https"):
                        if parsed.netloc and "ecofundrive.com" not in parsed.netloc and "127.0.0.1" not in parsed.netloc:
                            external_domains.add(parsed.netloc)
                            continue
                        target_path = parsed.path or "/"
                        target_hash = parsed.fragment
                    else:
                        if href.startswith("#"):
                            target_path = route
                            target_hash = href[1:]
                        else:
                            joined = urljoin(f"{base_url}{route}/" if route != "/" else f"{base_url}/", href)
                            jp = urlparse(joined)
                            target_path = jp.path or "/"
                            target_hash = jp.fragment

                    target_route = normalize_route(target_path)
                    if route == "/":
                        discovered_from_home.add(target_route)
                    all_edges.append((route, target_route, unquote(target_hash)))
                    if target_route not in visited and target_route not in queue:
                        queue.append(target_route)

            # 3. Verifier toutes les cibles (liens internes + ancres #hash)
            seen_edges = set()
            for src, tgt, hsh in all_edges:
                key = (src, tgt, hsh)
                if key in seen_edges:
                    continue
                seen_edges.add(key)
                if tgt not in page_ids_cache:
                    broken_links.append({"source": src, "target": tgt, "reason": "404 / not built"})
                elif hsh and hsh not in page_ids_cache[tgt]:
                    broken_hashes.append({"source": src, "target": f"{tgt}#{hsh}"})

            browser.close()
    finally:
        server.shutdown()

    elapsed = round(time.time() - t_start, 2)
    score = 10.0
    score -= min(4.0, len(broken_links) * 0.5)
    score -= min(3.0, len(http_errors) * 0.5)
    score -= min(2.0, len(broken_hashes) * 0.25)
    score -= min(1.0, 0.0 if nav_flow_results.get("all_ok") else 1.0)
    score = max(0.0, round(score, 1))

    report = {
        "score": score,
        "elapsed_sec": elapsed,
        "total_pages_crawled": len(visited),
        "total_unique_links_checked": len(seen_edges),
        "broken_links_count": len(broken_links),
        "broken_hashes_count": len(broken_hashes),
        "http_errors_count": len(http_errors),
        "bad_mailto_tel_count": len(bad_mailto_tel),
        "nav_click_flow_ok": nav_flow_results.get("all_ok", False),
        "external_domains_linked": sorted(external_domains),
        "nav_flow_details": nav_flow_results.get("clicks", []),
        "broken_links": broken_links[:50],
        "broken_hashes": broken_hashes[:50],
        "http_errors": http_errors[:50],
        "bad_mailto_tel": bad_mailto_tel[:50],
    }

    report_path = out_dir / "navigation_audit_report.json"
    report_path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"\n=== PYTHON NAVIGATION & LINK AUDIT ({len(visited)} pages en {elapsed}s) ===")
    print(f"NOTE NAVIGATION : {score} / 10")
    print(f"  - pages_crawled: {len(visited)}")
    print(f"  - unique_links_and_hashes_checked: {len(seen_edges)}")
    print(f"  - nav_click_flow_ok (FR/EN/IT/RU): {report['nav_click_flow_ok']}")
    print(f"  - broken_links: {len(broken_links)}")
    print(f"  - broken_hashes (#id): {len(broken_hashes)}")
    print(f"  - http_errors: {len(http_errors)}")
    print(f"  - bad_mailto_tel: {len(bad_mailto_tel)}")
    if broken_links:
        print("Broken links sample:", broken_links[:10])
    if broken_hashes:
        print("Broken hashes sample:", broken_hashes[:10])
    print(f"Rapport JSON : {report_path}")


if __name__ == "__main__":
    main()

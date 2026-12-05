#!/usr/bin/env python3
"""
Audit SEO technique, semantique et GEO complet via Playwright sur toutes les pages de dist/.
Sert dist/ localement, inspecte le DOM reel de chaque page et attribue une note SEO sur 10.
"""

import argparse
import functools
import http.server
import json
import socketserver
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import urlparse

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


def start_local_server(dist_dir: Path):
    handler = functools.partial(QuietHandler, directory=str(dist_dir))
    server = ReusableTCPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def discover_routes(dist_dir: Path):
    routes = []
    for html_file in sorted(dist_dir.rglob("*.html")):
        rel = html_file.relative_to(dist_dir).as_posix()
        if rel == "404.html":
            continue
        if rel == "index.html":
            routes.append("/")
        elif rel.endswith("/index.html"):
            routes.append("/" + rel[:-11])
        else:
            routes.append("/" + rel[:-5])
    return routes


def route_exists_in_dist(dist_dir: Path, href: str) -> bool:
    parsed = urlparse(href)
    if parsed.scheme in ("tel", "mailto", "javascript"):
        return True
    if parsed.netloc and "ecofundrive.com" not in parsed.netloc and "127.0.0.1" not in parsed.netloc:
        return True
    path = parsed.path
    if not path:
        return True
    clean = path.lstrip("/")
    if not clean:
        return (dist_dir / "index.html").is_file()
    return (
        (dist_dir / clean).is_file()
        or (dist_dir / clean / "index.html").is_file()
        or (dist_dir / f"{clean}.html").is_file()
    )


def compute_seo_score(summary):
    total_pages = max(1, summary["total_pages"])

    # 1. Titles & Meta Descriptions (2.0 pts)
    p1 = 2.0
    p1 -= min(0.8, summary["missing_titles"] * 0.4 + summary["missing_descriptions"] * 0.4)
    p1 -= min(0.5, summary["duplicate_titles"] * 0.25 + summary["duplicate_descriptions"] * 0.25)
    p1 -= min(0.5, (summary["long_titles"] / total_pages) * 0.9)
    p1 -= min(0.4, (summary["long_descriptions"] / total_pages) * 0.8)
    p1 = max(0.0, round(p1, 2))

    # 2. Semantic Structure H1/H2 & Images Alt (2.0 pts)
    p2 = 2.0
    p2 -= min(0.8, summary["missing_h1"] * 0.4 + summary["multiple_h1"] * 0.2)
    p2 -= min(0.6, summary["missing_alt_images"] * 0.15)
    p2 -= min(0.6, summary["broken_images"] * 0.2)
    p2 = max(0.0, round(p2, 2))

    # 3. Indexation, Canonicals, Sitemaps & Internal Links (2.0 pts)
    p3 = 2.0
    if not summary["robots_txt_ok"]:
        p3 -= 0.4
    if not summary["sitemap_ok"]:
        p3 -= 0.5
    p3 -= min(0.6, summary["canonical_issues"] * 0.2)
    p3 -= min(0.8, summary["broken_internal_links"] * 0.2)
    p3 = max(0.0, round(p3, 2))

    # 4. Schema.org, OpenGraph & GEO AI Readiness (2.0 pts)
    p4 = 2.0
    p4 -= min(0.8, summary["schema_issues"] * 0.2)
    p4 -= min(0.6, summary["missing_og_tags"] * 0.15)
    if not summary["llms_txt_ok"]:
        p4 -= 0.3
    if not summary["fleet_schema_ok"]:
        p4 -= 0.3
    p4 = max(0.0, round(p4, 2))

    # 5. Editorial & Fleet Keyword Consistency (2.0 pts)
    p5 = 2.0
    p5 -= min(2.0, (summary["legacy_keyword_pages"] / total_pages) * 4.0)
    p5 = max(0.0, round(p5, 2))

    total = round(p1 + p2 + p3 + p4 + p5, 1)
    return {
        "total_over_10": total,
        "pillars": {
            "titles_and_meta_over_2": p1,
            "semantics_h1_alt_over_2": p2,
            "indexation_links_sitemap_over_2": p3,
            "schema_og_geo_over_2": p4,
            "editorial_consistency_over_2": p5,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Audit SEO complet via Playwright")
    parser.add_argument("--dist-dir", default="dist", help="Dossier du build statique")
    parser.add_argument("--out-dir", default="playwright-seo-audit", help="Dossier de sortie JSON")
    args = parser.parse_args()

    dist_dir = Path(args.dist_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    routes = discover_routes(dist_dir)
    if not routes:
        raise FileNotFoundError(f"Aucune page HTML dans {dist_dir}")

    server, port = start_local_server(dist_dir)
    base_url = f"http://127.0.0.1:{port}"
    print(f"Audit SEO Playwright sur {len(routes)} pages ({base_url})...")

    titles_map = {}
    descriptions_map = {}

    details = {
        "long_titles": [],
        "short_titles": [],
        "missing_titles": [],
        "long_descriptions": [],
        "short_descriptions": [],
        "missing_descriptions": [],
        "missing_h1": [],
        "multiple_h1": [],
        "missing_alt_images": [],
        "broken_images": [],
        "broken_internal_links": [],
        "canonical_issues": [],
        "schema_issues": [],
        "missing_og_tags": [],
        "legacy_keyword_pages": [],
    }

    t_start = time.time()

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(viewport={"width": 1280, "height": 800})
            page = context.new_page()

            for route in routes:
                # /reservation is an intentional meta-refresh 301 redirect page to /contact
                if route == "/reservation":
                    continue

                page.goto(f"{base_url}{route}", wait_until="domcontentloaded", timeout=20000)

                seo_data = page.evaluate(
                    r"""() => {
                        const title = (document.title || '').trim();
                        const descEl = document.querySelector('meta[name="description"]');
                        const description = descEl ? (descEl.getAttribute('content') || '').trim() : '';
                        const canonicalEl = document.querySelector('link[rel="canonical"]');
                        const canonical = canonicalEl ? (canonicalEl.getAttribute('href') || '').trim() : '';
                        const robotsEl = document.querySelector('meta[name="robots"]');
                        const robots = robotsEl ? (robotsEl.getAttribute('content') || '').trim() : '';

                        const ogTitle = document.querySelector('meta[property="og:title"]')?.getAttribute('content') || '';
                        const ogDesc = document.querySelector('meta[property="og:description"]')?.getAttribute('content') || '';
                        const ogImg = document.querySelector('meta[property="og:image"]')?.getAttribute('content') || '';

                        const h1s = Array.from(document.querySelectorAll('h1')).map(el => el.innerText.trim());
                        const imgs = Array.from(document.querySelectorAll('img')).map(img => ({
                            src: img.getAttribute('src') || '',
                            alt: img.getAttribute('alt')
                        }));
                        const links = Array.from(document.querySelectorAll('a[href]')).map(a => a.getAttribute('href') || '');

                        const ldJsons = Array.from(document.querySelectorAll('script[type="application/ld+json"]')).map(s => s.textContent || '');
                        const bodyText = (document.body ? document.body.innerText : '').toLowerCase();
                        const htmlLower = document.documentElement.innerHTML.toLowerCase();

                        return {
                            title,
                            description,
                            canonical,
                            robots,
                            ogTitle,
                            ogDesc,
                            ogImg,
                            h1s,
                            imgs,
                            links,
                            ldJsons,
                            bodyText,
                            htmlLower
                        };
                    }"""
                )

                title = seo_data["title"]
                if not title:
                    details["missing_titles"].append(route)
                else:
                    titles_map.setdefault(title, []).append(route)
                    if len(title) > 65:
                        details["long_titles"].append({"route": route, "len": len(title), "title": title})
                    elif len(title) < 25:
                        details["short_titles"].append({"route": route, "len": len(title), "title": title})

                desc = seo_data["description"]
                if not desc:
                    details["missing_descriptions"].append(route)
                else:
                    descriptions_map.setdefault(desc, []).append(route)
                    if len(desc) > 165:
                        details["long_descriptions"].append({"route": route, "len": len(desc), "desc": desc})
                    elif len(desc) < 70:
                        details["short_descriptions"].append({"route": route, "len": len(desc), "desc": desc})

                if len(seo_data["h1s"]) == 0:
                    details["missing_h1"].append(route)
                elif len(seo_data["h1s"]) > 1:
                    details["multiple_h1"].append({"route": route, "h1s": seo_data["h1s"]})

                for img in seo_data["imgs"]:
                    src = img["src"]
                    if not src:
                        continue
                    if img["alt"] is None or img["alt"].strip() == "":
                        details["missing_alt_images"].append({"route": route, "src": src})
                    if not src.startswith(("http://", "https://", "data:")) and not route_exists_in_dist(dist_dir, src):
                        details["broken_images"].append({"route": route, "src": src})

                for href in seo_data["links"]:
                    if not href or href.startswith("#"):
                        continue
                    if not route_exists_in_dist(dist_dir, href):
                        details["broken_internal_links"].append({"route": route, "href": href})

                canonical = seo_data["canonical"]
                if not canonical:
                    details["canonical_issues"].append({"route": route, "reason": "Missing canonical"})
                else:
                    c_path = urlparse(canonical).path.rstrip("/")
                    r_path = route.rstrip("/")
                    if c_path != r_path:
                        details["canonical_issues"].append({"route": route, "reason": f"Points to {canonical}"})

                if not seo_data["ogTitle"] or not seo_data["ogDesc"] or not seo_data["ogImg"]:
                    details["missing_og_tags"].append(route)

                if not seo_data["ldJsons"]:
                    details["schema_issues"].append({"route": route, "reason": "No JSON-LD"})
                else:
                    for raw in seo_data["ldJsons"]:
                        try:
                            parsed = json.loads(raw)
                            if "@type" not in parsed and "@graph" not in parsed:
                                details["schema_issues"].append({"route": route, "reason": "Missing @type/@graph"})
                        except Exception as exc:
                            details["schema_issues"].append({"route": route, "reason": f"Invalid JSON-LD: {exc}"})

                legacy_hits = []
                for kw in ("id buzz", "id.buzz", "van fun", "fun premium", "id-buzz"):
                    if kw in seo_data["htmlLower"]:
                        legacy_hits.append(kw)
                if legacy_hits:
                    details["legacy_keyword_pages"].append({"route": route, "keywords": legacy_hits})

            context.close()
            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    dup_titles = {k: v for k, v in titles_map.items() if len(v) > 1}
    dup_descs = {k: v for k, v in descriptions_map.items() if len(v) > 1}

    robots_ok = (dist_dir / "robots.txt").is_file()
    sitemap_ok = (dist_dir / "sitemap-index.xml").is_file() and (dist_dir / "sitemap-0.xml").is_file()
    llms_txt_ok = (dist_dir / "llms.txt").is_file()
    fleet_schema_ok = (dist_dir / "fleet-schema.json").is_file()

    # Check if sitemap-0.xml is valid XML
    if sitemap_ok:
        try:
            ET.parse(dist_dir / "sitemap-0.xml")
        except Exception:
            sitemap_ok = False

    summary = {
        "total_pages": len(routes) - (1 if "/reservation" in routes else 0),
        "elapsed_sec": round(time.time() - t_start, 2),
        "missing_titles": len(details["missing_titles"]),
        "duplicate_titles": len(dup_titles),
        "long_titles": len(details["long_titles"]),
        "missing_descriptions": len(details["missing_descriptions"]),
        "duplicate_descriptions": len(dup_descs),
        "long_descriptions": len(details["long_descriptions"]),
        "missing_h1": len(details["missing_h1"]),
        "multiple_h1": len(details["multiple_h1"]),
        "missing_alt_images": len(details["missing_alt_images"]),
        "broken_images": len(details["broken_images"]),
        "broken_internal_links": len(details["broken_internal_links"]),
        "canonical_issues": len(details["canonical_issues"]),
        "schema_issues": len(details["schema_issues"]),
        "missing_og_tags": len(details["missing_og_tags"]),
        "legacy_keyword_pages": len(details["legacy_keyword_pages"]),
        "robots_txt_ok": robots_ok,
        "sitemap_ok": sitemap_ok,
        "llms_txt_ok": llms_txt_ok,
        "fleet_schema_ok": fleet_schema_ok,
    }

    score = compute_seo_score(summary)
    report = {
        "score": score,
        "summary": summary,
        "duplicate_titles": dup_titles,
        "duplicate_descriptions": dup_descs,
        "details": details,
    }

    out_path = out_dir / "playwright_seo_report.json"
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print("\n=== PLAYWRIGHT SEO AUDIT ===")
    print(f"NOTE SEO GLOBALE : {score['total_over_10']} / 10 (en {summary['elapsed_sec']}s)")
    for k, v in score["pillars"].items():
        print(f"  - {k}: {v} / 2.0")
    print("\nIndicateurs SEO :")
    for k, v in summary.items():
        print(f"  - {k}: {v}")
    print(f"\nRapport JSON : {out_path}")


if __name__ == "__main__":
    main()

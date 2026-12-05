#!/usr/bin/env python3
"""
Audit visuel, responsive, visibilite et qualite UI via Playwright (Desktop + Mobile).
Sert le dossier dist/ localement, inspecte les pages cles et attribue une note sur 10.
"""

import argparse
import functools
import http.server
import json
import os
import socketserver
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

DEFAULT_PAGES = [
    "/",
    "/notre-flotte",
    "/services",
    "/excursions-tours",
    "/tarifs",
    "/transferts-longue-distance-paca",
    "/partenaires-conciergerie",
    "/contact",
    "/a-propos",
    "/vtc-nice",
    "/en",
    "/en/fleet",
    "/en/tours",
    "/en/rates",
    "/en/french-riviera-limousine-car-service",
    "/it",
    "/ru",
]

SCREENSHOT_PAGES = ["/", "/notre-flotte", "/excursions-tours", "/partenaires-conciergerie", "/contact", "/en/fleet"]


class QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def translate_path(self, path):
        # Resolve extensionless Astro static routes (/notre-flotte -> /notre-flotte/index.html)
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


def scroll_full_page(page):
    """Scroll gradually with instant behavior so lazy images and IntersectionObservers trigger cleanly."""
    page.evaluate(
        """async () => {
            const delay = ms => new Promise(r => setTimeout(r, ms));
            const totalHeight = document.body.scrollHeight;
            const step = Math.max(300, Math.floor(window.innerHeight * 0.75));
            for (let y = 0; y <= totalHeight; y += step) {
                window.scrollTo({ top: y, behavior: 'instant' });
                await delay(90);
            }
            window.scrollTo({ top: document.body.scrollHeight, behavior: 'instant' });
            await delay(150);
            window.scrollTo({ top: 0, behavior: 'instant' });
            await delay(150);
        }"""
    )


def collect_dom_metrics(page, is_mobile: bool):
    return page.evaluate(
        r"""(isMobile) => {
            const docEl = document.documentElement;
            const vw = window.innerWidth;
            const vh = window.innerHeight;
            const sw = docEl.scrollWidth;
            const overflowPx = Math.max(0, sw - vw);

            // Check horizontal offenders if overflow exists
            const overflowElements = [];
            if (overflowPx > 2) {
                for (const el of document.querySelectorAll('body *')) {
                    const style = window.getComputedStyle(el);
                    if (style.display === 'none' || style.visibility === 'hidden') continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.right > vw + 2) {
                        overflowElements.push({
                            tag: el.tagName.toLowerCase(),
                            id: el.id || '',
                            cls: (typeof el.className === 'string' ? el.className : '').slice(0, 60),
                            right: Math.round(rect.right),
                            vw
                        });
                        if (overflowElements.length >= 8) break;
                    }
                }
            }

            // H1 check
            const h1 = document.querySelector('h1');
            let h1Info = { present: false, visible: false, text: '', fontSize: 0 };
            if (h1) {
                const r = h1.getBoundingClientRect();
                const s = window.getComputedStyle(h1);
                h1Info = {
                    present: true,
                    visible: r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0.05,
                    text: h1.innerText.trim().slice(0, 80),
                    fontSize: parseFloat(s.fontSize) || 0,
                    top: Math.round(r.top),
                    height: Math.round(r.height)
                };
            }

            // Broken or invisible images
            const brokenImages = [];
            let totalImages = 0;
            for (const img of document.querySelectorAll('img')) {
                const style = window.getComputedStyle(img);
                if (style.display === 'none' || style.visibility === 'hidden') continue;
                totalImages++;
                if (!img.complete || img.naturalWidth === 0) {
                    brokenImages.push({
                        src: img.getAttribute('src') || '',
                        alt: (img.getAttribute('alt') || '').slice(0, 40)
                    });
                }
            }

            // Fade-in sections still stuck at opacity 0 after full scroll
            const stuckFadeSections = [];
            for (const sec of document.querySelectorAll('.fade-in-section')) {
                const s = window.getComputedStyle(sec);
                const r = sec.getBoundingClientRect();
                if (r.height > 0 && parseFloat(s.opacity) < 0.1) {
                    stuckFadeSections.push({
                        tag: sec.tagName.toLowerCase(),
                        cls: (typeof sec.className === 'string' ? sec.className : '').slice(0, 60),
                        text: sec.innerText.trim().slice(0, 50)
                    });
                }
            }

            // Header & nav checks
            const header = document.querySelector('header.site-header, header');
            let headerInfo = { present: false, height: 0, navWrapped: false, clippedLinks: [] };
            if (header) {
                const hr = header.getBoundingClientRect();
                headerInfo.present = true;
                headerInfo.height = Math.round(hr.height);
                for (const a of header.querySelectorAll('a, button')) {
                    const ar = a.getBoundingClientRect();
                    const as = window.getComputedStyle(a);
                    if (ar.width === 0 || ar.height === 0 || as.display === 'none' || as.visibility === 'hidden') continue;
                    if (ar.right > vw + 2 || ar.left < -2) {
                        headerInfo.clippedLinks.push(a.innerText.trim().slice(0, 30));
                    }
                }
                if (!isMobile) {
                    const navLinks = Array.from(header.querySelectorAll('.nav-links-desktop a, .nav-menu > li > a, .nav-links a'));
                    const linkBoxes = navLinks
                        .map(el => ({ el, r: el.getBoundingClientRect(), s: window.getComputedStyle(el) }))
                        .filter(x => x.r.width > 0 && x.s.display !== 'none');
                    const tops = linkBoxes.map(x => Math.round(x.r.top));
                    const maxLinkHeight = linkBoxes.length ? Math.max(...linkBoxes.map(x => Math.round(x.r.height))) : 0;
                    const phoneEl = header.querySelector('.header-phone');
                    const phoneWrapped = phoneEl && window.getComputedStyle(phoneEl).display !== 'none' && phoneEl.getBoundingClientRect().height > 48;
                    if ((tops.length > 1 && (Math.max(...tops) - Math.min(...tops)) > 14) || maxLinkHeight > 42 || phoneWrapped) {
                        headerInfo.navWrapped = true;
                    }
                }
            }

            // Mobile tap targets & body text size
            const bodyFontSize = parseFloat(window.getComputedStyle(document.body).fontSize) || 16;
            const smallTapTargets = [];
            if (isMobile) {
                for (const el of document.querySelectorAll('a.btn-gold, a.btn-outline, a.btn-gold-outline, button, input[type="submit"]')) {
                    const r = el.getBoundingClientRect();
                    const s = window.getComputedStyle(el);
                    if (r.width === 0 || r.height === 0 || s.display === 'none' || s.visibility === 'hidden') continue;
                    if (r.height < 36) {
                        smallTapTargets.push({
                            text: (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 30),
                            height: Math.round(r.height),
                            width: Math.round(r.width)
                        });
                    }
                }
            }

            // Floating widgets overlap check (WhatsApp vs Chatbot vs Cookie banner vs Bottom nav vs Sticky Header)
            const floatingBoxes = [];
            for (const sel of ['.whatsapp-fixed-top', '.whatsapp-button', '.whatsapp-btn', '.chatbot-container', '.chatbot-toggle', '#cookie-banner', '.cookie-banner', '.bottom-nav', 'header.site-header']) {
                const el = document.querySelector(sel);
                if (!el) continue;
                const s = window.getComputedStyle(el);
                const r = el.getBoundingClientRect();
                if (r.width > 0 && r.height > 0 && s.display !== 'none' && s.visibility !== 'hidden' && parseFloat(s.opacity) > 0) {
                    floatingBoxes.push({
                        sel,
                        top: Math.round(r.top),
                        bottom: Math.round(r.bottom),
                        left: Math.round(r.left),
                        right: Math.round(r.right),
                        width: Math.round(r.width),
                        height: Math.round(r.height)
                    });
                }
            }
            const floatingOverlaps = [];
            for (let i = 0; i < floatingBoxes.length; i++) {
                for (let j = i + 1; j < floatingBoxes.length; j++) {
                    const a = floatingBoxes[i];
                    const b = floatingBoxes[j];
                    if (a.sel === '.chatbot-container' && b.sel === '.chatbot-toggle') continue;
                    if (b.sel === '.chatbot-container' && a.sel === '.chatbot-toggle') continue;
                    const overlapX = Math.max(0, Math.min(a.right, b.right) - Math.max(a.left, b.left));
                    const overlapY = Math.max(0, Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top));
                    if (overlapX > 6 && overlapY > 6) {
                        floatingOverlaps.push({ a: a.sel, b: b.sel, overlapX, overlapY });
                    }
                }
            }

            // Footer check
            const footer = document.querySelector('footer');
            const footerVisible = footer ? footer.getBoundingClientRect().height > 50 : false;

            // Contrast check (WCAG luminance) on key interactive/banner elements
            function parseRgb(str) {
                const m = str && str.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
                if (!m) return null;
                return { r: +m[1], g: +m[2], b: +m[3], a: m[4] !== undefined ? +m[4] : 1 };
            }
            function relLum(c) {
                const srgb = [c.r, c.g, c.b].map(v => {
                    v /= 255;
                    return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
                });
                return 0.2126 * srgb[0] + 0.7152 * srgb[1] + 0.0722 * srgb[2];
            }
            function contrastRatio(c1, c2) {
                const l1 = relLum(c1), l2 = relLum(c2);
                return (Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05);
            }
            function getEffectiveBg(el) {
                let cur = el;
                while (cur) {
                    const bgStr = window.getComputedStyle(cur).backgroundColor;
                    const bgImg = window.getComputedStyle(cur).backgroundImage;
                    const c = parseRgb(bgStr);
                    if (c && c.a > 0.2) return c;
                    if (bgImg && bgImg.includes('gradient')) {
                        const gm = bgImg.match(/rgb\((\d+),\s*(\d+),\s*(\d+)\)/);
                        if (gm) return { r: +gm[1], g: +gm[2], b: +gm[3], a: 1 };
                    }
                    cur = cur.parentElement;
                }
                return { r: 255, g: 255, b: 255, a: 1 };
            }

            const lowContrastItems = [];
            for (const sel of ['.cookie-banner p', '.trustindex-badge', '.reviews-cta .btn-primary', '.btn-gold']) {
                const el = document.querySelector(sel);
                if (!el) continue;
                const st = window.getComputedStyle(el);
                if (st.display === 'none' || st.visibility === 'hidden') continue;
                const fg = parseRgb(st.color);
                const bg = getEffectiveBg(el);
                if (fg && bg) {
                    const ratio = contrastRatio(fg, bg);
                    if (ratio < 3.5) {
                        lowContrastItems.push({ sel, ratio: Math.round(ratio * 100) / 100, fg: st.color, bg: `rgb(${bg.r},${bg.g},${bg.b})` });
                    }
                }
            }

            return {
                viewport: { vw, vh, scrollWidth: sw, scrollHeight: docEl.scrollHeight },
                overflowPx,
                overflowElements,
                h1Info,
                totalImages,
                brokenImages,
                stuckFadeSections,
                headerInfo,
                bodyFontSize,
                smallTapTargets,
                floatingBoxes,
                floatingOverlaps,
                lowContrastItems,
                footerVisible
            };
        }""",
        is_mobile,
    )


def test_interactions(page, base_url: str):
    results = {
        "hero_booking_form": False,
        "onboard_configurator": False,
        "chatbot_toggle": False,
        "tour_planner": False,
        "notes": [],
    }

    # 1. Home page interactions: OnboardExperienceConfigurator + Chatbot + Hero widget
    page.goto(f"{base_url}/", wait_until="domcontentloaded", timeout=20000)
    page.wait_for_timeout(500)

    # Dismiss cookie banner if present and assert zero duplicate banners remain
    try:
        banner_count_before = page.locator(".cookie-banner").count()
        if banner_count_before > 1:
            results["notes"].append(f"Duplicate cookie banners detected: {banner_count_before}")
        accept_btn = page.locator("#accept-cookies, .cookie-btn-accept").first
        if accept_btn.is_visible(timeout=1000):
            accept_btn.click()
            page.wait_for_timeout(200)
            if page.locator(".cookie-banner").count() > 0:
                results["notes"].append("Cookie banner did not dismiss after clicking Accept")
    except Exception as exc:
        results["notes"].append(f"Cookie banner check error: {exc}")

    # Hero quick form fields + live fare estimator check
    try:
        depart = page.locator("#hero-depart")
        dest = page.locator("#hero-dest")
        veh = page.locator("#hero-vehicule")
        est_box = page.locator("#hero-estimate-box")
        est_price = page.locator("#hero-est-price")
        if depart.is_visible() and dest.is_visible() and veh.is_visible():
            depart.fill("Aeroport Nice T2")
            dest.fill("Monaco Monte-Carlo")
            veh.select_option("Van")
            page.wait_for_timeout(150)
            price_text = est_price.inner_text().strip() if est_box.is_visible() else ""
            if "120" in price_text:
                results["hero_booking_form"] = True
            else:
                results["notes"].append(f"Hero live fare estimator unexpected price: '{price_text}'")
        else:
            results["notes"].append("Hero booking form fields not visible")
    except Exception as exc:
        results["notes"].append(f"Hero booking form error: {exc}")

    # OnboardExperienceConfigurator check
    try:
        ambient_btn = page.locator(".exp-pill-btn[data-group='ambiance'], .config-option, [data-ambiance]").first
        if ambient_btn.count() > 0:
            ambient_btn.scroll_into_view_if_needed()
            ambient_btn.click()
            results["onboard_configurator"] = True
        else:
            # Try checking generic button inside configurator section
            cfg = page.locator("#experience-configurator, .onboard-configurator-section").first
            if cfg.count() > 0:
                btns = cfg.locator("button")
                if btns.count() > 0:
                    btns.first.scroll_into_view_if_needed()
                    btns.first.click()
                    results["onboard_configurator"] = True
                else:
                    results["notes"].append("Onboard configurator found but no buttons")
            else:
                results["notes"].append("Onboard configurator section not found")
    except Exception as exc:
        results["notes"].append(f"Onboard configurator error: {exc}")

    # Chatbot toggle check
    try:
        toggle = page.locator("#chatbot-toggle, .chatbot-toggle").first
        win = page.locator("#chatbot-window, .chatbot-window").first
        if toggle.is_visible():
            toggle.click()
            page.wait_for_timeout(250)
            is_open = win.is_visible()
            if is_open:
                close_btn = page.locator("#chatbot-close, .chatbot-close").first
                if close_btn.is_visible():
                    close_btn.click()
                results["chatbot_toggle"] = True
            else:
                results["notes"].append("Chatbot window did not become visible after click")
        else:
            results["notes"].append("Chatbot toggle not visible")
    except Exception as exc:
        results["notes"].append(f"Chatbot toggle error: {exc}")

    # 2. Excursions Tour Planner check
    try:
        page.goto(f"{base_url}/excursions-tours", wait_until="domcontentloaded", timeout=20000)
        page.wait_for_timeout(400)
        planner = page.locator("#planificateur-tour, #tour-planner, .tour-planner-wrapper").first
        if planner.count() > 0:
            planner.scroll_into_view_if_needed()
            stop_btn = planner.locator(".stop-btn, input[type='checkbox'], .stop-card, button[data-id]").first
            if stop_btn.count() > 0:
                stop_btn.click()
                page.wait_for_timeout(200)
                results["tour_planner"] = True
            else:
                results["notes"].append("Tour planner found but no interactive stop controls matched")
        else:
            results["notes"].append("Tour planner container not found on /excursions-tours")
    except Exception as exc:
        results["notes"].append(f"Tour planner error: {exc}")

    return results


def compute_score(page_reports, interaction_results):
    """Score out of 10 across 5 pillars (2.0 pts each)."""
    # 1. Responsive & Layout (2.0 pts)
    desktop_overflows = sum(1 for r in page_reports if r["profile"] == "desktop" and r["metrics"]["overflowPx"] > 2)
    mobile_overflows = sum(1 for r in page_reports if r["profile"] == "mobile" and r["metrics"]["overflowPx"] > 2)
    nav_wraps = sum(1 for r in page_reports if r["profile"] == "desktop" and r["metrics"]["headerInfo"]["navWrapped"])
    header_clips = sum(1 for r in page_reports if len(r["metrics"]["headerInfo"]["clippedLinks"]) > 0)
    floating_overlaps = sum(len(r["metrics"]["floatingOverlaps"]) for r in page_reports)

    layout_score = 2.0
    layout_score -= min(0.8, desktop_overflows * 0.25)
    layout_score -= min(0.8, mobile_overflows * 0.25)
    layout_score -= min(0.4, nav_wraps * 0.2)
    layout_score -= min(0.4, header_clips * 0.2)
    layout_score -= min(0.6, floating_overlaps * 0.15)
    layout_score = max(0.0, round(layout_score, 2))

    # 2. Media & Visual Visibility (2.0 pts)
    broken_imgs = sum(len(r["metrics"]["brokenImages"]) for r in page_reports)
    missing_h1 = sum(1 for r in page_reports if not r["metrics"]["h1Info"]["visible"])
    stuck_fades = sum(len(r["metrics"]["stuckFadeSections"]) for r in page_reports)
    low_contrast_pages = sum(1 for r in page_reports if len(r["metrics"].get("lowContrastItems", [])) > 0)

    media_score = 2.0
    media_score -= min(1.0, broken_imgs * 0.25)
    media_score -= min(0.6, missing_h1 * 0.3)
    media_score -= min(0.6, stuck_fades * 0.15)
    media_score -= min(0.8, low_contrast_pages * 0.04)
    media_score = max(0.0, round(media_score, 2))

    # 3. Mobile Ergonomics & Navigation (2.0 pts)
    mobile_reports = [r for r in page_reports if r["profile"] == "mobile"]
    small_taps = sum(len(r["metrics"]["smallTapTargets"]) for r in mobile_reports)
    small_body_fonts = sum(1 for r in mobile_reports if r["metrics"]["bodyFontSize"] < 14)

    mobile_score = 2.0
    mobile_score -= min(0.8, small_taps * 0.1)
    mobile_score -= min(0.4, small_body_fonts * 0.2)
    mobile_score -= min(0.5, mobile_overflows * 0.2)
    mobile_score = max(0.0, round(mobile_score, 2))

    # 4. Technical Stability (Console JS & Local HTTP) (2.0 pts)
    js_errors = sum(len(r["page_errors"]) + len(r["console_errors"]) for r in page_reports)
    local_http_failures = sum(len(r["local_http_errors"]) for r in page_reports)

    tech_score = 2.0
    tech_score -= min(1.0, js_errors * 0.25)
    tech_score -= min(1.0, local_http_failures * 0.25)
    tech_score = max(0.0, round(tech_score, 2))

    # 5. Interactive Features & Conversion Readiness (2.0 pts)
    interactive_ok = sum(
        1
        for k in ("hero_booking_form", "onboard_configurator", "chatbot_toggle", "tour_planner")
        if interaction_results.get(k)
    )
    inter_score = round((interactive_ok / 4.0) * 2.0, 2)

    total = round(layout_score + media_score + mobile_score + tech_score + inter_score, 1)
    return {
        "total_over_10": total,
        "pillars": {
            "responsive_layout_over_2": layout_score,
            "media_visibility_over_2": media_score,
            "mobile_ergonomics_over_2": mobile_score,
            "technical_stability_over_2": tech_score,
            "interactive_conversion_over_2": inter_score,
        },
        "counters": {
            "desktop_overflows": desktop_overflows,
            "mobile_overflows": mobile_overflows,
            "nav_wraps": nav_wraps,
            "header_clips": header_clips,
            "floating_overlaps": floating_overlaps,
            "broken_imgs": broken_imgs,
            "missing_or_hidden_h1": missing_h1,
            "stuck_fade_sections": stuck_fades,
            "low_contrast_pages": low_contrast_pages,
            "small_mobile_tap_targets": small_taps,
            "js_console_errors": js_errors,
            "local_http_errors": local_http_failures,
        },
    }


def main():
    parser = argparse.ArgumentParser(description="Audit visuel Playwright (Web & Mobile)")
    parser.add_argument("--dist-dir", default="dist", help="Dossier du build statique")
    parser.add_argument("--out-dir", default="playwright-audit", help="Dossier de sortie des captures et JSON")
    args = parser.parse_args()

    dist_dir = Path(args.dist_dir).resolve()
    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    if not (dist_dir / "index.html").is_file():
        raise FileNotFoundError(f"Build statique introuvable dans {dist_dir}. Lancez 'npm run build' d'abord.")

    server, port = start_local_server(dist_dir)
    base_url = f"http://127.0.0.1:{port}"
    print(f"Serveur local demarre sur {base_url} (racine: {dist_dir})")

    profiles = [
        {"name": "desktop", "viewport": {"width": 1440, "height": 900}, "is_mobile": False, "has_touch": False},
        {"name": "mobile", "viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True},
    ]

    page_reports = []

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)

            for prof in profiles:
                context = browser.new_context(
                    viewport=prof["viewport"],
                    is_mobile=prof["is_mobile"],
                    has_touch=prof["has_touch"],
                    device_scale_factor=2 if prof["is_mobile"] else 1,
                )
                page = context.new_page()

                for route in DEFAULT_PAGES:
                    console_errors = []
                    page_errors = []
                    local_http_errors = []
                    external_failed = []

                    def on_console(msg):
                        if msg.type == "error":
                            txt = msg.text
                            # Ignore network errors from blocked external domains inside sandbox
                            if "ERR_NAME_NOT_RESOLVED" in txt or "ERR_CONNECTION" in txt or "Failed to load resource" in txt:
                                return
                            console_errors.append(txt[:200])

                    def on_page_error(err):
                        page_errors.append(str(err)[:200])

                    def on_response(resp):
                        if resp.status >= 400:
                            if "127.0.0.1" in resp.url:
                                local_http_errors.append({"url": resp.url, "status": resp.status})
                            else:
                                external_failed.append({"url": resp.url, "status": resp.status})

                    page.on("console", on_console)
                    page.on("pageerror", on_page_error)
                    page.on("response", on_response)

                    url = f"{base_url}{route}"
                    t0 = time.time()
                    page.goto(url, wait_until="domcontentloaded", timeout=25000)
                    page.wait_for_timeout(450)
                    scroll_full_page(page)
                    load_ms = round((time.time() - t0) * 1000)

                    metrics = collect_dom_metrics(page, prof["is_mobile"])

                    slug = "home" if route == "/" else route.strip("/").replace("/", "_")
                    if route in SCREENSHOT_PAGES:
                        above_path = out_dir / f"{prof['name']}_{slug}_top.png"
                        page.screenshot(path=str(above_path), full_page=False)
                        if route in ("/", "/notre-flotte", "/excursions-tours"):
                            full_path = out_dir / f"{prof['name']}_{slug}_full.png"
                            page.screenshot(path=str(full_path), full_page=True)

                    page.remove_listener("console", on_console)
                    page.remove_listener("pageerror", on_page_error)
                    page.remove_listener("response", on_response)

                    page_reports.append(
                        {
                            "profile": prof["name"],
                            "route": route,
                            "load_ms": load_ms,
                            "console_errors": console_errors,
                            "page_errors": page_errors,
                            "local_http_errors": local_http_errors,
                            "external_failed_count": len(external_failed),
                            "metrics": metrics,
                        }
                    )

                context.close()

            # Run interactive tests on Desktop
            inter_ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            inter_page = inter_ctx.new_page()
            interaction_results = test_interactions(inter_page, base_url)
            inter_ctx.close()

            browser.close()
    finally:
        server.shutdown()
        server.server_close()

    score = compute_score(page_reports, interaction_results)
    report = {
        "score": score,
        "interactions": interaction_results,
        "pages": page_reports,
    }

    report_path = out_dir / "playwright_audit_report.json"
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2, ensure_ascii=False)

    print("\n=== PLAYWRIGHT VISUAL & QUALITY AUDIT ===")
    print(f"NOTE GLOBALE : {score['total_over_10']} / 10")
    for k, v in score["pillars"].items():
        print(f"  - {k}: {v} / 2.0")
    print("\nIndicateurs cles :")
    for k, v in score["counters"].items():
        print(f"  - {k}: {v}")
    print("\nInteractions :")
    print(f"  {json.dumps(interaction_results, ensure_ascii=False)}")
    print(f"\nRapport JSON : {report_path}")


if __name__ == "__main__":
    main()

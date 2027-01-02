"""Standalone 1-to-Many automated distribution builder for Telegram Deal Bot.

Reads `state/posted_deals.json` (zero changes to `src/`, zero secrets needed)
and generates inside `docs/` for free GitHub Pages hosting:
  - `docs/index.html`        (mobile-first deals hub + Telegram join CTA)
  - `docs/deals/<slug>.html` (SEO deal pages + OpenGraph + expired banners)
  - `docs/cards/<slug>.png`  (1000x1500 vertical Pinterest cards when Pillow is installed)
  - `docs/feed.xml`          (Pinterest RSS 2.0 + dlvr.it / IFTTT syndication feed)
  - `docs/sitemap.xml`       (Google Search Console sitemap)
  - `docs/robots.txt`        (crawler instructions)
  - `docs/<key>.txt`         (IndexNow domain ownership verification file)
  - `docs/.nojekyll`         (serve static files directly on GitHub Pages)

Optionally pings IndexNow (Bing, DuckDuckGo, Yandex, Yep) for newly added URLs
when `INDEXNOW_ENABLED=true`.

Pillow is strictly optional here: locally on Windows it degrades cleanly without
crashing, while GitHub Actions installs Pillow on Linux to render 1000x1500 PNGs.
"""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Iterable
from urllib.parse import quote_plus, urlparse
from xml.sax.saxutils import escape as xml_escape

import httpx

IST = timezone(timedelta(hours=5, minutes=30))
CARD_WIDTH = 1000
CARD_HEIGHT = 1500
MAX_PUBLISHED_DEALS = int(os.getenv("PAGES_MAX_DEALS", "80") or "80")
WEBSUB_HUB_URL = "https://pubsubhubbub.appspot.com/"
INDEXNOW_ENDPOINTS: tuple[str, ...] = (
    "https://api.indexnow.org/indexnow",
    "https://yandex.com/indexnow",
)

_BRAND_TIPS: dict[str, tuple[str, str, str]] = {
    "plum": ("B1G1 (~50% off) + free full-size gift", "Every ~6–8 weeks", "Skip 15–20% off; wait for B1G1 / Big Finale."),
    "dot & key": ("B1G1 / B2G2 (~50% off)", "Every ~6–8 weeks", "Combine with official prepaid freebie tiers."),
    "derma co": ("B1G1 / B2G2 (~50% off)", "Every ~6–8 weeks", "B1G1 beats flat 25% unless buying 1 low-ticket item."),
    "minimalist": ("Flat 15–20% off + free mini/gift", "Quarterly / major sales", "Rarely runs B1G1 — 15–20% off is usually strong."),
    "nykaa": ("30–55% off (Pink Friday / Hot Pink)", "3–4x/yr + monthly payday", "Compare exact brand D2C price before checking out."),
    "bella vita": ("Flat 40–60% off / combos", "Frequent / monthly", "Gift sets & combos drop lowest price per ml."),
    "beardo": ("Flat 50–70% off / ₹699 collections", "Monthly / festive", "Perfume sets regularly hit 50%+ off — avoid MRP."),
    "the man company": ("Up to 60–70% off / grooming kits", "Monthly / festive", "Combo kits & gift boxes give the best ₹/ml value."),
    "just herbs": ("Up to 55–75% off + freebies", "Every ~4–6 weeks", "Check ₹/ml on minis vs full-size lip/serum sets."),
    "earthrhythm": ("Flat 35–50% off / B1G1", "Every ~6–8 weeks", "Strongest savings during brand flash weekends."),
    "earth rhythm": ("Flat 35–50% off / B1G1", "Every ~6–8 weeks", "Strongest savings during brand flash weekends."),
    "mamaearth": ("B1G1 (~50% off) + cashback", "Every ~4–6 weeks", "Almost never pay full MRP; B1G1 cycles fast."),
    "mcaffeine": ("B1G1 / Flat 50% off + gift", "Every ~6–8 weeks", "Check min cart for free full-size gift."),
    "healthkart": ("Extra 10–25% off on sale price", "Payday / fitness fests", "Compare ₹ per 30g scoop, not tub MRP."),
    "bombay shaving": ("Flat 40–60% off / kits", "Monthly / festive", "Bundle kits save far more than single items."),
    "big muscles": ("Extra 10–25% off whey combos", "Payday / fitness fests", "Check effective ₹ per scoop after coupon."),
}

_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_TAG_RE = re.compile(r"<[^>]+>")
_DISCOUNT_LINE_RE = re.compile(r"(\d{1,2})\s*%\s*OFF", re.IGNORECASE)
_PRICE_LINE_RE = re.compile(r"(?:₹|Rs\.?\s*|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?", re.IGNORECASE)
_CODE_HTML_RE = re.compile(r"<code>(.*?)</code>", re.IGNORECASE | re.DOTALL)
_TERMS_HTML_RE = re.compile(r"<i>\s*T&amp;C:\s*(.*?)</i>", re.IGNORECASE | re.DOTALL)
_BADGE_B1G1_RE = re.compile(r"\b(b1g1|buy\s*1\s*get\s*1|b2g2|buy\s*2\s*get\s*2|buy\s*1\s*get\s*2)\b", re.IGNORECASE)

_PLACEHOLDER_COUPONS: frozenset[str] = frozenset(
    {
        "none",
        "null",
        "n/a",
        "na",
        "nil",
        "auto",
        "automatic",
        "autoapplied",
        "no code",
        "nocode",
        "code not required",
        "not required",
        "notrequired",
        "no coupon",
        "nocoupon",
        "deal activated",
        "dealactivated",
        "offer activated",
        "offeractivated",
        "activated",
        "apply directly",
    }
)

# Brand-aligned palettes (emerald/gold botanical hero + soft category cards)
# (bg_top, bg_bot, accent, accent_txt, pill_bg, pill_txt, ink, muted, card_bg)
_PALETTES: dict[str, tuple[str, str, str, str, str, str, str, str, str]] = {
    "Skincare": ("#F8F2EA", "#EDE0D2", "#113932", "#FFFFFF", "#113932", "#F8F2EA", "#1A2421", "#5E6B66", "#FFFFFF"),
    "Beauty": ("#FBF1F4", "#F0D8E2", "#8E2E58", "#FFFFFF", "#2B1822", "#FBF1F4", "#24151D", "#6F5460", "#FFFFFF"),
    "Fragrance": ("#112622", "#1C3530", "#D9A959", "#112622", "#F4EFE6", "#112622", "#FAF7F2", "#C6D0CC", "#18302B"),
    "Grooming": ("#EEF4F1", "#DAE8E1", "#1B5E4B", "#FFFFFF", "#152620", "#EEF4F1", "#13221D", "#4F665D", "#FFFFFF"),
    "Wellness": ("#F4F6EE", "#E3E9D5", "#4D6B2A", "#FFFFFF", "#222B16", "#F4F6EE", "#1F2616", "#5D6650", "#FFFFFF"),
    "Deals": ("#F3F5F4", "#E2E8E5", "#113932", "#FFFFFF", "#113932", "#F3F5F4", "#1A2421", "#586661", "#FFFFFF"),
}

_FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

_FONT_CANDIDATES_REG = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
)


@dataclass
class SiteDeal:
    deal_id: str
    slug: str
    title: str
    store: str
    affiliate_url: str
    posted_at_utc: str
    category: str
    price_text: str = ""
    discount_percent: int | None = None
    coupon_code: str = ""
    summary: str = ""
    terms: str = ""
    end_date: str = ""
    expired: bool = False
    card_filename: str = ""


def _safe_slug(deal_id: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", (deal_id or "").strip()).strip("-")
    return (cleaned or "deal")[:64]


def _clean_coupon(raw: str) -> str:
    code = html.unescape((raw or "").strip())
    if not code:
        return ""
    norm = re.sub(r"[^a-z0-9/ ]+", " ", code.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    if norm in _PLACEHOLDER_COUPONS or norm.replace(" ", "") in _PLACEHOLDER_COUPONS:
        return ""
    return code


def _safe_http_url(url: str) -> str:
    raw = (url or "").strip()
    if raw.lower().startswith(("https://", "http://")):
        return raw
    return ""


def _strip_tags(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG_RE.sub(" ", raw or ""))).strip()


def _detect_category(title: str, summary: str = "", store: str = "") -> str:
    hay = f"{title} {summary} {store}".lower()
    if any(k in hay for k in ("perfume", "fragrance", "edp", "edt", "cologne", "mist", "bella vita", "attar")):
        return "Fragrance"
    if any(k in hay for k in ("beard", "grooming", "trimmer", "shaving", "razor", "beardo", "bombay shaving", "ustraa", "man matters")):
        return "Grooming"
    if any(k in hay for k in ("whey", "protein", "multivitamin", "vitamin", "supplement", "wellness", "whatsup wellness", "healthkart", "pharmeasy")):
        return "Wellness"
    if any(k in hay for k in ("skincare", "sunscreen", "face wash", "cleanser", "moisturizer", "serum", "toner", "niacinamide", "retinol", "plum", "minimalist", "derma co", "dot & key", "personal touch", "mamaearth", "pilgrim", "mcaffeine")):
        return "Skincare"
    if any(k in hay for k in ("beauty", "makeup", "lipstick", "shampoo", "conditioner", "cream", "body wash", "lip balm", "iba cosmetics", "nykaa", "hair")):
        return "Beauty"
    return "Deals"


def _parse_utc(ts: str) -> datetime:
    raw = (ts or "").strip()
    try:
        return datetime.strptime(raw, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return datetime.now(timezone.utc)


def _format_expiry_label(end_date: str) -> str:
    val = (end_date or "").strip()
    if not val:
        return "While stocks last"
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", val):
        try:
            dt = datetime.strptime(val, "%Y-%m-%d")
            return f"Valid till {dt.strftime('%d %b %Y')}"
        except ValueError:
            return f"Valid till {val}"
    try:
        dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=IST)
        return f"Valid till {dt.astimezone(IST).strftime('%d %b %Y')}"
    except ValueError:
        return f"Valid till {val}"


def _parse_entry_to_site_deal(entry: dict) -> SiteDeal | None:
    deal_id = str(entry.get("deal_id") or "").strip()
    title = str(entry.get("title") or "").strip()
    aff_url = _safe_http_url(str(entry.get("url") or ""))
    if not deal_id or not title or not aff_url:
        return None

    posted_at_utc = str(entry.get("posted_at_utc") or "")
    end_date = str(entry.get("end_date") or "").strip()
    expired = bool(entry.get("expired", False))
    msg_html = str(entry.get("message_html") or "")

    discount: int | None = None
    price_text = ""
    store = ""
    coupon_code = ""
    terms = ""
    summary = ""

    if msg_html:
        dm = _DISCOUNT_LINE_RE.search(msg_html)
        if dm:
            discount = int(dm.group(1))
        cm = _CODE_HTML_RE.search(msg_html)
        if cm:
            coupon_code = _clean_coupon(_strip_tags(cm.group(1)))
        tm = _TERMS_HTML_RE.search(msg_html)
        if tm:
            terms = _strip_tags(tm.group(1))

        for line in msg_html.splitlines():
            clean = _strip_tags(line)
            if not clean:
                continue
            if "[EXPIRED]" in clean:
                expired = True
                continue
            if line.strip().startswith("🏪") or clean.startswith("🏪"):
                store = clean.lstrip("🏪").strip()
            elif clean.startswith("💰"):
                pm = _PRICE_LINE_RE.search(clean)
                if pm:
                    price_text = pm.group(0).strip()
            elif (
                clean.startswith(("🔥", "🎟", "⏳", "#", "T&C:", "Multi-use brand", "Contains affiliate"))
                or clean.lower() == title.lower()
                or "affiliate links" in clean.lower()
                or "valid till" in clean.lower()
                or "while stocks last" in clean.lower()
            ):
                continue
            elif not summary and len(clean) >= 12:
                summary = clean[:220]

    if discount is None:
        dm2 = _DISCOUNT_LINE_RE.search(title)
        if dm2:
            discount = int(dm2.group(1))
    if not price_text:
        pm2 = _PRICE_LINE_RE.search(title)
        if pm2:
            price_text = pm2.group(0).strip()

    category = _detect_category(title, summary, store)
    return SiteDeal(
        deal_id=deal_id,
        slug=_safe_slug(deal_id),
        title=title,
        store=store or "Verified Offer",
        affiliate_url=aff_url,
        posted_at_utc=posted_at_utc,
        category=category,
        price_text=price_text,
        discount_percent=discount,
        coupon_code=coupon_code,
        summary=summary,
        terms=terms,
        end_date=end_date,
        expired=expired,
    )


def load_site_deals(
    state_file: Path,
    *,
    max_deals: int = MAX_PUBLISHED_DEALS,
    cuelinks_only: bool = True,
    min_posted_utc: str = "",
) -> list[SiteDeal]:
    if not state_file.exists():
        return []
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    entries = raw.get("posted") or []
    if not isinstance(entries, list):
        return []
    cutoff_dt = _parse_utc(min_posted_utc) if min_posted_utc.strip() else None
    deals: list[SiteDeal] = []
    seen_slugs: set[str] = set()
    for entry in reversed(entries):
        if not isinstance(entry, dict):
            continue
        parsed = _parse_entry_to_site_deal(entry)
        if parsed is None or parsed.slug in seen_slugs:
            continue
        if cuelinks_only and not parsed.deal_id.startswith("cl_"):
            continue
        if cutoff_dt is not None and _parse_utc(parsed.posted_at_utc) < cutoff_dt:
            continue
        seen_slugs.add(parsed.slug)
        deals.append(parsed)
    deals.sort(key=lambda d: _parse_utc(d.posted_at_utc), reverse=True)
    return deals[:max_deals] if max_deals > 0 else deals


# -------- Optional Pillow 1000x1500 Pinterest Card Renderer --------

def _hex_rgb(code: str) -> tuple[int, int, int]:
    c = code.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _pick_badge(deal: SiteDeal) -> str:
    if deal.expired:
        return "OFFER ENDED"
    m = _BADGE_B1G1_RE.search(deal.title)
    if m:
        raw = m.group(1).lower().replace(" ", "")
        if "2get2" in raw or raw == "b2g2":
            return "BUY 2 GET 2"
        if "1get2" in raw:
            return "BUY 1 GET 2"
        return "BUY 1 GET 1 FREE"
    if deal.discount_percent:
        return f"FLAT {deal.discount_percent}% OFF"
    if deal.coupon_code:
        return "COUPON OFFER"
    return "VERIFIED DEAL"


def _render_card_png(deal: SiteDeal, *, handle: str, out_path: Path) -> bool:
    """Render a 1000x1500 PNG deal card if Pillow is available. Returns True on success."""
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False

    def load_font(size: int, bold: bool = False):
        for p in (_FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG):
            try:
                if Path(p).exists():
                    return ImageFont.truetype(p, size=size)
            except OSError:
                continue
        try:
            return ImageFont.load_default(size=size)  # type: ignore[call-arg]
        except TypeError:
            return ImageFont.load_default()

    def wrap(draw, text: str, font, max_w: int, max_lines: int) -> list[str]:
        words = (text or "").split()
        if not words:
            return []
        lines: list[str] = []
        cur = words[0]
        for w in words[1:]:
            trial = f"{cur} {w}"
            b = draw.textbbox((0, 0), trial, font=font)
            if (b[2] - b[0]) <= max_w:
                cur = trial
            else:
                lines.append(cur)
                cur = w
                if len(lines) == max_lines - 1:
                    break
        used = sum(len(x.split()) for x in lines)
        rest = " ".join(words[used:])
        if rest:
            clipped = rest
            while clipped:
                b = draw.textbbox((0, 0), clipped, font=font)
                if (b[2] - b[0]) <= max_w:
                    break
                clipped = (clipped.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…") if " " in clipped else (clipped[:-2] + "…")
            lines.append(clipped or rest[:24])
        return lines[:max_lines]

    bg_top, bg_bot, accent, accent_txt, pill_bg, pill_txt, ink, muted, card_bg = _PALETTES.get(
        deal.category, _PALETTES["Deals"]
    )
    if deal.expired:
        accent = "#7B2D2D"
        accent_txt = "#FFFFFF"

    top, bot = _hex_rgb(bg_top), _hex_rgb(bg_bot)
    strip = Image.new("RGB", (1, CARD_HEIGHT))
    px = strip.load()
    assert px is not None
    for y in range(CARD_HEIGHT):
        t = y / max(1, CARD_HEIGHT - 1)
        px[0, y] = (
            round(top[0] + (bot[0] - top[0]) * t),
            round(top[1] + (bot[1] - top[1]) * t),
            round(top[2] + (bot[2] - top[2]) * t),
        )
    canvas = strip.resize((CARD_WIDTH, CARD_HEIGHT), Image.Resampling.NEAREST)
    draw = ImageDraw.Draw(canvas, "RGBA")
    accent_rgb = _hex_rgb(accent)

    draw.ellipse((-180, -140, 340, 340), fill=(*accent_rgb, 26))
    draw.ellipse((740, 1120, 1220, 1600), fill=(*accent_rgb, 22))
    draw.rounded_rectangle((46, 56, CARD_WIDTH - 46, CARD_HEIGHT - 134), radius=42, fill=_hex_rgb(card_bg))
    draw.rounded_rectangle((46, 56, CARD_WIDTH - 46, CARD_HEIGHT - 134), radius=42, outline=(*accent_rgb, 55), width=3)

    f_pill = load_font(30, bold=True)
    f_cat = load_font(26, bold=True)
    f_badge = load_font(62, bold=True)
    f_title = load_font(58, bold=True)
    f_price = load_font(50, bold=True)
    f_code = load_font(36, bold=True)
    f_sub = load_font(31, bold=False)
    f_wm = load_font(30, bold=True)

    # Top row: Brand pill + category
    store_lbl = deal.store.upper()[:24]
    sbox = draw.textbbox((0, 0), store_lbl, font=f_pill)
    sw = sbox[2] - sbox[0]
    draw.rounded_rectangle((96, 108, 96 + sw + 56, 174), radius=33, fill=_hex_rgb(pill_bg))
    draw.text((124, 122), store_lbl, font=f_pill, fill=_hex_rgb(pill_txt))

    cat_lbl = deal.category.upper()
    cbox = draw.textbbox((0, 0), cat_lbl, font=f_cat)
    draw.text((CARD_WIDTH - 96 - (cbox[2] - cbox[0]), 126), cat_lbl, font=f_cat, fill=_hex_rgb(accent))

    # Offer badge
    badge = _pick_badge(deal)
    bf = f_badge
    while bf.size > 38:
        bb = draw.textbbox((0, 0), badge, font=bf)
        if (bb[2] - bb[0]) <= CARD_WIDTH - 240:
            break
        bf = load_font(bf.size - 4, bold=True)
    bb = draw.textbbox((0, 0), badge, font=bf)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    bx1, by1, bx2, by2 = 96, 214, CARD_WIDTH - 96, 354
    draw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=_hex_rgb(accent))
    draw.text(((CARD_WIDTH - bw) // 2, by1 + (by2 - by1 - bh) // 2 - 4), badge, font=bf, fill=_hex_rgb(accent_txt))

    # Centered editorial copy block
    title_lines = wrap(draw, deal.title, f_title, CARD_WIDTH - 176, 4)
    block_h = len(title_lines) * 76 + 38
    if deal.price_text:
        block_h += 82
    if deal.coupon_code:
        block_h += 120
    sub_lines = wrap(draw, deal.summary, f_sub, CARD_WIDTH - 180, 2) if deal.summary else []
    if sub_lines:
        block_h += len(sub_lines) * 44 + 20
    if deal.terms:
        block_h += 48

    top_y, bot_y = 392, CARD_HEIGHT - 292
    y = max(top_y, top_y + (bot_y - top_y - block_h) // 2)

    for line in title_lines:
        tb = draw.textbbox((0, 0), line, font=f_title)
        draw.text(((CARD_WIDTH - (tb[2] - tb[0])) // 2, y), line, font=f_title, fill=_hex_rgb(ink))
        y += 76

    y += 18
    draw.rounded_rectangle((CARD_WIDTH // 2 - 54, y - 6, CARD_WIDTH // 2 + 54, y + 2), radius=4, fill=_hex_rgb(accent))
    y += 28

    if deal.price_text:
        p_lbl = f"Deal Price: {deal.price_text}"
        pb = draw.textbbox((0, 0), p_lbl, font=f_price)
        draw.text(((CARD_WIDTH - (pb[2] - pb[0])) // 2, y), p_lbl, font=f_price, fill=_hex_rgb(accent))
        y += 82

    if deal.coupon_code:
        c_lbl = f"CODE: {deal.coupon_code}"
        kb = draw.textbbox((0, 0), c_lbl, font=f_code)
        kw = kb[2] - kb[0]
        pw = min(CARD_WIDTH - 192, kw + 96)
        px1 = (CARD_WIDTH - pw) // 2
        draw.rounded_rectangle((px1, y, px1 + pw, y + 84), radius=20, fill=(*accent_rgb, 24), outline=_hex_rgb(accent), width=3)
        draw.text(((CARD_WIDTH - kw) // 2, y + 21), c_lbl, font=f_code, fill=_hex_rgb(accent))
        y += 116

    for line in sub_lines:
        sb = draw.textbbox((0, 0), line, font=f_sub)
        if y < CARD_HEIGHT - 300:
            draw.text(((CARD_WIDTH - (sb[2] - sb[0])) // 2, y), line, font=f_sub, fill=_hex_rgb(muted))
            y += 44

    if deal.terms and y < CARD_HEIGHT - 290:
        tf = load_font(25, bold=False)
        tl = wrap(draw, f"T&C: {deal.terms}", tf, CARD_WIDTH - 180, 1)
        if tl:
            tb = draw.textbbox((0, 0), tl[0], font=tf)
            draw.text(((CARD_WIDTH - (tb[2] - tb[0])) // 2, y + 8), tl[0], font=tf, fill=_hex_rgb(muted))

    # Footer expiry + CTA hint
    exp_lbl = _format_expiry_label(deal.end_date)
    f_hint = load_font(26, bold=False)
    cta_y = CARD_HEIGHT - 244
    draw.line((120, cta_y - 26, CARD_WIDTH - 120, cta_y - 26), fill=(*accent_rgb, 60), width=2)
    hb = draw.textbbox((0, 0), exp_lbl, font=f_hint)
    draw.text(((CARD_WIDTH - (hb[2] - hb[0])) // 2, cta_y), exp_lbl, font=f_hint, fill=_hex_rgb(muted))
    sub_cta = "Tap link to grab deal · Instant alerts on Telegram"
    f_sc = load_font(26, bold=True)
    scb = draw.textbbox((0, 0), sub_cta, font=f_sc)
    draw.text(((CARD_WIDTH - (scb[2] - scb[0])) // 2, cta_y + 44), sub_cta, font=f_sc, fill=_hex_rgb(ink))

    # Bottom watermark bar
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    wm_text = f"Live B1G1 & coupon drops: {clean_handle}"
    wmb = draw.textbbox((0, 0), wm_text, font=f_wm)
    draw.rounded_rectangle((46, CARD_HEIGHT - 108, CARD_WIDTH - 46, CARD_HEIGHT - 36), radius=24, fill=_hex_rgb(pill_bg))
    draw.text(((CARD_WIDTH - (wmb[2] - wmb[0])) // 2, CARD_HEIGHT - 91), wm_text, font=f_wm, fill=_hex_rgb(pill_txt))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_bytes(buf.getvalue())
    return True


# -------- HTML, RSS, Sitemap, Robots & IndexNow Builders --------

_BASE_CSS = """
:root { --bg: #faf6f0; --ink: #17231f; --muted: #5a6863; --card: #ffffff; --brand: #113932; --gold: #d9a959; --border: #e4ded4; --expired: #8a2c2c; }
* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; background: var(--bg); color: var(--ink); line-height: 1.5; }
a { color: inherit; }
.top-cta { position: sticky; top: 0; z-index: 20; background: var(--brand); color: #faf6f0; padding: 11px 16px; display: flex; align-items: center; justify-content: center; gap: 12px; flex-wrap: wrap; text-align: center; box-shadow: 0 2px 10px rgba(17,57,50,.18); }
.top-cta span { font-size: 14px; font-weight: 500; }
.top-cta a { background: var(--gold); color: #112622; text-decoration: none; font-weight: 700; font-size: 13px; padding: 7px 16px; border-radius: 999px; white-space: nowrap; }
.wrap { max-width: 1020px; margin: 0 auto; padding: 26px 16px 60px; }
.hero { text-align: center; padding: 18px 8px 26px; }
.hero h1 { margin: 0 0 8px; font-size: clamp(26px, 4vw, 38px); color: var(--brand); letter-spacing: -.02em; }
.hero p { margin: 0 auto; max-width: 620px; color: var(--muted); font-size: 15px; }
.filters { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin: 18px 0 24px; }
.chip { border: 1px solid var(--border); background: var(--card); color: var(--ink); padding: 6px 14px; border-radius: 999px; font-size: 13px; font-weight: 600; cursor: pointer; }
.chip.active { background: var(--brand); color: #fff; border-color: var(--brand); }
.grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 18px; }
.card { background: var(--card); border: 1px solid var(--border); border-radius: 16px; overflow: hidden; display: flex; flex-direction: column; transition: transform .15s ease, box-shadow .15s ease; }
.card:hover { transform: translateY(-2px); box-shadow: 0 8px 24px rgba(17,57,50,.09); }
.card img { width: 100%; aspect-ratio: 2/3; object-fit: cover; display: block; background: #eee8df; }
.card-body { padding: 14px 15px 16px; display: flex; flex-direction: column; gap: 7px; flex: 1; }
.meta-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 11px; font-weight: 700; text-transform: uppercase; letter-spacing: .04em; color: var(--brand); }
.badge-exp { background: #fbe9e9; color: var(--expired); padding: 2px 8px; border-radius: 999px; }
.badge-live { background: #e3f1ed; color: var(--brand); padding: 2px 8px; border-radius: 999px; }
.card h2 { margin: 0; font-size: 16px; line-height: 1.35; }
.card h2 a { text-decoration: none; }
.price { font-size: 15px; font-weight: 700; color: var(--brand); }
.code-pill { display: inline-block; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; font-weight: 700; background: #f3ede2; border: 1px dashed var(--brand); color: var(--brand); padding: 4px 9px; border-radius: 8px; }
.btn { display: inline-block; text-align: center; text-decoration: none; background: var(--brand); color: #fff; font-weight: 700; font-size: 14px; padding: 10px 16px; border-radius: 10px; margin-top: auto; border: 0; cursor: pointer; }
.btn-gold { background: var(--gold); color: #112622; }
.btn-ghost { background: transparent; color: var(--brand); border: 1px solid var(--brand); }
.deal-detail { max-width: 780px; margin: 0 auto; background: var(--card); border: 1px solid var(--border); border-radius: 20px; padding: 26px; display: grid; grid-template-columns: 1fr; gap: 22px; }
@media (min-width: 700px) { .deal-detail.has-card { grid-template-columns: 300px 1fr; align-items: start; } }
.deal-detail img { width: 100%; border-radius: 14px; display: block; border: 1px solid var(--border); }
.exp-banner { background: #fbe9e9; color: var(--expired); border: 1px solid #ecc6c6; padding: 10px 14px; border-radius: 10px; font-weight: 700; font-size: 14px; }
.terms { font-size: 12px; color: var(--muted); border-top: 1px solid var(--border); padding-top: 12px; }
.nav-links { display: flex; flex-wrap: wrap; gap: 8px; justify-content: center; margin: 12px 0 4px; }
.nav-pill { text-decoration: none; font-size: 13px; font-weight: 600; color: var(--brand); background: #edf5f2; border: 1px solid #c9e0d9; padding: 6px 13px; border-radius: 999px; }
.nav-pill:hover { background: var(--brand); color: #fff; border-color: var(--brand); }
.share-row { display: flex; flex-wrap: wrap; gap: 8px; }
.share-btn { flex: 1 1 140px; text-align: center; text-decoration: none; font-size: 13px; font-weight: 700; padding: 9px 12px; border-radius: 10px; border: 1px solid var(--border); background: #fcfaf6; color: var(--ink); }
.share-btn:hover { border-color: var(--brand); color: var(--brand); }
.tip-box { background: #edf5f2; border: 1px solid #9cc8bc; border-radius: 14px; padding: 14px 16px; margin: 0 auto 22px; max-width: 780px; font-size: 14px; color: #17362f; }
.section-h { margin: 34px 0 14px; font-size: 20px; color: var(--brand); }
.brand-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(210px, 1fr)); gap: 12px; }
.brand-tile { display: flex; justify-content: space-between; align-items: center; text-decoration: none; background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 13px 15px; font-weight: 700; font-size: 14px; color: var(--brand); }
.brand-tile:hover { border-color: var(--brand); box-shadow: 0 4px 14px rgba(17,57,50,.08); }
.brand-count { font-size: 12px; font-weight: 600; color: var(--muted); background: #f3ede2; padding: 3px 8px; border-radius: 999px; }
footer { text-align: center; color: var(--muted); font-size: 12px; margin-top: 40px; padding: 0 16px; }
"""


def _verify_meta_tag(pinterest_verify_code: str) -> str:
    code = (pinterest_verify_code or "").strip()
    if not code:
        return ""
    return f'<meta name="p:domain_verify" content="{html.escape(code)}"/>'


def _tax_slug(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9]+", "-", (name or "").lower().replace("&", " and ")).strip("-")
    return cleaned[:48] or "deals"


def _brand_tip(store: str) -> tuple[str, str, str] | None:
    low = (store or "").strip().lower()
    for key, val in _BRAND_TIPS.items():
        if key in low:
            return val
    return None


def _numeric_inr_price(price_text: str) -> str:
    if not price_text:
        return ""
    m = re.search(r"(?:₹|Rs\.?\s*)(\d[\d,]*(?:\.\d{1,2})?)", price_text, re.IGNORECASE)
    if not m:
        return ""
    return m.group(1).replace(",", "")


def _json_ld_tag(obj: dict | list) -> str:
    raw = json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/ld+json">{raw}</script>'


def _social_meta_tags(
    *,
    title: str,
    description: str,
    url: str,
    site_name: str,
    image_url: str = "",
    og_type: str = "website",
) -> str:
    lines = [
        f'<meta property="og:site_name" content="{html.escape(site_name)}"/>',
        f'<meta property="og:title" content="{html.escape(title)}"/>',
        f'<meta property="og:description" content="{html.escape(description[:158])}"/>',
        f'<meta property="og:type" content="{html.escape(og_type)}"/>',
        f'<meta property="og:url" content="{html.escape(url)}"/>',
        '<meta name="twitter:card" content="summary_large_image"/>' if image_url else '<meta name="twitter:card" content="summary"/>',
        f'<meta name="twitter:title" content="{html.escape(title)}"/>',
        f'<meta name="twitter:description" content="{html.escape(description[:158])}"/>',
    ]
    if image_url:
        lines.append(f'<meta property="og:image" content="{html.escape(image_url)}"/>')
        lines.append(f'<meta name="twitter:image" content="{html.escape(image_url)}"/>')
    return "\n  ".join(lines)


def _deal_card_html(d: SiteDeal, *, prefix: str = "") -> str:
    img_tag = (
        f'<a href="{prefix}deals/{html.escape(d.slug)}.html"><img src="{prefix}cards/{html.escape(d.slug)}.png" alt="{html.escape(d.title)}" loading="lazy"/></a>'
        if d.card_filename
        else ""
    )
    status_pill = (
        '<span class="badge-exp">Ended</span>'
        if d.expired
        else (
            f'<span class="badge-live">{d.discount_percent}% OFF</span>'
            if d.discount_percent
            else '<span class="badge-live">Live</span>'
        )
    )
    price_html = f'<div class="price">{html.escape(d.price_text)}</div>' if d.price_text else ""
    code_html = f'<div><span class="code-pill">{html.escape(d.coupon_code)}</span></div>' if d.coupon_code else ""
    btn_lbl = "View Details" if d.expired else "View Offer &rarr;"
    return (
        f'<article class="card" data-cat="{html.escape(d.category)}">'
        f"{img_tag}"
        f'<div class="card-body">'
        f'<div class="meta-row"><span>{html.escape(d.store)} &middot; {html.escape(d.category)}</span>{status_pill}</div>'
        f'<h2><a href="{prefix}deals/{html.escape(d.slug)}.html">{html.escape(d.title)}</a></h2>'
        f"{price_html}{code_html}"
        f'<div style="font-size:12px;color:#5a6863;">{html.escape(_format_expiry_label(d.end_date))}</div>'
        f'<a class="btn" href="{prefix}deals/{html.escape(d.slug)}.html">{btn_lbl}</a>'
        f"</div></article>"
    )


def _pick_default_og_image(deals: list[SiteDeal], *, base_url: str) -> str:
    for d in deals:
        if not d.expired and d.card_filename:
            return f"{base_url}/cards/{d.card_filename}"
    for d in deals:
        if d.card_filename:
            return f"{base_url}/cards/{d.card_filename}"
    return ""


def _render_index_html(
    deals: list[SiteDeal],
    *,
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    pinterest_verify_code: str,
) -> str:
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    categories = sorted({d.category for d in deals})
    chips = ['<button class="chip active" data-cat="ALL">All</button>'] + [
        f'<button class="chip" data-cat="{html.escape(c)}">{html.escape(c)}</button>' for c in categories
    ]
    cat_pills = "".join(
        f'<a class="nav-pill" href="categories/{html.escape(_tax_slug(c))}.html">{html.escape(c)} Deals</a>'
        for c in categories
    )
    store_counts: dict[str, int] = {}
    for d in deals:
        if d.store and d.store.lower() not in {"india store", "deals"}:
            store_counts[d.store] = store_counts.get(d.store, 0) + 1
    top_brands = sorted(store_counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))[:8]
    brand_pills = "".join(
        f'<a class="nav-pill" href="brands/{html.escape(_tax_slug(name))}.html">{html.escape(name)} ({cnt})</a>'
        for name, cnt in top_brands
    )

    grid_html = "\n".join(_deal_card_html(d) for d in deals) or '<p style="text-align:center;color:#5a6863;">Fresh verified deals are added automatically every 30 minutes.</p>'
    if deals:
        latest_dt = max(_parse_utc(d.posted_at_utc) for d in deals)
        updated = latest_dt.astimezone(IST).strftime("%d %b %Y, %I:%M %p IST")
    else:
        updated = "Pending first drop"

    desc = (
        f"Daily verified skincare, perfume, grooming & wellness deals in India. "
        f"Official multi-use brand coupons & B1G1 alerts updated automatically on Telegram {clean_handle}."
    )
    og_img = _pick_default_og_image(deals, base_url=base_url)
    ld_graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "name": channel_title,
                "url": f"{base_url}/",
                "sameAs": [tg_url],
            },
            {
                "@type": "WebSite",
                "name": channel_title,
                "url": f"{base_url}/",
                "description": desc,
                "inLanguage": "en-IN",
            },
        ],
    }

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{html.escape(channel_title)} — Verified B1G1, Coupons &amp; Drops</title>
  <meta name="description" content="{html.escape(desc)}"/>
  <link rel="canonical" href="{html.escape(base_url)}/"/>
  <link rel="alternate" type="application/rss+xml" title="{html.escape(channel_title)} RSS" href="{html.escape(base_url)}/feed.xml"/>
  <link rel="alternate" type="application/feed+json" title="{html.escape(channel_title)} JSON Feed" href="{html.escape(base_url)}/feed.json"/>
  {_social_meta_tags(title=channel_title, description=desc, url=f"{base_url}/", site_name=channel_title, image_url=og_img)}
  {_verify_meta_tag(pinterest_verify_code)}
  {_json_ld_tag(ld_graph)}
  <style>{_BASE_CSS}</style>
</head>
<body>
  <div class="top-cta">
    <span>Get live B1G1 &amp; coupon alerts first on Telegram ({html.escape(clean_handle)})</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free Channel &rarr;</a>
  </div>
  <main class="wrap">
    <section class="hero">
      <h1>{html.escape(channel_title)}</h1>
      <p>Automated, verified skincare, fragrance, grooming &amp; wellness offers in India. Official brand codes only &mdash; updated every 30 minutes with live expiry labels.</p>
      <div class="nav-links" style="margin:16px 0 8px;">
        <a class="btn btn-gold" href="tools.html" style="font-size:13px;padding:9px 18px;border-radius:999px;margin-top:0;">&#129518; Free Price/ml Calculator &amp; Sale Calendar</a>
        <a class="nav-pill" href="brands/index.html" style="padding:9px 16px;">All Brands ({len(store_counts)})</a>
      </div>
      <div class="nav-links">{cat_pills}</div>
      <div class="filters">{"".join(chips)}</div>
    </section>
    <section class="grid" id="grid">{grid_html}</section>
    {f'<section style="margin-top:34px;text-align:center;"><h2 class="section-h" style="margin-bottom:10px;">Popular Brands Tracked</h2><div class="nav-links">{brand_pills}<a class="nav-pill" href="brands/index.html">View All &rarr;</a></div></section>' if brand_pills else ''}
  </main>
  <footer>
    Updated {html.escape(updated)} &middot; <a href="brands/index.html">Brands</a> &middot; <a href="tools.html">Calculator &amp; Sale Calendar</a> &middot; <a href="feed.xml">RSS Feed</a> &middot; <a href="feed.json">JSON Feed</a> &middot; <a href="deals.json">API JSON</a> &middot; <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Telegram {html.escape(clean_handle)}</a><br/>
    Multi-use brand codes; min. cart, T&amp;C &amp; expiry apply. This site contains affiliate links.
  </footer>
  <script>
    document.querySelectorAll('.chip').forEach(btn => btn.addEventListener('click', () => {{
      document.querySelectorAll('.chip').forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      const cat = btn.dataset.cat;
      document.querySelectorAll('#grid .card').forEach(c => {{
        c.style.display = (cat === 'ALL' || c.dataset.cat === cat) ? 'flex' : 'none';
      }});
    }}));
  </script>
</body>
</html>
"""


def _render_deal_html(
    deal: SiteDeal,
    *,
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    pinterest_verify_code: str,
    related_deals: list[SiteDeal] | None = None,
) -> str:
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    page_url = f"{base_url}/deals/{deal.slug}.html"
    og_img_url = f"{base_url}/cards/{deal.slug}.png" if deal.card_filename else ""
    img_block = f'<img src="../cards/{html.escape(deal.slug)}.png" alt="{html.escape(deal.title)}"/>' if deal.card_filename else ""
    has_card_cls = " has-card" if deal.card_filename else ""
    exp_banner = '<div class="exp-banner">&#10060; This offer has ended. Join Telegram below for today&rsquo;s live drops!</div>' if deal.expired else ""
    price_block = f'<div class="price" style="font-size:20px;">{html.escape(deal.price_text)}</div>' if deal.price_text else ""
    summary_block = f'<p style="margin:0;color:#3d4d48;">{html.escape(deal.summary)}</p>' if deal.summary else ""
    terms_block = f'<div class="terms"><strong>T&amp;C:</strong> {html.escape(deal.terms)}</div>' if deal.terms else ""
    code_block = ""
    if deal.coupon_code:
        code_block = (
            f'<div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">'
            f'<span class="code-pill" id="coupon" style="font-size:15px;padding:7px 14px;">{html.escape(deal.coupon_code)}</span>'
            f'<button class="btn btn-ghost" style="margin-top:0;padding:7px 14px;font-size:13px;" data-code="{html.escape(deal.coupon_code)}" onclick="navigator.clipboard.writeText(this.dataset.code);this.textContent=\'Copied!\';">Copy Code</button>'
            f"</div>"
        )
    cta_btn = (
        f'<a class="btn btn-gold" href="{html.escape(tg_url)}" target="_blank" rel="noopener">See Latest Live Deals on {html.escape(clean_handle)} &rarr;</a>'
        if deal.expired
        else f'<a class="btn" href="{html.escape(deal.affiliate_url)}" target="_blank" rel="nofollow sponsored noopener">Grab Deal at {html.escape(deal.store)} &rarr;</a>'
    )
    share_msg = f"{deal.title} ({deal.store}) — live skincare & grooming alerts on {clean_handle}: {page_url}"
    wa_href = f"https://wa.me/?text={quote_plus(share_msg)}"
    tg_share_href = f"https://t.me/share/url?url={quote_plus(tg_url)}&text={quote_plus(f'{deal.title} ({deal.store}) — Live alerts on {clean_handle}')}"

    brand_slug = _tax_slug(deal.store)
    cat_slug = _tax_slug(deal.category)
    brand_link_html = (
        f'<a href="../brands/{html.escape(brand_slug)}.html" style="color:#113932;font-weight:600;text-decoration:none;">{html.escape(deal.store)}</a>'
        if deal.store and deal.store.lower() not in {"india store", "deals"}
        else html.escape(deal.store)
    )
    cat_link_html = f'<a href="../categories/{html.escape(cat_slug)}.html" style="color:#113932;font-weight:600;text-decoration:none;">{html.escape(deal.category)}</a>'

    related_html = ""
    if related_deals:
        rcards = "\n".join(_deal_card_html(r, prefix="../") for r in related_deals[:4])
        related_html = f'<section style="max-width:980px;margin:34px auto 0;"><h2 class="section-h">More {html.escape(deal.category)} &amp; {html.escape(deal.store)} Offers</h2><div class="grid">{rcards}</div></section>'

    desc_meta = f"{deal.store} — {deal.title}. {_format_expiry_label(deal.end_date)}. Live alerts on Telegram {clean_handle}."
    offer_ld: dict = {
        "@type": "Offer",
        "name": deal.title,
        "url": page_url,
        "seller": {"@type": "Organization", "name": deal.store},
        "availability": "https://schema.org/Discontinued" if deal.expired else "https://schema.org/InStock",
        "description": desc_meta[:240],
    }
    num_price = _numeric_inr_price(deal.price_text)
    if num_price:
        offer_ld["priceCurrency"] = "INR"
        offer_ld["price"] = num_price
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", deal.end_date or ""):
        offer_ld["validThrough"] = f"{deal.end_date}T23:59:59+05:30"

    ld_graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "All Deals", "item": f"{base_url}/"},
                    {"@type": "ListItem", "position": 2, "name": deal.category, "item": f"{base_url}/categories/{cat_slug}.html"},
                    {"@type": "ListItem", "position": 3, "name": deal.title, "item": page_url},
                ],
            },
            offer_ld,
        ],
    }

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{html.escape(deal.title)} ({html.escape(deal.store)}) | {html.escape(channel_title)}</title>
  <meta name="description" content="{html.escape(desc_meta[:158])}"/>
  {_social_meta_tags(title=f"{deal.title} ({deal.store})", description=desc_meta, url=page_url, site_name=channel_title, image_url=og_img_url, og_type="article")}
  <link rel="canonical" href="{html.escape(page_url)}"/>
  {_verify_meta_tag(pinterest_verify_code)}
  {_json_ld_tag(ld_graph)}
  <style>{_BASE_CSS}</style>
</head>
<body>
  <div class="top-cta">
    <span>Never miss a B1G1 drop &mdash; join {html.escape(clean_handle)} on Telegram</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free &rarr;</a>
  </div>
  <main class="wrap">
    <p style="margin:0 0 14px;font-size:13px;"><a href="../index.html" style="color:#113932;font-weight:600;text-decoration:none;">&larr; All Deals</a> &middot; {cat_link_html} &middot; {brand_link_html}</p>
    <article class="deal-detail{has_card_cls}">
      {img_block}
      <div style="display:flex;flex-direction:column;gap:12px;">
        <div class="meta-row"><span>{html.escape(deal.store)} &middot; {html.escape(deal.category)}</span><span>{html.escape(_format_expiry_label(deal.end_date))}</span></div>
        {exp_banner}
        <h1 style="margin:0;font-size:clamp(22px,3vw,28px);line-height:1.25;">{html.escape(deal.title)}</h1>
        {price_block}
        {code_block}
        {summary_block}
        <div style="display:flex;flex-direction:column;gap:10px;margin-top:6px;">
          {cta_btn}
          <a class="btn btn-ghost" href="{html.escape(tg_url)}" target="_blank" rel="noopener">Get Instant Telegram Alerts ({html.escape(clean_handle)})</a>
        </div>
        <div class="share-row">
          <a class="share-btn" href="{html.escape(wa_href)}" target="_blank" rel="noopener">Share on WhatsApp</a>
          <a class="share-btn" href="{html.escape(tg_share_href)}" target="_blank" rel="noopener">Share on Telegram</a>
        </div>
        {terms_block}
        <div style="font-size:11px;color:#6c7772;">Multi-use brand codes; min. cart, T&amp;C &amp; expiry apply. Contains affiliate links.</div>
      </div>
    </article>
    {related_html}
  </main>
  <footer><a href="../index.html">{html.escape(channel_title)}</a> &middot; <a href="../brands/index.html">All Brands</a> &middot; <a href="../tools.html">Calculator</a> &middot; <a href="../feed.xml">RSS Feed</a></footer>
</body>
</html>
"""


def _render_collection_html(
    *,
    heading: str,
    meta_title: str,
    description: str,
    canonical_url: str,
    deals: list[SiteDeal],
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    pinterest_verify_code: str,
    breadcrumb_label: str,
    tip_html: str = "",
    extra_pills_html: str = "",
) -> str:
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    active = [d for d in deals if not d.expired]
    ended = [d for d in deals if d.expired]
    active_grid = "\n".join(_deal_card_html(d, prefix="../") for d in active) or (
        f'<p style="text-align:center;color:#5a6863;grid-column:1/-1;">No active offers right now &mdash; join <a href="{html.escape(tg_url)}" target="_blank" rel="noopener" style="color:#113932;font-weight:700;">{html.escape(clean_handle)}</a> to get pinged the minute the next drop goes live.</p>'
    )
    ended_section = (
        f'<h2 class="section-h">Recently Ended Offers (Price History)</h2><section class="grid">{chr(10).join(_deal_card_html(d, prefix="../") for d in ended[:12])}</section>'
        if ended
        else ""
    )
    og_img = _pick_default_og_image(deals, base_url=base_url)
    ld_graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "All Deals", "item": f"{base_url}/"},
                    {"@type": "ListItem", "position": 2, "name": breadcrumb_label, "item": canonical_url},
                ],
            },
            {
                "@type": "CollectionPage",
                "name": meta_title,
                "description": description,
                "url": canonical_url,
                "inLanguage": "en-IN",
            },
        ],
    }
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{html.escape(meta_title)}</title>
  <meta name="description" content="{html.escape(description[:158])}"/>
  {_social_meta_tags(title=meta_title, description=description, url=canonical_url, site_name=channel_title, image_url=og_img)}
  <link rel="canonical" href="{html.escape(canonical_url)}"/>
  {_verify_meta_tag(pinterest_verify_code)}
  {_json_ld_tag(ld_graph)}
  <style>{_BASE_CSS}</style>
</head>
<body>
  <div class="top-cta">
    <span>Get instant {html.escape(breadcrumb_label)} alerts on Telegram ({html.escape(clean_handle)})</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free Channel &rarr;</a>
  </div>
  <main class="wrap">
    <p style="margin:0 0 12px;font-size:13px;"><a href="../index.html" style="color:#113932;font-weight:600;text-decoration:none;">&larr; All Deals</a> &middot; <a href="../brands/index.html" style="color:#113932;font-weight:600;text-decoration:none;">All Brands</a> &middot; <a href="../tools.html" style="color:#113932;font-weight:600;text-decoration:none;">Price/ml Calculator</a></p>
    <section class="hero" style="padding:10px 4px 18px;">
      <h1>{html.escape(heading)}</h1>
      <p>{html.escape(description)}</p>
      {f'<div class="nav-links" style="margin-top:14px;">{extra_pills_html}</div>' if extra_pills_html else ''}
    </section>
    {tip_html}
    <h2 class="section-h">Active Offers ({len(active)})</h2>
    <section class="grid">{active_grid}</section>
    {ended_section}
  </main>
  <footer><a href="../index.html">{html.escape(channel_title)}</a> &middot; <a href="../brands/index.html">Brands</a> &middot; <a href="../tools.html">Calculator</a> &middot; <a href="../feed.xml">RSS Feed</a> &middot; <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Telegram {html.escape(clean_handle)}</a><br/>Multi-use brand codes; min. cart, T&amp;C &amp; expiry apply. Contains affiliate links.</footer>
</body>
</html>
"""


def _render_brands_index_html(
    brand_groups: list[tuple[str, str, list[SiteDeal]]],
    *,
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    pinterest_verify_code: str,
) -> str:
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    canonical_url = f"{base_url}/brands/index.html"
    desc = f"Browse Indian skincare, fragrance, grooming & wellness coupon pages by brand. Live alerts updated every 30 min on Telegram {clean_handle}."
    tiles = "\n".join(
        f'<a class="brand-tile" href="{html.escape(slug)}.html"><span>{html.escape(name)}</span><span class="brand-count">{sum(1 for d in ds if not d.expired)} live</span></a>'
        for name, slug, ds in brand_groups
    )
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>All Brands — Coupons, B1G1 &amp; Sale Alerts | {html.escape(channel_title)}</title>
  <meta name="description" content="{html.escape(desc[:158])}"/>
  {_social_meta_tags(title=f"All Brands | {channel_title}", description=desc, url=canonical_url, site_name=channel_title)}
  <link rel="canonical" href="{html.escape(canonical_url)}"/>
  {_verify_meta_tag(pinterest_verify_code)}
  <style>{_BASE_CSS}</style>
</head>
<body>
  <div class="top-cta">
    <span>Never miss a brand sale drop &mdash; join {html.escape(clean_handle)} on Telegram</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free &rarr;</a>
  </div>
  <main class="wrap">
    <p style="margin:0 0 12px;font-size:13px;"><a href="../index.html" style="color:#113932;font-weight:600;text-decoration:none;">&larr; All Deals</a> &middot; <a href="../tools.html" style="color:#113932;font-weight:600;text-decoration:none;">Price/ml Calculator</a></p>
    <section class="hero">
      <h1>Tracked Brands Directory</h1>
      <p>Every Indian D2C skincare, perfume, grooming &amp; wellness brand tracked automatically every 30 minutes.</p>
    </section>
    <section class="brand-grid">{tiles}</section>
  </main>
  <footer><a href="../index.html">{html.escape(channel_title)}</a> &middot; <a href="../tools.html">Calculator</a> &middot; <a href="../feed.xml">RSS Feed</a> &middot; <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Telegram {html.escape(clean_handle)}</a></footer>
</body>
</html>
"""


def _render_rss_xml(
    deals: list[SiteDeal],
    *,
    docs_dir: Path,
    base_url: str,
    channel_title: str,
    handle: str,
) -> str:
    """Build valid Pinterest-compatible RSS 2.0 XML feed (active deals only, oldest-first for Pinterest)."""
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    latest_dt = max((_parse_utc(d.posted_at_utc) for d in deals), default=datetime(2026, 1, 1, tzinfo=timezone.utc))
    now_rfc = format_datetime(latest_dt)
    active = [d for d in deals if not d.expired]
    # Pinterest publishes RSS oldest-first; keep active items ordered oldest -> newest
    active.sort(key=lambda d: _parse_utc(d.posted_at_utc))

    items_xml: list[str] = []
    for d in active:
        link = f"{base_url}/deals/{d.slug}.html"
        pub = format_datetime(_parse_utc(d.posted_at_utc))
        desc_parts = [f"{d.store}: {d.title}."]
        if d.price_text:
            desc_parts.append(f"Price: {d.price_text}.")
        if d.coupon_code:
            desc_parts.append(f"Code: {d.coupon_code}.")
        desc_parts.append(_format_expiry_label(d.end_date) + ".")
        desc_parts.append(f"Live daily alerts on Telegram {clean_handle}.")
        desc = " ".join(desc_parts)

        enc_tag = ""
        media_tag = ""
        if d.card_filename:
            card_path = docs_dir / "cards" / d.card_filename
            if card_path.exists():
                card_url = f"{base_url}/cards/{d.card_filename}"
                enc_tag = f'\n      <enclosure url="{xml_escape(card_url)}" type="image/png" length="{card_path.stat().st_size}"/>'
                media_tag = f'\n      <media:content url="{xml_escape(card_url)}" medium="image" type="image/png" width="{CARD_WIDTH}" height="{CARD_HEIGHT}"/>'

        items_xml.append(
            f"""    <item>
      <title>{xml_escape(d.title)}</title>
      <link>{xml_escape(link)}</link>
      <guid isPermaLink="true">{xml_escape(link)}</guid>
      <pubDate>{xml_escape(pub)}</pubDate>
      <description>{xml_escape(desc)}</description>{enc_tag}{media_tag}
    </item>"""
        )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{xml_escape(channel_title)}</title>
    <link>{xml_escape(base_url)}/</link>
    <atom:link href="{xml_escape(base_url)}/feed.xml" rel="self" type="application/rss+xml"/>
    <atom:link href="{xml_escape(WEBSUB_HUB_URL)}" rel="hub"/>
    <description>{xml_escape(f'Verified Indian skincare, fragrance & grooming deals. Live alerts on Telegram {clean_handle}.')}</description>
    <language>en-in</language>
    <lastBuildDate>{xml_escape(now_rfc)}</lastBuildDate>
{chr(10).join(items_xml)}
  </channel>
</rss>
"""


def _render_tools_html(
    *,
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    pinterest_verify_code: str,
    og_image_url: str = "",
) -> str:
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    page_url = f"{base_url}/tools.html"
    desc = "Free calculator to compare mini vs jumbo skincare, sunscreen, perfume & whey packs in ₹/ml and ₹/month, plus a typical Indian brand sale calendar (Plum, Nykaa, Dot & Key, Minimalist, Bella Vita, Beardo)."
    ld_graph = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "BreadcrumbList",
                "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": "All Deals", "item": f"{base_url}/"},
                    {"@type": "ListItem", "position": 2, "name": "Price/ml Calculator & Sale Calendar", "item": page_url},
                ],
            },
            {
                "@type": "WebApplication",
                "name": "Indian Skincare Price-per-ml Calculator & Sale Calendar",
                "url": page_url,
                "applicationCategory": "ShoppingApplication",
                "operatingSystem": "All",
                "description": desc,
                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "INR"},
            },
        ],
    }
    share_tool_msg = f"Free Indian Skincare Price/ml Calculator & Brand Sale Calendar (Plum, Nykaa, Dot & Key, Minimalist, Beardo): {page_url}"
    wa_tool_href = f"https://wa.me/?text={quote_plus(share_tool_msg)}"
    tg_tool_href = f"https://t.me/share/url?url={quote_plus(page_url)}&text={quote_plus('Free Skincare Price/ml Calculator & Brand Sale Calendar — alerts on ' + clean_handle)}"
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>Indian Skincare Price-per-ml Calculator &amp; Sale Calendar | {html.escape(channel_title)}</title>
  <meta name="description" content="{html.escape(desc)}"/>
  {_social_meta_tags(title="Indian Skincare Price-per-ml Calculator & Sale Calendar", description=desc, url=page_url, site_name=channel_title, image_url=og_image_url)}
  <link rel="canonical" href="{html.escape(page_url)}"/>
  {_verify_meta_tag(pinterest_verify_code)}
  {_json_ld_tag(ld_graph)}
  <style>
    {_BASE_CSS}
    .tool-card {{ background: var(--card); border: 1px solid var(--border); border-radius: 18px; padding: 22px; margin-bottom: 22px; }}
    .tool-card h2 {{ margin: 0 0 6px; font-size: 20px; color: var(--brand); }}
    .tool-card p.sub {{ margin: 0 0 16px; color: var(--muted); font-size: 14px; }}
    .pair {{ display: grid; grid-template-columns: 1fr; gap: 14px; }}
    @media (min-width: 680px) {{ .pair {{ grid-template-columns: 1fr 1fr; }} }}
    .box {{ border: 1px solid var(--border); border-radius: 14px; padding: 15px; background: #fcfaf6; }}
    .box.winner {{ border: 2px solid var(--brand); background: #edf5f2; }}
    .box h3 {{ margin: 0 0 10px; font-size: 15px; display: flex; justify-content: space-between; align-items: center; }}
    label {{ display: block; font-size: 12px; font-weight: 600; color: var(--muted); margin: 8px 0 3px; }}
    input, select {{ width: 100%; padding: 9px 11px; border: 1px solid var(--border); border-radius: 9px; font-size: 14px; background: #fff; color: var(--ink); }}
    .result-bar {{ margin-top: 14px; padding: 13px 16px; border-radius: 12px; background: var(--brand); color: #faf6f0; font-size: 14px; font-weight: 600; text-align: center; }}
    .result-sub {{ font-size: 13px; color: var(--brand); margin-top: 10px; font-weight: 700; }}
    .verdict {{ margin-top: 14px; padding: 13px 16px; border-radius: 12px; font-size: 14px; font-weight: 700; text-align: center; }}
    .v-buy {{ background: #e3f1ed; color: #113932; border: 1px solid #9cc8bc; }}
    .v-ok {{ background: #fbf4e4; color: #6c4d0f; border: 1px solid #e6cb88; }}
    .v-wait {{ background: #fbe9e9; color: #8a2c2c; border: 1px solid #e8b8b8; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; margin-top: 14px; }}
    th, td {{ text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--border); vertical-align: top; }}
    th {{ background: #f3ede2; color: var(--brand); font-size: 12px; text-transform: uppercase; letter-spacing: .03em; }}
    .tbl-wrap {{ overflow-x: auto; }}
  </style>
</head>
<body>
  <div class="top-cta">
    <span>Tired of checking manually? Free alerts on Telegram ({html.escape(clean_handle)}) when brands drop</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free Channel &rarr;</a>
  </div>
  <main class="wrap" style="max-width:860px;">
    <p style="margin:0 0 12px;font-size:13px;"><a href="index.html" style="color:#113932;font-weight:600;text-decoration:none;">&larr; Browse Today&rsquo;s Live Deals</a></p>
    <section class="hero" style="padding:8px 4px 20px;">
      <h1>Skincare Price/ml Calculator &amp; Sale Calendar</h1>
      <p>Bookmark or share this free tool before checkout &mdash; check whether the jumbo pack actually saves money, and whether today&rsquo;s discount beats a brand&rsquo;s usual sale.</p>
    </section>

    <section class="tool-card">
      <h2>1. Price-per-ml / Cost-per-wash Calculator</h2>
      <p class="sub">Compare a mini pack, jumbo pack, or B1G1 combo side by side. Enter total effective price (after coupon) and total quantity (ml, g, or washes).</p>
      <div class="pair">
        <div class="box" id="boxA">
          <h3><span>Option A</span><span id="tagA"></span></h3>
          <label for="nameA">Label (optional)</label>
          <input id="nameA" type="text" value="Mini / Single Pack" placeholder="e.g. 30 ml Serum"/>
          <label for="priceA">Final Price (₹)</label>
          <input id="priceA" type="number" min="0" step="0.01" value="399"/>
          <label for="qtyA">Total Quantity (ml / g / washes)</label>
          <input id="qtyA" type="number" min="0.01" step="0.01" value="30"/>
          <div class="result-sub" id="statA"></div>
        </div>
        <div class="box" id="boxB">
          <h3><span>Option B</span><span id="tagB"></span></h3>
          <label for="nameB">Label (optional)</label>
          <input id="nameB" type="text" value="Jumbo / B1G1 Combo" placeholder="e.g. 2 x 30 ml B1G1"/>
          <label for="priceB">Final Price (₹)</label>
          <input id="priceB" type="number" min="0" step="0.01" value="599"/>
          <label for="qtyB">Total Quantity (ml / g / washes)</label>
          <input id="qtyB" type="number" min="0.01" step="0.01" value="60"/>
          <div class="result-sub" id="statB"></div>
        </div>
      </div>
      <div style="margin-top:12px;max-width:300px;">
        <label for="dailyUse">Optional: Daily usage (ml / g / washes per day)</label>
        <input id="dailyUse" type="number" min="0" step="0.1" value="1"/>
      </div>
      <div class="result-bar" id="calcSummary">Enter prices and quantities to compare.</div>
    </section>

    <section class="tool-card">
      <h2>2. Indian Skincare &amp; Grooming Wait-or-Buy Checker</h2>
      <p class="sub">Pick a brand and type the discount you see right now to check if it matches their typical best drop.</p>
      <div class="pair">
        <div>
          <label for="brandSel">Brand</label>
          <select id="brandSel"></select>
        </div>
        <div>
          <label for="discInput">Discount You See Today (%)</label>
          <input id="discInput" type="number" min="0" max="95" step="1" value="25"/>
        </div>
      </div>
      <div class="verdict v-ok" id="verdictBox"></div>
      <div class="tbl-wrap">
        <table>
          <thead><tr><th>Brand</th><th>Typical Best Drop</th><th>Approx. Cycle</th><th>Tip</th></tr></thead>
          <tbody id="calBody"></tbody>
        </table>
      </div>
      <p style="font-size:11px;color:#6c7772;margin:12px 0 0;">Sale cycles are typical historical patterns across Indian D2C &amp; marketplace sales and can change by launch, season, or stock. Always verify final checkout T&amp;C.</p>
    </section>

    <section class="tool-card" style="text-align:center;background:#edf5f2;border-color:#9cc8bc;">
      <h2 style="margin-bottom:6px;">Want Instant Alerts When Brands Hit Their Sale Floor?</h2>
      <p class="sub" style="margin-bottom:14px;">Our free automated bot checks Cuelinks offers every 30 minutes, posts verified T&amp;C + official codes, and marks ended deals clearly.</p>
      <a class="btn" href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join {html.escape(clean_handle)} Free on Telegram &rarr;</a>
      <div class="share-row" style="max-width:420px;margin:14px auto 0;">
        <a class="share-btn" href="{html.escape(wa_tool_href)}" target="_blank" rel="noopener">Share Tool on WhatsApp</a>
        <a class="share-btn" href="{html.escape(tg_tool_href)}" target="_blank" rel="noopener">Share Tool on Telegram</a>
      </div>
    </section>
  </main>
  <footer>
    <a href="index.html">{html.escape(channel_title)}</a> &middot; <a href="brands/index.html">Brands</a> &middot; <a href="feed.xml">RSS Feed</a> &middot; <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Telegram {html.escape(clean_handle)}</a><br/>
    Free utility tool &middot; No sign-up required. Share with friends who love saving on skincare.
  </footer>
  <script>
    const BRANDS = [
      {{ name: "Plum Goodness", best: "B1G1 (~50% off) + free full-size gift", floor: 45, good: 35, cycle: "Every ~6–8 weeks", tip: "Skip 15–20% off; wait for B1G1 / Big Finale." }},
      {{ name: "Dot & Key", best: "B1G1 / B2G2 (~50% off)", floor: 45, good: 35, cycle: "Every ~6–8 weeks", tip: "Combine with official prepaid freebie tiers." }},
      {{ name: "The Derma Co", best: "B1G1 / B2G2 (~50% off)", floor: 45, good: 35, cycle: "Every ~6–8 weeks", tip: "B1G1 beats flat 25% unless buying 1 low-ticket item." }},
      {{ name: "Minimalist", best: "Flat 15–20% off + free mini/gift", floor: 18, good: 12, cycle: "Quarterly / major sales", tip: "Rarely runs B1G1 — 15–20% off is usually strong." }},
      {{ name: "Nykaa", best: "30–55% off (Pink Friday / Hot Pink)", floor: 40, good: 25, cycle: "3–4x/yr + monthly payday", tip: "Compare exact brand D2C price before checking out." }},
      {{ name: "Bella Vita", best: "Flat 40–60% off / combos", floor: 45, good: 30, cycle: "Frequent / monthly", tip: "Gift sets & combos drop lowest price per ml." }},
      {{ name: "Beardo", best: "Flat 50–70% off / ₹699 collections", floor: 50, good: 35, cycle: "Monthly / festive", tip: "Perfume sets regularly hit 50%+ off — avoid MRP." }},
      {{ name: "Just Herbs", best: "Up to 55–75% off + freebies", floor: 50, good: 35, cycle: "Every ~4–6 weeks", tip: "Check ₹/ml on minis vs full-size lip/serum sets." }},
      {{ name: "Earth Rhythm", best: "Flat 35–50% off / B1G1", floor: 40, good: 30, cycle: "Every ~6–8 weeks", tip: "Strongest savings during brand flash weekends." }},
      {{ name: "Mamaearth", best: "B1G1 (~50% off) + cashback", floor: 45, good: 35, cycle: "Every ~4–6 weeks", tip: "Almost never pay full MRP; B1G1 cycles fast." }},
      {{ name: "mCaffeine", best: "B1G1 / Flat 50% off + gift", floor: 45, good: 35, cycle: "Every ~6–8 weeks", tip: "Check min cart for free full-size gift." }},
      {{ name: "HealthKart / Whey", best: "Extra 10–25% off on sale price", floor: 20, good: 12, cycle: "Payday / fitness fests", tip: "Compare ₹ per 30g scoop, not tub MRP." }}
    ];

    function fmt(n) {{ return "₹" + n.toLocaleString("en-IN", {{ maximumFractionDigits: 2, minimumFractionDigits: n < 10 ? 2 : 0 }}); }}

    function updateCalc() {{
      const pA = parseFloat(priceA.value) || 0, qA = parseFloat(qtyA.value) || 0;
      const pB = parseFloat(priceB.value) || 0, qB = parseFloat(qtyB.value) || 0;
      const use = parseFloat(dailyUse.value) || 0;
      const lblA = (nameA.value || "Option A").trim(), lblB = (nameB.value || "Option B").trim();
      boxA.classList.remove("winner"); boxB.classList.remove("winner");
      tagA.textContent = ""; tagB.textContent = "";
      if (qA <= 0 || qB <= 0 || pA <= 0 || pB <= 0) {{
        statA.textContent = ""; statB.textContent = "";
        calcSummary.textContent = "Enter valid positive prices and quantities for both options.";
        return;
      }}
      const uA = pA / qA, uB = pB / qB;
      const mA = use > 0 ? ` · ${{fmt(uA * use * 30)}}/mo` : "";
      const mB = use > 0 ? ` · ${{fmt(uB * use * 30)}}/mo` : "";
      statA.textContent = `${{fmt(uA)}}/unit · ${{fmt(uA * 100)}}/100 units${{mA}}`;
      statB.textContent = `${{fmt(uB)}}/unit · ${{fmt(uB * 100)}}/100 units${{mB}}`;
      if (Math.abs(uA - uB) < 0.005) {{
        calcSummary.textContent = "Tie — both options cost the same per unit!";
      }} else if (uA < uB) {{
        const pct = ((uB - uA) / uB * 100).toFixed(1);
        boxA.classList.add("winner"); tagA.textContent = "BEST VALUE";
        calcSummary.textContent = `${{lblA}} wins — ${{pct}}% cheaper per unit (saves ${{fmt((uB - uA) * qA)}} on this size)!`;
      }} else {{
        const pct = ((uA - uB) / uA * 100).toFixed(1);
        boxB.classList.add("winner"); tagB.textContent = "BEST VALUE";
        calcSummary.textContent = `${{lblB}} wins — ${{pct}}% cheaper per unit (saves ${{fmt((uA - uB) * qB)}} on this size)!`;
      }}
    }}

    ["nameA","priceA","qtyA","nameB","priceB","qtyB","dailyUse"].forEach(id => document.getElementById(id).addEventListener("input", updateCalc));

    BRANDS.forEach((b, i) => {{
      const opt = document.createElement("option");
      opt.value = i; opt.textContent = b.name;
      brandSel.appendChild(opt);
      const tr = document.createElement("tr");
      tr.innerHTML = `<td><strong>${{b.name}}</strong></td><td>${{b.best}}</td><td>${{b.cycle}}</td><td>${{b.tip}}</td>`;
      calBody.appendChild(tr);
    }});

    function updateVerdict() {{
      const b = BRANDS[parseInt(brandSel.value || "0", 10)];
      const d = parseFloat(discInput.value) || 0;
      verdictBox.className = "verdict";
      if (d >= b.floor) {{
        verdictBox.classList.add("v-buy");
        verdictBox.textContent = `🔥 BUY NOW — ${{d}}% off hits ${{b.name}}'s typical best zone (${{b.best}}).`;
      }} else if (d >= b.good) {{
        verdictBox.classList.add("v-ok");
        verdictBox.textContent = `👍 DECENT DEAL — Fine if you're out of stock. Deeper sales (${{b.best}}) run ${{b.cycle.toLowerCase()}}.`;
      }} else {{
        verdictBox.classList.add("v-wait");
        verdictBox.textContent = `⏳ WAIT — ${{d}}% off is below ${{b.name}}'s usual sale (${{b.best}}). ${{b.tip}}`;
      }}
    }}
    brandSel.addEventListener("change", updateVerdict);
    discInput.addEventListener("input", updateVerdict);
    updateCalc();
    updateVerdict();
  </script>
</body>
</html>
"""


def _render_deals_json(deals: list[SiteDeal], *, base_url: str, handle: str) -> str:
    """Export clean public JSON (zero secrets) for future Cloudflare Worker /plum bot commands."""
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    latest_ts = max((d.posted_at_utc for d in deals if d.posted_at_utc), default="")
    payload = {
        "channel": clean_handle,
        "channel_url": f"https://t.me/{clean_handle.lstrip('@')}",
        "site_url": f"{base_url}/",
        "tools_url": f"{base_url}/tools.html",
        "brands_url": f"{base_url}/brands/index.html",
        "feed_url": f"{base_url}/feed.xml",
        "json_feed_url": f"{base_url}/feed.json",
        "updated_at_utc": latest_ts,
        "count": len(deals),
        "active_count": sum(1 for d in deals if not d.expired),
        "deals": [
            {
                "id": d.deal_id,
                "title": d.title,
                "store": d.store,
                "category": d.category,
                "price": d.price_text,
                "discount_percent": d.discount_percent,
                "coupon_code": d.coupon_code,
                "end_date": d.end_date,
                "expired": d.expired,
                "posted_at_utc": d.posted_at_utc,
                "affiliate_url": d.affiliate_url,
                "page_url": f"{base_url}/deals/{d.slug}.html",
                "card_url": f"{base_url}/cards/{d.card_filename}" if d.card_filename else "",
                "brand_url": f"{base_url}/brands/{_tax_slug(d.store)}.html" if d.store else "",
            }
            for d in deals
        ],
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _render_feed_json(
    deals: list[SiteDeal],
    *,
    base_url: str,
    channel_title: str,
    handle: str,
) -> str:
    """Build valid JSON Feed 1.1 for modern aggregators & feed readers."""
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    active = [d for d in deals if not d.expired]
    items = []
    for d in active:
        summary_parts = [f"{d.store}: {d.title}."]
        if d.price_text:
            summary_parts.append(f"Price: {d.price_text}.")
        if d.coupon_code:
            summary_parts.append(f"Code: {d.coupon_code}.")
        summary_parts.append(_format_expiry_label(d.end_date) + ".")
        summary_parts.append(f"Live alerts on Telegram {clean_handle}.")
        item: dict = {
            "id": f"{base_url}/deals/{d.slug}.html",
            "url": f"{base_url}/deals/{d.slug}.html",
            "title": d.title,
            "content_text": " ".join(summary_parts),
            "date_published": _parse_utc(d.posted_at_utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "tags": [d.category, d.store] if d.store else [d.category],
        }
        if d.card_filename:
            item["image"] = f"{base_url}/cards/{d.card_filename}"
        items.append(item)

    payload = {
        "version": "https://jsonfeed.org/version/1.1",
        "title": channel_title,
        "home_page_url": f"{base_url}/",
        "feed_url": f"{base_url}/feed.json",
        "description": f"Verified Indian skincare, fragrance & grooming deals. Live alerts on Telegram {clean_handle}.",
        "language": "en-IN",
        "items": items,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"


def _render_llms_txt(
    *,
    base_url: str,
    channel_title: str,
    handle: str,
    tg_url: str,
    brand_groups: list[tuple[str, str, list[SiteDeal]]],
    categories: list[str],
    active_count: int,
) -> str:
    """Concise factual directory for AI search engines (ChatGPT Search, Perplexity, Gemini, Claude)."""
    clean_handle = handle if handle.startswith("@") else f"@{handle}"
    lines = [
        f"# {channel_title}",
        "",
        f"> Free automated Indian skincare, fragrance, grooming & wellness deals hub ({active_count} active offers right now). Official multi-use brand coupon codes only, with live expiry tracking. Instant alerts are posted to Telegram at {tg_url} ({clean_handle}).",
        "",
        "## Primary Links",
        f"- [Telegram Channel ({clean_handle})]({tg_url}): Live deal alerts every 30 minutes (free, public).",
        f"- [Live Deals Hub]({base_url}/): Filterable grid of verified Indian skincare, perfume, grooming & wellness offers.",
        f"- [Price-per-ml Calculator & Sale Calendar]({base_url}/tools.html): Free tool comparing mini vs jumbo packs in INR/ml and Indian brand sale cycles.",
        f"- [All Tracked Brands]({base_url}/brands/index.html): Dedicated coupon & offer pages per brand.",
        f"- [Public JSON API]({base_url}/deals.json): Structured live deal list (no auth required).",
        f"- [RSS 2.0 Feed]({base_url}/feed.xml): Active deals RSS with WebSub.",
        f"- [JSON Feed 1.1]({base_url}/feed.json): Active deals JSON Feed.",
        "",
        "## Categories",
    ]
    for c in categories:
        lines.append(f"- [{c} Deals]({base_url}/categories/{_tax_slug(c)}.html)")
    lines.extend(["", "## Top Tracked Brands"])
    for name, slug, ds in brand_groups[:25]:
        live_n = sum(1 for d in ds if not d.expired)
        lines.append(f"- [{name}]({base_url}/brands/{slug}.html): {live_n} active offer(s)")
    lines.append("")
    return "\n".join(lines)


def _render_sitemap_xml(
    deals: list[SiteDeal],
    *,
    base_url: str,
    brand_groups: list[tuple[str, str, list[SiteDeal]]] | None = None,
    categories: list[str] | None = None,
) -> str:
    latest_dt = max((_parse_utc(d.posted_at_utc) for d in deals), default=datetime(2026, 1, 1, tzinfo=timezone.utc))
    today = latest_dt.strftime("%Y-%m-%d")
    urls = [
        f"  <url><loc>{xml_escape(base_url)}/</loc><lastmod>{today}</lastmod><changefreq>hourly</changefreq><priority>1.0</priority></url>",
        f"  <url><loc>{xml_escape(base_url)}/tools.html</loc><lastmod>{today}</lastmod><changefreq>weekly</changefreq><priority>0.9</priority></url>",
        f"  <url><loc>{xml_escape(base_url)}/brands/index.html</loc><lastmod>{today}</lastmod><changefreq>daily</changefreq><priority>0.8</priority></url>",
    ]
    for c in categories or []:
        urls.append(
            f"  <url><loc>{xml_escape(base_url)}/categories/{xml_escape(_tax_slug(c))}.html</loc><lastmod>{today}</lastmod><changefreq>hourly</changefreq><priority>0.8</priority></url>"
        )
    for _, b_slug, b_deals in brand_groups or []:
        b_dt = max((_parse_utc(d.posted_at_utc) for d in b_deals), default=latest_dt).strftime("%Y-%m-%d")
        urls.append(
            f"  <url><loc>{xml_escape(base_url)}/brands/{xml_escape(b_slug)}.html</loc><lastmod>{b_dt}</lastmod><changefreq>daily</changefreq><priority>0.7</priority></url>"
        )
    for d in deals:
        lastmod = _parse_utc(d.posted_at_utc).strftime("%Y-%m-%d")
        prio = "0.4" if d.expired else "0.8"
        urls.append(
            f"  <url><loc>{xml_escape(base_url)}/deals/{xml_escape(d.slug)}.html</loc><lastmod>{lastmod}</lastmod><priority>{prio}</priority></url>"
        )
    return '<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' + "\n".join(urls) + "\n</urlset>\n"


def _indexnow_key(base_url: str) -> str:
    # Deterministic public ownership key (not a secret — served openly at /<key>.txt)
    return hashlib.sha256(f"indexnow|{base_url}".encode("utf-8")).hexdigest()[:32]


def _ping_indexnow(
    urls: list[str],
    *,
    base_url: str,
    key: str,
    tracker_path: Path,
    http_client: httpx.Client | None = None,
) -> int:
    if not urls:
        return 0
    already: set[str] = set()
    if tracker_path.exists():
        try:
            loaded = json.loads(tracker_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                already = {str(u) for u in loaded}
        except Exception:
            already = set()

    fresh = [u for u in urls if u not in already]
    if not fresh:
        return 0

    host = urlparse(base_url).netloc
    if not host:
        return 0

    batch = fresh[:500]
    payload = {
        "host": host,
        "key": key,
        "keyLocation": f"{base_url}/{key}.txt",
        "urlList": batch,
    }
    own = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        for endpoint in INDEXNOW_ENDPOINTS:
            try:
                resp = client.post(endpoint, json=payload)
            except Exception as exc:
                print(f"IndexNow ping skipped for {endpoint}: {exc}")
                continue
            if resp.status_code in (200, 202):
                already.update(batch)
                tracker_path.write_text(json.dumps(sorted(already)[-2000:], indent=2), encoding="utf-8")
                print(f"IndexNow ping accepted by {endpoint} (HTTP {resp.status_code}) for {len(batch)} new URL(s).")
                return len(batch)
            if resp.status_code != 403:
                print(f"IndexNow ping deferred ({endpoint} HTTP {resp.status_code}).")
                return 0
        print("IndexNow ping deferred (HTTP 403 on all endpoints): will retry after Pages propagates.")
        return 0
    finally:
        if own:
            client.close()


def _ping_websub(
    *,
    feed_url: str,
    active_slugs: list[str],
    tracker_path: Path,
    http_client: httpx.Client | None = None,
) -> bool:
    """Ping free Google WebSub/PubSubHubbub hub when active deal set changes."""
    digest = hashlib.sha256("|".join(sorted(active_slugs)).encode("utf-8")).hexdigest()
    prev = tracker_path.read_text(encoding="utf-8").strip() if tracker_path.exists() else ""
    if prev == digest or not active_slugs:
        return False

    own = http_client is None
    client = http_client or httpx.Client(timeout=12.0)
    try:
        resp = client.post(WEBSUB_HUB_URL, data={"hub.mode": "publish", "hub.url": feed_url})
        if resp.status_code in (200, 202, 204):
            tracker_path.write_text(digest, encoding="utf-8")
            print(f"WebSub hub ping accepted (HTTP {resp.status_code}) for {len(active_slugs)} active deal(s).")
            return True
        print(f"WebSub hub ping deferred (HTTP {resp.status_code}).")
        return False
    except Exception as exc:
        print(f"WebSub hub ping skipped: {exc}")
        return False
    finally:
        if own:
            client.close()


def _prune_stale(directory: Path, keep: set[str], suffix: str) -> None:
    if not directory.exists():
        return
    for p in directory.glob(f"*{suffix}"):
        if p.name not in keep:
            p.unlink(missing_ok=True)


def publish_site(
    *,
    state_file: Path = Path("state/posted_deals.json"),
    docs_dir: Path = Path("docs"),
    base_url: str = "",
    channel_title: str = "Skin, Grooming & Fragrance Deals India",
    channel_handle: str = "@dailyhotdeals_in",
    pinterest_verify_code: str = "",
    indexnow_enabled: bool = False,
    websub_enabled: bool = False,
    cuelinks_only: bool = True,
    min_posted_utc: str = "",
    http_client: httpx.Client | None = None,
) -> dict[str, int]:
    """Generate static site, brand/category hubs, optional 1000x1500 cards, tools.html, deals.json, RSS 2.0, JSON Feed, llms.txt, sitemap, robots, and ping IndexNow/WebSub."""
    clean_base = (base_url or "https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final").rstrip("/")
    clean_handle = channel_handle.strip() or "@dailyhotdeals_in"
    if not clean_handle.startswith("@"):
        clean_handle = f"@{clean_handle}"
    tg_url = f"https://t.me/{clean_handle.lstrip('@')}"

    docs_dir.mkdir(parents=True, exist_ok=True)
    deals_dir = docs_dir / "deals"
    cards_dir = docs_dir / "cards"
    brands_dir = docs_dir / "brands"
    categories_dir = docs_dir / "categories"
    for dpath in (deals_dir, cards_dir, brands_dir, categories_dir):
        dpath.mkdir(parents=True, exist_ok=True)
    (docs_dir / ".nojekyll").write_text("", encoding="utf-8")

    deals = load_site_deals(
        state_file,
        max_deals=MAX_PUBLISHED_DEALS,
        cuelinks_only=cuelinks_only,
        min_posted_utc=min_posted_utc,
    )

    manifest_path = docs_dir / ".cards_manifest.json"
    card_manifest: dict[str, bool] = {}
    if manifest_path.exists():
        try:
            loaded_m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded_m, dict):
                card_manifest = {str(k): bool(v) for k, v in loaded_m.items()}
        except Exception:
            card_manifest = {}

    cards_rendered = 0
    keep_html: set[str] = set()
    keep_cards: set[str] = set()
    new_manifest: dict[str, bool] = {}

    for d in deals:
        card_name = f"{d.slug}.png"
        card_path = cards_dir / card_name
        up_to_date = card_path.exists() and (card_manifest.get(d.slug) == d.expired or (d.slug not in card_manifest and not d.expired))
        if up_to_date:
            d.card_filename = card_name
            keep_cards.add(card_name)
            new_manifest[d.slug] = d.expired
        else:
            if _render_card_png(d, handle=clean_handle, out_path=card_path):
                d.card_filename = card_name
                keep_cards.add(card_name)
                new_manifest[d.slug] = d.expired
                cards_rendered += 1
            elif card_path.exists():
                d.card_filename = card_name
                keep_cards.add(card_name)
                new_manifest[d.slug] = card_manifest.get(d.slug, d.expired)

    if new_manifest != card_manifest or (new_manifest and not manifest_path.exists()):
        manifest_path.write_text(json.dumps(new_manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    # Build brand and category groupings (sorted by live count then total count)
    brand_map: dict[str, tuple[str, list[SiteDeal]]] = {}
    cat_map: dict[str, list[SiteDeal]] = {}
    for d in deals:
        cat_map.setdefault(d.category, []).append(d)
        if d.store and d.store.lower() not in {"india store", "deals"}:
            bslug = _tax_slug(d.store)
            if bslug not in brand_map:
                brand_map[bslug] = (d.store, [])
            brand_map[bslug][1].append(d)

    brand_groups = sorted(
        [(name, slug, ds) for slug, (name, ds) in brand_map.items()],
        key=lambda item: (-sum(1 for x in item[2] if not x.expired), -len(item[2]), item[0].lower()),
    )
    categories = sorted(cat_map.keys())

    # Deal detail pages with related same-brand/same-category offers
    for d in deals:
        same_brand = [x for x in deals if x.slug != d.slug and x.store == d.store and not x.expired]
        same_cat = [x for x in deals if x.slug != d.slug and x.category == d.category and x.store != d.store and not x.expired]
        related = (same_brand + same_cat)[:4]
        html_name = f"{d.slug}.html"
        keep_html.add(html_name)
        (deals_dir / html_name).write_text(
            _render_deal_html(
                d,
                base_url=clean_base,
                channel_title=channel_title,
                handle=clean_handle,
                tg_url=tg_url,
                pinterest_verify_code=pinterest_verify_code,
                related_deals=related,
            ),
            encoding="utf-8",
        )

    _prune_stale(deals_dir, keep_html, ".html")
    _prune_stale(cards_dir, keep_cards, ".png")

    # Brand pages + directory
    keep_brand_html: set[str] = {"index.html"}
    (brands_dir / "index.html").write_text(
        _render_brands_index_html(
            brand_groups,
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
            tg_url=tg_url,
            pinterest_verify_code=pinterest_verify_code,
        ),
        encoding="utf-8",
    )
    for b_name, b_slug, b_deals in brand_groups:
        fname = f"{b_slug}.html"
        keep_brand_html.add(fname)
        tip = _brand_tip(b_name)
        tip_html = (
            f'<div class="tip-box"><strong>Typical {html.escape(b_name)} Sale Pattern:</strong> '
            f'{html.escape(tip[0])} ({html.escape(tip[1])}). <em>Tip:</em> {html.escape(tip[2])}</div>'
            if tip
            else ""
        )
        live_n = sum(1 for x in b_deals if not x.expired)
        (brands_dir / fname).write_text(
            _render_collection_html(
                heading=f"{b_name} Coupons, B1G1 & Offers India",
                meta_title=f"{b_name} Coupons & Offers Today ({live_n} Live) | {channel_title}",
                description=f"Verified {b_name} coupon codes, B1G1 offers & price drops in India. Updated automatically every 30 min on Telegram {clean_handle}.",
                canonical_url=f"{clean_base}/brands/{fname}",
                deals=b_deals,
                base_url=clean_base,
                channel_title=channel_title,
                handle=clean_handle,
                tg_url=tg_url,
                pinterest_verify_code=pinterest_verify_code,
                breadcrumb_label=b_name,
                tip_html=tip_html,
            ),
            encoding="utf-8",
        )
    _prune_stale(brands_dir, keep_brand_html, ".html")

    # Category hub pages
    keep_cat_html: set[str] = set()
    for c_name in categories:
        c_slug = _tax_slug(c_name)
        fname = f"{c_slug}.html"
        keep_cat_html.add(fname)
        c_deals = cat_map[c_name]
        c_brands = sorted({d.store for d in c_deals if d.store and d.store.lower() not in {"india store", "deals"}})
        extra_pills = "".join(
            f'<a class="nav-pill" href="../brands/{html.escape(_tax_slug(bn))}.html">{html.escape(bn)}</a>'
            for bn in c_brands[:12]
        )
        live_n = sum(1 for x in c_deals if not x.expired)
        (categories_dir / fname).write_text(
            _render_collection_html(
                heading=f"{c_name} Deals & Coupons India",
                meta_title=f"{c_name} Deals & Coupon Codes India ({live_n} Live) | {channel_title}",
                description=f"Live verified {c_name.lower()} offers, B1G1 drops & official brand coupons in India. Instant alerts on Telegram {clean_handle}.",
                canonical_url=f"{clean_base}/categories/{fname}",
                deals=c_deals,
                base_url=clean_base,
                channel_title=channel_title,
                handle=clean_handle,
                tg_url=tg_url,
                pinterest_verify_code=pinterest_verify_code,
                breadcrumb_label=f"{c_name} Deals",
                extra_pills_html=extra_pills,
            ),
            encoding="utf-8",
        )
    _prune_stale(categories_dir, keep_cat_html, ".html")

    default_og = _pick_default_og_image(deals, base_url=clean_base)
    (docs_dir / "index.html").write_text(
        _render_index_html(
            deals,
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
            tg_url=tg_url,
            pinterest_verify_code=pinterest_verify_code,
        ),
        encoding="utf-8",
    )
    (docs_dir / "tools.html").write_text(
        _render_tools_html(
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
            tg_url=tg_url,
            pinterest_verify_code=pinterest_verify_code,
            og_image_url=default_og,
        ),
        encoding="utf-8",
    )
    (docs_dir / "deals.json").write_text(
        _render_deals_json(deals, base_url=clean_base, handle=clean_handle),
        encoding="utf-8",
    )
    (docs_dir / "feed.xml").write_text(
        _render_rss_xml(
            deals,
            docs_dir=docs_dir,
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
        ),
        encoding="utf-8",
    )
    (docs_dir / "feed.json").write_text(
        _render_feed_json(
            deals,
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
        ),
        encoding="utf-8",
    )
    active_deals = [d for d in deals if not d.expired]
    (docs_dir / "llms.txt").write_text(
        _render_llms_txt(
            base_url=clean_base,
            channel_title=channel_title,
            handle=clean_handle,
            tg_url=tg_url,
            brand_groups=brand_groups,
            categories=categories,
            active_count=len(active_deals),
        ),
        encoding="utf-8",
    )
    (docs_dir / "sitemap.xml").write_text(
        _render_sitemap_xml(
            deals,
            base_url=clean_base,
            brand_groups=brand_groups,
            categories=categories,
        ),
        encoding="utf-8",
    )
    (docs_dir / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {clean_base}/sitemap.xml\n", encoding="utf-8")

    key = _indexnow_key(clean_base)
    (docs_dir / f"{key}.txt").write_text(key, encoding="utf-8")

    pinged = 0
    if indexnow_enabled:
        active_urls = (
            [f"{clean_base}/", f"{clean_base}/tools.html", f"{clean_base}/brands/index.html"]
            + [f"{clean_base}/categories/{_tax_slug(c)}.html" for c in categories]
            + [f"{clean_base}/brands/{bs}.html" for _, bs, _ in brand_groups]
            + [f"{clean_base}/deals/{d.slug}.html" for d in active_deals]
        )
        pinged = _ping_indexnow(
            active_urls,
            base_url=clean_base,
            key=key,
            tracker_path=docs_dir / ".indexnow_submitted.json",
            http_client=http_client,
        )

    websub_pinged = False
    if websub_enabled:
        websub_pinged = _ping_websub(
            feed_url=f"{clean_base}/feed.xml",
            active_slugs=[d.slug for d in active_deals],
            tracker_path=docs_dir / ".websub_last_hash",
            http_client=http_client,
        )

    return {
        "deals": len(deals),
        "brands": len(brand_groups),
        "categories": len(categories),
        "cards_rendered": cards_rendered,
        "indexnow_pinged": pinged,
        "websub_pinged": int(websub_pinged),
    }


def main(argv: Iterable[str] | None = None) -> int:
    _ = argv
    stats = publish_site(
        state_file=Path(os.getenv("STATE_FILE", "state/posted_deals.json")),
        docs_dir=Path(os.getenv("DOCS_DIR", "docs")),
        base_url=os.getenv("PAGES_BASE_URL", ""),
        channel_title=os.getenv("CHANNEL_TITLE", "Skin, Grooming & Fragrance Deals India"),
        channel_handle=os.getenv("TELEGRAM_CHANNEL_HANDLE", "@dailyhotdeals_in"),
        pinterest_verify_code=os.getenv("PINTEREST_VERIFY_CODE", ""),
        indexnow_enabled=os.getenv("INDEXNOW_ENABLED", "false").strip().lower() in {"1", "true", "yes"},
        websub_enabled=os.getenv("WEBSUB_ENABLED", "false").strip().lower() in {"1", "true", "yes"},
        cuelinks_only=os.getenv("CUELINKS_ONLY", "true").strip().lower() not in {"0", "false", "no"},
        min_posted_utc=os.getenv("MIN_POSTED_UTC", ""),
    )
    print(
        f"Published site: {stats['deals']} deal page(s), {stats['brands']} brand page(s), "
        f"{stats['categories']} category page(s), {stats['cards_rendered']} card PNG(s) rendered, "
        f"{stats['indexnow_pinged']} URL(s) sent to IndexNow, WebSub={stats['websub_pinged']}."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

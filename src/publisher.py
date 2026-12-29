from __future__ import annotations

import html
import io
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Iterable
from xml.sax.saxutils import escape as xml_escape

import httpx
from PIL import Image, ImageDraw, ImageFont, ImageOps

from src.feeds import Deal, USER_AGENT

logger = logging.getLogger(__name__)

CARD_WIDTH = 1000
CARD_HEIGHT = 1500
_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9_-]+")
_BADGE_B1G1_RE = re.compile(r"\b(b1g1|buy\s*1\s*get\s*1|b2g2|buy\s*2\s*get\s*2|buy\s*1\s*get\s*2)\b", re.IGNORECASE)


@dataclass
class PublishedDeal:
    deal_id: str
    title: str
    store: str
    affiliate_url: str
    published_at_utc: str
    category: str = "Skincare"
    price_text: str = ""
    discount_percent: int | None = None
    coupon_code: str = ""
    summary: str = ""
    terms: str = ""
    card_filename: str = ""
    source_image_url: str = ""


# Curated editorial palettes per category:
# (bg_top, bg_bottom, accent, accent_text, pill_bg, pill_text, ink, muted, card_bg)
_PALETTES: dict[str, tuple[str, str, str, str, str, str, str, str, str]] = {
    "Skincare": ("#FAF3EC", "#F0DFD1", "#B54A2E", "#FFFFFF", "#2B211E", "#FAF3EC", "#231A17", "#6E5A52", "#FFFFFF"),
    "Beauty": ("#FBF1F4", "#F0D8E2", "#8E2E58", "#FFFFFF", "#2B1822", "#FBF1F4", "#24151D", "#6F5460", "#FFFFFF"),
    "Fragrance": ("#1C1B22", "#2D2938", "#D9A959", "#1C1B22", "#F4EFE6", "#1C1B22", "#FAF7F2", "#C8C1B4", "#2A2833"),
    "Grooming": ("#EEF4F1", "#DAE8E1", "#1B5E4B", "#FFFFFF", "#152620", "#EEF4F1", "#13221D", "#4F665D", "#FFFFFF"),
    "Wellness": ("#F4F6EE", "#E3E9D5", "#4D6B2A", "#FFFFFF", "#222B16", "#F4F6EE", "#1F2616", "#5D6650", "#FFFFFF"),
    "Deals": ("#F4F4F6", "#E5E7EE", "#2A4365", "#FFFFFF", "#1A202C", "#F4F4F6", "#1A202C", "#5A6577", "#FFFFFF"),
}

_FONT_CANDIDATES_BOLD = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "C:/Windows/Fonts/segoeuib.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/calibrib.ttf",
)

_FONT_CANDIDATES_REG = (
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
    "C:/Windows/Fonts/segoeui.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "C:/Windows/Fonts/calibri.ttf",
)


def _hex_rgb(code: str) -> tuple[int, int, int]:
    c = code.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))


def _load_font(size: int, *, bold: bool = False) -> ImageFont.ImageFont:
    candidates = _FONT_CANDIDATES_BOLD if bold else _FONT_CANDIDATES_REG
    for path in candidates:
        try:
            if Path(path).exists():
                return ImageFont.truetype(path, size=size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)  # type: ignore[call-arg]
    except TypeError:
        return ImageFont.load_default()


def detect_deal_category(title: str, summary: str = "", store: str = "") -> str:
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


def safe_deal_slug(deal_id: str) -> str:
    cleaned = _SAFE_SLUG_RE.sub("-", (deal_id or "").strip()).strip("-")
    return (cleaned or "deal")[:64]


def _pick_badge_text(title: str, discount_percent: int | None, coupon_code: str) -> str:
    m = _BADGE_B1G1_RE.search(title)
    if m:
        raw = m.group(1).lower().replace(" ", "")
        if "2get2" in raw or raw == "b2g2":
            return "BUY 2 GET 2"
        if "1get2" in raw:
            return "BUY 1 GET 2"
        return "BUY 1 GET 1 FREE"
    if discount_percent and discount_percent > 0:
        return f"FLAT {discount_percent}% OFF"
    if coupon_code:
        return "COUPON OFFER"
    return "LIMITED DEAL"


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int, max_lines: int) -> list[str]:
    words = (text or "").split()
    if not words:
        return []
    lines: list[str] = []
    current = words[0]
    for word in words[1:]:
        trial = f"{current} {word}"
        box = draw.textbbox((0, 0), trial, font=font)
        if (box[2] - box[0]) <= max_width:
            current = trial
        else:
            lines.append(current)
            current = word
            if len(lines) == max_lines - 1:
                break
    remaining_idx = sum(len(line.split()) for line in lines)
    rest = " ".join(words[remaining_idx:])
    if rest:
        clipped = rest
        while clipped:
            box = draw.textbbox((0, 0), clipped, font=font)
            if (box[2] - box[0]) <= max_width:
                break
            if " " in clipped:
                clipped = clipped.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
            else:
                clipped = clipped[:-2] + "…"
        lines.append(clipped or rest[:20])
    return lines[:max_lines]


def _fetch_product_image(image_url: str, http_client: httpx.Client | None = None) -> Image.Image | None:
    if not image_url or not image_url.lower().startswith(("http://", "https://")):
        return None
    own = http_client is None
    client = http_client or httpx.Client(timeout=8.0, follow_redirects=True)
    try:
        resp = client.get(image_url, headers={"User-Agent": USER_AGENT}, timeout=8.0)
        if resp.status_code != 200:
            return None
        ctype = resp.headers.get("content-type", "").lower()
        if "image/" not in ctype or "svg" in ctype:
            return None
        if len(resp.content) > 5 * 1024 * 1024:
            return None
        img = Image.open(io.BytesIO(resp.content))
        if img.width < 90 or img.height < 90:
            return None
        return img.convert("RGBA")
    except Exception as exc:
        logger.debug("Card product photo skipped (%s): %s", image_url, exc)
        return None
    finally:
        if own:
            client.close()


def _make_vertical_gradient(width: int, height: int, top_hex: str, bottom_hex: str) -> Image.Image:
    top = _hex_rgb(top_hex)
    bot = _hex_rgb(bottom_hex)
    strip = Image.new("RGB", (1, height))
    px = strip.load()
    assert px is not None
    denom = max(1, height - 1)
    for y in range(height):
        t = y / denom
        px[0, y] = (
            round(top[0] + (bot[0] - top[0]) * t),
            round(top[1] + (bot[1] - top[1]) * t),
            round(top[2] + (bot[2] - top[2]) * t),
        )
    return strip.resize((width, height), Image.Resampling.NEAREST)


def generate_deal_card_png(
    deal: Deal | PublishedDeal,
    *,
    channel_handle: str = "",
    output_path: Path | None = None,
    product_image: Image.Image | None = None,
    source_image_url: str = "",
    http_client: httpx.Client | None = None,
) -> bytes:
    """Render a crisp 1000x1500 vertical PNG deal card (Pinterest 2:3 + Telegram forward loop)."""
    if isinstance(deal, Deal):
        title = deal.title
        store = deal.store or "India Offer"
        price_text = deal.price_text
        discount_percent = deal.discount_percent
        coupon_code = deal.coupon_code.strip()
        summary = deal.summary.strip()
        category = detect_deal_category(title, summary, store)
        img_url = source_image_url or deal.image_url
    else:
        title = deal.title
        store = deal.store or "India Offer"
        price_text = deal.price_text
        discount_percent = deal.discount_percent
        coupon_code = deal.coupon_code.strip()
        summary = deal.summary.strip()
        category = deal.category or detect_deal_category(title, summary, store)
        img_url = source_image_url or deal.source_image_url

    bg_top, bg_bot, accent, accent_txt, pill_bg, pill_txt, ink, muted, card_bg = _PALETTES.get(
        category, _PALETTES["Deals"]
    )
    canvas = _make_vertical_gradient(CARD_WIDTH, CARD_HEIGHT, bg_top, bg_bot)
    draw = ImageDraw.Draw(canvas, "RGBA")

    # Subtle editorial geometric accent in background corners
    accent_rgb = _hex_rgb(accent)
    draw.ellipse((-180, -140, 340, 340), fill=(*accent_rgb, 26))
    draw.ellipse((740, 1120, 1220, 1600), fill=(*accent_rgb, 22))

    # Main inset card panel
    draw.rounded_rectangle((46, 56, CARD_WIDTH - 46, CARD_HEIGHT - 134), radius=42, fill=_hex_rgb(card_bg))
    draw.rounded_rectangle(
        (46, 56, CARD_WIDTH - 46, CARD_HEIGHT - 134),
        radius=42,
        outline=(*accent_rgb, 55),
        width=3,
    )

    f_pill = _load_font(30, bold=True)
    f_cat = _load_font(26, bold=True)
    f_badge = _load_font(62, bold=True)
    f_title = _load_font(48, bold=True)
    f_price = _load_font(44, bold=True)
    f_code = _load_font(36, bold=True)
    f_sub = _load_font(28, bold=False)
    f_wm = _load_font(30, bold=True)

    # Top row: Brand pill + Category tag
    store_label = store.upper()[:24]
    sbox = draw.textbbox((0, 0), store_label, font=f_pill)
    sw = sbox[2] - sbox[0]
    draw.rounded_rectangle((96, 108, 96 + sw + 56, 174), radius=33, fill=_hex_rgb(pill_bg))
    draw.text((124, 122), store_label, font=f_pill, fill=_hex_rgb(pill_txt))

    cat_label = category.upper()
    cbox = draw.textbbox((0, 0), cat_label, font=f_cat)
    cw = cbox[2] - cbox[0]
    draw.text((CARD_WIDTH - 96 - cw, 126), cat_label, font=f_cat, fill=_hex_rgb(accent))

    # Huge high-contrast offer badge
    badge_text = _pick_badge_text(title, discount_percent, coupon_code)
    badge_font = f_badge
    while badge_font.size > 38:
        bbox = draw.textbbox((0, 0), badge_text, font=badge_font)
        if (bbox[2] - bbox[0]) <= CARD_WIDTH - 240:
            break
        badge_font = _load_font(badge_font.size - 4, bold=True)
    bbox = draw.textbbox((0, 0), badge_text, font=badge_font)
    bw, bh = bbox[2] - bbox[0], bbox[3] - bbox[1]
    bx1, by1, bx2, by2 = 96, 214, CARD_WIDTH - 96, 354
    draw.rounded_rectangle((bx1, by1, bx2, by2), radius=28, fill=_hex_rgb(accent))
    draw.text(((CARD_WIDTH - bw) // 2, by1 + (by2 - by1 - bh) // 2 - 4), badge_text, font=badge_font, fill=_hex_rgb(accent_txt))

    if isinstance(deal, Deal):
        terms_text = deal.terms.strip()
    else:
        terms_text = deal.terms.strip()

    y = 398
    # Optional embedded product/store image inside clean frame
    photo = product_image if product_image is not None else _fetch_product_image(img_url, http_client=http_client)
    if photo is not None:
        frame_x1, frame_y1, frame_x2, frame_y2 = 110, y, CARD_WIDTH - 110, y + 400
        fw, fh = frame_x2 - frame_x1, frame_y2 - frame_y1
        draw.rounded_rectangle(
            (frame_x1, frame_y1, frame_x2, frame_y2),
            radius=28,
            fill=(255, 255, 255),
            outline=(*accent_rgb, 45),
            width=2,
        )
        contained = ImageOps.contain(photo, (fw - 44, fh - 44), Image.Resampling.LANCZOS)
        px = frame_x1 + (fw - contained.width) // 2
        py = frame_y1 + (fh - contained.height) // 2
        canvas.paste(contained, (px, py), contained)
        y = frame_y2 + 46
        title_font = f_title
        line_step = 64
        max_lines = 3
    else:
        # Larger, vertically centered editorial layout when there is no product photo
        title_font = _load_font(60, bold=True)
        line_step = 78
        max_lines = 4
        est_lines = _wrap_text(draw, title, title_font, CARD_WIDTH - 176, max_lines=max_lines)
        block_h = len(est_lines) * line_step
        if price_text:
            block_h += 86
        if coupon_code:
            block_h += 126
        if summary:
            sub_est = _wrap_text(draw, summary, _load_font(32, bold=False), CARD_WIDTH - 180, max_lines=2)
            block_h += len(sub_est) * 44 + 28
        if terms_text:
            block_h += 54
        available_top = 386
        available_bottom = CARD_HEIGHT - 294
        y = max(available_top, available_top + (available_bottom - available_top - block_h) // 2)
        f_sub = _load_font(32, bold=False)

    # Deal title (balanced)
    title_lines = _wrap_text(draw, title, title_font, CARD_WIDTH - (176 if photo is None else 192), max_lines=max_lines)
    for line in title_lines:
        tbox = draw.textbbox((0, 0), line, font=title_font)
        tw = tbox[2] - tbox[0]
        draw.text(((CARD_WIDTH - tw) // 2, y), line, font=title_font, fill=_hex_rgb(ink))
        y += line_step

    y += 22 if photo is None else 18
    # Subtle short accent rule when pure typographic card
    if photo is None:
        draw.rounded_rectangle((CARD_WIDTH // 2 - 54, y - 6, CARD_WIDTH // 2 + 54, y + 2), radius=4, fill=_hex_rgb(accent))
        y += 24

    # Price text if present
    if price_text:
        p_label = f"Deal Price: {price_text}"
        p_font = _load_font(52, bold=True) if photo is None else f_price
        pbox = draw.textbbox((0, 0), p_label, font=p_font)
        pw = pbox[2] - pbox[0]
        draw.text(((CARD_WIDTH - pw) // 2, y), p_label, font=p_font, fill=_hex_rgb(accent))
        y += 82 if photo is None else 70

    # Coupon code pill (clean outlined box)
    if coupon_code:
        code_label = f"CODE: {coupon_code}"
        kbox = draw.textbbox((0, 0), code_label, font=f_code)
        kw = kbox[2] - kbox[0]
        pill_w = min(CARD_WIDTH - 192, kw + 96)
        px1 = (CARD_WIDTH - pill_w) // 2
        draw.rounded_rectangle((px1, y, px1 + pill_w, y + 84), radius=20, fill=(*accent_rgb, 24), outline=_hex_rgb(accent), width=3)
        draw.text(((CARD_WIDTH - kw) // 2, y + 21), code_label, font=f_code, fill=_hex_rgb(accent))
        y += 116

    # Short clean subtitle / summary when space allows
    if summary and (photo is None or (not coupon_code and len(title_lines) <= 3)):
        sub_lines = _wrap_text(draw, summary, f_sub, CARD_WIDTH - 180, max_lines=2)
        for line in sub_lines:
            lbox = draw.textbbox((0, 0), line, font=f_sub)
            lw = lbox[2] - lbox[0]
            if y < CARD_HEIGHT - 300:
                draw.text(((CARD_WIDTH - lw) // 2, y), line, font=f_sub, fill=_hex_rgb(muted))
                y += 44 if photo is None else 40
        y += 12

    if terms_text and photo is None and y < CARD_HEIGHT - 290:
        t_font = _load_font(26, bold=False)
        t_lines = _wrap_text(draw, f"T&C: {terms_text}", t_font, CARD_WIDTH - 180, max_lines=1)
        if t_lines:
            tb = draw.textbbox((0, 0), t_lines[0], font=t_font)
            tw = tb[2] - tb[0]
            draw.text(((CARD_WIDTH - tw) // 2, y), t_lines[0], font=t_font, fill=_hex_rgb(muted))

    hint = "Multi-use brand offer · Check T&C before checkout"
    f_hint = _load_font(27, bold=False)
    hbox = draw.textbbox((0, 0), hint, font=f_hint)
    hw = hbox[2] - hbox[0]
    cta_y = CARD_HEIGHT - 246
    draw.line((120, cta_y - 26, CARD_WIDTH - 120, cta_y - 26), fill=(*accent_rgb, 60), width=2)
    draw.text(((CARD_WIDTH - hw) // 2, cta_y), hint, font=f_hint, fill=_hex_rgb(muted))
    sub_cta = "Grab direct link & tap-to-copy code below"
    sc_font = _load_font(26, bold=True)
    scbox = draw.textbbox((0, 0), sub_cta, font=sc_font)
    scw = scbox[2] - scbox[0]
    draw.text(((CARD_WIDTH - scw) // 2, cta_y + 44), sub_cta, font=sc_font, fill=_hex_rgb(ink))

    # Bottom watermark bar (Forward Loop!)
    clean_handle = channel_handle.strip()
    if clean_handle and not clean_handle.startswith("@"):
        clean_handle = f"@{clean_handle}"
    wm_text = (
        f"Live B1G1 & coupon drops: {clean_handle}"
        if clean_handle
        else "Verified Skin, Grooming & Fragrance Deals India"
    )
    wmbox = draw.textbbox((0, 0), wm_text, font=f_wm)
    wmw = wmbox[2] - wmbox[0]
    draw.rounded_rectangle((46, CARD_HEIGHT - 108, CARD_WIDTH - 46, CARD_HEIGHT - 36), radius=24, fill=_hex_rgb(pill_bg))
    draw.text(((CARD_WIDTH - wmw) // 2, CARD_HEIGHT - 91), wm_text, font=f_wm, fill=_hex_rgb(pill_txt))

    buf = io.BytesIO()
    canvas.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(png_bytes)
    return png_bytes


def _parse_utc(ts: str) -> datetime:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except Exception:
            return datetime.now(timezone.utc)


def _join_url(base_url: str, rel_path: str) -> str:
    return f"{base_url.rstrip('/')}/{rel_path.lstrip('/')}"


def _render_deal_page_html(
    deal: PublishedDeal,
    *,
    channel_title: str,
    channel_handle: str,
    telegram_invite_url: str,
    pages_base_url: str,
    pinterest_verify_code: str,
) -> str:
    slug = safe_deal_slug(deal.deal_id)
    badge = _pick_badge_text(deal.title, deal.discount_percent, deal.coupon_code)
    tg_url = telegram_invite_url.strip() or (
        f"https://t.me/{channel_handle.lstrip('@')}" if channel_handle.strip() else "https://t.me/"
    )
    handle_label = channel_handle.strip() or channel_title
    card_rel = f"../cards/{slug}.png" if deal.card_filename else ""
    og_image = _join_url(pages_base_url, f"cards/{slug}.png") if (pages_base_url and deal.card_filename) else ""
    canonical = _join_url(pages_base_url, f"deals/{slug}.html") if pages_base_url else ""
    verify_meta = (
        f'<meta name="p:domain_verify" content="{html.escape(pinterest_verify_code.strip())}"/>'
        if pinterest_verify_code.strip()
        else ""
    )
    desc_plain = (deal.summary or f"{badge} at {deal.store or 'India store'}. Multi-use brand offer.").strip()[:180]
    code_block = ""
    if deal.coupon_code:
        esc_code = html.escape(deal.coupon_code)
        code_block = f"""
        <div class="code-box">
          <span class="code-label">Official Brand Code</span>
          <div class="code-row">
            <code id="deal-code">{esc_code}</code>
            <button type="button" class="copy-btn" onclick="copyCode()">Copy</button>
          </div>
        </div>"""
    terms_block = (
        f'<p class="terms"><strong>T&amp;C:</strong> {html.escape(deal.terms)}</p>'
        if deal.terms
        else ""
    )
    price_block = (
        f'<div class="price">{html.escape(deal.price_text)}</div>'
        if deal.price_text
        else ""
    )
    img_block = (
        f'<div class="card-wrap"><img src="{html.escape(card_rel)}" alt="{html.escape(deal.title)}" loading="eager"></div>'
        if card_rel
        else ""
    )
    og_img_tag = f'<meta property="og:image" content="{html.escape(og_image)}"/>' if og_image else ""
    canonical_tag = f'<link rel="canonical" href="{html.escape(canonical)}"/>' if canonical else ""

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{html.escape(deal.title)} — {html.escape(channel_title)}</title>
  <meta name="description" content="{html.escape(desc_plain)}"/>
  <meta property="og:type" content="website"/>
  <meta property="og:title" content="{html.escape(badge + ' · ' + deal.title)}"/>
  <meta property="og:description" content="{html.escape(desc_plain)}"/>
  {og_img_tag}
  {canonical_tag}
  {verify_meta}
  <style>
    :root {{ --bg:#faf5ef; --card:#fff; --ink:#231a17; --muted:#6e5a52; --accent:#b54a2e; --dark:#241c19; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); line-height:1.5; }}
    .sticky-tg {{ position:sticky; top:0; z-index:20; background:var(--dark); color:#fff; padding:12px 16px; display:flex; gap:12px; align-items:center; justify-content:center; flex-wrap:wrap; font-size:14px; }}
    .sticky-tg a {{ background:#229ED9; color:#fff; text-decoration:none; font-weight:700; padding:7px 14px; border-radius:999px; white-space:nowrap; }}
    main {{ max-width:920px; margin:24px auto; padding:0 16px 48px; }}
    .back {{ display:inline-block; margin-bottom:16px; color:var(--muted); text-decoration:none; font-weight:600; font-size:14px; }}
    .layout {{ display:grid; grid-template-columns:minmax(0,360px) minmax(0,1fr); gap:28px; background:var(--card); border-radius:24px; padding:24px; box-shadow:0 10px 30px rgba(35,26,23,.07); }}
    @media (max-width:760px) {{ .layout {{ grid-template-columns:1fr; padding:18px; }} }}
    .card-wrap img {{ width:100%; height:auto; border-radius:16px; display:block; border:1px solid rgba(181,74,46,.16); }}
    .meta-row {{ display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom:12px; }}
    .store {{ background:var(--dark); color:#fff; padding:5px 12px; border-radius:999px; font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:.04em; }}
    .badge {{ background:var(--accent); color:#fff; padding:5px 12px; border-radius:999px; font-size:12px; font-weight:700; }}
    .cat {{ color:var(--accent); font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:.06em; }}
    h1 {{ margin:0 0 12px; font-size:26px; line-height:1.25; }}
    .price {{ font-size:24px; font-weight:800; color:var(--accent); margin-bottom:14px; }}
    .desc {{ color:var(--muted); margin:0 0 14px; }}
    .terms {{ font-size:13px; color:var(--muted); background:#faf3ec; padding:10px 12px; border-radius:12px; margin:12px 0; }}
    .code-box {{ border:2px dashed rgba(181,74,46,.45); background:#fdf6f1; border-radius:14px; padding:12px 14px; margin:16px 0; }}
    .code-label {{ display:block; font-size:11px; text-transform:uppercase; letter-spacing:.08em; color:var(--muted); margin-bottom:6px; font-weight:700; }}
    .code-row {{ display:flex; align-items:center; justify-content:space-between; gap:10px; }}
    .code-row code {{ font-size:20px; font-weight:800; color:var(--accent); letter-spacing:.04em; }}
    .copy-btn {{ background:var(--dark); color:#fff; border:0; padding:8px 14px; border-radius:10px; font-weight:700; cursor:pointer; }}
    .cta {{ display:block; text-align:center; background:var(--accent); color:#fff; text-decoration:none; font-weight:800; font-size:16px; padding:14px 20px; border-radius:14px; margin:18px 0 10px; }}
    .cta-tg {{ display:block; text-align:center; background:#edf7fc; color:#0c6691; text-decoration:none; font-weight:700; font-size:14px; padding:11px 16px; border-radius:12px; }}
    .disc {{ margin-top:16px; font-size:12px; color:var(--muted); }}
  </style>
</head>
<body>
  <div class="sticky-tg">
    <span>🔔 Get Instant B1G1 &amp; Coupon Alerts on Telegram ({html.escape(handle_label)})</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Free</a>
  </div>
  <main>
    <a class="back" href="../index.html">← All Skin, Grooming &amp; Fragrance Deals</a>
    <article class="layout">
      {img_block}
      <div>
        <div class="meta-row">
          <span class="store">{html.escape(deal.store or "India Store")}</span>
          <span class="badge">{html.escape(badge)}</span>
          <span class="cat">{html.escape(deal.category)}</span>
        </div>
        <h1>{html.escape(deal.title)}</h1>
        {price_block}
        <p class="desc">{html.escape(deal.summary or "Verified live brand offer sourced via Cuelinks.")}</p>
        {code_block}
        {terms_block}
        <a class="cta" href="{html.escape(deal.affiliate_url)}" target="_blank" rel="nofollow sponsored noopener">Grab Deal at {html.escape(deal.store or "Store")} →</a>
        <a class="cta-tg" href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join Telegram for Live Alerts Before Stock Ends</a>
        <p class="disc">Disclosure: Multi-use brand codes; min. cart, T&amp;C &amp; expiry apply. Contains affiliate links — purchases via these links may earn a small commission at no extra cost to you.</p>
      </div>
    </article>
  </main>
  <script>
    function copyCode() {{
      const el = document.getElementById('deal-code');
      if (!el || !navigator.clipboard) return;
      navigator.clipboard.writeText(el.innerText.trim()).then(() => {{
        const btn = document.querySelector('.copy-btn');
        if (btn) {{ btn.innerText = 'Copied!'; setTimeout(() => btn.innerText = 'Copy', 1800); }}
      }});
    }}
  </script>
</body>
</html>
"""


def _render_index_html(
    deals: list[PublishedDeal],
    *,
    channel_title: str,
    channel_handle: str,
    telegram_invite_url: str,
    pinterest_verify_code: str,
) -> str:
    tg_url = telegram_invite_url.strip() or (
        f"https://t.me/{channel_handle.lstrip('@')}" if channel_handle.strip() else "https://t.me/"
    )
    verify_meta = (
        f'<meta name="p:domain_verify" content="{html.escape(pinterest_verify_code.strip())}"/>'
        if pinterest_verify_code.strip()
        else ""
    )
    cats = sorted({d.category for d in deals if d.category})
    cat_buttons = ['<button class="pill active" onclick="filterCat(\'all\', this)">All</button>']
    for cat in cats:
        cat_buttons.append(
            f'<button class="pill" onclick="filterCat(\'{html.escape(cat)}\', this)">{html.escape(cat)}</button>'
        )

    cards_html: list[str] = []
    for d in deals:
        slug = safe_deal_slug(d.deal_id)
        badge = _pick_badge_text(d.title, d.discount_percent, d.coupon_code)
        img_tag = (
            f'<img src="cards/{html.escape(slug)}.png" alt="{html.escape(d.title)}" loading="lazy"/>'
            if d.card_filename
            else ""
        )
        code_pill = f'<span class="code-chip">Code: {html.escape(d.coupon_code)}</span>' if d.coupon_code else ""
        cards_html.append(
            f"""<a class="deal-card" data-cat="{html.escape(d.category)}" data-q="{html.escape((d.title + ' ' + d.store).lower())}" href="deals/{html.escape(slug)}.html">
              {img_tag}
              <div class="info">
                <div class="tags"><span class="badge">{html.escape(badge)}</span><span class="store">{html.escape(d.store or 'Store')}</span></div>
                <h3>{html.escape(d.title)}</h3>
                {code_pill}
              </div>
            </a>"""
        )

    empty_state = '<p class="empty">Fresh deals will appear here automatically after the next bot run.</p>' if not cards_html else ""
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8"/>
  <meta name="viewport" content="width=device-width,initial-scale=1"/>
  <title>{html.escape(channel_title)} — Verified B1G1 &amp; Coupon Offers</title>
  <meta name="description" content="Daily verified skincare, perfume, grooming &amp; wellness deals in India. Join {html.escape(channel_handle or 'Telegram')} for instant alerts."/>
  <link rel="alternate" type="application/rss+xml" title="{html.escape(channel_title)} RSS" href="feed.xml"/>
  {verify_meta}
  <style>
    :root {{ --bg:#faf5ef; --card:#fff; --ink:#231a17; --muted:#6e5a52; --accent:#b54a2e; --dark:#241c19; }}
    * {{ box-sizing:border-box; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--ink); }}
    .sticky-tg {{ position:sticky; top:0; z-index:20; background:var(--dark); color:#fff; padding:12px 16px; display:flex; gap:12px; align-items:center; justify-content:center; flex-wrap:wrap; font-size:14px; }}
    .sticky-tg a {{ background:#229ED9; color:#fff; text-decoration:none; font-weight:700; padding:7px 14px; border-radius:999px; }}
    header {{ max-width:1120px; margin:0 auto; padding:28px 16px 14px; text-align:center; }}
    header h1 {{ margin:0 0 8px; font-size:clamp(24px,4vw,38px); }}
    header p {{ margin:0 auto 18px; max-width:620px; color:var(--muted); }}
    .controls {{ display:flex; gap:8px; justify-content:center; flex-wrap:wrap; margin-bottom:12px; }}
    .pill {{ border:1px solid rgba(35,26,23,.18); background:#fff; color:var(--ink); padding:8px 15px; border-radius:999px; font-weight:600; cursor:pointer; }}
    .pill.active {{ background:var(--accent); color:#fff; border-color:var(--accent); }}
    #search {{ width:100%; max-width:420px; padding:10px 16px; border:1px solid rgba(35,26,23,.2); border-radius:999px; font-size:14px; }}
    .grid {{ max-width:1120px; margin:20px auto; padding:0 16px 40px; display:grid; grid-template-columns:repeat(auto-fill,minmax(250px,1fr)); gap:18px; }}
    .deal-card {{ background:var(--card); border-radius:18px; overflow:hidden; text-decoration:none; color:inherit; box-shadow:0 8px 24px rgba(35,26,23,.06); display:flex; flex-direction:column; transition:transform .15s ease; }}
    .deal-card:hover {{ transform:translateY(-3px); }}
    .deal-card img {{ width:100%; aspect-ratio:2/3; object-fit:cover; display:block; background:#f2e8de; }}
    .info {{ padding:14px; }}
    .tags {{ display:flex; gap:6px; flex-wrap:wrap; margin-bottom:8px; align-items:center; }}
    .badge {{ background:var(--accent); color:#fff; font-size:11px; font-weight:700; padding:3px 9px; border-radius:999px; }}
    .store {{ font-size:11px; font-weight:700; color:var(--muted); text-transform:uppercase; }}
    h3 {{ margin:0 0 8px; font-size:15px; line-height:1.35; }}
    .code-chip {{ display:inline-block; background:#fdf3ec; border:1px dashed var(--accent); color:var(--accent); font-weight:700; font-size:12px; padding:3px 8px; border-radius:8px; }}
    .empty {{ grid-column:1/-1; text-align:center; color:var(--muted); padding:40px 0; }}
    footer {{ text-align:center; padding:24px 16px 40px; color:var(--muted); font-size:12px; }}
    footer a {{ color:var(--accent); }}
  </style>
</head>
<body>
  <div class="sticky-tg">
    <span>🔔 Get Instant B1G1 &amp; Coupon Alerts on Telegram</span>
    <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Join {html.escape(channel_handle or 'Channel')}</a>
  </div>
  <header>
    <h1>{html.escape(channel_title)}</h1>
    <p>Daily verified skincare, perfume, grooming &amp; wellness deals in India. Multi-use brand codes only — check T&amp;C before checkout.</p>
    <div class="controls">{''.join(cat_buttons)}</div>
    <input id="search" type="search" placeholder="Search Plum, Nykaa, sunscreen, perfume..." oninput="filterAll()"/>
  </header>
  <section class="grid" id="grid">
    {''.join(cards_html)}
    {empty_state}
  </section>
  <footer>
    Contains affiliate links. Prices &amp; codes can change anytime. · <a href="feed.xml">RSS Feed</a> · <a href="{html.escape(tg_url)}" target="_blank" rel="noopener">Telegram Channel</a>
  </footer>
  <script>
    let activeCat = 'all';
    function filterCat(cat, btn) {{
      activeCat = cat;
      document.querySelectorAll('.pill').forEach(p => p.classList.remove('active'));
      btn.classList.add('active');
      filterAll();
    }}
    function filterAll() {{
      const q = (document.getElementById('search').value || '').toLowerCase().trim();
      document.querySelectorAll('.deal-card').forEach(card => {{
        const okCat = activeCat === 'all' || card.dataset.cat === activeCat;
        const okQ = !q || (card.dataset.q || '').includes(q);
        card.style.display = (okCat && okQ) ? '' : 'none';
      }});
    }}
  </script>
</body>
</html>
"""


def _render_rss_feed_xml(
    deals: list[PublishedDeal],
    *,
    pages_dir: Path,
    pages_base_url: str,
    channel_title: str,
    channel_handle: str,
) -> str:
    """Build a valid Pinterest-compatible RSS 2.0 XML feed."""
    base = pages_base_url.rstrip("/") or "https://example.github.io/telegram-deal-bot"
    feed_self = f"{base}/feed.xml"
    last_build = format_datetime(datetime.now(timezone.utc))

    items_xml: list[str] = []
    for d in deals:
        slug = safe_deal_slug(d.deal_id)
        deal_url = f"{base}/deals/{slug}.html"
        pub_dt = format_datetime(_parse_utc(d.published_at_utc))
        badge = _pick_badge_text(d.title, d.discount_percent, d.coupon_code)
        title_str = f"{d.store + ': ' if d.store else ''}{badge} — {d.title}"[:160]
        desc_parts = [f"{badge} on {d.store or 'India Store'}."]
        if d.price_text:
            desc_parts.append(f"Price: {d.price_text}.")
        if d.coupon_code:
            desc_parts.append(f"Code: {d.coupon_code}.")
        if d.terms:
            desc_parts.append(f"T&C: {d.terms}")
        desc_parts.append(f"Get live alerts on Telegram {channel_handle or ''}".strip())
        desc_str = " ".join(desc_parts)[:480]

        media_tags = ""
        if d.card_filename:
            card_path = pages_dir / "cards" / d.card_filename
            byte_len = card_path.stat().st_size if card_path.exists() else 0
            card_url = f"{base}/cards/{d.card_filename}"
            media_tags = (
                f'\n      <enclosure url="{xml_escape(card_url)}" length="{byte_len}" type="image/png"/>'
                f'\n      <media:content url="{xml_escape(card_url)}" medium="image" type="image/png"/>'
            )

        items_xml.append(
            f"""    <item>
      <title>{xml_escape(title_str)}</title>
      <link>{xml_escape(deal_url)}</link>
      <guid isPermaLink="true">{xml_escape(deal_url)}</guid>
      <pubDate>{xml_escape(pub_dt)}</pubDate>
      <description>{xml_escape(desc_str)}</description>{media_tags}
    </item>"""
        )

    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:media="http://search.yahoo.com/mrss/" xmlns:atom="http://www.w3.org/2005/Atom">
  <channel>
    <title>{xml_escape(channel_title)}</title>
    <link>{xml_escape(base + '/')}</link>
    <description>{xml_escape('Daily verified skincare, perfume, grooming & wellness deals in India.')}</description>
    <language>en-in</language>
    <lastBuildDate>{xml_escape(last_build)}</lastBuildDate>
    <atom:link href="{xml_escape(feed_self)}" rel="self" type="application/rss+xml"/>
{chr(10).join(items_xml)}
  </channel>
</rss>
"""


def build_pages_site(
    deals: Iterable[PublishedDeal],
    *,
    pages_dir: Path,
    pages_base_url: str,
    channel_title: str,
    channel_handle: str = "",
    telegram_invite_url: str = "",
    pinterest_verify_code: str = "",
    max_deals: int = 60,
) -> dict[str, Path]:
    """Write GitHub Pages static site (`index.html`, `deals/*.html`, `feed.xml`) and prune old files."""
    sorted_deals = sorted(deals, key=lambda d: d.published_at_utc, reverse=True)
    if max_deals > 0:
        sorted_deals = sorted_deals[:max_deals]

    deals_dir = pages_dir / "deals"
    cards_dir = pages_dir / "cards"
    deals_dir.mkdir(parents=True, exist_ok=True)
    cards_dir.mkdir(parents=True, exist_ok=True)

    # Marker file so GitHub Pages serves everything cleanly without Jekyll ignoring anything
    nojekyll = pages_dir / ".nojekyll"
    if not nojekyll.exists():
        nojekyll.write_text("", encoding="utf-8")

    keep_html: set[str] = set()
    keep_cards: set[str] = set()

    for deal in sorted_deals:
        slug = safe_deal_slug(deal.deal_id)
        html_name = f"{slug}.html"
        keep_html.add(html_name)
        if deal.card_filename:
            keep_cards.add(deal.card_filename)
        page_html = _render_deal_page_html(
            deal,
            channel_title=channel_title,
            channel_handle=channel_handle,
            telegram_invite_url=telegram_invite_url,
            pages_base_url=pages_base_url,
            pinterest_verify_code=pinterest_verify_code,
        )
        (deals_dir / html_name).write_text(page_html, encoding="utf-8")

    # Prune old HTML pages & card PNGs beyond max_deals so git repo stays lightweight
    for existing_html in deals_dir.glob("*.html"):
        if existing_html.name not in keep_html:
            existing_html.unlink(missing_ok=True)
    for existing_png in cards_dir.glob("*.png"):
        if existing_png.name not in keep_cards:
            existing_png.unlink(missing_ok=True)

    index_path = pages_dir / "index.html"
    index_path.write_text(
        _render_index_html(
            sorted_deals,
            channel_title=channel_title,
            channel_handle=channel_handle,
            telegram_invite_url=telegram_invite_url,
            pinterest_verify_code=pinterest_verify_code,
        ),
        encoding="utf-8",
    )

    feed_path = pages_dir / "feed.xml"
    feed_path.write_text(
        _render_rss_feed_xml(
            sorted_deals,
            pages_dir=pages_dir,
            pages_base_url=pages_base_url,
            channel_title=channel_title,
            channel_handle=channel_handle,
        ),
        encoding="utf-8",
    )

    return {"index": index_path, "feed": feed_path, "deals_dir": deals_dir, "cards_dir": cards_dir}

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote_plus

import httpx

from src.feeds import Deal

_HASHTAG_CLEAN_RE = re.compile(r"[^a-zA-Z0-9]+")

_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Fragrance", ("perfume", "fragrance", "edp", "edt", "cologne", "deodorant", "mist", "bella vita", "attar")),
    ("Grooming", ("beard", "grooming", "trimmer", "shaving", "razor", "beardo", "bombay shaving", "ustraa", "man matters")),
    ("Wellness", ("whey", "protein", "multivitamin", "vitamin", "supplement", "wellness", "whatsup wellness", "healthkart", "pharmeasy")),
    ("Skincare", ("skincare", "sunscreen", "face wash", "cleanser", "moisturizer", "serum", "toner", "niacinamide", "retinol", "plum", "minimalist", "derma co", "dot & key", "personal touch", "mamaearth", "pilgrim", "mcaffeine")),
    ("Beauty", ("beauty", "makeup", "lipstick", "shampoo", "conditioner", "cream", "body wash", "lip balm", "iba cosmetics", "nykaa", "hair")),
    ("Fashion", ("fashion", "shirt", "tshirt", "t-shirt", "jeans", "dress", "kurta", "apparel", "wear", "jacket", "saree", "myntra", "ajio")),
    ("Footwear", ("shoe", "sneaker", "sandal", "footwear", "boot", "slipper", "heels", "adidas", "puma", "nike")),
    ("Tech", ("laptop", "phone", "mobile", "earbud", "headphone", "smartwatch", "watch", "tablet", "keyboard", "mouse", "speaker", "charger", "tv", "croma", "oneplus", "samsung", "realme", "oppo")),
    ("Home", ("home", "kitchen", "bedsheet", "mixer", "cookware", "bottle", "vacuum", "appliance", "furniture", "pepperfry", "borosil")),
    ("Gaming", ("game", "gaming", "steam", "pc", "console", "controller", "ps5", "xbox")),
]


def _sanitize_hashtag(raw: str) -> str:
    cleaned = _HASHTAG_CLEAN_RE.sub("", (raw or "").strip())
    if not cleaned or len(cleaned) < 2:
        return ""
    if cleaned[0].isdigit():
        return ""
    return f"#{cleaned[:24]}"


def build_deal_hashtags(deal: Deal, *, max_tags: int = 3) -> list[str]:
    """Generate 2–3 clean clickable Telegram hashtags (no hashtag spam)."""
    tags: list[str] = []
    if deal.store:
        st = _sanitize_hashtag(deal.store)
        if st:
            tags.append(f"{st}Deals" if len(st) <= 16 and not st.lower().endswith("deals") else st)

    haystack = f"{deal.title} {deal.summary} {deal.store}".lower()
    is_b1g1 = any(t in haystack for t in ("b1g1", "buy 1 get 1", "b2g2", "buy 2 get 2"))
    for cat_tag, keywords in _CATEGORY_KEYWORDS:
        if any(k in haystack for k in keywords):
            tags.append(f"#{cat_tag}B1G1" if is_b1g1 else f"#{cat_tag}Deals")
            break

    if deal.coupon_code:
        tags.append("#CouponCode")
    elif deal.store:
        st = _sanitize_hashtag(deal.store)
        if st:
            offer_tag = f"{st}Offer"
            if offer_tag.lower() not in {t.lower() for t in tags} and len(offer_tag) <= 24:
                tags.append(offer_tag)
    if len(tags) < 2:
        tags.append("#IndiaDeals")

    deduped: list[str] = []
    seen: set[str] = set()
    for tag in tags:
        key = tag.lower()
        if key not in seen:
            seen.add(key)
            deduped.append(tag)
        if len(deduped) >= max_tags:
            break
    return deduped


def _build_reply_markup(
    button_text: str | None,
    button_url: str | None,
    *,
    share_url: str | None = None,
    share_text: str | None = None,
    share_button_text: str = "📤 Share Deal",
) -> dict[str, Any] | None:
    row: list[dict[str, str]] = []
    if button_text and button_url:
        row.append({"text": button_text, "url": button_url})
    if share_url and share_button_text:
        share_href = f"https://t.me/share/url?url={quote_plus(share_url)}"
        if share_text:
            share_href += f"&text={quote_plus(share_text[:180])}"
        row.append({"text": share_button_text, "url": share_href})
    return {"inline_keyboard": [row]} if row else None


class TelegramAPIError(RuntimeError):
    """Raised when Telegram Bot API returns an error."""


def format_expiry_text(end_date: str) -> str:
    """Format an offer expiry date into crisp human text."""
    from src.state import IST, parse_expiry_utc

    dt_utc = parse_expiry_utc(end_date)
    if dt_utc is None:
        return "Valid while stocks last"
    dt_ist = dt_utc.astimezone(IST)
    return f"Valid till: {dt_ist.strftime('%d %b')}"


def format_deal_html(
    deal: Deal,
    *,
    button_text: str = "Grab Deal Now",
    footer: str = "",
    custom_note: str = "",
    include_hashtags: bool = True,
    max_length: int = 4096,
) -> str:
    """Format a clean Telegram HTML message card for a deal."""
    header_lines: list[str] = []
    badge = f"<b>🔥 {deal.discount_percent}% OFF</b>" if deal.discount_percent else "<b>🔥 HOT DEAL</b>"
    header_lines.append(badge)
    header_lines.append(f"<b>{html.escape(deal.title)}</b>")

    price_parts: list[str] = []
    if deal.price_text:
        price_parts.append(f"💰 <b>{html.escape(deal.price_text)}</b>")
    if deal.original_price_text and deal.original_price_text != deal.price_text:
        price_parts.append(f"<s>{html.escape(deal.original_price_text)}</s>")
    if price_parts:
        header_lines.append("  ".join(price_parts))

    if deal.store:
        header_lines.append(f"🏪 {html.escape(deal.store)}")

    if deal.coupon_code.strip():
        header_lines.append(f"🎟 Code: <code>{html.escape(deal.coupon_code.strip())}</code>  <i>(tap to copy)</i>")

    header_lines.append(f"⏳ {html.escape(format_expiry_text(deal.end_date))}")

    tail_parts: list[str] = []
    if include_hashtags:
        tags = build_deal_hashtags(deal)
        if tags:
            tail_parts.append(" ".join(tags))
    if footer.strip():
        tail_parts.append(footer.strip())
    footer_block = ("\n\n" + "\n".join(tail_parts)) if tail_parts else ""

    base_text = "\n".join(header_lines)
    note = custom_note.strip() or deal.summary.strip()
    terms_line = ""
    raw_terms = deal.terms.strip()
    if raw_terms:
        short_terms = raw_terms[:140].rstrip()
        if len(raw_terms) > 140:
            short_terms = short_terms.rsplit(" ", 1)[0].rstrip(" ,;:-") + "…"
        candidate_terms = f"<i>T&amp;C: {html.escape(short_terms)}</i>"
        if len(base_text) + len(footer_block) + len(candidate_terms) + 2 <= max_length:
            terms_line = candidate_terms

    body_parts: list[str] = []
    terms_cost = (len(terms_line) + (1 if terms_line else 0))
    if note:
        budget = max_length - len(base_text) - len(footer_block) - terms_cost - 2
        if budget > 20:
            raw_limit = min(220, budget)
            short_note = note[:raw_limit].rstrip()
            # Ensure HTML-escaped note still fits inside Telegram's limit
            while short_note and len(html.escape(short_note)) > budget:
                short_note = short_note[:-10].rstrip()
            if short_note:
                body_parts.append(html.escape(short_note))
    if terms_line:
        body_parts.append(terms_line)

    if body_parts:
        return f"{base_text}\n\n" + "\n".join(body_parts) + footer_block

    return f"{base_text}{footer_block}"


class TelegramClient:
    def __init__(self, bot_token: str, http_client: httpx.Client | None = None) -> None:
        self.bot_token = bot_token.strip()
        if not self.bot_token:
            raise TelegramAPIError("TELEGRAM_BOT_TOKEN is missing.")
        self.base_url = f"https://api.telegram.org/bot{self.bot_token}"
        self._external = http_client is not None
        self._client = http_client or httpx.Client(timeout=20.0)

    def close(self) -> None:
        if not self._external:
            self._client.close()

    def __enter__(self) -> "TelegramClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _post(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        resp = self._client.post(f"{self.base_url}/{method}", json=payload)
        data = resp.json()
        if resp.status_code >= 400 or not data.get("ok"):
            desc = data.get("description", resp.text[:250])
            raise TelegramAPIError(f"Telegram {method} failed: {desc}")
        return data

    def _post_multipart(
        self,
        method: str,
        form_data: dict[str, str],
        files: dict[str, tuple[str, bytes, str]],
    ) -> dict[str, Any]:
        resp = self._client.post(f"{self.base_url}/{method}", data=form_data, files=files)
        data = resp.json()
        if resp.status_code >= 400 or not data.get("ok"):
            desc = data.get("description", resp.text[:250])
            raise TelegramAPIError(f"Telegram {method} failed: {desc}")
        return data

    def get_me(self) -> dict[str, Any]:
        return self._post("getMe", {})["result"]

    def send_message(
        self,
        chat_id: str,
        text_html: str,
        *,
        button_text: str | None = None,
        button_url: str | None = None,
        share_url: str | None = None,
        share_text: str | None = None,
        share_button_text: str = "📤 Share Deal",
        disable_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id.strip(),
            "text": text_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        markup = _build_reply_markup(
            button_text,
            button_url,
            share_url=share_url,
            share_text=share_text,
            share_button_text=share_button_text,
        )
        if markup:
            payload["reply_markup"] = markup
        return self._post("sendMessage", payload)["result"]

    def send_photo(
        self,
        chat_id: str,
        photo_url: str,
        caption_html: str,
        *,
        button_text: str | None = None,
        button_url: str | None = None,
        share_url: str | None = None,
        share_text: str | None = None,
        share_button_text: str = "📤 Share Deal",
    ) -> dict[str, Any]:
        """Send a photo card with HTML caption and inline button(s).

        Tries passing `photo_url` directly first; if Telegram rejects fetching
        the remote image (hotlink block, CDN check), downloads up to 5 MB and
        uploads the image bytes directly via multipart form data.
        """
        reply_markup = _build_reply_markup(
            button_text,
            button_url,
            share_url=share_url,
            share_text=share_text,
            share_button_text=share_button_text,
        )

        payload: dict[str, Any] = {
            "chat_id": chat_id.strip(),
            "photo": photo_url.strip(),
            "caption": caption_html,
            "parse_mode": "HTML",
        }
        if reply_markup:
            payload["reply_markup"] = reply_markup

        try:
            return self._post("sendPhoto", payload)["result"]
        except TelegramAPIError as exc:
            err_l = str(exc).lower()
            if "parse entities" in err_l or "caption is too long" in err_l:
                raise
            img_resp = self._client.get(
                photo_url.strip(),
                follow_redirects=True,
                timeout=12.0,
                headers={"User-Agent": "TelegramDealBot/1.0 (+https://github.com/deal-bot)"},
            )
            img_resp.raise_for_status()
            ctype = img_resp.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if not ctype.startswith("image/"):
                raise TelegramAPIError(f"Photo URL did not return an image (content-type={ctype!r}).")
            if len(img_resp.content) > 5 * 1024 * 1024:
                raise TelegramAPIError("Photo exceeds 5 MB upload limit.")

            import json as _json

            form_data: dict[str, str] = {
                "chat_id": chat_id.strip(),
                "caption": caption_html,
                "parse_mode": "HTML",
            }
            if reply_markup:
                form_data["reply_markup"] = _json.dumps(reply_markup)
            ext = ctype.split("/", 1)[1] if "/" in ctype else "jpg"
            return self._post_multipart(
                "sendPhoto",
                form_data,
                {"photo": (f"deal.{ext}", img_resp.content, ctype)},
            )["result"]

    def edit_message_caption(
        self,
        chat_id: str,
        message_id: int,
        caption_html: str,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id.strip(),
            "message_id": int(message_id),
            "caption": caption_html,
            "parse_mode": "HTML",
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._post("editMessageCaption", payload)["result"]

    def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text_html: str,
        *,
        reply_markup: dict[str, Any] | None = None,
        disable_preview: bool = True,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id.strip(),
            "message_id": int(message_id),
            "text": text_html,
            "parse_mode": "HTML",
            "disable_web_page_preview": disable_preview,
        }
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        return self._post("editMessageText", payload)["result"]

    def edit_message_reply_markup(
        self,
        chat_id: str,
        message_id: int,
        *,
        reply_markup: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "chat_id": chat_id.strip(),
            "message_id": int(message_id),
            "reply_markup": reply_markup if reply_markup is not None else {"inline_keyboard": []},
        }
        return self._post("editMessageReplyMarkup", payload)["result"]

    def delete_message(self, chat_id: str, message_id: int) -> bool:
        return bool(self._post("deleteMessage", {"chat_id": chat_id.strip(), "message_id": int(message_id)}).get("ok"))

    def get_chat_member_count(self, chat_id: str) -> int:
        res = self._post("getChatMemberCount", {"chat_id": chat_id.strip()}).get("result")
        return int(res) if isinstance(res, int) else int(str(res or "0"))


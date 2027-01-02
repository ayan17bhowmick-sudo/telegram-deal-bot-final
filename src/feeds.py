from __future__ import annotations

import hashlib
import html
import logging
import re
from dataclasses import dataclass
from typing import Any

from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import feedparser
import httpx

from src.config import BotConfig, FeedSource

logger = logging.getLogger(__name__)

USER_AGENT = "TelegramDealBot/1.0 (+https://github.com/deal-bot)"
CUELINKS_CAMPAIGN_URL = "https://developers.cuelinks.com/pub_api/v3/campaigns"
MAX_CUELINKS_PAGES = 10

_PRICE_RE = re.compile(r"(?:₹|Rs\.?\s*|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?", re.IGNORECASE)
_DISCOUNT_RE = re.compile(r"(\d{1,2})\s*%\s*(?:off|discount|save)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_IMG_SRC_RE = re.compile(r"""<img[^>]+src=["']([^"']+)["']""", re.IGNORECASE)
_META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
_ATTR_RE = re.compile(r"""([a-zA-Z_:.-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')""")
_UNSUPPORTED_IMG_EXT = (".svg", ".ico")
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


def _clean_coupon_code(raw: object) -> str:
    code = str(raw or "").strip()
    if not code:
        return ""
    norm = re.sub(r"[^a-z0-9/ ]+", " ", code.lower())
    norm = re.sub(r"\s+", " ", norm).strip()
    compact = norm.replace(" ", "")
    if norm in _PLACEHOLDER_COUPONS or compact in _PLACEHOLDER_COUPONS:
        return ""
    return code


@dataclass
class Deal:
    deal_id: str
    title: str
    url: str
    source_name: str
    price_text: str = ""
    original_price_text: str = ""
    discount_percent: int | None = None
    store: str = ""
    summary: str = ""
    already_monetized: bool = False
    image_url: str = ""
    campaign_id: int | None = None
    coupon_code: str = ""
    terms: str = ""
    end_date: str = ""


def _valid_image_url(raw: object, base_url: str = "") -> str:
    if not isinstance(raw, str):
        return ""
    candidate = html.unescape(raw).strip()
    if not candidate or candidate.lower().startswith("data:"):
        return ""
    if base_url and not candidate.lower().startswith(("http://", "https://")):
        candidate = urljoin(base_url, candidate)
    if not candidate.lower().startswith(("http://", "https://")):
        return ""
    path_only = candidate.split("?", 1)[0].split("#", 1)[0].lower()
    if path_only.endswith(_UNSUPPORTED_IMG_EXT):
        return ""
    return candidate


def _extract_og_image(html_text: str, page_url: str = "") -> str:
    """Extract og:image / og:image:secure_url / twitter:image from HTML meta tags."""
    candidates: dict[str, str] = {}
    for match in _META_TAG_RE.finditer(html_text):
        attrs: dict[str, str] = {}
        for attr in _ATTR_RE.finditer(match.group(0)):
            key = attr.group(1).lower()
            val = attr.group(2) if attr.group(2) is not None else (attr.group(3) or "")
            attrs[key] = val.strip()
        meta_key = (attrs.get("property") or attrs.get("name") or "").lower()
        content = attrs.get("content") or ""
        if meta_key in {"og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"} and content:
            candidates.setdefault(meta_key, content)
    for key in ("og:image:secure_url", "og:image", "twitter:image", "twitter:image:src"):
        if key in candidates:
            valid = _valid_image_url(candidates[key], base_url=page_url)
            if valid:
                return valid
    return ""


def _make_deal_id(url: str, title: str) -> str:
    raw = f"{url.strip().lower()}|{title.strip().lower()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


def _clean_text(raw: str) -> str:
    no_tags = _HTML_TAG_RE.sub(" ", raw or "")
    unescaped = html.unescape(no_tags)
    return re.sub(r"\s+", " ", unescaped).strip()


def _extract_discount(text: str) -> int | None:
    m = _DISCOUNT_RE.search(text)
    if not m:
        return None
    val = int(m.group(1))
    return val if 1 <= val <= 99 else None


def _extract_price(text: str) -> str:
    m = _PRICE_RE.search(text)
    return m.group(0).strip() if m else ""


def _parse_cheapshark(data: Any, source_name: str) -> list[Deal]:
    if not isinstance(data, list):
        return []
    deals: list[Deal] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        deal_ref = str(item.get("dealID", "")).strip()
        if not title or not deal_ref:
            continue
        url = f"https://www.cheapshark.com/redirect?dealID={deal_ref}"
        sale_price = item.get("salePrice")
        normal_price = item.get("normalPrice")
        savings_raw = item.get("savings")
        discount: int | None = None
        if savings_raw is not None:
            try:
                discount = round(float(savings_raw))
            except ValueError:
                discount = None

        price_text = f"${sale_price}" if sale_price not in (None, "") else ""
        orig_text = f"${normal_price}" if normal_price not in (None, "") else ""
        metacritic = item.get("metacriticScore")
        summary = f"Metacritic score: {metacritic}/100" if metacritic and str(metacritic) != "0" else ""

        deals.append(
            Deal(
                deal_id=f"cs_{deal_ref}",
                title=title,
                url=url,
                source_name=source_name,
                price_text=price_text,
                original_price_text=orig_text,
                discount_percent=discount,
                store="PC Digital Store",
                summary=summary,
                image_url=_valid_image_url(item.get("thumb")),
            )
        )
    return deals


def _parse_generic_json(data: Any, source_name: str) -> list[Deal]:
    items = data
    if isinstance(data, dict):
        for key in ("deals", "items", "results", "data"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
    if not isinstance(items, list):
        return []

    deals: list[Deal] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _clean_text(str(item.get("title") or item.get("name") or ""))
        url = str(item.get("url") or item.get("link") or "").strip()
        if not title or not url:
            continue
        summary = _clean_text(str(item.get("description") or item.get("summary") or ""))[:220]
        combined = f"{title} {summary}"
        discount = _extract_discount(combined)
        price_text = str(item.get("price") or _extract_price(combined)).strip()
        image_url = ""
        for img_key in ("image_url", "image", "thumbnail", "thumb", "img"):
            image_url = _valid_image_url(item.get(img_key), base_url=url)
            if image_url:
                break
        deals.append(
            Deal(
                deal_id=_make_deal_id(url, title),
                title=title,
                url=url,
                source_name=source_name,
                price_text=price_text,
                discount_percent=discount,
                store=str(item.get("store") or "").strip(),
                summary=summary,
                image_url=image_url,
            )
        )
    return deals


def _extract_rss_image(entry: Any, page_url: str) -> str:
    for field_name in ("media_content", "media_thumbnail"):
        items = entry.get(field_name) or []
        if isinstance(items, list):
            for media in items:
                if isinstance(media, dict):
                    valid = _valid_image_url(media.get("url"), base_url=page_url)
                    if valid:
                        return valid

    enclosures = entry.get("enclosures") or []
    if isinstance(enclosures, list):
        for enc in enclosures:
            if not isinstance(enc, dict):
                continue
            enc_type = str(enc.get("type") or "").lower()
            href = enc.get("href") or enc.get("url") or ""
            if enc_type.startswith("image/") or any(
                str(href).lower().split("?", 1)[0].endswith(ext) for ext in (".jpg", ".jpeg", ".png", ".webp")
            ):
                valid = _valid_image_url(href, base_url=page_url)
                if valid:
                    return valid

    html_blobs: list[str] = []
    for key in ("summary", "description"):
        val = entry.get(key)
        if isinstance(val, str) and val:
            html_blobs.append(val)
    content_list = entry.get("content") or []
    if isinstance(content_list, list):
        for part in content_list:
            if isinstance(part, dict) and isinstance(part.get("value"), str):
                html_blobs.append(part["value"])

    for blob in html_blobs:
        m = _IMG_SRC_RE.search(blob)
        if m:
            valid = _valid_image_url(m.group(1), base_url=page_url)
            if valid:
                return valid
    return ""


def _parse_rss(xml_text: str, source_name: str) -> list[Deal]:
    parsed = feedparser.parse(xml_text)
    deals: list[Deal] = []
    for entry in parsed.entries:
        title = _clean_text(str(entry.get("title", "")))
        url = str(entry.get("link", "")).strip()
        if not title or not url:
            continue
        raw_summary = str(entry.get("summary", "") or entry.get("description", ""))
        summary = _clean_text(raw_summary)[:220]
        combined = f"{title} {summary}"
        deals.append(
            Deal(
                deal_id=_make_deal_id(url, title),
                title=title,
                url=url,
                source_name=source_name,
                price_text=_extract_price(combined),
                discount_percent=_extract_discount(combined),
                summary=summary if summary.lower() != title.lower() else "",
                image_url=_extract_rss_image(entry, url),
            )
        )
    return deals


def _parse_cuelinks_offers(data: Any, source_name: str) -> list[Deal]:
    """Parse official Cuelinks V3 GET /pub_api/v3/offers envelope."""
    items = data.get("data", []) if isinstance(data, dict) else []
    if not isinstance(items, list):
        return []

    deals: list[Deal] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        title = _clean_text(str(item.get("title") or ""))
        tracking_url = str(item.get("tracking_url") or item.get("affiliate_url") or item.get("url") or "").strip()
        if not title or not tracking_url:
            continue

        offer_id = item.get("id")
        deal_id = f"cl_{offer_id}" if offer_id is not None else _make_deal_id(tracking_url, title)
        raw_cid = item.get("campaign_id")
        campaign_id = int(raw_cid) if isinstance(raw_cid, (int, str)) and str(raw_cid).isdigit() else None
        store = str(item.get("campaign_name") or item.get("campaign") or "").strip()
        desc = _clean_text(str(item.get("description") or ""))[:200]
        terms = _clean_text(str(item.get("terms") or ""))[:220]
        coupon = _clean_coupon_code(item.get("coupon_code"))
        end_date = ""
        for date_key in ("end_date", "expires_at", "expiry_date", "valid_till", "valid_until"):
            raw_dt = item.get(date_key)
            if raw_dt and str(raw_dt).strip().lower() not in {"none", "null"}:
                end_date = str(raw_dt).strip()
                break

        combined = f"{title} {desc}"
        image_url = _valid_image_url(item.get("image_url") or item.get("image"))
        deals.append(
            Deal(
                deal_id=deal_id,
                title=title,
                url=tracking_url,
                source_name=source_name,
                price_text=_extract_price(combined),
                discount_percent=_extract_discount(combined),
                store=store,
                summary=desc,
                already_monetized=True,
                image_url=image_url,
                campaign_id=campaign_id,
                coupon_code=coupon,
                terms=terms,
                end_date=end_date,
            )
        )
    return deals


def resolve_deal_image(
    deal: Deal,
    *,
    page_url: str = "",
    cuelinks_api_key: str = "",
    campaign_image_cache: dict[int, str] | None = None,
    http_client: httpx.Client | None = None,
) -> str:
    """Resolve the best available image URL for a deal.

    Order:
      1. Image URL already extracted from the feed (CheapShark thumb, RSS media/img, JSON).
      2. OpenGraph `og:image` / `twitter:image` from the deal page (best-effort, skips blocked pages).
      3. Cuelinks V3 campaign `image` (store/brand banner, requires `read:campaigns` scope).
    """
    existing = _valid_image_url(deal.image_url)
    if existing:
        return existing

    own_client = http_client is None
    client = http_client or httpx.Client(
        timeout=6.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT},
    )
    try:
        target_url = (page_url or deal.url).strip()
        if target_url.lower().startswith(("http://", "https://")):
            try:
                with client.stream("GET", target_url, headers={"User-Agent": USER_AGENT}, timeout=6.0) as resp:
                    ctype = resp.headers.get("content-type", "").lower()
                    if resp.status_code == 200 and "text/html" in ctype:
                        chunks: list[bytes] = []
                        total = 0
                        for chunk in resp.iter_bytes():
                            chunks.append(chunk)
                            total += len(chunk)
                            if total >= 131072:  # 128 KB is plenty for <head> meta tags
                                break
                        html_head = b"".join(chunks).decode(resp.encoding or "utf-8", errors="ignore")
                        og_img = _extract_og_image(html_head, page_url=str(resp.url))
                        if og_img:
                            return og_img
            except Exception as exc:
                logger.debug("og:image lookup skipped for %s: %s", target_url, exc)

        if deal.campaign_id is not None and cuelinks_api_key.strip():
            cache = campaign_image_cache if campaign_image_cache is not None else {}
            if deal.campaign_id in cache:
                return cache[deal.campaign_id]
            img = ""
            try:
                resp = client.get(
                    f"{CUELINKS_CAMPAIGN_URL}/{deal.campaign_id}",
                    headers={
                        "User-Agent": USER_AGENT,
                        "Authorization": f"Token {cuelinks_api_key.strip()}",
                    },
                    timeout=8.0,
                )
                if resp.status_code == 200:
                    payload = resp.json()
                    nested = payload.get("data") if isinstance(payload.get("data"), dict) else {}
                    img = _valid_image_url(nested.get("image") or payload.get("image"))
            except Exception as exc:
                logger.debug("Cuelinks campaign image lookup skipped for %s: %s", deal.campaign_id, exc)
            cache[deal.campaign_id] = img
            return img
    finally:
        if own_client:
            client.close()
    return ""


def _parse_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _with_query_page(url: str, page: int) -> str:
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "page"]
    params.append(("page", str(page)))
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(params), parts.fragment))


def _next_cuelinks_page(payload: Any, current_page: int) -> int | None:
    meta = payload.get("meta") if isinstance(payload, dict) and isinstance(payload.get("meta"), dict) else {}
    if not meta:
        return None

    page_num = _parse_positive_int(meta.get("page")) or current_page
    if "next_page" in meta:
        nxt = _parse_positive_int(meta.get("next_page"))
        return nxt if (nxt is not None and nxt > page_num) else None

    total_pages = _parse_positive_int(meta.get("total_pages"))
    if total_pages is not None and page_num < total_pages:
        return page_num + 1
    return None


def fetch_feed(
    source: FeedSource,
    http_client: httpx.Client | None = None,
    *,
    cuelinks_api_key: str = "",
) -> list[Deal]:
    """Fetch and parse a single RSS/Atom, CheapShark, generic JSON, or Cuelinks V3 offers feed."""
    own_client = http_client is None
    headers = {"User-Agent": USER_AGENT}
    if source.type == "cuelinks_offers":
        if not cuelinks_api_key.strip():
            raise ValueError("CUELINKS_API_KEY is required for cuelinks_offers feed (add it in Tab 1).")
        headers["Authorization"] = f"Token {cuelinks_api_key.strip()}"

    client = http_client or httpx.Client(
        timeout=20.0,
        follow_redirects=True,
        headers=headers,
    )
    try:
        req_headers = headers if not own_client else None
        if source.type == "cuelinks_offers":
            start_page = 1
            for k, v in parse_qsl(urlsplit(source.url).query, keep_blank_values=True):
                if k == "page":
                    start_page = _parse_positive_int(v) or 1
                    break

            all_deals: list[Deal] = []
            seen_ids: set[str] = set()
            current_url = source.url
            current_page = start_page
            pages_fetched = 0
            last_meta: dict[str, Any] = {}

            for _ in range(MAX_CUELINKS_PAGES):
                try:
                    resp = client.get(current_url, headers=req_headers)
                    resp.raise_for_status()
                    payload = resp.json()
                except Exception as exc:
                    if pages_fetched == 0:
                        raise
                    logger.warning(
                        "Cuelinks feed '%s' page %d failed (%s); keeping %d deals from earlier page(s).",
                        source.name,
                        current_page,
                        exc,
                        len(all_deals),
                    )
                    break

                pages_fetched += 1
                page_deals = _parse_cuelinks_offers(payload, source.name)
                if not page_deals and pages_fetched > 1:
                    break

                for deal in page_deals:
                    if deal.deal_id not in seen_ids:
                        seen_ids.add(deal.deal_id)
                        all_deals.append(deal)

                if isinstance(payload, dict) and isinstance(payload.get("meta"), dict):
                    last_meta = payload["meta"]

                next_page = _next_cuelinks_page(payload, current_page)
                if next_page is None:
                    break
                current_page = next_page
                current_url = _with_query_page(source.url, current_page)

            if last_meta:
                logger.info(
                    "Cuelinks feed '%s': fetched %d page(s) (total=%s, total_pages=%s, items=%d)",
                    source.name,
                    pages_fetched,
                    last_meta.get("total", "?"),
                    last_meta.get("total_pages", "?"),
                    len(all_deals),
                )
            return all_deals

        resp = client.get(source.url, headers=req_headers)
        resp.raise_for_status()
        if source.type == "cheapshark":
            return _parse_cheapshark(resp.json(), source.name)
        if source.type == "json":
            return _parse_generic_json(resp.json(), source.name)
        return _parse_rss(resp.text, source.name)
    finally:
        if own_client:
            client.close()


def _keyword_matches(keyword: str, haystack: str) -> bool:
    pattern = rf"(?<![a-z0-9]){re.escape(keyword)}(?![a-z0-9])"
    return re.search(pattern, haystack) is not None


def filter_deals(deals: list[Deal], bot_cfg: BotConfig) -> list[Deal]:
    """Apply include/exclude keyword rules and minimum discount threshold."""
    includes = [k.strip().lower() for k in bot_cfg.include_keywords if k.strip()]
    excludes = [k.strip().lower() for k in bot_cfg.exclude_keywords if k.strip()]
    min_disc = max(0, bot_cfg.min_discount_percent)

    filtered: list[Deal] = []
    for deal in deals:
        haystack = f"{deal.title} {deal.summary} {deal.store}".lower()
        if includes and not any(_keyword_matches(k, haystack) for k in includes):
            continue
        if excludes and any(_keyword_matches(k, haystack) for k in excludes):
            continue
        if min_disc > 0 and (deal.discount_percent is None or deal.discount_percent < min_disc):
            continue
        filtered.append(deal)
    return filtered


def fetch_all_deals_detailed(
    sources: list[FeedSource],
    bot_cfg: BotConfig,
    http_client: httpx.Client | None = None,
    *,
    cuelinks_api_key: str = "",
) -> tuple[list[Deal], list[str], dict[str, str | None]]:
    """Fetch all enabled feeds, returning `(filtered_deals, warnings, feed_errors)`.

    `feed_errors` maps feed name -> error string (or `None` on success).
    """
    all_deals: list[Deal] = []
    warnings: list[str] = []
    feed_errors: dict[str, str | None] = {}

    for src in sources:
        if not src.enabled or not src.url.strip():
            continue
        try:
            items = fetch_feed(src, http_client=http_client, cuelinks_api_key=cuelinks_api_key)
            all_deals.extend(items)
            feed_errors[src.name] = None
        except Exception as exc:
            msg = f"Feed '{src.name}' failed: {exc}"
            logger.warning(msg)
            warnings.append(msg)
            feed_errors[src.name] = str(exc)

    return filter_deals(all_deals, bot_cfg), warnings, feed_errors


def fetch_all_deals(
    sources: list[FeedSource],
    bot_cfg: BotConfig,
    http_client: httpx.Client | None = None,
    *,
    cuelinks_api_key: str = "",
) -> tuple[list[Deal], list[str]]:
    """Fetch all enabled feeds, returning `(filtered_deals, warnings)`."""
    deals, warnings, _ = fetch_all_deals_detailed(
        sources,
        bot_cfg,
        http_client=http_client,
        cuelinks_api_key=cuelinks_api_key,
    )
    return deals, warnings

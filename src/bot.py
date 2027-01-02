from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import html
from pathlib import Path
from typing import Any

import httpx

from src.affiliate import convert_affiliate_link_checked
from src.config import Settings
from src.feeds import Deal, USER_AGENT, fetch_all_deals_detailed, resolve_deal_image
from src.state import PostedState, now_ist, parse_expiry_utc
from src.telegram_client import TelegramClient, format_deal_html

logger = logging.getLogger(__name__)

CUELINKS_PERFORMANCE_URL = "https://developers.cuelinks.com/pub_api/v3/reports/performance"

_HIGH_VALUE_BRANDS: tuple[str, ...] = (
    "plum",
    "iba cosmetics",
    "bella vita",
    "whatsup wellness",
    "personal touch",
    "nykaa",
    "minimalist",
    "derma co",
    "dot & key",
    "mamaearth",
    "beardo",
    "bombay shaving",
    "ustraa",
    "mcaffeine",
    "pilgrim",
    "man matters",
    "healthkart",
    "pharmeasy",
)

_PROMO_BOOST_TERMS: tuple[str, ...] = (
    "b1g1",
    "buy 1 get 1",
    "b2g2",
    "buy 2 get 2",
    "buy 1 get 2",
    "free gift",
    "free full size",
    "free full-size",
)


def score_deal(deal: Deal) -> int:
    """Rank deals for a curated Skincare, Grooming & Fragrance channel."""
    score = deal.discount_percent or 0
    if deal.coupon_code.strip():
        score += 5
    haystack = f"{deal.title} {deal.summary} {deal.store}".lower()
    if any(term in haystack for term in _PROMO_BOOST_TERMS):
        score += 15
    if any(brand in haystack for brand in _HIGH_VALUE_BRANDS):
        score += 12
    return score


@dataclass
class PostedResult:
    deal: Deal
    final_url: str
    message_html: str
    status: str  # "dry_run" | "posted" | "failed"
    error: str | None = None
    image_url: str = ""


@dataclass
class RunSummary:
    fetched_count: int = 0
    new_count: int = 0
    posted: list[PostedResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    skipped_reason: str = ""  # "quiet_hours" | "daily_cap" | ""
    fuzzy_skipped: int = 0
    unaffiliated_skipped: int = 0
    admin_alerts_sent: int = 0
    weekly_report_sent: bool = False
    expired_marked: int = 0


def _expired_reply_markup(settings: Settings) -> dict[str, Any]:
    """Replace affiliate CTA with public channel link, or remove button cleanly (Telegram forbids empty URLs)."""
    chat_id = settings.telegram_chat_id.strip()
    if chat_id.startswith("@"):
        return {
            "inline_keyboard": [
                [{"text": "Offer Ended — Check Latest Deals", "url": f"https://t.me/{chat_id.lstrip('@')}"}]
            ]
        }
    return {"inline_keyboard": []}


def expire_old_posts(
    state: PostedState,
    tg: TelegramClient,
    settings: Settings,
    *,
    now_utc: datetime,
    warnings: list[str] | None = None,
) -> int:
    """Mark past-end_date Telegram posts as ❌ [EXPIRED] and swap/remove affiliate buttons."""
    marked = 0
    markup = _expired_reply_markup(settings)
    prefix = "<b>❌ [EXPIRED]</b>\n"

    for entry in state.posted:
        if entry.expired or entry.message_id is None or not entry.end_date:
            continue
        expiry_utc = parse_expiry_utc(entry.end_date)
        if expiry_utc is None or now_utc <= expiry_utc:
            continue
        chat_id = entry.chat_id or settings.telegram_chat_id
        if not chat_id:
            continue

        base_html = entry.message_html or f"<b>{html.escape(entry.title)}</b>"
        if "[EXPIRED]" in base_html:
            updated_html = base_html
        else:
            limit = 1024 if entry.is_photo else 4096
            updated_html = prefix + base_html
            if len(updated_html) > limit:
                updated_html = updated_html[: limit - 1].rstrip()

        try:
            if entry.is_photo:
                tg.edit_message_caption(chat_id, entry.message_id, updated_html, reply_markup=markup)
            else:
                tg.edit_message_text(chat_id, entry.message_id, updated_html, reply_markup=markup)
            entry.expired = True
            entry.message_html = updated_html
            marked += 1
        except Exception as exc:
            err_l = str(exc).lower()
            if any(
                token in err_l
                for token in (
                    "message is not modified",
                    "message to edit not found",
                    "message can't be edited",
                    "message_id_invalid",
                )
            ):
                entry.expired = True
                marked += 1
            else:
                msg = f"Expiry edit failed for msg {entry.message_id}: {exc}"
                logger.warning(msg)
                if warnings is not None:
                    warnings.append(msg)
    return marked


def _parse_hhmm(raw: str) -> tuple[int, int] | None:
    parts = (raw or "").strip().split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h, m


def is_in_quiet_hours(dt_ist: datetime, start_hhmm: str, end_hhmm: str) -> bool:
    """Return True if `dt_ist` falls inside `[start_hhmm, end_hhmm)` (supports overnight wrap)."""
    start_p = _parse_hhmm(start_hhmm)
    end_p = _parse_hhmm(end_hhmm)
    if start_p is None or end_p is None:
        return False
    cur = dt_ist.hour * 60 + dt_ist.minute
    start = start_p[0] * 60 + start_p[1]
    end = end_p[0] * 60 + end_p[1]
    if start == end:
        return False
    if start < end:
        return start <= cur < end
    return cur >= start or cur < end


def _fetch_cuelinks_weekly_report(
    api_key: str,
    *,
    end_date_ist: datetime,
    http_client: httpx.Client | None = None,
) -> str | None:
    """Fetch last 7 days performance summary from Cuelinks V3 (requires `read:reports`)."""
    start_str = (end_date_ist - timedelta(days=7)).strftime("%Y-%m-%d")
    end_str = (end_date_ist - timedelta(days=1)).strftime("%Y-%m-%d")
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        resp = client.get(
            CUELINKS_PERFORMANCE_URL,
            params={"start_date": start_str, "end_date": end_str},
            headers={
                "User-Agent": USER_AGENT,
                "Authorization": f"Token {api_key.strip()}",
            },
        )
        if resp.status_code != 200:
            logger.info("Cuelinks weekly report skipped (HTTP %s).", resp.status_code)
            return None
        payload = resp.json()
    except Exception as exc:
        logger.warning("Cuelinks weekly report failed: %s", exc)
        return None
    finally:
        if own_client:
            client.close()

    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    rows: list[dict[str, Any]] = []
    if isinstance(data, dict):
        rows = [data]
        # Some report endpoints wrap summary inside nested dict keys
        if "summary" in data and isinstance(data["summary"], dict):
            rows = [data["summary"]]
    elif isinstance(data, list):
        rows = [r for r in data if isinstance(r, dict)]

    clicks = 0
    sales = 0
    earnings = 0.0
    for row in rows:
        for ck in ("clicks", "total_clicks", "click_count"):
            if row.get(ck) is not None:
                try:
                    clicks += int(float(row[ck]))
                    break
                except (TypeError, ValueError):
                    pass
        for sk in ("transactions", "sales", "conversions", "total_transactions"):
            if row.get(sk) is not None:
                try:
                    sales += int(float(row[sk]))
                    break
                except (TypeError, ValueError):
                    pass
        for ek in ("commission", "user_commission", "earnings", "total_commission", "payout", "revenue"):
            if row.get(ek) is not None:
                try:
                    earnings += float(row[ek])
                    break
                except (TypeError, ValueError):
                    pass

    return (
        f"<b>📊 Weekly Cuelinks Report ({start_str} → {end_str})</b>\n"
        f"👆 Clicks: <b>{clicks}</b>\n"
        f"🛒 Sales/Transactions: <b>{sales}</b>\n"
        f"💰 Commission: <b>₹{earnings:,.2f}</b>"
    )


def _should_send_weekly_report(dt_ist: datetime, last_sent_ist: str) -> bool:
    today_str = dt_ist.strftime("%Y-%m-%d")
    if last_sent_ist == today_str:
        return False
    if not last_sent_ist:
        return dt_ist.weekday() == 6  # Sunday IST
    try:
        last_dt = datetime.strptime(last_sent_ist, "%Y-%m-%d")
        return (dt_ist.replace(tzinfo=None) - last_dt).days >= 7 and dt_ist.weekday() == 6
    except ValueError:
        return dt_ist.weekday() == 6


def _polish_with_gemini(deal: Deal, settings: Settings) -> str:
    if not settings.enable_gemini_polish or not settings.gemini_api_key:
        return ""
    try:
        from google import genai  # type: ignore[import-untyped]
        from google.genai import types  # type: ignore[import-untyped]

        client = genai.Client(
            api_key=settings.gemini_api_key,
            http_options=types.HttpOptions(timeout=20000),
        )
        prompt = (
            "Write ONE crisp, honest, hype-free sentence (max 140 chars) summarizing why this deal is worth checking out. "
            "No hashtags, no emojis, no quotes.\n"
            f"Title: {deal.title}\n"
            f"Price: {deal.price_text} | Original: {deal.original_price_text} | Discount: {deal.discount_percent}%\n"
            f"Details: {deal.summary}"
        )
        models = [settings.gemini_model]
        if settings.gemini_fallback_model and settings.gemini_fallback_model != settings.gemini_model:
            models.append(settings.gemini_fallback_model)
        for model_name in models:
            try:
                resp = client.models.generate_content(model=model_name, contents=prompt)
                txt = (getattr(resp, "text", None) or "").strip()
                if txt:
                    return txt[:180]
            except Exception as exc:
                logger.warning("Gemini polish failed on %s: %s", model_name, exc)
    except Exception as exc:
        logger.warning("Gemini polish skipped: %s", exc)
    return ""


def run_deal_bot(
    settings: Settings,
    *,
    dry_run: bool = False,
    http_client: httpx.Client | None = None,
    telegram_client: TelegramClient | None = None,
    now_utc: datetime | None = None,
    ignore_schedule: bool = False,
) -> RunSummary:
    """Fetch feeds, filter, dedupe, convert affiliate links, and post to Telegram."""
    summary = RunSummary()
    ref_utc = now_utc or datetime.now(timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=timezone.utc)
    dt_ist = now_ist(ref_utc)
    today_ist = dt_ist.strftime("%Y-%m-%d")

    bot_cfg = settings.app.bot
    state = PostedState.load(settings.state_file)
    state_dirty = False

    # Optional weekly earnings DM runs even on quiet/capped cycles if Sunday IST
    tg: TelegramClient | None = telegram_client
    owns_tg = False

    def _ensure_tg() -> TelegramClient | None:
        nonlocal tg, owns_tg
        if tg is not None:
            return tg
        if not settings.telegram_bot_token:
            return None
        tg = TelegramClient(settings.telegram_bot_token, http_client=http_client)
        owns_tg = True
        return tg

    try:
        if not dry_run and any(
            not e.expired and e.message_id is not None and e.end_date for e in state.posted
        ):
            client_tg = _ensure_tg()
            if client_tg is not None:
                expired_count = expire_old_posts(
                    state,
                    client_tg,
                    settings,
                    now_utc=ref_utc,
                    warnings=summary.warnings,
                )
                if expired_count:
                    summary.expired_marked = expired_count
                    state_dirty = True

        if (
            not dry_run
            and bot_cfg.weekly_report_enabled
            and settings.admin_chat_id
            and settings.cuelinks_api_key
            and _should_send_weekly_report(dt_ist, state.last_weekly_report_ist)
        ):
            report_html = _fetch_cuelinks_weekly_report(
                settings.cuelinks_api_key,
                end_date_ist=dt_ist,
                http_client=http_client,
            )
            client_tg = _ensure_tg()
            if report_html and client_tg is not None:
                try:
                    if settings.telegram_chat_id:
                        try:
                            subs = client_tg.get_chat_member_count(settings.telegram_chat_id)
                            report_html += f"\n👥 Channel Subscribers: <b>{subs:,}</b>"
                        except Exception as sub_exc:
                            logger.debug("Subscriber count lookup skipped: %s", sub_exc)
                    client_tg.send_message(settings.admin_chat_id, report_html)
                    state.last_weekly_report_ist = today_ist
                    state_dirty = True
                    summary.weekly_report_sent = True
                except Exception as exc:
                    summary.warnings.append(f"Weekly report DM failed: {exc}")

        if not dry_run and not ignore_schedule:
            if bot_cfg.quiet_hours_enabled and is_in_quiet_hours(
                dt_ist, bot_cfg.quiet_hours_start, bot_cfg.quiet_hours_end
            ):
                summary.skipped_reason = "quiet_hours"
                if state_dirty:
                    state.save(settings.state_file, max_items=bot_cfg.max_state_items)
                return summary

            if bot_cfg.max_posts_per_day > 0:
                posted_today = state.count_posted_on_ist_date(today_ist)
                remaining_today = max(0, bot_cfg.max_posts_per_day - posted_today)
                if remaining_today <= 0:
                    summary.skipped_reason = "daily_cap"
                    if state_dirty:
                        state.save(settings.state_file, max_items=bot_cfg.max_state_items)
                    return summary
            else:
                remaining_today = None
        else:
            remaining_today = None

        deals, feed_warnings, feed_errors = fetch_all_deals_detailed(
            settings.app.feeds,
            bot_cfg,
            http_client=http_client,
            cuelinks_api_key=settings.cuelinks_api_key,
        )
        summary.fetched_count = len(deals)
        summary.warnings.extend(feed_warnings)

        # Update consecutive failure counters & send throttled admin DM alert if enabled
        if not dry_run:
            for feed_name, err_msg in feed_errors.items():
                should_alert = state.record_feed_result(
                    feed_name,
                    failed=(err_msg is not None),
                    alert_threshold=max(1, bot_cfg.alert_after_failures),
                )
                state_dirty = True
                if should_alert and settings.admin_chat_id:
                    client_tg = _ensure_tg()
                    if client_tg is not None:
                        try:
                            client_tg.send_message(
                                settings.admin_chat_id,
                                f"<b>⚠️ Deal Bot Feed Alert</b>\n"
                                f"Feed <b>{html.escape(feed_name)}</b> failed "
                                f"{state.feed_failures.get(feed_name, 0)} times in a row.\n"
                                f"Last error: <code>{html.escape((err_msg or '')[:250])}</code>",
                            )
                            summary.admin_alerts_sent += 1
                        except Exception as exc:
                            summary.warnings.append(f"Admin alert DM failed: {exc}")

        fresh: list[Deal] = []
        for deal in deals:
            if state.seen(deal.deal_id):
                continue
            if state.is_fuzzy_duplicate(
                deal.title,
                within_days=max(0, bot_cfg.fuzzy_dedupe_days),
                now_utc=ref_utc,
            ):
                summary.fuzzy_skipped += 1
                continue
            fresh.append(deal)

        summary.new_count = len(fresh)
        fresh.sort(key=score_deal, reverse=True)

        batch_limit = max(1, bot_cfg.max_posts_per_run)
        if remaining_today is not None:
            batch_limit = min(batch_limit, remaining_today)

        if not fresh:
            if state_dirty:
                state.save(settings.state_file, max_items=bot_cfg.max_state_items)
            return summary

        if not dry_run:
            if not settings.telegram_bot_token or not settings.telegram_chat_id:
                raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are required for live posting.")
            tg = _ensure_tg()

        campaign_image_cache: dict[int, str] = {}
        processed_count = 0
        for deal in fresh:
            if processed_count >= batch_limit:
                break

            if deal.already_monetized:
                final_url = deal.url
                affiliated: bool | None = True
            else:
                aff_res = convert_affiliate_link_checked(deal.url, settings, http_client=http_client)
                final_url = aff_res.url
                affiliated = aff_res.affiliated

            if bot_cfg.skip_unaffiliated and affiliated is False:
                summary.unaffiliated_skipped += 1
                summary.warnings.append(f"Skipped unaffiliated URL (affiliated=false): {deal.title[:50]}")
                continue

            image_url = ""
            if bot_cfg.include_images:
                image_url = resolve_deal_image(
                    deal,
                    page_url=deal.url,
                    cuelinks_api_key=settings.cuelinks_api_key,
                    campaign_image_cache=campaign_image_cache,
                    http_client=http_client,
                )

            note = _polish_with_gemini(deal, settings) if settings.enable_gemini_polish else ""
            msg_html = format_deal_html(
                deal,
                button_text=bot_cfg.button_text,
                footer=bot_cfg.footer,
                custom_note=note,
                include_hashtags=bot_cfg.include_hashtags,
                max_length=1024 if image_url else 4096,
            )

            processed_count += 1
            if dry_run:
                summary.posted.append(
                    PostedResult(
                        deal=deal,
                        final_url=final_url,
                        message_html=msg_html,
                        status="dry_run",
                        image_url=image_url,
                    )
                )
                continue

            assert tg is not None
            try:
                btn_text = bot_cfg.button_text or "Open Deal"
                share_kwargs: dict[str, str | None] = {}
                if bot_cfg.share_button_enabled:
                    disc_txt = f" ({deal.discount_percent}% OFF)" if deal.discount_percent else ""
                    chat_id_clean = settings.telegram_chat_id.strip()
                    if chat_id_clean.startswith("@"):
                        channel_handle = chat_id_clean
                        share_target = f"https://t.me/{channel_handle.lstrip('@')}"
                        share_msg = f"{deal.title}{disc_txt} — Live daily deals on {channel_handle}"
                    else:
                        share_target = final_url
                        share_msg = f"Check out this deal: {deal.title}{disc_txt}"
                    share_kwargs = {
                        "share_url": share_target,
                        "share_text": share_msg,
                        "share_button_text": bot_cfg.share_button_text or "📤 Share Deal",
                    }

                tg_resp: dict[str, Any] = {}
                used_photo = False
                if image_url:
                    try:
                        tg_resp = tg.send_photo(
                            settings.telegram_chat_id,
                            image_url,
                            msg_html,
                            button_text=btn_text,
                            button_url=final_url,
                            **share_kwargs,  # type: ignore[arg-type]
                        )
                        used_photo = True
                    except Exception as photo_exc:
                        logger.warning(
                            "Photo send failed for '%s' (%s); falling back to text message.",
                            deal.title,
                            photo_exc,
                        )
                        summary.warnings.append(f"Image skipped for '{deal.title[:45]}': {photo_exc}")
                        image_url = ""
                        tg_resp = tg.send_message(
                            settings.telegram_chat_id,
                            msg_html,
                            button_text=btn_text,
                            button_url=final_url,
                            **share_kwargs,  # type: ignore[arg-type]
                        )
                else:
                    tg_resp = tg.send_message(
                        settings.telegram_chat_id,
                        msg_html,
                        button_text=btn_text,
                        button_url=final_url,
                        **share_kwargs,  # type: ignore[arg-type]
                    )

                msg_id_raw = tg_resp.get("message_id") if isinstance(tg_resp, dict) else None
                msg_id = (
                    int(msg_id_raw)
                    if isinstance(msg_id_raw, int)
                    or (isinstance(msg_id_raw, str) and msg_id_raw.isdigit())
                    else None
                )
                state.mark_posted(
                    deal.deal_id,
                    deal.title,
                    final_url,
                    now_utc=ref_utc,
                    message_id=msg_id,
                    chat_id=settings.telegram_chat_id,
                    end_date=deal.end_date,
                    is_photo=used_photo,
                    message_html=msg_html,
                )
                state_dirty = True
                state.save(settings.state_file, max_items=bot_cfg.max_state_items)
                summary.posted.append(
                    PostedResult(
                        deal=deal,
                        final_url=final_url,
                        message_html=msg_html,
                        status="posted",
                        image_url=image_url,
                    )
                )
            except Exception as exc:
                logger.exception("Failed posting deal %s", deal.title)
                summary.posted.append(
                    PostedResult(
                        deal=deal,
                        final_url=final_url,
                        message_html=msg_html,
                        status="failed",
                        error=str(exc),
                        image_url=image_url,
                    )
                )

        if state_dirty:
            state.save(settings.state_file, max_items=bot_cfg.max_state_items)
    finally:
        if owns_tg and tg is not None:
            tg.close()

    return summary

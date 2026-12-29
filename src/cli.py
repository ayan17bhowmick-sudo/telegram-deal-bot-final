from __future__ import annotations

import argparse
import logging
import sys

from src.bot import run_deal_bot
from src.config import FeedSource, load_settings
from src.feeds import fetch_feed
from src.telegram_client import TelegramClient


def _print_summary(summary) -> None:
    if summary.skipped_reason == "quiet_hours":
        print("Paused: currently inside IST Quiet Hours. No posts sent.")
    elif summary.skipped_reason == "daily_cap":
        print("Paused: daily post cap already reached for today (IST). No posts sent.")
    else:
        extras: list[str] = []
        if summary.fuzzy_skipped:
            extras.append(f"Fuzzy dupes skipped: {summary.fuzzy_skipped}")
        if summary.unaffiliated_skipped:
            extras.append(f"Unaffiliated skipped: {summary.unaffiliated_skipped}")
        extra_str = (" | " + " | ".join(extras)) if extras else ""
        print(f"Fetched matching deals: {summary.fetched_count} | New unseen: {summary.new_count}{extra_str}")
    if summary.weekly_report_sent:
        print("Sent weekly Cuelinks performance report DM to ADMIN_CHAT_ID.")
    if summary.admin_alerts_sent:
        print(f"Sent {summary.admin_alerts_sent} feed alert DM(s) to ADMIN_CHAT_ID.")
    if getattr(summary, "expired_marked", 0):
        print(f"Marked {summary.expired_marked} expired post(s) with ❌ [EXPIRED].")
    for w in summary.warnings:
        print(f"WARN: {w}")
    for idx, res in enumerate(summary.posted, start=1):
        disc = f" ({res.deal.discount_percent}% OFF)" if res.deal.discount_percent else ""
        print(f"\n[{idx}] {res.status.upper()}: {res.deal.title}{disc}")
        if res.deal.price_text:
            print(f"    Price: {res.deal.price_text}")
        if res.deal.coupon_code:
            print(f"    Code : {res.deal.coupon_code}")
        print(f"    URL  : {res.final_url}")
        if res.image_url:
            print(f"    Image: {res.image_url}")
        if res.error:
            print(f"    ERROR: {res.error}")


def cmd_dry_run(_: argparse.Namespace) -> int:
    settings = load_settings()
    summary = run_deal_bot(settings, dry_run=True)
    _print_summary(summary)
    return 0


def cmd_run(_: argparse.Namespace) -> int:
    settings = load_settings()
    summary = run_deal_bot(settings, dry_run=False)
    _print_summary(summary)
    failed = [p for p in summary.posted if p.status == "failed"]
    return 1 if failed else 0


def cmd_test_telegram(args: argparse.Namespace) -> int:
    settings = load_settings()
    if not settings.telegram_bot_token:
        print("TELEGRAM_BOT_TOKEN is missing in .env", file=sys.stderr)
        return 1
    with TelegramClient(settings.telegram_bot_token) as tg:
        me = tg.get_me()
        print(f"Connected bot: @{me.get('username')} ({me.get('first_name')})")
        if args.send and settings.telegram_chat_id:
            tg.send_message(
                settings.telegram_chat_id,
                f"<b>✅ {settings.app.bot.channel_title} is live!</b>\n"
                "Your automated Telegram Deal Bot connected successfully.",
            )
            print(f"Sent test message to {settings.telegram_chat_id}")
    return 0


def cmd_test_feed(args: argparse.Namespace) -> int:
    settings = load_settings()
    src = FeedSource(name="Test", url=args.url, type=args.type, enabled=True)
    deals = fetch_feed(src, cuelinks_api_key=settings.cuelinks_api_key)
    print(f"Fetched {len(deals)} deal(s) from {args.url}:")
    for d in deals[:10]:
        disc = f" [{d.discount_percent}% OFF]" if d.discount_percent else ""
        price = f" {d.price_text}" if d.price_text else ""
        print(f"  - {d.title}{price}{disc}\n    {d.url}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="telegram-deal-bot",
        description="Automated $0 Telegram Affiliate Deal & Price-Drop Bot",
    )
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("dry-run", help="Preview matching deals without posting").set_defaults(func=cmd_dry_run)
    sub.add_parser("run", help="Fetch new deals and post to Telegram").set_defaults(func=cmd_run)

    p_tg = sub.add_parser("test-telegram", help="Verify bot token (optionally send test message)")
    p_tg.add_argument("--send", action="store_true", help="Send a hello message to TELEGRAM_CHAT_ID")
    p_tg.set_defaults(func=cmd_test_telegram)

    p_feed = sub.add_parser("test-feed", help="Test an RSS/CheapShark/JSON/Cuelinks offers feed URL")
    p_feed.add_argument("url")
    p_feed.add_argument("--type", choices=["rss", "cheapshark", "json", "cuelinks_offers"], default="rss")
    p_feed.set_defaults(func=cmd_test_feed)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from src.affiliate import convert_affiliate_link
from src.bot import run_deal_bot
from src.config import AppConfig, BotConfig, FeedSource, Settings, load_settings, save_app_config, save_env_values
from src.feeds import fetch_all_deals, filter_deals
from src.state import PostedState
from src.telegram_client import TelegramClient, format_deal_html


def _make_settings(tmp_path: Path, **overrides) -> Settings:
    defaults = dict(
        project_root=tmp_path,
        telegram_bot_token="123:TESTTOKEN",
        telegram_chat_id="@mydeals",
        affiliate_mode="none",
        app=AppConfig(
            bot=BotConfig(state_path="state/posted_deals.json", max_posts_per_run=5),
            feeds=[],
        ),
    )
    defaults.update(overrides)
    return Settings(**defaults)


def test_save_and_load_env_and_yaml(tmp_path: Path) -> None:
    env_path = tmp_path / ".env"
    save_env_values(
        env_path,
        {
            "TELEGRAM_BOT_TOKEN": "999:ABC",
            "TELEGRAM_CHAT_ID": "@testchan",
            "AFFILIATE_MODE": "amazon_tag",
            "AMAZON_IN_TAG": "mytag-21",
        },
    )
    cfg = AppConfig(
        bot=BotConfig(channel_title="Bike Deals", min_discount_percent=25, include_keywords=["helmet"]),
        feeds=[FeedSource(name="Test RSS", url="https://example.com/rss", type="rss", enabled=True)],
    )
    save_app_config(tmp_path / "config.yaml", cfg)

    loaded = load_settings(project_root=tmp_path)
    assert loaded.telegram_bot_token == "999:ABC"
    assert loaded.affiliate_mode == "amazon_tag"
    assert loaded.amazon_in_tag == "mytag-21"
    assert loaded.app.bot.min_discount_percent == 25
    assert loaded.app.feeds[0].name == "Test RSS"


def test_affiliate_conversion_modes(tmp_path: Path) -> None:
    amz_settings = _make_settings(tmp_path, affiliate_mode="amazon_tag", amazon_in_tag="bike-21")
    out_amz = convert_affiliate_link("https://www.amazon.in/dp/B0123456?ref=abc", amz_settings)
    assert "tag=bike-21" in out_amz
    assert "ref=abc" in out_amz
    # Non-Amazon URLs remain untouched
    assert convert_affiliate_link("https://www.flipkart.com/item", amz_settings) == "https://www.flipkart.com/item"

    tpl_settings = _make_settings(
        tmp_path,
        affiliate_mode="template",
        affiliate_url_template="https://links.example/?url={url}",
    )
    out_tpl = convert_affiliate_link("https://www.flipkart.com/bike?id=7", tpl_settings)
    assert out_tpl.startswith("https://links.example/?url=https%3A%2F%2Fwww.flipkart.com")

    def cue_handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["Authorization"] == "Token cue-secret"
        assert json.loads(req.content.decode())["url"] == "https://www.flipkart.com/helmet"
        return httpx.Response(200, json={"affiliate_url": "https://linksredirect.com/?pub=1&go=helmet"})

    cue_settings = _make_settings(tmp_path, affiliate_mode="cuelinks", cuelinks_api_key="cue-secret")
    with httpx.Client(transport=httpx.MockTransport(cue_handler)) as mock_http:
        out_cue = convert_affiliate_link("https://www.flipkart.com/helmet", cue_settings, http_client=mock_http)
    assert out_cue == "https://linksredirect.com/?pub=1&go=helmet"


def test_rss_and_cheapshark_fetching_and_filtering() -> None:
    sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Deals</title>
      <item>
        <title>Studds Helmet 40% Off at ₹999</title>
        <link>https://www.amazon.in/dp/HELMET1</link>
        <description>Save big on motorcycle helmet</description>
      </item>
      <item>
        <title>Expired Phone Case 50% Off</title>
        <link>https://www.amazon.in/dp/CASE1</link>
        <description>expired deal</description>
      </item>
    </channel></rss>"""

    sample_cs = [
        {
            "dealID": "GAME123",
            "title": "Forza Horizon 5",
            "salePrice": "19.99",
            "normalPrice": "59.99",
            "savings": "66.68",
            "metacriticScore": "92",
        }
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        if "cheapshark" in str(req.url):
            return httpx.Response(200, json=sample_cs)
        return httpx.Response(200, text=sample_rss)

    sources = [
        FeedSource(name="India RSS", url="https://feeds.example/india.xml", type="rss", enabled=True),
        FeedSource(name="CheapShark", url="https://www.cheapshark.com/api/1.0/deals", type="cheapshark", enabled=True),
    ]
    bot_cfg = BotConfig(min_discount_percent=30, exclude_keywords=["expired"])
    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        deals, warnings = fetch_all_deals(sources, bot_cfg, http_client=mock_http)

    assert warnings == []
    assert len(deals) == 2
    assert deals[0].discount_percent == 40
    assert "₹999" in deals[0].price_text
    assert deals[1].deal_id == "cs_GAME123"
    assert deals[1].discount_percent == 67


def test_bot_posts_dedupes_and_escapes_html(tmp_path: Path) -> None:
    sample_rss = """<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Deals</title>
      <item>
        <title>Dashcam &lt;4K&gt; 55% Off at ₹2,499</title>
        <link>https://www.amazon.in/dp/DASHCAM</link>
        <description>Great car dashcam</description>
      </item>
    </channel></rss>"""

    sent_messages: list[dict] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if "api.telegram.org" in str(req.url):
            payload = json.loads(req.content.decode())
            sent_messages.append(payload)
            return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})
        return httpx.Response(200, text=sample_rss)

    settings = _make_settings(
        tmp_path,
        affiliate_mode="amazon_tag",
        amazon_in_tag="car-21",
        app=AppConfig(
            bot=BotConfig(state_path="state/posted_deals.json", max_posts_per_run=5),
            feeds=[FeedSource(name="Car RSS", url="https://feeds.example/car.xml", type="rss", enabled=True)],
        ),
    )

    with httpx.Client(transport=httpx.MockTransport(handler)) as mock_http:
        tg = TelegramClient("123:TEST", http_client=mock_http)
        first = run_deal_bot(settings, dry_run=False, http_client=mock_http, telegram_client=tg)
        second = run_deal_bot(settings, dry_run=False, http_client=mock_http, telegram_client=tg)

    assert len(first.posted) == 1
    assert first.posted[0].status == "posted"
    assert len(sent_messages) == 1
    assert "Dashcam 55% Off at ₹2,499" in sent_messages[0]["text"]
    assert "tag=car-21" in sent_messages[0]["reply_markup"]["inline_keyboard"][0][0]["url"]

    # Direct formatter escaping test for angle brackets in titles
    raw_deal = first.posted[0].deal
    raw_deal.title = "Bike <PRO> Kit"
    escaped = format_deal_html(raw_deal)
    assert "Bike &lt;PRO&gt; Kit" in escaped

    # Second run skips already-posted deal
    assert second.new_count == 0
    assert second.posted == []
    assert len(sent_messages) == 1

    state = PostedState.load(settings.state_file)
    assert len(state.posted) == 1

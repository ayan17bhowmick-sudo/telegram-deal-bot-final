from __future__ import annotations

import logging
from dataclasses import dataclass
from urllib.parse import parse_qsl, quote_plus, urlencode, urlparse, urlunparse

import httpx

from src.config import Settings

logger = logging.getLogger(__name__)

CUELINKS_CONVERT_URL = "https://developers.cuelinks.com/pub_api/v3/links/convert"


@dataclass
class AffiliateResult:
    url: str
    affiliated: bool | None = None  # None when unknown / not applicable


def _apply_amazon_in_tag(url: str, tag: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if not host.endswith("amazon.in") and not host.endswith("amzn.in"):
        return url
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    params["tag"] = tag
    new_query = urlencode(params)
    return urlunparse(parsed._replace(query=new_query))


def _apply_cuelinks_api_checked(
    url: str,
    api_key: str,
    http_client: httpx.Client | None = None,
) -> AffiliateResult:
    own_client = http_client is None
    client = http_client or httpx.Client(timeout=15.0)
    try:
        resp = client.post(
            CUELINKS_CONVERT_URL,
            headers={
                "Authorization": f"Token {api_key}",
                "Content-Type": "application/json",
            },
            json={"url": url},
        )
        resp.raise_for_status()
        data = resp.json()
        # Official Cuelinks V3 returns `tracking_url` (and `affiliated` boolean) inside envelope or top-level
        nested = data.get("data") if isinstance(data.get("data"), dict) else {}
        affiliated_raw = nested.get("affiliated")
        if affiliated_raw is None:
            affiliated_raw = data.get("affiliated")
        affiliated = affiliated_raw if isinstance(affiliated_raw, bool) else None

        for candidate in (
            nested.get("tracking_url"),
            data.get("tracking_url"),
            nested.get("affiliate_url"),
            data.get("affiliate_url"),
            nested.get("url"),
            data.get("url"),
        ):
            if candidate and isinstance(candidate, str) and candidate.startswith("http"):
                return AffiliateResult(url=candidate, affiliated=affiliated)
        logger.warning("Cuelinks response did not contain affiliate URL: %s", str(data)[:200])
        return AffiliateResult(url=url, affiliated=affiliated)
    except Exception as exc:
        logger.warning("Cuelinks conversion failed for %s (%s); keeping original URL.", url, exc)
        return AffiliateResult(url=url, affiliated=None)
    finally:
        if own_client:
            client.close()


def _apply_template(url: str, template: str) -> str:
    if "{url}" not in template:
        return url
    return template.replace("{url}", quote_plus(url))


def convert_affiliate_link_checked(
    url: str,
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> AffiliateResult:
    """Convert a deal URL and also return Cuelinks' `affiliated` status when known."""
    mode = settings.affiliate_mode
    if mode == "amazon_tag" and settings.amazon_in_tag:
        converted = _apply_amazon_in_tag(url, settings.amazon_in_tag)
        return AffiliateResult(url=converted, affiliated=True if converted != url else None)
    if mode == "cuelinks" and settings.cuelinks_api_key:
        return _apply_cuelinks_api_checked(url, settings.cuelinks_api_key, http_client=http_client)
    if mode == "template" and settings.affiliate_url_template:
        converted = _apply_template(url, settings.affiliate_url_template)
        return AffiliateResult(url=converted, affiliated=True if converted != url else None)
    return AffiliateResult(url=url, affiliated=None)


def convert_affiliate_link(
    url: str,
    settings: Settings,
    http_client: httpx.Client | None = None,
) -> str:
    """Convert a raw deal URL using the configured free affiliate method."""
    return convert_affiliate_link_checked(url, settings, http_client=http_client).url

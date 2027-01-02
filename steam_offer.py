"""Strict Steam promotion identity and free-to-keep deadline helpers."""
import json
import re
import time
from urllib.parse import parse_qs, urlsplit


def steam_product_app_id(url):
    """Only direct HTTPS Steam app links; never interpret a sub/bundle as an app."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "store.steampowered.com"):
            return None
        match = re.fullmatch(r"/app/([1-9][0-9]*)(?:/[^/?#]*)?/?", parsed.path)
        return int(match.group(1)) if match else None
    except ValueError:
        return None


def deadline_seconds(value):
    """Reject booleans, non-integers, and out-of-range Unix timestamps."""
    return value if type(value) is int and 946684800 <= value < 4102444800 else None


def steam_deadline_from_payload(raw, app_id, *, now=None):
    """Read the current app's free-to-keep offer, not a related app or free weekend."""
    now = time.time() if now is None else now
    try:
        payload = json.loads(raw)
        deadlines = set()
        for group in payload.get("rgPayloads", []):
            for item in group.get("rgStoreItems", []):
                if item.get("appid") != app_id:
                    continue
                offer = item.get("best_purchase_option") or {}
                if (offer.get("is_free_to_keep") == 1
                        and offer.get("discount_pct") == 100
                        and offer.get("final_price_in_cents") in ("0", 0)
                        and not offer.get("bundleid")):
                    ends = deadline_seconds(offer.get("free_to_keep_ends"))
                    if ends and ends > now:
                        deadlines.add(ends)
        return deadlines.pop() if len(deadlines) == 1 else None
    except (AttributeError, TypeError, ValueError):
        return None


def steam_offer_key(row):
    """Match only same-region store giveaways with exact, confirmed app identity."""
    if row.get("source") not in ("steam", "itad") or row.get("offerType") != "giveaway":
        return None
    if row.get("voucher"):
        return None
    region = row.get("region")
    if not isinstance(region, str) or not re.fullmatch(r"[A-Za-z]{2}", region):
        return None
    link = row.get("link") or row.get("url")
    direct = steam_product_app_id(link)
    if direct:
        countries = parse_qs(urlsplit(link).query).get("cc", [])
        if any(country.upper() != region.upper() for country in countries):
            return None
    app_id = row.get("appId")
    if type(app_id) is not int or app_id <= 0:
        app_id = None
    # Do not trust a stored appId that contradicts a direct product URL.
    if direct is not None and app_id is not None and direct != app_id:
        return None
    if direct is None:
        if row.get("source") != "itad":
            return None
        # appId on ITAD rows is populated only by validated redirect resolution.
        try:
            parsed = urlsplit(link)
            if parsed.scheme != "https" or parsed.netloc not in ("itad.link", "isthereanydeal.com"):
                return None
        except (TypeError, ValueError):
            return None
    identity = direct or app_id
    return ("app", identity, region.upper(), "giveaway") if identity else None


def offer_deadline(row):
    end = row.get("freeEndAt")
    if type(end) is int and end % 1000 == 0 and end >= 946684800000:
        end = deadline_seconds(end // 1000)
        if end is not None:
            return end
    return deadline_seconds(row.get("expiry"))


def set_steam_deadline(row, ends, source):
    row.update(expiry=ends, freeEndAt=ends * 1000, steamDeadlineSource=source)


def merge_steam_deadline(official, supplemental, *, now=None):
    """Enrich a matched official row. Fresh official time always has priority."""
    now = time.time() if now is None else now
    supplemental_end = offer_deadline(supplemental)
    if not supplemental_end or supplemental_end <= now:
        return
    current = offer_deadline(official)
    # A previously verified live Steam deadline is higher priority than ITAD.
    if current and current > now and (official.get("steamDeadlineSource") or official.get("source")) != "itad":
        return
    source = supplemental.get("steamDeadlineSource") or supplemental.get("source")
    if source in ("steam", "itad"):
        set_steam_deadline(official, supplemental_end, source)


def retain_steam_deadlines(current, previous, *, now=None):
    """When a store metadata fetch misses the deadline, retain a known live one."""
    known = {}
    for row in previous:
        key = steam_offer_key(row)
        if key and offer_deadline(row):
            known[key] = row
    for row in current:
        key = steam_offer_key(row)
        if key in known and not offer_deadline(row):
            merge_steam_deadline(row, known[key], now=now)

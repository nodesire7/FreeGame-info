import asyncio
import json
import time
import unittest

from itad_fetch import redistribute_itad_deals, resolve_steam_offer_ids
from render_html import render_offer
from steam_fetch import _merge_api_data, _extract_app_id_from_url
from steam_offer import steam_deadline_from_payload, set_steam_deadline, retain_steam_deadlines, steam_offer_key
import test_aggregation


NOW = int(time.time())
END = NOW + 86400
LINK = "https://store.steampowered.com/app/222621/The_Holiday_Express/"
TRACK = "https://itad.link/01a28595-6400-702f-9285-a9bdd69b97e1/?app=1rl7p4"
JUMP = "https://isthereanydeal.com/link/01a28595-6400-702f-9285-a9bdd69b97e1/?app=1rl7p4"


def steam(**kwargs):
    return dict(id=LINK, link=LINK, title="The Holiday Express", appId=222621, source="steam",
                region="CN", offerType="giveaway") | kwargs


def deal(**kwargs):
    return dict(title="Train Simulator: The Holiday Express", url=TRACK, appId=222621, store="Steam",
                storeFamily="steam", region="CN", offerType="giveaway", expiry=END, cut=100) | kwargs


def payload(*items):
    return json.dumps({"rgPayloads": [{"rgStoreItems": list(items)}]})


def offer(appid=222621, **kwargs):
    return {"appid": appid, "best_purchase_option": {"is_free_to_keep": 1, "free_to_keep_ends": END,
            "discount_pct": 100, "final_price_in_cents": "0", "bundleid": None} | kwargs}


class SteamOfferTests(unittest.TestCase):
    def merge(self, official, supplemental):
        target = [official.copy()]
        redistribute_itad_deals({"deals": [supplemental], "bundles": []}, steam_data=target)
        return target

    def test_store_payload_exact_app_and_offer(self):
        self.assertEqual(steam_deadline_from_payload(payload(offer(), offer(888, free_to_keep_ends=END+50)), 222621), END)
        for raw in (payload(offer(999)), payload(offer(is_free_to_keep=0)), payload(offer(bundleid=5)),
                    payload(offer(discount_pct=0)), payload(offer(final_price_in_cents="1")),
                    payload(offer(free_to_keep_ends=NOW-1)), payload(offer(free_to_keep_ends="soon")),
                    payload(offer(free_to_keep_ends=True)), payload(offer(), offer(free_to_keep_ends=END+50)),
                    "not json", "[]"):
            self.assertIsNone(steam_deadline_from_payload(raw, 222621))

    def test_one_card_keeps_official_metadata_and_known_deadline(self):
        result = self.merge(steam(), deal())
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "The Holiday Express")
        self.assertEqual(result[0]["link"], LINK)
        self.assertEqual(result[0]["freeEndAt"], END * 1000)
        self.assertEqual(result[0]["steamDeadlineSource"], "itad")
        official = steam()
        set_steam_deadline(official, END+1, "steam")
        patched = self.merge(official, deal())[0]
        self.assertEqual(patched["freeEndAt"], (END+1)*1000)
        self.assertEqual(patched["steamDeadlineSource"], "steam")

    def test_distinct_id_region_type_voucher_and_unresolved_not_merged(self):
        for supplemental in (
            deal(title="The Holiday Express", appId=888),
            deal(region="US"), deal(offerType="subscription"), deal(voucher="FREE"),
            deal(appId=None), deal(url="https://evil.example/app/222621/", appId=222621),
            deal(url="https://store.steampowered.com/sub/222621/"),
            deal(url="https://store.steampowered.com/bundle/222621/"),
            deal(url=LINK+"?cc=us"), deal(url="https://store.steampowered.com/app/999/", appId=222621),
        ):
            self.assertEqual(len(self.merge(steam(), supplemental)), 2)
        self.assertEqual(len(self.merge(steam(offerType="subscription"), deal())), 2)

    def test_missing_bad_or_expired_deadline(self):
        for expiration in (None, "soon", True, 50, NOW-1):
            result = self.merge(steam(), deal(expiry=expiration))
            self.assertEqual(len(result), 1)
            self.assertNotIn("freeEndAt", result[0])
        old = steam()
        set_steam_deadline(old, END, "steam")
        fresh = steam()
        retain_steam_deadlines([fresh], [old])
        self.assertEqual(fresh["freeEndAt"], END * 1000)
        other = steam(region="US")
        retain_steam_deadlines([other], [old])
        self.assertNotIn("freeEndAt", other)

    def test_dlc_card_and_countdown(self):
        row = _merge_api_data(steam(), {"productType": "dlc", "requiredBaseGame": "Train Simulator Classic"})
        set_steam_deadline(row, END, "steam")
        html = render_offer(row, "steam")
        self.assertIn("DLC", html)
        self.assertIn("Train Simulator Classic", html)
        self.assertIn(f'data-countdown-target="{END*1000}"', html)

    def test_redirect_validation_does_not_fetch_untrusted_hosts(self):
        class Response:
            def __init__(self, location, status=302):
                self.status = status
                self.headers = {"Location": location}
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                pass
        class Session:
            def __init__(self, mapping):
                self.mapping = mapping; self.calls = []
            def get(self, url, **kwargs):
                self.calls.append(url)
                self.assert_no_redirect = not kwargs["allow_redirects"]
                return Response(self.mapping[url])
        self.assertEqual(_extract_app_id_from_url(LINK), 222621)
        self.assertIsNone(_extract_app_id_from_url("https://evil.example/app/222621/"))
        row = deal(appId=None)
        session = Session({TRACK: JUMP, JUMP: LINK})
        asyncio.run(resolve_steam_offer_ids([row], session))
        self.assertEqual(session.calls, [TRACK, JUMP])
        self.assertTrue(session.assert_no_redirect)
        self.assertEqual(row["appId"], 222621)
        self.assertEqual(row["url"], TRACK)
        for destination in ("https://evil.example/app/222621/", "https://store.steampowered.com/sub/222621/", LINK+"?cc=us"):
            row = deal(appId=None)
            session = Session({TRACK: destination})
            asyncio.run(resolve_steam_offer_ids([row], session))
            self.assertEqual(session.calls, [TRACK])
            self.assertIsNone(row["appId"])

    def test_entrypoint_and_outage(self):
        harness = test_aggregation.AggregationTests()
        fresh = harness.collect({}, steam=[steam()],
            itad={"deals": [deal()], "bundles": []})
        self.assertEqual(len(fresh["steam"]), 1)
        self.assertEqual(fresh["steam"][0]["freeEndAt"], END * 1000)
        outage = {"deals": [], "bundles": [], "errors": {"deals": "offline"}}
        second = harness.collect(fresh, steam=[steam()], itad=outage)
        self.assertEqual(len(second["steam"]), 1)
        self.assertEqual(second["steam"][0]["freeEndAt"], END*1000)

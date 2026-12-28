import unittest

import main
from epic_fetch import _build_link
from render_html import render_html, render_offer


class EpicTeaserTests(unittest.TestCase):
    def test_placeholder_falls_back_to_first_valid_mapping(self):
        self.assertEqual(
            _build_link({"productSlug": "[]", "catalogNs": {"mappings": [
                None, {"pageSlug": "[]"}, {"pageSlug": "revealed-game"},
            ]}}),
            "https://store.epicgames.com/zh-CN/p/revealed-game",
        )
        for invalid in ("[]", "%5B%5D", [], ["fake"], "https://example.com", "bad/path"):
            with self.subTest(invalid=invalid):
                self.assertEqual(_build_link({"productSlug": invalid}), "")

    def test_snapshot_and_full_homepage_keep_countdown_without_claim(self):
        teaser = {"title": "Mystery Game", "status": "UPCOMING", "source": "epic",
                  "link": "https://store.epicgames.com/zh-CN/p/[]", "freeStartAt": 1797523200000}
        epic = main._epic_groups({"now": [], "upcoming": [teaser]})
        self.assertEqual(epic["upcoming"][0]["link"], "")
        homepage = render_html({"epic": epic}, "epic-freebies.html.template")
        self.assertIn("待揭晓", homepage)
        self.assertIn('data-countdown-target="1797523200000"', homepage)
        self.assertIn("Mystery Game", homepage)
        self.assertNotIn("/p/[]", homepage)
        raw_card = render_offer(teaser, "epic_upcoming")
        self.assertNotIn('class="store-link"', raw_card)

    def test_valid_link_has_claim_button_only_after_opening(self):
        link = "https://store.epicgames.com/zh-CN/p/revealed-game"
        game = {"title": "Revealed Game", "link": link}
        upcoming = render_offer(game, "epic_upcoming")
        active = render_offer(game, "epic_now")
        self.assertIn("查看商店", upcoming)
        self.assertNotIn("去 Epic 领取", upcoming)
        self.assertIn("去 Epic 领取", active)
        self.assertIn(link, active)

    def test_holiday_placeholder_and_real_mapping(self):
        placeholder = "holidaysale-mysterygame13-2026"
        self.assertEqual(_build_link({"productSlug": placeholder}), "")
        self.assertEqual(_build_link({"productSlug": placeholder, "catalogNs": {
            "mappings": [{"pageSlug": "revealed-game"}]}}),
            "https://store.epicgames.com/zh-CN/p/revealed-game")
        self.assertEqual(_build_link({"productSlug": "mystery-game-adventure"}),
            "https://store.epicgames.com/zh-CN/p/mystery-game-adventure")

    def test_holiday_teaser_cleans_cached_snapshot_homepage_and_feed(self):
        import tempfile
        from pathlib import Path
        from xml.etree import ElementTree
        link = "https://store.epicgames.com/zh-CN/p/holidaysale-mysterygame13-2026"
        teaser = {"title": "Mystery Game 13 - Holiday Sale 2026", "status": "UPCOMING",
                  "source": "epic", "link": link, "publisher": "Epic Dev Test Account",
                  "creator": "Epic Dev Test Account", "freeStartAt": 1798473600000,
                  "freeEndAt": 1798560000000}
        real = {"title": "Revealed", "source": "epic", "status": "ACTIVE",
                "link": "https://store.epicgames.com/zh-CN/p/revealed-game",
                "publisher": "Independent Publisher", "creator": "Studio"}
        itad = {"title": "ITAD game", "source": "itad", "link": "https://itad.link/example"}
        snapshot = {"epic": {"now": [real, itad], "upcoming": [teaser]},
                    "fetchedAt": "2026-12-28T07:36:50+08:00"}
        groups = main._epic_groups(snapshot["epic"])
        clean = groups["upcoming"][0]
        self.assertEqual(clean["link"], "")
        self.assertEqual(clean["publisher"], "")
        self.assertEqual(clean["creator"], "")
        self.assertEqual(clean["freeStartAt"], teaser["freeStartAt"])
        self.assertEqual(clean["freeEndAt"], teaser["freeEndAt"])
        self.assertEqual(groups["now"], [real, itad])
        self.assertEqual(teaser["link"], link)
        homepage = render_html(snapshot, "epic-freebies.html.template")
        self.assertIn("待揭晓", homepage)
        self.assertIn('data-countdown-target="1798473600000"', homepage)
        self.assertNotIn(link, homepage)
        self.assertNotIn("Epic Dev Test Account", homepage)
        self.assertIn(real["link"], homepage)
        self.assertIn(itad["link"], homepage)
        self.assertIn(real["publisher"], homepage)
        with tempfile.TemporaryDirectory() as output:
            main.generate_feed(snapshot, output)
            items = ElementTree.parse(Path(output) / "feed.xml").findall(".//item")
            self.assertEqual({item.findtext("link") for item in items}, {real["link"], itad["link"]})

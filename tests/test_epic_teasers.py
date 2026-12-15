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

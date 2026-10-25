import importlib.util
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch


MODULE_PATH = Path(__file__).parents[1] / "outputs" / "ow2_twitch_drops_monitor.py"
SPEC = importlib.util.spec_from_file_location("ow2_twitch_drops_monitor", MODULE_PATH)
monitor = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)


class NotificationSignatureTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(monitor, 'monitor_today', return_value=date(2026, 10, 18))
        clock.start()
        self.addCleanup(clock.stop)

    def campaign(self, *, end: str, remaining: str = "") -> dict:
        return {
            "title": "OW BlizzCon Day 2",
            "url": "https://www.twitch.tv/directory/category/overwatch-2",
            "start": "September 13, 2026",
            "end": end,
            "remaining": remaining,
            "rewards": ["BlizzCon Day 2 Drop 1", "BlizzCon Day 2 Drop 2"],
        }

    def test_relative_end_countdown_does_not_trigger_notification(self) -> None:
        old = self.campaign(end="in 19h 56m", remaining="19h 56m")
        new = self.campaign(end="in 17h 26m", remaining="17h 26m")
        self.assertEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )

    def test_left_countdown_form_does_not_trigger_notification(self) -> None:
        old = self.campaign(end="19h 56m left")
        new = self.campaign(end="17h 26m left")
        self.assertEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )

    def test_diagnostic_signature_retains_fixed_end_date_changes(self) -> None:
        old = self.campaign(end="September 14, 2026")
        new = self.campaign(end="September 15, 2026")
        self.assertNotEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )

    def test_diagnostic_signature_retains_reward_changes(self) -> None:
        old = self.campaign(end="in 19h 56m")
        new = self.campaign(end="in 17h 26m")
        new["rewards"].append("BlizzCon Day 2 Drop 3")
        self.assertNotEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )

    def test_cross_month_official_schedule(self) -> None:
        self.assertEqual(
            monitor.extract_schedule("2026 OWCS Asia Stage 3 Kickoff Rewards (9/21 - 10/9)"),
            ("September 21, 2026", "October 9, 2026"),
        )

    def test_official_rewards_are_limited_to_dated_section(self) -> None:
        page = (
            "VIEWERSHIP INCENTIVES "
            "2026 OWCS Asia Stage 3 Kickoff Rewards (9/21 - 10/9) "
            "Sun Tea Icon Watch 1 Hour Refreshing Spray Watch 2 Hours "
            "Summer Sandcastle Spray Watch 4 Hours Protein Drink Icon Watch 6 Hours "
            "Talon Strong Spray Watch 8 Hours Esports Loot Box Watch 10 Hours "
            "FAQ Sun Tea Icon Watch 1 Hour NEWS 09/09/2026"
        )
        items = monitor.parse_reward_sections(monitor.SOURCES[1], page)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].start, "September 21, 2026")
        self.assertEqual(items[0].end, "October 9, 2026")
        self.assertEqual(items[0].rewards, (
            "Sun Tea Icon", "Refreshing Spray", "Summer Sandcastle Spray",
            "Protein Drink Icon", "Talon Strong Spray", "Esports Loot Box",
        ))


if __name__ == "__main__":
    unittest.main()

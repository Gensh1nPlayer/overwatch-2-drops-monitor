import importlib.util
import sys
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "outputs" / "ow2_twitch_drops_monitor.py"
SPEC = importlib.util.spec_from_file_location("ow2_twitch_drops_monitor", MODULE_PATH)
monitor = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = monitor
SPEC.loader.exec_module(monitor)


class NotificationSignatureTests(unittest.TestCase):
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

    def test_fixed_end_date_change_still_triggers_notification(self) -> None:
        old = self.campaign(end="September 14, 2026")
        new = self.campaign(end="September 15, 2026")
        self.assertNotEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )

    def test_reward_change_still_triggers_notification(self) -> None:
        old = self.campaign(end="in 19h 56m")
        new = self.campaign(end="in 17h 26m")
        new["rewards"].append("BlizzCon Day 2 Drop 3")
        self.assertNotEqual(
            monitor.notification_signature(old),
            monitor.notification_signature(new),
        )


if __name__ == "__main__":
    unittest.main()

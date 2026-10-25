import json
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from dataclasses import asdict, replace
from datetime import date
from pathlib import Path
from unittest.mock import patch

from test_notification_signature import monitor


OWCS_REWARDS = ("Prost Spray", "Purrfect Afternoon Spray", "Skål Spray", "Banana Cat Spray",
                "Autumn Vibes Name Card", "Banana Cat Icon", "1 Esports Loot Box")
LAUNCH_REWARDS = ("Heroes of Heart Avatar", "Hollow Hearts Avatar", "Hollow Hearts Spray",
                  "RoT Lootbox", "Heroes of Heart Spray", "RoT Epic Lootbox")


def card(name, campaign):
    minutes = ([60, 120, 180, 240, 360, 480, 600][OWCS_REWARDS.index(name)] if name in OWCS_REWARDS
               else [30, 60, 180, 360, 600, 900][LAUNCH_REWARDS.index(name)] if name in LAUNCH_REWARDS else 60)
    return (f'<div class="drop-card"><img alt="{name}"><div class="drop-name">{name}</div>'
            f'<div class="drop-time">Watch {minutes}m</div><div class="drop-campaign">{campaign}</div></div>')


def banner(title, dates):
    return (f'<div class="campaign-banner"><div class="cb-top"><span class="cb-name">{title}</span>'
            '<a href="https://account.battle.net/connections">Link Account</a></div>'
            f'<div class="cb-meta"><span class="cb-dates">{dates}</span></div></div>')


def page():
    return ('<h1>Overwatch</h1><div id="tab-viewer"><div class="section"><div class="drops-grid">'
            + ''.join(card(r, "OWCS Stage 3 Season") for r in OWCS_REWARDS)
            + ''.join(card(r, "Reign of Talon S5 Launch") for r in LAUNCH_REWARDS)
            + '</div></div><div class="section"><h2>Active Campaigns</h2>'
            + banner("OWCS Stage 3 Season", "Oct 10 – Oct 26")
            + banner("Reign of Talon S5 Launch", "Oct 6 – Nov 3")
            + '</div><div class="section"><h2>Past Drops</h2>'
            + card("Historical reward", "Reign of Talon S5 Launch") + '</div></div>'
            + '<div id="tab-streamer">' + card("Streamer-only reward", "Reign of Talon S5 Launch")
            + '</div>')


class MultipleCampaignTests(unittest.TestCase):
    def setUp(self):
        self.clock = patch.object(monitor, "monitor_today", return_value=date(2026, 10, 18))
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def official(self):
        text = ('Overwatch VIEWERSHIP INCENTIVES 2026 OWCS Stage 3 Regular Season Rewards (10/10 - 10/25) '
                + ' '.join(f'{r} Watch {hour} Hours' for r, hour in zip(OWCS_REWARDS[:-1], [1, 2, 3, 4, 6, 8]))
                + ' Esports Loot Box Watch 10 Hours FAQ')
        return monitor.parse_source(monitor.SOURCES[1], text)[0]

    def test_campaigns_have_separate_titles_dates_and_viewer_rewards(self):
        items = monitor.parse_source(monitor.SOURCES[0], page())
        self.assertEqual(len(items), 2)
        by_title = {i.title: i for i in items}
        self.assertEqual(by_title['OWCS Stage 3 Season'].rewards, OWCS_REWARDS)
        launch = by_title['Reign of Talon S5 Launch']
        self.assertEqual(launch.rewards, LAUNCH_REWARDS)
        self.assertEqual((launch.start, launch.end), ('October 6, 2026', 'November 3, 2026'))

    def test_official_dates_and_rewards_only_enrich_matching_campaign(self):
        items = monitor.synthesize_items([self.official(), *monitor.parse_source(monitor.SOURCES[0], page())])
        self.assertEqual(len(items), 2)
        by_title = {i.title: i for i in items}
        self.assertEqual(by_title['OWCS Stage 3 Season'].end, 'October 25, 2026')
        self.assertEqual(len(by_title['OWCS Stage 3 Season'].rewards), 7)
        self.assertEqual(by_title['Reign of Talon S5 Launch'].rewards, LAUNCH_REWARDS)

    def test_shared_loot_box_does_not_join_unrelated_campaigns(self):
        a = self.official()
        b = replace(a, key='other', source='TwitchDrops.app', title='Other campaign',
                    start='October 6, 2026', end='November 3, 2026',
                    rewards=('Other skin', 'Other icon', 'Esports Loot Box'))
        self.assertEqual(len(monitor.synthesize_items([a, b])), 2)

    def test_future_and_expired_banners_are_filtered(self):
        doc = page().replace('Oct 6 – Nov 3', 'Nov 6 – Nov 30').replace('Oct 10 – Oct 26', 'Oct 1 – Oct 9')
        self.assertEqual(monitor.synthesize_items(monitor.parse_source(monitor.SOURCES[0], doc)), [])

    def test_missing_multi_campaign_ownership_is_not_silently_combined(self):
        import re
        doc = re.sub(r'<div class="drop-campaign">.*?</div>', '', page())
        with self.assertRaises(ValueError):
            monitor.parse_source(monitor.SOURCES[0], doc)

    def test_source_and_reward_changes_keep_the_same_event_identity(self):
        old = self.official()
        new = monitor.synthesize_items([old, *monitor.parse_source(monitor.SOURCES[0], page())])
        current = next(i for i in new if i.title == 'OWCS Stage 3 Season')
        record = monitor._event_record(old)
        self.assertTrue(monitor._event_matches(record, current))
        changed = replace(current, rewards=(*current.rewards, 'New skin'))
        self.assertTrue(monitor._event_matches(record, changed))

    def test_single_legacy_campaign_remains_supported(self):
        doc = ('Overwatch Viewer Streamer Kimbap Spray Watch 2h Active Campaigns '
               'OWWC Groups 2026 Day 1 &amp;2 Link Account Blizzard Sep 21 — in 18 days Channels: All Channels')
        items = monitor.parse_source(monitor.SOURCES[0], doc)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].rewards, ('Kimbap Spray',))

    def test_existing_official_campaign_migrates_without_duplicate_send(self):
        old = self.official()
        items = monitor.synthesize_items([old, *monitor.parse_source(monitor.SOURCES[0], page())])
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / 'state.json'
            monitor.save_state(state, {old.key: old})
            with patch.object(monitor, 'collect_items', return_value=(items, [])), \
                 patch.object(monitor, 'post_discord') as send, redirect_stdout(io.StringIO()):
                monitor.run_once(state, False, False, 5)
                self.assertEqual([c.args[0].title for c in send.call_args_list], ['Reign of Talon S5 Launch'])
                self.assertEqual(len(json.loads(state.read_text(encoding='utf-8'))['items']), 2)
                send.reset_mock()
                monitor.run_once(state, False, False, 5)
                send.assert_not_called()


if __name__ == '__main__':
    unittest.main()

import unittest
from dataclasses import replace
from datetime import date
from unittest.mock import patch

from test_notification_signature import monitor


class SourceVerificationTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(monitor, 'monitor_today', return_value=date(2026, 10, 25))
        clock.start()
        self.addCleanup(clock.stop)
        self.official = monitor.Item(key='official', source=monitor.SOURCES[1].name,
            title='2026 OWCS Stage 3 Regular Season Rewards (10/10 - 10/25)',
            url=monitor.SOURCES[1].url, summary='', fingerprint='', official=True, detected_at='',
            start='October 10, 2026', end='October 25, 2026',
            rewards=('Prost Spray', 'Esports Loot Box'),
            reward_details=(('Prost Spray', 60), ('Esports Loot Box', 600)))
        self.app = replace(self.official, key='app', source=monitor.SOURCES[0].name,
            title='OWCS Stage 3 Season', url=monitor.TWITCH_OVERWATCH_CATEGORY_URL,
            end='October 26, 2026', rewards=('Prost Spray', '1 Esports Loot Box'),
            reward_details=(('Prost Spray', 60), ('1 Esports Loot Box', 600)))

    def test_matching_sources_use_full_official_names_and_watch_times(self):
        item = monitor._synthesize_group([self.official, self.app])
        self.assertEqual(item.verification, 'matched')
        self.assertEqual(item.rewards, self.official.rewards)
        self.assertEqual(item.reward_details, self.official.reward_details)
        message = monitor.build_discord_payload(item)['embeds'][0]['description']
        self.assertIn('Prost Spray — Watch 1h', message)
        self.assertIn('Esports Loot Box — Watch 10h', message)

    def test_confirmed_event_uses_official_name_to_repair_source_disagreement(self):
        app = replace(self.app, reward_details=(('Wrong skin', 60), ('1 Esports Loot Box', 600)))
        item = monitor._synthesize_group([self.official, app])
        self.assertEqual(item.verification, 'reconciled')
        self.assertTrue(monitor._notification_ready(item))
        self.assertEqual(item.reward_details, self.official.reward_details)

    def test_twitch_exclusive_campaign_can_be_sent_without_esports_source(self):
        item = monitor._synthesize_group([self.app])
        self.assertEqual(item.verification, 'twitch-only')
        self.assertTrue(monitor._notification_ready(item))
        self.assertEqual(item.reward_details, self.app.reward_details)

    def test_different_dates_are_not_verified_even_with_same_rewards(self):
        other = replace(self.app, start='November 15, 2026', end='November 26, 2026')
        self.assertFalse(monitor._notification_ready(monitor._synthesize_group([self.official, other])))

    def test_missing_auxiliary_watch_slot_is_completed_from_official_source(self):
        other = replace(self.app, reward_details=(('Prost Spray', 60),))
        item = monitor._synthesize_group([self.official, other])
        self.assertEqual(item.verification, 'reconciled')
        self.assertEqual(item.reward_details, self.official.reward_details)
        self.assertTrue(monitor._notification_ready(item))

    def test_confirmed_event_uses_official_watch_requirements_to_fix_auxiliary_data(self):
        other = replace(self.app, reward_details=(('Prost Spray', 120), ('1 Esports Loot Box', 480)))
        item = monitor._synthesize_group([self.official, other])
        self.assertEqual(item.verification, 'reconciled')
        self.assertEqual(item.reward_details, (('Prost Spray', 60), ('Esports Loot Box', 600)))
        self.assertTrue(monitor._notification_ready(item))

    def test_unrelated_event_cannot_supply_official_rewards(self):
        other = replace(self.app, title='Reign of Talon S5 Launch')
        item = monitor._synthesize_group([self.official, other])
        self.assertFalse(monitor._notification_ready(item))

    def test_twitch_exclusive_invalid_reward_data_is_still_held(self):
        other = replace(self.app, rewards=('\\"',), reward_details=(('\\"', 60),))
        self.assertFalse(monitor._notification_ready(monitor._synthesize_group([other])))

    def test_placeholder_name_needs_confirmed_event_and_matching_watch_slot(self):
        other = replace(self.app, reward_details=(('OWCS Drop 1', 60), ('1 Esports Loot Box', 600)))
        self.assertEqual(monitor._synthesize_group([self.official, other]).verification, 'matched')

    def test_duplicate_rewards_keep_quantity_and_each_watch_threshold(self):
        item = replace(self.official, rewards=('Esports Loot Box', 'Esports Loot Box'),
                       reward_details=(('Esports Loot Box', 480), ('Esports Loot Box', 600)))
        message = monitor.build_discord_payload(item)['embeds'][0]['description']
        self.assertIn('Esports Loot Box x2 — Watch 8h / 10h', message)

    def test_official_card_name_is_not_truncated_by_word_limit(self):
        name = 'An Official Overwatch Reward With More Than Ten Words In Its Complete Title'
        document = ('<h1>Overwatch</h1><h2>2026 OWCS Stage 3 Rewards (10/10 - 10/25)</h2>'
                    '<div><div class="font-bignoodletoooblique line-clamp-2">' + name
                    + '</div><div>Watch 1 Hour</div></div><h2>FAQ</h2>')
        item = monitor.parse_source(monitor.SOURCES[1], document)[0]
        self.assertEqual(item.rewards, (name,))
        self.assertEqual(item.reward_details, ((name, 60),))


if __name__ == '__main__':
    unittest.main()

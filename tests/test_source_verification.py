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

    @staticmethod
    def _section(heading, *cards):
        return '<h2>' + heading + '</h2>' + ''.join(
            '<div><div class="font-bignoodletoooblique">' + name + '</div><div>' + time + '</div></div>'
            for name, time in cards)

    def test_collegiate_and_single_day_sections_are_split_from_owcs_section(self):
        document = ('<h1>Overwatch</h1>'
                    + self._section('2026 OWCS Stage 3 Playoffs Rewards (10/30 - 11/22)',
                                    ('OWCS Away Sombra Skin', 'Watch 12 Hours'),
                                    ('Esports Loot Box', 'Watch 15 Hours'))
                    + self._section('2026 Overwatch Collegiate Homecoming Playoffs Rewards (11/14 - 11/15)',
                                    ('A+ Icon', 'Watch 1 Hour'), ('Esports Loot Box', 'Watch 5 Hours'))
                    + self._section('2026 OWCS World Finals Day 3 Rewards (12/4)',
                                    ('200 Cheer', 'Watch 30 Mins'))
                    + '<h2>FAQ</h2>')
        items = monitor.parse_source(monitor.SOURCES[1], document)
        self.assertEqual([item.rewards for item in items],
                         [('OWCS Away Sombra Skin', 'Esports Loot Box'), ('A+ Icon', 'Esports Loot Box'),
                          ('200 Cheer',)])
        self.assertEqual((items[1].start, items[1].end), ('November 14, 2026', 'November 15, 2026'))
        self.assertEqual((items[2].start, items[2].end), ('December 4, 2026', 'December 4, 2026'))

    def test_alias_title_is_reconciled_when_auxiliary_rewards_are_official_subset(self):
        official = replace(self.official, title='2026 Overwatch Collegiate Homecoming Playoffs Rewards (11/14 - 11/15)',
                           start='November 14, 2026', end='November 15, 2026',
                           rewards=('A+ Icon', 'Pachizuki Mascot Spray', 'Esports Loot Box'),
                           reward_details=(('A+ Icon', 60), ('Pachizuki Mascot Spray', 120), ('Esports Loot Box', 300)))
        app = replace(self.app, title='Collegiate Playoffs', start='November 14, 2026', end='November 16, 2026',
                      rewards=('A+ Icon', 'Pachizuki Mascot Spray'),
                      reward_details=(('A+ Icon', 60), ('Pachizuki Mascot Spray', 120)))
        item = monitor._synthesize_group([official, app])
        self.assertEqual(item.verification, 'reconciled')
        self.assertTrue(monitor._notification_ready(item))
        self.assertEqual(item.reward_details, official.reward_details)

        unknown = replace(app, rewards=('A+ Icon', 'Unlisted Spray'),
                          reward_details=(('A+ Icon', 60), ('Unlisted Spray', 120)))
        self.assertFalse(monitor._notification_ready(monitor._synthesize_group([official, unknown])))


if __name__ == '__main__':
    unittest.main()

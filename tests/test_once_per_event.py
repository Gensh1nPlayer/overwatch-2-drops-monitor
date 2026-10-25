import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from test_notification_signature import monitor


class OncePerEventTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / 'state.json'
        monitor.save_state(self.state, {})
        self.item = monitor.Item(
            key='source|event', source='TwitchDrops.app', title='OWCS Stage 3 Season',
            url=monitor.TWITCH_OVERWATCH_CATEGORY_URL, summary='', fingerprint='snapshot',
            official=False, detected_at='2026-10-25T00:00:00Z',
            start='October 10, 2026', end='October 25, 2026',
            rewards=('Prost Spray', 'Esports Loot Box'),
            verification='matched',
            source_refs=(('TwitchDrops.app', monitor.SOURCES[0].url),),
        )

    def check(self, items, *, fail=False, dry_run=False, notify_existing=False):
        with patch.object(monitor, 'collect_items', return_value=(items, [])), \
             patch.object(monitor, 'post_discord', side_effect=RuntimeError('failed') if fail else None) as send, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            monitor.run_once(self.state, notify_existing, dry_run, 5)
            return send.call_count

    def test_reward_and_date_updates_never_resend(self):
        self.assertEqual(self.check([self.item]), 1)
        changed = replace(self.item, end='October 26, 2026', remaining='1h', rewards=('Extra skin',))
        self.assertEqual(self.check([changed]), 0)

    def test_disappearing_then_returning_campaign_never_resends(self):
        self.assertEqual(self.check([self.item]), 1)
        self.assertEqual(self.check([]), 0)
        self.assertEqual(self.check([self.item]), 0)

    def test_official_alias_and_reordered_section_key_never_resend(self):
        self.assertEqual(self.check([self.item]), 1)
        official = replace(self.item, key='official|new-section-index', source=monitor.SOURCES[1].name,
                           title='2026 OWCS Stage 3 Regular Season Rewards (10/10 - 10/25)',
                           url=monitor.SOURCES[1].url)
        self.assertEqual(self.check([official]), 0)

    def test_old_state_is_migrated_without_resend(self):
        monitor.save_state(self.state, {self.item.key: self.item})
        self.assertEqual(self.check([replace(self.item, rewards=('Updated rewards',))]), 0)
        state = json.loads(self.state.read_text(encoding='utf-8'))
        self.assertTrue(state['notified_events'])

    def test_failed_delivery_is_retried(self):
        self.assertEqual(self.check([self.item], fail=True), 1)
        self.assertEqual(self.check([self.item]), 1)
        self.assertEqual(self.check([self.item]), 0)

    def test_dry_run_never_marks_event_as_sent(self):
        original = self.state.read_bytes()
        self.assertEqual(self.check([self.item], dry_run=True), 1)
        self.assertEqual(self.state.read_bytes(), original)
        self.assertEqual(self.check([self.item]), 1)

    def test_distinct_days_and_new_occurrences_are_separate_events(self):
        day1 = replace(self.item, key='one', title='OWWC Groups Day 1', start='October 10, 2026', end='October 10, 2026')
        day2 = replace(self.item, key='two', title='OWWC Groups Day 2', start='October 11, 2026', end='October 11, 2026')
        self.assertEqual(self.check([day1, day2]), 2)
        self.assertEqual(self.check([self.item]), 1)
        later = replace(self.item, start='November 10, 2026', end='November 25, 2026')
        self.assertEqual(self.check([later]), 1)

    def test_duplicates_in_one_check_are_sent_once(self):
        duplicate = replace(self.item, key='duplicate-source-section')
        self.assertEqual(self.check([self.item, duplicate]), 1)

    def test_first_baseline_and_notify_existing_still_work(self):
        self.state.unlink()
        self.assertEqual(self.check([self.item]), 0)
        self.assertEqual(self.check([self.item], notify_existing=True), 0)
        self.state.unlink()
        self.assertEqual(self.check([self.item], notify_existing=True), 1)

    def test_punctuation_only_rewards_are_rejected(self):
        bad = replace(self.item, rewards=('\\\\"',))
        self.assertEqual(monitor.synthesize_items([bad]), [])

    def test_different_twitch_campaign_ids_are_distinct_events(self):
        first = replace(self.item, url='https://www.twitch.tv/drops/campaigns?dropID=first-id')
        second = replace(self.item, url='https://www.twitch.tv/drops/campaigns?dropID=second-id')
        self.assertEqual(self.check([first]), 1)
        self.assertEqual(self.check([second]), 1)
        self.assertEqual(self.check([second]), 0)

    def test_real_source_titles_remain_aliases_after_source_disappears(self):
        merged = replace(self.item, campaign_keys=('official|old-index',),
                         campaign_titles=('Different official event heading (10/10 - 10/25)',))
        self.assertEqual(self.check([merged]), 1)
        fallback = replace(self.item, key='official|new-index',
                           title='Different official event heading (10/10 - 10/25)')
        self.assertEqual(self.check([fallback]), 0)

    def test_notification_limit_does_not_mark_unsent_events(self):
        items = [replace(self.item, key=f'event-{i}', title=f'OWWC Day {i}') for i in range(6)]
        self.assertEqual(self.check(items), 5)
        self.assertEqual(self.check(items), 1)
        self.assertEqual(self.check(items), 0)

    def test_official_hydration_data_is_not_a_visible_reward_section(self):
        visible = ('<h1>Overwatch</h1><h2>2026 OWCS Stage 3 Rewards (10/10 - 10/25)</h2>'
                   '<p>Prost Spray Watch 1 Hour</p><h2>FAQ</h2>')
        script = ('<script>2026 OWCS Stage 3 Rewards (10/10 - 10/25) '
                  'Fake Reward Watch 1 Hour</script>')
        items = monitor.parse_source(monitor.SOURCES[1], visible + script)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].rewards, ('Prost Spray',))


if __name__ == '__main__':
    unittest.main()

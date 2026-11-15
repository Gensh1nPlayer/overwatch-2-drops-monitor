import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from test_notification_signature import monitor


def hours_ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec='seconds')


class TimelinessTests(unittest.TestCase):
    def setUp(self):
        clock = patch.object(monitor, 'monitor_today', return_value=date(2026, 11, 15))
        clock.start()
        self.addCleanup(clock.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.state = Path(directory.name) / 'state.json'
        monitor.save_state(self.state, {}, {})
        self.held = monitor.Item(
            key='held|event', source='TwitchDrops.app', title='Collegiate Playoffs',
            url=monitor.TWITCH_OVERWATCH_CATEGORY_URL, summary='', fingerprint='x', official=False,
            detected_at='', start='November 14, 2026', end='November 16, 2026',
            rewards=('A+ Icon',), reward_details=(('A+ Icon', 60),), verification='reward-conflict')

    def run_monitor(self, items, errors=(), fail=False):
        with patch.object(monitor, 'collect_items', return_value=(items, list(errors))), \
             patch.object(monitor, 'post_discord', side_effect=RuntimeError('down') if fail else None) as send, \
             patch.object(monitor, 'post_alert', side_effect=RuntimeError('down') if fail else None) as alert, \
             redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            status = monitor.run_once(self.state, False, False, 5)
        return status, send, alert

    def edit_state(self, **values):
        payload = json.loads(self.state.read_text(encoding='utf-8'))
        payload.update(values)
        self.state.write_text(json.dumps(payload), encoding='utf-8')

    def test_held_event_is_announced_once_as_unverified_after_grace_period(self):
        _, send, _ = self.run_monitor([self.held])
        send.assert_not_called()
        self.edit_state(held_events={self.held.key: {'title': self.held.title, 'first_seen': hours_ago(4)}})
        _, send, _ = self.run_monitor([self.held])
        send.assert_called_once_with(self.held, dry_run=False, unverified=True)
        _, send, _ = self.run_monitor([replace(self.held, verification='matched')])
        send.assert_not_called()

    def test_conflicting_sources_are_split_so_twitch_campaign_is_announced(self):
        official = replace(self.held, key='official', source=monitor.SOURCES[1].name,
                           title='2026 OWCS Stage 3 Playoffs Rewards (10/30 - 11/22)', url=monitor.SOURCES[1].url,
                           start='October 30, 2026', end='November 22, 2026',
                           rewards=('Candlelit Spray', 'A+ Icon', 'Pachizuki Mascot Spray'),
                           reward_details=(('Candlelit Spray', 60), ('A+ Icon', 60), ('Pachizuki Mascot Spray', 120)),
                           verification='unchecked')
        app = replace(self.held, rewards=('A+ Icon', 'Pachizuki Mascot Spray'),
                      reward_details=(('A+ Icon', 60), ('Pachizuki Mascot Spray', 120)), verification='unchecked')
        items = {item.title: item.verification for item in monitor.synthesize_items([official, app])}
        self.assertEqual(items, {'Collegiate Playoffs': 'twitch-only',
                                 '2026 OWCS Stage 3 Playoffs Rewards (10/30 - 11/22)': 'official-only'})

    def test_failed_delivery_makes_the_run_fail(self):
        status, _, _ = self.run_monitor([replace(self.held, verification='matched')], fail=True)
        self.assertEqual(status, 1)
        status, send, _ = self.run_monitor([replace(self.held, verification='matched')])
        self.assertEqual(status, 0)
        send.assert_called_once()

    def test_persistent_source_failure_alerts_once_and_reports_recovery(self):
        errors = ['TwitchDrops.app: HTTP Error 503']
        _, _, alert = self.run_monitor([], errors)
        alert.assert_not_called()
        payload = json.loads(self.state.read_text(encoding='utf-8'))
        payload['source_failures']['TwitchDrops.app']['since'] = hours_ago(13)
        self.state.write_text(json.dumps(payload), encoding='utf-8')
        _, _, alert = self.run_monitor([], errors)
        alert.assert_called_once()
        self.assertIn('unreachable', alert.call_args.args[0])
        _, _, alert = self.run_monitor([], errors)
        alert.assert_not_called()
        _, _, alert = self.run_monitor([])
        alert.assert_called_once()
        self.assertIn('recovered', alert.call_args.args[0])
        self.assertEqual(json.loads(self.state.read_text(encoding='utf-8'))['source_failures'], {})

    def test_unverified_payload_carries_a_warning(self):
        text = monitor.build_discord_payload(self.held, unverified=True)['embeds'][0]['description']
        self.assertTrue(text.startswith('⚠️ **Unverified:**'))
        self.assertNotIn('Unverified', monitor.build_discord_payload(self.held)['embeds'][0]['description'])


if __name__ == '__main__':
    unittest.main()

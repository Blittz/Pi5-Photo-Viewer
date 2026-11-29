"""Bot-reported photo-saving health: file validation, wording, debounce, redundancy and wiring."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PyQt6.QtWidgets import QApplication
from utils import health_monitor, health_probe

APP = QApplication.instance() or QApplication([])
APP.setQuitOnLastWindowClosed(False)
NOW = datetime(2026, 11, 28, 18, 0, 0, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parent.parent


def status(issues=(), age=10, **extra):
    data = {'schema_version': 1, 'updated_at': (NOW - timedelta(seconds=age)).isoformat(),
            'started_at': (NOW - timedelta(hours=1)).isoformat(), 'issues': list(issues),
            'last_save_at': None, 'last_write_check_at': None}
    data.update(extra)
    return data


class SaverProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'bot-health.json'

    def write(self, data, raw=False):
        self.path.write_text(data if raw else json.dumps(data))
        return self.path

    def check(self, data=None, **kwargs):
        if data is not None:
            self.write(data)
        return health_probe.check_saver(self.path, NOW)

    def test_fresh_file_without_issues_is_healthy(self):
        self.assertEqual(self.check(status()), (True, ''))

    def test_every_code_has_fixed_wording_in_priority_order(self):
        for code, text in health_probe.SAVER_MESSAGES.items():
            self.assertEqual(self.check(status([code])), (False, text))
        self.assertEqual(self.check(status(['gateway', 'denied'])), (False, 'Photo saving blocked: no write permission · Discord connection lost'))

    def test_long_lists_are_shortened_to_two_plus_a_count(self):
        ok, message = self.check(status(['inactive', 'review', 'failing', 'denied']))
        self.assertFalse(ok)
        self.assertEqual(message, 'Photo saving blocked: no write permission · Photo downloads are failing · +2 more')

    def test_unknown_codes_never_put_file_text_on_screen(self):
        ok, message = self.check(status(['future-problem', '<script>evil</script>']))
        self.assertEqual((ok, message), (False, health_probe.SAVER_UNKNOWN))
        ok, message = self.check(status(['denied', 'future-problem']))
        self.assertEqual(message, 'Photo saving blocked: no write permission · ' + health_probe.SAVER_UNKNOWN)

    def test_stale_and_far_future_files_mean_the_bot_is_not_responding(self):
        for age in (181, 3600, -301):
            self.assertEqual(self.check(status(age=age)), (False, health_probe.SAVER_STALE))
        self.assertEqual(self.check(status(age=179)), (True, ''))

    def test_missing_malformed_oversized_and_unsupported_files_raise(self):
        with self.assertRaises(FileNotFoundError):
            health_probe.check_saver(self.path, NOW)
        for raw in ('not json', '[]', json.dumps(status(schema_version=2)), json.dumps(status(updated_at='yesterday')),
                    json.dumps(status(updated_at=NOW.replace(tzinfo=None).isoformat())),
                    json.dumps({**status(), 'issues': 'denied'}), json.dumps({**status(), 'issues': [1, 2]}),
                    json.dumps(status(issues=['a'] * 33)), json.dumps(status(issues=['x' * 20000]))):
            self.write(raw, raw=True)
            with self.assertRaises((ValueError, TypeError, KeyError), msg=raw[:40]):
                health_probe.check_saver(self.path, NOW)

    def test_symlinks_and_directories_are_refused(self):
        target = Path(self.tmp.name) / 'real.json'; target.write_text(json.dumps(status()))
        self.path.symlink_to(target)
        with self.assertRaises(OSError):
            health_probe.check_saver(self.path, NOW)
        folder = Path(self.tmp.name) / 'dir'; folder.mkdir()
        with self.assertRaises(OSError):
            health_probe.check_saver(folder, NOW)

    def test_worker_entry_point_prints_the_json_the_monitor_expects(self):
        self.write(status(['denied'], age=0, updated_at=datetime.now(timezone.utc).isoformat()))
        result = subprocess.run([sys.executable, '-B', '-m', 'utils.health_probe', 'saver', str(self.path)],
                                capture_output=True, text=True, cwd=ROOT, timeout=20)
        self.assertEqual(json.loads(result.stdout), {'ok': False, 'message': 'Photo saving blocked: no write permission'})
        result = subprocess.run([sys.executable, '-B', '-m', 'utils.health_probe', 'saver', str(self.path) + '.missing'],
                                capture_output=True, text=True, cwd=ROOT, timeout=20)
        self.assertEqual(json.loads(result.stdout), {'ok': False, 'message': health_probe.SAVER_UNAVAILABLE})


class SaverMonitorTests(unittest.TestCase):
    def monitor(self):
        monitor = health_monitor.HealthMonitor([], lambda age: (True, ''))
        monitor.timer.stop(); self.addCleanup(monitor.stop)
        return monitor

    def test_two_samples_confirm_and_one_good_sample_recovers(self):
        monitor = self.monitor()
        published = []; monitor.issuesChanged.connect(published.append)
        monitor.record('saver', False, 'Photo saving blocked: no write permission')
        self.assertEqual(published, [])
        monitor.record('saver', False, 'Photo saving blocked: no write permission')
        self.assertEqual(published[-1], ('Photo saving blocked: no write permission',))
        monitor.record('saver', True)
        self.assertEqual(published[-1], ())

    def test_order_is_share_weather_bot_then_saver(self):
        state = health_monitor.HealthState()
        for key, message in [('saver', 'S'), ('bot', 'B'), ('weather', 'W'), ('share', 'H')]:
            for _ in range(2):
                state.record(key, False, message)
        self.assertEqual(state.messages(), ('H', 'W', 'B', 'S'))

    def test_redundant_wording_is_hidden_beside_the_specific_warning(self):
        state = health_monitor.HealthState()
        for _ in range(2):
            state.record('saver', False, health_probe.SAVER_STALE)
        self.assertEqual(state.messages(), (health_probe.SAVER_STALE,))
        for _ in range(2):
            state.record('bot', False, 'Photo bot service stopped')
        self.assertEqual(state.messages(), ('Photo bot service stopped',))
        state = health_monitor.HealthState()
        for _ in range(2):
            state.record('saver', False, 'Photo saving blocked: share unavailable')
            state.record('share', False, 'Photo share not mounted')
        self.assertEqual(state.messages(), ('Photo share not mounted',))
        state = health_monitor.HealthState()
        for _ in range(2):
            state.record('saver', False, 'Photo saving blocked: no write permission')
            state.record('bot', False, 'Photo bot service stopped')
        self.assertEqual(state.messages(), ('Photo bot service stopped', 'Photo saving blocked: no write permission'))

    def test_each_check_starts_a_saver_probe_with_the_configured_file(self):
        monitor = self.monitor()
        with patch.object(monitor, '_start_probe') as start:
            monitor.check()
        started = {call.args[0]: call.args[1] for call in start.call_args_list}
        self.assertEqual(started['saver'], [str(health_probe.BOT_HEALTH_FILE)])
        self.assertEqual(set(started), {'share', 'bot', 'saver'})

    def test_probe_failure_wording(self):
        job = health_monitor.ProbeJob('saver', [])
        self.addCleanup(job.cancel)
        self.assertEqual(job._failure_message(), health_probe.SAVER_UNAVAILABLE)
        seen = []; job.resultReady.connect(lambda key, ok, message: seen.append((key, ok, message)))
        job._timeout()
        self.assertEqual(seen, [('saver', False, health_probe.SAVER_UNAVAILABLE)])
        share = health_monitor.ProbeJob('share', []); self.addCleanup(share.cancel)
        self.assertEqual(share._failure_message(), 'Photo share check failed')
        bot = health_monitor.ProbeJob('bot', []); self.addCleanup(bot.cancel)
        self.assertEqual(bot._failure_message(), 'Photo bot service status unavailable')

    def test_default_file_lives_next_to_the_event_feed(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('BOT_HEALTH_FILE', None)
            import importlib
            module = importlib.reload(health_probe)
        self.assertEqual(module.BOT_HEALTH_FILE, Path.home() / '.local/state/discord-photo-viewer/bot-health.json')
        importlib.reload(health_probe)


if __name__ == '__main__':
    unittest.main()

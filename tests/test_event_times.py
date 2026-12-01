import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'examples'))
import dashboard
import comment_monitor as monitor
import history_sync as history
import instagram_store as store
from event_times import normalize_timestamp, normalize_event_time


class TimestampTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)
        patcher = patch.object(store, 'ACCOUNTS', self.path)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_api_and_webhook_times_normalize_to_same_instant(self):
        expected = '2026-10-01T10:00:00+00:00'
        for value in ('2026-10-01T10:00:00Z', '2026-10-01T15:30:00+05:30',
                      '2026-10-01T10:00:00+0000', 1790848800, 1790848800000):
            self.assertEqual(normalize_timestamp(value), expected)
        for value in (None, '', 'bad-date', True, float('nan'), 1e100):
            self.assertEqual(normalize_timestamp(value), '')

    def test_webhook_uses_message_time_not_notification_time(self):
        payload = {'entry': [{'id': 'owner', 'time': 1796112000,
            'messaging': [{'sender': {'id': 'sender'}, 'timestamp': 1790848800000,
                           'message': {'mid': 'm', 'text': 'old message'}}],
            'changes': [{'field': 'comments', 'value': {'id': 'c', 'text': 'old comment',
                                                       'timestamp': '2026-10-01T10:00:00Z'}}]}]}
        rows = list(store.webhook_items(payload))
        self.assertTrue(all(item['time'] == '2026-10-01T10:00:00+00:00' for _, item in rows))
        del payload['entry'][0]['changes'][0]['value']['timestamp']
        self.assertEqual(list(store.webhook_items(payload))[0][1]['time'], '')

    async def test_analysis_and_retry_preserve_original_time(self):
        classifier = AsyncMock()
        classifier.analyze.return_value = {'bullying': False, 'severity': 'none', 'confidence': .9,
            'needs_review': False, 'status': 'clear', 'evidence': [], 'languages': [], 'uncertainties': []}
        path = self.path / 'events.jsonl'
        with patch.object(monitor, 'EVENT_FILE', path):
            for _ in range(2):
                await monitor.moderate(classifier, None, None, 'comment', '@sender', 'old message',
                    event_id='comment:c', event_time='2026-10-01T15:30:00+05:30')
        rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
        self.assertTrue(all(row['time'] == '2026-10-01T10:00:00+00:00' for row in rows))
        self.assertTrue(all(row['time_source'] == 'instagram' and row['processed_at'] != row['time'] for row in rows))

    def test_missing_source_time_does_not_fall_back_to_today(self):
        path = self.path / 'events.jsonl'
        with patch.object(monitor, 'EVENT_FILE', path):
            monitor.record_event('dm', 'sender', 'message', None, event_id='dm:m')
        row = json.loads(path.read_text())
        self.assertEqual(row['time'], '')
        self.assertEqual(row['time_source'], 'unavailable')
        self.assertTrue(row['processed_at'])

    async def test_missing_webhook_time_is_recovered_from_api(self):
        client = Mock()
        client.event_timestamp = AsyncMock(return_value='2026-10-01T10:00:00Z')
        self.assertEqual(await monitor.resolve_item_time(client, {'id': 'comment:c', 'time': ''}),
                         '2026-10-01T10:00:00+00:00')
        client.event_timestamp.assert_awaited_once_with('comment:c')
        client.event_timestamp.side_effect = RuntimeError('Not available')
        self.assertEqual(await monitor.resolve_item_time(client, {'id': 'dm:m'}), '')

    def test_repair_retains_analysis_and_previews_and_is_idempotent(self):
        old = {'id': 'comment:c', 'time': '2026-12-01T10:00:00Z',
               'analysis': {'bullying': True}, 'previews': [{'id': 'preview'}], 'text': 'original'}
        existing = {'comment:c': normalize_event_time(old)}
        path = self.path / 'events.jsonl'
        with patch.object(monitor, 'EVENT_FILE', path):
            monitor.repair_event_time(existing, 'comment:c', '2026-10-01T10:00:00Z')
            monitor.repair_event_time(existing, 'comment:c', '2026-10-01T10:00:00Z')
        rows = path.read_text().splitlines()
        self.assertEqual(len(rows), 1)
        repaired = json.loads(rows[0])
        self.assertEqual(repaired['time'], '2026-10-01T10:00:00+00:00')
        self.assertEqual(repaired['processed_at'], '2026-12-01T10:00:00+00:00')
        self.assertEqual(repaired['analysis'], old['analysis'])
        self.assertEqual(repaired['previews'], old['previews'])

    def test_legacy_processing_timestamp_is_not_displayed_as_sent_time(self):
        path = store.account_path('owner', 'events.jsonl')
        path.write_text(json.dumps({'id': 'dm:m', 'time': '2026-12-01T10:00:00Z'}), encoding='utf-8')
        event = history.read_live_events('owner')['dm:m']
        self.assertEqual(event['time'], '')
        self.assertEqual(event['processed_at'], '2026-12-01T10:00:00+00:00')
        self.assertIn('2026-12-01', path.read_text())  # Original storage is preserved.

    def test_import_missing_time_does_not_erase_valid_live_source_time(self):
        store.write_json(store.account_path('owner', 'history.json'), {'events': {
            'dm:m': {'id': 'dm:m', 'history_imported': True, 'time': '', 'analysis': None}}, 'conversations': []})
        live = {'dm:m': {'id': 'dm:m', 'time': '2026-10-01T10:00:00Z', 'time_source': 'instagram',
                         'analysis': {'bullying': True}}}
        with patch.object(dashboard, 'read_live_events', return_value=live):
            event = dashboard.read_events('owner')[0]
        self.assertEqual(event['time'], '2026-10-01T10:00:00+00:00')
        self.assertTrue(event['analysis']['bullying'])

    async def test_sync_repairs_old_post_and_comment_with_saved_previews(self):
        graph = Mock()
        graph.close = AsyncMock()
        graph.history_pages = AsyncMock(return_value=([], False))
        graph.media = AsyncMock(return_value=[{'id': 'p', 'timestamp': '2026-10-01T10:00:00Z'}])
        graph.comments = AsyncMock(return_value=[{'id': 'c', 'timestamp': '2026-10-01T11:00:00Z'}])
        graph.replies = AsyncMock(return_value=[])
        live = {key: {'id': key, 'time': '', 'time_source': 'unavailable',
                     'analysis': {'bullying': True}, 'previews': [{'id': 'saved'}]} for key in ['media:p', 'comment:c']}
        progress = {'messages': 0, 'conversations': 0, 'warnings': [], 'previews_available': 0, 'previews_unavailable': 0}
        with patch.object(history, 'InstagramGraph', return_value=graph), patch.object(history, 'PreviewStore'), \
             patch.object(history, 'read_live_events', return_value=live):
            await history.sync_history({'user_id': 'owner', 'access_token': 'test'}, None, progress, lambda: None)
        events = history.read_history('owner')['events']
        self.assertEqual(events['media:p']['time'], '2026-10-01T10:00:00+00:00')
        self.assertEqual(events['comment:c']['time'], '2026-10-01T11:00:00+00:00')
        self.assertEqual(events['media:p']['previews'], [{'id': 'saved'}])
        self.assertTrue(events['comment:c']['analysis']['bullying'])
        self.assertEqual(progress['warnings'], [])

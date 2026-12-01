import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from contextlib import ExitStack

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'examples'))
import comment_monitor as monitor
import instagram_store as store


class LiveIngestionTests(unittest.IsolatedAsyncioTestCase):
    async def run_scan(self, metadata_error=False):
        with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
            root = Path(folder)
            stack.enter_context(patch.object(store, 'ACCOUNTS', root))
            token = root / 'token.json'
            token.write_text(json.dumps({'access_token': 'synthetic', 'user_id': 'owner'}))
            inbox = store.account_path('owner', 'inbox')
            for i, timestamp in enumerate(('', '2026-10-01T10:00:00Z')):
                store.write_json(inbox / f'{i}.json', {'id': f'dm:{i}', 'kind': 'dm', 'source': 'sender',
                    'text': f'New message {i}', 'media': [], 'time': timestamp})
            graph = Mock()
            graph.profile = AsyncMock(return_value={'username': 'synthetic_owner'})
            graph.refresh_if_needed = AsyncMock()
            graph.media = AsyncMock(return_value=[])
            graph.close = AsyncMock()
            # Simulates a stalled optional timestamp API. Live receipt must never call it.
            graph.event_timestamp = AsyncMock(side_effect=AssertionError('Timestamp lookup blocked ingestion'))
            classifier = Mock()
            classifier.http.aclose = AsyncMock()
            stack.enter_context(patch.object(monitor, 'load_dotenv'))
            stack.enter_context(patch.dict(os.environ, {'IG_TOKEN_FILE': str(token)}))
            stack.enter_context(patch.object(sys, 'argv', ['comment_monitor.py', '--once']))
            stack.enter_context(patch.object(monitor, 'InstagramGraph', return_value=graph))
            stack.enter_context(patch.object(monitor, 'AzureModerator', return_value=classifier))
            stack.enter_context(patch.object(monitor, 'SarvamTranscriber'))
            stack.enter_context(patch.object(monitor, 'GeminiVideoModerator'))
            stack.enter_context(patch.object(monitor, 'PreviewStore'))
            stack.enter_context(patch.object(monitor, 'SenderProfiles'))
            if metadata_error:
                stack.enter_context(patch.object(monitor, 'read_live_events', side_effect=OSError('Old archive unreadable')))
            moderate = stack.enter_context(patch.object(monitor, 'moderate', new_callable=AsyncMock, return_value=True))
            await monitor.main()
            self.assertEqual(moderate.await_count, 2)
            self.assertEqual([c.kwargs['event_time'] for c in moderate.call_args_list],
                             ['', '2026-10-01T10:00:00+00:00'])
            self.assertEqual(json.loads(store.account_path('owner', 'seen.json').read_text()), ['dm:0', 'dm:1'])
            self.assertEqual(list(inbox.glob('*.json')), [])
            graph.event_timestamp.assert_not_called()
            self.assertEqual(json.loads(store.account_path('owner', 'status.json').read_text())['state'], 'healthy')

    async def test_missing_timestamp_does_not_block_new_messages(self):
        await self.run_scan()

    async def test_old_metadata_failure_does_not_block_new_messages(self):
        await self.run_scan(metadata_error=True)

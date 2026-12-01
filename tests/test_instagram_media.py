import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'examples'))
from instagram_media import attachment_assets, download_attachment
from instagram_store import webhook_items
from preview_storage import LocalPreviewStore
import comment_monitor


class AttachmentTests(unittest.IsolatedAsyncioTestCase):
    def test_webhook_stickers_and_missing_urls_preserve_slots(self):
        message = {'mid': 'm', 'attachments': [
            {'type': 'image', 'payload': {}},
            {'type': 'sticker', 'payload': {'url': 'https://cdn.fbsbx.com/sticker.gif'}},
            {'type': 'share', 'payload': {'url': 'https://www.instagram.com/p/post/'}}]}
        item = list(webhook_items({'entry': [{'id': 'owner', 'messaging': [
            {'sender': {'id': 'sender'}, 'message': message}]}]}))[0][1]
        self.assertEqual(item['kind'], 'image')
        self.assertEqual(item['media'], [(None, 'image'), ('https://cdn.fbsbx.com/sticker.gif', 'image'), (None, 'media')])
        self.assertEqual(attachment_assets({'is_unsupported': True}), [('media', None)])
        self.assertEqual(attachment_assets({'sticker_id': '123'}), [('image', None)])

    def test_history_image_preview_and_payload_url_shapes(self):
        self.assertEqual(attachment_assets({'attachments': {'data': [
            {'image_data': {'preview_url': 'https://cdn.fbsbx.com/preview.png'}},
            {'type': 'sticker', 'payload': {'url': 'https://cdn.fbsbx.com/sticker.webp'}},
            {'image_data': {}, 'file_url': 'https://cdn.fbsbx.com/original.png'}]}}), [
                ('image', 'https://cdn.fbsbx.com/preview.png'), ('image', 'https://cdn.fbsbx.com/sticker.webp'),
                ('image', 'https://cdn.fbsbx.com/original.png')])

    async def test_redirects_validated_even_for_redirect_following_client(self):
        calls = []
        def respond(request):
            calls.append(str(request.url))
            return httpx.Response(302, headers={'location': 'http://127.0.0.1/private'})
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), follow_redirects=True) as http:
            with self.assertRaises(ValueError):
                await download_attachment(http, 'https://cdn.fbsbx.com/image')
        self.assertEqual(len(calls), 1)

    async def test_incoming_image_saved_even_when_ai_fails(self):
        image = io.BytesIO()
        Image.new('RGB', (20, 20), 'red').save(image, 'PNG')
        data = image.getvalue()
        with tempfile.TemporaryDirectory() as folder:
            store = LocalPreviewStore(Path(folder) / 'local.sqlite3')
            moderator = AsyncMock()
            moderator.download.return_value = data
            moderator.analyze.side_effect = RuntimeError('AI unavailable')
            visual = AsyncMock()
            visual.analyze_images.side_effect = RuntimeError('AI unavailable')
            with patch.object(comment_monitor, 'EVENT_FILE', Path(folder) / 'events.jsonl'):
                await comment_monitor.moderate(moderator, None, visual, 'image', 'sender', 'Incoming media',
                    [('https://cdn.fbsbx.com/image.png', 'image')], 'dm:m', store, 'owner')
                event = json.loads(comment_monitor.EVENT_FILE.read_text(encoding='utf-8'))
            self.assertEqual(event['analysis']['status'], 'unavailable')
            self.assertEqual(event['previews'][0]['state'], 'available')
            self.assertEqual(store.read('owner', event['previews'][0]['id'])[0], data)

    async def test_unavailable_sticker_is_visible_without_repeated_ai_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            moderator, visual = AsyncMock(), AsyncMock()
            with patch.object(comment_monitor, 'EVENT_FILE', Path(folder) / 'events.jsonl'):
                completed = await comment_monitor.moderate(moderator, None, visual, 'image', 'sender',
                    'Incoming media', [(None, 'image')], 'dm:missing')
                event = json.loads(comment_monitor.EVENT_FILE.read_text(encoding='utf-8'))
            self.assertTrue(completed)
            self.assertEqual(event['analysis']['severity'], 'unknown')
            self.assertTrue(event['analysis']['needs_review'])
            self.assertIn('Instagram did not provide', event['analysis']['reason'])
            self.assertIn('sticker', event['previews'][0]['message'])
            moderator.download.assert_not_called()
            moderator.analyze.assert_not_called()
            visual.analyze_images.assert_not_called()

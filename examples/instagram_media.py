"""Shared attachment normalization for Instagram webhooks and message history."""
from urllib.parse import urlsplit

MAX_BYTES = 50 * 1024 * 1024


def attachment_assets(message):
    """Keep every slot, including unavailable media; never guess a sticker URL."""
    raw = message.get('attachments') or []
    rows = raw.get('data', []) if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        rows = []
    assets = []
    for item in rows:
        if not isinstance(item, dict):
            assets.append(('media', None))
            continue
        payload = item.get('payload') or {}
        payload = payload if isinstance(payload, dict) else {}
        for field, kind in (('image_data', 'image'), ('video_data', 'video'), ('audio_data', 'audio')):
            if field in item:
                nested = item.get(field) or {}
                nested = nested if isinstance(nested, dict) else {}
                assets.append((kind, nested.get('url') or nested.get('preview_url') or
                               item.get('file_url') or item.get('url') or payload.get('url')))
                break
        else:
            kind = str(item.get('type') or '').lower()
            if kind in {'sticker', 'animated_image'}:
                kind = 'image'
            if kind not in {'image', 'video', 'audio'}:
                mime_kind = str(item.get('mime_type') or '').split('/')[0].lower()
                kind = mime_kind if mime_kind in {'image', 'video', 'audio'} else 'media'
            # A share URL can be an Instagram HTML page, not the original media.
            url = (payload.get('url') or item.get('file_url') or item.get('url')) if kind != 'media' else None
            assets.append((kind, url if isinstance(url, str) and url else None))
    if not assets and (message.get('is_unsupported') or message.get('sticker_id')):
        assets.append(('image' if message.get('sticker_id') else 'media', None))
    return assets


def allowed_media_url(url):
    if not isinstance(url, str):
        return False
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        return (parsed.scheme == 'https' and not parsed.username and not parsed.password and
                parsed.port in (None, 443) and any(host == suffix or host.endswith('.' + suffix)
                for suffix in ('fbcdn.net', 'cdninstagram.com', 'fbsbx.com', 'instagram.com', 'facebook.com')))
    except ValueError:
        return False


async def download_attachment(http, url):
    # Follow only validated Meta redirects, even when the shared client follows redirects.
    for _ in range(4):
        if not allowed_media_url(url):
            raise ValueError('Unsupported media source')
        async with http.stream('GET', url, follow_redirects=False) as response:
            if response.is_redirect:
                url = str(response.url.join(response.headers.get('location', '')))
                continue
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                data.extend(chunk)
                if len(data) > MAX_BYTES:
                    raise ValueError('Attachment exceeds 50 MB')
            if not data:
                raise ValueError('Empty attachment')
            return bytes(data)
    raise ValueError('Too many media redirects')

import hashlib
import json
import os
import tempfile
from pathlib import Path
from instagram_media import attachment_assets
from event_times import normalize_timestamp

ROOT = Path(__file__).resolve().parents[1]
ACCOUNTS = ROOT / 'tools/accounts'


def account_path(account_id, suffix):
    key = hashlib.sha256(str(account_id).lower().encode()).hexdigest()[:12]
    return ACCOUNTS / f'{key}-{suffix}'


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def webhook_items(payload):
    for entry in payload.get('entry', []):
        account = str(entry.get('id', ''))
        for change in entry.get('changes', []):
            value = change.get('value', {})
            if change.get('field') == 'comments' and value.get('id'):
                yield account, {'id': 'comment:'+str(value['id']), 'kind': 'comment',
                                'source': '@'+((value.get('from') or {}).get('username') or 'unknown'),
                                'text': value.get('text', ''), 'media': [],
                                'time': normalize_timestamp(value.get('timestamp'))}
        for event in entry.get('messaging', []):
            message = event.get('message', {})
            if not message.get('mid') or message.get('is_echo') or str(event.get('sender', {}).get('id')) == account:
                continue
            assets = [(url, kind) for kind, url in attachment_assets(message)]
            kind = next((kind for _, kind in assets if kind in {'image', 'video', 'audio'}), 'dm')
            yield account, {'id': 'dm:'+message['mid'], 'kind': kind,
                            'source': str(event.get('sender', {}).get('id', 'unknown')),
                            'sender': {'id': str(event.get('sender', {}).get('id') or ''), 'username': None},
                            'text': message.get('text') or ('Incoming media' if assets else ''), 'media': assets,
                            'time': normalize_timestamp(event.get('timestamp'))}

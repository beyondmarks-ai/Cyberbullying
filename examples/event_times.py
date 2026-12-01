"""Keep Instagram creation time distinct from local processing time."""
import math
from datetime import datetime, timezone


def normalize_timestamp(value):
    if value is None or value == '' or isinstance(value, bool):
        return ''
    try:
        if isinstance(value, (int, float)) or str(value).replace('.', '', 1).isdigit():
            seconds = float(value)
            if not math.isfinite(seconds):
                return ''
            # Instagram messaging webhooks use Unix milliseconds; some APIs use seconds.
            if abs(seconds) >= 100_000_000_000:
                seconds /= 1000
            timestamp = datetime.fromtimestamp(seconds, timezone.utc)
        else:
            timestamp = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
        return timestamp.replace(tzinfo=timestamp.tzinfo or timezone.utc).astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError, OSError):
        return ''


def original_event_time(event):
    if event.get('time_source') == 'instagram' or event.get('history_imported'):
        return normalize_timestamp(event.get('time'))
    return normalize_timestamp(event.get('created_time')) or normalize_timestamp(event.get('timestamp'))


def normalize_event_time(event):
    result = dict(event)
    timestamp = original_event_time(event)
    # Legacy monitor records stored processing time in `time`. Do not call it sent time.
    if not timestamp and not event.get('time_source') and event.get('time'):
        result.setdefault('processed_at', normalize_timestamp(event['time']))
    result.update(time=timestamp, time_source='instagram' if timestamp else 'unavailable')
    return result


def with_original_time(event, value):
    result = normalize_event_time(event)
    timestamp = normalize_timestamp(value)
    if timestamp:
        result.update(time=timestamp, time_source='instagram')
    return result

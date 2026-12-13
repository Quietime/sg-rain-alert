"""Normalize NEA v1 and v2 payloads independently of network and delivery."""
from datetime import datetime, timedelta
from math import isfinite

# The newest 5-minute interval may still contain only a few stations.
MAX_READING_AGE = timedelta(minutes=20)


def _rows(value):
    return (row for row in value if isinstance(row, dict)) if isinstance(value, list) else ()


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.tzinfo else None


def _body(payload):
    if not isinstance(payload, dict) or payload.get("code", 0) != 0:
        return {}
    body = payload.get("data", payload)
    return body if isinstance(body, dict) else {}


def number(value):
    """Do not interpret booleans, NaN or infinite JSON values as measurements."""
    return type(value) is int or (type(value) is float and isfinite(value))


def rainfall(payload, stations, now):
    """Yield observations with their actual timestamp, never zero-fill a gap."""
    body = _body(payload)
    for sample in _rows(body.get("items", body.get("readings"))):
        stamp = _timestamp(sample.get("timestamp"))
        if stamp is None or not now - MAX_READING_AGE <= stamp <= now:
            continue
        for reading in _rows(sample.get("readings", sample.get("data"))):
            station = reading.get("station_id", reading.get("stationId"))
            value = reading.get("value")
            if isinstance(station, str) and station in stations and number(value) and value >= 0:
                yield station, stamp, value


def forecasts(payload, areas, now):
    """Keep forecasts in their stated validity window, including across midnight."""
    for sample in _rows(_body(payload).get("items")):
        period = sample.get("valid_period")
        if not isinstance(period, dict):
            continue
        start, end = _timestamp(period.get("start")), _timestamp(period.get("end"))
        if not start or not end or not start <= now < end:
            continue
        for forecast in _rows(sample.get("forecasts")):
            area, text = forecast.get("area"), forecast.get("forecast")
            if isinstance(area, str) and area in areas and isinstance(text, str) and text.strip():
                yield (start, end), area, text.strip()

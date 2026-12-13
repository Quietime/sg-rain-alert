"""Load private station preferences without placing them in a public checkout."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re

LOCAL_FILE = Path(__file__).with_name("locations.local.json")


@dataclass(frozen=True)
class Locations:
    areas: tuple[str, ...]
    stations: dict[str, str]


def _label(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 100 and value.isprintable()


def load_locations():
    raw = os.getenv("RAIN_LOCATIONS", "").strip()
    if not raw and not os.getenv("GITHUB_ACTIONS") and LOCAL_FILE.is_file():
        raw = LOCAL_FILE.read_text(encoding="utf-8")
    if not raw:
        return None
    try:
        data = json.loads(raw)
        areas, stations = data["areas"], data["stations"]
        if (not isinstance(areas, list) or not areas or not all(map(_label, areas))
                or not isinstance(stations, dict) or not stations
                or not all(re.fullmatch(r"S[0-9]{1,5}", key) and _label(value)
                           for key, value in stations.items())):
            raise ValueError
        return Locations(tuple(dict.fromkeys(area.strip() for area in areas)),
                         {key: value.strip() for key, value in stations.items()})
    except (TypeError, ValueError, KeyError):
        # GitHub Actions logs are visible to visitors of public repositories.
        raise ValueError("Invalid RAIN_LOCATIONS. Provide areas and a station-to-label mapping.") from None

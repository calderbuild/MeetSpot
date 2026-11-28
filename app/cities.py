"""City directory shared by search result labels and public city pages."""

import json
from functools import lru_cache
from pathlib import Path
from tempfile import TemporaryDirectory


CATALOG = Path(__file__).resolve().parents[1] / "data/cities.json"


@lru_cache(maxsize=1)
def _read_catalog() -> list[dict]:
    with CATALOG.open(encoding="utf-8") as stream:
        return json.load(stream).get("cities", [])


def load_cities() -> list[dict]:
    """The public city directory initializes an empty catalog on first use."""
    try:
        return _read_catalog()
    except FileNotFoundError:
        CATALOG.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=CATALOG.parent) as directory:
            staged = Path(directory) / CATALOG.name
            with staged.open("w", encoding="utf-8") as stream:
                json.dump({"cities": []}, stream, ensure_ascii=False, indent=2)
            # Publish the complete file only if another worker hasn't won the race.
            try:
                CATALOG.hardlink_to(staged)
            except FileExistsError:
                pass
        return _read_catalog()


def city_for_locations(locations: list[dict]) -> str:
    """Recommendation pages can still render when the directory is unavailable."""
    try:
        cities = _read_catalog()
    except (FileNotFoundError, json.JSONDecodeError):
        cities = []
    for location in locations:
        address = " ".join(filter(None, (
            location.get("formatted_address"), location.get("name"), location.get("city"),
        )))
        for city in cities:
            name = city.get("name", "")
            english = city.get("name_en", "")
            if (name and name in address) or (english and english.lower() in address.lower()):
                return name
    return locations[0].get("city", "未知城市") if locations else "未知城市"

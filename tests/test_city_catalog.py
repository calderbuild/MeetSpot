import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from app import cities


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "data" / "cities.json"
    monkeypatch.setattr(cities, "CATALOG", path)
    cities._read_catalog.cache_clear()
    yield path
    cities._read_catalog.cache_clear()


def test_missing_catalog_is_optional_for_results_and_initialized_by_seo(catalog):
    assert cities.city_for_locations([{"city": "本地城市"}]) == "本地城市"
    assert not catalog.exists()
    assert cities.load_cities() == []
    assert json.loads(catalog.read_text(encoding="utf-8")) == {"cities": []}


def test_corrupt_catalog_is_preserved(catalog):
    catalog.parent.mkdir()
    catalog.write_bytes(b"{")
    assert cities.city_for_locations([]) == "未知城市"
    with pytest.raises(json.JSONDecodeError):
        cities.load_cities()
    assert catalog.read_bytes() == b"{"


@pytest.mark.parametrize("publish_existing", [False, True])
def test_initialization_is_atomic_and_preserves_competing_publishers(
    catalog, monkeypatch, publish_existing
):
    writer_started = Event()
    resume_writer = Event()
    original_dump = json.dump

    def hold_first_write(*args, **kwargs):
        if not writer_started.is_set():
            writer_started.set()
            assert resume_writer.wait(10)
        return original_dump(*args, **kwargs)

    monkeypatch.setattr(cities.json, "dump", hold_first_write)
    expected = [{"name": "上海"}] if publish_existing else []
    with ThreadPoolExecutor(max_workers=1) as pool:
        first_reader = pool.submit(cities.load_cities)
        try:
            assert writer_started.wait(10)
            if publish_existing:
                with catalog.open("x", encoding="utf-8") as stream:
                    original_dump({"cities": expected}, stream)
            assert cities.load_cities() == expected
        finally:
            resume_writer.set()
        assert first_reader.result(timeout=10) == expected

    assert json.loads(catalog.read_text(encoding="utf-8"))["cities"] == expected
    assert list(catalog.parent.iterdir()) == [catalog]

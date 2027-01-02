import asyncio
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from uuid import UUID
from pathlib import Path

import pytest

from app import result_files


def test_publish_retains_previous_pages_only_after_success(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = Path("workspace/js_src")
    directory.mkdir(parents=True)
    base_ts = int(time.time()) - 100
    for index in range(52):
        path = directory / f"place_recommendation_{index}.html"
        path.write_text(str(index))
        os.utime(path, (base_ts + index, base_ts + index))
    other = directory / "notes.html"
    other.write_text("untouched")

    with pytest.raises(UnicodeEncodeError):
        result_files.write_result_page("\ud800")
    assert len(list(directory.iterdir())) == 53

    from app.result_page import ResultPage

    async def render(self):
        return "已渲染"

    monkeypatch.setattr(ResultPage, "render", render)
    published = asyncio.run(ResultPage([], [], (0, 0), "", "").write())
    assert re.fullmatch(r"workspace/js_src/place_recommendation_\d{14}_[0-9a-f]{32}\.html", published)
    assert Path(published).read_text(encoding="utf-8") == "已渲染"
    assert {p.name for p in directory.iterdir()} == {
        other.name, Path(published).name,
        *(f"place_recommendation_{i}.html" for i in range(2, 52)),
    }

    result_files.write_result_page("精简模式", keep_previous=None)
    assert len(list(directory.glob("place_recommendation_*.html"))) == 52


def test_publish_is_atomic_and_cleans_failed_stage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def fail(stage, destination):
        assert stage.parent == destination.parent
        assert stage.read_text(encoding="utf-8") == "complete"
        assert not destination.exists()
        raise OSError("publish failure")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="publish failure"):
        result_files.write_result_page("complete")
    assert not list(Path("workspace/js_src").iterdir())


def test_concurrent_publishers_get_independent_complete_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    contents = [f"页面 {n}" * 2000 for n in range(24)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(result_files.write_result_page, contents))
    assert len(set(paths)) == len(contents)
    assert [Path(path).read_text(encoding="utf-8") for path in paths] == contents
    assert set(Path("workspace/js_src").iterdir()) == set(map(Path, paths))


def test_publication_retries_name_collision(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class FixedClock:
        @staticmethod
        def now():
            return datetime(2026, 1, 2, 3, 4, 5)

    identifiers = iter((UUID(int=0), UUID(int=0), UUID(int=2**96)))
    monkeypatch.setattr(result_files, "uuid4", lambda: next(identifiers))
    monkeypatch.setattr(result_files, "datetime", FixedClock)
    first = result_files.write_result_page("first")
    second = result_files.write_result_page("second")
    assert first != second
    assert [Path(path).read_text() for path in (first, second)] == ["first", "second"]


def test_publish_prunes_pages_older_than_24h(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    directory = Path("workspace/js_src")
    directory.mkdir(parents=True)
    now = time.time()
    expired = directory / "place_recommendation_expired.html"
    expired.write_text("old", encoding="utf-8")
    os.utime(expired, (now - result_files.RESULT_MAX_AGE_SECONDS - 60,) * 2)
    fresh = directory / "place_recommendation_fresh.html"
    fresh.write_text("fresh", encoding="utf-8")
    os.utime(fresh, (now - 60,) * 2)
    other = directory / "notes.html"
    other.write_text("keep", encoding="utf-8")
    os.utime(other, (now - result_files.RESULT_MAX_AGE_SECONDS - 3600,) * 2)

    kept_expired = result_files.write_result_page(
        "opt-out", keep_previous=None, max_age_seconds=None
    )
    assert expired.exists() and fresh.exists() and other.exists()

    published = result_files.write_result_page("new", keep_previous=None)
    assert not expired.exists()
    assert fresh.exists()
    assert other.exists()
    assert Path(kept_expired).exists()
    assert Path(published).exists()

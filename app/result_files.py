"""Publish standalone result pages under the path served by the web application."""

import logging
import os
import time
from datetime import datetime
from pathlib import Path
from uuid import uuid4

RESULT_MAX_AGE_SECONDS = 86400


def _prune_previous(
    published: Path,
    keep: int | None,
    max_age_seconds: int | None = RESULT_MAX_AGE_SECONDS,
) -> None:
    try:
        cutoff_ns = (
            time.time_ns() - max_age_seconds * 1_000_000_000
            if max_age_seconds is not None
            else None
        )
        previous = []
        for page in published.parent.glob("place_recommendation_*.html"):
            if page == published:
                continue
            try:
                mtime_ns = page.stat().st_mtime_ns
            except FileNotFoundError:
                continue
            if cutoff_ns is not None and mtime_ns < cutoff_ns:
                try:
                    page.unlink(missing_ok=True)
                except OSError as exc:
                    logging.getLogger(__name__).warning(
                        "Cannot prune expired result page %s: %s", page.name, exc
                    )
                continue
            previous.append((mtime_ns, page))
        if keep is not None:
            for _, page in sorted(previous, reverse=True)[keep:]:
                try:
                    page.unlink(missing_ok=True)
                except OSError as exc:
                    logging.getLogger(__name__).warning(
                        "Cannot prune result page %s: %s", page.name, exc
                    )
    except OSError as exc:
        logging.getLogger(__name__).warning("Cannot enumerate result pages: %s", exc)


def write_result_page(
    content: str,
    *,
    keep_previous: int | None = 50,
    max_age_seconds: int | None = RESULT_MAX_AGE_SECONDS,
) -> str:
    """Publish a complete page, pruning expired pages and optionally older count excess."""
    directory = Path("workspace/js_src")
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        final = directory / f"place_recommendation_{stamp}_{uuid4().hex}.html"
        stage = directory / f".{final.name}.tmp"
        try:
            stream = stage.open("x", encoding="utf-8")
        except FileExistsError:
            continue

        moved = False
        try:
            with stream:
                # Owning this staging name reserves its final name among concurrent writers.
                if final.exists():
                    continue
                stream.write(content)
            os.replace(stage, final)
            moved = True
            break
        finally:
            if not moved:
                stage.unlink(missing_ok=True)

    if keep_previous is not None or max_age_seconds is not None:
        _prune_previous(final, keep_previous, max_age_seconds)
    return final.as_posix()

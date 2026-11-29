"""Publish standalone result pages under the path served by the web application."""

import logging
import os
from datetime import datetime
from pathlib import Path
from uuid import uuid4


def _prune_previous(published: Path, keep: int) -> None:
    try:
        previous = []
        for page in published.parent.glob("place_recommendation_*.html"):
            if page != published:
                try:
                    previous.append((page.stat().st_mtime_ns, page))
                except FileNotFoundError:
                    continue
        for _, page in sorted(previous, reverse=True)[keep:]:
            try:
                page.unlink(missing_ok=True)
            except OSError as exc:
                logging.getLogger(__name__).warning("Cannot prune result page %s: %s", page.name, exc)
    except OSError as exc:
        logging.getLogger(__name__).warning("Cannot enumerate result pages: %s", exc)


def write_result_page(content: str, *, keep_previous: int | None = 50) -> str:
    """Publish a complete page. Minimal mode preserves all previously generated pages."""
    directory = Path("workspace/js_src")
    directory.mkdir(parents=True, exist_ok=True)
    while True:
        stamp = datetime.now().strftime("%Y%m%d%H%M%S")
        final = directory / f"place_recommendation_{stamp}_{uuid4().hex[:8]}.html"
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

    if keep_previous is not None:
        _prune_previous(final, keep_previous)
    return final.as_posix()

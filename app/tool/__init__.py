from typing import TYPE_CHECKING

from app.tool.base import BaseTool
from app.tool.tool_collection import ToolCollection

if TYPE_CHECKING:
    from app.tool.meetspot_recommender import CafeRecommender


def __getattr__(name: str):
    if name == "CafeRecommender":
        from app.tool.meetspot_recommender import CafeRecommender

        return CafeRecommender
    raise AttributeError(name)


__all__ = [
    "BaseTool",
    "CafeRecommender",
    "ToolCollection",
]

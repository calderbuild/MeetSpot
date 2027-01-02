"""Meeting-point geometry. All coordinates are (longitude, latitude)."""

import math
from typing import List, Tuple


def geographic_center(
    coordinates: List[Tuple[float, float]]
) -> Tuple[float, float]:
    """计算多个坐标点的中心点（使用球面几何）"""
    if not coordinates:
        raise ValueError("至少需要一个坐标来计算中心点。")

    if len(coordinates) == 1:
        return coordinates[0]

    # 对于两个点，使用球面中点计算
    if len(coordinates) == 2:
        lat1, lng1 = (
            math.radians(coordinates[0][1]),
            math.radians(coordinates[0][0]),
        )
        lat2, lng2 = (
            math.radians(coordinates[1][1]),
            math.radians(coordinates[1][0]),
        )

        dLng = lng2 - lng1

        Bx = math.cos(lat2) * math.cos(dLng)
        By = math.cos(lat2) * math.sin(dLng)

        lat3 = math.atan2(
            math.sin(lat1) + math.sin(lat2),
            math.sqrt((math.cos(lat1) + Bx) * (math.cos(lat1) + Bx) + By * By),
        )
        lng3 = lng1 + math.atan2(By, math.cos(lat1) + Bx)

        return (math.degrees(lng3), math.degrees(lat3))

    # 对于多个点，使用 3D 单位向量球面质心，避免跨越日期变更线或高纬度时失真
    x = y = z = 0.0
    for lng, lat in coordinates:
        lat_rad = math.radians(lat)
        lng_rad = math.radians(lng)
        cos_lat = math.cos(lat_rad)
        x += cos_lat * math.cos(lng_rad)
        y += cos_lat * math.sin(lng_rad)
        z += math.sin(lat_rad)
    n = len(coordinates)
    x /= n
    y /= n
    z /= n
    if math.hypot(x, y, z) < 1e-12:
        avg_lng = sum(lng for lng, _ in coordinates) / n
        avg_lat = sum(lat for _, lat in coordinates) / n
        return (avg_lng, avg_lat)
    hyp = math.hypot(x, y)
    return (math.degrees(math.atan2(y, x)), math.degrees(math.atan2(z, hyp)))


def candidate_grid(
    center: Tuple[float, float], radius_km: float = 1.5, grid_size: int = 3
) -> List[Tuple[float, float]]:
    """在中心点周围生成候选点网格

    Args:
        center: 中心点坐标 (lng, lat)
        radius_km: 搜索半径（公里）
        grid_size: 网格大小（每边的点数，不含中心）
    """
    candidates = []
    lng, lat = center

    # 经纬度偏移量（粗略计算）
    # 纬度1度 ≈ 111km，经度1度 ≈ 111km * cos(lat)
    lat_offset = radius_km / 111.0
    lng_offset = radius_km / (111.0 * math.cos(math.radians(lat)))

    step_lat = lat_offset / grid_size
    step_lng = lng_offset / grid_size

    for i in range(-grid_size, grid_size + 1):
        for j in range(-grid_size, grid_size + 1):
            if i == 0 and j == 0:
                continue  # 跳过中心点
            new_lng = lng + j * step_lng
            new_lat = lat + i * step_lat
            candidates.append((new_lng, new_lat))

    return candidates


EARTH_RADIUS_METERS = 6371000.0


def distance_meters(
    point1: Tuple[float, float], point2: Tuple[float, float]
) -> float:
    lng1, lat1 = math.radians(point1[0]), math.radians(point1[1])
    lng2, lat2 = math.radians(point2[0]), math.radians(point2[1])
    dlat = lat2 - lat1
    dlng = lng2 - lng1
    a = (
        math.sin(dlat / 2) ** 2
        + math.cos(lat1) * math.cos(lat2) * math.sin(dlng / 2) ** 2
    )
    c = 2 * math.asin(min(1.0, math.sqrt(a)))
    return EARTH_RADIUS_METERS * c

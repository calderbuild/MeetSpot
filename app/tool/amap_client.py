"""AMap transport. Upstream URLs can include a server key in their query."""

import aiohttp


class AMapRequestError(RuntimeError):
    pass


async def get_json(endpoint: str, params: dict) -> tuple[int, dict]:
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"https://restapi.amap.com/v3/{endpoint}", params=params) as response:
                return response.status, await response.json() if response.status == 200 else {}
    except Exception as exc:
        raise AMapRequestError(f"AMap {endpoint}: {type(exc).__name__}") from None

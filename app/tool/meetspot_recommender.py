import asyncio
import os
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from pydantic import Field

from app.geography import candidate_grid, distance_meters, geographic_center
from app.logger import logger
from app.ranking import rank_places
from app import result_page
from app.venue_display import normalize_language
from app.tool.base import BaseTool, ToolResult
from app.config import config
from app.tool.google_maps_client import (
    google_geocode as _google_geocode,
    google_search_pois as _google_search_pois,
)
from app.tool.qloo_client import (
    group_heat as qloo_group_heat,
    heat_at,
    rank_venues as qloo_rank_venues,
    resolve_people,
)

# 价格区间 -> Qloo price_level 上限（1-4）；high 不设上限
PRICE_LEVEL_MAX = {"economy": 1, "mid": 2}


class CafeRecommender(BaseTool):
    """场所推荐工具，基于多个地点计算最佳会面位置并推荐周边场所"""

    name: str = "place_recommender"
    description: str = """推荐适合多人会面的场所。
该工具基于多个地点的位置信息，计算最佳会面地点，并推荐附近的各类场所。
工具会生成包含地图和推荐信息的HTML页面，提供详细的场所信息、地理位置和交通建议。
可以搜索各种类型的场所，如咖啡馆、餐厅、商场、电影院、篮球场等。
"""
    parameters: dict = {
        "type": "object",
        "properties": {
            "locations": {
                "type": "array",
                "description": "(必填) 所有参与者的位置描述列表，每个元素为一个地点描述字符串，如['北京朝阳区望京宝星园', '海淀中关村地铁站']",
                "items": {"type": "string"},
            },
            "keywords": {
                "type": "string",
                "description": "(可选) 搜索关键词，如'咖啡馆'、'篮球场'、'电影院'、'商场'等。前端会将选择的场所类型（如“图书馆”）合并到此关键词中。",
                "default": "咖啡馆",
            },
            "place_type": {
                "type": "string",
                "description": "(可选) 场所类型编码，如'050000'(餐饮),'080116'(篮球场),'080601'(电影院),'060100'(商场)等，默认为空。注意：通常前端会将场所类型通过keywords参数传递。",
                "default": "",
            },
            "user_requirements": {
                "type": "string",
                "description": "(可选) 用户的额外需求，如'停车方便'，'环境安静'等",
                "default": "",
            },
        },
        "required": ["locations"],
    }

    # 高德地图API密钥
    api_key: str = Field(default="")
    google_api_key: str = Field(default="")
    # 地图服务 provider：amap（默认，国内）或 google（/en/ 路径国际场景）
    map_provider: str = Field(default="amap")

    # 缓存请求结果以减少API调用（路演模式：极限压缩防止OOM）
    geocode_cache: Dict[str, Dict] = Field(default_factory=dict)
    poi_cache: Dict[str, List] = Field(default_factory=dict)
    GEOCODE_CACHE_MAX: int = 30  # 路演模式：减少到30个地址
    POI_CACHE_MAX: int = 15  # 路演模式：减少到15个POI搜索结果

    async def execute(
        self,
        locations: List[str],
        keywords: str = "咖啡馆",
        place_type: str = "",
        user_requirements: str = "",
        theme: str = "",  # 添加主题参数
        min_rating: float = 0.0,  # 最低评分筛选
        max_distance: int = 100000,  # 最大距离筛选(米)
        price_range: str = "",  # 价格区间筛选
        pre_resolved_coords: List[dict] = None,  # 预解析坐标（来自前端 Autocomplete）
        language: str = "zh",
        commute_budgets: Optional[
            List[Optional[int]]
        ] = None,  # 每人最大可接受通勤分钟数
        transport_mode: str = "TRANSIT",  # Routes API travelMode，仅 Google 路径下生效
        tastes: Optional[List[str]] = None,  # 每人口味文本，与 locations 平行；仅 Google 路径生效
    ) -> ToolResult:
        language = normalize_language(language)
        # 根据语言切换地图 provider：英文走 Google Maps，中文走高德
        # 仅当 GOOGLE_MAPS_API_KEY 已配置时才启用 Google 路径，否则降级到高德保持向后兼容
        import os as _os

        google_key_env = _os.getenv("GOOGLE_MAPS_API_KEY", "")
        if not self.google_api_key:
            if (
                hasattr(config, "google_maps")
                and config.google_maps
                and hasattr(config.google_maps, "api_key")
            ):
                self.google_api_key = config.google_maps.api_key
            elif google_key_env:
                self.google_api_key = google_key_env
        if language == "en" and self.google_api_key:
            self.map_provider = "google"
        else:
            self.map_provider = "amap"
        logger.info(
            f"地图 provider: {self.map_provider} (language={language}, "
            f"google_key_configured={bool(self.google_api_key)})"
        )

        # 尝试从多个来源获取API key（高德 -- 国内场景必需）
        if not self.api_key:
            # 首先尝试从config对象获取
            if (
                hasattr(config, "amap")
                and config.amap
                and hasattr(config.amap, "api_key")
            ):
                self.api_key = config.amap.api_key
            # 如果config不可用，尝试从环境变量获取
            elif not self.api_key:
                self.api_key = _os.getenv("AMAP_API_KEY", "")

        # 高德 key 校验：Google 路径下高德 key 仅作为 fallback，不强制
        if not self.api_key and self.map_provider == "amap":
            logger.error(
                "高德地图API密钥未配置。请在config.toml中设置 amap.api_key 或设置环境变量 AMAP_API_KEY。"
            )
            return ToolResult(output="推荐失败: 高德地图API密钥未配置。")

        try:
            coordinates = []
            location_info = []
            geocode_results = []  # 存储原始 geocode 结果用于后续分析
            failed_locations: List[str] = []

            # 检查是否有预解析坐标（来自前端 Autocomplete 选择）
            if pre_resolved_coords and len(pre_resolved_coords) == len(locations):
                logger.info(
                    f"使用前端预解析坐标，跳过 geocoding: {len(pre_resolved_coords)} 个地点"
                )
                for i, coord in enumerate(pre_resolved_coords):
                    coordinates.append((coord["lng"], coord["lat"]))
                    location_info.append(
                        {
                            "name": locations[i],
                            "formatted_address": coord.get("address", locations[i]),
                            "location": f"{coord['lng']},{coord['lat']}",
                            "lng": coord["lng"],
                            "lat": coord["lat"],
                            "city": coord.get("city", ""),
                        }
                    )
                    geocode_results.append(
                        {
                            "original_location": locations[i],
                            "result": {
                                "formatted_address": coord.get("address", locations[i]),
                                "location": f"{coord['lng']},{coord['lat']}",
                                "city": coord.get("city", ""),
                            },
                        }
                    )
            else:
                # 原有的 geocoding 逻辑
                # 并行地理编码 - 大幅提升性能
                async def geocode_with_delay(location: str, index: int):
                    """带轻微延迟的地理编码，避免API限流"""
                    if index > 0:
                        await asyncio.sleep(
                            0.05 * index
                        )  # 50ms递增延迟，比原来的500ms快10倍
                    return await self._geocode(location)

                # 使用 asyncio.gather 并行执行所有地理编码请求
                geocode_tasks = [
                    geocode_with_delay(loc, i) for i, loc in enumerate(locations)
                ]
                geocode_raw_results = await asyncio.gather(
                    *geocode_tasks, return_exceptions=True
                )

                # 处理结果并检查错误
                for i, (location, result) in enumerate(
                    zip(locations, geocode_raw_results)
                ):
                    if isinstance(result, Exception):
                        logger.error(f"地理编码异常: {location} - {result}")
                        result = None

                    if not result:
                        # 单个地址失败不中止整个请求，先记录，继续解析其余地址
                        failed_locations.append(location)
                        logger.warning(f"地址解析失败: {location}")
                        continue

                    geocode_results.append(
                        {"original_location": location, "result": result}
                    )

                if failed_locations and geocode_results:
                    logger.warning(
                        f"部分地址解析失败，基于其余 {len(geocode_results)} 个地点继续推荐: {failed_locations}"
                    )

                # 智能城市推断：检测是否有地点被解析到完全不同的城市
                if len(geocode_results) > 1:
                    city_hint = self._extract_city_hint(locations)
                    geocode_results = await self._smart_city_inference(
                        locations, geocode_results, city_hint
                    )

                # 处理最终的 geocode 结果
                for item in geocode_results:
                    geocode_result = item["result"]
                    location = item["original_location"]
                    lng, lat = geocode_result["location"].split(",")
                    coordinates.append((float(lng), float(lat)))
                    location_info.append(
                        {
                            "name": location,
                            "formatted_address": geocode_result.get(
                                "formatted_address", location
                            ),
                            "location": geocode_result["location"],
                            "lng": float(lng),
                            "lat": float(lat),
                            "city": geocode_result.get("city", ""),
                        }
                    )

            if not coordinates:
                error_msg = "❌ 未能解析任何有效的地点位置。\n\n"
                error_msg += "🔍 **解析失败的地址：**\n"
                for location in locations:
                    error_msg += f"• {location}\n"
                    enhanced_address = self._enhance_address(location)
                    if enhanced_address != location:
                        error_msg += f"  💡 识别为简称/别名，可尝试完整名称：{enhanced_address}\n"
                    suggestions = self._get_address_suggestions(location)
                    if suggestions:
                        error_msg += f"  💡 建议：{suggestions}\n"
                error_msg += "\n"

                error_msg += "📍 **地址输入检查清单：**\n"
                error_msg += "• **拼写准确性**：确保地名、路名拼写无误\n"
                error_msg += "• **地理层级**：包含省市区信息，如 '北京市海淀区...'\n"
                error_msg += "• **地址完整性**：提供门牌号或具体位置描述\n"
                error_msg += "• **地点真实性**：确认地点确实存在且可被地图服务识别\n\n"
                error_msg += "💡 **推荐格式示例：**\n"
                error_msg += "• **完整地址**：'北京市海淀区中关村大街1号'\n"
                error_msg += "• **知名地标**：'北京大学'、'上海外滩'、'广州塔'\n"
                error_msg += "• **商圈/区域**：'三里屯'、'南京路步行街'、'春熙路'\n"
                error_msg += (
                    "• **交通枢纽**：'北京南站'、'上海虹桥机场'、'广州白云机场'\n\n"
                )
                error_msg += "📝 **多地点输入说明：**\n"
                error_msg += "• **方式一**：在不同输入框中分别填写，如第一个框填'北京大学'，第二个框填'中关村'\n"
                error_msg += "• **方式二**：在一个输入框中用空格分隔，如'北京大学 中关村'（系统会自动拆分）\n"
                error_msg += "• **注意**：完整地址（包含'市'、'区'、'县'）不会被拆分，如'北京市海淀区'\n"
                error_msg += (
                    "\n⚠️ 若地址与网络均正常，请检查高德 API 配额是否耗尽或被限流。\n"
                )
                return ToolResult(output=error_msg)

            # 默认走既有的纯几何中点（快、无额外 API 调用，行为与之前完全一致）；
            # 仅当调用方提供了至少一个参与者的通勤预算、且当前是 Google 路径时，才切到
            # 会追加真实通勤时间核验的智能中心点算法（见 _calculate_smart_center）。真实
            # 通勤校验只支持 Google Routes API，高德路径下 _verify_commute_fairness 本身
            # 也会短路返回 None，但这里提前按 provider 拦截，避免高德请求白白多打一轮
            # 3x3 网格候选的 POI 搜索（曾在联调时触发高德 QPS 限流）
            people = await self._resolve_group_tastes(locations, tastes)
            # 热力只依赖几何中心，和通勤核验（Google Routes）并发跑
            heat_task = (
                asyncio.ensure_future(
                    qloo_group_heat(geographic_center(coordinates), people)
                )
                if people
                else None
            )

            center_evaluation: Optional[Dict] = None
            if (
                commute_budgets
                and any(b for b in commute_budgets if b)
                and self.map_provider == "google"
            ):
                participant_names = [loc.get("name", "") for loc in location_info]
                center_point, center_evaluation = await self._calculate_smart_center(
                    coordinates,
                    keywords=keywords,
                    commute_budgets=commute_budgets,
                    transport_mode=transport_mode,
                    participant_names=participant_names,
                )
            else:
                center_point = geographic_center(coordinates)
            fair_heat: Dict[str, Dict] = await heat_task if heat_task else {}
            if fair_heat and center_evaluation:
                center_point = self._prefer_taste_heat(
                    center_evaluation.get("commute_check"), fair_heat, center_point
                )

            taste = None
            if people:
                taste = await qloo_rank_venues(
                    center_point,
                    keywords,
                    people,
                    price_level_max=PRICE_LEVEL_MAX.get(price_range),
                )

            # 处理多个关键词的搜索
            keywords_list = [kw.strip() for kw in keywords.split() if kw.strip()]

            searched_places = []

            # 有口味排序结果时，候选直接来自 Qloo（已按最不满意的人排好），不再搜 Google
            if taste:
                searched_places = taste["ranked"]
            # 如果有多个关键词，使用并发搜索提高性能
            elif len(keywords_list) > 1:
                logger.info(f"多场景并发搜索: {keywords_list}")

                # 创建并发搜索任务
                async def search_keyword(keyword):
                    logger.info(f"开始搜索场景: '{keyword}'")
                    places = await self._search_pois(
                        f"{center_point[0]},{center_point[1]}",
                        keyword,
                        radius=5000,
                        types="",
                    )
                    if places:
                        # 为每个场所添加来源标记
                        for place in places:
                            place["_source_keyword"] = keyword
                        logger.info(f"'{keyword}' 找到 {len(places)} 个结果")
                        return places
                    else:
                        logger.info(f"'{keyword}' 未找到结果")
                        return []

                # 并发执行所有搜索
                tasks = [search_keyword(keyword) for keyword in keywords_list]
                results = await asyncio.gather(*tasks, return_exceptions=True)

                # 合并结果
                all_places = []
                for i, result in enumerate(results):
                    if isinstance(result, Exception):
                        logger.error(f"搜索 '{keywords_list[i]}' 时出错: {result}")
                    elif result:
                        all_places.extend(result)

                # 去重（基于场所名称和坐标位置，更宽松的去重策略）
                seen = set()
                unique_places = []
                for place in all_places:
                    # 使用名称和坐标进行去重，而不是地址（地址可能格式不同）
                    location = place.get("location", "")
                    name = place.get("name", "")
                    identifier = f"{name}_{location}"

                    if identifier not in seen:
                        seen.add(identifier)
                        unique_places.append(place)

                searched_places = unique_places
                logger.info(f"多场景搜索完成，去重后共 {len(searched_places)} 个结果")
            else:
                # 单个关键词的传统搜索
                searched_places = await self._search_pois(
                    f"{center_point[0]},{center_point[1]}",
                    keywords,
                    radius=5000,
                    types=place_type,
                )

            # Fallback机制：确保始终有推荐结果
            fallback_used = False
            fallback_keyword = None

            if not searched_places:
                logger.info(
                    f"使用 keywords '{keywords}' 和 types '{place_type}' 未找到结果，尝试仅使用 keywords 进行搜索。"
                )
                searched_places = await self._search_pois(
                    f"{center_point[0]},{center_point[1]}",
                    keywords,
                    radius=5000,
                    types="",
                )

            # 如果仍无结果，启用 Fallback 搜索
            if not searched_places:
                logger.info(f"'{keywords}' 无结果，启用 Fallback 搜索机制")
                fallback_categories = ["餐厅", "咖啡馆", "商场", "美食"]

                for fallback_kw in fallback_categories:
                    if fallback_kw != keywords:  # 避免重复搜索
                        searched_places = await self._search_pois(
                            f"{center_point[0]},{center_point[1]}",
                            fallback_kw,
                            radius=5000,
                            types="",
                        )
                        if searched_places:
                            fallback_used = True
                            fallback_keyword = fallback_kw
                            logger.info(
                                f"Fallback 成功：使用 '{fallback_kw}' 找到 {len(searched_places)} 个结果"
                            )
                            break

            # 如果 Fallback 也失败，扩大搜索半径到不限制（API最大50km）
            if not searched_places:
                logger.info("Fallback 类别无结果，尝试不限距离搜索")
                searched_places = await self._search_pois(
                    f"{center_point[0]},{center_point[1]}",
                    "餐厅",
                    radius=50000,
                    types="",
                )
                if searched_places:
                    fallback_used = True
                    fallback_keyword = "餐厅（扩大范围）"
                    logger.info(f"扩大范围搜索成功：找到 {len(searched_places)} 个结果")

            # 如果所有尝试都失败，返回错误（极端情况）
            if not searched_places:
                center_lng, center_lat = center_point
                error_msg = "在该区域未能找到任何推荐场所。\n\n"
                error_msg += f"搜索中心点：({center_lng:.4f}, {center_lat:.4f})\n"
                error_msg += "该区域可能较为偏远，建议选择更靠近市中心的地点。\n"
                error_msg += "若地址与网络均正常，请检查高德 API 配额是否耗尽或被限流。"
                return ToolResult(output=error_msg)

            recommended_places = rank_places(
                searched_places,
                center_point,
                user_requirements,
                keywords,
                min_rating=min_rating,
                max_distance=max_distance,
                price_range=price_range,
                language=language,
            )
            if taste:
                # _rank_places 只负责补齐展示字段，最终顺序以口味公平排序为准
                recommended_places.sort(key=lambda p: p["_taste"]["rank"])
                for place in recommended_places:
                    place["_recommendation_reason"] = result_page.taste_reason(place)

            skipped_notice = ""
            if failed_locations:
                skipped_text = "、".join(failed_locations)
                if language == "en":
                    skipped_notice = (
                        '<div class="fallback-notice"><i class="bx bx-info-circle"></i>'
                        '<span class="fallback-notice-text">Note: '
                        f"{len(failed_locations)} address(es) could not be parsed and were skipped: "
                        f"{skipped_text}</span></div>"
                    )
                else:
                    skipped_notice = (
                        '<div class="fallback-notice"><i class="bx bx-info-circle"></i>'
                        '<span class="fallback-notice-text">注意：'
                        f"{len(failed_locations)} 个地址解析失败，已跳过："
                        f"{skipped_text}</span></div>"
                    )

            html_path = await result_page.ResultPage(
                location_info,
                recommended_places,
                center_point,
                user_requirements,
                keywords,
                theme,
                fallback_used,
                fallback_keyword,
                skipped_notice=skipped_notice,
                language=language,
                commute_check=(center_evaluation or {}).get("commute_check"),
                taste_html=result_page.render_taste_html(people, taste, fair_heat)
                + (result_page.render_agent_html(locations, keywords, tastes) if taste else ""),
                heat_cells=result_page.top_heat_cells(fair_heat, center_point),
                map_provider=self.map_provider,
                google_api_key=self.google_api_key,
                participant_locations=[
                    loc.get("formatted_address", loc.get("address", "")) for loc in location_info
                ],
            ).write()
            result_text = result_page.format_result_text(
                location_info,
                recommended_places,
                html_path,
                keywords,
                fallback_used,
                fallback_keyword,
                skipped_locations=failed_locations,
                language=language,
            )
            return ToolResult(output=result_text)

        except Exception as e:
            logger.exception(f"场所推荐过程中发生错误: {str(e)}")
            return ToolResult(output=f"推荐失败: {str(e)}")

    def _enhance_address(self, address: str) -> str:
        """对输入地址做轻量增强，减少歧义。

        这里只做“简称/别名 -> 更完整的查询词”转换。
        主解析逻辑应在 `_geocode` / `_smart_city_inference` 中完成。
        """
        if not address:
            return address

        normalized = address.strip()

        alias_to_fullname: Dict[str, str] = {
            # 常见高校简称
            "北大": "北京市海淀区北京大学",
            "清华": "北京市海淀区清华大学",
            "人大": "北京市海淀区中国人民大学",
            "北师大": "北京市海淀区北京师范大学",
            "复旦": "上海市杨浦区复旦大学",
            "上交": "上海市闵行区上海交通大学",
            "浙大": "浙江省杭州市浙江大学",
            "中大": "广东省广州市中山大学",
            "华工": "广东省广州市华南理工大学",
            "华科": "湖北省武汉市华中科技大学",
        }

        mapped = alias_to_fullname.get(normalized)
        if mapped:
            logger.info(f"地址别名映射: '{normalized}' -> '{mapped}'")
            return mapped

        return normalized

    def _extract_city_hint(self, locations: List[str]) -> str:
        """从输入地点中抽取城市提示（用于 citylimit）。"""
        city_keywords = [
            "北京",
            "上海",
            "广州",
            "深圳",
            "杭州",
            "南京",
            "武汉",
            "成都",
            "西安",
            "天津",
            "重庆",
            "苏州",
            "长沙",
            "郑州",
            "济南",
            "青岛",
            "大连",
            "厦门",
            "福州",
            "昆明",
        ]

        votes: Dict[str, int] = {}
        for loc in locations:
            if not loc:
                continue
            full_loc = self._enhance_address(loc)
            for city in city_keywords:
                if city in loc or city in full_loc:
                    votes[city] = votes.get(city, 0) + 1

        if not votes:
            return ""

        best_city = max(votes, key=votes.get)
        logger.info(f"城市提示投票: {votes} -> '{best_city}'")
        return best_city

    async def _geocode_via_poi(
        self, address: str, city_hint: str = ""
    ) -> Optional[Dict[str, Any]]:
        """使用 AMap POI 文本检索优先解析地点。"""
        keyword = self._enhance_address(address)
        if not keyword:
            return None

        url = "https://restapi.amap.com/v3/place/text"
        params: Dict[str, Any] = {
            "key": self.api_key,
            "keywords": keyword,
            "offset": 5,
            "extensions": "base",
        }
        if city_hint:
            params["city"] = city_hint
            params["citylimit"] = "true"

        try:
            async with aiohttp.ClientSession() as session:
                async with session.get(url, params=params) as response:
                    if response.status != 200:
                        return None
                    data = await response.json()

            if data.get("info") == "CUQPS_HAS_EXCEEDED_THE_LIMIT":
                return None
            if data.get("status") != "1" or not data.get("pois"):
                return None

            poi = self._select_best_poi(data["pois"], keyword, city_hint)
            if not poi:
                return None

            return {
                "location": poi.get("location", ""),
                "formatted_address": (poi.get("address") or "")
                or poi.get("name", address),
                "city": poi.get("cityname", ""),
                "province": poi.get("pname", ""),
                "district": poi.get("adname", ""),
                "name": poi.get("name", address),
                "_source": "poi",
            }
        except Exception:
            return None

    def _select_best_poi(
        self, pois: List[Dict], keyword: str, city_hint: str
    ) -> Optional[Dict]:
        if not pois:
            return None

        keyword_lower = keyword.lower()

        for poi in pois:
            if poi.get("name", "").lower() == keyword_lower:
                return poi

        if city_hint:
            for poi in pois:
                if keyword_lower in poi.get(
                    "name", ""
                ).lower() and city_hint in poi.get("cityname", ""):
                    return poi

        for poi in pois:
            if keyword_lower in poi.get("name", "").lower():
                return poi

        return pois[0]

    def _get_address_suggestions(self, address: str) -> str:
        """根据输入的地址提供智能建议"""
        suggestions = []

        # 检查是否包含常见的模糊词汇
        vague_terms = {
            "大学": "**请输入完整大学名称**，如 '北京大学'、'清华大学'、'复旦大学'",
            "学校": "**请输入具体学校全名**，如 '北京市第一中学'、'上海交通大学附属中学'",
            "医院": "**请输入完整医院名称**，如 '北京协和医院'、'上海华山医院'",
            "商场": "**请输入具体商场名称**，如 '王府井百货大楼'、'上海环球港'",
            "火车站": "**请输入完整站名**，如 '北京站'、'上海虹桥站'、'广州南站'",
            "机场": "**请输入完整机场名称**，如 '北京首都国际机场'、'上海浦东国际机场'",
            "公园": "**请输入具体公园名称**，如 '颐和园'、'中山公园'、'西湖公园'",
            "广场": "**请输入具体广场名称**，如 '天安门广场'、'人民广场'",
            "地铁站": "**请输入完整地铁站名**，如 '中关村地铁站'、'人民广场地铁站'",
            "购物中心": "**请输入具体购物中心名称**，如 '北京apm'、'上海iapm'",
        }

        for term, suggestion in vague_terms.items():
            if term in address:
                suggestions.append(f"• {suggestion}")

        # 检查是否只是城市名
        major_cities = [
            "北京",
            "上海",
            "广州",
            "深圳",
            "杭州",
            "南京",
            "武汉",
            "成都",
            "西安",
            "天津",
        ]
        if address in major_cities:
            suggestions.append(
                f"• **城市名过于宽泛**，请添加具体区域，如 '{address}市海淀区中关村'"
            )
            suggestions.append(
                f"• **或使用知名地标**，如 '{address}大学'、'{address}火车站'、'{address}机场'"
            )
            suggestions.append(
                f"• **推荐格式**：'{address}市 + 区县 + 街道/地标'，如 '{address}市朝阳区三里屯'"
            )

        # 检查长度
        if len(address) <= 2:
            suggestions.append("• **地址过于简短**，请提供更详细的信息")
            suggestions.append(
                "• **标准格式**：'省市 + 区县 + 具体地点'，如 '北京市海淀区中关村大街'"
            )
            suggestions.append(
                "• **或使用完整地标名**：如 '北京大学'、'天安门广场'、'上海外滩'"
            )
        elif len(address) <= 4:
            suggestions.append("• **地址信息不够具体**，建议添加更多细节")
            suggestions.append(
                "• **如果是地标**：请使用完整名称，如 '北京大学' 而非 '北大'"
            )
            suggestions.append(
                "• **如果是地址**：请添加区县信息，如 '海淀区' + 您的地址"
            )

        # 通用建议
        if not suggestions:
            suggestions.extend(
                [
                    "• **请输入具体地址**：如 '北京市海淀区中关村大街1号'",
                    "• **使用知名地标**：如 '北京大学'、'天安门广场'、'上海外滩'",
                    "• **添加省市区信息**：如 '北京市朝阳区三里屯'",
                    "• **使用完整建筑名**：如 '王府井百货大楼'、'北京协和医院'",
                    "• **检查拼写准确性**：确保地名无错别字",
                    "• **尝试官方全称**：避免使用简称或昵称",
                ]
            )
        else:
            # 如果有特定建议，添加通用的具体地址要求
            suggestions.insert(0, "• **请输入更具体的地址信息**")

        # 添加多地点输入说明
        suggestions.append("")
        suggestions.append("📝 **多地点输入提示：**")
        suggestions.append("• 可在一个输入框中用空格分隔多个地点，如 '北京大学 中关村'")
        suggestions.append("• 或在不同输入框中分别填写每个地点")
        suggestions.append("• 完整地址（含'市'、'区'、'县'）不会被自动拆分")

        return "\n".join(suggestions)

    async def _geocode(self, address: str) -> Optional[Dict[str, Any]]:
        if address in self.geocode_cache:
            return self.geocode_cache[address]

        # /en/ 国际场景：走 Google Geocoding
        if self.map_provider == "google":
            result = await _google_geocode(address, api_key=self.google_api_key)
            if result:
                if len(self.geocode_cache) >= self.GEOCODE_CACHE_MAX:
                    oldest_key = next(iter(self.geocode_cache))
                    del self.geocode_cache[oldest_key]
                self.geocode_cache[address] = result
                return result
            logger.warning(f"Google Geocoding 失败，地址: {address}")
            return None

        # 确保API密钥已设置
        if not self.api_key:
            if (
                hasattr(config, "amap")
                and config.amap
                and hasattr(config.amap, "api_key")
            ):
                self.api_key = config.amap.api_key
            else:
                logger.error("高德地图API密钥未配置")
                return None

        # 先尝试 POI 文本检索，降低同名跨城误解析
        poi_city_hint = ""
        poi_result = await self._geocode_via_poi(address, city_hint=poi_city_hint)
        if poi_result and poi_result.get("location"):
            if len(self.geocode_cache) >= self.GEOCODE_CACHE_MAX:
                oldest_key = next(iter(self.geocode_cache))
                del self.geocode_cache[oldest_key]
            self.geocode_cache[address] = poi_result
            return poi_result

        # POI 不可用时回退到 Geocode
        enhanced_address = self._enhance_address(address)

        url = "https://restapi.amap.com/v3/geocode/geo"
        params = {"key": self.api_key, "address": enhanced_address, "output": "json"}

        # 重试机制，最多重试3次（优化延迟以提升性能）
        max_retries = 3
        for attempt in range(max_retries):
            try:
                # 首次请求无延迟，重试时添加较短延迟
                if attempt > 0:
                    await asyncio.sleep(0.2 * attempt)  # 200ms递增延迟（优化：原为1s）

                async with aiohttp.ClientSession() as session:
                    async with session.get(url, params=params) as response:
                        if response.status != 200:
                            logger.error(
                                f"高德地图API地理编码请求失败: {response.status}, 地址: {address}, 尝试: {attempt + 1}"
                            )
                            if attempt == max_retries - 1:
                                return None
                            continue

                        data = await response.json()

                        # 检查API限制错误
                        if data.get("info") == "CUQPS_HAS_EXCEEDED_THE_LIMIT":
                            logger.warning(
                                f"API并发限制超出，地址: {address}, 尝试: {attempt + 1}, 等待后重试"
                            )
                            if attempt == max_retries - 1:
                                logger.error(
                                    f"地理编码失败: API并发限制超出，地址: {address}"
                                )
                                return None
                            await asyncio.sleep(
                                0.5 * (attempt + 1)
                            )  # 500ms延迟（优化：原为2s）
                            continue

                        if data["status"] != "1" or not data["geocodes"]:
                            logger.error(
                                f"地理编码失败: {data.get('info', '未知错误')}, 地址: {address}"
                            )
                            return None

                        result = data["geocodes"][0]
                        # 缓存大小限制：超限时删除最旧的条目
                        if len(self.geocode_cache) >= self.GEOCODE_CACHE_MAX:
                            oldest_key = next(iter(self.geocode_cache))
                            del self.geocode_cache[oldest_key]
                        self.geocode_cache[address] = result
                        return result

            except Exception as e:
                logger.error(
                    f"地理编码请求异常: {str(e)}, 地址: {address}, 尝试: {attempt + 1}"
                )
                if attempt == max_retries - 1:
                    return None
                await asyncio.sleep(
                    0.2 * (attempt + 1)
                )  # 200ms递增延迟（优化：原为1s）

        return None

    async def _smart_city_inference(
        self,
        original_locations: List[str],
        geocode_results: List[Dict],
        city_hint: str = "",
    ) -> List[Dict]:
        """智能城市推断：检测并修正被解析到错误城市的地点

        当用户输入简短地名（如"国贸"）时，高德API可能将其解析到全国任何同名地点。
        此方法检测这种情况，并尝试用其他地点的城市信息重新解析。
        """
        if len(geocode_results) < 2:
            return geocode_results

        # 提取所有地点的城市和坐标
        cities = []
        coords = []
        for item in geocode_results:
            result = item["result"]
            city = result.get("city", "") or result.get("province", "")
            cities.append(city)
            lng, lat = result["location"].split(",")
            coords.append((float(lng), float(lat)))

        # 如果输入本身是跨城（例如：北京 + 广州），不要强行拉到同一城市。
        # 只在“同城为主、少数点明显跑偏”的场景做纠正。
        from collections import Counter

        city_counts = Counter(cities)
        if not city_counts:
            return geocode_results

        # 明确给出的城市提示代表用户意图，出现跨城时直接跳过纠正。
        if city_hint and sum(1 for c in cities if city_hint in c) < len(cities):
            return geocode_results

        # 若城市分布很分散（例如 1:1 或 1:1:1），无法可靠判断“主城市”，直接跳过纠正。
        most_common = city_counts.most_common(2)
        if len(most_common) == 1:
            main_city, main_count = most_common[0]
        else:
            (main_city, main_count), (_, second_count) = most_common
            if main_count == second_count:
                return geocode_results

        # 如果所有地点都在同一城市，无需修正
        if main_count == len(cities):
            return geocode_results

        # 主城市占比过低（< 60%）时，不做纠正，避免跨城输入被误拉同城
        if main_count / len(cities) < 0.6:
            return geocode_results

        # 当地点数量较少时，如果更像是跨城输入，直接跳过纠正。
        # 典型情况：两地相距很远（例如北京 + 广州），不应强行拉同城。
        if len(cities) <= 2:
            if (
                len(coords) == 2
                and distance_meters(coords[0], coords[1]) > 300000
            ):
                return geocode_results

        # 允许纠正的前提：城市提示（如果有）必须与主城市一致
        if city_hint and city_hint not in main_city:
            return geocode_results

        # 检测异常地点：距离其他地点过远（超过500公里）
        updated_results = []
        for i, item in enumerate(geocode_results):
            result = item["result"]
            location = item["original_location"]
            current_city = cities[i]

            # 计算与其他地点的平均距离
            if len(coords) > 1:
                other_coords = [c for j, c in enumerate(coords) if j != i]
                avg_distance = sum(
                    distance_meters(coords[i], c) for c in other_coords
                ) / len(other_coords)

                # 如果当前地点距离其他地点平均超过100公里，且城市不同，尝试重新解析
                if (
                    avg_distance > 100000 and current_city != main_city
                ):  # 100km = 100000m
                    logger.warning(
                        f"检测到地点 '{location}' 被解析到远离其他地点的城市 "
                        f"({current_city})，尝试用 {main_city} 重新解析"
                    )

                    # 尝试用主流城市名作为前缀重新解析
                    new_address = f"{main_city}{location}"
                    new_result = await self._geocode(new_address)

                    if new_result:
                        new_lng, new_lat = new_result["location"].split(",")
                        new_coord = (float(new_lng), float(new_lat))
                        # 检查新结果是否更合理（距离其他地点更近）
                        new_avg_distance = sum(
                            distance_meters(new_coord, c) for c in other_coords
                        ) / len(other_coords)

                        if new_avg_distance < avg_distance:
                            logger.info(
                                f"成功将 '{location}' 重新解析为 {new_result.get('formatted_address')}"
                            )
                            updated_results.append(
                                {"original_location": location, "result": new_result}
                            )
                            continue

            updated_results.append(item)

        return updated_results

    async def _calculate_smart_center(
        self,
        coordinates: List[Tuple[float, float]],
        keywords: str = "咖啡馆",
        commute_budgets: Optional[List[Optional[int]]] = None,
        transport_mode: str = "TRANSIT",
        participant_names: Optional[List[str]] = None,
    ) -> Tuple[Tuple[float, float], Dict]:
        """智能中心点算法 - 考虑 POI 密度、交通便利性和公平性

        算法步骤：
        1. 计算几何中心作为基准点
        2. 在基准点周围生成候选点网格
        3. 评估每个候选点：POI 密度 + 交通便利性 + 公平性
        4. 若提供 commute_budgets，对评分最高的 top 3 候选追加一轮真实通勤时间核验
           （见 _verify_commute_fairness），用查到的真实通勤时间而非直线距离做最终裁决
        5. 返回最优中心点

        Args:
            commute_budgets: 与 coordinates 平行的每人最大可接受通勤分钟数列表，元素为 None
                表示该参与者不设限；整体为 None 或全 None 时跳过通勤核验，行为与之前完全一致
            transport_mode: Routes API travelMode，默认 "TRANSIT"
            participant_names: 与 coordinates 平行的参与者名称（用于推理链展示，可选）

        Returns:
            (最优中心点坐标, 评估详情)；提供了 commute_budgets 时，评估详情里多一个
            "commute_check" 键，记录每个候选被接受/拒绝的真实通勤时间与原因
        """
        logger.info("使用智能中心点算法")

        # 1. 计算几何中心
        geo_center = geographic_center(coordinates)
        logger.info(f"几何中心: {geo_center}")

        # 2. 生成候选点网格（在几何中心周围 1.5km 范围内）
        # grid_size=1 即 3x3 网格，减少候选数，避免高德 QPS 超限
        candidates = candidate_grid(
            geo_center, radius_km=1.5, grid_size=1
        )
        candidates.insert(0, geo_center)  # 几何中心作为第一个候选

        logger.info(f"生成了 {len(candidates)} 个候选中心点")

        # 3. 评估每个候选点（POI 密度 + 交通便利性 + 直线距离公平性，不涉及真实通勤时间）
        best_candidate = geo_center
        best_score = -1
        evaluation_results = []

        for candidate in candidates:
            score, details = await self._evaluate_center_candidate(
                candidate, coordinates, keywords
            )
            evaluation_results.append(
                {"point": candidate, "score": score, "details": details}
            )

            if score > best_score:
                best_score = score
                best_candidate = candidate

        # 排序结果
        evaluation_results.sort(key=lambda x: x["score"], reverse=True)

        # 4. 可选：用真实通勤时间核验评分最高的 top 3 候选，一次批量调用覆盖全部组合
        commute_check = None
        if (
            commute_budgets
            and any(b for b in commute_budgets if b)
            and len(coordinates) == len(commute_budgets)
        ):
            top_candidates = [r["point"] for r in evaluation_results[:3]]
            commute_check = await self._verify_commute_fairness(
                top_candidates=top_candidates,
                participant_coords=coordinates,
                commute_budgets=commute_budgets,
                transport_mode=transport_mode,
                participant_names=participant_names or [],
            )
            if commute_check and commute_check.get("winner_point"):
                best_candidate = commute_check["winner_point"]
                best_score = next(
                    (
                        r["score"]
                        for r in evaluation_results
                        if r["point"] == best_candidate
                    ),
                    best_score,
                )

        logger.info(f"最优中心点: {best_candidate}, 评分: {best_score:.1f}")

        result_details = {
            "geo_center": geo_center,
            "best_candidate": best_candidate,
            "best_score": best_score,
            "all_candidates": evaluation_results[:5],  # 返回前5个
        }
        if commute_check:
            result_details["commute_check"] = commute_check
        return best_candidate, result_details

    async def _verify_commute_fairness(
        self,
        top_candidates: List[Tuple[float, float]],
        participant_coords: List[Tuple[float, float]],
        commute_budgets: List[Optional[int]],
        transport_mode: str,
        participant_names: List[str],
    ) -> Optional[Dict]:
        """用真实通勤时间核验候选中心点，替代 _evaluate_center_candidate 里的直线距离代理。

        只在 Google 路径下生效（self.map_provider == "google"，即 GOOGLE_MAPS_API_KEY 已配置且
        language="en"），一次 computeRouteMatrix 调用覆盖 len(participant_coords) x len(top_candidates)
        全部组合。任何失败（key 未配置、API 报错、超出批量上限）都静默返回 None，上游据此保留
        原有 POI/直线距离评分选出的候选，不阻断主流程——这是"核验不到就不核验"，不是"核验失败就报错"。

        Returns:
            None（跳过核验）或 {"transport_mode", "attempts": [...], "winner_point", "winner_index"}，
            attempts 里每个候选记录 accepted / durations / violations，供推理链 HTML 展示。
        """
        if self.map_provider != "google":
            return None

        from app.tool.google_directions_client import google_route_matrix

        matrix = await google_route_matrix(
            origins=participant_coords,
            destinations=top_candidates,
            mode=transport_mode,
        )
        if not matrix:
            return None

        def _label(idx: int) -> str:
            if idx < len(participant_names) and participant_names[idx]:
                return participant_names[idx]
            return f"Participant {idx + 1}"

        attempts = []
        winner_point = None
        winner_index = None
        # (违规人数, 总超时分钟数, 候选序号) —— 先比人数再比超时总量，人数相同时
        # 优先选总体超时更少的候选，而不是恒定选第一个（联调时用真实纽约三地址
        # 复现过三个候选违规人数打平的情况，若只按人数会固定落在评分最差的候选上）
        least_violations: Optional[Tuple[int, float, int]] = None

        for cand_idx, candidate in enumerate(top_candidates):
            durations = []
            violations = []
            for elem in matrix:
                if elem.get("destination_index") != cand_idx:
                    continue
                p_idx = elem.get("origin_index", 0)
                budget = (
                    commute_budgets[p_idx] if p_idx < len(commute_budgets) else None
                )
                duration_minutes = (
                    round(elem["duration_seconds"] / 60, 1)
                    if elem.get("ok") and elem.get("duration_seconds") is not None
                    else None
                )
                durations.append(
                    {"participant": _label(p_idx), "duration_minutes": duration_minutes}
                )
                if budget and (duration_minutes is None or duration_minutes > budget):
                    violations.append(
                        {
                            "participant": _label(p_idx),
                            "duration_minutes": duration_minutes,
                            "budget_minutes": budget,
                        }
                    )

            attempts.append(
                {
                    "label": f"Candidate {cand_idx + 1}"
                    + (" (geometric center)" if cand_idx == 0 else ""),
                    "accepted": len(violations) == 0,
                    "point": candidate,
                    "durations": durations,
                    "violations": violations,
                }
            )

            if not violations and winner_point is None:
                winner_point = candidate
                winner_index = cand_idx
            # 路线查不到（duration_minutes=None）不能当 0 分钟算，否则 "0 - 预算" 是负数，
            # 会让一个根本到不了的候选在总超时排序里显得比"到得了但慢"的候选更优
            total_overage = sum(
                (
                    float("inf")
                    if v["duration_minutes"] is None
                    else v["duration_minutes"] - v["budget_minutes"]
                )
                for v in violations
            )
            score = (len(violations), total_overage, cand_idx)
            if least_violations is None or score < least_violations:
                least_violations = score

        if winner_point is None and least_violations is not None:
            # 没有候选完全满足所有人预算，退而求其次选violations更少、次选总超时更少的候选，
            # attempts 里如实记录了它仍违反了谁的预算，不是静默妥协
            winner_index = least_violations[2]
            winner_point = top_candidates[winner_index]

        return {
            "transport_mode": transport_mode,
            "attempts": attempts,
            "winner_point": winner_point,
            "winner_index": winner_index,
        }

    async def _evaluate_center_candidate(
        self,
        candidate: Tuple[float, float],
        participant_coords: List[Tuple[float, float]],
        keywords: str,
    ) -> Tuple[float, Dict]:
        """评估候选中心点的质量

        评分维度（满分100）：
        - POI 密度: 40分 - 周边是否有足够的目标场所
        - 交通便利性: 30分 - 是否靠近地铁站/公交站
        - 公平性: 30分 - 对所有参与者是否公平（最小化最大距离）
        """
        lng, lat = candidate
        location_str = f"{lng},{lat}"

        scores = {"poi_density": 0, "transit": 0, "fairness": 0}
        details = {}

        # 1. POI 密度评分（40分）
        try:
            # 搜索目标场所
            pois = await self._search_pois(
                location=location_str, keywords=keywords, radius=1500, offset=10
            )
            poi_count = len(pois)

            # 评分：0个=0分，5个=20分，10个=40分
            scores["poi_density"] = min(40, poi_count * 4)
            details["poi_count"] = poi_count

        except Exception as e:
            logger.debug(f"POI 搜索失败: {e}")
            scores["poi_density"] = 10  # 给个基础分

        # 2. 交通便利性评分（30分）
        try:
            # 搜索地铁站
            transit_pois = await self._search_pois(
                location=location_str, keywords="地铁站", radius=1000, offset=5
            )
            transit_count = len(transit_pois)

            # 有地铁站得高分
            if transit_count >= 2:
                scores["transit"] = 30
            elif transit_count == 1:
                scores["transit"] = 20
            else:
                # 搜索公交站
                bus_pois = await self._search_pois(
                    location=location_str, keywords="公交站", radius=500, offset=5
                )
                scores["transit"] = min(15, len(bus_pois) * 5)

            details["transit_count"] = transit_count

        except Exception as e:
            logger.debug(f"交通搜索失败: {e}")
            scores["transit"] = 10

        # 3. 公平性评分（30分）
        distances = []
        for coord in participant_coords:
            dist = distance_meters(candidate, coord)
            distances.append(dist)

        max_distance = max(distances) if distances else 0
        avg_distance = sum(distances) / len(distances) if distances else 0

        # 最大距离越小越好，基于 3km 作为基准
        # max_dist <= 1km: 30分, 2km: 20分, 3km: 10分, >3km: 5分
        if max_distance <= 1000:
            scores["fairness"] = 30
        elif max_distance <= 2000:
            scores["fairness"] = 25 - (max_distance - 1000) / 200
        elif max_distance <= 3000:
            scores["fairness"] = 15 - (max_distance - 2000) / 200
        else:
            scores["fairness"] = max(5, 10 - (max_distance - 3000) / 500)

        details["max_distance"] = max_distance
        details["avg_distance"] = avg_distance
        details["distances"] = distances

        total_score = sum(scores.values())
        details["scores"] = scores

        return total_score, details

    async def _search_pois(
        self,
        location: str,
        keywords: str,
        radius: int = 2000,
        types: str = "",
        offset: int = 20,
    ) -> List[Dict]:
        cache_key = f"{self.map_provider}_{location}_{keywords}_{radius}_{types}"
        if cache_key in self.poi_cache:
            return self.poi_cache[cache_key]

        # /en/ 国际场景：走 Google Places API（结果已归一化为高德 POI 格式）
        if self.map_provider == "google":
            pois = await _google_search_pois(
                location=location,
                keywords=keywords,
                radius=radius,
                types=types,
                offset=offset,
                api_key=self.google_api_key,
            )
            if len(self.poi_cache) >= self.POI_CACHE_MAX:
                oldest_key = next(iter(self.poi_cache))
                del self.poi_cache[oldest_key]
            self.poi_cache[cache_key] = pois
            return pois

        url = "https://restapi.amap.com/v3/place/around"
        params = {
            "key": self.api_key,
            "location": location,
            "keywords": keywords,
            "radius": radius,
            "offset": offset,
            "page": 1,
            "extensions": "all",
        }
        if types:
            params["types"] = types

        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params) as response:
                if response.status != 200:
                    logger.error(
                        f"高德地图POI搜索失败: {response.status}"
                    )
                    return []
                data = await response.json()
                if data["status"] != "1":
                    logger.error(
                        f"POI搜索API返回错误: {data.get('info', '未知错误')}"
                    )
                    return []
                pois = data.get("pois", [])
                # 缓存大小限制：超限时删除最旧的条目
                if len(self.poi_cache) >= self.POI_CACHE_MAX:
                    oldest_key = next(iter(self.poi_cache))
                    del self.poi_cache[oldest_key]
                self.poi_cache[cache_key] = pois
                return pois

    # ========== Qloo 多人口味公平 ==========

    async def _resolve_group_tastes(
        self, locations: List[str], tastes: Optional[List[str]]
    ) -> List[Dict]:
        """只在 Google 路径 + 至少一人填了口味 + 配了 QLOO_API_KEY 时启用。

        返回空列表 = 不启用，请求的行为与没有口味功能时完全一致。
        Qloo 的口味信号在国内数据上返回 0 条（2026-10-03 实测北京五道口），所以高德路径不接。
        """
        if (
            self.map_provider != "google"
            or not tastes
            or not any((t or "").strip() for t in tastes)
            or not os.getenv("QLOO_API_KEY")
        ):
            return []
        names = [f"Person {i + 1}" for i in range(len(locations))]
        padded = [(tastes[i] if i < len(tastes) else "") or "" for i in range(len(names))]
        return await resolve_people(names, padded)

    @staticmethod
    def _prefer_taste_heat(
        commute_check: Optional[Dict],
        fair_heat: Dict[str, Dict],
        current: Tuple[float, float],
    ) -> Tuple[float, float]:
        """通勤都达标的候选中心有多个时，选口味公平热度最高的那个。

        热度只在通勤达标的候选之间排先后，不推翻通勤核验（热力图头部饱和在 0.95 左右，
        单独拿来定中心点区分度不够）。
        """
        if not commute_check:
            return current
        for attempt in commute_check.get("attempts", []):
            lng, lat = attempt["point"]
            attempt["taste_heat"] = heat_at(fair_heat, lng, lat)
        accepted = [
            (i, a) for i, a in enumerate(commute_check["attempts"]) if a["accepted"]
        ]
        if len(accepted) < 2:
            return current
        best_i, best = max(accepted, key=lambda ia: ia[1]["taste_heat"] or -1.0)
        commute_check["winner_index"] = best_i
        commute_check["winner_point"] = best["point"]
        return best["point"]

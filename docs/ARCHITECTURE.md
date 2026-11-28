# MeetSpot 架构与模块所有权

MeetSpot 接收多位参与者的位置、场所偏好和可选通勤预算。规则路径交付推荐摘要及地图结果页，Agent 路径交付推荐与工具执行轨迹。维护者按要改变的业务概念选择入口。`app/` 和 `api/` 的 Python 显式依赖图可从仓库根目录运行 `python tools/architecture_graph.py` 生成。

## 一次推荐经过哪些模块

```mermaid
flowchart TD
    Finder["浏览器 Finder / Electron"] --> HTTP["api.index · FastAPI、并发、静态挂载"]
    HTTP --> Contracts["api.recommendations · 请求模型与模式选择"]
    HTTP --> Quota["api.quota · 免费额度与 IP 取值"]
    HTTP --> Agent["app.agent · ReAct 与工具"]
    HTTP --> Engine["CafeRecommender.execute · 规则编排"]
    Agent --> Lookup["CafeRecommender · 地理查询接口"]
    Engine --> Lookup
    Lookup --> Maps
    Agent --> Ranking["app.ranking · 场所评分"]
    Agent --> AI["app.recommendation_ai · 可选模型增强"]
    Engine --> Geom["app.geography · 坐标、中点、候选与距离"]
    Engine --> Maps["app.tool · 高德、Google Maps、Routes、Qloo"]
    Engine --> Ranking
    Engine --> Page["app.result_page · 结果摘要与页面"]
    Page --> AI
    Page --> Templates["templates/results · 自包含页面、脚本和样式"]
    Page --> SEO["app.seo_content / app.cities"]
    SEOHTTP["api.routers.seo_pages · 公共页面"] --> SEO
    Page --> File["workspace/js_src · 由 HTTP 挂载提供读取"]
```

图中的 Agent 工具调用推荐器的地理查询接口，最终推荐工具直接消费评分与模型增强。精确到单个 import 的图由源码生成，包括函数内导入。动态加载及浏览器资源依赖另由入口测试验证。

1. `POST /api/find_meetspot` 读取请求语言、订阅权益和免费额度，再进入进程级信号量。复杂度至少 40 且 Agent 可用时进入 Agent，自动路径限时 25 秒，异常或超时回退规则路径。`/api/find_meetspot_agent` 和旧入口 `/recommend` 分别保有自己的输入或响应契约。
2. 规则路径优先消费与地址等长的预解析坐标，否则并发地理编码，允许部分地址失败。两点使用球面中点，三个及以上使用经纬度算术平均。Google 路径在有预算时评估九个候选，并可用一批 Routes 矩阵复核前三个。各人的口味数据可触发 Qloo 公平排序。
3. POI 搜索按关键字并发，按名称和坐标去重。没有候选时沿用类型、类别与半径回退。评分补齐场所的分项分数、理由和距离。Agent 可叠加模型评分，Qloo 分支保留口味排序。
4. 规则路径写出独立 HTML，返回结构化 `html_url` 及本地化摘要。Finder 通过同一服务读取该 URL。自动 Agent 成功时返回 `agent_data`，该分支的 `html_url` 为空。

## 变更入口与状态所有者

| 要改变的概念 | 权威实现、输入与契约 | 状态的范围及消费者 |
|---|---|---|
| 推荐 HTTP 请求与自动路由 | `api/recommendations.py` 的请求模型及 `assess_request_complexity` | 无状态规则。HTTP 编排负责将 Agent 可用性传入 |
| HTTP 运行时 | `web_server.py` 启动 `api.index:app`，认证、支付、SEO、对话由 `api/routers/` 注册 | 并发信号量与限流属于服务进程。注册路由及请求 schema 可从 `/openapi.json` 读取 |
| 地图选择、地址解析、检索回退 | `app/tool/meetspot_recommender.py` 的 `execute`、`geocode`、`search_pois`、`calculate_smart_center` | 每次规则请求新建推荐器；需要地图的 Agent 工具各自懒建一个实例。地理编码与 POI 缓存属于实例，查询键包含提供商与影响结果的参数，返回独立数据 |
| 中心点与评分 | `app/geography.py` 和 `app/ranking.py` 的 `rank_places` | 规则和工具共享计算。评分会补齐传入候选字典，原始地图缓存保留独立副本 |
| 地图与口味服务 | `amap_client.py`、`google_maps_client.py`、`google_directions_client.py`、`qloo_client.py`，均位于 `app/tool/` | 各自拥有协议、外部字段和失败语义。Google POI 转换为评分器可读字段，通勤矩阵与口味失败可降级 |
| Agent 和对话 | `app/agent/meetspot_agent.py` 编排，`app/agent/tools.py` 注册四个基础工具和按条件启用的群体口味工具。`api/routers/chat.py` 拥有对话提示与响应 | 轨迹和工具状态归单个 Agent。`app/llm.py` 拥有模型客户端、参数能力与重试，`app/recommendation_ai.py` 拥有可选重排和交通建议 |
| 配置与公开设置 | `app/config.py` 解析 TOML、环境变量和模型优先级；`app/map_config.py` 选择可下发的高德 JS 配置 | 配置了 Gemini 时可优先使用它，兼容 DeepSeek。后端高德 Web key 和浏览器 JS key 分开；Finder 和生成页共用浏览器配置规则 |
| 内容、城市和翻译 | `app/seo_content.py` 生成元数据、结构化内容、分享图；`app/cities.py` 读取 `data/cities.json`；`app/i18n.py` 读取 `locales/` | 城市和翻译在进程内缓存。SEO 可初始化缺失目录数据并报告坏 JSON，结果页可在目录缺失或损坏时回退到请求城市 |
| 呈现与样式 | `app/result_page.py` 的 `ResultPage`、`templates/results/`、`app/venue_display.py`；`app/design_tokens.py` 生成 `static/css/design-tokens.css` | 模板随包部署，生成页内嵌结果样式与脚本。`app/result_files.py` 原子发布到静态目录。场所中文名称和共用图标归设计令牌，结果页自有图标颜色和双语文案 |
| 浏览器和桌面 | `public/meetspot_finder.html`、SSR 的 `templates/base.html`、`public/js/analytics.js`、`desktop/main.js` 与 `desktop/preload.js` | Finder 和 SSR 共用埋点分发。Electron 使用网页和独立的系统桥接及 npm 锁文件 |
| 账户、认证、支付与配额 | `app/auth/` 管理短信及 JWT；`app/payment/` 管理签名和订阅权益；`api/quota.py` 管理免费上限与 IP 选择；`app/db/payment_crud.py` 管理账务写入 | 账户、订单、额度与使用记录归数据库。准入前查额度，推荐成功后按既有规则计数。身份、事务和信任边界变更需单独人工审核 |
| 数据模型及连接 | `app/db/base.py` 提供声明基类和 UUID，`app/models/` 注册表；`app/db/database.py` 拥有引擎、会话和初始化 | 模型可离线注册，数据库连接由基础设施创建。支持 SQLite 与 PostgreSQL |
| 日志、错误与开发工具 | `app/logger.py` 是应用日志入口；适配器负责隐藏含 key 的上游请求细节。质量门见 `.github/workflows/ci.yml`，历史故障规则在 `postmortem/` | 网关、外部服务和业务拒绝有各自的错误契约。两套 postmortem 命令共享 `tools/postmortem_content.py` 解析内容 |

## 并行开发与验证

改规则分数时从 `rank_places` 和评分测试开始；改页面排版从结果模板开始；改请求字段先检查请求模型、Finder 与两个推荐入口；改第三方响应解析从对应适配器开始。数据库表、文件 URL、公开 HTTP 和前端事件都是跨模块契约。

```sh
python -m pytest tests/ -q --cov=app --cov-fail-under=80
ruff check .
flake8 . --select=E9,F63,F7,F82
python tools/architecture_graph.py
```

`tests/test_architecture.py` 检查显式依赖无环、应用层的导入方向、ORM 表注册、适配器导入和 CSS 漂移。`tests/test_result_delivery.py` 从 HTTP 发起双语推荐，读取真实写出的页面，并验证其中包含评分后的候选场所。此次治理依据、验证范围和仍需决定的事项见 [架构治理记录](architecture-worklog.md)。

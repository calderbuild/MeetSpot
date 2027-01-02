import threading
import tomllib
from pathlib import Path
from typing import Dict, Optional

from pydantic import BaseModel, Field


def _unset_placeholder(value: Optional[str]) -> str:
    """Treat empty strings and YOUR_* template placeholders as unset."""
    if not value:
        return ""
    stripped = str(value).strip()
    if stripped.upper().startswith("YOUR_"):
        return ""
    return stripped


def get_project_root() -> Path:
    """Get the project root directory"""
    return Path(__file__).resolve().parent.parent


PROJECT_ROOT = get_project_root()
WORKSPACE_ROOT = PROJECT_ROOT / "workspace"


class LLMSettings(BaseModel):
    model: str = Field(..., description="Model name")
    base_url: str = Field(..., description="API base URL")
    api_key: str = Field(..., description="API key")
    max_tokens: int = Field(4096, description="Maximum number of tokens per request")
    max_input_tokens: Optional[int] = Field(
        None,
        description="Maximum input tokens to use across all requests (None for unlimited)",
    )
    temperature: float = Field(1.0, description="Sampling temperature")
    api_type: str = Field(..., description="Azure, Openai, or Ollama")
    api_version: str = Field(..., description="Azure Openai version if AzureOpenai")
    fallback_model: Optional[str] = Field(
        None, description="Optional fallback model name when primary fails"
    )
    fallback_base_url: Optional[str] = Field(
        None, description="Optional fallback API base URL when primary fails"
    )
    fallback_api_key: Optional[str] = Field(
        None, description="Optional fallback API key when primary fails"
    )


class AMapSettings(BaseModel):
    """高德地图API配置"""

    api_key: str = Field(..., description="高德地图API密钥")
    js_api_key: Optional[str] = Field(None, description="高德地图JavaScript API密钥")
    security_js_code: Optional[str] = Field(
        None, description="高德地图JavaScript API安全密钥"
    )

    @property
    def web_api_key(self) -> Optional[str]:
        """兼容历史字段名。"""
        return self.js_api_key


class GoogleMapsSettings(BaseModel):
    """Google Maps API 配置 -- 用于国际场景 POI 搜索与地理编码"""

    api_key: str = Field("", description="Google Maps Platform API key")


class AppConfig(BaseModel):
    llm: Dict[str, LLMSettings]
    amap: Optional[AMapSettings] = Field(None, description="高德地图API配置")
    google_maps: Optional[GoogleMapsSettings] = Field(
        None, description="Google Maps API 配置（国际场景）"
    )

    class Config:
        arbitrary_types_allowed = True


class Config:
    _instance = None
    _lock = threading.Lock()
    _initialized = False

    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if not self._initialized:
            with self._lock:
                if not self._initialized:
                    self._config = None
                    self._load_initial_config()
                    self._initialized = True

    @staticmethod
    def _get_config_path() -> Path:
        root = PROJECT_ROOT
        config_path = root / "config" / "config.toml"
        if config_path.exists():
            return config_path
        example_path = root / "config" / "config.toml.example"
        if example_path.exists():
            return example_path
        # 如果都没有找到，返回默认路径，让后续创建默认配置
        return config_path

    def _load_config(self) -> dict:
        try:
            config_path = self._get_config_path()
            if not config_path.exists():
                # 创建默认配置
                default_config = {
                    "llm": {
                        "model": "gpt-3.5-turbo",
                        "api_key": "",
                        "base_url": "",
                        "max_tokens": 4096,
                        "temperature": 1.0,
                        "api_type": "",
                        "api_version": "",
                    },
                    "amap": {"api_key": "", "security_js_code": ""},
                    "log": {"level": "info", "file": "logs/meetspot.log"},
                    "server": {"host": "0.0.0.0", "port": 8000},
                }
                return default_config

            with config_path.open("rb") as f:
                return tomllib.load(f)
        except Exception as e:
            # 如果加载失败，返回默认配置
            print(f"Failed to load config file, using defaults: {e}")
            return {
                "llm": {
                    "model": "gpt-3.5-turbo",
                    "api_key": "",
                    "base_url": "",
                    "max_tokens": 4096,
                    "temperature": 1.0,
                    "api_type": "",
                    "api_version": "",
                }
            }

    def _load_initial_config(self):
        raw_config = self._load_config()
        base_llm = raw_config.get("llm", {})

        # 从环境变量读取敏感信息
        import os

        gemini_api_key = _unset_placeholder(os.getenv("GEMINI_API_KEY", ""))
        gemini_model = os.getenv("GEMINI_MODEL", "").strip() or "gemini-3.5-flash-lite"
        llm_api_key = (
            _unset_placeholder(os.getenv("LLM_API_KEY", ""))
            or _unset_placeholder(os.getenv("OPENAI_API_KEY", ""))
        )
        amap_api_key = _unset_placeholder(os.getenv("AMAP_API_KEY", ""))
        amap_js_api_key = _unset_placeholder(os.getenv("AMAP_JS_API_KEY", ""))
        amap_security_js_code = _unset_placeholder(os.getenv("AMAP_SECURITY_JS_CODE", ""))
        google_maps_api_key = _unset_placeholder(os.getenv("GOOGLE_MAPS_API_KEY", ""))
        # 环境变量优先，其次 config.toml，默认 DeepSeek
        llm_base_url = (
            os.getenv("LLM_API_BASE", "").strip()
            or base_llm.get("base_url", "")
            or "https://api.deepseek.com"
        )
        llm_model = (
            os.getenv("LLM_MODEL", "").strip()
            or base_llm.get("model", "")
            or "deepseek-flash"
        )

        llm_overrides = {
            k: v for k, v in raw_config.get("llm", {}).items() if isinstance(v, dict)
        }

        if gemini_api_key:
            primary_model = gemini_model
            primary_base_url = "https://generativelanguage.googleapis.com/v1beta/openai/"
            primary_api_key = gemini_api_key
            has_distinct_fallback = bool(
                llm_api_key
                and "generativelanguage.googleapis.com" not in llm_base_url.lower()
            )
            fallback_model = llm_model if has_distinct_fallback else None
            fallback_base_url = llm_base_url if has_distinct_fallback else None
            fallback_api_key = llm_api_key if has_distinct_fallback else None
        else:
            primary_model = llm_model
            primary_base_url = llm_base_url
            primary_api_key = llm_api_key
            fallback_model = None
            fallback_base_url = None
            fallback_api_key = None

        default_settings = {
            "model": primary_model,  # 优先使用环境变量
            "base_url": primary_base_url,  # 优先使用环境变量
            "api_key": primary_api_key,  # 从环境变量获取
            "max_tokens": base_llm.get("max_tokens", 4096),
            "max_input_tokens": base_llm.get("max_input_tokens"),
            "temperature": base_llm.get("temperature", 1.0),
            "api_type": base_llm.get("api_type", ""),
            "api_version": base_llm.get("api_version", ""),
            "fallback_model": fallback_model,
            "fallback_base_url": fallback_base_url,
            "fallback_api_key": fallback_api_key,
        }

        # 处理高德地图API配置
        amap_config = raw_config.get("amap", {})
        amap_settings = None
        # 优先使用环境变量中的 AMAP_API_KEY
        amap_key = amap_api_key or _unset_placeholder((amap_config or {}).get("api_key"))
        if amap_key:
            amap_settings = AMapSettings(
                api_key=amap_key,
                js_api_key=(
                    amap_js_api_key
                    or _unset_placeholder(amap_config.get("js_api_key", ""))
                    or _unset_placeholder(amap_config.get("web_api_key", ""))
                ),
                security_js_code=amap_security_js_code
                or _unset_placeholder(amap_config.get("security_js_code", "")),
            )

        # 处理 Google Maps API 配置（国际场景）
        google_config = raw_config.get("google", {}) or raw_config.get(
            "google_maps", {}
        )
        google_settings = None
        resolved_google_key = google_maps_api_key or _unset_placeholder(
            google_config.get("api_key", "")
        )
        if resolved_google_key:
            google_settings = GoogleMapsSettings(api_key=resolved_google_key)

        config_dict = {
            "llm": {
                "default": default_settings,
                **{
                    name: {**default_settings, **override_config}
                    for name, override_config in llm_overrides.items()
                },
            },
            "amap": amap_settings,
            "google_maps": google_settings,
        }

        self._config = AppConfig(**config_dict)

    @property
    def llm(self) -> Dict[str, LLMSettings]:
        return self._config.llm

    @property
    def amap(self) -> Optional[AMapSettings]:
        """获取高德地图API配置"""
        return self._config.amap

    @property
    def google_maps(self) -> Optional[GoogleMapsSettings]:
        """获取 Google Maps API 配置（国际场景）"""
        return self._config.google_maps

    @property
    def workspace_root(self) -> Path:
        """Get the workspace root directory"""
        return WORKSPACE_ROOT

    @property
    def root_path(self) -> Path:
        """Get the root path of the application"""
        return PROJECT_ROOT


config = Config()

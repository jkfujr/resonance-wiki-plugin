"""resonance_wiki_plugin 配置模型。

按 PluginConfigBase 拆分为多个 section，使用 maibot_sdk 强类型配置。
Runner 首次加载插件时根据 config_model 生成 config.toml，并在 WebUI 中展示。
"""

from typing import Literal

from maibot_sdk import Field, PluginConfigBase

DEFAULT_API_BASE_URL = "https://wiki.biligame.com/resonance/api.php"
DEFAULT_ARTICLE_BASE_URL = "https://wiki.biligame.com/resonance/"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class PluginSection(PluginConfigBase):
    """插件基础信息"""

    __ui_label__ = "插件"
    __ui_icon__ = "package"
    __ui_order__ = 0

    name: str = Field(default="resonance_wiki_plugin", description="插件名称")
    version: str = Field(default="1.2.0", description="插件版本")
    config_version: str = Field(default="1.2.0", description="配置版本(Runner 用于兼容性校验)")
    enabled: bool = Field(default=True, description="是否启用插件")


class NetworkSection(PluginConfigBase):
    """网络访问配置"""

    __ui_label__ = "网络"
    __ui_icon__ = "globe"
    __ui_order__ = 1

    timeout_seconds: int = Field(default=10, ge=1, le=120, description="请求超时时间(秒)")


class ApiSection(PluginConfigBase):
    """Wiki API 配置"""

    __ui_label__ = "Wiki API"
    __ui_icon__ = "link"
    __ui_order__ = 2

    base_url: str = Field(
        default=DEFAULT_API_BASE_URL,
        description="MediaWiki Action API 地址",
    )
    article_base_url: str = Field(
        default=DEFAULT_ARTICLE_BASE_URL,
        description="词条页面基础地址，用于拼接链接",
    )
    user_agent: str = Field(
        default=DEFAULT_USER_AGENT,
        description="请求 User-Agent，建议使用完整浏览器 UA 降低风控",
    )
    referer: str = Field(
        default=DEFAULT_ARTICLE_BASE_URL,
        description="请求 Referer",
    )


class AuthSection(PluginConfigBase):
    """B 站 Cookie 配置"""

    __ui_label__ = "B站Cookie"
    __ui_icon__ = "key"
    __ui_order__ = 3

    cookie_string: str = Field(
        default="",
        description="B站登录 Cookie（SESSDATA 等完整 Cookie 串），显著降低 BWIKI 风控；留空则匿名访问",
        json_schema_extra={
            "input_type": "password",
            "placeholder": "SESSDATA=...; bili_jct=...; DedeUserID=...",
        },
    )


class SearchSection(PluginConfigBase):
    """搜索策略配置"""

    __ui_label__ = "搜索"
    __ui_icon__ = "search"
    __ui_order__ = 4

    fallback_fulltext_search: bool = Field(
        default=True,
        description="标题搜索无结果或失败时回退全文搜索接口",
    )


class CacheSection(PluginConfigBase):
    """本地缓存配置"""

    __ui_label__ = "缓存"
    __ui_icon__ = "database"
    __ui_order__ = 5

    ttl_seconds: int = Field(default=600, ge=0, le=86400, description="缓存生存时间(秒)，0 表示禁用缓存")


class IndexSection(PluginConfigBase):
    """本地索引配置"""

    __ui_label__ = "本地索引"
    __ui_icon__ = "bookmark"
    __ui_order__ = 6

    enabled: bool = Field(
        default=True,
        description="启用本地索引（配队攻略/角色列表），查询先走索引再回退 API",
    )
    refresh_hours: int = Field(
        default=24,
        ge=1,
        le=720,
        description="索引刷新间隔(小时)，超时后下次查询自动重建",
    )


class ResultSection(PluginConfigBase):
    """结果返回配置"""

    __ui_label__ = "结果"
    __ui_icon__ = "list"
    __ui_order__ = 7

    max_candidates: int = Field(default=5, ge=1, le=20, description="候选词条数量上限")
    max_chars: int = Field(default=3500, ge=200, le=20000, description="正文返回最大字符数(超出截断)")


class ToolSection(PluginConfigBase):
    """工具行为配置"""

    __ui_label__ = "工具"
    __ui_icon__ = "tool"
    __ui_order__ = 8

    prefer_exact_title: bool = Field(
        default=True,
        description="是否优先精确标题匹配；关闭后只要有候选即返回候选列表",
    )
    team_result_mode: Literal["candidates", "summary"] = Field(
        default="candidates",
        description="配队索引多结果模式：返回候选列表，或仅在唯一最高匹配时返回正文",
    )


class ResonanceWikiPluginConfig(PluginConfigBase):
    """resonance_wiki_plugin 顶层配置"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    network: NetworkSection = Field(default_factory=NetworkSection)
    api: ApiSection = Field(default_factory=ApiSection)
    auth: AuthSection = Field(default_factory=AuthSection)
    search: SearchSection = Field(default_factory=SearchSection)
    cache: CacheSection = Field(default_factory=CacheSection)
    index: IndexSection = Field(default_factory=IndexSection)
    result: ResultSection = Field(default_factory=ResultSection)
    tool: ToolSection = Field(default_factory=ToolSection)

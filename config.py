"""resonance_wiki_plugin 配置模型。

按 PluginConfigBase 拆分为多个 section，使用 maibot_sdk 强类型配置。
Runner 首次加载插件时根据 config_model 生成 config.toml，并在 WebUI 中展示。
"""

from maibot_sdk import Field, PluginConfigBase

DEFAULT_API_BASE_URL = "https://wiki.biligame.com/resonance/api.php"
DEFAULT_ARTICLE_BASE_URL = "https://wiki.biligame.com/resonance/"
DEFAULT_USER_AGENT = "MaiBot-ResonanceWikiPlugin/1.0.0 (+https://github.com/jkfujr/resonance-wiki-plugin)"


class PluginSection(PluginConfigBase):
    """插件基础信息"""

    __ui_label__ = "插件"
    __ui_icon__ = "package"
    __ui_order__ = 0

    name: str = Field(default="resonance_wiki_plugin", description="插件名称")
    version: str = Field(default="1.0.0", description="插件版本")
    config_version: str = Field(default="1.0.0", description="配置版本(Runner 用于兼容性校验)")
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
        description="请求 User-Agent，BWIKI 对裸 UA 有风控，建议保留",
    )


class SearchSection(PluginConfigBase):
    """搜索策略配置"""

    __ui_label__ = "搜索"
    __ui_icon__ = "search"
    __ui_order__ = 3

    fallback_opensearch: bool = Field(
        default=True,
        description="搜索失败时回退 opensearch 接口",
    )


class CacheSection(PluginConfigBase):
    """本地缓存配置"""

    __ui_label__ = "缓存"
    __ui_icon__ = "database"
    __ui_order__ = 4

    ttl_seconds: int = Field(default=600, ge=0, le=86400, description="缓存生存时间(秒)，0 表示禁用缓存")


class ResultSection(PluginConfigBase):
    """结果返回配置"""

    __ui_label__ = "结果"
    __ui_icon__ = "list"
    __ui_order__ = 5

    max_candidates: int = Field(default=5, ge=1, le=20, description="候选词条数量上限")
    max_chars: int = Field(default=3500, ge=200, le=20000, description="正文返回最大字符数(超出截断)")


class ToolSection(PluginConfigBase):
    """工具行为配置"""

    __ui_label__ = "工具"
    __ui_icon__ = "tool"
    __ui_order__ = 6

    prefer_exact_title: bool = Field(
        default=True,
        description="是否优先精确标题匹配；关闭后只要有候选即返回候选列表",
    )


class ResonanceWikiPluginConfig(PluginConfigBase):
    """resonance_wiki_plugin 顶层配置"""

    plugin: PluginSection = Field(default_factory=PluginSection)
    network: NetworkSection = Field(default_factory=NetworkSection)
    api: ApiSection = Field(default_factory=ApiSection)
    search: SearchSection = Field(default_factory=SearchSection)
    cache: CacheSection = Field(default_factory=CacheSection)
    result: ResultSection = Field(default_factory=ResultSection)
    tool: ToolSection = Field(default_factory=ToolSection)

"""resonance_wiki_plugin 数据模型。"""

from dataclasses import dataclass, field


@dataclass(slots=True)
class WikiCandidate:
    """搜索候选词条。"""

    title: str
    url: str
    description: str = ""


@dataclass(slots=True)
class WikiPageContent:
    """页面内容。"""

    title: str
    text: str
    url: str
    page_id: int | None = None


@dataclass(slots=True)
class WikiLookupResult:
    """查询结果。

    status:
      - ok        命中主词条，page 为详细内容，candidates 为相关语境
      - ambiguous 未找到足够可信主词条，candidates 为候选列表
      - not_found 无任何匹配
      - error     查询失败
    """

    status: str
    page: WikiPageContent | None = None
    candidates: list[WikiCandidate] = field(default_factory=list)
    message: str = ""

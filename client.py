"""resonance_wiki_plugin MediaWiki API 客户端。

基于 MediaWiki Action API（https://wiki.biligame.com/resonance/api.php）。

实测结论（2026-08）：
- opensearch 可用：搜角色名即可命中全部相关配队页面
- action=parse 可用：返回渲染后 HTML，模板/语义查询已执行，攻略内容完整
- prop=extracts 不可用：该 wiki 未安装 TextExtracts 扩展，必须改用 parse
- list=categorymembers 等列表端点触发 BWIKI 风控，禁止使用
"""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any

import aiohttp

from .models import WikiCandidate, WikiPageContent

# parse 渲染后页面中的噪音标记，命中时整块删除
_NOISE_PATTERNS = (
    re.compile(r'<div[^>]*id="bread-edit".*?</div>', re.S),
    re.compile(r'<div[^>]*class="[^"]*bread-edit[^"]*".*?</div>', re.S),
    re.compile(r'<sup[^>]*>.*?</sup>', re.S),
    re.compile(r'MediaWiki:\w+', re.S),
    re.compile(r'如果是第一次来.*?</div>', re.S),
)

# 超长无空格串（自动配队码、base64 等），清洗时截断，避免撑爆输出
_LONG_RUN_RE = re.compile(r'[A-Za-z0-9+/=]{80,}')


class WikiApiError(RuntimeError):
    """MediaWiki API 调用失败。"""


def _build_page_url(title: str, article_base_url: str) -> str:
    return f"{article_base_url}{title}"


def _clean_search_snippet(snippet: Any) -> str:
    text = str(snippet or "")
    text = re.sub(r"<[^>]+>", "", text)
    return html.unescape(text).strip()


class _TextExtractor(HTMLParser):
    """把渲染后 HTML 转为紧凑纯文本。

    规则：
    - script/style 内容丢弃
    - table 单元格用 " | " 连接，行之间换行（保留评分表信息）
    - 块级元素/换行标签 → 换行
    """

    _BLOCK_TAGS = {
        "div", "p", "br", "li", "ul", "ol", "tr", "table", "h1", "h2",
        "h3", "h4", "h5", "h6", "blockquote", "section", "article",
    }
    _SKIP_TAGS = {"script", "style", "noscript", "template"}
    _CELL_TAGS = {"td", "th"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._in_table = False
        self._row_started = False
        self._cell_started = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:  # noqa: ARG002
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "table":
            self._in_table = True
            self._row_started = False
            self._newline()
            return
        if tag == "tr":
            self._newline()
            self._row_started = False
            return
        if tag in self._CELL_TAGS:
            if self._cell_started:
                self._append(" | ")
            self._cell_started = True
            return
        if tag in self._BLOCK_TAGS:
            self._newline()
            return

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if tag == "table":
            self._newline()
            self._in_table = False
            self._cell_started = False
            return
        if tag == "tr":
            self._newline()
            self._row_started = False
            self._cell_started = False
            return
        # td/th 结束不重置 _cell_started，保证同一行内下一个单元格能加上 " | " 分隔符
        if tag in self._CELL_TAGS:
            return
        if tag in self._BLOCK_TAGS:
            self._newline()

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        text = data.strip()
        if text:
            self._append(text)

    def _append(self, text: str) -> None:
        self._parts.append(text)

    def _newline(self) -> None:
        if self._parts and not self._parts[-1].endswith("\n"):
            self._parts.append("\n")

    def get_text(self) -> str:
        return "".join(self._parts)


def clean_rendered_html(raw_html: str) -> str:
    """清洗 parse 渲染后的 HTML 为紧凑纯文本。"""

    cleaned = raw_html
    for pattern in _NOISE_PATTERNS:
        cleaned = pattern.sub(" ", cleaned)

    extractor = _TextExtractor()
    try:
        extractor.feed(cleaned)
        text = extractor.get_text()
    except Exception:  # noqa: BLE001 解析异常时退化为正则粗清洗
        text = re.sub(r"<[^>]+>", " ", cleaned)
        text = html.unescape(text)

    # 压缩空白：每行 trim、删除多余空行
    lines: list[str] = []
    for line in text.splitlines():
        line = " ".join(line.split())
        if line:
            lines.append(line)
    text = "\n".join(lines)

    # 删除面包屑行（"首页 > 配队攻略 > …"）与 BWIKI 时效公告行
    text = re.sub(r"(?m)^\s*首页\s*>.*$", "", text)
    text = re.sub(r"(?m)^.*本文上次更新.*$", "", text)
    text = re.sub(r"(?m)^.*请注意时效性.*$", "", text)
    # 删除 ResourceLoader 资源引用残留（"CardSelectTr.js" 等）
    text = re.sub(r"(?m)^.*[A-Za-z0-9_-]+\.js.*$", "", text)
    text = re.sub(r"(?m)^.*ResourceLoader.*$", "", text)

    # 截断超长无空格串（自动配队码等）
    text = _LONG_RUN_RE.sub(lambda m: m.group(0)[:40] + "…", text)

    # 折叠表格空单元格产生的连续分隔符（"A | | | B" → "A | B"）
    text = re.sub(r"(?m)\|(?:\s*\|)+", "|", text)
    text = re.sub(r"(?m)^\s*\|\s*|\s*\|\s*$", " ", text)

    # 删除残留模板语法
    text = re.sub(r"\{\{[^}]*\}\}", "", text)
    text = re.sub(r"\[\[[^\]]*\]\]", "", text)

    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines).strip()


def clean_wikitext(raw: str) -> str:
    """清洗 wikitext（prop=revisions 回退路径）：粗提取可读文本。"""

    # 文件/分类/注释行先删（含 [[File:/[[Category: 前缀）
    text = re.sub(r"(?m)^\s*(?:\[\[(?:File|文件|Category|分类):|<!--).*$", "", raw)
    # 去掉模板调用（保留简单模板名）
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    # 链接 [[A|B]] → B
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    return "\n".join(lines).strip()


def parse_opensearch_payload(payload: list[Any]) -> list[WikiCandidate]:
    """解析 opensearch 返回：["query", [titles], [descs], [urls]]。"""

    if not isinstance(payload, list) or len(payload) < 4:
        return []
    titles, descriptions, urls = payload[1], payload[2], payload[3]
    candidates: list[WikiCandidate] = []
    for index, title in enumerate(titles):
        if not isinstance(title, str) or not title.strip():
            continue
        url = str(urls[index]) if index < len(urls) else ""
        description = str(descriptions[index]) if index < len(descriptions) else ""
        candidates.append(
            WikiCandidate(
                title=title.strip(),
                url=url,
                description=_clean_search_snippet(description),
            )
        )
    return candidates


def parse_generator_search_payload(payload: dict[str, Any]) -> list[WikiCandidate]:
    """解析 generator=search 返回（formatversion=2 的 pages 数组）。

    该 wiki 未安装 TextExtracts，无摘要字段，仅取标题与链接。
    """

    pages = payload.get("query", {}).get("pages", [])
    candidates: list[WikiCandidate] = []
    for page in pages:
        if not isinstance(page, dict):
            continue
        title = str(page.get("title", "")).strip()
        if not title:
            continue
        candidates.append(
            WikiCandidate(
                title=title,
                url=str(page.get("fullurl", "") or _build_page_url(title, "https://wiki.biligame.com/resonance/")),
                description="",
            )
        )
    return candidates


class ResonanceWikiClient:
    """雷索纳斯 BWIKI MediaWiki Action API 客户端。

    风控注意（实测 2026-08）：
    - 列表类端点（categorymembers）对裸 UA 高频请求会返回验证码页
    - 带 B 站 Cookie（SESSDATA 等）后连续请求显著稳定
    - 统一带上 Referer + 完整浏览器 UA
    """

    def __init__(
        self,
        base_url: str,
        article_base_url: str,
        user_agent: str,
        timeout_seconds: int = 10,
        cookie_string: str = "",
        referer: str | None = None,
    ) -> None:
        self.base_url = base_url
        self.article_base_url = article_base_url
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.cookie_string = (cookie_string or "").strip()
        self.referer = referer or article_base_url

    def _build_headers(self) -> dict[str, str]:
        headers = {
            "User-Agent": self.user_agent,
            "Referer": self.referer,
        }
        if self.cookie_string:
            headers["Cookie"] = self.cookie_string
        return headers

    async def _request_json(self, params: dict[str, str]) -> Any:
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(
                self.base_url, params=params, headers=self._build_headers()
            ) as response:
                if response.status != 200:
                    raise WikiApiError(f"HTTP {response.status}")
                payload = await response.json()
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            code = str(error.get("code", "unknown"))
            info = str(error.get("info", "未知错误"))
            raise WikiApiError(f"{code}: {info}")
        return payload

    async def opensearch(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        """站点搜索（标题前缀匹配）。实测最稳定，搜角色名即可命中配队页。"""

        payload = await self._request_json(
            {
                "action": "opensearch",
                "search": query,
                "limit": str(limit),
                "namespace": "0",
                "format": "json",
            }
        )
        return parse_opensearch_payload(payload)

    async def search(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        """全文搜索（generator=search），可命中标题中间词。

        如"达斯汀"命中"配队推荐-达斯汀（那由他）队伍-洗牌核爆队"。
        该 wiki 无 extracts，仅返回标题与链接。
        """

        payload = await self._request_json(
            {
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": str(limit),
                "gsrnamespace": "0",
                "prop": "info",
                "inprop": "url",
                "format": "json",
                "formatversion": "2",
            }
        )
        return parse_generator_search_payload(payload)

    async def fetch_page_content(self, title: str) -> WikiPageContent:
        """获取页面内容。

        主路径：action=parse 渲染后 HTML → 清洗为纯文本（模板已展开）。
        回退：prop=revisions 拿 wikitext → 粗清洗。
        """

        url = _build_page_url(title, self.article_base_url)

        try:
            payload = await self._request_json(
                {
                    "action": "parse",
                    "page": title,
                    "prop": "text",
                    "format": "json",
                    "formatversion": "2",
                }
            )
            parse = payload.get("parse", {})
            raw_html = parse.get("text")
            if isinstance(raw_html, dict):
                raw_html = raw_html.get("*", "")
            if isinstance(raw_html, str) and raw_html.strip():
                page_id = parse.get("pageid")
                return WikiPageContent(
                    title=str(parse.get("title") or title),
                    text=clean_rendered_html(raw_html),
                    url=url,
                    page_id=int(page_id) if page_id is not None else None,
                )
        except (WikiApiError, TimeoutError, ValueError):
            pass

        # 回退：wikitext
        try:
            payload = await self._request_json(
                {
                    "action": "query",
                    "prop": "revisions",
                    "rvprop": "content",
                    "rvslots": "main",
                    "titles": title,
                    "format": "json",
                    "formatversion": "2",
                }
            )
            pages = payload.get("query", {}).get("pages", [])
            if pages:
                page = pages[0]
                revisions = page.get("revisions", [])
                content = ""
                if revisions:
                    slots = revisions[0].get("slots", {})
                    content = slots.get("main", {}).get("content", "")
                if isinstance(content, str) and content.strip():
                    return WikiPageContent(
                        title=str(page.get("title") or title),
                        text=clean_wikitext(content),
                        url=url,
                        page_id=page.get("pageid"),
                    )
        except (WikiApiError, TimeoutError, ValueError):
            pass

        raise WikiApiError(f"无法获取页面内容: {title}")

    async def fetch_rendered_html(self, title: str) -> str:
        """获取页面渲染后 HTML（action=parse，不清洗），供索引构建使用。"""

        payload = await self._request_json(
            {
                "action": "parse",
                "page": title,
                "prop": "text",
                "format": "json",
                "formatversion": "2",
            }
        )
        raw_html = payload.get("parse", {}).get("text")
        if isinstance(raw_html, dict):
            raw_html = raw_html.get("*", "")
        if not isinstance(raw_html, str) or not raw_html.strip():
            raise WikiApiError(f"parse 返回空内容: {title}")
        return raw_html

    async def fetch_category_members(self, category: str, limit: int = 500) -> list[str]:
        """拉取分类下全部页面标题（categorymembers）。

        该端点对裸 UA 高频请求会触发风控，务必配合 Cookie + Referer 使用。
        """

        titles: list[str] = []
        cmtitle = category if category.startswith("Category:") else f"Category:{category}"
        params: dict[str, str] = {
            "action": "query",
            "list": "categorymembers",
            "cmtitle": cmtitle,
            "cmlimit": str(limit),
            "format": "json",
            "formatversion": "2",
        }
        while True:
            payload = await self._request_json(params)
            members = payload.get("query", {}).get("categorymembers", [])
            for member in members:
                title = str(member.get("title", "")).strip()
                if title:
                    titles.append(title)
            cont = payload.get("continue")
            if not cont:
                break
            for key, value in cont.items():
                if key != "continue":
                    params[key] = str(value)
        return titles

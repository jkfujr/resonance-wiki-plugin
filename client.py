"""雷索纳斯 BWIKI MediaWiki API 客户端。"""

from __future__ import annotations

import asyncio
import html
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

import aiohttp

from .models import WikiCandidate, WikiPageContent

_RETRYABLE_STATUS = {429, 502, 503, 504}
_RETRY_DELAYS = (0.15, 0.3)
_LONG_RUN_RE = re.compile(r"[A-Za-z0-9+/=]{80,}")


class WikiApiError(RuntimeError):
    """MediaWiki API 调用失败。"""


def _build_page_url(title: str, article_base_url: str) -> str:
    """构造经过编码的词条链接。"""

    return f"{article_base_url.rstrip('/')}/{quote(title, safe='')}"


def _clean_search_snippet(snippet: Any) -> str:
    text = re.sub(r"<[^>]+>", "", str(snippet or ""))
    return html.unescape(text).strip()


class _TextExtractor(HTMLParser):
    """把渲染后 HTML 转为紧凑纯文本，并在解析阶段跳过噪音块。"""

    _BLOCK_TAGS = {
        "article",
        "blockquote",
        "br",
        "div",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "li",
        "ol",
        "p",
        "section",
        "table",
        "tr",
        "ul",
    }
    _SKIP_TAGS = {"noscript", "script", "style", "sup", "template"}
    _VOID_TAGS = {
        "area",
        "base",
        "br",
        "col",
        "embed",
        "hr",
        "img",
        "input",
        "link",
        "meta",
        "param",
        "source",
        "track",
        "wbr",
    }
    _CELL_TAGS = {"td", "th"}
    _NOISE_MARKERS = {
        "bili-notice",
        "bread-edit",
        "mw-editsection",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0
        self._cell_count = 0

    @classmethod
    def _is_noise_block(cls, attrs: list[tuple[str, str | None]]) -> bool:
        attributes = {name: value or "" for name, value in attrs}
        class_names = attributes.get("class", "").split()
        element_id = attributes.get("id", "")
        return any(
            marker in element_id or any(marker in class_name for class_name in class_names)
            for marker in cls._NOISE_MARKERS
        )

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self._skip_depth:
            if tag not in self._VOID_TAGS:
                self._skip_depth += 1
            return
        if tag in self._SKIP_TAGS or self._is_noise_block(attrs):
            self._skip_depth = 1
            return
        if tag == "tr":
            self._newline()
            self._cell_count = 0
            return
        if tag in self._CELL_TAGS:
            if self._cell_count:
                self._append(" | ")
            self._cell_count += 1
            return
        if tag in self._BLOCK_TAGS:
            self._newline()

    def handle_endtag(self, tag: str) -> None:
        if self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "tr":
            self._newline()
            self._cell_count = 0
            return
        if tag in self._CELL_TAGS:
            return
        if tag in self._BLOCK_TAGS:
            self._newline()

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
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

    extractor = _TextExtractor()
    try:
        extractor.feed(raw_html)
        text = extractor.get_text()
    except Exception:  # noqa: BLE001 HTMLParser 极端输入的最终退化路径
        text = html.unescape(re.sub(r"<[^>]+>", " ", raw_html))

    lines = [" ".join(line.split()) for line in text.splitlines()]
    text = "\n".join(line for line in lines if line)

    text = re.sub(r"(?m)^\s*首页\s*>.*$", "", text)
    text = re.sub(r"(?m)^.*本文上次更新.*$", "", text)
    text = re.sub(r"(?m)^.*请注意时效性.*$", "", text)
    text = re.sub(r"(?m)^.*如果是第一次来.*$", "", text)
    text = re.sub(r"(?m)^.*MediaWiki:\w+.*$", "", text)
    text = re.sub(r"(?m)^.*[A-Za-z0-9_-]+\.js.*$", "", text)
    text = re.sub(r"(?m)^.*ResourceLoader.*$", "", text)
    text = _LONG_RUN_RE.sub(lambda match: match.group(0)[:40] + "…", text)
    text = re.sub(r"(?m)\|(?:\s*\|)+", "|", text)
    text = re.sub(r"(?m)^\s*\|\s*|\s*\|\s*$", " ", text)
    text = re.sub(r"\{\{[^}]*\}\}", "", text)
    text = re.sub(r"\[\[[^\]]*\]\]", "", text)
    return "\n".join(line for line in text.splitlines() if line.strip()).strip()


def clean_wikitext(raw: str) -> str:
    """清洗 wikitext 回退内容。"""

    text = re.sub(r"(?m)^\s*(?:\[\[(?:File|文件|Category|分类):|<!--).*$", "", raw)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def parse_opensearch_payload(payload: list[Any]) -> list[WikiCandidate]:
    """解析 opensearch 返回值。"""

    if not isinstance(payload, list) or len(payload) < 4:
        return []
    titles, descriptions, urls = payload[1], payload[2], payload[3]
    if not isinstance(titles, list) or not isinstance(descriptions, list) or not isinstance(urls, list):
        return []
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


def parse_generator_search_payload(
    payload: dict[str, Any],
    article_base_url: str = "https://wiki.biligame.com/resonance/",
) -> list[WikiCandidate]:
    """解析 generator=search 返回值。"""

    query = payload.get("query")
    pages = query.get("pages", []) if isinstance(query, dict) else []
    if not isinstance(pages, list):
        return []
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
                url=str(page.get("fullurl", "") or _build_page_url(title, article_base_url)),
                description="",
            )
        )
    return candidates


class ResonanceWikiClient:
    """复用单个 ``aiohttp.ClientSession`` 的 MediaWiki 客户端。"""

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
        self._session: aiohttp.ClientSession | None = None

    def _build_headers(self) -> dict[str, str]:
        headers = {"User-Agent": self.user_agent, "Referer": self.referer}
        if self.cookie_string:
            headers["Cookie"] = self.cookie_string
        return headers

    async def start(self) -> None:
        """创建客户端会话。重复调用不会创建第二个连接池。"""

        if self._session is not None and not self._session.closed:
            return
        timeout = aiohttp.ClientTimeout(total=self.timeout_seconds)
        self._session = aiohttp.ClientSession(timeout=timeout, headers=self._build_headers())

    async def close(self) -> None:
        """关闭客户端会话。"""

        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    @staticmethod
    def _response_error(operation: str, status: int, payload: Any) -> WikiApiError:
        message = f"{operation}失败: HTTP {status}"
        if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
            error = payload["error"]
            code = str(error.get("code", "unknown"))
            info = str(error.get("info", "未知错误"))
            message += f"，MediaWiki {code}: {info}"
        return WikiApiError(message)

    async def _request_json(self, operation: str, params: dict[str, str]) -> Any:
        session = self._session
        if session is None or session.closed:
            raise WikiApiError(f"{operation}失败: HTTP 客户端尚未启动")

        attempt = 0
        while True:
            try:
                async with session.get(self.base_url, params=params) as response:
                    status = response.status
                    try:
                        payload = await response.json(content_type=None)
                    except (aiohttp.ContentTypeError, ValueError) as exc:
                        error = WikiApiError(f"{operation}失败: HTTP {status}，响应不是有效 JSON")
                        if status in _RETRYABLE_STATUS and attempt < len(_RETRY_DELAYS):
                            await asyncio.sleep(_RETRY_DELAYS[attempt])
                            attempt += 1
                            continue
                        raise error from exc

                    if status != 200:
                        error = self._response_error(operation, status, payload)
                        if status in _RETRYABLE_STATUS and attempt < len(_RETRY_DELAYS):
                            await asyncio.sleep(_RETRY_DELAYS[attempt])
                            attempt += 1
                            continue
                        raise error

                    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                        raise self._response_error(operation, status, payload)
                    return payload
            except WikiApiError:
                raise
            except (TimeoutError, aiohttp.ClientConnectionError) as exc:
                if attempt < len(_RETRY_DELAYS):
                    await asyncio.sleep(_RETRY_DELAYS[attempt])
                    attempt += 1
                    continue
                raise WikiApiError(f"{operation}失败: 连接或请求超时，已重试 {attempt} 次") from exc
            except aiohttp.ClientError as exc:
                raise WikiApiError(f"{operation}失败: {type(exc).__name__}: {exc}") from exc

    async def opensearch(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        payload = await self._request_json(
            "标题搜索",
            {
                "action": "opensearch",
                "search": query,
                "limit": str(limit),
                "namespace": "0",
                "format": "json",
            },
        )
        return parse_opensearch_payload(payload)

    async def search(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        payload = await self._request_json(
            "全文搜索",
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
            },
        )
        return parse_generator_search_payload(payload, self.article_base_url)

    async def fetch_page_content(self, title: str) -> WikiPageContent:
        """优先读取渲染 HTML，失败后仅回退一次 wikitext。"""

        url = _build_page_url(title, self.article_base_url)
        html_error: WikiApiError
        try:
            payload = await self._request_json(
                f"读取词条“{title}”渲染内容",
                {
                    "action": "parse",
                    "page": title,
                    "prop": "text",
                    "format": "json",
                    "formatversion": "2",
                },
            )
            parse = payload.get("parse", {}) if isinstance(payload, dict) else {}
            raw_html = parse.get("text") if isinstance(parse, dict) else None
            if isinstance(raw_html, dict):
                raw_html = raw_html.get("*", "")
            if not isinstance(raw_html, str) or not raw_html.strip():
                raise WikiApiError(f"读取词条“{title}”渲染内容失败: parse 返回空内容")
            cleaned = clean_rendered_html(raw_html)
            if not cleaned:
                raise WikiApiError(f"读取词条“{title}”渲染内容失败: 清洗后内容为空")
            raw_page_id = parse.get("pageid")
            page_id = int(raw_page_id) if raw_page_id is not None else None
            return WikiPageContent(
                title=str(parse.get("title") or title),
                text=cleaned,
                url=url,
                page_id=page_id,
            )
        except (WikiApiError, TypeError, ValueError) as exc:
            html_error = exc if isinstance(exc, WikiApiError) else WikiApiError(str(exc))

        try:
            payload = await self._request_json(
                f"读取词条“{title}”原始内容",
                {
                    "action": "query",
                    "prop": "revisions",
                    "rvprop": "content",
                    "rvslots": "main",
                    "titles": title,
                    "format": "json",
                    "formatversion": "2",
                },
            )
            query = payload.get("query", {}) if isinstance(payload, dict) else {}
            pages = query.get("pages", []) if isinstance(query, dict) else []
            page = pages[0] if isinstance(pages, list) and pages and isinstance(pages[0], dict) else {}
            revisions = page.get("revisions", [])
            revision = revisions[0] if isinstance(revisions, list) and revisions else {}
            slots = revision.get("slots", {}) if isinstance(revision, dict) else {}
            main_slot = slots.get("main", {}) if isinstance(slots, dict) else {}
            content = main_slot.get("content", "") if isinstance(main_slot, dict) else ""
            if not isinstance(content, str) or not content.strip():
                raise WikiApiError(f"读取词条“{title}”原始内容失败: revisions 返回空内容")
            cleaned = clean_wikitext(content)
            if not cleaned:
                raise WikiApiError(f"读取词条“{title}”原始内容失败: 清洗后内容为空")
            raw_page_id = page.get("pageid")
            page_id = int(raw_page_id) if raw_page_id is not None else None
            return WikiPageContent(
                title=str(page.get("title") or title),
                text=cleaned,
                url=url,
                page_id=page_id,
            )
        except (WikiApiError, TypeError, ValueError) as exc:
            wiki_error = exc if isinstance(exc, WikiApiError) else WikiApiError(str(exc))
            raise WikiApiError(
                f"无法获取词条“{title}”：渲染内容路径失败（{html_error}）；"
                f"原始内容路径失败（{wiki_error}）"
            ) from exc

    async def fetch_rendered_html(self, title: str) -> str:
        """获取页面渲染后 HTML，供索引构建使用。"""

        payload = await self._request_json(
            f"读取索引页“{title}”",
            {
                "action": "parse",
                "page": title,
                "prop": "text",
                "format": "json",
                "formatversion": "2",
            },
        )
        parse = payload.get("parse", {}) if isinstance(payload, dict) else {}
        raw_html = parse.get("text") if isinstance(parse, dict) else None
        if isinstance(raw_html, dict):
            raw_html = raw_html.get("*", "")
        if not isinstance(raw_html, str) or not raw_html.strip():
            raise WikiApiError(f"读取索引页“{title}”失败: parse 返回空内容")
        return raw_html

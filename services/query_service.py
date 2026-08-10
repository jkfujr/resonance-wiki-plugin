"""雷索纳斯 WIKI 查询编排服务。"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from typing import Literal, Protocol
from urllib.parse import urljoin

from ..client import WikiApiError
from ..indexer import TeamIndex, TeamInfo
from ..models import WikiCandidate, WikiLookupResult, WikiPageContent


class _LookupClient(Protocol):
    article_base_url: str

    async def opensearch(self, query: str, limit: int = 5) -> list[WikiCandidate]: ...

    async def search(self, query: str, limit: int = 5) -> list[WikiCandidate]: ...

    async def fetch_page_content(self, title: str) -> WikiPageContent: ...


_LEADING_PATTERNS = (
    "请问",
    "请帮我查",
    "帮我查一下",
    "帮我查",
    "帮我看看",
    "给我介绍一下",
    "介绍一下",
    "介绍下",
    "我想知道",
    "想知道",
    "你知道",
    "有没有",
    "怎么玩",
    "怎么配",
    "如何配",
    "帮我配",
    "推荐下",
    "推荐一下",
    "一下",
    "关于",
)

_TRAILING_PATTERNS = (
    "该怎么配队",
    "怎么配队",
    "如何配队",
    "怎么组队",
    "如何组队",
    "怎么配",
    "如何配",
    "配队攻略",
    "有没有攻略",
    "有攻略吗",
    "攻略有吗",
    "怎么玩",
    "好不好用",
    "厉害吗",
    "强不强",
    "值得练吗",
    "要不要练",
    "是什么角色",
    "是哪个作品的",
    "是哪部作品的",
    "到底是谁",
    "到底是什么",
    "是谁啊",
    "是什么啊",
    "是谁",
    "是什么",
    "是啥",
    "哪个",
    "哪些",
    "什么阵容",
    "什么队伍",
    "配队推荐",
    "配队",
    "阵容",
    "组队",
)

_TEAM_KEYWORDS = ("配队", "组队", "阵容", "队伍", "怎么打", "攻略")
_VARIANT_TRANSLATION = str.maketrans({"汀": "廷", "臺": "台", "裏": "里"})
_CACHEABLE_STATUSES = {"ok", "ambiguous", "not_found"}
_MAX_CONTEXT_FETCHES = 3
_MAX_CONTEXT_CONCURRENCY = 3


def is_team_query(query: str) -> bool:
    """判断问句是否包含配队或阵容意图。"""

    lowered = query.lower()
    return any(keyword in lowered for keyword in _TEAM_KEYWORDS)


def normalize_lookup_query(query: str) -> str:
    """把口语问句归一化为搜索关键词。"""

    normalized = query.strip().strip(" \t\r\n\"'“”‘’")
    normalized = re.sub(r"[？?！!。.，、；;：:~～]+$", "", normalized)

    changed = True
    while changed and normalized:
        changed = False
        for prefix in _LEADING_PATTERNS:
            if normalized.startswith(prefix) and len(normalized) > len(prefix):
                normalized = normalized[len(prefix) :].strip()
                changed = True
        for suffix in _TRAILING_PATTERNS:
            if normalized.endswith(suffix) and len(normalized) > len(suffix):
                normalized = normalized[: -len(suffix)].strip()
                changed = True

    normalized = normalized.strip().strip(" \t\r\n\"'“”‘’")
    normalized = re.sub(r"[？?！!。.，、；;：:~～]+$", "", normalized)
    return normalized or query.strip()


def _normalize_variant(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).translate(_VARIANT_TRANSLATION)
    return re.sub(r"[\s·•・_-]+", "", normalized).casefold()


def truncate_text(text: str, limit: int = 90) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


class ResonanceQueryService:
    """实例级查询服务，持有跨消息复用的 TTL 缓存。"""

    def __init__(
        self,
        client: _LookupClient,
        *,
        prefer_exact_title: bool = True,
        fallback_fulltext_search: bool = True,
        team_result_mode: Literal["candidates", "summary"] = "candidates",
        cache_ttl_seconds: int = 0,
        cache_max_entries: int = 256,
        team_index: TeamIndex | None = None,
    ) -> None:
        self.client = client
        self.prefer_exact_title = prefer_exact_title
        self.fallback_fulltext_search = fallback_fulltext_search
        self.team_result_mode = team_result_mode
        self.cache_ttl_seconds = cache_ttl_seconds
        self.cache_max_entries = max(1, cache_max_entries)
        self.team_index = team_index
        self._cache: dict[tuple[str, str, int, str], tuple[float, WikiLookupResult]] = {}

    def clear_cache(self) -> None:
        """清空查询缓存。"""

        self._cache.clear()

    def set_team_index(self, team_index: TeamIndex | None) -> None:
        """替换当前索引，并使基于旧索引的缓存立即失效。"""

        if self.team_index is team_index:
            return
        self.team_index = team_index
        self.clear_cache()

    def _cache_key(self, query: str, mode: str, max_candidates: int) -> tuple[str, str, int, str]:
        normalized_query = normalize_lookup_query(query).casefold()
        return normalized_query, mode, max_candidates, self.team_result_mode

    def _prune_cache(self, now: float) -> None:
        if self.cache_ttl_seconds <= 0:
            self._cache.clear()
            return
        expired = [
            key
            for key, (timestamp, _) in self._cache.items()
            if now - timestamp > self.cache_ttl_seconds
        ]
        for key in expired:
            self._cache.pop(key, None)

    def _read_cache(self, query: str, mode: str, max_candidates: int) -> WikiLookupResult | None:
        if self.cache_ttl_seconds <= 0:
            return None
        now = time.time()
        self._prune_cache(now)
        cached = self._cache.get(self._cache_key(query, mode, max_candidates))
        return cached[1] if cached is not None else None

    def _write_cache(
        self,
        query: str,
        mode: str,
        max_candidates: int,
        result: WikiLookupResult,
    ) -> None:
        if self.cache_ttl_seconds <= 0 or result.status not in _CACHEABLE_STATUSES:
            return
        now = time.time()
        self._prune_cache(now)
        key = self._cache_key(query, mode, max_candidates)
        self._cache[key] = (now, result)
        if len(self._cache) > self.cache_max_entries:
            oldest_key = min(self._cache, key=lambda item: self._cache[item][0])
            self._cache.pop(oldest_key, None)

    def _find_trusted_main_candidate(
        self,
        candidates: list[WikiCandidate],
        normalized_query: str,
        *,
        prefer_team: bool,
    ) -> WikiCandidate | None:
        if prefer_team and normalized_query:
            for candidate in candidates:
                if normalized_query in candidate.title and "配队" in candidate.title:
                    return candidate
        for candidate in candidates:
            if candidate.title == normalized_query:
                return candidate
        if len(candidates) == 1 and candidates[0].title.startswith(normalized_query):
            return candidates[0]
        if normalized_query:
            for candidate in candidates:
                if candidate.title.startswith(normalized_query) and len(candidate.title) <= len(normalized_query) + 12:
                    return candidate
        return None

    async def _build_context_candidates(
        self,
        candidates: list[WikiCandidate],
        *,
        exclude_title: str | None = None,
        limit: int = 4,
    ) -> list[WikiCandidate]:
        selected = [candidate for candidate in candidates if candidate.title != exclude_title][:limit]
        fetch_indexes = [
            index
            for index, candidate in enumerate(selected)
            if not candidate.description
        ][:_MAX_CONTEXT_FETCHES]
        semaphore = asyncio.Semaphore(_MAX_CONTEXT_CONCURRENCY)

        async def fetch_description(index: int) -> tuple[int, str]:
            candidate = selected[index]
            try:
                async with semaphore:
                    page = await self.client.fetch_page_content(candidate.title)
            except WikiApiError:
                return index, ""
            return index, truncate_text(page.text)

        descriptions = {index: truncate_text(candidate.description) for index, candidate in enumerate(selected)}
        if fetch_indexes:
            fetched = await asyncio.gather(*(fetch_description(index) for index in fetch_indexes))
            descriptions.update(fetched)
        return [
            WikiCandidate(
                title=candidate.title,
                url=candidate.url,
                description=descriptions[index],
            )
            for index, candidate in enumerate(selected)
        ]

    def _canonical_character(self, query: str) -> str | None:
        if not self.team_index:
            return None
        normalized_query = _normalize_variant(query)
        if not normalized_query:
            return None
        for character in self.team_index.characters:
            if _normalize_variant(character) == normalized_query:
                return character
        return None

    def _match_teams_by(self, query: str) -> list[tuple[int, TeamInfo]]:
        """按固定优先级返回带分数的队伍匹配，分数相同保持索引顺序。"""

        if not self.team_index or not self.team_index.teams:
            return []
        normalized_query = query.strip()
        if not normalized_query:
            return []
        canonical = self._canonical_character(normalized_query)
        variant_query = _normalize_variant(normalized_query)

        scored: list[tuple[int, TeamInfo]] = []
        for team in self.team_index.teams:
            if team.name == normalized_query:
                score = 500
            elif team.name.startswith(normalized_query):
                score = 400
            elif normalized_query in team.name:
                score = 300
            elif normalized_query in team.members:
                score = 200
            elif canonical is not None and (
                canonical in team.name
                or canonical in team.members
                or variant_query == _normalize_variant(team.name)
                or any(variant_query == _normalize_variant(member) for member in team.members)
            ):
                score = 100
            else:
                continue
            scored.append((score, team))
        scored.sort(key=lambda item: -item[0])
        return scored

    def _team_to_candidate(self, team: TeamInfo) -> WikiCandidate:
        members = "、".join(team.members)
        description = f"分区:{team.section or '未分区'} 乘员:{members}"
        return WikiCandidate(
            title=team.name,
            url=urljoin(self.client.article_base_url, team.url),
            description=description,
        )

    async def _lookup_candidates(self, query: str, max_candidates: int) -> list[WikiCandidate]:
        """标题搜索优先，并按配置决定是否回退全文搜索。"""

        opensearch_error: WikiApiError | None = None
        try:
            candidates = await self.client.opensearch(query, limit=max_candidates)
        except WikiApiError as exc:
            opensearch_error = exc
            candidates = []
            if not self.fallback_fulltext_search:
                raise
        if candidates or not self.fallback_fulltext_search:
            return candidates

        try:
            return await self.client.search(query, limit=max_candidates)
        except WikiApiError as exc:
            if opensearch_error is not None:
                raise WikiApiError(
                    f"标题搜索与全文搜索均失败：{opensearch_error}；{exc}"
                ) from exc
            raise

    async def _lookup_team_index(
        self,
        query: str,
        mode: str,
        max_candidates: int,
    ) -> WikiLookupResult | None:
        matches = self._match_teams_by(query)
        if not matches:
            return None
        candidates = [self._team_to_candidate(team) for _, team in matches[:max_candidates]]
        has_unique_best = len(matches) == 1 or matches[0][0] > matches[1][0]
        if mode == "candidates" or self.team_result_mode == "candidates" or not has_unique_best:
            message = (
                "本地索引存在多个同等匹配的配队攻略，请从候选中确认："
                if not has_unique_best
                else "本地索引命中以下配队攻略："
            )
            return WikiLookupResult(status="ambiguous", candidates=candidates, message=message)

        best_team = matches[0][1]
        try:
            page = await self.client.fetch_page_content(best_team.page_title)
        except WikiApiError as exc:
            return WikiLookupResult(status="error", message=f"配队正文获取失败: {exc}")
        if not page.text:
            return WikiLookupResult(status="error", message=f"配队正文获取失败: {best_team.page_title} 内容为空")
        return WikiLookupResult(status="ok", page=page, candidates=candidates[1:])

    async def lookup(
        self,
        query: str,
        mode: str = "summary",
        max_candidates: int = 5,
    ) -> WikiLookupResult:
        raw_query = str(query or "").strip()
        if not raw_query:
            return WikiLookupResult(status="error", message="查询词不能为空。")

        normalized_mode = mode if mode in {"summary", "candidates"} else "summary"
        resolved_max_candidates = max(1, int(max_candidates))
        normalized_query = normalize_lookup_query(raw_query)
        cached = self._read_cache(raw_query, normalized_mode, resolved_max_candidates)
        if cached is not None:
            return cached

        prefer_team = is_team_query(raw_query) or is_team_query(normalized_query)
        if prefer_team and self.team_index is not None:
            result = await self._lookup_team_index(
                normalized_query,
                normalized_mode,
                resolved_max_candidates,
            )
            if result is not None:
                self._write_cache(raw_query, normalized_mode, resolved_max_candidates, result)
                return result

        try:
            candidates = await self._lookup_candidates(normalized_query, resolved_max_candidates)
        except WikiApiError as exc:
            return WikiLookupResult(status="error", message=f"WIKI 搜索失败: {exc}")

        if not candidates:
            result = WikiLookupResult(status="not_found", message="未找到明显匹配词条。")
            self._write_cache(raw_query, normalized_mode, resolved_max_candidates, result)
            return result

        if normalized_mode == "candidates":
            contexts = await self._build_context_candidates(candidates, limit=resolved_max_candidates)
            result = WikiLookupResult(
                status="ambiguous",
                candidates=contexts,
                message="以下词条可能相关：",
            )
            self._write_cache(raw_query, normalized_mode, resolved_max_candidates, result)
            return result

        trusted = (
            self._find_trusted_main_candidate(
                candidates,
                normalized_query,
                prefer_team=prefer_team,
            )
            if self.prefer_exact_title
            else None
        )
        if trusted is not None:
            try:
                page = await self.client.fetch_page_content(trusted.title)
            except WikiApiError as exc:
                return WikiLookupResult(status="error", message=f"WIKI 正文获取失败: {exc}")
            if page.text:
                related = await self._build_context_candidates(
                    candidates,
                    exclude_title=trusted.title,
                    limit=max(0, min(resolved_max_candidates - 1, 4)),
                )
                result = WikiLookupResult(status="ok", page=page, candidates=related)
                self._write_cache(raw_query, normalized_mode, resolved_max_candidates, result)
                return result

        contexts = await self._build_context_candidates(candidates, limit=resolved_max_candidates)
        result = WikiLookupResult(
            status="ambiguous",
            candidates=contexts,
            message="未找到足够可信的主词条，以下词条可能相关：",
        )
        self._write_cache(raw_query, normalized_mode, resolved_max_candidates, result)
        return result

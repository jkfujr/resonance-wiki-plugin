"""resonance_wiki_plugin 查询编排服务。

流程：问句归一化 → 搜索候选 → 主词条判定 → 内容获取 → 结果组装 → TTL 缓存。
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Protocol

from ..client import ResonanceWikiClient, WikiApiError
from ..indexer import TeamIndex, TeamInfo
from ..models import WikiCandidate, WikiLookupResult, WikiPageContent


class _LookupClient(Protocol):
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


_TEAM_KEYWORDS = (
    "配队",
    "组队",
    "阵容",
    "队伍",
    "怎么打",
    "攻略",
)


def is_team_query(query: str) -> bool:
    """判断问句是否包含配队/阵容意图。"""

    lowered = query.lower()
    return any(keyword in lowered for keyword in _TEAM_KEYWORDS)


def normalize_lookup_query(query: str) -> str:
    """把口语问句归一化为关键词。

    例："多萝西怎么配队" → "多萝西"
    """

    normalized = query.strip().strip(" \t\r\n\"'“”‘’")
    normalized = re.sub(r"[？?！!。.，、；;：:~～]+$", "", normalized)

    changed = True
    while changed and normalized:
        changed = False
        for prefix in _LEADING_PATTERNS:
            if normalized.startswith(prefix) and len(normalized) > len(prefix):
                normalized = normalized[len(prefix):].strip()
                changed = True
        for suffix in _TRAILING_PATTERNS:
            if normalized.endswith(suffix) and len(normalized) > len(suffix):
                normalized = normalized[: -len(suffix)].strip()
                changed = True

    normalized = normalized.strip().strip(" \t\r\n\"'“”‘’")
    normalized = re.sub(r"[？?！!。.，、；;：:~～]+$", "", normalized)
    return normalized or query.strip()


def truncate_text(text: str, limit: int = 90) -> str:
    compact = " ".join(text.split())
    if len(compact) <= limit:
        return compact
    return compact[: max(0, limit - 1)].rstrip() + "…"


class ResonanceQueryService:
    """雷索纳斯 wiki 查询服务。"""

    def __init__(
        self,
        client: _LookupClient,
        prefer_exact_title: bool = True,
        cache_ttl_seconds: int = 0,
        max_chars: int = 3500,
        team_index: TeamIndex | None = None,
    ) -> None:
        self.client = client
        self.prefer_exact_title = prefer_exact_title
        self.cache_ttl_seconds = cache_ttl_seconds
        self.max_chars = max_chars
        self.team_index = team_index
        self._cache: dict[tuple[str, str, int], tuple[float, WikiLookupResult]] = {}

    # ===== 缓存 =====

    def _read_cache(self, query: str, mode: str, max_candidates: int) -> WikiLookupResult | None:
        if self.cache_ttl_seconds <= 0:
            return None
        key = (query, mode, max_candidates)
        cached = self._cache.get(key)
        if not cached:
            return None
        timestamp, result = cached
        if time.time() - timestamp > self.cache_ttl_seconds:
            self._cache.pop(key, None)
            return None
        return result

    def _write_cache(self, query: str, mode: str, max_candidates: int, result: WikiLookupResult) -> None:
        if self.cache_ttl_seconds <= 0:
            return
        self._cache[(query, mode, max_candidates)] = (time.time(), result)

    # ===== 主词条判定 =====

    def _find_trusted_main_candidate(
        self,
        candidates: list[WikiCandidate],
        normalized_query: str,
        prefer_team: bool = False,
    ) -> WikiCandidate | None:
        # 配队意图：优先命中包含角色名且含"配队"的页面
        # （兼容"XXX-基础配队"与"配队推荐-XXX（那由他）队伍-洗牌核爆队"两种命名）
        if prefer_team and normalized_query:
            for candidate in candidates:
                title = candidate.title
                if normalized_query in title and "配队" in title:
                    return candidate

        for candidate in candidates:
            if candidate.title == normalized_query:
                return candidate

        if len(candidates) == 1:
            candidate = candidates[0]
            if candidate.title.startswith(normalized_query):
                return candidate

        # 兼容带后缀的角色页（如"多萝西·瑰晨"）与配队页（"多萝西-基础配队"）
        if normalized_query:
            for candidate in candidates:
                title = candidate.title
                if title.startswith(normalized_query) and len(title) <= len(normalized_query) + 12:
                    return candidate

        return None

    # ===== 候选上下文 =====

    async def _build_context_candidates(
        self,
        candidates: list[WikiCandidate],
        *,
        exclude_title: str | None = None,
        limit: int = 4,
    ) -> list[WikiCandidate]:
        contexts: list[WikiCandidate] = []
        for candidate in candidates:
            if exclude_title and candidate.title == exclude_title:
                continue
            description = truncate_text(candidate.description)
            if not description:
                try:
                    page = await self.client.fetch_page_content(candidate.title)
                except (WikiApiError, TimeoutError):
                    page = None
                if page is not None:
                    description = truncate_text(page.text)
            contexts.append(
                WikiCandidate(
                    title=candidate.title,
                    url=candidate.url,
                    description=description,
                )
            )
            if len(contexts) >= limit:
                break
        return contexts

    # ===== 本地索引查询 =====

    def _canonical_character(self, query: str) -> str | None:
        """把查询词归一化为角色索引中的标准名（用于同音字/异体字）。

        如"达斯汀"→"达斯廷"（编辑距离1）；"星花"包含匹配等。
        仅用于配队意图下扩大索引命中，不影响原查询词。
        """

        if not self.team_index or not self.team_index.characters:
            return None
        q = query.strip()
        if not q:
            return None
        if q in self.team_index.characters:
            return q
        for name in self.team_index.characters:
            if not name:
                continue
            # 同长度单字差异（达斯汀/达斯廷）
            if len(name) == len(q) and len(q) >= 2:
                diff = sum(a != b for a, b in zip(name, q))
                if diff == 1:
                    return name
            # 包含关系（查询词是标准名的一部分，或反之）
            if len(name) >= 2 and len(q) >= 2 and (name in q or q in name):
                return name
        return None

    def _match_teams_by(self, query: str, alt_query: str | None = None) -> tuple[TeamInfo | None, list[TeamInfo]]:
        if not self.team_index or not self.team_index.teams:
            return None, []
        q = query.strip()
        if not q:
            return None, []
        # 同时匹配原词与归一化词（如 达斯汀/达斯廷）
        names: set[str] = {q}
        if alt_query and alt_query.strip():
            names.add(alt_query.strip())

        scored: list[tuple[int, TeamInfo]] = []
        for team in self.team_index.teams:
            score = 0
            if team.name in names:
                score += 6
            if any(n and team.name.startswith(n) for n in names):
                score += 4
            elif any(n and n in team.name for n in names):
                score += 3
            if any(n and (n in m or m in n) for n in names for m in team.members):
                score += 1
            if score > 0:
                scored.append((score, team))

        if not scored:
            return None, []
        scored.sort(key=lambda item: (-item[0], item[1].name))
        return scored[0][1], [team for _, team in scored[1:]]

    def _search_team_index(self, query: str) -> tuple[TeamInfo | None, list[TeamInfo]]:
        """在本地索引中查找与查询词相关的队伍。

        返回 (最匹配队伍, 其他匹配队伍)。匹配规则：
        - 队名精确命中 / 以查询词开头（如"多萝西-基础配队"）
        - 队名包含查询词
        - 乘员列表包含查询词（如"达斯汀"命中他是乘员的队伍）
        - 原词未命中时用角色索引做同音/异体字归一后重试
        """

        best, others = self._match_teams_by(query)
        if best is not None:
            return best, others
        canon = self._canonical_character(query)
        if canon and canon != query:
            return self._match_teams_by(canon, alt_query=query)
        return None, []

    @staticmethod
    def _team_to_candidate(team: TeamInfo, article_base_url: str) -> WikiCandidate:
        members_desc = "、".join(team.members[:8])
        desc = f"分区:{team.section or '未分区'} 乘员:{members_desc}"
        if team.url.startswith("http"):
            url = team.url
        else:
            url = f"{article_base_url}{team.url.lstrip('/')}"
        return WikiCandidate(title=team.name, url=url, description=desc)

    # ===== 搜索 =====

    async def _lookup_candidates(self, query: str, max_candidates: int) -> list[WikiCandidate]:
        """opensearch 优先（标题前缀匹配），空结果回退全文搜索。"""

        try:
            candidates = await self.client.opensearch(query, limit=max_candidates)
        except (WikiApiError, TimeoutError):
            candidates = []
        if candidates:
            return candidates
        try:
            candidates = await self.client.search(query, limit=max_candidates)
        except (WikiApiError, TimeoutError):
            return []
        return candidates

    # ===== 主流程 =====

    async def lookup(
        self,
        query: str,
        mode: str = "summary",
        max_candidates: int = 5,
    ) -> WikiLookupResult:
        raw_query = str(query or "").strip()
        if not raw_query:
            return WikiLookupResult(status="error", message="查询词不能为空。")

        normalized_query = normalize_lookup_query(raw_query)
        prefer_team = is_team_query(raw_query) or is_team_query(normalized_query)
        cached = self._read_cache(raw_query, mode, max_candidates)
        if cached is not None:
            return cached

        # ── 本地索引优先（仅配队意图：角色 → 可配队队伍反查）──
        # 非配队意图（"XX是谁/介绍"）走 API，精确匹配角色页
        if mode == "summary" and prefer_team and self.team_index:
            best_team, other_teams = self._search_team_index(normalized_query)
            if best_team is not None:
                article_base = str(getattr(self.client, "article_base_url", ""))
                page: WikiPageContent | None = None
                try:
                    page = await self.client.fetch_page_content(best_team.page_title)
                except (WikiApiError, TimeoutError):
                    page = None
                # 正文过短（空模板页）时，按相关性顺序换下一个队伍
                if page is None or len(page.text) < 100:
                    for team in other_teams:
                        try:
                            candidate_page = await self.client.fetch_page_content(team.page_title)
                        except (WikiApiError, TimeoutError):
                            candidate_page = None
                        if candidate_page is not None and len(candidate_page.text) >= 100:
                            page = candidate_page
                            best_team = team
                            break
                if page is not None and len(page.text) >= 100:
                    candidates = [self._team_to_candidate(t, article_base) for t in other_teams[:4]]
                    result = WikiLookupResult(status="ok", page=page, candidates=candidates)
                    self._write_cache(raw_query, mode, max_candidates, result)
                    return result
                # 正文获取失败：至少返回本地索引命中的队伍列表
                all_teams = [best_team] + other_teams
                candidates = [self._team_to_candidate(t, article_base) for t in all_teams[:max_candidates]]
                result = WikiLookupResult(
                    status="ambiguous",
                    candidates=candidates,
                    message="本地索引命中以下配队攻略：",
                )
                self._write_cache(raw_query, mode, max_candidates, result)
                return result

        try:
            candidates = await self._lookup_candidates(normalized_query, max_candidates)
        except (WikiApiError, TimeoutError) as exc:
            result = WikiLookupResult(status="error", message=f"wiki 搜索失败: {exc}")
            self._write_cache(raw_query, mode, max_candidates, result)
            return result

        if not candidates:
            result = WikiLookupResult(status="not_found", message="未找到明显匹配词条。")
            self._write_cache(raw_query, mode, max_candidates, result)
            return result

        if mode == "candidates":
            contexts = await self._build_context_candidates(candidates, limit=max_candidates)
            result = WikiLookupResult(
                status="ambiguous",
                candidates=contexts,
                message="以下词条可能相关：",
            )
            self._write_cache(raw_query, mode, max_candidates, result)
            return result

        trusted = (
            self._find_trusted_main_candidate(candidates, normalized_query, prefer_team=prefer_team)
            if self.prefer_exact_title
            else None
        )

        if trusted is not None:
            try:
                page = await self.client.fetch_page_content(trusted.title)
            except (WikiApiError, TimeoutError):
                page = None
            if page is not None and page.text:
                related = await self._build_context_candidates(
                    candidates,
                    exclude_title=trusted.title,
                    limit=max(0, min(max_candidates - 1, 4)),
                )
                result = WikiLookupResult(status="ok", page=page, candidates=related)
                self._write_cache(raw_query, mode, max_candidates, result)
                return result

        contexts = await self._build_context_candidates(candidates, limit=max_candidates)
        result = WikiLookupResult(
            status="ambiguous",
            candidates=contexts,
            message="未找到足够可信的主词条，以下词条可能相关：",
        )
        self._write_cache(raw_query, mode, max_candidates, result)
        return result

    def lookup_sync(self, query: str, mode: str = "summary", max_candidates: int = 5) -> WikiLookupResult:
        return asyncio.run(self.lookup(query, mode=mode, max_candidates=max_candidates))

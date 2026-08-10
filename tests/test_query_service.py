"""查询服务测试。"""

from __future__ import annotations

import asyncio
import unittest

from .package import import_plugin_module

client_module = import_plugin_module("client")
indexer_module = import_plugin_module("indexer")
models_module = import_plugin_module("models")
query_module = import_plugin_module("services.query_service")

WikiApiError = client_module.WikiApiError
TeamIndex = indexer_module.TeamIndex
TeamInfo = indexer_module.TeamInfo
WikiCandidate = models_module.WikiCandidate
WikiPageContent = models_module.WikiPageContent
ResonanceQueryService = query_module.ResonanceQueryService


class FakeClient:
    article_base_url = "https://wiki.example/resonance/"

    def __init__(self) -> None:
        self.opensearch_results: list[WikiCandidate] = []
        self.search_results: list[WikiCandidate] = []
        self.opensearch_error: WikiApiError | None = None
        self.search_error: WikiApiError | None = None
        self.fetch_errors: set[str] = set()
        self.opensearch_calls = 0
        self.search_calls = 0
        self.fetch_calls: list[str] = []
        self.active_fetches = 0
        self.max_active_fetches = 0

    async def opensearch(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        del query
        self.opensearch_calls += 1
        if self.opensearch_error is not None:
            raise self.opensearch_error
        return self.opensearch_results[:limit]

    async def search(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        del query
        self.search_calls += 1
        if self.search_error is not None:
            raise self.search_error
        return self.search_results[:limit]

    async def fetch_page_content(self, title: str) -> WikiPageContent:
        self.fetch_calls.append(title)
        self.active_fetches += 1
        self.max_active_fetches = max(self.max_active_fetches, self.active_fetches)
        try:
            await asyncio.sleep(0)
            if title in self.fetch_errors:
                raise WikiApiError(f"{title} 获取失败")
            return WikiPageContent(
                title=title,
                text=f"{title} 正文内容",
                url=f"https://wiki.example/{title}",
            )
        finally:
            self.active_fetches -= 1


def make_team(name: str, members: list[str]) -> TeamInfo:
    return TeamInfo(
        name=name,
        page_title=name,
        section="常规",
        members=members,
        url=f"/resonance/{name}",
    )


class QueryServiceTests(unittest.IsolatedAsyncioTestCase):
    async def test_repeated_lookup_reuses_instance_cache(self) -> None:
        client = FakeClient()
        client.opensearch_results = [WikiCandidate("多萝西", "https://wiki.example/多萝西")]
        service = ResonanceQueryService(client, cache_ttl_seconds=60)

        first = await service.lookup("多萝西")
        second = await service.lookup("多萝西")

        self.assertEqual("ok", first.status)
        self.assertIs(first, second)
        self.assertEqual(1, client.opensearch_calls)
        self.assertEqual(["多萝西"], client.fetch_calls)

    async def test_error_result_is_not_cached(self) -> None:
        client = FakeClient()
        client.opensearch_error = WikiApiError("临时失败")
        service = ResonanceQueryService(
            client,
            fallback_fulltext_search=False,
            cache_ttl_seconds=60,
        )

        first = await service.lookup("测试")
        second = await service.lookup("测试")

        self.assertEqual("error", first.status)
        self.assertEqual("error", second.status)
        self.assertEqual(2, client.opensearch_calls)
        self.assertEqual({}, service._cache)

    async def test_fulltext_fallback_switch(self) -> None:
        disabled_client = FakeClient()
        disabled_client.search_results = [WikiCandidate("全文结果", "https://wiki.example/result")]
        disabled = ResonanceQueryService(disabled_client, fallback_fulltext_search=False)
        result = await disabled.lookup("测试")
        self.assertEqual("not_found", result.status)
        self.assertEqual(0, disabled_client.search_calls)

        enabled_client = FakeClient()
        enabled_client.search_results = [WikiCandidate("全文结果", "https://wiki.example/result")]
        enabled = ResonanceQueryService(enabled_client, fallback_fulltext_search=True)
        result = await enabled.lookup("测试", mode="candidates")
        self.assertEqual("ambiguous", result.status)
        self.assertEqual(1, enabled_client.search_calls)

    async def test_fulltext_fallback_recovers_from_opensearch_error(self) -> None:
        client = FakeClient()
        client.opensearch_error = WikiApiError("标题搜索暂时不可用")
        client.search_results = [WikiCandidate("全文结果", "https://wiki.example/result")]
        service = ResonanceQueryService(client, fallback_fulltext_search=True)

        result = await service.lookup("测试", mode="candidates")

        self.assertEqual("ambiguous", result.status)
        self.assertEqual(1, client.opensearch_calls)
        self.assertEqual(1, client.search_calls)

    async def test_default_team_mode_returns_candidates_without_fetching_content(self) -> None:
        client = FakeClient()
        index = TeamIndex(
            built_at=1,
            teams=[make_team("队伍甲", ["多萝西"]), make_team("队伍乙", ["多萝西"])],
            characters=["多萝西"],
        )
        service = ResonanceQueryService(client, team_index=index)

        result = await service.lookup("多萝西怎么配队")

        self.assertEqual("ambiguous", result.status)
        self.assertEqual(["队伍甲", "队伍乙"], [item.title for item in result.candidates])
        self.assertEqual([], client.fetch_calls)
        self.assertIn("分区:常规", result.candidates[0].description)
        self.assertIn("乘员:多萝西", result.candidates[0].description)

    async def test_summary_mode_fetches_only_unique_best_team(self) -> None:
        client = FakeClient()
        index = TeamIndex(
            built_at=1,
            teams=[make_team("多萝西-基础配队", ["多萝西"]), make_team("其他队", ["多萝西"])],
            characters=["多萝西"],
        )
        service = ResonanceQueryService(client, team_index=index, team_result_mode="summary")

        result = await service.lookup("多萝西怎么配队")

        self.assertEqual("ok", result.status)
        self.assertEqual("多萝西-基础配队", result.page.title)
        self.assertEqual(["多萝西-基础配队"], client.fetch_calls)

    async def test_summary_mode_keeps_tied_matches_ambiguous(self) -> None:
        client = FakeClient()
        index = TeamIndex(
            built_at=1,
            teams=[make_team("队伍甲", ["多萝西"]), make_team("队伍乙", ["多萝西"])],
            characters=["多萝西"],
        )
        service = ResonanceQueryService(client, team_index=index, team_result_mode="summary")

        result = await service.lookup("多萝西怎么配队")

        self.assertEqual("ambiguous", result.status)
        self.assertEqual([], client.fetch_calls)

    async def test_variant_match_does_not_use_generic_edit_distance(self) -> None:
        client = FakeClient()
        index = TeamIndex(
            built_at=1,
            teams=[make_team("那由他队", ["达斯廷"])],
            characters=["达斯廷"],
        )
        service = ResonanceQueryService(client, team_index=index)

        variant = await service.lookup("达斯汀怎么配队")
        unrelated = await service.lookup("达斯丁怎么配队")

        self.assertEqual("ambiguous", variant.status)
        self.assertEqual("那由他队", variant.candidates[0].title)
        self.assertNotEqual("那由他队", unrelated.page.title if unrelated.page else "")

    async def test_candidate_enrichment_has_fixed_request_limit_and_failure_isolation(self) -> None:
        client = FakeClient()
        client.opensearch_results = [
            WikiCandidate(f"候选{index}", f"https://wiki.example/{index}")
            for index in range(6)
        ]
        client.fetch_errors.add("候选1")
        service = ResonanceQueryService(client)

        result = await service.lookup("候选", mode="candidates", max_candidates=6)

        self.assertEqual("ambiguous", result.status)
        self.assertEqual(6, len(result.candidates))
        self.assertEqual(3, len(client.fetch_calls))
        self.assertLessEqual(client.max_active_fetches, 3)
        self.assertEqual("", result.candidates[1].description)

    async def test_cache_entry_limit_is_enforced(self) -> None:
        client = FakeClient()
        service = ResonanceQueryService(client, cache_ttl_seconds=60, cache_max_entries=2)

        await service.lookup("甲")
        await service.lookup("乙")
        await service.lookup("丙")

        self.assertEqual(2, len(service._cache))


if __name__ == "__main__":
    unittest.main()

"""网络客户端边界测试。"""

from __future__ import annotations

import unittest
from unittest.mock import patch

import aiohttp

from .package import import_plugin_module

client_module = import_plugin_module("client")
ResonanceWikiClient = client_module.ResonanceWikiClient
WikiApiError = client_module.WikiApiError


class FakeResponse:
    def __init__(self, status: int, payload: object = None, error: Exception | None = None) -> None:
        self.status = status
        self.payload = payload
        self.error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def json(self, *, content_type=None):
        del content_type
        if self.error is not None:
            raise self.error
        return self.payload


class FakeSession:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.closed = False
        self.calls = 0

    def get(self, url: str, *, params: dict[str, str]):
        del url, params
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    async def close(self) -> None:
        self.closed = True


def make_client(outcomes: list[object]) -> tuple[ResonanceWikiClient, FakeSession]:
    client = ResonanceWikiClient(
        base_url="https://wiki.example/api.php",
        article_base_url="https://wiki.example/resonance/",
        user_agent="test",
    )
    session = FakeSession(outcomes)
    client._session = session
    return client, session


async def no_sleep(delay: float) -> None:
    del delay


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_start_reuses_one_session_until_close(self) -> None:
        client = ResonanceWikiClient(
            base_url="https://wiki.example/api.php",
            article_base_url="https://wiki.example/resonance/",
            user_agent="test",
        )
        session = FakeSession([])

        with patch.object(client_module.aiohttp, "ClientSession", return_value=session) as factory:
            await client.start()
            await client.start()

        factory.assert_called_once()
        await client.close()
        self.assertTrue(session.closed)

    async def test_connection_failure_and_timeout_are_retried_then_converted(self) -> None:
        for failure in (aiohttp.ClientConnectionError("断开"), TimeoutError("超时")):
            with self.subTest(failure=type(failure).__name__):
                client, session = make_client([failure, type(failure)(str(failure)), type(failure)(str(failure))])
                with patch.object(client_module.asyncio, "sleep", no_sleep):
                    with self.assertRaises(WikiApiError):
                        await client.opensearch("测试")
                self.assertEqual(3, session.calls)

    async def test_429_and_retryable_5xx_are_retried(self) -> None:
        success = FakeResponse(200, ["测试", [], [], []])
        for status in (429, 502, 503, 504):
            with self.subTest(status=status):
                client, session = make_client(
                    [FakeResponse(status, {"error": {"code": "busy", "info": "稍后重试"}}), success]
                )
                with patch.object(client_module.asyncio, "sleep", no_sleep):
                    await client.opensearch("测试")
                self.assertEqual(2, session.calls)

    async def test_non_retryable_4xx_and_500_are_not_retried(self) -> None:
        for status in (400, 404, 500):
            with self.subTest(status=status):
                client, session = make_client(
                    [FakeResponse(status, {"error": {"code": "bad", "info": "参数错误"}})]
                )
                with self.assertRaisesRegex(WikiApiError, f"HTTP {status}"):
                    await client.opensearch("测试")
                self.assertEqual(1, session.calls)

    async def test_non_json_response_is_converted(self) -> None:
        client, session = make_client([FakeResponse(200, error=ValueError("不是 JSON"))])

        with self.assertRaisesRegex(WikiApiError, "响应不是有效 JSON"):
            await client.opensearch("测试")

        self.assertEqual(1, session.calls)

    async def test_mediawiki_error_keeps_operation_status_and_code(self) -> None:
        client, _ = make_client(
            [FakeResponse(200, {"error": {"code": "missingtitle", "info": "页面不存在"}})]
        )

        with self.assertRaisesRegex(WikiApiError, "标题搜索失败: HTTP 200，MediaWiki missingtitle"):
            await client.opensearch("测试")

    async def test_page_content_falls_back_to_wikitext_and_encodes_url(self) -> None:
        client, session = make_client(
            [
                FakeResponse(200, {"parse": {"text": ""}}),
                FakeResponse(
                    200,
                    {
                        "query": {
                            "pages": [
                                {
                                    "title": "角色 A/B",
                                    "pageid": 7,
                                    "revisions": [{"slots": {"main": {"content": "[[角色|正文]]"}}}],
                                }
                            ]
                        }
                    },
                ),
            ]
        )

        page = await client.fetch_page_content("角色 A/B")

        self.assertEqual("正文", page.text)
        self.assertTrue(page.url.endswith("/%E8%A7%92%E8%89%B2%20A%2FB"))
        self.assertEqual(2, session.calls)


if __name__ == "__main__":
    unittest.main()

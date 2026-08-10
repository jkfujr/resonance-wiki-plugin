"""插件生命周期和组件注册测试。"""

from __future__ import annotations

import logging
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from .package import import_plugin_module, plugin_package

models_module = import_plugin_module("models")
plugin_module = import_plugin_module("plugin")
client_module = import_plugin_module("client")

WikiCandidate = models_module.WikiCandidate
WikiPageContent = models_module.WikiPageContent
ResonanceWikiPlugin = plugin_module.ResonanceWikiPlugin
WikiApiError = client_module.WikiApiError


class FakeRuntimeClient:
    instances: list["FakeRuntimeClient"] = []
    index_fetches = 0

    def __init__(
        self,
        base_url: str,
        article_base_url: str,
        user_agent: str,
        timeout_seconds: int,
        cookie_string: str,
        referer: str,
    ) -> None:
        self.base_url = base_url
        self.article_base_url = article_base_url
        self.user_agent = user_agent
        self.timeout_seconds = timeout_seconds
        self.cookie_string = cookie_string
        self.referer = referer
        self.started = False
        self.closed = False
        self.opensearch_calls = 0
        self.fetch_calls = 0
        self.instances.append(self)

    async def start(self) -> None:
        self.started = True

    async def close(self) -> None:
        self.closed = True

    async def fetch_rendered_html(self, title: str) -> str:
        del title
        type(self).index_fetches += 1
        return """
        <div class='pic-button-team' data-param1='常规' data-param2='多萝西'>
          <a href='/resonance/多萝西队' title='多萝西队'>查看</a>
        </div>
        """

    async def opensearch(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        del limit
        self.opensearch_calls += 1
        return [WikiCandidate(query, f"https://wiki.example/{query}")]

    async def search(self, query: str, limit: int = 5) -> list[WikiCandidate]:
        del query, limit
        return []

    async def fetch_page_content(self, title: str) -> WikiPageContent:
        self.fetch_calls += 1
        return WikiPageContent(title=title, text="正文", url=f"https://wiki.example/{title}")


class PluginTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        FakeRuntimeClient.instances.clear()
        FakeRuntimeClient.index_fetches = 0

    def test_get_components_registers_tool_and_home_card(self) -> None:
        plugin = plugin_package.create_plugin()

        components = plugin.get_components()
        identities = {(item["type"], item["name"]) for item in components}

        self.assertIn(("TOOL", "resonance_wiki_lookup"), identities)
        self.assertIn(("HOME_CARD", "resonance_wiki_status"), identities)

    def test_config_schema_contains_password_and_team_mode_enum(self) -> None:
        schema = ResonanceWikiPlugin.build_config_schema()
        auth_field = schema["sections"]["auth"]["fields"]["cookie_string"]
        team_mode = schema["sections"]["tool"]["fields"]["team_result_mode"]

        self.assertEqual("password", auth_field["input_type"])
        self.assertEqual(["candidates", "summary"], team_mode["choices"])

    async def test_config_update_rebuilds_runtime_clears_cache_and_controls_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plugin = ResonanceWikiPlugin()
            plugin.set_plugin_config(plugin.build_default_config())
            plugin._set_context(
                SimpleNamespace(
                    paths=SimpleNamespace(data_dir=Path(directory)),
                    logger=logging.getLogger("resonance-wiki-test"),
                )
            )

            with patch.object(plugin_module, "ResonanceWikiClient", FakeRuntimeClient):
                await plugin.on_load()
                await plugin._ensure_index()
                initial_client = plugin._client
                self.assertIsNotNone(plugin._team_index)

                await plugin._query_service.lookup("多萝西是谁")
                self.assertTrue(plugin._query_service._cache)

                disabled_config = plugin.build_default_config()
                disabled_config["auth"]["cookie_string"] = "SESSDATA=新值"
                disabled_config["index"]["enabled"] = False
                plugin.set_plugin_config(disabled_config)
                await plugin.on_config_update("self", disabled_config, "1.2.0")

                self.assertTrue(initial_client.closed)
                self.assertEqual("SESSDATA=新值", plugin._client.cookie_string)
                self.assertIsNone(plugin._team_index)
                self.assertEqual({}, plugin._query_service._cache)

                fetches_before_enable = FakeRuntimeClient.index_fetches
                enabled_config = plugin.build_default_config()
                enabled_config["auth"]["cookie_string"] = "SESSDATA=新值"
                plugin.set_plugin_config(enabled_config)
                await plugin.on_config_update("self", enabled_config, "1.2.0")

                self.assertIsNotNone(plugin._team_index)
                self.assertGreater(FakeRuntimeClient.index_fetches, fetches_before_enable)
                await plugin.on_unload()
                self.assertTrue(plugin._client is None)

    async def test_failed_refresh_preserves_old_memory_and_disk_index(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            plugin = ResonanceWikiPlugin()
            plugin.set_plugin_config(plugin.build_default_config())
            plugin._set_context(
                SimpleNamespace(
                    paths=SimpleNamespace(data_dir=Path(directory)),
                    logger=logging.getLogger("resonance-wiki-refresh-test"),
                )
            )

            with patch.object(plugin_module, "ResonanceWikiClient", FakeRuntimeClient):
                await plugin.on_load()
                await plugin._ensure_index()
                old_index = plugin._team_index
                old_file = plugin._index_path.read_text(encoding="utf-8")

                async def fail_build(client):
                    del client
                    raise WikiApiError("模拟刷新失败")

                with patch.object(plugin_module, "build_team_index", fail_build):
                    refreshed = await plugin._refresh_index(force=True)

                self.assertFalse(refreshed)
                self.assertIs(old_index, plugin._team_index)
                self.assertEqual(old_file, plugin._index_path.read_text(encoding="utf-8"))
                await plugin.on_unload()


if __name__ == "__main__":
    unittest.main()

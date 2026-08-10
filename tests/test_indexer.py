"""索引解析与持久化测试。"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from .package import import_plugin_module

client_module = import_plugin_module("client")
indexer_module = import_plugin_module("indexer")

WikiApiError = client_module.WikiApiError
TeamIndex = indexer_module.TeamIndex
build_team_index = indexer_module.build_team_index
load_index = indexer_module.load_index
parse_team_cards = indexer_module.parse_team_cards
save_index = indexer_module.save_index


VALID_CARD_HTML = """
<div data-param2='多萝西, 达斯廷' data-extra='x' class='wide pic-button-team selected'
     data-param1='常规区'>
  <span><a data-extra='y' title='多萝西-基础配队' href='/resonance/多萝西-基础配队'>查看</a></span>
</div>
"""


class FakeIndexClient:
    def __init__(self, raw_html: str) -> None:
        self.raw_html = raw_html
        self.calls = 0

    async def fetch_rendered_html(self, title: str) -> str:
        self.calls += 1
        self.title = title
        return self.raw_html


class IndexerTests(unittest.IsolatedAsyncioTestCase):
    def test_parser_accepts_attribute_order_single_quotes_and_extra_attributes(self) -> None:
        teams = parse_team_cards(VALID_CARD_HTML)

        self.assertEqual(1, len(teams))
        self.assertEqual("多萝西-基础配队", teams[0].name)
        self.assertEqual("常规区", teams[0].section)
        self.assertEqual(["多萝西", "达斯廷"], teams[0].members)

    def test_parser_skips_cards_with_missing_required_fields(self) -> None:
        html = """
        <div class='pic-button-team' data-param1='常规' data-param2=''>
          <a href='/resonance/a' title='缺成员'>查看</a>
        </div>
        <div class='pic-button-team' data-param1='常规' data-param2='角色'>
          <a title='缺链接'>查看</a>
        </div>
        """
        self.assertEqual([], parse_team_cards(html))

    async def test_build_index_uses_one_page_and_derives_characters(self) -> None:
        client = FakeIndexClient(VALID_CARD_HTML)

        index = await build_team_index(client)

        self.assertEqual(1, client.calls)
        self.assertEqual("配队攻略", client.title)
        self.assertEqual(["多萝西", "达斯廷"], index.characters)
        self.assertEqual(2, index.version)

    async def test_empty_or_unparseable_page_fails_refresh(self) -> None:
        for raw_html in ("", "<div>没有队伍卡片</div>"):
            with self.subTest(raw_html=raw_html):
                with self.assertRaises(WikiApiError):
                    await build_team_index(FakeIndexClient(raw_html))

    def test_old_version_and_damaged_json_are_discarded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "team_index.json"
            path.write_text('{"version": 1}', encoding="utf-8")
            self.assertIsNone(load_index(path))
            path.write_text("{损坏", encoding="utf-8")
            self.assertIsNone(load_index(path))

    def test_save_is_atomic_and_load_validates_fields(self) -> None:
        teams = parse_team_cards(VALID_CARD_HTML)
        index = TeamIndex(built_at=123.0, teams=teams, characters=["多萝西", "达斯廷"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "team_index.json"
            save_index(index, path)

            loaded = load_index(path)
            self.assertIsNotNone(loaded)
            self.assertEqual("多萝西-基础配队", loaded.teams[0].page_title)
            self.assertFalse(path.with_name(f".{path.name}.tmp").exists())

            data = json.loads(path.read_text(encoding="utf-8"))
            data["teams"][0]["members"] = "不是列表"
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            self.assertIsNone(load_index(path))


if __name__ == "__main__":
    unittest.main()

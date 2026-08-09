"""resonance_wiki_plugin 本地索引构建。

数据源（实测 2026-08）：
- "配队攻略"页渲染 HTML 中的 pic-button-team 卡片：
  队伍名 + 分区(data-param1) + 乘员列表(data-param2) + 链接，一次 parse 全拿到
- categorymembers 拉取 分类:乘员 全部角色（配合 B 站 Cookie 抗风控）

用途：
- 角色 → 可配队队伍 反向查询（如"达斯汀怎么配队"能命中他是乘员的队伍）
- 角色图鉴校验（"XX是谁"先本地确认角色存在性）
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from .client import ResonanceWikiClient, WikiApiError

# 配队攻略聚合页（渲染后含全部队伍卡片）
TEAM_INDEX_PAGE = "配队攻略"
# 角色分类
CHARACTER_CATEGORY = "乘员"

# 队伍卡片正则：<div class="pic-button-team ..." data-param0="..." data-param1="分区" data-param2="乘员,乘员"...>
_CARD_RE = re.compile(
    r'<div class="pic-button-team[^"]*"\s+data-param0="[^"]*"\s+data-param1="([^"]*)"\s+'
    r'data-param2="([^"]*)".*?<a[^>]*href="(/resonance/[^"]+)"[^>]*title="([^"]+)"',
    re.S,
)


@dataclass(slots=True)
class TeamInfo:
    """一支配队攻略。"""

    name: str
    page_title: str
    section: str
    members: list[str] = field(default_factory=list)
    url: str = ""


@dataclass(slots=True)
class TeamIndex:
    """本地索引。"""

    version: int = 1
    built_at: float = 0.0
    teams: list[TeamInfo] = field(default_factory=list)
    characters: list[str] = field(default_factory=list)


class _IndexClient(Protocol):
    async def fetch_rendered_html(self, title: str) -> str: ...

    async def fetch_category_members(self, category: str, limit: int = 500) -> list[str]: ...


def parse_team_cards(raw_html: str) -> list[TeamInfo]:
    """从配队攻略页渲染 HTML 提取队伍卡片。"""

    teams: list[TeamInfo] = []
    seen: set[str] = set()
    for match in _CARD_RE.finditer(raw_html):
        section = (match.group(1) or "").strip()
        members_raw = (match.group(2) or "").strip()
        href = match.group(3).strip()
        title = (match.group(4) or "").strip()
        if not title or title in seen:
            continue
        seen.add(title)
        members = [m.strip() for m in members_raw.split(",") if m.strip()]
        teams.append(
            TeamInfo(
                name=title,
                page_title=title,
                section=section,
                members=members,
                url=href,
            )
        )
    return teams


async def build_team_index(client: _IndexClient) -> TeamIndex:
    """构建完整索引：队伍卡片 + 角色分类成员。"""

    index = TeamIndex(built_at=time.time())

    try:
        raw_html = await client.fetch_rendered_html(TEAM_INDEX_PAGE)
        index.teams = parse_team_cards(raw_html)
    except (WikiApiError, TimeoutError):
        index.teams = []

    try:
        index.characters = await client.fetch_category_members(CHARACTER_CATEGORY)
    except (WikiApiError, TimeoutError):
        index.characters = []

    return index


def save_index(index: TeamIndex, path: str | Path) -> None:
    """保存索引到 JSON 文件。"""

    data = {
        "version": index.version,
        "built_at": index.built_at,
        "teams": [asdict(t) for t in index.teams],
        "characters": index.characters,
    }
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def load_index(path: str | Path) -> TeamIndex | None:
    """从 JSON 文件加载索引，损坏/缺失返回 None。"""

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        teams = [
            TeamInfo(
                name=t.get("name", ""),
                page_title=t.get("page_title", "") or t.get("name", ""),
                section=t.get("section", ""),
                members=list(t.get("members", [])),
                url=t.get("url", ""),
            )
            for t in data.get("teams", [])
            if t.get("name")
        ]
        return TeamIndex(
            version=data.get("version", 1),
            built_at=data.get("built_at", 0.0),
            teams=teams,
            characters=list(data.get("characters", [])),
        )
    except (OSError, ValueError, TypeError):
        return None

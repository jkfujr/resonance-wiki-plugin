"""雷索纳斯配队聚合页本地索引。"""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol

from .client import WikiApiError

TEAM_INDEX_PAGE = "配队攻略"
INDEX_VERSION = 2
_MEMBER_SEPARATOR_RE = re.compile(r"[,，、]")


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
    """本地配队索引。"""

    version: int = INDEX_VERSION
    built_at: float = 0.0
    teams: list[TeamInfo] = field(default_factory=list)
    characters: list[str] = field(default_factory=list)


class _IndexClient(Protocol):
    async def fetch_rendered_html(self, title: str) -> str: ...


class _TeamCardParser(HTMLParser):
    """解析 ``pic-button-team`` 卡片，不依赖属性顺序和引号形式。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.teams: list[TeamInfo] = []
        self._active: dict[str, object] | None = None
        self._div_depth = 0
        self._seen_titles: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = {name: value or "" for name, value in attrs}
        if self._active is not None:
            if tag == "div":
                self._div_depth += 1
            if tag == "a":
                if not self._active["href"]:
                    self._active["href"] = attributes.get("href", "").strip()
                if not self._active["title"]:
                    self._active["title"] = attributes.get("title", "").strip()
            return

        if tag != "div":
            return
        class_names = set(attributes.get("class", "").split())
        if "pic-button-team" not in class_names:
            return
        members = [
            member.strip()
            for member in _MEMBER_SEPARATOR_RE.split(attributes.get("data-param2", ""))
            if member.strip()
        ]
        self._active = {
            "section": attributes.get("data-param1", "").strip(),
            "members": members,
            "href": "",
            "title": "",
        }
        self._div_depth = 1

    def handle_endtag(self, tag: str) -> None:
        if self._active is None or tag != "div":
            return
        self._div_depth -= 1
        if self._div_depth:
            return

        title = str(self._active["title"]).strip()
        href = str(self._active["href"]).strip()
        section = str(self._active["section"]).strip()
        members = self._active["members"]
        if (
            title
            and href
            and isinstance(members, list)
            and members
            and title not in self._seen_titles
        ):
            self._seen_titles.add(title)
            self.teams.append(
                TeamInfo(
                    name=title,
                    page_title=title,
                    section=section,
                    members=members,
                    url=href,
                )
            )
        self._active = None
        self._div_depth = 0


def parse_team_cards(raw_html: str) -> list[TeamInfo]:
    """从配队攻略页渲染 HTML 提取有效队伍卡片。"""

    parser = _TeamCardParser()
    parser.feed(raw_html)
    parser.close()
    return parser.teams


async def build_team_index(client: _IndexClient) -> TeamIndex:
    """只读取一次配队聚合页，并从成员列表派生角色集合。"""

    raw_html = await client.fetch_rendered_html(TEAM_INDEX_PAGE)
    teams = parse_team_cards(raw_html)
    if not teams:
        raise WikiApiError("配队索引刷新失败: 聚合页中没有有效队伍卡片")
    characters = sorted({member for team in teams for member in team.members})
    return TeamIndex(built_at=time.time(), teams=teams, characters=characters)


def save_index(index: TeamIndex, path: str | Path) -> None:
    """先写临时文件，再原子替换正式索引。"""

    data = {
        "version": index.version,
        "built_at": index.built_at,
        "teams": [asdict(team) for team in index.teams],
        "characters": index.characters,
    }
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.tmp")
    try:
        temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)
    finally:
        if temporary.exists():
            temporary.unlink()


def _valid_text(value: object, *, allow_empty: bool = False) -> bool:
    return isinstance(value, str) and (allow_empty or bool(value.strip()))


def load_index(path: str | Path) -> TeamIndex | None:
    """加载并严格校验 v2 索引；旧版本或损坏内容直接作废。"""

    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeError):
        return None
    if not isinstance(data, dict) or data.get("version") != INDEX_VERSION:
        return None

    built_at = data.get("built_at")
    raw_teams = data.get("teams")
    raw_characters = data.get("characters")
    if (
        isinstance(built_at, bool)
        or not isinstance(built_at, (int, float))
        or built_at <= 0
        or not isinstance(raw_teams, list)
        or not raw_teams
        or not isinstance(raw_characters, list)
        or not all(_valid_text(character) for character in raw_characters)
    ):
        return None

    teams: list[TeamInfo] = []
    for raw_team in raw_teams:
        if not isinstance(raw_team, dict):
            return None
        name = raw_team.get("name")
        page_title = raw_team.get("page_title")
        section = raw_team.get("section")
        members = raw_team.get("members")
        url = raw_team.get("url")
        if (
            not _valid_text(name)
            or not _valid_text(page_title)
            or not _valid_text(section, allow_empty=True)
            or not isinstance(members, list)
            or not members
            or not all(_valid_text(member) for member in members)
            or not _valid_text(url)
        ):
            return None
        teams.append(
            TeamInfo(
                name=name.strip(),
                page_title=page_title.strip(),
                section=section.strip(),
                members=[member.strip() for member in members],
                url=url.strip(),
            )
        )

    return TeamIndex(
        built_at=float(built_at),
        teams=teams,
        characters=[character.strip() for character in raw_characters],
    )

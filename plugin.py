"""resonance_wiki_plugin 主入口 — 适配 maibot_sdk 2.x。

提供 ``resonance_wiki_lookup`` Tool，供 LLM 根据群友提问自动检索
雷索纳斯BWIKI（wiki.biligame.com/resonance）的配队、角色、装备等攻略内容。

v1.1 增强：
- B 站 Cookie 支持（显著降低 BWIKI 风控）
- 本地索引（配队攻略 + 角色列表），角色 → 可配队队伍反向查询
- WebUI 首页状态卡片
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

from maibot_sdk import HomeCard, MaiBotPlugin, Tool
from maibot_sdk.types import ToolParameterInfo, ToolParamType

from .client import ResonanceWikiClient
from .config import ResonanceWikiPluginConfig
from .indexer import TeamIndex, build_team_index, load_index, save_index
from .models import WikiLookupResult
from .services.query_service import ResonanceQueryService


class ResonanceWikiPlugin(MaiBotPlugin):
    """雷索纳斯WIKI查询插件主类。"""

    config_model = ResonanceWikiPluginConfig

    def __init__(self) -> None:
        self._team_index: TeamIndex | None = None
        self._index_path: Path | None = None
        self._index_refreshing = False

    # ===== 生命周期 =====

    async def on_load(self) -> None:
        cfg = self.config
        self.ctx.logger.info(
            "resonance_wiki_plugin v%s 已加载 (timeout=%ds, cache_ttl=%ds, "
            "cookie=%s, index=%s, max_candidates=%d, max_chars=%d)",
            cfg.plugin.version,
            cfg.network.timeout_seconds,
            cfg.cache.ttl_seconds,
            "已配置" if cfg.auth.cookie_string else "未配置",
            "enabled" if cfg.index.enabled else "disabled",
            cfg.result.max_candidates,
            cfg.result.max_chars,
        )

        # 数据目录（SDK 2.6+：ctx.paths.data_dir 为插件专属持久化目录）
        try:
            data_dir = Path(self.ctx.paths.data_dir)
        except Exception:  # noqa: BLE001 测试环境无 ctx 时兜底
            data_dir = None
        if data_dir is not None:
            self._index_path = data_dir / "team_index.json"
            if cfg.index.enabled:
                idx = load_index(self._index_path)
                if idx is not None and self._index_fresh(idx):
                    self._team_index = idx
                    self.ctx.logger.info(
                        "本地索引已加载: 队伍%d 角色%d", len(idx.teams), len(idx.characters)
                    )
                elif idx is not None:
                    self.ctx.logger.info("本地索引过期，后台刷新中…")
                    asyncio.create_task(self._refresh_index())

    async def on_unload(self) -> None:
        self.ctx.logger.info("resonance_wiki_plugin 已卸载")

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        del config_data
        self.ctx.logger.info("配置更新事件: scope=%s version=%s", scope, version)
        if scope == "self" and self.config.index.enabled:
            asyncio.create_task(self._refresh_index())

    # ===== 索引 =====

    def _index_fresh(self, idx: TeamIndex) -> bool:
        return bool(idx.built_at) and (
            time.time() - idx.built_at < self.config.index.refresh_hours * 3600
        )

    def _build_client(self) -> ResonanceWikiClient:
        cfg = self.config
        return ResonanceWikiClient(
            base_url=cfg.api.base_url,
            article_base_url=cfg.api.article_base_url,
            user_agent=cfg.api.user_agent,
            timeout_seconds=cfg.network.timeout_seconds,
            cookie_string=cfg.auth.cookie_string,
            referer=cfg.api.referer,
        )

    async def _ensure_index(self) -> None:
        """确保索引可用（新鲜 / 已构建 / 构建失败则静默）。

        首次查询会触发一次构建（约 1~2 次 API 请求），之后走本地索引。
        """

        if not self.config.index.enabled or self._index_refreshing:
            return
        if self._team_index is not None and self._index_fresh(self._team_index):
            return
        self._index_refreshing = True
        try:
            index = await build_team_index(self._build_client())
            if index.teams or index.characters:
                self._team_index = index
                if self._index_path is not None:
                    save_index(index, self._index_path)
                self.ctx.logger.info(
                    "本地索引已更新: 队伍%d 角色%d", len(index.teams), len(index.characters)
                )
            else:
                self.ctx.logger.warning("本地索引构建结果为空，本次查询走 API 兜底")
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.warning("本地索引构建失败: %s", exc)
        finally:
            self._index_refreshing = False

    async def _refresh_index(self) -> None:
        """强制刷新索引（on_load 过期 / 配置热更新时调用）。"""

        await self._ensure_index()

    # ===== 内部辅助 =====

    def _build_service(self) -> ResonanceQueryService:
        cfg = self.config
        client = self._build_client()
        return ResonanceQueryService(
            client=client,
            prefer_exact_title=cfg.tool.prefer_exact_title,
            cache_ttl_seconds=cfg.cache.ttl_seconds,
            max_chars=cfg.result.max_chars,
            team_index=self._team_index,
        )

    @staticmethod
    def _format_result(result: WikiLookupResult, max_chars: int) -> str:
        if result.status == "ok" and result.page is not None:
            lines = [
                f"词条:{result.page.title}",
                f"链接:{result.page.url}",
                "正文:",
                result.page.text[:max_chars],
            ]
            if result.candidates:
                lines.append("")
                lines.append("相关语境:")
                for index, item in enumerate(result.candidates, start=1):
                    lines.append(f"{index}. {item.title}")
                    if item.description:
                        lines.append(f"简介:{item.description}")
                    lines.append(f"链接:{item.url}")
            return "\n".join(lines)

        if result.status == "ambiguous":
            lines = [result.message or "以下词条可能相关:"]
            for index, item in enumerate(result.candidates, start=1):
                lines.append(f"{index}. {item.title}")
                if item.description:
                    lines.append(f"简介:{item.description}")
                lines.append(f"链接:{item.url}")
            return "\n".join(lines)

        if result.status == "not_found":
            return result.message or "未找到明显匹配词条。"

        return result.message or "雷索纳斯WIKI查询暂时不可用。"

    # ===== HomeCard: WebUI 首页状态卡片 =====

    @HomeCard(
        "resonance_wiki_status",
        title="雷索纳斯WIKI查询",
        description="BWIKI 攻略检索插件：配队/角色/装备查询状态",
        content=[
            {
                "type": "markdown",
                "content": "群友问\"XX怎么配队\"时自动检索 [雷索纳斯BWIKI](https://wiki.biligame.com/resonance/) 攻略。",
            },
            {
                "type": "actions",
                "actions": [
                    {"label": "打开配置", "url": "/plugin-config?plugin=jkfujr.resonance-wiki-plugin"},
                ],
            },
        ],
        link_url="/plugin-config?plugin=jkfujr.resonance-wiki-plugin",
        link_label="插件配置",
        width="medium",
        order=130,
    )
    async def home_card_status(self) -> None:
        """声明首页状态卡片。"""

        return None

    # ===== Tool: resonance_wiki_lookup =====

    @Tool(
        "resonance_wiki_lookup",
        description="查询雷索纳斯BWIKI（wiki.biligame.com/resonance）的游戏攻略内容",
        brief_description="查询雷索纳斯BWIKI百科：角色、配队、装备等游戏攻略",
        detailed_description=(
            "按用户提问自动检索雷索纳斯BWIKI并返回攻略内容。适用于："
            "角色怎么配队/组队、角色介绍、装备与词条推荐等游戏攻略问题。"
            "优先使用本地索引定位角色可用的全部配队队伍，再取攻略正文。"
            "参数说明：\n"
            "- query：string，必填。查询关键词、角色名或自然语言问句"
            "（如\"多萝西怎么配队\"\"生驹配队\"\"配队攻略\"）。\n"
            "- mode：string，可选。summary=返回主词条详细内容（默认）；"
            "candidates=只返回候选列表供用户选择。\n"
            "- max_candidates：integer，可选。候选数量上限，留空使用配置默认值。\n"
            "命中主词条时返回正文摘要与相关语境；无法确定主词条时返回候选列表。"
        ),
        parameters=[
            ToolParameterInfo(
                name="query",
                param_type=ToolParamType.STRING,
                description="查询关键词、角色名或自然语言问句",
                required=True,
            ),
            ToolParameterInfo(
                name="mode",
                param_type=ToolParamType.STRING,
                description="查询模式: summary(主词条详细内容) 或 candidates(候选列表)",
                required=False,
                enum_values=["summary", "candidates"],
                default="summary",
            ),
            ToolParameterInfo(
                name="max_candidates",
                param_type=ToolParamType.INTEGER,
                description="候选数量上限，留空使用配置默认值",
                required=False,
            ),
        ],
    )
    async def handle_resonance_wiki_lookup(
        self,
        query: str = "",
        mode: str = "summary",
        max_candidates: int | None = None,
        **kwargs: Any,
    ) -> dict[str, str]:
        del kwargs
        normalized_query = str(query or "").strip()
        if not normalized_query:
            return {"name": "resonance_wiki_lookup", "content": "查询词不能为空。"}

        normalized_mode = str(mode or "summary").strip() or "summary"
        if normalized_mode not in ("summary", "candidates"):
            normalized_mode = "summary"

        cfg = self.config
        default_max_candidates = cfg.result.max_candidates
        try:
            resolved_max_candidates = (
                int(max_candidates) if max_candidates is not None else default_max_candidates
            )
        except (TypeError, ValueError):
            resolved_max_candidates = default_max_candidates
        if resolved_max_candidates <= 0:
            resolved_max_candidates = default_max_candidates

        # 首次查询顺带确保索引可用（构建失败不影响查询）
        await self._ensure_index()

        service = self._build_service()
        try:
            result = await service.lookup(
                normalized_query,
                mode=normalized_mode,
                max_candidates=resolved_max_candidates,
            )
        except Exception as exc:  # noqa: BLE001
            self.ctx.logger.error("resonance_wiki_lookup 执行异常: %s", exc, exc_info=True)
            return {
                "name": "resonance_wiki_lookup",
                "content": f"雷索纳斯WIKI查询失败: {exc}",
            }

        return {
            "name": "resonance_wiki_lookup",
            "content": self._format_result(result, cfg.result.max_chars),
        }


def create_plugin() -> ResonanceWikiPlugin:
    """Runner 通过此工厂函数实例化插件。"""

    return ResonanceWikiPlugin()

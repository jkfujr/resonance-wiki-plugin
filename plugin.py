"""雷索纳斯 WIKI 查询插件主入口。"""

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
    """雷索纳斯 WIKI 查询插件。"""

    config_model = ResonanceWikiPluginConfig

    def __init__(self) -> None:
        super().__init__()
        self._team_index: TeamIndex | None = None
        self._index_path: Path | None = None
        self._client: ResonanceWikiClient | None = None
        self._query_service: ResonanceQueryService | None = None
        self._refresh_task: asyncio.Task[bool] | None = None
        self._refresh_lock = asyncio.Lock()
        self._index_enabled = False
        self._active_client_settings: tuple[object, ...] | None = None
        self._active_service_settings: tuple[object, ...] | None = None

    async def on_load(self) -> None:
        """创建实例级运行时资源并加载本地索引。"""

        cfg = self.config
        self._index_path = Path(self.ctx.paths.data_dir) / "team_index.json"
        await self._replace_client_and_service()
        self._index_enabled = cfg.index.enabled

        if cfg.index.enabled:
            if self._index_path.exists():
                index = load_index(self._index_path)
                if index is None:
                    self.ctx.logger.warning("本地索引格式失效，将在后台重建")
                else:
                    self._set_team_index(index)
                    self.ctx.logger.info(
                        "本地索引加载成功: 队伍%d 角色%d",
                        len(index.teams),
                        len(index.characters),
                    )
                    if not self._index_fresh(index):
                        self.ctx.logger.info("本地索引已过期，将在后台刷新")
            else:
                self.ctx.logger.info("本地索引不存在，将在后台创建")

            if self._team_index is None or not self._index_fresh(self._team_index):
                self._start_index_refresh(force=False)

        self.ctx.logger.info(
            "resonance_wiki_plugin v%s 已加载 "
            "(timeout=%ds, cache_ttl=%ds, cookie=%s, index=%s, team_mode=%s)",
            cfg.plugin.version,
            cfg.network.timeout_seconds,
            cfg.cache.ttl_seconds,
            "已配置" if cfg.auth.cookie_string else "未配置",
            "enabled" if cfg.index.enabled else "disabled",
            cfg.tool.team_result_mode,
        )

    async def on_unload(self) -> None:
        """释放刷新任务、查询缓存和 HTTP 会话。"""

        await self._cancel_index_refresh()
        if self._query_service is not None:
            self._query_service.clear_cache()
        if self._client is not None:
            await self._client.close()
        self._query_service = None
        self._client = None
        self._team_index = None
        self.ctx.logger.info("resonance_wiki_plugin 已卸载")

    async def on_config_update(self, scope: str, config_data: dict[str, Any], version: str) -> None:
        """应用 Runner 已注入的最新强类型配置。"""

        del config_data
        self.ctx.logger.info("配置更新事件: scope=%s version=%s", scope, version)
        if scope != "self":
            return

        await self._cancel_index_refresh()
        previous_index_enabled = self._index_enabled
        if self._query_service is not None:
            self._query_service.clear_cache()

        client_changed = self._client_settings() != self._active_client_settings
        service_changed = self._service_settings() != self._active_service_settings
        if client_changed:
            await self._replace_client_and_service()
        elif service_changed:
            self._replace_query_service()

        self._index_enabled = self.config.index.enabled
        if not self._index_enabled:
            self._set_team_index(None)
            self.ctx.logger.info("本地索引已关闭，内存索引已清除")
            return

        if not previous_index_enabled:
            await self._start_index_refresh(force=True)
            return
        if self._team_index is None or not self._index_fresh(self._team_index):
            self._start_index_refresh(force=False)

    def _client_settings(self) -> tuple[object, ...]:
        cfg = self.config
        return (
            cfg.api.base_url,
            cfg.api.article_base_url,
            cfg.api.user_agent,
            cfg.network.timeout_seconds,
            cfg.auth.cookie_string,
            cfg.api.referer,
        )

    def _service_settings(self) -> tuple[object, ...]:
        cfg = self.config
        return (
            cfg.tool.prefer_exact_title,
            cfg.search.fallback_fulltext_search,
            cfg.tool.team_result_mode,
            cfg.cache.ttl_seconds,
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

    def _build_query_service(self, client: ResonanceWikiClient) -> ResonanceQueryService:
        cfg = self.config
        return ResonanceQueryService(
            client=client,
            prefer_exact_title=cfg.tool.prefer_exact_title,
            fallback_fulltext_search=cfg.search.fallback_fulltext_search,
            team_result_mode=cfg.tool.team_result_mode,
            cache_ttl_seconds=cfg.cache.ttl_seconds,
            team_index=self._team_index,
        )

    async def _replace_client_and_service(self) -> None:
        client = self._build_client()
        await client.start()
        previous_client = self._client
        self._client = client
        self._query_service = self._build_query_service(client)
        self._active_client_settings = self._client_settings()
        self._active_service_settings = self._service_settings()
        if previous_client is not None:
            await previous_client.close()

    def _replace_query_service(self) -> None:
        if self._client is None:
            raise RuntimeError("HTTP 客户端尚未初始化")
        self._query_service = self._build_query_service(self._client)
        self._active_service_settings = self._service_settings()

    def _set_team_index(self, index: TeamIndex | None) -> None:
        self._team_index = index
        if self._query_service is not None:
            self._query_service.set_team_index(index)

    def _index_fresh(self, index: TeamIndex) -> bool:
        return bool(index.built_at) and (
            time.time() - index.built_at < self.config.index.refresh_hours * 3600
        )

    def _start_index_refresh(self, *, force: bool) -> asyncio.Task[bool]:
        if self._refresh_task is not None and not self._refresh_task.done():
            return self._refresh_task
        self._refresh_task = asyncio.create_task(
            self._refresh_index(force=force),
            name="resonance-wiki-index-refresh",
        )
        return self._refresh_task

    async def _cancel_index_refresh(self) -> None:
        task = self._refresh_task
        self._refresh_task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    async def _ensure_index(self) -> None:
        """索引新鲜时立即返回，否则等待当前唯一刷新任务。"""

        if not self.config.index.enabled:
            return
        if self._team_index is not None and self._index_fresh(self._team_index):
            return
        await self._start_index_refresh(force=False)

    async def _refresh_index(self, *, force: bool) -> bool:
        """刷新索引；失败时保留旧内存索引和旧磁盘文件。"""

        async with self._refresh_lock:
            if not self.config.index.enabled:
                return False
            if not force and self._team_index is not None and self._index_fresh(self._team_index):
                return True
            if self._client is None or self._index_path is None:
                self.ctx.logger.warning("本地索引刷新失败: 运行时资源尚未初始化")
                return False

            try:
                index = await build_team_index(self._client)
                save_index(index, self._index_path)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 后台任务边界必须保留旧索引并继续运行
                self.ctx.logger.warning("本地索引刷新失败，继续使用旧索引: %s", exc)
                return False

            self._set_team_index(index)
            self.ctx.logger.info(
                "本地索引刷新成功: 队伍%d 角色%d",
                len(index.teams),
                len(index.characters),
            )
            return True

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
                lines.extend(("", "相关语境:"))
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
        return result.message or "雷索纳斯 WIKI 查询暂时不可用。"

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

    @Tool(
        "resonance_wiki_lookup",
        description="查询雷索纳斯BWIKI（wiki.biligame.com/resonance）的游戏攻略内容",
        brief_description="查询雷索纳斯BWIKI百科：角色、配队、装备等游戏攻略",
        detailed_description=(
            "按用户提问自动检索雷索纳斯BWIKI并返回攻略内容。适用于："
            "角色怎么配队/组队、角色介绍、装备与词条推荐等游戏攻略问题。"
            "配队索引命中多个队伍时按插件配置返回候选，不会擅自选择正文。"
            "参数说明：\n"
            "- query：string，必填。查询关键词、角色名或自然语言问句"
            "（如\"多萝西怎么配队\"\"生驹配队\"\"配队攻略\"）。\n"
            "- mode：string，可选。summary=尝试返回主词条详细内容（默认）；"
            "candidates=只返回候选列表供用户选择。\n"
            "- max_candidates：integer，可选。候选数量上限，留空使用配置默认值。\n"
            "命中可信主词条时返回正文摘要；无法确定时返回候选列表。"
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
        try:
            resolved_max_candidates = (
                int(max_candidates) if max_candidates is not None else cfg.result.max_candidates
            )
        except (TypeError, ValueError):
            resolved_max_candidates = cfg.result.max_candidates
        if resolved_max_candidates <= 0:
            resolved_max_candidates = cfg.result.max_candidates

        await self._ensure_index()
        service = self._query_service
        if service is None:
            return {
                "name": "resonance_wiki_lookup",
                "content": "雷索纳斯 WIKI 查询服务尚未初始化。",
            }
        try:
            result = await service.lookup(
                normalized_query,
                mode=normalized_mode,
                max_candidates=resolved_max_candidates,
            )
        except Exception as exc:  # noqa: BLE001 Tool 边界转换为稳定返回结构
            self.ctx.logger.error("resonance_wiki_lookup 执行异常: %s", exc, exc_info=True)
            return {
                "name": "resonance_wiki_lookup",
                "content": f"雷索纳斯 WIKI 查询失败: {exc}",
            }

        return {
            "name": "resonance_wiki_lookup",
            "content": self._format_result(result, cfg.result.max_chars),
        }


def create_plugin() -> ResonanceWikiPlugin:
    """Runner 通过此工厂函数实例化插件。"""

    return ResonanceWikiPlugin()

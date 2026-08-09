# 雷索纳斯WIKI查询插件 — 设计方案

> 版本：1.0.0 · 面向 MaiBot（麦麦）maibot-plugin-sdk 2.x

## 1. 需求与边界

### 1.1 需求

群内玩家提问（如"多萝西怎么配队""XX角色攻略"），麦麦的 LLM 通过插件提供的
Tool 自动去雷索纳斯BWIKI（https://wiki.biligame.com/resonance/）检索并返回
攻略内容，再由 LLM 整理成回答。

### 1.2 边界（明确做什么 / 不做什么）

**做：**
- 提供 1 个 LLM Tool：`resonance_wiki_lookup`
- 基于 MediaWiki Action API 的搜索（opensearch）与页面内容获取（parse）
- 问句归一化（去掉"怎么配队/是什么/谁"等口语后缀）
- 主词条判定 + 候选列表回退
- TTL 内存缓存，避免刷爆 BWIKI API
- HTML → 纯文本清洗（去掉 BWIKI 页头页脚噪音，保留表格信息）

**不做（第一期）：**
- 不做语义搜索/向量库（BWIKI 搜索接口足够，二期可加索引缓存）
- 不做图片/缩略图返回（QQ 场景以文本攻略为主）
- 不做 SMW ask 查询（实测该 wiki 未开放 action=ask）
- 不做列表类 API（categorymembers 实测触发 BWIKI 风控，返回验证码页）
- 不做自动配队计算，只检索既有攻略页
- 不做定时抓取/全量索引（二期考虑）

## 2. 目标站点实测结论（2026-08 验证）

| 能力 | 端点 | 状态 | 说明 |
|------|------|------|------|
| 站点搜索 | `action=opensearch` | ✅ 可用 | 搜"多萝西"返回全部相关配队页 |
| 全文搜索 | `generator=search` | ✅ 可用 | 可命中标题中间词（如"达斯汀"） |
| 内容获取 | `action=parse` | ✅ 可用 | 渲染后 HTML，模板/语义查询已执行，攻略内容完整 |
| 原始文本 | `prop=revisions&rvprop=content` | ✅ 可用 | wikitext，含模板噪音，作 parse 失败回退 |
| 摘要 | `prop=extracts` | ❌ 不可用 | 未安装 TextExtracts 扩展；REST /rest.php 亦未开放 |
| 语义查询 | `action=ask` | ❌ 不可用 | SMW ask API 未开放；但聚合页渲染结果含等效结构化数据 |
| 列表 | `list=categorymembers` | ✅ 可用 | **带完整浏览器 UA + Referer 即正常**；裸 UA 高频会风控 |
| 写操作 | writeapi | ❌ 不可用 | 只读，无影响 |

**风控实测结论（2026-08）：**
- categorymembers 裸 UA 连续 10 次请求，第 5 次起触发验证码页（6/10 失败）
- 同一端点带 B 站 Cookie（SESSDATA 等），连续 10 次 0 失败
- 结论：Cookie 显著降低风控；client 统一带 Referer + 完整浏览器 UA

**页面规律：** 配队攻略页命名 `<角色名>-<队伍名>`（如"多萝西-基础配队"、
"多萝西-狙爆队"），分类 `[配队攻略]`、`[乘员]`（253 角色）。

## 3. 架构

```
┌─────────────┐   LLM Tool 调用   ┌──────────────────────────┐
│  MaiBot LLM │ ────────────────▶ │  plugin.py  @Tool        │
└─────────────┘                   │  resonance_wiki_lookup   │
                                  └───────────┬──────────────┘
                                              │
                                  ┌───────────▼──────────────┐
                                  │  services/query_service  │
                                  │  问句归一化/主词条判定/缓存│
                                  └───────────┬──────────────┘
                                              │
                                  ┌───────────▼──────────────┐
                                  │  client.py (aiohttp)     │
                                  │  opensearch + parse +    │
                                  │  HTML→文本清洗            │
                                  └──────────────────────────┘
                                              │ HTTPS
                                  ┌───────────▼──────────────┐
                                  │  wiki.biligame.com/      │
                                  │  resonance/api.php       │
                                  └──────────────────────────┘
```

## 4. 查询流程

```
query("多萝西怎么配队")
  │
  ├─ 1. normalize：去掉"怎么配队"等口语后缀 → "多萝西"
  ├─ 2. opensearch("多萝西", limit=max_candidates)
  │       → candidates: [多萝西, 多萝西-基础配队, 多萝西-狙爆队, ...]
  ├─ 3. 主词条判定：
  │       a. 精确标题命中（title == normalized query）
  │       b. 仅 1 个候选且以 query 开头
  │       c. 都不满足 → 返回 candidates 模式（ambiguous）
  ├─ 4. 内容获取：action=parse&page=<title>&prop=text
  │       → HTML → 清洗 → 纯文本（截断到 max_chars）
  │       （parse 失败回退 rvprop=content 拿 wikitext）
  ├─ 5. 组装输出：标题 + 链接 + 正文摘要（+ 相关语境候选 2~4 条）
  └─ 6. 缓存 (query, mode, max_candidates) → result，TTL 后失效
```

## 5. HTML 清洗规则

parse 输出含 BWIKI 页头页脚噪音，清洗顺序：

1. 删除 `<script>` / `<style>` 及其内容
2. 删除页头工具条 `<div id="bread-edit">`（短/编/刷/历 + 面包屑）
3. 删除公告/横幅（`MediaWiki:Timer`、`MediaWiki:TeamCodeCopy`、`bili-notice` 等）
4. `<table>` → 每行一个文本行，单元格用 ` | ` 连接（保留评分表信息）
5. 删除残留标签，`&amp;` 等实体反转义
6. 合并空白，删除空行
7. 截断到 `result.max_chars`（默认 3500），避免刷屏/超 token

## 6. Tool 接口

```
名称：resonance_wiki_lookup
brief_description：查询雷索纳斯BWIKI百科（角色、配队、装备等游戏攻略）
detailed_description：按用户提问自动检索 wiki 并返回攻略内容。
  参数说明：
  - query：string，必填。查询关键词、角色名或自然语言问句（如"多萝西怎么配队"）
  - mode：string，可选。summary=返回主词条详细内容（默认）；candidates=只返回候选列表
  - max_candidates：integer，可选。候选数量上限，默认用配置值 5

返回：{"name", "content"}，content 为格式化文本
  形态1（命中主词条）：
    词条:<标题>
    链接:<url>
    正文:<清洗后内容…>

    相关语境:
    1. <候选标题>
    简介:<…>
    链接:<…>
  形态2（无主词条）：
    未找到足够可信的词条，以下可能相关：
    1. <候选标题>
    简介:<…>
    链接:<…>
  形态3（失败）：查询失败: <原因>
```

## 7. 配置（config.toml，Runner 自动生成）

```toml
[plugin]        # 名称/版本/启用开关
[network]       # timeout_seconds=10
[api]           # base_url / article_base_url / user_agent
[search]        # fallback_opensearch=true
[cache]         # ttl_seconds=600
[result]        # max_candidates=5, max_chars=3500
[tool]          # prefer_exact_title=true
```

## 8. 风险与缓解

| 风险 | 缓解 |
|------|------|
| BWIKI 风控（列表端点/高频） | 只用 opensearch+parse；浏览器 UA；TTL 缓存；timeout 控制 |
| parse 输出过大 | max_chars 截断 + 表格转文本压缩 |
| 模板渲染异常 | 回退 rvprop=content 拿 wikitext |
| 站点改版/接口变更 | 所有端点集中在 client.py，改一处 |
| LLM 误用工具 | description 写明适用场景与参数约束 |

## 9. 二期候选（v1.1 已落地，后续可深化）

- ✅ 配队攻略全量索引缓存（parse 聚合页 → 队伍卡片 → 本地 JSON，角色→配队反查）
- ✅ 角色图鉴索引（categorymembers 分类:乘员 → 253 角色，同音字归一）
- 🔜 技能/装备结构化解析（角色页 data 属性提取）
- 🔜 多 wiki 支持（base_url 可配置，天然支持）
- 🔜 自动配队码解析（页面内 base64 配队码还原成阵容）

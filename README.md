# 雷索纳斯WIKI查询插件 (resonance-wiki-plugin)

为 [MaiBot / 麦麦](https://github.com/Mai-with-u/MaiBot) 提供
[雷索纳斯BWIKI](https://wiki.biligame.com/resonance/) 查询能力。

群友提问（如"多萝西怎么配队"）时，麦麦的 LLM 通过本插件提供的
`resonance_wiki_lookup` Tool 自动检索 wiki，拉取配队/角色/装备攻略内容，
再由 LLM 整理成攻略回答。

## 功能特性

- 基于雷索纳斯BWIKI MediaWiki Action API 查询（opensearch + 全文搜索回退）
- **本地配队索引**：从"配队攻略"聚合页提取全部队伍卡片（队名/分区/乘员），
  角色 → 可配队队伍反向查询；支持同音/异体字归一（"达斯汀"→"达斯廷"）
- 问句归一化与配队意图识别：`多萝西怎么配队` → 命中全部相关配队页
- 主词条判定：命中时返回**正文摘要** + 相关队伍列表（含分区/乘员）
- B 站 Cookie 支持：配置后显著降低 BWIKI 风控（实测高频 10 连请求 0 失败 vs 裸 UA 6/10 被风控）
- HTML → 纯文本清洗：去除页头页脚噪音，保留评分表等结构化信息
- TTL 缓存 + 本地索引持久化（data/team_index.json）
- WebUI 首页状态卡片 + 完整设置菜单（config_model 自动生成表单）

## 目录结构

```text
resonance_wiki_plugin/
├─ __init__.py
├─ _manifest.json
├─ plugin.py
├─ config.py
├─ models.py
├─ client.py
├─ services/
│  ├─ __init__.py
│  └─ query_service.py
├─ docs/
│  └─ DESIGN.md          # 需求边界与设计方案
├─ README.md
├─ LICENSE
└─ requirements.txt
```

## 安装方式

将本仓库克隆到 MaiBot 的 `plugins/` 目录下：

```bash
cd /path/to/MaiBot/plugins
git clone https://github.com/jkfujr/resonance-wiki-plugin.git
```

建议目录名保持为 `resonance-wiki-plugin`。

依赖 `aiohttp` 已在 `_manifest.json` 声明，MaiBot Host 会自动安装；
手动安装可执行 `pip install aiohttp`。

## 配置说明

插件配置会在 MaiBot 重启时根据 `config_model` 自动生成 `config.toml`，
并在 WebUI 插件设置页（设置菜单）显示为分组表单，可直接编辑。

```toml
[plugin]
enabled = true
config_version = "1.1.0"

[network]
timeout_seconds = 10

[api]
base_url = "https://wiki.biligame.com/resonance/api.php"
article_base_url = "https://wiki.biligame.com/resonance/"
user_agent = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
referer = "https://wiki.biligame.com/resonance/"

[auth]
cookie_string = ""   # B站 Cookie（SESSDATA=...; bili_jct=...; DedeUserID=...），强烈建议配置以降低风控

[search]
fallback_opensearch = true

[cache]
ttl_seconds = 600

[index]
enabled = true       # 本地配队索引
refresh_hours = 24   # 刷新间隔

[result]
max_candidates = 5
max_chars = 3500

[tool]
prefer_exact_title = true
```

> Cookie 获取：浏览器登录 bilibili.com 后，F12 → Application → Cookies，
> 复制 SESSDATA、bili_jct、DedeUserID 等完整 Cookie 串填入。留空则匿名访问
> （功能可用，但高频请求可能触发 BWIKI 验证码风控）。

## Tool 说明

### `resonance_wiki_lookup`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `query` | string | 是 | 查询关键词、角色名或自然语言问句（如"多萝西怎么配队"） |
| `mode` | string | 否 | `summary`(默认，主词条详细内容) 或 `candidates`(候选列表) |
| `max_candidates` | integer | 否 | 候选数量上限，默认 5 |

### 输出示例

```text
词条:多萝西-基础配队
链接:https://wiki.biligame.com/resonance/多萝西-基础配队
正文:
多萝西-基础配队（2025.01.21）
角色 阵容评分
总体推荐 ★★★★☆
队伍造价 ★☆☆☆☆
...
（评分表、角色、觉醒、装备词条、运作原理）

相关语境:
1. 多萝西-狙爆队
简介:……
链接:https://wiki.biligame.com/resonance/多萝西-狙爆队
```

## 边界说明

- 只读查询既有攻略页，不做自动配队计算
- 不做语义搜索/向量库、不抓图片（一期）
- 不调用 BWIKI 列表类 API（实测触发风控验证码页）

详细方案见 [docs/DESIGN.md](docs/DESIGN.md)。

## License

[MIT](./LICENSE)

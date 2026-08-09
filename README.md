# 雷索纳斯WIKI查询插件 (resonance-wiki-plugin)

为 [MaiBot / 麦麦](https://github.com/Mai-with-u/MaiBot) 提供
[雷索纳斯BWIKI](https://wiki.biligame.com/resonance/) 查询能力。

群友提问（如"多萝西怎么配队"）时，麦麦的 LLM 通过本插件提供的
`resonance_wiki_lookup` Tool 自动检索 wiki，拉取配队/角色/装备攻略内容，
再由 LLM 整理成攻略回答。

## 功能特性

- 基于雷索纳斯BWIKI MediaWiki Action API 查询（opensearch + parse）
- 问句归一化：`多萝西怎么配队` → `多萝西`
- 主词条判定：命中角色/配队页时返回**正文摘要**，附带相关语境候选
- 无法确定主词条时返回候选列表，供 LLM 追问
- HTML → 纯文本清洗：去除 BWIKI 页头页脚噪音，保留评分表等结构化信息
- TTL 内存缓存，降低 BWIKI API 压力
- 全程只读，不触发 BWIKI 风控列表端点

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

插件配置会在 MaiBot 重启时根据 `config_schema` 自动生成 `config.toml`
（位于插件目录下），按需编辑即可。

```toml
[plugin]
enabled = true
config_version = "1.0.0"

[network]
timeout_seconds = 10

[api]
base_url = "https://wiki.biligame.com/resonance/api.php"
article_base_url = "https://wiki.biligame.com/resonance/"
user_agent = "MaiBot-ResonanceWikiPlugin/1.0.0 (+https://github.com/jkfujr/resonance-wiki-plugin)"

[search]
fallback_opensearch = true

[cache]
ttl_seconds = 600

[result]
max_candidates = 5
max_chars = 3500

[tool]
prefer_exact_title = true
```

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

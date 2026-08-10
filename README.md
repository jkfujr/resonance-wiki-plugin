# 雷索纳斯 WIKI 查询插件

为 [MaiBot](https://github.com/Mai-with-u/MaiBot) 提供
[雷索纳斯 BWIKI](https://wiki.biligame.com/resonance/) 查询能力。LLM 通过
`resonance_wiki_lookup` Tool 检索角色、配队、装备等攻略，再整理为群聊回答。

当前版本为 `1.2.0`，运行目标固定为 MaiBot `1.1.4` 和
`maibot-plugin-sdk 2.7.1`。

## 功能

- 使用 MediaWiki `opensearch` 搜索标题，并可配置回退全文搜索。
- 从“配队攻略”聚合页一次性解析队伍卡片，建立角色到队伍的本地反向索引。
- 配队多结果默认返回候选，不按名称或页面顺序擅自选择正文。
- `summary` 配队模式只在存在唯一最高匹配时读取正文；并列结果仍返回候选。
- HTTP 客户端和查询服务在插件实例生命周期内复用，TTL 缓存可跨消息命中。
- HTTP 连接失败、超时和 `429/502/503/504` 最多重试两次。
- 页面内容优先读取渲染 HTML，失败时回退 wikitext；表格会保留为文本结构。
- 索引刷新失败保留已有内存索引和磁盘索引，不写入空结果或半成品。
- B 站 Cookie 可通过 WebUI 密码输入框配置，降低 BWIKI 风控影响。
- 提供 WebUI 首页状态卡片和强类型配置表单。

## 安装

将仓库克隆到 MaiBot 的 `plugins/` 目录：

```bash
cd /path/to/MaiBot/plugins
git clone https://github.com/jkfujr/resonance-wiki-plugin.git
```

插件依赖 `aiohttp>=3.8.0`，已在 `_manifest.json` 中声明。

## 配置

Runner 会根据 `config_model` 生成并补齐 `config.toml`，也可在 WebUI 中编辑。

```toml
[plugin]
enabled = true
version = "1.2.0"
config_version = "1.2.0"

[network]
timeout_seconds = 10

[api]
base_url = "https://wiki.biligame.com/resonance/api.php"
article_base_url = "https://wiki.biligame.com/resonance/"
user_agent = "Mozilla/5.0 ..."
referer = "https://wiki.biligame.com/resonance/"

[auth]
cookie_string = ""

[search]
fallback_fulltext_search = true

[cache]
ttl_seconds = 600

[index]
enabled = true
refresh_hours = 24

[result]
max_candidates = 5
max_chars = 3500

[tool]
prefer_exact_title = true
team_result_mode = "candidates"
```

`team_result_mode` 仅允许以下值：

- `candidates`：返回所有匹配队伍的名称、分区、成员和链接，不抓取任意正文。
- `summary`：仅在最高分严格高于第二名，或只有一个命中队伍时读取正文；并列时返回候选。

从 `1.1.x` 升级时，旧字段 `search.fallback_opensearch` 不提供别名。请确认
Runner 生成的新字段 `search.fallback_fulltext_search`，并将配置版本更新为 `1.2.0`。

## Tool 接口

### `resonance_wiki_lookup`

| 参数 | 类型 | 必填 | 说明 |
|------|------|------|------|
| `query` | string | 是 | 查询关键词、角色名或自然语言问句 |
| `mode` | string | 否 | `summary` 或 `candidates`，默认 `summary` |
| `max_candidates` | integer | 否 | 候选数量上限，默认使用配置值 |

返回对象结构保持为：

```text
{"name": "resonance_wiki_lookup", "content": "格式化结果文本"}
```

Tool 的 `mode` 控制本次调用是否请求正文；`team_result_mode` 进一步约束本地配队
索引在多结果场景下能否选择正文。默认配置下，即使 Tool 使用 `summary`，多个配队
命中也只会返回候选。

## 运行时与索引

插件加载时创建一个长期复用的 `aiohttp.ClientSession` 和一个查询服务；卸载时取消
索引刷新任务、等待任务结束、清空缓存并关闭 Session。配置更新由 Runner 先注入，
插件回调只读取最新的 `self.config` 并重建受影响的运行时资源。

本地索引存放在插件专属 `data_dir/team_index.json`，格式版本为 `2`。旧格式、损坏
JSON 或字段类型不合法时会直接丢弃并重建。新索引先写临时文件，再原子替换正式文件。
刷新失败不会覆盖已有索引，远端搜索仍可继续工作。

查询缓存属于插件实例，不是单次 Tool 调用缓存。缓存键包含归一化查询词、调用模式、
候选数量和配队结果模式；`error` 不进入缓存，缓存条目有固定上限并在读写时清理过期项。

## 测试

测试全部使用 Fake Client，不访问真实 BWIKI：

```bash
python -m unittest discover -s tests -t . -v
python -m compileall -q .
```

## 边界

- 只读查询既有攻略，不执行写操作。
- 不做自动配队计算、语义搜索、向量库或图片抓取。
- 不使用角色分类列表接口；角色集合只从配队卡片成员中派生。
- 不包含旧 SDK 分支或旧配置字段兼容逻辑。

详细设计见 [docs/DESIGN.md](docs/DESIGN.md)。

## License

[MIT](./LICENSE)

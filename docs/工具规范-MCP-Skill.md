# EchoCoach 工具规范（MCP / Skill 视角）

> 版本：V1.1（2026-12-27 同步规则路由、grounding 与 MCP server 落地）　｜　对应代码：`backend/tools.py`、`backend/router.py`、`backend/grounding.py`、`backend/agent.py`、`backend/retrieval.py`、`backend/mcp_server.py`
> 目的：把 EchoCoach 现有 6 个业务工具整理成可审计的规范：**工具名、用途、入参、出参、触发条件、失败降级与收口**，并给出向 MCP / Skill 迁移时的映射方式。

---

## 一、统一约定

### 1.1 调用链

```text
模型决定 tool_call
      │
      ▼
call_tool(name, args, user_id)
  1. 查 TOOLS 注册表：未知工具直接返回失败
  2. _coerce_args：数字字符串转 int/float，非法值丢弃，None 参数清理
  3. 需要用户身份的工具由程序补 user_id（不写进 schema，不让模型猜）
  4. handler 内部 try/except，异常不向 /chat 外抛
  5. 返回 (ok, result, content)：
       ok      → 工具卡片/轨迹用
       result  → 原始结果
       content → 序列化后的字符串，塞回 tool 消息给模型
      │
      ▼
Agent 工具循环（MAX_TURNS = 6）
  模型不再请求工具 → 正常结束
  6 轮后仍请求工具 → _finalization：tools=None 再调一次，只许模型说话
  最终回复为空 → 后端兜底英文追问
```

### 1.2 通用规则

| 规则 | 现状 |
| --- | --- |
| 工具名一致性 | `TOOL_SCHEMAS[].function.name`、`TOOLS` 的 key、Python 函数名三者完全一致 |
| `user_id` 隔离 | `pick_practice_item` / `query_my_history` / `recall_conversations` 由 `call_tool` 注入，schema 中不暴露 |
| 参数容错 | `confidence` 转 float；`days`/`k`/`item_id` 转 int；非法或空值直接丢弃，走默认值 |
| 异常兜底 | 每个 handler 自己捕获异常；`call_tool` 再兜一层未知工具/入参异常 |
| 业务空结果 | 不抛异常，返回 `[]`、`{"error": ...}` 或 `{"found": false, "message": ...}` |
| 失败不编造 | 工具查不到/失败时，模型必须明确说没找到或暂时不可用；不得编词义、分数、练习次数、语料出处 |
| 有副作用的工具 | 只有 `pronounce_score`（带 `item_id` 时写入练习记录）会写库；其余 5 个为只读查询 |

### 1.3 失败返回格式

- **未知工具**：`(False, {"error": "工具调用失败：未知工具 <name>"}, "工具调用失败：未知工具 <name>")`
- **未捕获异常**：`(False, {"error": "工具调用失败：<exc>"}, "工具调用失败：<exc>")`
- **工具内部约定失败**：字符串以 `工具调用失败` 开头，`call_tool` 判 `ok=False`
- **业务未命中**：
  - `query_word` → `[]`（`ok=True`）
  - `find_expressions` / `recall_conversations` → JSON 字符串 `{"found": false, "message": "..."}`（`ok=True`）
  - `pick_practice_item` → `{"error": "..."}`（`ok=False`）

---

## 二、6 个业务工具总表

| 工具名 | 用途 | 入参 | 出参 | 什么情况触发 | 失败怎么降级 / 收口 |
| --- | --- | --- | --- | --- | --- |
| **`pronounce_score`** | 词级比对目标句与实际读音，算 0–100 发音分：`round(100 × (0.7 × 词相似度 + 0.3 × confidence))`，并指出漏读/读错的词。带 `item_id` 时写入 `practice_log`。 | **必填**：`target` string（应念目标句）、`heard` string（ASR 实际听到的句子）<br>**可选**：`confidence` number（0–1，默认 1.0）、`item_id` int（正在练的词库词条；对话练习可不传） | 成功：`{"score": 0-100, "missed": ["..."], "heard": "..."}`<br>失败：字符串 `"工具调用失败：目标句子为空"` 或 `"工具调用失败：<异常>"` | 学生要求评发音、跟读句子、问“我读得准不准”；或前端提交了语音识别文本后。 | `target` 为空 → 返回失败字符串，模型告知无法评分并请重说；`confidence` 非数字 → 回退 1.0 并截断到 0–1；异常 → `工具调用失败：{exc}`；`record_practice` 写库失败只打日志，不影响返回分数；模型不得编造分数。 |
| **`query_word`** | 在自有词库 `items` 中按 `text` / `meaning` 模糊查询，前缀匹配优先，按难度升序，最多 10 条。只返回真实存在的词条。 | **必填**：`word` string（要查的单词/短语；话题查询也传关键词） | 成功：`list[dict]`，字段：`item_id`、`text`、`kind`、`meaning`、`phonetic`、`topic`、`difficulty`、`example`<br>无结果/异常：`[]` | 学生问某个单词或短语什么意思、怎么念、词库有没有；或想看某话题下有哪些词。 | 空关键词/无匹配/DB 异常都返回 `[]`；模型应回答“词库中没有找到这个词”，不编释义。当前 DB 异常与正常无结果返回值相同（可观测性缺口，见第五节）。 |
| **`pick_practice_item`** | 从词库挑一个有例句的词：优先没练过的，其次练习次数少、上次分数低、难度低；可按话题过滤。 | **可选**：`topic` string（`cafe` / `restaurant` / `shopping` / `travel` / `smalltalk`；不传不限话题）<br>**程序注入**：`user_id` | 成功：`{"item_id", "text", "kind", "meaning", "phonetic", "example", "topic", "difficulty", "times", "last_score", "stage", "next_review"}`<br>失败：`{"error": "词库里没有话题为 X 的词"}` 或 `{"error": "挑词失败：<异常>"}` | 学生说想练一个新词、要你出题、今日复习词练完了要加练；或系统需要给当前学生分配练习词。 | 指定话题无词/词库为空/查询异常 → 返回 `error` 字段，`ok=False`；模型告知暂时没有可练的词或建议换话题；不得自己编 `item_id`。 |
| **`query_my_history`** | 查当前学生最近 `days` 天的练习次数、练过的词、每词练习次数/最高分/最近练习日期（`practice_log JOIN items`）。 | **可选**：`days` int（默认 7，范围 1–365）<br>**程序注入**：`user_id` | 成功：`{"days": int, "count": int, "items": [{"item_id", "text", "times", "best_score", "last_date"}]}`<br>失败：`{"error": "缺少 user_id"}` 或 `{"error": "查练习记录失败：<异常>"}` | 学生问“我这周练了几次”“我练过哪些词”“我哪个词最差”“查一下我的练习记录”。 | `days` 非数字 → 回退 7 并截断到 1–365；无记录 → `count=0, items=[]`；缺 `user_id` 或 DB 异常 → 返回 `error`，`ok=False`；模型如实说查不到，不编次数或分数。 |
| **`find_expressions`** | 在 Chroma 语料库按语义检索地道表达，返回原文、中文释义、话题、场景、使用讲究、出处和相似度；阈值 `SIM_THRESHOLD = 0.60`，取 Top 6。 | **必填**：`query` string（中英文描述想表达的意思或场景）<br>**可选**：`topic` string（`cafe` / `restaurant` / `shopping` / `travel` / `smalltalk`） | 成功：JSON 字符串 `{"found": true, "hits": [{"text", "meaning", "topic", "scene", "note", "source", "similarity"}]}`<br>未命中：`{"found": false, "message": "没有找到相关的表达。"}`<br>异常：`{"found": false, "message": "检索失败：<异常>"}` | 学生问某个场景怎么说（点咖啡、餐厅点单、购物试穿、问路、寒暄）、想学更地道的说法；系统提示要求“教场景表达前必须先调用”，回答时优先用原文并说明出处。 | 无命中或最高相似度 < 0.60 → `found=false`；检索异常 → `found=false` + `检索失败`；模型不得自编地道表达或出处；可给保守通用说法并注明是自己补充的。当前 `found=false` 时 `call_tool` 仍返回 `ok=True`（业务未命中与系统异常未区分）。 |
| **`recall_conversations`** | 按语义查当前学生自己的历史对话（`conversations` 集合），强制 `where={"user_id": user_id}` 做用户隔离；阈值 0.60，默认返回 3 条。 | **必填**：`query` string（要回忆的内容/主题）<br>**可选**：`k` int（默认 3，范围 1–10）<br>**程序注入**：`user_id` | 成功：JSON 字符串 `{"found": true, "hits": [{"text", "date", "similarity"}]}`<br>未命中：`{"found": false, "message": "没有找到你以前聊过的相关内容。"}`<br>异常：`{"found": false, "message": "检索失败：<异常>"}` | 学生问“我之前是不是聊过……”“我上次说过什么”“帮我回忆一下之前的内容”。 | 缺 `user_id` → `found=false`（缺少用户信息）；无历史/相似度不足 → `found=false`；异常 → `found=false` + `检索失败`；模型如实告知没找到，不编造历史对话，也不能查其他用户的数据。 |

---

## 三、触发与收口规则

### 3.1 强制调用场景

系统提示中明确要求：学生说“查词库 / 查语料库 / 查我的记录 / 给我打分 / 挑个词”时，必须真的调用对应工具再回答，不能凭模型知识直接答或只口头说“我去查一下”。

| 学生意图 | 应调工具 |
| --- | --- |
| 查单词/短语释义、发音、词库有没有 | `query_word` |
| 要新词、要出题、加练 | `pick_practice_item` |
| 问练习次数、练过哪些词、最差词 | `query_my_history` |
| 问某场景怎么表达、想学地道说法 | `find_expressions` |
| 问以前聊过什么、上次说过什么 | `recall_conversations` |
| 跟读后要评分、问读得准不准 | `pronounce_score` |

### 3.2 工具失败时的统一收口

1. **工具层**：所有 handler 内部 try/except，不把异常抛到 `/chat` 或 `/chat/stream`。
2. **结果层**：失败用 `工具调用失败：...`、`{"error": ...}` 或 `{"found": false, "message": ...}` 表达；`call_tool` 统一转成字符串交给模型。
3. **模型层**：看到失败/空结果时，固定话术方向是“没查到/暂时不可用 + 下一步动作”（如请学生重说一遍、换一个话题、稍后再试），禁止补全不存在的词、分数、历史或出处。
4. **轮次上限**：Agent 最多 6 轮工具循环；第 7 次不再允许调工具，`_finalization` 用 `tools=None` 再调一次只让模型说话；如果最终回复仍为空，返回兜底英文追问，保证不会没有输出。

### 3.3 副作用与幂等注意

- `pronounce_score` 带 `item_id` 时会调用 `record_practice` 写入 `practice_log`，**会累加练习次数**；
- 如果模型重复调用同一工具、或同一轮重试，可能重复记一次练习；生产化时建议加 `request_id` / 按轮次去重，或把“评分”和“记练习”拆成两个工具。

---

## 四、按 MCP / Skill 规范怎么表达

### 4.1 MCP 映射（已落地 `backend/mcp_server.py`）

已用纯标准库实现最小 JSON-RPC 2.0 over stdio MCP Server：

```powershell
# 在项目根目录执行；容器内已带 chromadb / 词库 / Ollama 地址
docker exec -i echocoach python -u -m backend.mcp_server
# 指定用户（user_id 由服务端注入，不让模型猜）
docker exec -i -e ECHOCOACH_USER_ID=demo echocoach python -u -m backend.mcp_server
```

已实现方法：`initialize`、`notifications/initialized`、`ping`、`tools/list`、`tools/call`（另对 `resources/list`、`prompts/list` 返回空列表）。实测结果：`tools/list` 返回 6 个工具；`query_word(latte)`、`query_my_history`、`pronounce_score`、`find_expressions` 均返回 `isError=false`；未知工具返回 `isError=true`；stdout 只输出 JSON-RPC，依赖库日志被重定向到 stderr。

映射规则：

- `tools/list`：每个工具导出 `name` + `description` + `inputSchema`（直接对应 `TOOL_SCHEMAS`）；**`user_id` 不放进 `inputSchema`**，由 MCP Server 从环境变量 `ECHOCOACH_USER_ID` 注入（默认 `mcp-user`），避免模型伪造用户身份。
- `tools/call`：
  - 正常返回：`content: [{"type": "text", "text": "<JSON>"}]`，`isError: false`
  - 参数缺失/未知工具/系统异常：`isError: true`，文本写明“工具调用失败：...”
  - 业务未命中（如查不到词、`found=false`）：`isError: false`，保留 `found=false` 让模型解释，不算系统故障
- `annotations` 建议：
  - `query_word` / `pick_practice_item` / `query_my_history` / `find_expressions` / `recall_conversations`：`readOnlyHint: true`
  - `pronounce_score`：`readOnlyHint: false`（带 `item_id` 会写 `practice_log`），且当前不是幂等操作

### 4.2 Skill 映射

如果写成 Skill（`SKILL.md`），把“什么时候用/不用、前置条件、成功判断、失败话术、禁止事项”写清楚：

- **触发**：学生问释义/场景表达/练习记录/历史对话/发音评价时使用。
- **前置**：`find_expressions` 前确保 Chroma 索引已构建（空集合会自动 `build_index()`）；`recall_conversations` 必须拿到服务端注入的 `user_id`。
- **成功判断**：`found=true` / 非空 `items` / 返回带 `score` 的对象。
- **失败话术**：没查到就说没查到，不能编；句子没听清请学生重说。
- **禁止**：模型不得改 `user_id`，不得把 `found=false` 说成“语料库里有这句话”，不得伪造 `source`。

---

## 五、现状差距与改进清单

| 问题 | 现状 | 建议 |
| --- | --- | --- |
| 小模型不主动调工具 | **已缓解**：规则路由兜底 + 提示升级后，30 条评测应调工具命中 18/18（100%，原 7/18） | 继续观察新问法；规则路由只处理高置信度意图，不抢模型泛化 |
| `query_word` 异常被吞 | DB 异常和“无结果”都返回 `[]`，`ok=True` | 加日志；返回 `{"error": ...}` 或 `ok=False`，区分系统故障和业务未命中 |
| `find_expressions` 业务未命中/异常都 `ok=True` | `found=false` 本身是正常业务结果，但 `检索失败` 异常也走同一返回 | 在 `call_tool` 中按 `message` 是否以 `检索失败` 开头判定 `ok=False`，便于监控 |
| `pronounce_score` 重复调用会重复记练习 | 每调一次带 `item_id` 就 `record_practice` 一次 | 加 `request_id` 去重，或拆成 `score_pronunciation` + `record_practice` 两个工具 |
| 参数 schema 未限制范围 | `confidence`/`days`/`k` 由 handler 内部截断 | 在 schema 里补 `minimum` / `maximum`，前端与模型都能看到边界 |
| 缺标准错误码 | 失败只靠字符串和 `error` 字段 | 统一结构：`{"ok": false, "code": "NOT_FOUND|UPSTREAM_ERROR|INVALID_ARGS", "message": "..."}` |

---

## 六、简历 / 面试一句话

> 梳理 EchoCoach 6 个业务工具规范并落地 MCP stdio Server（`tools/list` / `tools/call`，`user_id` 由服务端注入不进 schema）：用规则路由兜底 + 工具结果落地校验 + 内部字段泄漏拦截，把 30 条评测的应调工具命中率从 38.9% 提升到 100%，人工复核可用率从 76.7% 提升到 86.7%，平均响应从 1.58 s 降到 0.89 s。
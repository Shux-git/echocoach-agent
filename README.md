# EchoCoach · 英语口语教练 Agent

一套可本地运行、可部署的英语口语教练系统：FastAPI 后端 + 原生前端。教练有人设、会纠错、能语音对练、能给发音打分、会查词库、会检索受控教学语料、记得学习者练过什么，并按固定训练路线带完一课。

对话走本地 Ollama（OpenAI 兼容接口），检索走 `bge-m3` 向量 + Chroma 持久化，业务数据落在 SQLite。6 个业务工具同时通过 MCP Server（stdio）对外暴露。

## 核心指标（30 条文本评测，人工逐条复核）

| 指标 | 首轮基线 | 终版 |
| --- | --- | --- |
| 应调工具命中率 | 7/18（38.9%） | **18/18（100%）** |
| 人工复核可用率 | 23/30（76.7%） | **26/30（86.7%）** |
| 平均响应 | 1.58 s | **0.89 s** |
| P90 响应 | 2.85 s | **1.37 s** |

评测集刻意保持小而受控：42 条课堂语料、60 条分话题种子词。教学场景宁可少答、不能乱教，所以语料边界、工具触发条件和降级路径都写成了显式规则，而不是交给模型自由发挥。扩容时先扩评测集再扩语料，避免指标失真。

## 工程化

- **工具调用**：6 个业务工具统一 schema 与调度，含规则路由兜底、边界护栏（防提示词注入 / 写代码 / 讲笑话等越界请求）、工具结果落地校验与内部字段泄漏拦截
- **状态管理**：十节点状态图推进每日训练，细粒度进度每步落库，刷新或关浏览器可 24 小时内续练；长对话压缩、开场记忆只带到期复习与低分词
- **部署**：Docker 一键启动（镜像与 compose 均带 healthcheck），可选 `APP_API_KEY` 鉴权，结构化 JSON 日志（含请求耗时、工具调用与降级事件，`user_id` 只记录哈希前 8 位）
- **MCP**：stdio Server 暴露全部 6 个工具，`tools/list` 与工具 schema 一致，失败返回 `isError: true`
- **测试**：36 条离线 pytest（不依赖模型与外网）+ GitHub Actions CI；另有自测脚本覆盖状态图、SSE 事件链与浏览器走查

## 技术栈

Python · FastAPI · SQLite · bge-m3 · Chroma · Ollama · Docker · MCP · 原生 HTML/CSS/JS（SSE 流式、浏览器语音识别与合成）

## 快速开始

```bash
git clone https://github.com/Shux-git/echocoach-agent.git
cd echocoach-agent
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
ollama pull bge-m3
python -m uvicorn backend.main:app --reload --port 8000
```

对话模型默认指向本地 Ollama 的 `qwen2.5-3b-coach`，可用环境变量 `COACH_MODEL` 覆盖为任意已拉取的模型。打开 http://localhost:8000 即可开始设置与每日训练。

Docker 方式：

```bash
cp .env.example .env
docker compose up -d --build
curl http://127.0.0.1:8000/health
```

## 设计取舍

- **受控语料优先于覆盖面**：42 条语料全部可溯源，检索结果带出处与相似度展示；查不到就明确说查不到，不让模型编造例句
- **规则路由 + 模型决策并行**：明确意图（如查词、查记录）走确定性路由保证命中率，开放对话交给模型；两者冲突时以工具结果为准
- **小模型也要可用**：本地 3B 模型回答质量有波动，因此把正确性压在工具、护栏和落地校验上，评测同时报告自动规则与人工复核两个口径
- **记录只记一次**：逐词练习在学习节点落库，总结节点只汇总展示，避免复习曲线被重复记录推歪

## 目录

`backend/` 接口、状态图、工具、检索与 MCP Server · `frontend/` 训练页与词库页 · `data/` 种子词与课堂语料 · `scripts/` 评测与自测 · `tests/` 离线测试 · `docs/` 工具规范

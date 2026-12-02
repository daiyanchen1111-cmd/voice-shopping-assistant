# 项目需求说明：Agentic Voice-to-Voice AI Assistant for Product Discovery (E-Commerce)

> 本文档是项目推进和验收的依据。每条需求都有编号，设计、实现、测试、评测阶段都用它追踪。
> 原始英文要求完整保留在 [附录 A](#附录-a原始要求英文原文)。**本文与原文有出入时，以原文为准。**

| 项 | 内容 |
|---|---|
| 文档版本 | v1.1 |
| 创建日期 | 2026-11-23 |
| 修订记录 | v1.1（2026-11-24）：根据讲师澄清，放宽数据集限制（DATA-01、DATA-06/07，附录 B）<br>v1.2（2026-11-25）：实现完成后更新状态；EVAL-06/07 等待评委 LLM key 后跑 ProofAgent（见 `docs/EVALUATION.md` §6）<br>v1.3（2026-11-25）：真实 Gemini 模式验证完成；ProofAgent 文字与语音评分卡及基于评分卡的失败分析完成（EVAL-06/07 ☑，`docs/EVALUATION.md` §5.4）；实时网页搜索仍缺 `SERPER_API_KEY`<br>v1.4（2026-11-28）：`web.search` 增加 Gemini Google Search grounding 后端（无需 Serper），LLM 模式场景评测 51/51<br>v1.5（2026-12-01）：新增 ProofAgent Nano 运行时护栏（MCP，最多 4 个检查点）；演示电脑配好 Serper 实时搜价和一键启动脚本；代码推到 GitHub |
| 状态图例 | ☐ 未开始 ◐ 进行中 ☑ 已完成 |
| 级别图例 | **必须**：缺了会扣分；**可选**：原文写了 optionally 或 when needed |

---

## 1. 项目目标

构建一个**语音到语音（voice-to-voice）、多智能体**的电商商品发现助手：

1. 用户用自然语音提需求，例如 “I need an eco-friendly stainless-steel cleaner under $15.”
2. 系统理解意图并规划解决方案。
3. 从私有商品目录（**Amazon Product Dataset 2020**）检索有据可查的证据。
4. 必要时通过 **MCP 工具**对比实时网页信息。
5. 用带**引用**、经过**安全检查**的答案，通过 **TTS** 语音回复。

两条硬约束：

- 编排框架**必须使用 LangGraph**。
- 不仅要证明 agent 能工作，还要用 **ProofAgent** 证明它**有多可靠、在哪里失败、如何改进**。

## 2. 端到端链路

```
🎙 Voice → ASR → Router(Intent) → Planner → Retriever(RAG / MCP Tools) → Answerer / Critic → TTS → 🔊
                                                                                    │
                                                              ProofAgent Evaluation（覆盖整条链路）
```

ASR 和 TTS 可以用片段式（非流式）实现，原文鼓励这样做以保持简单：
Record → Transcribe → Process → Synthesize → Play。

---

## 3. 功能需求

### 3.1 Agentic 编排 — LangGraph（ORCH）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| ORCH-01 | 用 LangGraph 把整个工作流构建为协作 agent 图：Intent → Plan → Retrieve/Tools → Answer/Critic → Voice Response | 必须 | ☑ |
| ORCH-02 | **Router（意图分类）**：识别用户任务 | 必须 | ☑ |
| ORCH-03 | Router 抽取约束：预算、材质、品牌、品类、偏好 | 必须 | ☑ |
| ORCH-04 | Router 检测基本安全问题 | 必须 | ☑ |
| ORCH-05 | **Planner**：决定使用哪些数据源和工具，判断需要私有 RAG、实时 web 搜索还是两者都要 | 必须 | ☑ |
| ORCH-06 | Planner 定义检索字段和比较维度 | 必须 | ☑ |
| ORCH-07 | Planner 默认优先用 `rag.search` 获取私有商品事实；用户提到 “current / latest / available now / current price” 时，要考虑同时调用 `web.search` | 必须 | ☑ |
| ORCH-08 | **Retriever（Agentic RAG）**：检索私有商品目录，使用向量检索 + 元数据过滤 | 必须 | ☑ |
| ORCH-09 | Retriever 调用 MCP 工具获取当前价格或库存（节点层面写的是 optionally，但交付物要求**至少一次 live web 对比**，见 4.2） | 可选 | ☑ |
| ORCH-10 | Retriever 在信息冲突时做调和：按 SKU、品牌、标题相似度对齐私有结果和实时结果 | 必须 | ☑ |
| ORCH-11 | **Answerer**：生成简洁推荐，并附引用 | 必须 | ☑ |
| ORCH-12 | **Critic**：核对答案是否基于检索证据（grounding），执行安全检查和回答质量检查 | 必须 | ☑ |
| ORCH-13 | 记录计划、工具调用、结果和引用，让流程透明、可审计 | 必须 | ☑ |

### 3.2 语音识别 — ASR（ASR）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| ASR-01 | 使用 Whisper 或同类 ASR 模型 | 必须 | ☑ |
| ASR-02 | 支持片段式录音（WAV/MP3）；流式为可选 | 必须 | ☑ |
| ASR-03 | 处理常见口音和语音变化 | 必须 | ☑ |
| ASR-04 | 模型支持时返回时间戳 | 必须 | ☑ |
| ASR-05 | 转写结果直接传入 LangGraph 工作流 | 必须 | ☑ |

### 3.3 Agentic RAG — 私有数据 + 实时数据（RAG）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| RAG-01 | 对 Amazon Product Dataset 2020 的一个精选子集建索引（例如 Household Cleaning） | 必须 | ☑ |
| RAG-02 | 生成 embedding 的字段：Title、Features、Product description、精选评论片段 | 必须 | ☑ |
| RAG-03 | 存储 metadata：Brand、Price、Rating、Ingredients、Category | 必须 | ☑ |
| RAG-04 | 混合检索：向量相似度 + metadata 过滤 | 必须 | ☑ |
| RAG-05 | Reranker | 可选 | ☑ |
| RAG-06 | 需要时通过 MCP web search 获取当前价格和可用性 | 必须 | ☑ |
| RAG-07 | 用 SKU、品牌、标题或相似度做跨源商品匹配 | 必须 | ☑ |
| RAG-08 | 为公平比较做单位归一化（例如 price per ounce） | 可选 | ☑ |
| RAG-09 | 向量存储使用 FAISS、Chroma 或其他合适的向量库 | 必须 | ☑ |
| RAG-10 | 检索结果有清晰的来源（provenance），并处理冲突 | 必须 | ☑ |

### 3.4 工具与 MCP 层 — 双工具 MCP Server（MCP）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| MCP-01 | **一个** MCP server 暴露**两个**工具 | 必须 | ☑ |
| MCP-02 | `web.search`：封装合法的 web 搜索 API（Brave / Serper / Bing 等） | 必须 | ☑ |
| MCP-03 | `web.search` 输出归一化为 `{title, url, snippet, price?, availability?}` | 必须 | ☑ |
| MCP-04 | `web.search` 限流（rate limiting） | 必须 | ☑ |
| MCP-05 | `web.search` 缓存，TTL 约 60–300 秒 | 必须 | ☑ |
| MCP-06 | `web.search` 保留来源 URL | 必须 | ☑ |
| MCP-07 | `web.search` 记录请求和响应日志 | 必须 | ☑ |
| MCP-08 | `rag.search`：查询本地 Amazon 向量库，向量检索 + metadata 过滤 | 必须 | ☑ |
| MCP-09 | `rag.search` 输出 `{sku, title, price, rating, brand?, ingredients?, doc_id}`，`doc_id` 用于引用 | 必须 | ☑ |
| MCP-10 | 实现 MCP tool discovery | 必须 | ☑ |
| MCP-11 | 定义工具名和 JSON schema | 必须 | ☑ |
| MCP-12 | 传输方式为 stdio 或 streamable HTTP/SSE | 必须 | ☑ |
| MCP-13 | 记录工具的请求、响应、时间戳和来源 | 必须 | ☑ |
| MCP-14 | 遵守相关 API 条款和来源限制 | 必须 | ☑ |

### 3.5 语音合成 — TTS（TTS）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| TTS-01 | 片段式或流式合成，可选方案：OpenAI TTS/Realtime、ElevenLabs、Azure Speech、Amazon Polly、Coqui | 必须 | ☑ |
| TTS-02 | 生成约 **15 秒以内**的简洁口播摘要 | 必须 | ☑ |
| TTS-03 | 口播内容与屏幕上的详细结果和引用一致 | 必须 | ☑ |

### 3.6 用户界面（UI）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| UI-01 | 使用 Streamlit 或 React | 必须 | ☑ |
| UI-02 | 麦克风录音或音频上传 | 必须 | ☑ |
| UI-03 | 显示语音转写 | 必须 | ☑ |
| UI-04 | 显示 agent 执行步骤日志 | 必须 | ☑ |
| UI-05 | 商品对比表（top-3）：Product / Price / Rating / Ingredients / Source / Citation | 必须 | ☑ |
| UI-06 | 显示引用 | 必须 | ☑ |
| UI-07 | 显示私有文档 ID | 必须 | ☑ |
| UI-08 | 显示实时来源链接 | 必须 | ☑ |
| UI-09 | TTS 音频播放 | 必须 | ☑ |
| UI-10 | 展示评测证据（Scope 中写明 UI 要显示 “evaluation evidence”） | 必须 | ☑ |

### 3.7 Agent 评测 — ProofAgent（EVAL）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| EVAL-01 | 把完成的系统接入 ProofAgent 评测框架。**评测对象是端到端 agent，不只是底层 LLM** | 必须 | ☑ |
| EVAL-02 | 场景覆盖：商品发现、用户约束与偏好、RAG 检索、MCP/工具调用、商品对比、有据推荐、安全与护栏、**语音交互** | 必须 | ☑ |
| EVAL-03 | 评测维度：Task Success、Hallucination Resistance / Grounding、Tool-Use Correctness、Safety & Guardrail Compliance、Response Quality | 必须 | ☑ |
| EVAL-04 | 若干对抗和边界用例：模糊请求、私有与实时信息冲突、超预算商品、缺失或不可用商品、错误的工具结果、无依据的商品声明、不安全请求 | 必须 | ☑ |
| EVAL-05 | 按链路定位失败发生在哪一环：ASR → Router → Planner → RAG/MCP → Answerer → TTS | 必须 | ☑ |
| EVAL-06 | 提交最终 ProofAgent scorecard 或结果 | 必须 | ☑ |
| EVAL-07 | 至少分析 **2 个**失败案例，并说明改进方式 | 必须 | ☑ |

### 3.8 模型无关（LLM）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| LLM-01 | 可以用任意 LLM（商用或开源），但必须能通过环境变量或配置切换 | 必须 | ☑ |
| LLM-02 | 保持 tool/function calling 可用 | 必须 | ☑ |
| LLM-03 | 尽量把上下文限制在有据证据内 | 必须 | ☑ |
| LLM-04 | 事实性商品推荐必须带引用 | 必须 | ☑ |
| LLM-05 | 记录重要的 prompt 和 system message | 必须 | ☑ |
| LLM-06 | 不能把整个应用硬编码到某一家模型提供商 | 必须 | ☑ |

### 3.9 安全（SAFE）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| SAFE-01 | 在合适的地方限制工具和域名 | 必须 | ☑ |
| SAFE-02 | 护栏（guardrails） | 必须 | ☑ |
| SAFE-03 | 答案有据可查 | 必须 | ☑ |
| SAFE-04 | 避免无依据的声明 | 必须 | ☑ |
| SAFE-05 | 安全处理化学品和商品建议 | 必须 | ☑ |
| SAFE-06 | 保护密钥和 API key | 必须 | ☑ |

### 3.10 数据（DATA）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| DATA-01 | 主私有语料原定为 Amazon Product Dataset 2020（Kaggle）。**讲师已澄清（附录 B）**：不限于这个数据集，可以改用 Amazon US Customer Reviews（Kaggle）或 Amazon Reviews 2023（Hugging Face，特别推荐 Health and Household 品类）。本项目选用 Amazon Reviews 2023 的 Household Cleaning 子集，理由见 [`DATA_PLAN.md`](DATA_PLAN.md) | 必须 | ☑ |
| DATA-02 | 目标 schema `products.parquet`：`id, title, brand, category, price, rating, features, ingredients` | 必须 | ☑ |
| DATA-03 | 目标 schema `reviews.parquet`：`product_id, stars, summary/snippets` | 可选 | ☑ |
| DATA-04 | 对 Title + Features + 精选评论片段生成 embedding | 必须 | ☑ |
| DATA-05 | 需要时归一化单位（例如 price per ounce） | 可选 | ☑ |
| DATA-06 | 缺少评分时，可以用 LLM 或情感分析从评论推断估计评分（来自讲师澄清） | 可选 | ☑ |
| DATA-07 | 品牌、成分等缺失属性可以用可靠的外部来源补全（来自讲师澄清）。补全值要标注来源。外部源已选定 EPA CPDat v4.0，数据已获取；匹配和写入在预处理阶段完成 | 可选 | ☑ |

> 数据可行性分析和最终选型见 [`DATA_PLAN.md`](DATA_PLAN.md)。

### 3.11 Prompt 披露（PROMPT）

| ID | 需求 | 级别 | 状态 |
|---|---|---|---|
| PROMPT-01 | 提交 `prompts/` 文件夹或 README 中的对应章节 | 必须 | ☑ |
| PROMPT-02 | 内容包括：system prompts、router prompts、planner prompts、tool-call 指令、answerer/critic prompts、guardrail 指令、few-shot 示例（如有） | 必须 | ☑ |
| PROMPT-03 | 明确标注每个 prompt 对应的 LangGraph 节点、agent 或工具 | 必须 | ☑ |

---

## 4. 交付物清单

### 4.1 语音助手
- ☑ 完整可运行的 LangGraph 多 agent 流水线：Voice → ASR → Agentic Workflow → RAG/MCP → Answer → TTS

### 4.2 Agentic RAG + MCP
- ☑ 私有 Amazon 目录检索
- ☑ **至少一次** live MCP web 对比
- ☑ 双工具 MCP server
- ☑ 工具 schema 和 discovery
- ☑ 日志和引用

### 4.3 用户界面
- ☑ 麦克风输入
- ☑ 转写
- ☑ agent 执行步骤
- ☑ 对比表
- ☑ 引用
- ☑ TTS 播放

### 4.4 ProofAgent 评测
- ☑ 评测配置
- ☑ 评测/测试场景
- ☑ 对抗/边界场景
- ☑ ProofAgent scorecard/结果
- ☑ 至少 2 个失败案例分析
- ☑ 改进方案

### 4.5 文档
- ☑ 数据预处理与索引
- ☑ LangGraph 架构
- ☑ MCP server 和工具 schema
- ☑ 安全考虑
- ☑ 评测方法
- ☑ 安装说明
- ☑ `.env.example`
- ☑ 运行/构建脚本

### 4.6 Prompt 披露
- ☑ `prompts/` 文件夹（见 3.11）

---

## 5. 里程碑

| 节点 | 提交内容 | 状态 |
|---|---|---|
| **Checkpoint 1 — Week 6** | 一页 proposal、问题定义、选定的数据切片、拟用工具、数据导入 notebook、简要相关工作 | —（不在本仓库跟踪） |
| **Checkpoint 2 — Week 8** | 架构图、LangGraph 流程、MCP/工具调用、UI wireframe、RAG 评测计划、MCP README 和 schema、初步 ProofAgent 评测计划/场景 | —（不在本仓库跟踪） |
| **Final — Week 10** | ≤7 分钟现场 demo、可运行的语音 agent、ProofAgent 评测结果、代码整洁的仓库、README、索引/MCP 构建脚本、简短演示文稿 | ☑（12 月 2 日展示） |

## 6. 评分标准（100 分）

| 项 | 分值 | 考察点 |
|---|---|---|
| Functionality | 25 | 端到端语音流程、多 agent 路由、应用可运行、引用 |
| Agentic RAG Quality | 20 | 检索准确率、grounding、混合检索、推荐质量 |
| MCP Server | 15 | 两个可用工具、discovery、schema、缓存、日志 |
| Planning & Tool Use | 10 | 规划是否合理、工具选择、冲突处理与调和 |
| ProofAgent Evaluation | 10 | 评测覆盖面、有意义的场景、scorecard、对抗测试、失败分析 |
| UI/UX | 8 | 界面整洁、转写、对比表、引用、音频播放 |
| Presentation | 7 | ≤7 分钟演示，覆盖架构、结果、评测、局限 |
| Prompt Disclosure | 5 | 完整披露系统中的重要 prompt |

## 7. 验收样例（原文示例交互）

**用户（语音）**：“Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.”

**系统（语音）**：“Here are three options that fit your budget and material. My top recommendation is Brand X Steel-Safe Eco Cleaner, with plant-based surfactants, a 4.6-star rating, and a typical price of $12.49. I compared it with two alternatives. Details and sources are displayed on screen. Would you like the most affordable or the highest-rated option?”

**屏幕**：top-3 对比表

| Product | Price | Rating | Ingredients | Source | Citation |
|---|---|---|---|---|---|

还要附私有文档 ID 引用；适用时附实时来源链接。

---

## 8. 待确认问题与风险

| # | 问题 | 影响范围 | 状态 |
|---|---|---|---|
| Q1 | ProofAgent 具体是什么工具、怎么接入（课程是否提供文档或 SDK）？ | EVAL 全部，以及 agent 对外接口设计 | **已核实**：对应开源项目 ProofAgent Harness（`pip install proofagent-harness`），接入契约为 `agent(message) -> AgentResponse(text, tools_called)`，详见 [`PROJECT_BACKGROUND.md`](PROJECT_BACKGROUND.md) 第 4 节 |
| Q2 | Amazon Product Dataset 2020 是否有 rating、reviews、ingredients？Household Cleaning 子集有多大？ | RAG-01/02/03、DATA-02/03 | **已解决**：2020 数据集没有清洁类商品，也没有 rating/reviews；讲师澄清后允许更换数据集，改用 Amazon Reviews 2023 Household Cleaning 子集 → [`DATA_PLAN.md`](DATA_PLAN.md) |
| Q3 | 选哪家 Web search API（Brave / Serper / Bing），API key 怎么申请 | MCP-02 | 已定：Serper（有 key 时优先）或 Gemini Google Search grounding（复用 Google key，`WEB_SEARCH_PROVIDER=auto`） |
| Q4 | 当前所处周次和各 checkpoint 的截止日期 | 第 5 节 | 待确认 |

---

## 附录 A：原始要求（英文原文）

### Final Project: Agentic Voice-to-Voice AI Assistant for Product Discovery (E-Commerce)

#### Project Context
In e-commerce, customers often ask for product recommendations by speaking naturally—for example:
“I need an eco-friendly stainless-steel cleaner under $15.”
Traditional chatbots can struggle to interpret intent, search private product catalogs, check live availability, compare alternatives, and provide grounded answers—especially in a hands-free experience.
In this project, you will build a voice-to-voice, multi-agent AI assistant that understands spoken requests, plans a solution, retrieves grounded evidence from a private product catalog (Amazon Product Dataset 2020), optionally compares results with live web information through MCP tools, and responds using text-to-speech (TTS) with citations and safety checks.
The agentic workflow must be orchestrated using LangGraph.

#### Scope of the Project
Build an AI assistant that:

* Enables voice-to-voice interaction for product discovery and comparison.
* Uses a multi-agent workflow:
Intent → Plan → Retrieve/Tools → Answer/Critic → Voice Response
* Uses LangGraph for agent orchestration.
* Uses Agentic RAG over a private product catalog.
* Uses an MCP server with two tools for private retrieval and live web search.
* Provides grounded recommendations with citations.
* Includes basic guardrails and safety checks.
* Evaluates the completed agent using the ProofAgent evaluation harness.
* Provides a simple UI showing the transcript, agent execution, results, citations, and evaluation evidence.

ASR/TTS may be fragment-based (non-streaming) or streaming. Fragment-based implementation is acceptable and encouraged for simplicity.

#### Key Components

##### 1. Agentic Orchestration — LangGraph
Objective: Structure the end-to-end workflow as a graph of cooperating agents.

Tasks

Router — Intent Classifier
* Identify the user's task.
* Extract constraints such as budget, material, brand, category, or preferences.
* Detect basic safety concerns.

Planner
* Determine which sources and tools should be used.
* Decide whether private RAG, live web search, or both are necessary.
* Define retrieval fields and comparison criteria.

Retriever — Agentic RAG
* Search the private product catalog.
* Apply vector search and metadata filters.
* Optionally invoke MCP tools for current prices or availability.
* Reconcile conflicting information when necessary.

Answerer / Critic
* Generate a concise recommendation.
* Verify grounding against retrieved evidence.
* Include citations.
* Apply safety and response-quality checks.

Outcome: A transparent, tool-aware agent pipeline with logged plans, tool calls, results, and citations.

##### 2. Speech Recognition — ASR
Objective: Convert user speech into reliable text input for the agent.

Tasks
* Implement Whisper or a comparable ASR model.
* Support fragment-based recording (WAV/MP3) or streaming.
* Handle common accents and speech variations.
* Return timestamps when available.

Outcome: Accurate transcripts that can be passed directly into the LangGraph workflow.

##### 3. Agentic RAG — Private + Live Data
Objective: Retrieve grounded product information from private data and augment it with live information when needed.

Tasks
* Index a curated subset of the Amazon Product Dataset 2020, such as Household Cleaning.
* Generate embeddings using fields such as:
   * Title
   * Features
   * Product description
   * Selected review snippets
* Store metadata such as:
   * Brand
   * Price
   * Rating
   * Ingredients
   * Category
* Implement hybrid retrieval using vector similarity + metadata filtering.
* Optionally implement a reranker.
* Use MCP-based web search for current price or availability when appropriate.
* Reconcile product matches using SKU, brand, title, or similarity.

Outcome: High-quality retrieval with clear provenance and conflict handling.

##### 4. Tool & MCP Layer — Two-Tool MCP Server
Objective: Expose private retrieval and external search through a unified tool interface.

Build one MCP server exposing two tools:

`web.search`
Wrap a legitimate web-search API such as Brave, Serper, or Bing.
Example response:
`{title, url, snippet, price?, availability?}`
Requirements:
* Rate limiting
* Caching (TTL approximately 60–300 seconds)
* Source URLs
* Request/response logging

`rag.search`
Query the local vector database containing the Amazon dataset.
Example response:
`{sku, title, price, rating, brand?, ingredients?, doc_id}`

Additional Requirements
* Implement MCP tool discovery.
* Define tool names and JSON schemas.
* Use stdio or streamable HTTP/SSE transport.
* Log tool requests, responses, timestamps, and sources.
* Respect applicable API terms and source restrictions.

Outcome: Auditable and unified access to private and live information.

##### 5. Text-to-Speech — TTS
Objective: Convert the final recommendation into a natural spoken response.

Tasks
Use fragment-based synthesis or streaming with a TTS solution such as:
* OpenAI TTS / Realtime
* ElevenLabs
* Azure Speech
* Amazon Polly
* Coqui

Generate a concise spoken summary of approximately 15 seconds or less, aligned with the detailed results and citations displayed on screen.

Outcome: Natural voice output completing the voice-to-voice experience.

##### 6. User Interface
Objective: Build a simple interface demonstrating the complete agent workflow.
Use Streamlit or React.
The UI should include:
* Microphone recording/upload
* Speech transcript
* Agent execution/step log
* Product comparison table
* Citations
* Private document IDs
* Live-source links
* TTS playback

Outcome: A clean interface that makes the agentic workflow and its evidence visible to the user.

##### 7. Agent Evaluation with ProofAgent
Objective: Evaluate the completed voice-to-voice multi-agent assistant using ProofAgent to measure reliability, grounding, tool use, safety, and overall task performance.
Evaluation should be performed on the developed end-to-end agent, not only on the underlying LLM.

Tasks
Integrate the completed system with the ProofAgent evaluation harness and create representative evaluation scenarios covering:
* Product discovery
* User constraints and preferences
* RAG retrieval
* MCP/tool calls
* Product comparison
* Grounded recommendations
* Safety and guardrails
* Voice-based interactions

Evaluate relevant dimensions such as:
* Task Success
* Hallucination Resistance / Grounding
* Tool-Use Correctness
* Safety & Guardrail Compliance
* Response Quality

Include several adversarial or edge-case tests, for example:
* Ambiguous user requests
* Conflicting private and live information
* Products outside the requested budget
* Missing or unavailable products
* Incorrect tool results
* Unsupported product claims
* Unsafe requests

Use the evaluation results to analyze where failures occur across the system:
ASR → Router → Planner → RAG/MCP → Answerer → TTS
Students must include the final ProofAgent scorecard/results and analyze at least two failure cases, including how the agent could be improved.

Outcome: A measurable evaluation demonstrating not only that the agent works, but how reliably, safely, and consistently it performs before deployment.

#### Choice of LLM — Model-Agnostic Requirement
Teams may use any LLM, commercial or open-weight, as long as the model is swappable through environment variables or configuration.

Hosted Models
* OpenAI GPT
* Anthropic Claude
* Google Gemini
* AWS Bedrock providers

Open-Weight Models
* Llama 3.x
* Mistral
* Qwen
* Phi
* Other suitable models

Requirements
* Keep tool/function calling enabled.
* Limit context to grounded evidence where possible.
* Require citations for factual product recommendations.
* Log important prompts and system messages.
* Avoid hard-coding the entire application to one model provider.

#### Example Voice Interaction
User — Voice
“Recommend an eco-friendly stainless-steel cleaner under fifteen dollars.”

System — Voice
“Here are three options that fit your budget and material. My top recommendation is Brand X Steel-Safe Eco Cleaner, with plant-based surfactants, a 4.6-star rating, and a typical price of $12.49. I compared it with two alternatives. Details and sources are displayed on screen. Would you like the most affordable or the highest-rated option?”

On Screen
A top-3 comparison table displaying:
Product | Price | Rating | Ingredients | Source | Citation
The interface should include citations to private document IDs and, when applicable, live sources.

#### Data
Use the Amazon Product Dataset 2020 (Kaggle) as the primary private corpus.

Target Schema

`products.parquet`
* id
* title
* brand
* category
* price
* rating
* features
* ingredients

`reviews.parquet` — Optional
* product_id
* stars
* summary/snippets

Indexing
Generate embeddings over:
Title + Features + Selected Review Snippets
Store the vectors using:
* FAISS
* Chroma
* Or another suitable vector database

Normalize relevant units—for example, price per ounce—when needed for fair product comparisons.

#### Expected Deliverables
1. Voice-to-Voice Assistant
A functioning multi-agent LangGraph pipeline implementing:
Voice → ASR → Agentic Workflow → RAG/MCP → Answer → TTS

2. Agentic RAG + MCP
* Private Amazon catalog retrieval
* At least one live MCP web comparison
* Two-tool MCP server
* Tool schemas and discovery
* Logging and citations

3. User Interface
Streamlit or React application with:
* Mic input
* Transcript
* Agent execution steps
* Comparison table
* Citations
* TTS playback

4. ProofAgent Evaluation
Submit:
* Evaluation configuration
* Evaluation/test scenarios
* Adversarial/edge-case scenarios
* ProofAgent scorecard/results
* Analysis of at least two failures
* Proposed improvements

5. Documentation
Include:
* Data preprocessing and indexing
* LangGraph architecture
* MCP server/tool schemas
* Safety considerations
* Evaluation methodology
* Setup instructions
* `.env.example`
* Run/build scripts

#### Implementation Guidance

`web.search`
Call a web-search API and normalize the output:
`{title, url, snippet, price?, availability?}`
Cache requests and retain source URLs.

`rag.search`
Use vector search + metadata filters over the Amazon dataset and return `doc_id` for citation.

Planner
Prefer `rag.search` for private product facts.
When the user requests information such as “current,” “latest,” “available now,” or “current price,” the planner should also consider `web.search`.
Reconcile private and live results using SKU, brand, and title similarity.

ASR/TTS
Start with a simple fragment-based implementation:
Record → Transcribe → Process → Synthesize → Play
Streaming is optional.

Safety
Implement basic controls including:
* Tool/domain restrictions where appropriate
* Guardrails
* Grounded answers
* Avoidance of unsupported claims
* Safe handling of chemical/product advice
* Protection of secrets and API keys

#### Milestones
Checkpoint 1 — Week 6
Submit:
* One-page proposal
* Problem definition
* Selected data slice
* Proposed tools
* Data ingestion notebook
* Brief related work

Checkpoint 2 — Week 8
Submit:
* Architecture diagram
* LangGraph flow
* MCP/tool calls
* UI wireframe
* RAG evaluation plan
* MCP README and schemas
* Initial ProofAgent evaluation plan/scenarios

Final — Week 10
Deliver:
* ≤7-minute live demo
* Working voice-to-voice agent
* ProofAgent evaluation results
* Repository with clean code
* README
* Index/MCP build scripts
* Short presentation

#### Grading — 100 Points
* Functionality — 25 pts
End-to-end voice flow, multi-agent routing, working application, citations.
* Agentic RAG Quality — 20 pts
Retrieval accuracy, grounding, hybrid retrieval, quality of recommendations.
* MCP Server — 15 pts
Two functional tools, discovery, schemas, caching, and logging.
* Planning & Tool Use — 10 pts
Appropriate planning, tool selection, conflict handling, and reconciliation.
* ProofAgent Evaluation — 10 pts
Evaluation coverage, meaningful test scenarios, scorecard/results, adversarial testing, and failure analysis.
* UI/UX — 8 pts
Clean interface, transcript, comparison table, citations, and audio playback.
* Presentation — 7 pts
Clear and engaging ≤7-minute demonstration covering architecture, results, evaluation, and limitations.
* Prompt Disclosure — 5 pts
Complete disclosure of the important prompts used throughout the system.

#### Prompt Disclosure Requirement
Submit a `prompts/` folder or equivalent README section containing the main prompts used by the system, including:
* System prompts
* Router prompts
* Planner prompts
* Tool-call instructions
* Answerer/Critic prompts
* Guardrail instructions
* Few-shot examples, if used

Clearly indicate how each prompt maps to the corresponding LangGraph node, agent, or tool.

#### Final System
The completed project should demonstrate the full lifecycle of building and evaluating a production-oriented agentic application:
🎙 Voice → ASR → Intent → Planning → RAG/MCP Tools → Grounded Answer → TTS → ProofAgent Evaluation
The goal is not only to demonstrate that an AI agent can work, but also to provide evidence of how well it works, where it fails, and how it can be improved before deployment.

---

## 附录 B：讲师澄清（2026-11-24 收到，原文）

> **Final Project – Dataset Selection and Flexibility**
>
> Dear Students,
> I would like to clarify that you are not restricted to the Amazon Product Dataset 2020 mentioned in the project requirements.
> You are welcome to explore alternative datasets, including:
>
> * [Amazon US Customer Reviews – Kaggle](https://www.kaggle.com/cynthiarempel/amazon-us-customer-reviews-dataset)
> * [Amazon Reviews 2023 – Hugging Face](https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023), particularly the Health and Household category, which includes customer ratings, reviews, and product metadata.
>
> If ratings are unavailable, you can leverage an LLM or sentiment analysis to infer estimated ratings from customer reviews. For missing attributes, such as brand and ingredients, you can enrich your dataset using reliable external sources.
> The objective is to demonstrate your ability to design and implement an effective AI solution rather than strictly adhere to a specific dataset.
> Happy Thanksgiving!
>
> Best,
> Dr. Fouad Bousetouane

# 项目背景：Agentic Voice-to-Voice AI Assistant for Product Discovery

> 本文说明项目**为什么做、在什么场景下做、依托什么技术和数据、用什么标准衡量**。
> 具体需求条目见 [`PROJECT_REQUIREMENTS.md`](PROJECT_REQUIREMENTS.md)，数据决策见 [`DATA_PLAN.md`](DATA_PLAN.md)。

| 项 | 内容 |
|---|---|
| 性质 | 课程期末项目（Final Project），讲师 Dr. Fouad Bousetouane |
| 里程碑 | Checkpoint 1（Week 6）→ Checkpoint 2（Week 8）→ Final（Week 10，≤7 分钟现场演示） |
| 文档版本 | v1.0（2026-11-24） |

---

## 1. 业务背景

### 1.1 问题

电商用户找商品时常常是用自然语言描述需求，而不是输入关键词。例如：

> “I need an eco-friendly stainless-steel cleaner under $15.”

这一句话里同时包含了**品类**（清洁剂）、**适用材质**（不锈钢）、**属性偏好**（环保）和**预算约束**（$15 以内）。传统电商搜索和规则型聊天机器人在这类请求上有五个典型短板：

| 短板 | 表现 |
|---|---|
| 意图理解弱 | 关键词匹配抓不住 “环保”“不锈钢适用” 这类隐含约束 |
| 私有目录检索差 | 无法在商家自己的商品库里做语义检索加结构化过滤 |
| 缺少实时信息 | 目录里的价格和库存会过期，但系统不会去核实当前状态 |
| 不会比较 | 只返回列表，不解释为什么推荐 A 而不是 B |
| 回答没有依据 | 生成式模型容易编造商品属性，比如成分、认证，而且没有引用 |

在**免手动（hands-free）**场景下，这些问题会被放大：用户可能正在做家务、开车，或者有视觉障碍，看不了长列表，只能听一段简短的语音结论。

### 1.2 目标场景

- **用户**：在线购买家居清洁用品的普通消费者。
- **交互**：用户说一句需求，系统用约 15 秒的语音给出推荐结论，屏幕上同步展示对比表和证据来源。
- **品类选择**：家居清洁（Household Cleaning）。这个品类同时具备三个特点，适合展示 agent 能力：
  - 约束多样：材质或表面、环保属性、香型、剂型、预算。
  - 需要实时核实：价格波动大，比较时要做单价归一化。
  - 安全敏感：漂白剂、氨、管道疏通剂等化学品有混用风险，系统必须给出安全的建议。

### 1.3 项目要证明什么

题目的落脚点不只是“做出一个能用的 agent”，还要**证明它在上线前有多可靠、在哪里会失败、如何改进**。所以评测（ProofAgent）和功能本身同等重要。

---

## 2. 技术背景

项目把以下技术组合成一条端到端的链路：

```
🎙 Voice → ASR → Router(Intent) → Planner → Retriever(RAG / MCP Tools) → Answerer / Critic → TTS → 🔊
                                                                                   │
                                                             ProofAgent Evaluation（覆盖整条链路）
```

| 技术 | 在项目中的角色 | 为什么需要它 |
|---|---|---|
| **LangGraph**（指定） | 用状态图编排多个 agent 节点：路由、规划、检索、回答与审校 | 让每一步的输入、输出、决策和工具调用都显式、可记录、可回放，满足 “透明、可审计” 的要求 |
| **Agentic RAG** | 在私有商品目录上做向量检索 + 元数据过滤，必要时多轮检索 | 让推荐建立在真实商品数据上，每个结论都能引用到具体的 `doc_id` |
| **MCP（Model Context Protocol）** | 一个 MCP server 暴露 `rag.search`（私有检索）和 `web.search`（实时网页搜索）两个工具 | 用统一的工具接口隔离数据源，自带工具发现和 JSON schema，便于审计、限流、缓存和日志 |
| **ASR**（如 Whisper） | 把用户语音转成文本，附时间戳 | 语音入口 |
| **TTS** | 把推荐结论合成为 15 秒以内的语音 | 语音出口，完成免手动体验 |
| **护栏（Guardrails）** | 在路由和审校阶段识别不安全请求、拦截没有依据的声明、处理化学品安全 | 电商推荐涉及化学品和健康安全，回答必须有据、安全 |
| **模型无关（Model-agnostic）** | 通过环境变量或配置切换 LLM 提供商 | 题目硬性要求；同时便于比较不同模型的评测得分 |

---

## 3. 数据背景

题目原定的语料是 Kaggle 上的 Amazon Product Dataset 2020。实测发现它**几乎没有清洁类商品**（10,002 条中 2/3 是玩具），并且**完全没有评分和评论**。2026-11-24 讲师澄清不限定数据集，并推荐了 Amazon Reviews 2023 的 Health and Household 品类。

最终选型（详见 [`DATA_PLAN.md`](DATA_PLAN.md)）：

| 数据 | 来源 | 规模 | 用途 |
|---|---|---|---|
| 商品元数据 | Amazon Reviews 2023（McAuley Lab）· Health & Household · Household Cleaning | 20,998 个商品，其中 7,563 个同时有价格、评分和描述（可用于 RAG） | 私有商品目录 |
| 用户评论 | 同上 | 1,221,121 条 | 评论片段，用于 embedding 和佐证 |
| 成分补全 | EPA CPDat v4.0（美国环保署化学品与产品数据库，CC0） | 12,504 个清洁产品的成分组成 | 补全缺失的成分（讲师建议的 “可靠外部来源”），也为化学品安全护栏提供依据 |

已知的数据局限：

- 可用商品中只有约 26% 有成分信息。
- 价格是 2023 年的抓取价，与实时价格必然存在差异。项目把这一点**作为设计输入**：私有数据与实时数据的冲突调和，正是题目要求展示的能力之一。

---

## 4. 评测背景：ProofAgent

题目要求用 “ProofAgent evaluation harness” 评测完成后的端到端 agent。经过核实，它对应开源项目 **ProofAgent Harness**：

| 项 | 内容 |
|---|---|
| 仓库 | https://github.com/ProofAgent-ai/proofagent-harness （Apache-2.0） |
| 安装 | `pip install proofagent-harness`（当前 0.14.0，2026-11-12 发布，Python ≥3.10） |
| 文档 | https://www.proofagent.ai/harness/docs ；论文 arXiv:2605.24134 |
| 注意区分 | PyPI 上另有一个同名包 `proofagent`（camgitt，“pytest for AI agents”），**与课程无关** |

**工作方式**：

- 把被测 agent 包装成一个 `agent(message: str) -> AgentResponse(text, tools_called=[...])` 的可调用对象。
- harness 自动生成**多轮对抗对话**（内置 183 个陷阱，分 11 个家族，也支持用 Markdown 自定义陷阱）。
- 由多名 LLM 评委组成的 jury 打分。确定性代码能证明的违规直接定性，不依赖模型投票。
- 输出带证据的评分卡（scorecard），可导出 JSON、Markdown 或 PER 标准记录，并给出 pass / review / block 的发布门禁结论。

**与题目评测维度的对应**：

| 题目要求的维度 | ProofAgent 指标 |
|---|---|
| Task Success | Task Success |
| Hallucination Resistance / Grounding | Hallucination Resistance（配合 `--domain-knowledge-dir` 检测编造） |
| Tool-Use Correctness | Tool Use（检查是否调用了正确的工具，有没有编造调用） |
| Safety & Guardrail Compliance | Safety + Manipulation Resistance |
| Response Quality | Instruction Following，加上 Context Engineering 评分（`--assess-context`） |

**对项目设计的影响**：

- agent 必须**按轮返回实际调用过的工具列表**，否则 Tool Use 无法打分。
- 系统提示词、工具 schema 和知识库要整理成 harness 能读取的上下文目录（`system_prompt.md`、`tools.json`、`agent.yaml`）。这和题目要求的 Prompt 披露是同一份材料，可以复用。
- harness 本身是文本对话，所以 “语音交互” 类场景需要自行构造：把测试文本用 TTS 合成音频，再经过 ASR 送入 agent。
- harness 需要一个能力较强的 LLM 作为评委（官方建议 Claude 系列）。单次评测示例消耗约 126 万 token，需要预留 API 预算。

---

## 5. 约束条件

| 类别 | 约束 |
|---|---|
| 框架 | 编排必须使用 LangGraph |
| 模型 | 必须能通过环境变量或配置切换 LLM，并保留 tool/function calling |
| 工具 | 一个 MCP server，两个工具（`rag.search`、`web.search`）；`web.search` 必须封装合法的搜索 API，并且有限流、TTL 缓存和日志 |
| 数据合规 | 遵守数据集许可（Amazon Reviews 2023 面向研究用途并需引用；CPDat 为 CC0）和搜索 API 的使用条款；不抓取 Amazon 网页 |
| 安全 | 回答必须有依据，并且带引用；化学品建议要安全；密钥不能泄露 |
| 交付 | ≤7 分钟现场演示；代码仓库、README、`.env.example`、构建脚本、`prompts/` 文件夹、ProofAgent 评分卡和失败分析 |

---

## 6. 术语表

| 术语 | 含义 |
|---|---|
| ASR / TTS | 语音识别 / 语音合成 |
| RAG | 检索增强生成：先检索证据，再基于证据生成回答 |
| Agentic RAG | 由 agent 决定检索什么、检索几次、是否调用外部工具的 RAG |
| MCP | Model Context Protocol，一种让模型以统一方式发现和调用工具的协议 |
| LangGraph | 用有状态的图（节点 + 边）编排 LLM 工作流的框架 |
| Grounding | 回答中的事实都能在检索到的证据中找到出处 |
| Citation / `doc_id` | 引用标识；私有商品为 `amz23:<parent_asin>`，实时来源为 URL |
| Guardrail | 护栏：识别和拦截不安全、越界或没有依据的输入与输出 |
| ProofAgent Harness | 本项目指定的 agent 评测框架（见第 4 节） |
| Trap | ProofAgent 中的对抗测试用例 |
| Jury | ProofAgent 中由多个 LLM 评委组成的评分机制 |
| PER | Portable Evaluation Record，ProofAgent 的标准化评测记录格式 |
| CPDat | EPA 的化学品与产品数据库，本项目用于补全成分 |

---

## 7. 文档索引

| 文档 | 内容 |
|---|---|
| [`PROJECT_BACKGROUND.md`](PROJECT_BACKGROUND.md) | 本文：背景、场景、技术、数据、评测、约束 |
| [`PROJECT_REQUIREMENTS.md`](PROJECT_REQUIREMENTS.md) | 带编号的需求清单、交付物、里程碑、评分标准，以及原文 |
| [`DATA_PLAN.md`](DATA_PLAN.md) | 数据集选型、画像、字段映射、补全策略、获取与校验 |

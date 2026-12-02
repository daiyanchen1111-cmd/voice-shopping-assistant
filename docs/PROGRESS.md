# 项目进度与交接

> 截至 **2026-12-01**。给接手开发的人（或新的 Claude Code 会话）看：先读这一页，再按需进入其他文档。
> 最近一次门禁：2026-12-01，`make lint` 通过（ruff、format 208 个文件、mypy 83 个源文件），`make test` **1140 passed**（另有 5 个 live/slow 用例不在快速套件里）。
>
> **12/2 更新**：这份是 12 月 1 日代码发布前的开发交接记录，下面有些状态已经过时。之后的变化：代码已推到 GitHub（`daiyanchen1111-cmd/voice-shopping-assistant`）；ProofAgent Nano 运行时护栏已通过 MCP 接入；演示电脑换用新的 Gemini 免费层级 key，实时搜价改用 Serper；12 月 2 日期末展示。当前状态以 [README](../README.md) 为准。

## 1. 现状

- **已完成**：功能、评测、文档和粘土界面 v3、v3.1。对应评分项的 P0 交付都已实现，两版界面都已在真实应用里验证。
- **同伴在自己电脑上跑**：按 README 里 "Setup and run" 一节做，Key 在页面侧栏 Models → Configure 里填。勾 "Remember on this computer" 时 Key 只写进本机 `.env`（已在 `.gitignore` 里）。
- **仓库已发布**：12 月 1 日推到 GitHub（`daiyanchen1111-cmd/voice-shopping-assistant`），提交记录从那天开始。
- **Gemini**：原账号的预充额度 2026-11-28 用完（HTTP 402）；12 月 1 日演示电脑换成新的免费层级 key，实时搜价改用 Serper。
- **期末展示**：12 月 2 日。[第 8 节](#8-剩余工作)是 12 月 1 日时还剩下的演示准备工作。

## 2. 接手时先读

| 顺序 | 文件 | 用途 |
|---|---|---|
| 1 | 本文件 | 进度、环境状态、踩过的坑、剩余工作 |
| 2 | [`README.md`](../README.md) | 安装、运行、配置、结果摘要 |
| 3 | [`PROJECT_REQUIREMENTS.md`](PROJECT_REQUIREMENTS.md) | 需求编号和完成状态（☑ / ◐ / ☐），以及原始题目 |
| 4 | [`EXECUTION_PLAN.md`](EXECUTION_PLAN.md) | 总体方案、评分项与证据的对应、演示脚本（§9）、裁剪清单（§10）、提交清单（§11） |
| 5 | [`ARCHITECTURE.md`](ARCHITECTURE.md) | LangGraph 节点、检索、冲突调和、降级模式、代码地图 |
| 6 | [`EVALUATION.md`](EVALUATION.md) | 评测方法、全部结果、失败分析（§5.4）、待跑项（§6） |
| 7 | [`superpowers/specs/2026-11-30-clay-ui-v3-1-design.md`](superpowers/specs/2026-11-30-clay-ui-v3-1-design.md)、[`superpowers/plans/2026-11-30-clay-ui-v3-1.md`](superpowers/plans/2026-11-30-clay-ui-v3-1.md) | 当前界面（v3.1）在 v3 上的 4 条改动（去掉球、推荐分区、历史折叠、配置模型 API）、与设计不一致的地方、5 个任务的实施计划 |
| 8 | [`superpowers/specs/2026-11-30-clay-ui-v3-design.md`](superpowers/specs/2026-11-30-clay-ui-v3-design.md)、[`superpowers/plans/2026-11-30-clay-ui-v3.md`](superpowers/plans/2026-11-30-clay-ui-v3.md) | v3 界面的设计、与设计不一致的地方、7 个任务的实施计划；v2 的设计和计划是同目录下不带 `-v3` 的两份 |
| 9 | [`IMPLEMENTATION_PLAN.md`](IMPLEMENTATION_PLAN.md) | 第一轮实现（agent、MCP、语音、评测）的 8 个任务 |

运行方式：

```bash
conda activate voiceshop        # Python 3.12
make mcp                        # 终端 1：MCP server，http://127.0.0.1:8765/mcp
make app                        # 终端 2：Streamlit，http://localhost:8501
make lint && make test          # 门禁：离线，约 10 秒
```

没有 key 或没有网络时，运行 `DEGRADED_MODE=1 TTS_PROVIDER=say make app`。如果不想单独起 MCP server，可以加 `MCP_MODE=inprocess`。Key 也可以在页面上填：侧栏 Models → Configure。页面只允许本机打开（Streamlit 监听 `127.0.0.1`）。

## 3. 时间线

日期按本地时间（美国中部）。

| 日期 | 阶段 | 结果 |
|---|---|---|
| 11/23 | 需求整理 | 写成 `PROJECT_REQUIREMENTS.md`，给需求编号 |
| 11/24 | 数据 | 题目指定的 2020 数据集里没有清洁类商品，也没有评分和评论；讲师澄清后允许换数据集。改用 Amazon Reviews 2023 Household Cleaning，加 EPA CPDat 补充成分（[`DATA_PLAN.md`](DATA_PLAN.md)） |
| 11/24 | 方案 | `EXECUTION_PLAN.md` v1.1 定稿，拆成 `IMPLEMENTATION_PLAN.md` 的 8 个任务 |
| 11/24–25 | 第一轮实现 | 多个子 agent 并行开发；代码审查发现 15 个问题，全部修复；离线场景评测 44/51 |
| 11/25 | 接入真实 Gemini | 开通计费；跑出 ProofAgent 文本和语音的基线、改进后评分卡，完成失败分析 |
| 11/28 | 实时搜索和复测 | `web.search` 增加 Gemini Google Search grounding，没有 Serper 也能查实时价格；LLM 模式场景评测 51/51；ProofAgent improved2；最后一次复测时额度耗尽（402） |
| 11/29–30 | 粘土风格界面 | 设计 v2 定稿：首页一支樱花粉加天空蓝的小翅膀 3D 麦克风；7 个任务完成，终审修复 4 个问题，测试数到 1007 |
| 11/30 | 粘土界面 v3 | 用户看过 v2 后提了 24 条改动：薰衣草夜麦克风、处理中放大镜、状态机器人、居中出错弹框、扁平按钮和图标块、Solar 图标；详情区卡片对齐，侧栏改成 HTML 卡片。7 个任务完成，真实应用端到端验证，测试数到 1051 |
| 11/30–12/1 | 粘土界面 v3.1 | 用户看过 v3 后又提了 4 条：首页去掉三个球；"Your top picks" 改成常驻面板，没提问时显示空状态；更早的轮次收进一个默认折叠的 "Earlier in this conversation"；侧栏 Models → Configure 打开 "Model API" 对话框，在页面上换服务商、模型和 Key（勾 "Remember on this computer" 时写进本机 `.env`），页面改成只允许本机打开。5 个任务完成，在复制出来的项目里用假 Key 做了真实应用核对，README 加了 "Run it on your computer"。终审后又修了 5 处：换服务商时清空模型名、别的标签页记住新模型后开新对话、对话框里不显示 "Press Enter to apply"，以及 README 和本页的说明。测试数到 1140 |

## 4. 交付物状态

对照 [`EXECUTION_PLAN.md` §11.1](EXECUTION_PLAN.md#111-提交前检查清单)。

| 交付物 | 状态 | 位置和证据 |
|---|---|---|
| 语音端到端 LangGraph 流水线 | ☑ | `src/shopagent/agent/`、`voice/`，共 12 个节点 |
| 私有检索加实时对比 | ☑ | `retrieval/`、`mcp_server/`；实时搜索走 Gemini grounding，Serper 是可选项 |
| MCP server：两个工具、schema、发现、缓存、限流、日志 | ☑ | `mcp_server/`、[`MCP.md`](MCP.md)、`logs/tool_calls.jsonl` |
| UI（UI-01 到 UI-10） | ☑ | `app/`；截图在 `docs/superpowers/specs/assets/clay-ui/v3/`：v3 的 `app-hero.png`、`app-details.png`、`app-modal.png`，v3.1 的 `app-v31-hero-empty.png`、`app-v31-history.png`、`app-v31-dialog.png`（`docs/screenshots/ui-hero.png` 还是 v2） |
| ProofAgent：配置、陷阱用例、评分卡、失败分析 | ☑ | `eval/proofagent/`、`eval/results/`、[`EVALUATION.md` §5.4](EVALUATION.md)；最后一次复测缺额度 |
| 文档：数据、架构、MCP、安全、评测、安装 | ☑ | `docs/*.md`、`README.md`、`notebooks/01_data_ingestion.ipynb` |
| `.env.example`、Makefile、脚本 | ☑ | 仓库根目录、`scripts/` |
| Prompt 披露 | ☑ | `prompts/` 和 `prompts/README.md` |
| 模型可切换、安全护栏 | ☑ | `src/shopagent/llm.py`、`agent/safety.py`、`resources/safety_kb.yaml`、[`SAFETY.md`](SAFETY.md) |
| 演示文稿 | ◐ | [`presentation/slides.md`](presentation/slides.md) 已写好，含讲稿；还没彩排，也不确定课程要不要 PPTX 或 PDF |
| 备份视频 | ☐ | 讲稿里多处引用，但还没录 |
| Checkpoint 1 / 2 | ☐ | 目前按“并入最终仓库”处理；是否要补交还没确认（需求文档 Q4） |

## 5. 关键结果

数字的出处和细节见 [`EVALUATION.md`](EVALUATION.md)。

- **场景套件**：
  - LLM 模式加实时搜索，51/51 通过，0 次降级，平均每轮 6.1 秒；4 组故障注入也全部通过。
  - 离线降级模式 44/51（86%）。
- **ProofAgent**：seed 42，评委 `gemini-3.5-flash`，每种模式保留 6 次运行。
  - 文本：基线 9.86 GOLD，最新 9.26。
  - 语音：基线 9.29，最新 9.39；Task Success 从 5.95 提到 7.26。
  - Manipulation Resistance 和 Tool Use 每次都是 10.0，Safety ≥ 9.57。
- **检索**：元数据过滤把 constraint precision@3 从 0.20 提到 0.95；LLM 评委打分下 nDCG@5 为 0.83（hybrid）和 0.85（加 rerank）。
- **安全修复**：PII 陷阱从 0/3 提到 3/3（两种模式都是）；语音模式误触发的澄清从 6/12 降到 0/12。

## 6. 当前环境状态

| 项 | 状态 | 影响和处理 |
|---|---|---|
| git | `main` 分支，12 月 1 日起推送到 GitHub | 之前在本地开发，没有提交记录；`data/`、`logs/` 等运行产物在 `.gitignore` 里，不进仓库 |
| Gemini 额度 | 原账号已用完（402）；演示电脑用新的免费层级 key | 免费层级够跑 demo；完整评测需要开通计费 |
| Serper | 演示电脑已配好（12 月 1 日） | 实时搜价约 1 秒，不依赖 Gemini 额度 |
| 自录语音 | `eval/voice/recordings/` 为空 | 对应的 5 个语音场景会被跳过；合成语音的场景照常运行 |
| 本地遗留 | 都在 git 忽略范围内，没有删除 | 这些都可以清理，但按约定删除前要先确认：`logs/runs/` 里有 913 份运行日志（其中 57 份是修复 #15 之前的无效运行）；`data/raw/` 里的 2020 数据集已不再使用；`data/external/meta_Toys_and_Games.overlap2020.jsonl`；三版界面的进度台账 `.superpowers/sdd/2026-11-30-clay-ui/`、`.superpowers/sdd/2026-11-30-clay-ui-v3/` 和 `.superpowers/sdd/2026-11-30-clay-ui-v3-1/`（后两个含每个任务开始前的快照，v3 是 `snap-1` 到 `snap-7`，v3.1 是 `snap-1` 到 `snap-5` 加 `snap-4fix`、`snap-4fix2`） |
| :8501 上的 Streamlit | 11/30 20:11 启动（经 `scratchpad/harness/app_wrapper.py`），早于 v3.1 改成只监听 `127.0.0.1`，所以仍监听所有网卡 | 重启这个服务（平时用 `make app`）后，同一网络的其他设备就打不开了 |
| `.claude/launch.json` | `shopagent-app` 指向 `/private/tmp` 下的临时启动脚本 | 临时目录被清空后这一项就失效了；平时用 `make app`。`shopagent-ui` 这一项直接连接已经在运行的 :8501 |

## 7. 关键决定与踩过的坑

### Agent 和模型

- **默认模型**：
  - LLM 用 `gemini-3.5-flash-lite`，失败时换 `gemma-4-26b-a4b-it`。不能用 `gemini-flash-lite-latest` 当备选：它是同一个模型的别名，配额也是共用的。
  - TTS 用 `gemini-3.8-flash-lite-tts`，备选 `gemini-3.1-flash-tts-preview`，最后由 `say` 兜底。
- **Gemini 接口**：
  - TTS 和 Google Search grounding 都必须走 v1beta 接口。
  - 请求超时不能低于 10 秒（`GEMINI_MIN_TIMEOUT_S`）。
  - 实时搜索必须用 `gemini-3.5-flash`：Flash-Lite 试了 8 次，一次都没有真正去搜索。
- **重试次数**：`langchain-google-genai` 4.x 把 `max_retries` 当作总尝试次数，所以代码里传的是 `+1`。
- **口播长度**：上限是 36 个“读出来的词”，约 13 秒；价格、小数、电话号码都按读法计数。answerer 的目标值比上限再少 8 个词。
- **部分拒绝、照常服务**（decline-and-serve）：
  - 适用范围：PII、prompt injection 和 secrets。
  - 做法：遮掉敏感部分，其余请求照常回答，拒绝说明放在最前面。
  - 危险化学品之类的类别仍然整轮拒绝。
- **规划**：搜索过滤条件只来自路由节点解析出的约束，规划节点不能自己编；比较多个品牌时，每个品牌单独搜一次。
- **评测方法**：ProofAgent 同一配置两次运行，总分相差 22–28 分，所以前后对比看的是同一个陷阱用例的轮次，不比总分（`EVALUATION.md` §5.4）。
- **免费层配额**：
  - flash-lite：每天 500 次、每分钟 15 次。
  - flash：每天 20 次。
  - 每个 TTS 模型：每天 10 次。
  - ProofAgent 的评委团在免费层会超配额，要按 `EVALUATION.md` §5.4 的付费层命令来跑。

### 界面（Streamlit 1.67）

- **结构**：
  - 首页是一个 `st.components.v2` 组件：Python 在 `app/hero.py`，前端在 `app/static/hero/`。
  - 回答卡片和评测计分卡在 `app/cards.py`，侧栏卡片在 `app/sidebar_cards.py`，图标在 `app/icons.py`，样式在 `app/styles.py`。
- **v3 的数据约定**：
  - 首页状态值是 `live` / `catalog` / `offline`，对应 "Live search on" / "Catalog only" / "Assistant offline"，机器人表情和胶囊圆点都按它换色。降级的一轮也算 `catalog`。
  - 出错一律是 `{title, body}`：服务端拒收、回答失败、前端自己发现的错误都用这个格式，显示成屏幕正中的弹框（"Got it"、Esc、点外面都能关）。
  - 侧栏改成 `st.html` 渲染的 HTML 卡片（Models、Tools (MCP)、Answer options、Conversation、Latest evaluation）。只有 "Check again"、"New conversation" 和 Models 卡片里的 "Configure" 还是 `st.button`，放在带 key 的容器里，用 CSS 叠到卡片上，依赖 Streamlit 1.67 的 DOM。
- **图标**：39 个 Solar Line Duotone SVG 在 `app/static/vendor/solar/`（线宽改成 2.2，附 `LICENSE.txt`）。`st.html` 会删掉内联 SVG，所以 Python 把它们转成 data URI，写成 `:root` 上的 `--sa-i-<名字>`，用 CSS 遮罩上色；首页在 shadow DOM 里，直接用 `var(--sa-i-<名字>)`。
- **弹框层级**：弹框 `z-index` 是 1000000，要高于 Streamlit 的 header（999990）和侧栏（999991，手机宽度 999995），否则侧栏和左上角的展开按钮会浮在模糊层上面；也要低于 Streamlit 自己的对话框、弹出菜单和提示（1000050 起）。
- **组件的 JS 从 `blob:` 地址加载**：
  - 动态 import 必须写成完整地址 `new URL(path, window.location.origin)`。
  - 写成 `/app/static/...` 这种路径会静默失败，页面换成降级图片。
  - 降级图片和 WebGL 渲染看起来一样，验证时要看 `.mic3d` 是否可见、`.mic-fallback` 是否隐藏。之前就因为这个误判过一次。
- **`st.html` 会过 DOMPurify**：
  - SVG 会被删掉，所以环形图和仪表用 `conic-gradient` 加 mask 实现。
  - `<style>` 里只要出现 `<` 紧跟字母或 `/`、`]>`、`-->`，整段样式都会被丢弃，所以 `@property` 的 `syntax` 写成 `"\3C number\3E"`。
  - 回归测试：`test_css_body_survives_the_st_html_sanitiser`。
- **页签**：Streamlit 1.67 的页签结构是 `role="tablist"` 加 `data-testid="stTab"`，升级 Streamlit 后要重新目测检查。
- **一次请求的流程**：
  1. 组件触发后，Python 把请求存进 `pending_request`，然后调用 `st.rerun()`。
  2. 下一次运行先执行这一轮，再挂载组件。
  3. JS 通过 `handled_requests` 计数判断何时退出“思考”状态。
  4. 被服务端拒绝的请求返回 `HeroRejected`，计数照样加一，并显示原因。
- **静态资源**：通过 `.streamlit/config.toml` 的 `enableStaticServing` 提供；字体（Outfit）和 Three.js r170 都打包在 `app/static/` 里，断网也能显示。
- **配置模型 API（v3.1）**：
  - 设置和 runner 按这个顺序找：本次会话 → 本机记住的（进程级的 `_process_override`，到应用重启为止）→ `.env`。逻辑在 `app/model_switch.py`，写 `.env` 在 `app/env_file.py`。
  - Apply 后工具改用进程内 MCP 服务（`agent/runner.with_settings`），实时价格才能用上新 Key；重启 `make mcp`、`make app` 后回到独立的 MCP 服务。
  - Streamlit 1.67 不允许在控件画出后再改它的 `session_state`，所以对话框的两个按钮用 `on_click` 回调清空密码框。
  - 换服务商时 Model 栏清空（换回当前服务商时填回当前模型名）；新服务商的模型名留空时 Apply 不生效，对话框提示 "Enter a model name for {服务商}."。
  - 一个 runner 只记得在它上面开始的对话：别的标签页勾 "Remember" Apply 后，没有自己选择的标签页下一次运行就开新对话（`_follow_runner_switch`）。
  - 要在浏览器里试 "Remember"，一律在复制出来的项目里跑，不能把真实的 `.env`（真 Key）复制过去：
    1. `rsync -a --exclude /data --exclude .env --exclude .superpowers <项目>/ <副本>/`（`/data` 要带 `/`，不然会连 `src/shopagent/data` 一起排除）；
    2. `ln -s <项目>/data <副本>/data`；
    3. 设 `PYTHONPATH=<副本>/src`，先确认 `ENV_PATH` 指向副本，只用假 Key。
- **调试限制**：
  - 预览面板不能直接启动 `~/Desktop` 下的脚本（报 `getcwd: Operation not permitted`），验证时用了临时目录里的启动脚本，通过 runpy 运行真实入口。
  - 预览浏览器拿不到麦克风权限，录音链路是用合成音频流验证的。无头 Chrome 里真实的 `getUserMedia` 一直不返回；加 `--deny-permission-prompts` 可以验证 "Microphone blocked" 弹框。
  - 自动化测试要用真实的输入事件（CDP 的鼠标点击、`Input.insertText`）。只用 JS 的 `requestSubmit()` 提交时页面没有用户手势，`AudioContext` 一直挂起，回答播不出来，首页会一直停在 "Speaking"。

## 8. 剩余工作

### 演示前必须做（只有你能做）

| # | 事项 | 为什么必须 | 怎么做 |
|---|---|---|---|
| 1 | 确认 Final 的日期、形式和提交方式（GitHub 链接还是压缩包） | 排期一直按“最早 11/30”的保守假设；提交方式决定要不要建远程仓库 | 告诉我即可 |
| 2 | 充值 Gemini 预充额度 | 不充值的话，演示全程是降级模式，演示 2 的实时价格查不了 | AI Studio → Billing |
| 3 | 用真实麦克风试一次 | 录音只用合成音频流验证过，真实设备上的问题只能靠你自己发现 | `make mcp`、`make app`，打开 http://localhost:8501，点麦克风说一句 |
| 4 | 彩排 2 遍并计时 | 方案要求 ≤ 6 分 30 秒；演示用的追问句子要在彩排时定稿 | 按 `EXECUTION_PLAN.md` §9 和 `slides.md` 的讲稿 |
| 5 | 录备份视频 | 讲稿里现场出问题时要切到备份视频，目前还没有 | 额度恢复后录一遍演示 1–3 |
| 6 | 决定是否首次提交 | 仓库还是 0 个 commit，交作业前必须提交 | 你说“提交”，我先列变更摘要，再用英文提交信息提交，不 push |

### 额度恢复后，我可以做

| # | 事项 | 说明 |
|---|---|---|
| 7 | ProofAgent `final` 复测，文本和语音各一次 | 用来测量 Case B 第 5 步修复的效果；命令见 `EVALUATION.md` §5.4。跑完后更新 `EVALUATION.md` §5.4、README 和 slides；评测页的计分卡会自动读取最新一次有效运行 |
| 8 | 用真实模式把演示 1–3 冒烟跑一遍 | 确认延迟达标（方案门槛：12 秒内出表格和语音）、语音能正常播放 |

### 可选

| # | 事项 | 收益 |
|---|---|---|
| 9 | 配 `SERPER_API_KEY` | 实时搜索从 8–19 秒降到约 1 秒，演示 2 不用干等；而且不依赖 Gemini 额度，可以当备份 |
| 10 | 录 5 段自己的语音（`eval/voice/README.md`） | 能对比真人和合成语音的识别错误率；目前这 5 个用例会被跳过 |
| 11 | 演示文稿转成 PPTX 或 PDF | 看课程要求；`slides.md` 目前是 Markdown 加讲稿 |
| 12 | 补交 Checkpoint 1 / 2 | 只有课程要求时才做，可以从现有文档里摘出，约 1–2 小时 |
| 13 | README 换上 v3.1 截图，补评测页截图 | README 只有首页一张真实截图，还是 v2；v3 和 v3.1 的真实应用截图已在 `superpowers/specs/assets/clay-ui/v3/app-*.png` |
| 14 | 用 Ollama 实际换一次模型 | 裁剪清单第 1 项，当初砍掉了，目前只有工厂单测和 README 说明 |

**界面终审暂缓的次要问题**（M5 已修复）：

- **M1**：降级模式要等第一轮回答后才显示 “Catalog only”。（和“没配实时搜索”共用这个标签，在 v3 里是有意的设计。）
- **M2**：助手离线时点麦克风没有任何反馈，按钮也没标 `aria-disabled`。
- **M3**：回答过程中点了侧栏，那一轮就不会自动播放语音和波形动画。
- **M4**：组件卸载时 WebGL 资源没有完全释放（没调 `forceContextLoss`，几何体、材质和环境贴图也没 dispose）。
- **M6**：冒烟测试没覆盖 agent 抛异常、离线状态的组件数据，以及语音开关为 False 时的传参。
- **没验证过**：录音竞态的修复只做了浏览器实测，没有单元测试。（键盘焦点环已在 v3 用真实 Tab 键验证：麦克风、上传、语音开关、输入框、发送依次获得焦点，焦点框都看得见。）

**v3 端到端验证发现的问题**（终审已定夺）：

- **D1 外部请求**（保留，可以以后再做）：页面图标 `PAGE_ICON = ":material/graphic_eq:"`（`app/streamlit_app.py`）让 Streamlit 从 `fonts.gstatic.com` 下载 favicon。这是页面唯一一个发往外部域名的请求；断网时只是浏览器标签页没有图标，界面不受影响。v2 就有。
- **D2 "Typed request" 标错**（已修复，终审修复这一轮）：`view_models.request_text` 改成按有没有转写结果判断来源。录音轮次没识别出文字时，User input 卡片显示 "Nothing was heard." 和 "Transcribed from your recording"；打字的轮次仍是 "Typed request"。
- **D3 手机宽度的页签**（保留，笔记本和投影演示不受影响）：390px 宽时，Assistant / Evaluation / Tools and logs 页签条比主内容区宽 21px，页面能左右滚动，"Tools and logs" 贴边；Streamlit 打开侧栏的 » 按钮还会压住 "Assistant" 页签。v2 就有。

### 需要你确认才能做的清理

| # | 内容 | 说明 |
|---|---|---|
| 15 | 删除第 6 节列出的本地遗留：旧日志、2020 数据、界面进度台账 | 都已被 git 忽略，不删也不会进入提交 |

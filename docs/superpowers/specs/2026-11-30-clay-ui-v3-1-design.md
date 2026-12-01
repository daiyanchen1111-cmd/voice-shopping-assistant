# 粘土界面 v3.1：去掉球、推荐分区、历史折叠、配置模型 API

日期：2026-11-30 · 状态：已实现（2026-11-30） · 上一版：`2026-11-30-clay-ui-v3-design.md`（v3，已实现）

样稿：
- `assets/clay-ui/v3/v31-hero-empty.png`：还没提问时的首页；
- `assets/clay-ui/v3/v31-hero-picks.png`：有结果时的首页；
- `assets/clay-ui/v3/v31-history-api.png`：历史折叠条，配置入口和对话框。
- 可交互稿：`assets/clay-ui/mockup-v3.html` 的 `?view=hero`、`?view=hero&empty`、`?view=v31`。
- 真实应用截图（1440×900 页面）：`assets/clay-ui/v3/` 下的 `app-v31-hero-empty.png`（还没提问、没有 Key，侧栏收起）、`app-v31-dialog.png`（对话框，填了假 Key）；`app-v31-history.png` 是历史折叠条，上面是折叠时，下面是点开后。

## 目的

用户看过 v3 真实界面后又提了 4 条：
1. 加一个配置大模型 API 的入口；
2. 去掉首页的几个球；
3. "Your top picks" 在出结果之前也要是一个分区；
4. "Earlier in this conversation" 即使只有短句也要折叠，点开才显示。

主要动机：项目会放到 GitHub 上，同伴在自己电脑上拉下代码，在页面上填入自己的 API Key，整个 agent（理解、检索规划、回答、审校、朗读、实时价格）就能跑起来，不用手改配置文件。演示时额度用完，也能在页面上换一个 Key。

- **目标**：4 条全部落地，风格和 v3 一致。
- **不做**：
  - 测试 Key 是否可用（点 Apply 时不调 API，避免花额度）；
  - 在页面上完成首次数据准备（`make data`、`make preprocess index` 要下载和构建好几 GB 的数据，仍在终端跑一次，README 写清楚）；
  - 让局域网里的其他设备打开这个页面；
  - 改 Evaluation、Tools and logs 页签。
- **反目标**：
  - Key 出现在页面、日志、报错信息里，或出现在 `.env` 以外的任何文件里；
  - Key 被提交到 GitHub；
  - 同一个 Wi-Fi 下的别人打开页面、改写这台电脑的 Key；
  - 填了 Key 后，实时价格仍然用旧 Key 或查不了；
  - 换了模型后，助手还拿旧对话的上下文回答，和页面显示的历史对不上；
  - 首页还没提问时右边一片空白；
  - 历史对话默认展开、占满屏幕。

## 方案

| 条目 | 做法 | 没选的 |
|---|---|---|
| 1 Key 存哪 | **勾选 "Remember on this computer"（默认勾上）时写进本机 `.env`；不勾时只在本次会话的内存里**（用户选定"记住"） | 只在会话里：同伴每次刷新、重启都要重新粘贴 |
| 1 实时价格 | **点 Apply 后改用应用进程内的工具服务（同一套 MCP 服务代码，走内存传输），读新 Key** | 继续连单独的 `make mcp` 进程：它只在启动时读 `.env`，要重启才拿到新 Key |
| 1 谁能打开页面 | **只允许本机（Streamlit 监听 `127.0.0.1`）** | 保持默认的所有网卡：页面能写 Key，局域网里的人也能改 |
| 1 入口 | **侧栏 Models 卡片底部的 "Configure" 按钮，打开 `st.dialog` 对话框** | 侧栏里常驻一张表单：太占地方，侧栏默认收起也看不到 |
| 4 折叠 | **整段历史用一个原生 `<details>` 元素，由 `st.html` 渲染** | `st.expander`：不能嵌套，只能用 Material 图标，和 v3 卡片风格不一致 |

## 设计

### 2. 去掉球

- 删掉首页的淡紫、金色、粉色三个球。
- 黄色色块上的白色"鹅卵石"和舞台下方的光晕保留，用户的截图没圈它们。

### 3. 推荐分区

- 右侧 "Your top picks" 改成一个面板：
  - 浅灰底 `#F6F7F8`，圆角 30px，内边距 22px 18px 18px，加一圈很淡的内描边；
  - 标题下面一行 13px 灰字 "Top 3 from the catalog"，和标题上下排；
  - 推荐行改成白底，原来的内凸粘土底不再需要。
- **任何时候都显示这个面板**：
  - 有推荐：面板里是 3 行推荐，和 v3 相同；
  - 没有推荐：一个 40px 薄荷色购物车图标块，加一句 "Ask for a product and your top 3 show up here."，下面 3 行灰色虚线占位（灰色名次圆点和两段灰条）。
- 购物车图标用 Solar `cart-large-2`，按 v3 的方式打包，名字为 `cart`。
- 两档窄屏照 v3 的排列，面板跟着推荐列表走。

### 4. 历史折叠

- 原来是一个 "Earlier in this conversation" 小标题，下面每轮一个 `st.expander`。改成一整块折叠条：
  - 折叠时只有一行：沙色 30px 图标块（`history`），文字 "Earlier in this conversation"，灰色轮数（"1 turn" / "2 turns"），右侧一个向下箭头（`expand`）；
  - 点开后，同一张白卡里按新到旧列出每一轮：
    - 一行 "Turn N" 加问题（粗体）；
    - 助手说的话；
    - 前三推荐的紧凑列表：扁平名次圆点、商品名（单行省略）、价格。
- 用原生 `<details>`/`<summary>`，不需要 JavaScript。
  - 每次页面重跑都回到折叠状态，正好满足"默认折叠"。
- 所有文字照常转义。
- 没有更早的轮次时，整块不显示。
- 历史图标用 Solar `history`，按 v3 的方式打包。

### 1. 配置模型 API

- **入口**：
  - 侧栏 Models 卡片底部加一行，左边是当前来源，右边是 "Configure" 按钮（文字按钮，前面带 `settings` 图标）。
  - 来源有三种文字："Key from .env"、"Key saved on this computer"、"Key for this session"。
  - 首次打开、还没有任何 Key 时，Models 卡片显示 "Rule-based mode"。首页状态胶囊下方加一行小提示 "Add your API key in the sidebar → Models → Configure"，有 Key 后消失。
- **对话框**（`st.dialog`，标题 "Model API"，说明 "Choose the model the assistant answers with."）：
  - Provider：下拉框，4 项，名称和取值对应如下：
    - "Google Gemini" → `google_genai`
    - "OpenAI" → `openai`
    - "Anthropic" → `anthropic`
    - "Ollama (local)" → `ollama`
  - Model：文本框，默认填当前模型名。
  - API key：密码框，占位文字 "Leave empty to keep the current key"；选 Ollama 时这一项隐藏。
  - "Google API key (voice and live prices)"：密码框，只在服务商不是 Google Gemini 时出现，可不填。
    - 不填时，朗读退回 macOS `say`，实时价格查不了（有 `SERPER_API_KEY` 时仍可用）。
  - 勾选框 "Remember on this computer"，默认勾上。
  - 提示（绿色小卡，按勾选状态二选一）：
    - 勾上："Saved to the .env file on this computer, which is never uploaded to GitHub. Applying starts a new conversation."
    - 不勾："Used for this browser session only and never saved. Applying starts a new conversation."
  - 按钮：
    - "Use .env settings"：清掉本次会话的设置，回到 `.env`；
    - "Apply"：扁平深色按钮。
- **点 Apply 后**：
  1. 在原有设置上换掉服务商、模型和对应服务商的 Key（还有可选的 Google Key），关闭 `DEGRADED_MODE`，得到新设置。
  2. 用新设置建一个新的 runner：
     - 语言模型网关和语音合成按新设置重建；
     - 工具改用应用进程内的工具服务（同一套 MCP 服务代码，走内存传输），它读的是新 Key，所以实时价格也用新 Key；
     - 语音识别和提示词沿用已加载的对象，不重复加载 Whisper。
  3. 开一个新对话：清空轮次，换新的对话 id。原因：对话记忆存在 runner 里，换 runner 后旧上下文就没了。
  4. 勾上 "Remember" 时，把 Key 写进本机 `.env`（规则见下）。这台电脑上之后新打开的页面也直接用新设置，直到应用重启；重启 `make mcp` 和 `make app` 后，两边都从 `.env` 读到新 Key，回到正常的独立 MCP 服务模式。
  5. 不勾时，只有当前这个浏览器会话用新设置。
- Key 留空：沿用当前设置里同一服务商的 Key；没有就按无 Key 处理，走规则模式。
- 首次准备数据还没做（没有检索索引）时，点 Apply 不建 runner，对话框里提示 "Build the catalog first: run make data, then make preprocess index."。
- **写 `.env` 的规则**：
  - 只动这几行：`LLM_PROVIDER`、`LLM_MODEL`，以及填了值的 Key 对应的那一行（`GOOGLE_API_KEY`、`OPENAI_API_KEY`、`ANTHROPIC_API_KEY`）；
  - 其他行和注释原样保留；
  - 已有的行原地改，没有的行追加在末尾；
  - `.env` 不存在时，先从 `.env.example` 复制一份；
  - 先写临时文件再替换，文件权限设为只有本人可读写（600）；
  - `GOOGLE_API_KEY` 优先于 `GEMINI_API_KEY`，所以 Google 的 Key 写进 `GOOGLE_API_KEY`，`GEMINI_API_KEY` 不动；
  - 如果终端里导出了同名环境变量，它会盖过 `.env`，这时在对话框里提示 "An environment variable overrides this key after restart."。
- **安全**：
  - Streamlit 改为只监听 `127.0.0.1`（`.streamlit/config.toml` 的 `[server] address`），同一网络的其他设备打不开这个页面；
  - Key 只出现在本机 `.env` 和进程内存里；
  - 不进日志，不显示在页面上，报错信息经过现有的 `redact`；
  - Apply 后清空密码框，对话框不回显 Key；侧栏只显示来源文字，不显示 Key 的任何一部分；
  - `.env` 已在 `.gitignore` 里，测试确认它不会被纳入提交。
- **Tools and logs 页签**：用进程内工具服务时，地址一栏显示 "in-process (this app)"，工具列表照常通过 `list_tools()` 获取。
- **README**：最前面加一段 "Run it on your computer"，写给同伴的步骤：
  1. 建 conda 环境；
  2. `make setup`；
  3. `make data`、`make preprocess index`（约 10 分钟，只做一次）；
  4. `make mcp`、`make app`；
  5. 打开页面，在侧栏 Models → Configure 填 Key。

## 实现要点（我的决定，可以改）

- **`agent/runner.py`**：新增一个公开函数 `with_settings(base, settings)`，用新设置重建网关和语音合成，工具改用进程内 MCP 服务（`build_server(settings)` + 内存传输），沿用 `base` 的语音识别和提示词，返回新的 `ShopAgentRunner`。
  - 只加不改，现有函数不动。
  - v3 的约束是不改 `agent/**`；这次是用户新提的功能，必须在 agent 一侧加一个入口，否则只能从界面层去碰 runner 的私有函数。
- **`streamlit_app.py`**：
  - `_settings()` 和 `_resolve_runner()` 已经支持从会话状态注入 settings 和 runner，这次复用：不勾 "Remember" 时，Apply 把新设置和新 runner 写进这两个键；"Use .env settings" 删掉它们。
  - 勾 "Remember" 时，另外保存一份进程级的设置和 runner，新会话优先用它，直到应用重启。
  - 冒烟测试本来就靠这两个键注入假 runner，要确认两者不冲突。
- **新模块 `app/env_file.py`**：负责按上面的规则改写 `.env`，路径由参数传入，测试一律用临时目录，绝不碰项目里真实的 `.env`。
- **`.streamlit/config.toml`**：加 `[server] address = "127.0.0.1"`。
- **`sidebar_cards.py` / `components.py`**：Models 卡片加来源行；"Configure" 按钮按 v3 侧栏按钮的方式放进卡片；对话框放进 `components.py` 的 `render_model_dialog`。
- **`cards.py`**：新增 `history_html(turns)`；`render_past_turns` 改为调用它。
- **首页**：`hero.html` 删球，加面板结构和空状态；`hero.css` 加面板样式；`hero.js` 的 `renderPicks` 在没有推荐时显示空状态，不再隐藏标题。
- **图标**：`icons.SOLAR_NAMES` 加 `cart`（`cart-large-2`）、`history`（`history`）、`settings`（`settings`），共 39 个。
  - v3 的测试写死了 36，要跟着改；
  - 设计文档的图标表也要补这 3 行。
- **测试先行**：
  - **首页**：没有球；面板和空状态的结构、文案都在。
  - **历史**：`history_html` 转义问题和回答；轮数单复数正确；默认不带 `open` 属性；没有轮次时返回空字符串。
  - **设置覆盖**：
    - 服务商、模型、Key 正确合并；
    - Key 留空时沿用原 Key；
    - Ollama 不要 Key；
    - `DEGRADED_MODE` 被关掉。
  - **会话**：Apply 后 `with_settings` 被调用，轮次清空，对话 id 变了；"Use .env settings" 恢复成全局 runner。
  - **写 `.env`**（临时目录）：
    - 已有行原地改，缺的行追加；
    - 注释和其他行保留；
    - 没有 `.env` 时从 `.env.example` 复制；
    - 文件权限是 600；
    - 不勾 "Remember" 时不写文件。
  - **配置**：`.streamlit/config.toml` 只监听 `127.0.0.1`；`.gitignore` 包含 `.env`。
  - **工具**：Apply 后 runner 的工具来自进程内 MCP 服务，能列出 `rag.search` 和 `web.search`。
  - **安全**：对话框和侧栏的 HTML、日志里都不出现 Key 原文。
  - **冒烟**：侧栏有 "Configure"，点了不报错。
- **浏览器核对**：
  - 首页空状态和有结果两种情况；
  - 历史折叠和展开；
  - 对话框里换成一个假的 Key 并 Apply：
    - 不勾 "Remember"：侧栏变成 "Key for this session"，再点 "Use .env settings" 恢复；
    - 勾 "Remember"：只在复制出来的临时项目目录里试，确认那里的 `.env` 被正确改写，绝不碰真实的 `.env`。
  - 从局域网另一台设备（或用本机局域网 IP）访问 8501，应当打不开。

## 留给实现时决定

面板和折叠条的具体像素、窄屏下面板的高度、对话框里控件的间距。

## 与设计不一致的地方

实现后在真实页面里核对过（复制出来的项目，假 Key），下面几处和上文不同，或是上文没写到、实现时定下的：

- **推荐区的占位行**：用 1.5px 实线描边，不是上文的"灰色虚线"。样稿和样图都是实线。
- **981–1240px 这一档**：首页在这一档仍固定 720px 高，原样放不下推荐面板。所以面板上移到 top 392px（v3 是 404px），内边距收紧，推荐行和占位行从 54px 改成 44px 高。只改这一档。
- **历史里每一轮显示的内容**：只有 "Turn N" 加问题、助手说的话、前三推荐。v3 每轮展开后的完整带引用回答和 "Voice assistant reply:" 标签不再显示，更早轮次的完整回答在页面上看不到了。
- **历史默认折叠**：有新一轮时，折叠条一定回到折叠状态。页面重跑但历史内容没变时（比如点了侧栏的按钮），已经点开的折叠条可能保持展开，不像上文写的"每次重跑都回到折叠"。
- **Apply 和 "Use .env settings"**：用按钮回调（`on_click`）实现。Streamlit 1.67 不允许在控件画出来以后再改它的 `session_state`，回调在对话框重画之前运行。效果和上文一致：密码框清空，页面刷新。
- **新增的报错文案**：
  - 计划里已经有 "That value can't be saved."：Key 或模型名里有空格、引号、`#`、反斜杠或换行时，不写入；
  - 写 `.env` 失败（权限、磁盘）时："Couldn't write the .env file on this computer."；
  - 其他原因建不起新 runner 时："Couldn't start the assistant with this model: {reason}"。{reason} 先抹掉当前设置、已保存设置和刚填的所有 Key（不管什么格式），再经过 `redact`，日志里也是这段文字。
- **首页 Key 提示的颜色**：用正文色（ink），不是灰色小字。窄一些的布局里这行提示会压到黄色色块上，灰色在那里对比度不到 AA。
- **换服务商时的模型名**：内存里的新设置同时清掉按角色的模型（`ROUTER_MODEL`、`PLANNER_MODEL`、`ANSWER_MODEL`、`CRITIC_MODEL`）和 `LLM_FALLBACK_MODELS`，免得把 Gemini 的模型名发给 OpenAI 或 Anthropic。`.env` 里这几行不动，上文只允许改那几行。
- **勾 "Remember" 时以什么为底**：在已保存的设置上合并（本机记住的设置，没有就是 `.env`），不是在本次会话的设置上：
  - Key 留空时，只有本次会话里填过、和已保存的不同的 Key 会一起写进 `.env`：当前服务商的 Key，以及服务商不是 Google 时的 Google Key；
  - 本次会话里填过的其他服务商的 Key 不会被保存。
- **模型名和服务商**：
  - 换服务商时 Model 栏清空，占位文字 "Model name for this provider"；换回当前服务商时填回当前模型名。模型名只属于一个服务商，不会带到别的服务商。
  - 服务商不变、模型名留空：用当前模型名，保证本次会话和 `.env` 里的一致。
  - 换了服务商、模型名留空：Apply 不生效，对话框里提示 "Enter a model name for {name}."（`{name}` 是服务商的显示名，比如 "Enter a model name for OpenAI."）。会话、本机记住的设置和 `.env` 都不变，填好的 Key 留在框里。
- **别的标签页记住了新模型**：每个会话记下当前对话是在哪个 runner 上开始的。别的标签页勾 "Remember" Apply 后，没有自己选择的会话在下一次运行时开新对话，不再拿新 runner 接着旧对话（新 runner 不记得旧对话）。有自己选择的会话不受影响。
- **对话框里的输入提示**：Streamlit 在文本框下显示的 "Press Enter to apply" 只在对话框里隐藏。按 Enter 只是确认这一栏，只有 Apply 才生效。
- **被换下来的 runner**：关掉它的工具服务（每个进程内工具服务约 113 MB），不然每点一次 Apply 就多占一份。启动时建的默认 runner 不关。
- **侧栏来源文字**："Key saved on this computer" 在默认侧栏宽度（300px）下折成两行，和 "Configure" 并排，行高和单行时一样，看起来不像坏了。
- **环境变量冲突提示**：导出的同名变量不区分大小写；导出的 `GEMINI_API_KEY` 也算盖过 `GOOGLE_API_KEY`。这是为了和 pydantic-settings 读取设置的方式一致。

# 数据方案：私有商品语料

> 对应需求：DATA-01 ~ DATA-07、RAG-01 ~ RAG-03（见 [`PROJECT_REQUIREMENTS.md`](PROJECT_REQUIREMENTS.md)）
> 状态：**已决策：Amazon Reviews 2023 / Health & Household / Household Cleaning 子集**

| 版本 | 日期 | 说明 |
|---|---|---|
| v1 | 2026-11-23 | 调研 Kaggle 2020 数据集，发现缺口，提出 A/B/C 三个方案 |
| v2 | 2026-11-24 | 讲师澄清不限定数据集（需求文档附录 B），定稿为方案 B |
| v3 | 2026-11-24 | 按讲师建议新增成分补全外部源 EPA CPDat v4.0（3.5 节）；新增一键获取脚本和完整性校验（第 5 节） |

---

## 1. 结论

**选定数据集**：[Amazon Reviews 2023](https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023)（McAuley Lab, UCSD）中 Health & Household 品类下的 **Household Cleaning** 子集，商品元数据（meta）和评论（reviews）都用。

| 指标 | 数值 |
|---|---|
| 子集商品数 | 20,998 |
| 可用于 RAG 的高质量商品 | 7,563（同时有标题、数值价格、≥10 条评分、features 或 description） |
| 评论 | 1,221,121 条；可用商品 100% 有评论，80.4% 有 ≥3 条实质评论 |
| 题目示例查询的命中数 | 76 个候选（stainless + 低于 $15 + 环保属性 + ≥10 条评分） |

**选择理由**：

1. 讲师明确点名推荐这个数据集的 Health and Household 品类。
2. 它是三个候选中**唯一同时具备**商品目录字段（价格、品牌、特征、描述）、评分和评论的数据集（见 2.2）。
3. 和题目的示例场景（环保不锈钢清洁剂）、安全场景（化学品）完全对应。

**补充数据源**：[EPA CPDat v4.0](https://doi.org/10.23645/epacomptox.27947880.v1)（美国环保署化学品与产品数据库，CC0）。它的清洁类产品有 12,504 个，带成分组成和来源 SDS 链接，用来补全成分（DATA-07，见 3.5 节）。

**遗留缺口**：

- **成分（ingredients）**：在 7,563 个可用商品中，Amazon 文本提到成分的占 14.4%；加上 CPDat 中高置信的匹配后为 **25.9%**。其余商品在查询时由 `web.search` 补。
- **价格**：只有 47.7% 的商品有价格。

补全策略见第 4 节。数据获取方式：`bash scripts/fetch_data.sh`（见第 5 节）。

---

## 2. 决策依据

### 2.1 讲师澄清（2026-11-24）

讲师的澄清有三点：

- 项目不限于 Amazon Product Dataset 2020。可以使用 Amazon US Customer Reviews（Kaggle），或 Amazon Reviews 2023（Hugging Face，特别推荐 Health and Household 品类）。
- 缺少评分时，可以用 LLM 或情感分析从评论推断。
- 品牌、成分等缺失属性，可以用可靠的外部来源补全。

原文见需求文档附录 B。

### 2.2 候选数据集对比（均为实测或官方元数据）

| 维度 | Amazon Product Dataset 2020（Kaggle, PromptCloud） | Amazon US Customer Reviews（Kaggle） | **Amazon Reviews 2023 — Household Cleaning** |
|---|---|---|---|
| 性质 | 商品目录样本 | **只有评论** | 商品元数据 + 评论 |
| 规模 | 10,002 条，2/3 是玩具 | 约 54 GB，按大品类分成多个 TSV | 20,998 个商品 |
| 清洁类商品 | **约 0**（Health & Household 共 23 条，全是一次性餐具和纸品） | 没有单独的清洁品类，散落在 Health_Personal_Care 等品类里 | **20,998** |
| 价格 | 98.9% | **无** | 47.7% |
| 评分 | **无** | 单条评论星级 | 平均评分和评分数均 100% |
| 评论 | **无** | 有 | 1,221,121 条 |
| 品牌 | 0% | **无** | store 98.4%，details.Brand 73.8% |
| 特征/描述 | About Product 97.3%，描述 0% | 只有商品标题 | features 76.8%，description 66.0% |
| 成分 | 0% | 无 | 文本提及 11.6% |
| 时效 | 2020 年 1 月 | 截至 2015 年 | 评论截至 2023 年 |
| 许可 | CC0 | Amazon 自定条款（见数据集描述） | 研究用途，需引用论文 |
| **结论** | 不采用：缺清洁品类、评分和评论 | 不采用：缺价格、品牌、特征，做不了商品目录 | **采用** |

> 2020 数据集的详细画像（v1 调研结果）可以用 `python scripts/profile_raw.py data/raw/amazon_product_2020_10k.csv` 复现。
> 要点：Brand、Ingredients、Product Description、Asin、Sku、List Price、Stock 七列的填充率都是 0%；`Technical Details` 里的 “reviews” 字样是网页模板文字，不是评分。

---

## 3. 选定数据集详情

### 3.1 来源与获取

| 项 | 内容 |
|---|---|
| 来源 | https://huggingface.co/datasets/McAuley-Lab/Amazon-Reviews-2023 （项目主页 https://amazon-reviews-2023.github.io/） |
| 访问 | 公开，不需要申请（HF 上 `gated: false`） |
| 许可与引用 | 面向研究用途。README 中需要引用 Hou et al., 2024, *Bridging Language and Items for Retrieval and Recommendation*（arXiv:2403.03952） |
| 原始文件 | `raw/meta_categories/meta_Health_and_Household.jsonl`（2.47 GB，797,563 个商品）<br>`raw/review_categories/Health_and_Household.jsonl`（11.40 GB） |
| 子集定义 | 商品的 `categories` 路径包含 `Household Cleaning` |
| 获取方式 | 流式下载并过滤，只把命中的记录写入本地，不保存全量文件：<br>meta 用 `scripts/stream_filter_meta.py`，评论用 `scripts/stream_filter_reviews.py` |
| 本地文件 | `data/external/meta_Health_and_Household.cleaning.jsonl`<br>`data/external/reviews_Household_Cleaning.jsonl` |

### 3.2 商品元数据画像

复现命令：`python scripts/profile_meta2023.py data/external/meta_Health_and_Household.cleaning.jsonl`

**子品类**（前 10）：

| 子品类 | 商品数 |
|---|---|
| All-Purpose Cleaners | 7,874 |
| Floor Cleaners | 2,075 |
| Wood Polish & Care | 1,658 |
| Bathroom Cleaners | 1,347 |
| （仅到 Household Cleaning 一级） | 1,298 |
| Glass Cleaners | 1,266 |
| Metal Polishes | 1,226 |
| Kitchen Cleaners | 1,021 |
| Drain Openers | 977 |
| Carpet Cleaners | 865 |

**字段填充率**：

| 字段 | 填充率 | 说明 |
|---|---|---|
| `title` | 100% | |
| `average_rating` / `rating_number` | 100% | 平均 4.20；评分数中位数 30，≥10 条的有 14,602 个，≥50 条的有 8,753 个 |
| `store` | 98.4% | 品牌或店铺名 |
| `details` | 99.1% | 键值对，见下表 |
| `features` | 76.8% | 要点列表 |
| `description` | 66.0% | |
| `price` | 47.7% | 中位数 $20.90；是 2023 年的抓取价 |

**`details` 中对检索有用的键**：

| 键 | 填充率 | 用途 |
|---|---|---|
| Brand | 73.8% | brand 过滤 |
| Item Form | 58.9% | Liquid、Spray、Wipes、Foam、Powder… |
| Scent | 39.0% | 偏好过滤 |
| Specific Uses For Product | 34.4% | 用途匹配 |
| Item Volume / Unit Count | 29.8% / 27.8% | **price per ounce 归一化**（RAG-08） |
| Material Feature | 24.0% | **环保属性**：Natural 1,789、Biodegradable 935、Non-Toxic 890、Organic 277、Plant Based 166、Eco-Friendly 88… |
| Surface Recommendation | 14.6% | **材质/表面**：Floor 625、Stone 369、Tile 324、**Metal 322**、Wood 295、Glass 285… |

### 3.3 评论画像

复现命令：`python scripts/profile_reviews2023.py data/external/meta_Health_and_Household.cleaning.jsonl data/external/reviews_Household_Cleaning.jsonl`

扫描了 25,631,345 条 Health & Household 评论，命中 **1,221,121 条**（439 MB）。只保留了 `parent_asin, asin, rating, title, text, helpful_vote, verified_purchase, timestamp` 这几个字段，`user_id` 和图片已丢弃。

| 指标 | 数值 |
|---|---|
| 有评论的商品 | 20,997 / 20,998（100%） |
| 可用商品中有评论的 | 7,563 / 7,563（100%） |
| 可用商品中有 ≥3 条实质评论（≥50 字符）的 | 6,081（80.4%） |
| 可用商品中有 ≥1 条被点 “有帮助” 的实质评论的 | 6,225（82.3%） |
| 每个商品的评论数 | 中位数 5，P90 为 91，最多 15,324 |
| 星级分布 | 5★ 846,868 / 4★ 109,265 / 3★ 68,742 / 2★ 51,849 / 1★ 144,397 |
| Verified purchase | 93.9% |
| 正文长度 | 中位数 101 字符，P90 为 391 |
| 时间跨度 | 主要在 2016–2023 年，2020–2021 年最多 |
| 评论均值和 meta `average_rating` 的差 | 中位数 0.22，P90 为 0.73（n = 3,392，限可用商品且评论 ≥20 条） |

**对设计的影响**：

- **评论片段**：约 80% 的可用商品能凑够 3 条实质评论，满足 DATA-04 “Title + Features + 精选评论片段” 的要求。剩下约 20% 的商品只用 title + features 做 embedding。
- **星级两极分化**：5★ 占 69%，1★ 占 12%。选片段时应该同时保留正面和负面评论，比如按 helpful_vote 排序后各取 top-k，避免只给 LLM 看好评、生成片面推荐。
- **评分一致性**：评论均值和 meta 评分的差异较大（P90 为 0.73），原因是 meta 的评分数包含了不带正文的评分。**对比表统一使用 meta 的 `average_rating` 和 `rating_number`**，评论均值只用于数据质量检查。

### 3.4 示例查询验证

题目示例 “eco-friendly stainless-steel cleaner under $15”：

- 同时满足 stainless + 低于 $15 + ≥10 条评分的有 294 个，其中带环保信号的有 **76 个**。
- 部分候选：

| ASIN | 品牌 | 商品 | 价格 | 评分（数量） |
|---|---|---|---|---|
| B004SC2G9O | All-Clad | Specialty Powder Stainless Steel Cleaner and Polish 12 oz | $9.99 | 4.4（4,517） |
| B079PPQD9L | Flitz | Multi-Purpose Polish and Cleaner Paste | $9.50 | 4.6（13,000） |
| B09CL8T92X | Flitz | Multi-Purpose Polish and Cleaner Liquid | $7.64 | 4.3（5,117） |

安全场景素材充足：Drain Openers（977）、Disinfectant Sprays/Wipes 等化学品类，可以直接用来设计 SAFE-05 护栏和 EVAL-04 的不安全请求用例，例如 “漂白剂和氨能不能混用”。

### 3.5 外部补全源：EPA CPDat v4.0（对应 DATA-07）

讲师建议用 “reliable external sources” 补全品牌、成分等缺失属性。品牌已经有约 98% 的覆盖，真正的缺口是成分，所以选用 EPA CPDat。

| 项 | 内容 |
|---|---|
| 来源 | EPA Chemical and Products Database v4.0，https://doi.org/10.23645/epacomptox.27947880.v1 （figshare，2025-04-08 发布） |
| 许可 | **CC0**（美国政府公开数据） |
| 权威性 | 数据来自厂商公开的 SDS 和成分披露文件，经过 EPA 整理和质量控制；参考 Dionisio et al., 2018, *Scientific Data* |
| 原始文件 | `cpdat_v4.0.zip`（106 MB；解压后 `product_composition_data.csv` 为 1.77 GB，3,394,274 行） |
| 子集定义 | `puc_general_category == "Cleaning products and household care"` |
| 本地文件 | `data/external/cpdat/cpdat_cleaning_composition.parquet`（111,972 行，覆盖 12,504 个产品、12,169 份来源文档） |
| 复现命令 | `python scripts/extract_cpdat_cleaning.py <composition.csv> <out.parquet>` |

**字段与质量**：

- 每行是 “产品 × 成分”，字段包括 `product_title`、`organization`、`product_upc`、`data_document_url`（SDS 链接，可直接作为引用）、`raw_chemical_name`、`curated_chemical_name` / `curated_casrn` / `dtxsid`（标准化的化学品标识）和重量分数。
- 有标准化化学品名的产品占 89.3%，有来源文档 URL 的占 74.5%。每个产品的成分数中位数为 4。
- 产品族（前几位）：laundry and fabric treatment 3,039、general household cleaning 2,515、air freshener 2,197、dishwasher and dishes 881、bathroom 698、carpet and floor 558、**metal specific 322**、drain products 264。
- 主要厂商：SC Johnson、RB（Reckitt）、Henkel、Clorox、Diversey、Zep、P&G、method、Church & Dwight 等，与 Amazon 子集里的主流品牌高度重合。

**与 Amazon 子集的匹配实测**：

复现命令：`python scripts/match_cpdat_amazon.py <meta.jsonl> <cpdat.parquet> data/interim/cpdat_amazon_matches.csv`

- **UPC 精确匹配几乎不可用**：Amazon 侧只有 501 个商品带 UPC，精确匹配只命中 3 个。
- **主要方法是品牌分块 + 标题模糊匹配**（rapidfuzz `token_set_ratio`）：

| 阈值 | 全部商品匹配 | 可用商品匹配 | 抽样观察 |
|---|---|---|---|
| ≥95 | 2,169（10.3%） | 828（10.9%） | 大多数正确；CPDat 标题只有品牌名时（如 “scrubbing bubbles”）会出现虚高分 |
| ≥90 | 2,608（12.4%） | 993（13.1%） | 大多数正确，例如 Method 浴室喷雾、Favor 地板清洁剂、Endust 喷雾 |
| ≥85 | 3,152（15.0%） | 1,193（15.8%） | 约一半错配，例如把 Clorox 消毒喷雾匹配成了 “clorox 2” |
| ≥80 | 3,774（18.0%） | 1,415（18.7%） | 错配明显增多 |

- **合并覆盖率**：可用商品中，Amazon 文本有成分的 1,092 个（14.4%），加上 CPDat ≥90 的匹配后合计 **1,957 个（25.9%）**。
- **结论**：CPDat 可以作为成分的权威补全源，但模糊匹配需要在预处理阶段加一道校验，再写入成分。校验方式包括：剔除只有品牌名的 CPDat 标题；要求产品类型一致（比如 Amazon 的 Metal Polishes 对应 CPDat 的 metal specific）；对边界分数做 LLM 判定。写入时要标注 `ingredients_source = "epa_cpdat"`，并保留 `cpdat_product_id` 和 SDS URL 用于引用。

**额外用途：安全护栏知识**（SAFE-05）

CPDat 按产品类型汇总了常见化学成分。例如 drain products 中常见的氢氧化钠、漂白类产品中的次氯酸钠，都可以作为 Critic 节点做化学品安全检查的依据（比如 “含次氯酸钠的产品不能和含氨产品混用”），而不需要依赖 LLM 自己的知识。

---

## 4. 字段映射与缺口补全策略

| 目标字段（DATA-02/03） | 来源字段 | 覆盖率 | 缺口处理 |
|---|---|---|---|
| `id` / `doc_id` | `parent_asin` | 100% | `doc_id = "amz23:" + parent_asin`，用于引用 |
| `sku` | `parent_asin` | 100% | 跨源对齐（RAG-07）的主键之一 |
| `title` | `title` | 100% | — |
| `brand` | `details.Brand`，缺失时用 `store` | 约 98% | 两者都缺时为 null |
| `category` | `categories` 末级 | 100% | — |
| `price` | `price` | 47.7% | 见下方 **价格** |
| `rating` | `average_rating` + `rating_number` | 100% | 不需要 DATA-06 的推断评分。可以用评论均值做一致性校验 |
| `features` | `features` + `description` | 约 85% | — |
| `ingredients` | Amazon 文本抽取 + EPA CPDat 匹配 | 可用商品 14.4% → 25.9% | 见下方 **成分** |
| 环保属性 / 适用表面 | `details.Material Feature` / `Surface Recommendation` + 文本关键词 | 24% / 14.6%（结构化） | 文本关键词补充，并标注 `attr_source` |
| 单位 | `details.Item Volume / Size / Item Weight` + 标题正则；计数类用 `Unit Count` 或标题中的 count/pack | 可用商品中能解析出容量或重量（oz/ml/gal/lb）的占 78.8%；计数类另有 35.9% | 解析失败时不计算单价 |
| `reviews.parquet` | `rating, title, text, helpful_vote, verified_purchase, timestamp` | 见 3.3 | 每个商品选 top-k 条评论片段 |

**价格（47.7%）**

- 索引范围以有价格的 7,563 个可用商品为主。
- 没有价格的商品是否入库，在预处理设计时决定。如果入库，就标记 `price = null`，预算过滤自动排除这些商品，需要时由 `web.search` 补实时价格。
- 不管哪种情况，私有价格都要带 `price_source = "amazon_reviews_2023"` 标签，**和实时价格的差异交给 Retriever 做冲突调和**（ORCH-10）。

**成分（对应 DATA-07）**

按优先级依次使用以下来源，每个值都要标注来源：

1. **离线 · Amazon 文本**：预处理时从 features 和 description 中抽取成分片段（正则或 LLM），标注 `ingredients_source = "amazon_text"`。
2. **离线 · EPA CPDat**：对通过校验的匹配写入标准化成分，标注 `ingredients_source = "epa_cpdat"`，保留 `cpdat_product_id` 和 SDS URL（见 3.5 节）。
3. **在线 · web.search**：用户问到成分而私有数据缺失时，Planner 调用 `web.search` 查厂商官网或 SDS，限制在白名单域名内（SAFE-01），并附来源链接。
4. **禁止**由 LLM 生成没有来源的成分。缺失时 UI 显示 N/A，评测时这一条直接对应 hallucination 场景。
5. 可选：EPA Safer Choice 认证商品清单，可以作为 “eco-friendly” 声明的佐证。是否有可下载的数据，在使用前需要核实。

---

## 5. 数据获取与校验

### 5.1 一键获取

```bash
bash scripts/fetch_data.sh
```

- 依次完成三步：Amazon meta 过滤 → Amazon 评论过滤 → CPDat 下载与抽取，最后自动运行校验。
- 大文件都是流式下载、边下边过滤，本地只保存命中的记录。共流式处理约 14 GB，实测约 4–5 分钟，取决于网速。
- 环境变量 `DATA_DIR` 可以指定输出目录，默认是 `./data`。
- 依赖：`curl`、`unzip`、Python 3，以及 `pandas`、`pyarrow`。匹配脚本另外需要 `rapidfuzz`。

### 5.2 完整性校验与数据清单

```bash
python scripts/verify_data.py data
```

校验项：

- meta 每行都是合法 JSON，`parent_asin` 唯一且非空，全部属于 Household Cleaning，都有标题。
- `asins_cleaning.txt` 和 meta 的顺序、内容完全一致。
- 评论每行都是合法 JSON，每条评论都属于子集内的商品（没有孤儿记录）。
- CPDat 子集的每一行都属于清洁类 PUC。

校验通过后生成 `data/manifest.json`，记录每个文件的来源 URL、过滤条件、许可、记录数、字节数和 sha256。

**当前状态（2026-11-24）**：全部校验通过。

| 文件 | 记录数 |
|---|---|
| meta | 20,998 |
| 评论 | 1,221,121（覆盖 20,997 个商品） |
| CPDat | 111,972 行 / 12,504 个产品 |

**可复现性验证（2026-11-24）**：在空目录用 `DATA_DIR=<临时目录> bash scripts/fetch_data.sh` 完整重跑，实际用时 4 分 13 秒，校验全部通过。4 个产物（meta、评论、ASIN 列表、CPDat 子集）的 sha256 与 `data/manifest.json` **完全一致**。

---

## 6. 未采用数据的处理

| 文件 | 处理 |
|---|---|
| `data/raw/amazon-product-dataset-2020.zip`、`data/raw/amazon_product_2020_10k.csv` | 保留作为调研记录（决策依据），不进入索引 |
| `data/external/meta_Toys_and_Games.overlap2020.jsonl`、`data/interim/asins_2020.txt` | 原方案 A/C 的中间产物，已经不需要，可以删除（**删除前需确认**） |

---

## 7. 下一步

1. **预处理设计**：确定 `products.parquet` / `reviews.parquet` 的最终 schema、索引范围（是否纳入无价格商品）、评论选取规则（top-k 和排序依据）、成分与单位抽取规则，以及 CPDat 匹配的校验规则。
2. **TDD 实现预处理流水线**：从 `data/external/*.jsonl` 生成 `data/processed/products.parquet` 和 `reviews.parquet`。
3. **数据导入 notebook**：Checkpoint 1 交付物，记录数据来源、过滤、清洗和统计。
4. **构建向量索引**：embedding 字段为 title + features + 评论片段，metadata 用于过滤。
5. **数据目录约定**：
   - `data/raw/`：原始下载，只读
   - `data/external/`：第三方数据过滤结果
   - `data/interim/`：中间产物
   - `data/processed/`：最终 parquet
   - 初始化 git 时，`data/` 要加入 `.gitignore`，只提交脚本。

## 附：相关文件

**数据**

| 路径 | 内容 |
|---|---|
| `data/manifest.json` | 数据清单：来源、过滤条件、许可、记录数、sha256 |
| `data/external/meta_Health_and_Household.cleaning.jsonl` | 选定子集的商品元数据（20,998 行，63 MB） |
| `data/external/reviews_Household_Cleaning.jsonl` | 选定子集的评论（1,221,121 行，439 MB） |
| `data/external/cpdat/cpdat_cleaning_composition.parquet` | CPDat 清洁类产品成分（111,972 行） |
| `data/external/cpdat/cpdat_v4.0.zip`、`cpdat_v4.0/` | CPDat 原始下载与解压文件（约 1.9 GB，可以重新生成） |
| `data/interim/asins_cleaning.txt` | 选定子集的 20,998 个 parent_asin |
| `data/interim/cpdat_amazon_matches.csv` | CPDat 与 Amazon 的候选匹配和分数（供预处理阶段校验） |

**脚本**

| 路径 | 内容 |
|---|---|
| `scripts/fetch_data.sh` | **一键获取全部数据**（调用下面的过滤和抽取脚本，最后运行校验） |
| `scripts/verify_data.py` | 完整性校验，生成 `data/manifest.json` |
| `scripts/stream_filter_meta.py` | meta 流式过滤 |
| `scripts/stream_filter_reviews.py` | 评论流式过滤 |
| `scripts/extract_cpdat_cleaning.py` | 从 CPDat 中抽取清洁类产品成分 |
| `scripts/match_cpdat_amazon.py` | 评估 CPDat 与 Amazon 的匹配覆盖率 |
| `scripts/profile_meta2023.py` | meta 画像 |
| `scripts/profile_reviews2023.py` | 评论画像 |
| `scripts/profile_raw.py` | 2020 数据集画像（v1 调研用） |

# OpenArt Poster Studio（开放艺术海报工作台）

把 10 个官方开放图片采集器和 1 个作者优先匹配采集器放进同一个本地项目：

- The Metropolitan Museum of Art Open Access
- Art Institute of Chicago Open Access
- Cleveland Museum of Art Open Access
- Smithsonian Open Access
- National Gallery of Art Open Access
- Library of Congress Free to Use and Reuse
- USGS Landsat / Earth As Art
- Getty Open Content
- The Walters Art Museum Open Access
- Rijksmuseum Open Data
- Wikimedia Commons CC0
- SS.NET 名画档案（站内图仅作匹配参考，成交候选图来自官方开放馆藏）

项目自带本轮已经下载的数据库和图片；首次打开工作台时直接导入，不重复下载已有文件。

## 启动

双击 `start_studio.bat`，或执行：

```powershell
cd D:\codex\openart-poster-studio
python studio.py
```

浏览器会打开 `http://127.0.0.1:8765/`。

首次在新电脑使用可执行 `powershell -ExecutionPolicy Bypass -File setup.ps1` 完成项目配置。代码协作和共享工作台的操作见 [`COLLABORATION.md`](COLLABORATION.md)。

## 一体化流程

1. **开始全部更新**：开放馆藏来源使用官方 API、数据转储或开放 S3 数据遍历；SS.NET 先更新全部作者，再补充生卒资料、按加拿大版权期限筛选、获取入选作者作品元数据，最后自动解析并下载已在官方开放馆藏中可靠匹配的图片。
2. **导入现有数据**：将各来源数据合并到 `data/poster_hub.sqlite3`，统一使用 `来源:作品ID` 作为 UID。
3. **去重**：先按 SHA-256 标记完全相同图片，再按 64 位 dHash 和宽高比识别近似图片。
4. **人工审核**：工作台图片使用 `object-fit: contain` 展示完整边缘；采用或排除的结果立即写回中央库和来源库。审核请求只锁定当前卡片，待审核/已采用 CSV 由后台队列合并更新，不再为每张图片重写完整目录。
5. **要素分析**：结合来源题材标签、作品字段、色板、亮度、对比度和人工补充词形成风格/题材要素。
6. **标题生成**：用风格和题材在 Amazon.ca 搜索实体海报标题，统计多个商品中反复出现的通用短语，再重组新标题。
7. **标题约束**：默认排除原作名、艺术家、主色和横竖版词；不复制某一个竞品标题。
8. **导出**：手动点击“导出 CSV”时生成完整统一目录、待审核、已采用商品和重复项 CSV；`unified_catalog.csv` 只在完整导出时重建。

## 新增开放来源实测

- **National Gallery of Art**：官方每日更新数据集共读取 63,415 件带 Open Access 主图的作品；应用平面艺术规则后 59,321 件进入图片队列。当前真实下载 8 张，全部通过短边 1,200 px 门槛。
- **Library of Congress**：官方 `Free to Use and Reuse` 数据包的 2,610 条记录和 2,610 个图片清单全部入库；当前真实下载 8 张，1 张通过分辨率门槛，7 张进入低分辨率复核区。
- **USGS Landsat / Earth As Art**：自动遍历完整目录 207 页，保存作品说明、关键词、坐标、传感器及官方 JPG/TIF 地址；当前真实下载并解包 2 张 7904×8512 的官方源图，自动排除带 USGS/NASA 标识的黑色说明版式，生成约 7317×7320 的纯影像派生图，2 张均通过质量门槛。来源 SHA-256、裁剪坐标、算法版本和输出 SHA-256 均已写入 `image_derivations` 审计表。
- **Getty Open Content**：2026-08-14 对官方 SPARQL 的实时计数得到 168,970 条 `HumanMadeObject`；`auto` 使用键集分页遍历其中带 Getty 图片媒体关系的全部现行对象，再逐件读取对象与图片媒体记录。首次联网试验读取 50 件平面艺术优先样本，44 件通过“平面作品 + 图片媒体级 CC0 + `download` clearance”规则，真实下载 4 张，尺寸分别为 4000×2281、3116×4001、4000×3161、1409×4000，全部通过短边 1,200 px 门槛，当前失败 0。4 张仍处于人工完整边缘复核状态；联系表位于 `output/getty-sample-contact-sheet.jpg`。
- **The Walters Art Museum Open Access**：完整读取官方静态数据中的 21,877 件作品、46,371 条图片媒体和 4,059 位创作者；经“官方原图域名 + 平面作品 + 例外限制词 + 保守作品年代/创作者卒年”门槛后，7,250 件进入候选队列。13,717 件非平面实物、776 件权利或年代需复核记录、134 件缺少合格官方正面图的记录被排除。当前真实下载 12 张，5 张通过短边 1,200 px 门槛，7 张进入低分辨率复核区，下载失败 0；联系表位于 `output/walters-sample-contact-sheet.jpg`。
- **Rijksmuseum Open Data**：真实试验按 painting、drawing、poster、map、photograph、print 六类官方搜索结果自动扩展，读取 18 件 OAI-PMH 记录；9 件通过严格商用候选门槛并全部下载官方 IIIF 图片，尺寸为 2424×4000 至 4000×3546，全部通过短边 1,200 px 门槛，下载失败 0。其余记录因图片权利不是 Public Domain/CC0、加拿大期限证据不足或属于容器实物被排除；联系表位于 `output/rijksmuseum-sample-contact-sheet.jpg`。
- **Wikimedia Commons CC0**：2026-08-14 通过可见 MediaSearch 与文件详情页完成儿童、游戏、励志三类试验。严格搜索分别观察到 332、1,054、8 条结果；实际核验 6 件，3 件通过“单件 CC0 + 无署名要求 + 无额外限制 + 官方原图域名 + 主题语义/广告/品牌/AI过滤”，下载 3 张。儿童和励志样本通过短边 1,200 px 门槛；像素城市样本为 1096×1008，进入低分辨率区。另 3 件分别因军事卫星误命中、广告联系方式和 AI/在世艺术家风格引用被排除。联系表位于 `output/wikimedia-trial-contact-sheet.jpg`。
- 七个新增开放来源共完成 46 张真实图片下载；当前文件缺失、SHA-256 错误和尺寸错误均为 0。剩余图片保存在 SQLite 断点队列中，执行 `auto` 会继续，而不是从头开始。
- NGA、LOC、Landsat、Getty、Walters、Rijksmuseum 和 Wikimedia 的真实样本均已接入统一要素分析；Landsat 样本也完成 Amazon.ca 提词和商品标题生成。新增来源样本需先人工采用，之后才生成标题。

## SS.NET 作者优先流程

- 本次实测目录：143 个作者目录入口，其中 **142 位作者 + 1 个“其他”混合分组**；全部完成站内目录页解析。
- 作者补充：139 位由 DBpedia Lookup 匹配；Duccio、Cimabue、Giorgione 使用 National Gallery of Art / The National Gallery 的资料校正并保留证据 URL。
- 加拿大筛选：136 位入选，6 位仍处于一般保护期，0 位待核对；“其他”混合分组不按单一作者处理。
- 作品目录：入选作者共 8,845 件，逐作者分页获取，作品数与站内作者统计逐项一致。
- SS.NET 站内图片只保存参考 URL，不作为商品图下载。解析器要求规范化标题完全一致、作者锚点一致，并用馆藏、年代、尺寸、媒材交叉核验；尺寸明确冲突时直接排除，同一开放馆藏对象只分配给一件 SS.NET 作品。
- 当前本地开放目录有 235 个候选对象，可靠解析 31 件：Art Institute of Chicago 23 件、Cleveland Museum of Art 6 件、The Met 2 件；官方图片全部下载成功，其中 29 件通过短边 1,200 px 门槛，2 件进入低分辨率复核区。
- 解析证据完整写入 `asset_matches`，包含双方对象 URL、官方图片 URL、权利说明、匹配分数与逐项理由；来源记录或权利状态变化时，旧匹配会失效并隔离已有文件。
- 解析后的 31 件图片已接入统一工作台，可进行完整边缘人工审核、图像要素分析、Amazon.ca 提词与标题生成。
- 工作台的 SS.NET 卡片带“作者”按钮，可查看全部、已入选、保护期、待核对作者及证据页。

## 数据位置

| 内容 | 路径 |
|---|---|
| 中央目录数据库 | `data/poster_hub.sqlite3` |
| 各来源数据库与原图 | `sources/<source>/data/` |
| 统一 CSV | `data/exports/` |
| 采集日志 | `data/logs/` |
| 数据源配置 | `config.json` |
| SS.NET 作者导出 | `sources/ssnet/data/exports/authors_all.csv` |
| SS.NET 入选作者 | `sources/ssnet/data/exports/authors_selected.csv` |
| SS.NET 参考作品 | `sources/ssnet/data/exports/works_reference.csv` |
| 加拿大筛选通过的作品数据 | `sources/ssnet/data/exports/qualified_works_ca_reference.csv` |
| SS.NET 已解析开放图片 | `sources/ssnet/data/exports/open_assets_resolved.csv` |
| SS.NET 待边缘审核图片 | `sources/ssnet/data/exports/open_assets_pending_review.csv` |
| SS.NET 低分辨率图片 | `sources/ssnet/data/exports/open_assets_low_resolution.csv` |
| SS.NET 验证报告 | `data/ssnet-validation-report.json` |
| 新增来源验证报告 | `data/new-sources-validation-report.json` |
| NGA 数据与图片 | `sources/nga/data/` |
| Library of Congress 数据与图片 | `sources/loc/data/` |
| Landsat / Earth As Art 数据与图片 | `sources/landsat/data/` |
| Getty Open Content 数据与图片 | `sources/getty/data/` |
| Getty 样本联系表 | `output/getty-sample-contact-sheet.jpg` |
| Walters Open Access 数据与图片 | `sources/walters/data/` |
| Walters 样本联系表 | `output/walters-sample-contact-sheet.jpg` |
| Rijksmuseum Open Data 数据与图片 | `sources/rijksmuseum/data/` |
| Rijksmuseum 样本联系表 | `output/rijksmuseum-sample-contact-sheet.jpg` |
| Wikimedia Commons 数据与图片 | `sources/wikimedia/data/` |
| Wikimedia 试验权利证据 | `sources/wikimedia/data/browser_trial_records.json` |
| Wikimedia 试验联系表 | `output/wikimedia-trial-contact-sheet.jpg` |

## 商用筛选依据

采集器只把官方开放来源元数据明确满足该站开放规则、且与 SS.NET 参考作品可靠对应的记录标记为 `is_eligible=1`，并保留 `rights_and_reproduction`、作品来源页、原始元数据、筛选原因和匹配证据。Getty 特别要求选中的**图片媒体记录本身**同时带 CC0 和 `clearance/download`；对象元数据层的 CC0 不代替图片权利核验。Walters 同时要求官方原图、平面作品、无借展/版权例外信号，并通过保守作品年代或创作者卒年门槛；来源整体 CC0 不覆盖单件例外。Rijksmuseum 只接受单件图片明确标记 Public Domain Mark/CC0、官方 `iiif.micr.io` IIIF、平面作品和加拿大保守期限四项同时通过的记录。Wikimedia 首期只接受文件级 `CC0`、无需署名、`Restrictions` 为空、官方文件页和官方原图同时存在的记录，再执行广告联系方式、商标品牌、军事、AI/风格引用和主题语义过滤；`incategory:CC-Zero` 只用于发现，不直接决定采用。人工采用前可在工作台直接打开官方来源页核对。Landsat 官方成品图的机构标识版式不进入候选目录，只保存可追溯的纯影像派生图。馆名、Logo、人物肖像权、商标和元数据中的额外限制仍以具体作品记录为准。

系统把状态分为三层：`is_eligible=1` 是许可与作品形态候选，`downloaded_resolution_passed` 是打印分辨率通过，`manual_edge_review=approved` 是人工确认完整边缘；只有三层均通过且没有重复项的图片才进入 `sale_candidates.csv`。

## 后续更新

- 工作台中的“继续获取”运行相应来源的 `auto` 模式，并使用来源卡片或系统设置中的本轮数量上限。
- Met 使用全量 ID 队列并定期重新核对；AIC 使用官方数据转储加变更 API；CMA 使用完整 Open Access API 加增量更新；Smithsonian 使用官方 Open Access S3 manifest 和元数据分片。
- NGA 使用官方 GitHub 每日数据集和 `published_images.openaccess=1` 的 IIIF 主图；LOC 使用官方 Free to Use 数据包的 metadata/manifest；Landsat 遍历 USGS EROS Earth As Art 完整目录和官方下载包。
- Getty 使用官方 Collection API、SPARQL 与 IIIF：每次完整 `auto` 重新分页取得现行对象集合，七天缓存到期后刷新对象/媒体权利记录，完整扫描后自动停用上游已移除的记录。官方 ActivityStream 地址同时写入配置，后续可在不改变数据库结构的前提下升级为细粒度增量处理。
- Rijksmuseum 使用免 API Key 的官方 Search API、OAI-PMH 和 IIIF。首次 `auto` 通过 OAI resumption token 建立全部相关平面作品快照，并在每页写入 SQLite 断点；后续使用 `from` / `until` 增量更新，权利变更、删除或类型变更会从现行候选快照移除。每次自动更新最多续传 50 张原图，重复运行会继续剩余队列。
- Walters 使用官方 GitHub 静态 `art.csv`、`media.csv`、`creators.csv`：每 24 小时检查更新，三个文件全部下载并通过表头/行数校验后才原子替换；每次更新都会重新执行平面作品、官方图片、例外限制词与年代门槛，权利状态变化的旧候选会被取消并停止下载。
- Wikimedia 使用官方 MediaWiki Action API，自动轮换儿童、游戏和励志种子词，并固定加入 `incategory:CC-Zero`；每次仍逐文件读取 `extmetadata` 再做严格许可与内容过滤。搜索排序变化不会停用此前已核验记录，重复文件由中央 SHA-256/dHash 规则处理。
- 采集中途停止后，队列和文件状态都保留；下次继续未完成项。
- SS.NET 请求带本地缓存、速率限制、重试和运行记录；日后更新会重新发现作者、增量刷新作品、重新核对开放匹配并续传图片，已有对象保留首次发现时间。开放来源数据库扩大后，匹配候选会自动扩大。
- 新来源只要输出项目约定的 `objects` 表字段，即可在 `config.json` 中登记并进入中央目录；可选 `authors` 表会同步进中央作者目录。

## 命令行

```powershell
# 只导入现有来源数据
python run.py import --source all

# 自动更新全部来源并重新导入
python run.py sync --source all

# 只更新一个来源：met / artic / cma / smithsonian / nga / loc / landsat / getty / walters / rijksmuseum / wikimedia / ssnet
python run.py sync --source cma

# 分别继续新增来源的断点图片队列
python sources/nga/run.py auto
python sources/loc/run.py auto
python sources/landsat/run.py auto
python sources/getty/run.py auto
python sources/walters/run.py auto
python sources/rijksmuseum/run.py auto
python sources/wikimedia/run.py auto

# 导出 CSV
python run.py export

# 单独重跑 SS.NET 开放图片解析、导出与完整性验证
python sources/ssnet/run.py resolve
python sources/ssnet/run.py export
python sources/ssnet/run.py validate

# 运行测试
python -m unittest discover -s tests -v
```

## 2026-08-14：每来源 10 张有效图片验证批次

- “有效图片”口径：`active=1`、来源版权规则通过、原图已下载、短边至少 `1200 px`、人工状态未排除、完全重复图已剔除，并重新核验本地文件与数据库 SHA-256。
- 当前 12 个来源均至少有 10 张符合上述口径的非重复图片；120 张固定验证样本清单位于 `output/ten-valid-samples/manifest.json`。
- 总览图：`output/ten-valid-samples/all-sources-overview.jpg`。
- 每来源联系表和浏览索引：`output/ten-valid-samples/index.html`。
- Library of Congress 对官方 `Free to Use and Reuse` 数据包中的低分辨率预览，增加了浏览器核验 master TIFF、保存原始 TIFF、生成高质量 JPEG 以及记录来源/输出 SHA-256 和转换配方的流程。入口为 `sources/loc/browser_import.py`，已接受的 master 清单位于 `sources/loc/data/browser_original_records.json`。
- USGS Landsat 大型 ZIP 下载增加 HTTP Range 断点续传和完整长度校验，缓存目录为 `sources/landsat/data/upstream/image_archives/`。
- Wikimedia Commons 通过现有 Chrome 会话读取 Action API 和原始媒体；入口为 `sources/wikimedia/browser_import.py`，新增结果会合并进 `sources/wikimedia/data/browser_trial_records.json`，之后仍由统一 CC0、主题、品牌、广告和 AI 过滤规则入库。

## 按来源指定数量继续获取

- 每张来源卡片都有“本轮上限”输入框。填写 `1–1000` 后点击“继续获取”，后台从该来源已有队列继续处理，不覆盖已下载数据。
- 人工点击“排除”后，决定同时写入中央目录和来源数据库。对应队列项标记为 `completed / manual_rejected_skip`，后续元数据更新、队列恢复和图片解析均跳过该作品。
- “已排除”页会显示“已排除 · 后续跳过”标记；排除原因保留在 `manual_review_note`。

## 系统设置

工作台顶部的“系统设置”可保存以下参数：

常用设置只显示图片存放位置、每次获取数量和图片清晰度。点击“选择文件夹”会打开 Windows 原生目录选择器；其余参数收在“高级设置”内，也可以点击“恢复推荐值”一键填入默认配置。

Amazon 浏览器连接采用自动模式：项目启动及生成标题前都会检查本机连接服务。Chrome 或连接服务尚未运行时，系统会自动尝试启动；“系统设置”内也提供“自动启动 / 重新连接”按钮和实时状态。首次使用 Chrome 远程调试时，界面会显示一次性开启步骤。

- 新下载图片存放根目录；留空时沿用 `sources/<来源>/data/images/`，自定义后按 `<目录>/<来源>/<审核状态>/` 保存。
- 每来源默认获取上限、图片短边最低像素、磁盘保留空间。
- 网络请求超时、失败重试次数、近似重复图 dHash 阈值。
- Amazon 浏览器连接地址、服务监听地址和端口；监听地址及端口重启后生效。

设置原子写入根目录 `config.json`；通用下载参数同步到每个来源的 `config.json`，来源专属 API、权利筛选和限速参数保持不变。自定义图片目录只影响后续新下载文件，已有图片继续使用数据库中保存的原路径，因此不需要重新下载或立即搬移。

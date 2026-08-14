# The Met 全馆 Open Access 自动采集器

程序无需设置搜索词、分类或部门。第一次运行时自动读取 The Met Collection API 的**全部馆藏 ID**，逐件检查并只下载符合内部规则的 Open Access 平面艺术原图；以后运行同一个命令会自动进行增量更新和定期全馆 ID 对账。

The Met API 官方文档：https://metmuseum.github.io/

## 可视化海报工作台

推荐直接使用网页工作台：

```powershell
cd D:\codex\2026-08-12-met-open-access-sync
python -m pip install -r requirements.txt
python .\studio.py
```

也可以双击项目根目录的 `start_studio.bat`。

浏览器会打开 `http://127.0.0.1:8765/`。页面可以：

1. 启动、停止全馆自动采集并查看实时进度；
2. 按“待审核、已通过、已拒绝、低分辨率”查看本地图片；
3. 人工确认作品四边和主体是否完整；
4. 对通过的图片自动提取题材、风格、颜色、方向、氛围和适用房间；
5. 允许人工补充 `wildflowers, cottagecore, nursery` 等视觉要素；
6. 使用“风格 + 题材”搜索 Amazon.ca，采集海报标题并提取高频通用词组；
7. 将提词重新组合为不超过 195 字符的英文商品标题，并可编辑、保存、复制；
8. 将标题、Amazon 搜索地址、样本数和提词证据导出到 `data/exports/title_catalog.csv`。

工作台只监听本机 `127.0.0.1`，不需要申请账号，也不调用付费 AI 接口。

### 图片要素从哪里来

当前版本采用三层取值，并保留来源，避免把猜测当成事实：

| 层级 | 提取内容 | 方法 |
|---|---|---|
| 馆藏元数据 | 原作名、艺术家、年代、媒介、分类、The Met 标签 | 直接读取官方 API 原始 JSON |
| 本地像素计算 | 尺寸、横竖版、宽高比、主色板、明暗、对比度 | Pillow 在本机分析已下载原图 |
| 规则与人工补充 | 题材、风格、氛围、适用房间、细分搜索词 | 元数据规则推导，再由人工修正 |

例如，程序不会仅凭颜色断言画面一定有“花”；它会优先读取 The Met 的标题和标签。机器没有识别出的细节，可在图片卡片的“人工补充要素”中填写，重新生成标题时会优先使用这些词。

当前版本没有下载大型视觉模型，因此不会自动识别元数据里完全没有出现的细节物体。这样安装轻、无需显卡、结果可追溯；以后可在不改变数据库和界面的前提下增加免费本地视觉模型。

### Amazon 标题提词与组合

标题不再套用“原作名 + 艺术家 + 主色 + 横竖版”。新流程如下：

1. 用图片的主要风格和主要题材构造搜索词，例如 `classic painting landscape wall art poster`；
2. 通过本机 Chrome 搜索 Amazon.ca，并采集当前结果页最多 24 个商品标题；
3. 只统计 `wall art`、`poster print`、`farmhouse wall decor`、`office decor` 等通用商品词组；
4. 品牌、竞争商品完整标题、艺术家名、尺寸以及无法确认的材质/工艺声明不会进入生成标题；
5. 可选修饰词至少在两个搜索结果中出现，才参与标题组合，减少偶然噪声；
6. 每个搜索词缓存 7 天；“按现有提词重组”读取缓存，“刷新 Amazon 提词”重新搜索。

示例：

```text
Classic Painting Landscape Wall Art Poster, Office Decor, Unframed
Vintage Photography Insect Wall Art Print, Office Decor, Unframed
Watercolor Animal Poster Print, Wall Decor, Unframed
```

这属于从多条商品标题中统计通用表达后重新组合，不会复制某一个竞争商品的完整标题。Amazon 搜索失败时，页面会显示样本数为 0，并使用本地备用通用词；之后可以点击“刷新 Amazon 提词”重新采集。

## 直接运行

```powershell
cd D:\codex\2026-08-12-met-open-access-sync
python -m pip install -r requirements.txt
python .\run.py
```

不需要提供其他参数。

如果程序或电脑中断，再运行同一句命令：

```powershell
python .\run.py
```

它会读取 SQLite 持久队列，从未完成的馆藏 ID 继续，而不是从头开始。

## 自动模式如何工作

### 第一次运行

1. 调用 `/objects` 取得全馆全部 ID；
2. 将所有 ID 写入 `sync_queue` 持久队列；
3. 多线程读取每件作品的 API 元数据；
4. 程序内部自动判断版权、图片、分类和作品形态；
5. 只下载通过门禁的 `primaryImage` 原始 JPG；
6. 检查像素、计算 SHA-256 并执行完全重复图片去重；
7. 高分辨率图片进入边缘完整性审核，低分辨率图片自动隔离；
8. 每处理一个对象就提交数据库，因此中断不会丢失进度。

程序仍会扫描全馆，但会自动优先处理 European Paintings、Drawings and Prints、Photographs，以便更早获得可用于海报的平面作品；不需要用户选择分类。

### 后续运行

首次全馆队列完成后，同一个 `auto` 命令会自动：

- 读取上次成功同步水位；
- 通过 `metadataDate` 获取更新对象；
- 回溯两天，避免日期粒度或延迟更新导致遗漏；
- 下载新获得 Open Access 资格的图片；
- 图片 URL 或内容改变时重新下载、重新审核；
- OA 或分类资格被撤销时，将旧图片标记隔离；
- 重试失败任务，连续失败五次后进入 `dead` 清单；
- 每 30 天重新获取一次全馆 ID，发现新增或已移除记录。

## 内部版权和类型门禁

用户不需要设置分类。程序只允许同时满足：

```text
isPublicDomain == true
primaryImage 非空
rightsAndReproduction 为空
属于绘画、版画、素描、摄影、地图等平面艺术
不属于陶器、雕塑、家具、珠宝、武器等实体物品
```

所有 API 元数据都会进入 SQLite，但只有通过这些规则的图片才下载。

## 图片质量状态

| 状态 | 含义 |
|---|---|
| `downloaded_resolution_passed` | 短边至少 2400 px，等待边缘审核 |
| `downloaded_low_resolution` | 分辨率不足，自动隔离 |
| `quarantined_rights_or_type_change` | 后续更新中失去版权或类型资格 |
| `remote_image_changed` | 原图地址变化，需要重新下载和审核 |

程序不会仅凭像素把图片认定为可直接销售。下载合格后仍需要检查作品四周是否完整。

打开：

```text
data/exports/edge_review.html
```

通过：

```powershell
python .\run.py review --object-id 10150 --decision approved --note "四边完整"
```

拒绝：

```powershell
python .\run.py review --object-id 10150 --decision rejected --note "画面被截断"
```

只有人工通过的图片才进入 `sale_candidates.csv`。

## 自动更新计划任务

手动执行自动更新脚本：

```powershell
.\scripts\update_daily.ps1
```

安装每天 03:30 自动运行的 Windows 计划任务：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_task.ps1
```

首次全馆同步尚未完成时，计划任务会继续处理队列；完成后自动切换到增量更新。日志保存在 `data/logs/`。

## 存储与安全余量

全馆图片数量和总体积很大。程序默认保留至少 10 GB 磁盘空间；低于该值会暂停，不继续写入。清理或扩容后重新运行 `python .\run.py` 即可继续。

默认使用每秒 10 次请求，低于 The Met 官方公布的每秒 80 次上限。下载并发为 3，元数据并发为 10。

## 数据文件

- `data/met_open_access.sqlite3`：全部元数据、原始 JSON、历史版本、队列和同步水位
- `data/images/pending_edge_review/`：高分辨率、等待四边审核
- `data/images/review_low_resolution/`：分辨率不足
- `data/exports/eligible_objects.csv`：自动版权和类型门禁通过的对象
- `data/exports/pending_edge_review.csv`：等待边缘审核
- `data/exports/sale_candidates.csv`：自动门禁和人工审核均通过
- `data/exports/title_catalog.csv`：已通过图片的视觉要素、关键词和可编辑商品标题
- `data/exports/quarantined_candidates.csv`：低分辨率或后续失效候选
- `data/exports/recent_changes.csv`：最近一万条变化事件
- `data/exports/failures.csv`：请求和下载失败
- `data/exports/runs.csv`：同步运行记录
- `data/exports/auto_status.json`：当前队列进度
- `data/exports/summary.json`：数据库和队列摘要

完整原始元数据保存在 SQLite。CSV 有意保持紧凑，避免每天重写数 GB 的原始 JSON。

## 更新与去重设计

| 情况 | 系统行为 |
|---|---|
| 元数据未变化 | 只更新最后看到时间，不创建重复版本 |
| 元数据变化 | 保存新的 `object_versions` 快照和事件 |
| 原图 URL 变化 | 下载新图并重置边缘审核 |
| 图片二进制变化 | 记录 `image_content_changed` |
| SHA-256 完全相同 | 共用一个本地文件，记录 `duplicate_of_object_id` |
| OA 状态被撤销 | 从可售导出移除，旧文件标记隔离 |
| 网络或下载失败 | 保留队列状态，下次自动重试 |
| 进程中断 | 下次从持久队列继续 |

## 高级手动模式

仍然保留按题材或部门的小规模研究接口，但全馆采集不需要使用它：

```powershell
python .\run.py sync --mode bootstrap --query "landscape painting" --max-objects 20 --download-images
```

## 测试

```powershell
python -m unittest discover -s tests -v
```


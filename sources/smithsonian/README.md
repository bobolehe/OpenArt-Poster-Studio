# Smithsonian Open Access Poster Studio

面向 Smithsonian Open Access CC0 馆藏的独立工作台，完成：

1. 自动发现全部官方数据分片，无需手工设置馆别、分类或搜索词；
2. 从官方 AWS Open Data S3 数据集流式导入全部元数据；
3. 仅保留图片资产本身标有 `usage.access=CC0` 的平面艺术候选；
4. 下载官方最高分辨率 JPEG、校验像素、计算 SHA-256 并去重；
5. 在可视化界面中人工确认作品及四边是否完整；
6. 从元数据和图片提取题材、风格、色板、明暗、横竖版和氛围；
7. 使用“风格 + 题材”在 Amazon.ca 实际搜索多件海报商品并统计通用高频词组；
8. 生成可编辑商品标题，默认排除原作名、艺术家、主色及横竖版描述；
9. 使用 S3 `ETag`、`Last-Modified` 和分片级检查点持续同步更新。

本项目使用独立数据库及图片目录，不与 The Met、AIC 或 CMA 项目混合。

## 官方数据及权利依据

- Smithsonian Open Access FAQ：<https://www.si.edu/openaccess/faq>
- Smithsonian Terms of Use：<https://www.si.edu/termsofuse>
- AWS Open Data Registry：<https://registry.opendata.aws/smithsonian-open-access/>
- 官方 S3 数据根索引：<https://smithsonian-open-access.s3-us-west-2.amazonaws.com/metadata/edan/index.txt>
- 官方数据说明仓库：<https://github.com/Smithsonian/OpenAccess>

Smithsonian 说明，明确标为 CC0 的开放资产可用于商业项目和商品制作，不需要另行取得 Smithsonian 的许可，也不需要支付费用或署名。CC0 标志处理的是版权状态；商标、隐私、公开权等第三方权利仍需按具体内容判断。

程序采用双重证据筛选：

```text
metadata_usage.access 为空或 CC0
至少一个 image media 的 usage.access == CC0
存在官方 JPEG 或 IDS 图片地址
若 objectRights 有内容，必须包含 CC0 / public domain / no known copyright
作品类型或媒介属于绘画、版画、素描、水彩、摄影、海报、地图等平面内容
排除雕塑、器物、珠宝、服饰、标本、化石、音视频等实体或非海报类型
```

每条记录保存原始 JSON、CC0 字段、馆藏页、图片地址、筛选理由、来源分片和来源更新时间，便于逐件复核。

## 数据规模与自动发现

程序不维护人工分类表，而是调用公开 S3 `ListObjectsV2` 自动枚举 `metadata/edan/` 下所有当前分片。2026-08-13 实测快照：

- 53 个 owning unit；
- 13,568 个 line-delimited JSON 分片；
- 元数据对象总大小约 48.2 GB；
- 官方 Registry 标注每周推送新增或更新的元数据及图片。

首次完整导入属于长期任务。程序逐分片提交、保留进度，中断后再次运行同一命令会继续未完成或已变化的分片。图片队列同样可续传，并在磁盘可用空间低于 `config.json` 的保留值时暂停。

## 启动可视化工作台

双击：

```text
start_studio.bat
```

或运行：

```powershell
cd D:\codex\2026-08-13-smithsonian-open-access-studio
python -m pip install -r requirements.txt
python .\studio.py
```

浏览器默认打开 `http://127.0.0.1:8765/`。

在工作台中：

- “开始采集”：启动自动完整同步并继续图片队列；
- “停止采集”：安全终止后台进程，已提交的分片和图片保持有效；
- “待审核”：查看达到最低分辨率的图片；
- “画面完整，通过”：保存人工结论并进入标题工作流；
- “刷新 Amazon 提词”：重新访问 Amazon.ca 当前搜索结果并更新词频证据；
- “已通过”：查看/编辑/复制标题。

## 命令行

完整自动同步：

```powershell
python .\run.py
# 等价于
python .\run.py auto
```

真实小规模测试（枚举完整清单，读取少量艺术馆分片并下载 6 张）：

```powershell
python .\run.py trial --max-items 6
```

人工审核：

```powershell
python .\run.py review --object-id "ld1-..." --decision approved --note "四边完整"
```

重新导出：

```powershell
python .\run.py export
```

## 更新机制

`source_files` 表记录每个官方分片的：

- `source_key`
- `unit_code`
- `etag`
- `last_modified`
- `size`
- `processed_etag`
- `record_count`
- `eligible_count`
- `failure_count`
- `processed_at`

每次刷新清单后只读取新增、变化、失败或尚未完成的分片。分片完整处理成功后才推进 `processed_etag`；传输字节数不符合 `Content-Length` 时视为截断并保留待重试状态。若某条 JSON 解析异常，旧记录不会因该异常被误判为删除。

## 数据目录

- `data/smithsonian_open_access.sqlite3`：元数据、版本历史、来源清单、下载队列、人工审核、视觉分析、Amazon 标题样本和标题草稿；
- `data/images/pending_edge_review/`：分辨率通过、等待人工边缘审核；
- `data/images/review_low_resolution/`：低分辨率隔离区；
- `data/exports/eligible_objects.csv`：权利与类型筛选通过；
- `data/exports/pending_edge_review.csv`：待人工审核；
- `data/exports/sale_candidates.csv`：人工通过；
- `data/exports/title_catalog.csv`：标题、Amazon 查询、样本数和高频词组；
- `data/exports/source_files.csv`：全部官方分片及更新状态；
- `data/exports/failures.csv`：下载或解析失败证据；
- `data/exports/auto_status.json`：实时进度。

## 定时更新

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_task.ps1
```

默认每天 03:45 检查清单；官方数据实际更新频率由 AWS Registry 当前说明决定。

## 测试

```powershell
python -m unittest discover -s tests -v
```

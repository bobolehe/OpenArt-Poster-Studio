# AIC Open Access Poster Studio

面向芝加哥艺术博物馆（Art Institute of Chicago，AIC）CC0 开放馆藏的自动采集、图片审核、视觉要素分析和 Amazon.ca 标题提词工作台。

本项目与 The Met 项目分开保存，使用独立数据库和图片目录，不会混合两个来源的数据。

## 版权与官方数据源

- AIC Open Access Images：<https://www.artic.edu/open-access/open-access-images>
- AIC API 文档：<https://api.artic.edu/docs/>
- 官方完整数据包：<https://artic-api-data.s3.amazonaws.com/artic-api-data.tar.bz2>

程序仅将同时满足以下条件的作品作为候选：

```text
is_public_domain == true
image_id 非空
属于绘画、版画、素描、水彩、摄影、海报等平面艺术
没有需要保守排除的额外版权声明
```

AIC 表示带有 `CC0 Public Domain Designation` 的图片可以免费用于商业和非商业用途。作品可能仍涉及第三方权利，因此程序保留官方作品页、原始版权字段和完整筛选依据供人工核对。

## 启动可视化工作台

双击：

```text
start_studio.bat
```

或者：

```powershell
cd D:\codex\2026-08-13-artic-open-access-studio
python -m pip install -r requirements.txt
python .\studio.py
```

浏览器打开 `http://127.0.0.1:8765/`。

工作台支持：

1. 启动、停止自动数据同步；
2. 查看待审核、已通过、已拒绝和低分辨率图片；
3. 人工确认作品主体和四周边缘是否完整；
4. 提取题材、风格、主色、明暗、横竖版和视觉氛围；
5. 人工补充更具体的英文视觉要素；
6. 使用“风格 + 题材”搜索 Amazon.ca 海报；
7. 从多条商品标题统计通用词组并重新组合商品标题；
8. 保存、编辑、复制标题，并导出来源证据。

商品标题默认不使用原作名、艺术家、主色或横竖版描述。

## 自动获取全部馆藏

```powershell
python .\run.py
```

首次运行自动完成：

1. 检查 AIC 官方完整数据包；
2. 断点下载压缩数据包；
3. 直接流式读取其中的全部 artwork JSON，不解压约 2.5 GB 的临时文件；
4. 将全部馆藏记录写入 SQLite；
5. 根据数据包时间戳，自动用当前 AIC API 覆盖之后发生变化的记录；
6. 在本地执行 CC0 和平面艺术筛选；
7. 将合格图片写入持久下载队列；
8. 严格单线程下载 IIIF 图片，每张至少间隔 1 秒；
9. 检查分辨率、计算 SHA-256、执行完全重复图片去重；
10. 下载中断后再次运行同一命令即可继续。

程序默认按照 AIC 推荐的公开领域大图宽度请求：

```text
https://www.artic.edu/iiif/2/{image_id}/full/1686,/0/default.jpg
```

以后运行会检查官方数据包的 ETag。数据包有变化时重新流式导入并更新、新增或停用记录；数据包没有变化时直接继续未完成的图片队列。

为防止官方数据包的实际更新时间落后于实时 API，程序还会执行“数据包基线 + 当前 API 增量覆盖”：

- 按 `source_updated_at` 获取基线之后变化的**全部**作品，而不是只获取仍为公共领域的作品，因此版权撤回、图片移除和类型变化也能进入本地重新判定；
- 自动拆分时间区间，保证单次搜索不超过 AIC 规定的 10,000 条深分页上限；
- API 增量请求单线程执行并至少间隔 1 秒；
- 只有增量完整成功后才推进 `last_live_refresh`，中断后会自动重叠一天重新获取，数据库按作品 ID 和元数据哈希去重。

数据包和实时增量默认每天检查一次，可在 `config.json` 中调整 `dump_check_hours` 与 `live_refresh_hours`。

如果当前网络直接访问 AIC IIIF 图片触发 Cloudflare `403`，程序会先尝试复用本机 Chrome 连接，再使用屏幕外的 Chrome/Playwright 兜底；程序创建的浏览器页会在本轮结束时关闭。

## 小规模真实测试

不下载完整数据包，先从官方 API 获取100条公开领域作品并下载6张候选图：

```powershell
python .\run.py trial --max-items 6
```

该命令用于安装验证。正式全量采集仍使用 `python .\run.py`。

## 图片审核与标题

图片通过分辨率门禁后进入：

```text
data/images/pending_edge_review/
```

人工通过后，程序按图片风格与题材搜索 Amazon.ca，默认采集最多24条当前商品标题，并只保留通用表达，例如：

```text
wall art
poster print
botanical wall art
farmhouse wall decor
office decor
```

品牌、竞争商品完整标题、艺术家、尺寸和无法确认的材质声明不会进入生成标题。Amazon提词缓存7天，可以在界面点击“刷新 Amazon 提词”更新。

## 主要数据文件

- `data/artic_open_access.sqlite3`：馆藏元数据、原始精简JSON、版本、队列、审核、视觉分析及标题证据
- `data/cache/artic-api-data.tar.bz2`：可断点更新的官方数据包
- `data/images/pending_edge_review/`：分辨率通过、等待边缘审核
- `data/images/review_low_resolution/`：低分辨率隔离图片
- `data/exports/eligible_objects.csv`：CC0与类型门禁通过记录
- `data/exports/pending_edge_review.csv`：等待人工审核
- `data/exports/sale_candidates.csv`：人工通过记录
- `data/exports/title_catalog.csv`：商品标题、Amazon搜索词、样本数和高频词组
- `data/exports/quarantined_candidates.csv`：低分辨率或资格发生变化的候选
- `data/exports/auto_status.json`：自动同步进度

## 更新任务

手动执行：

```powershell
.\scripts\update_daily.ps1
```

安装每天03:45运行的Windows计划任务：

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_task.ps1
```

## 测试

```powershell
python -m unittest discover -s tests -v
```

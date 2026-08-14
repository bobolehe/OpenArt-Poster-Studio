# CMA Open Access Poster Studio

面向克利夫兰艺术博物馆（Cleveland Museum of Art，CMA）CC0 开放馆藏的自动采集、图片审核、视觉要素分析和 Amazon.ca 标题提词工作台。

本项目使用独立数据库和图片目录，不会与 The Met 或 AIC 项目混合数据。

## 官方依据

- Open Access：<https://www.clevelandart.org/open-access>
- Open Access API：<https://openaccess-api.clevelandart.org/>
- API 介绍：<https://www.clevelandart.org/open-access-api>
- Terms and Conditions：<https://www.clevelandart.org/terms-and-conditions>

CMA 明确表示，标记为 `CC0` 的内容可免费用于商业和非商业用途，无需另行请求许可。程序只把同时满足以下条件的作品列为海报候选：

```text
share_license_status == "CC0"
官方 images.print 或备用 images.web 图片地址存在
没有额外版权声明
属于绘画、版画、素描、水彩、摄影等平面艺术
没有匹配雕塑、陶瓷、家具、纺织品、器皿等实体对象类型
```

每条记录均保留官方馆藏页、`share_license_status`、`copyright`、原始精简 JSON 和筛选理由，方便复核。

## 启动工作台

双击：

```text
start_studio.bat
```

或执行：

```powershell
cd D:\codex\2026-08-13-cma-open-access-studio
python -m pip install -r requirements.txt
python .\studio.py
```

浏览器打开 `http://127.0.0.1:8765/`。

工作台支持：

1. 自动获取全部馆藏并继续图片队列；
2. 查看待审核、已通过、已拒绝及低分辨率图片；
3. 人工确认作品主体和四周边缘是否完整；
4. 提取题材、风格、主色、明暗、横竖版及视觉氛围；
5. 人工补充英文视觉要素；
6. 用“风格 + 题材”搜索 Amazon.ca 海报商品；
7. 从多条当前商品标题中统计通用高频词组；
8. 组合商品标题，并默认排除原作名、艺术家、主色和横竖版描述；
9. 保存、修改、复制标题并导出来源证据。

## 自动获取全部馆藏

```powershell
python .\run.py
```

首次运行会：

1. 通过无需密钥的官方 API 按每页最多 1,000 条获取全部馆藏；
2. 将所有元数据、版本和筛选依据写入 SQLite；
3. 在本地执行 CC0 与平面艺术筛选；
4. 将合格图片加入持久队列；
5. 单线程下载官方 `print` JPG，每张至少间隔 1 秒；
6. 检查分辨率、计算 SHA-256 并进行完全重复图片去重；
7. 中断后再次运行同一命令即可继续。

以后运行每天使用官方 `updated_since` 参数获取变化记录，包括版权状态变化；每七天重新扫描全部馆藏以识别删除或停用记录。只有一轮元数据导入完整成功后才推进更新时间，增量同步还会重叠一天以避免边界遗漏。

默认图片类型为官方 `images.print` JPG。实测样本最大边约 3,400px，文件比完整 TIFF 小很多，更适合批量筛选和海报创作。需要原始 TIFF 时可将 `config.json` 中的：

```json
"image_variant": "full"
```

完整 TIFF 通常为数十至数百 MB，应预留足够磁盘空间。

## 小规模真实测试

```powershell
python .\run.py trial --max-items 6
```

该命令从官方 API 获取 100 条带图 CC0 记录并下载 6 张真实候选图，不需要先运行完整馆藏任务。

## 数据文件

- `data/cma_open_access.sqlite3`：元数据、版本、队列、审核、视觉分析和标题证据
- `data/images/pending_edge_review/`：分辨率通过，等待边缘审核
- `data/images/review_low_resolution/`：低分辨率隔离图
- `data/exports/eligible_objects.csv`：版权及类型筛选通过记录
- `data/exports/pending_edge_review.csv`：待人工审核记录
- `data/exports/sale_candidates.csv`：人工审核通过记录
- `data/exports/title_catalog.csv`：标题、Amazon 搜索词、样本数和高频词组
- `data/exports/failures.csv`：历史失败及当前是否已恢复
- `data/exports/auto_status.json`：当前运行进度

## 定时更新

```powershell
.\scripts\update_daily.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_daily_task.ps1
```

计划任务默认每天 03:45 运行。

## 测试

```powershell
python -m unittest discover -s tests -v
```

# The Walters Art Museum Open Access 采集器

此模块读取 Walters 官方静态开放数据：`art.csv`、`media.csv`、`creators.csv`，自动建立本地 SQLite 目录并下载通过筛选的官方原图。

## 官方依据

- 开放数据说明：<https://api.thewalters.org/index.html>
- Rights & Reproductions：<https://thewalters.org/about/policies/rights-reproductions/>
- 官方静态数据仓库：<https://github.com/WaltersArtMuseum/api-thewalters-org>

Walters 对符合条件的公共领域作品数字图像与元数据采用 CC0；官方政策也列出借展、仍受版权保护的年轻艺术家及其他限制作品等例外。因此，本模块不会把“站点整体 CC0”直接等同于每条记录都可用。

## 商售海报候选门槛

记录必须同时满足以下条件才写入 `is_eligible=1`：

1. 图片来自 `https://art.thewalters.org/images/raw/`，且选取主图或最低排序的正面图；
2. 作品字段命中绘画、版画、木刻、素描、手稿单页、地图等平面视觉作品；
3. 雕塑、器皿、珠宝、武器、硬币、家具、装帧、册页整体、陶瓷等实物类型被排除；
4. `CreditLine`、`Description`、`Inscriptions` 不含借展、版权、保留权利、需许可等例外信号；
5. 作品在 1855 年或以前完成，或者全部列名创作者的卒年不晚于 1955 年；这是按 2026 年、life+70 采取的保守门槛；
6. 下载后短边至少 1,200 px 才进入完整边缘人工审核区。

`is_eligible=1` 表示“许可与作品形态候选”。只有同时满足 `image_status=downloaded_resolution_passed`、`manual_edge_review=approved` 且未被去重规则排除时，才进入 `sale_candidates.csv`。

## 当前实测

- 全量读取：21,877 件作品、46,371 条图片媒体、4,059 位创作者；
- 严格门槛通过：7,250 件；
- 排除：13,717 件非平面实物、776 件权利/年代需复核、134 件缺少合格官方正面图；
- 当前真实下载：12 张；5 张通过 1,200 px 短边门槛，7 张进入低分辨率复核区；
- 下载失败：0；SQLite 完整性：`ok`；
- 样图联系表：`D:\codex\2026-08-13-open-access-poster-studio\output\walters-sample-contact-sheet.jpg`。

## 使用

```powershell
cd D:\codex\2026-08-13-open-access-poster-studio\sources\walters

# 小批验证
python run.py trial --max-records 50 --max-items 4

# 全量刷新元数据并续传图片
python run.py auto

# 只导出当前数据库
python run.py export
```

`auto` 每 24 小时检查官方静态 CSV；更新使用临时文件、表头与行数校验，三个文件全部有效后才整体替换。本地已有快照在上游临时故障时继续可用，并把失败原因写入 `data/upstream_status.json`。SQLite 队列保存下载断点，后续运行从未完成项继续。

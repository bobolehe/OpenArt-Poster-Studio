# SS.NET 作者优先开放图片解析器

该来源先作为**作者和作品参考目录**，再将作品可靠匹配到 Met、Art Institute of Chicago、Cleveland Museum of Art、Smithsonian 的官方开放记录。SS.NET 站内图仅作定位参考；商品候选图从匹配后的官方开放图片 URL 获取。

1. 自动发现站内全部作者，不需要设置分类参数。
2. 读取每位作者的旧版目录页，提取中英文名、流派、作品数和分页数。
3. 通过 DBpedia Lookup 补充生卒年、简介和外部证据；`artist_overrides.json` 保存经权威馆藏页核对的少量校正。
4. 应用加拿大非追溯筛选线（`death_year <= 1971`）。
5. 只对入选作者遍历全部作品分页。
6. 保留 SS.NET 图片 URL 作为定位信息；匹配前为 `reference_only` 和 `is_eligible=0`。
7. 对本地开放馆藏目录执行标题、作者、馆藏、年代、尺寸和媒材交叉匹配；标题与作者为硬条件，尺寸冲突为硬排除条件。
8. 将可靠匹配的官方图片下载到质量队列，校验 SHA-256、可解码性、宽高和短边分辨率，再导入统一工作台。

当前实测结果：143 个目录入口（142 位作者、1 个“其他”混合分组）、136 位入选、6 位保护期、8,845 件参考作品、0 个采集失败。当前 235 个开放候选中可靠解析 31 件，31 张官方图片下载成功，29 张通过短边 1,200 px 门槛，2 张进入低分辨率复核区。

关键输出：

- `data/exports/authors_selected.csv`
- `data/exports/qualified_works_ca_reference.csv`
- `data/exports/open_assets_resolved.csv`
- `data/exports/open_assets_pending_review.csv`
- `data/exports/open_assets_low_resolution.csv`
- 项目级验证报告：`../../data/ssnet-validation-report.json`

```powershell
python run.py authors
python run.py enrich
python run.py works
python run.py resolve
python run.py export
python run.py validate
python run.py auto
```

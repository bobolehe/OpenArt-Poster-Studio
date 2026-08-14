# USGS Landsat / Earth As Art

自动读取 USGS EROS Media Gallery 的完整 Earth As Art 目录，逐页保存描述、关键词、坐标、传感器和官方 JPG/TIF 下载地址。JPG 为 ZIP 时自动解包。官方 Earth As Art 下载图包含黑色说明版式及 USGS/NASA 标识，因此程序不会把该原版直接作为成交候选图；它会识别中央影像面板，生成不含页眉、说明文字、页脚和机构标识的 `art_only_crop_v1` 派生图，再执行图片完整性、SHA-256、尺寸和短边质量检查。

每次派生都会写入 SQLite 的 `image_derivations` 表，保留来源 URL、源文件 SHA-256、源尺寸、裁剪坐标、输出 SHA-256、算法版本和时间。裁剪识别失败时该图片进入失败/复核队列，不会作为候选图保存。

```powershell
python run.py trial --max-records 10 --max-items 1
python run.py auto
python run.py export
```

证据页：

- https://eros.usgs.gov/media-gallery
- https://www.usgs.gov/faqs/are-there-any-restrictions-use-or-redistribution-landsat-data
- https://www.usgs.gov/faqs/are-landsat-data-cloud-still-considered-be-within-public-domain

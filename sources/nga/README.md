# National Gallery of Art Open Access

使用 National Gallery of Art 官方每日更新的 GitHub Open Data CSV，并且只采用 `published_images.openaccess=1` 的官方 IIIF 图片。再按作品类型和媒材筛出适合实体海报的平面作品。

```powershell
python run.py trial --max-records 100 --max-items 4
python run.py auto
python run.py export
```

证据页：

- https://www.nga.gov/artworks/free-images-and-open-access
- https://github.com/NationalGalleryOfArt/opendata

# Wikimedia Commons CC0 collector

This source discovers children, game and motivational poster material through the official Wikimedia Commons MediaWiki API.

Strict admission rules:

- per-file `LicenseShortName=CC0`;
- no attribution requirement and no `Restrictions` value;
- official `commons.wikimedia.org` file page and `upload.wikimedia.org` original;
- raster image MIME only;
- brand, logo, advertising/contact, military, AI/style-reference and theme-semantic screens;
- exact and near-duplicate checks are completed by the unified poster hub.

The browser trial manifest is an auditable small fixture captured from live Commons file pages. Normal `auto` runs use the API and preserve previously verified records when ranked search results change.

```powershell
python run.py trial --max-records 20 --max-items 5
python run.py auto --max-items 20
```

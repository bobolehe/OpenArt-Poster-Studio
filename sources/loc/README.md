# Library of Congress Free to Use and Reuse

使用 Library of Congress 官方 `Free to Use and Reuse` 数据包。该数据包包含 2,610 条馆员策展记录及对应图片清单；更新时自动重新读取完整元数据和 manifest，并通过 SQLite 队列续传图片。

```powershell
python run.py trial --max-records 100 --max-items 4
python run.py auto
python run.py export
```

证据页：

- https://www.loc.gov/free-to-use/
- https://data.labs.loc.gov/free-to-use/
- https://www.loc.gov/apis/json-and-yaml/

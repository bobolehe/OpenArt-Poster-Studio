# OpenArt Poster Studio 远程协作

项目分为两部分：

- **代码与配置模板**：使用 GitHub 私有仓库协作。
- **数据库和图片**：体积较大，并且 SQLite 不适合多人同时通过 Git 合并，建议由一台主机集中保存。

## 方案一：共享同一个工作台（推荐）

适合多人一起审核图片、采用或排除作品、生成标题。

1. 选择一台持续在线的 Windows 电脑作为主机。
2. 主机安装 Tailscale，并邀请协作者加入同一个私有网络。
3. 主机双击 `start_shared_studio.bat`。
4. 在主机执行 `ipconfig` 或查看 Tailscale 地址，例如 `100.x.x.x`。
5. 协作者浏览器访问 `http://100.x.x.x:8765/`。

这样所有人操作的是同一份数据库和图片，审核状态会立即统一。该共享地址只用于局域网或 Tailscale 私有网络。

## 方案二：协作修改代码

在 GitHub 新建一个空的 **Private repository**，然后在项目目录执行：

```powershell
git remote add origin https://github.com/你的账号/openart-poster-studio.git
git branch -M main
git push -u origin main
```

邀请协作者：GitHub 仓库进入 `Settings > Collaborators > Add people`。

日常协作流程：

```powershell
git pull --rebase
git checkout -b feature/功能名称
# 修改并测试
git add .
git commit -m "feat: 功能说明"
git push -u origin feature/功能名称
```

然后在 GitHub 创建 Pull Request，审核后合并到 `main`。

## 新电脑初始化

```powershell
git clone https://github.com/你的账号/openart-poster-studio.git
cd openart-poster-studio
powershell -ExecutionPolicy Bypass -File setup.ps1
start_studio.bat
```

`config.json`、数据库、图片、日志和导出文件已加入 `.gitignore`，不会进入代码仓库。新电脑可以重新采集来源数据，也可以从主机复制数据目录。

## 数据备份

停止采集后备份以下内容：

- `config.json`
- `data/`
- `sources/*/data/`
- 系统设置中指定的外部图片目录

建议每天由主机生成一次压缩备份并保存到 NAS、OneDrive 或移动硬盘；代码继续由 GitHub 管理。

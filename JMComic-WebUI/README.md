# JMComic WebUI

默认只监听 `127.0.0.1` 的本地漫画书库界面，可由 Mac 本机网页临时开启受保护的家庭局域网访问。它与 `JMComic-Crawler-Python` 解耦，只通过 `jmcomic.download_album()`、动态下载选项和任务适配器调用下载器；没有修改上游源码。

## 启动

在项目根目录执行：

```bash
./JMComic-WebUI/start.sh
```

然后打开 <http://127.0.0.1:8765>。启动脚本默认使用已有的 `JMComic-Crawler-Python/.venv/bin/python`，因为它包含 Pillow 和 `jmcomic` 运行时。

Windows 可双击项目根目录的 `启动WebUI-Windows.cmd`，或在 PowerShell 中运行：

```powershell
.\JMComic-WebUI\start-windows.ps1
```

Windows 默认使用 `JMComic-Crawler-Python\.venv\Scripts\python.exe`。设置
`$env:JM_WEBUI_PORT=8766` 后启动可更换端口。7z 导出会查找 `7z.exe`/`7zz.exe`
以及 7-Zip 默认安装目录；仓库中的 `bin/7zz` 是 macOS 程序，不会在 Windows 上执行。

可通过环境变量调整监听端口或 Python：

```bash
JM_WEBUI_PORT=8766 ./JMComic-WebUI/start.sh
JM_WEBUI_PYTHON=/path/to/python ./JMComic-WebUI/start.sh
```

### 家庭局域网与移动设备

保留 `start.sh` 作为仅本机入口。启动后，在 Mac Safari 首页点击“远程连接”，管理页会显示当前监听地址、移动端访问地址、允许网段和配对容量。确认没有运行中或等待中的下载任务后，点击“启动局域网远程连接”；页面会在服务受控重启后自动恢复。

本次切换只对当前运行有效，不会安装或修改 LaunchAgent。终端入口仍保留作为高级备用方式：

```bash
./JMComic-WebUI/start-lan.sh
```

网页和脚本都会自动识别当前 Mac 的 RFC1918 局域网 IPv4 地址，遇到 VPN 默认路由时回退扫描 `en0`–`en9`；局域网模式只允许本机与同一 `/24` 家庭网段。一次性四位 PIN 首次成功配对后立即作废；默认最多保留 2 台有效设备，Mac 管理页可将上限调整为 1–20。新配对设备会显示其当时使用的已失效 PIN，升级前的旧设备显示“旧版本未记录”。

`/admin.html`、管理脚本和所有管理 API 始终只接受 Mac 回环来源，已配对的 iPad/iPhone 也不能访问。设备长期认证使用 HttpOnly Cookie 中的随机令牌，界面和 API 都不返回令牌。不要配置路由器端口转发，也不要在公共 Wi-Fi 使用 HTTP 模式。

登录后自动运行的安装与可恢复卸载入口：

```bash
./JMComic-WebUI/scripts/install-launch-agent.sh
./JMComic-WebUI/scripts/uninstall-launch-agent.sh
```

安装脚本只使用当前用户的 LaunchAgent；卸载时会把配置改名保留为 `.disabled`，不会直接删除。执行安装前应先停止手动启动的 8765 服务。

项目已附带从 7-Zip 官方发布页取得的 macOS arm64 控制台二进制 `bin/7zz`（26.02），导出器会优先使用它；也会识别系统中的 `7z`、`7zz`、`/opt/homebrew/bin/7zz` 和 `/usr/local/bin/7zz`。如果这些位置都没有可执行文件，任务会明确失败并提示安装，不会静默改用 ZIP。

## 已实现边界

- 启动扫描 `downloads/`，忽略 `.incoming/`，缩略图写入 `data/thumbnails/`。
- 增量扫描按目录内部文件指纹工作；详情页可强制重新检查单本。下载完成后从 `.part` 临时目录验证、原子改名进入正式书库，并把媒体文件设为只读。POSIX 系统同时收紧目录权限；Windows 的 `chmod` 不能锁定目录本身，因此不把目录描述为不可写。
- 封面墙按 5/4/3/2 列响应式断点展示，封面懒加载并使用独立缩略图缓存；超过 36 本自动分页，统计由后端聚合。
- 阅读器在新标签页打开，优先适合界面大小，空间允许时双页显示；标题栏和工具栏自动隐藏，支持适合宽度/大小、JM545789 分册选择、页面缩略图和左右方向键。
- 选择模式支持普通点击、Command/Control 点击、Shift 连选、Command/Control+A、Esc 退出。
- 7z 导出使用普通压缩等级 `-mx=5`，任务可取消、失败重试、查看历史和在系统文件管理器中显示。
- 备注、整数评分 1–6（6 为 5 星+）、自动标签和人工锁定标签写入 SQLite，并进入全文索引数据。
- 隐藏只改数据库状态；主页没有删除入口。下载失败的 `.part` 目录会保留供继续处理或人工检查。
- 损坏、空章节、空漫画、未支持文件和异常文件大小只标记，不自动修复、重下或删除。
- 备份/恢复包含书库数据、阅读进度、标签别名、任务历史、隐藏和设置；写入前校验且使用原子文件替换，不包含缩略图。
- 随机看看每次生成 3 个 `1–1500000` 的 JM 编号，通过已部署的 JM 客户端在线查询本子详情并把封面缓存到 `data/discover_covers/`；不会从本地书库生成候选。无效编号会跳过，短时间内已展示或标记不推荐的编号会避开。
- 任务中心支持按状态/类型筛选、取消、失败重试和清理已完成记录；时间显示为本地时间，进度前后端均限制在 0–100%。
- 批量下载脚本也使用 `.incoming/*.part`、图片验证、只读权限、原子入库和 WebUI 增量扫描通知；现有正式库的权限可先用 `python3 JMComic-WebUI/scripts/repair-library-readonly.py` 预览，再由用户明确加 `--apply` 修复。
- 局域网入口强制允许网段、一次性 PIN、持久设备令牌、设备撤销、同源校验和 CSRF；未配对请求不能读取 API、原图、缩略图或导出文件。认证文件位于 `data/auth/`，权限为当前用户独占，不进入普通 WebUI 备份。
- iPad `768×1024` 竖屏基准保持 4 列/36 本；窄窗口按真实列数降为 3/2 列。移动端提供触摸筛选面板、安全区域、动态视口、iPhone 两列与底部导航、阅读器触摸点击区和“下载到此设备”。
- 已提供 Manifest、180/192/512px 图标，可从 iPad/iPhone Safari 添加到主屏幕；首版不注册 Service Worker，也不缓存漫画原图或 7z。

## 目录

```text
JMComic-WebUI/
├── backend/                 # 标准库 HTTP API、SQLite、扫描/下载/导出服务
├── frontend/                # 无 CDN 的原生 HTML/CSS/JS
├── data/                    # library.db、缩略图、备份和候选池
├── docs/                    # 设计、架构、数据模型和媒体扩展文档
├── start-windows.ps1        # Windows PowerShell 本机入口
├── start.sh                 # 仅本机入口
└── start-lan.sh             # 受保护的家庭局域网入口
```

## 安全约束

所有漫画媒体接口只接受数据库中的漫画项 ID 和页码，再把相对路径解析到允许的 `downloads/` 根目录内；不会把任意本地路径直接当作 URL。正式媒体文件设为只读，Web UI 默认只绑定本机。

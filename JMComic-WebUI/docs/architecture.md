# 架构说明

## 边界

```text
浏览器
  │ 127.0.0.1 / JSON + 媒体接口
  ▼
JMComic-WebUI backend
  ├─ SQLite 索引与用户状态
  ├─ Scanner：只读扫描 downloads/
  ├─ ThumbnailService：写 data/thumbnails/
  ├─ DownloaderService：调用 jmcomic 稳定 API，输出 downloads/.incoming/*.part/
  ├─ ExportService：调用 7z/7zz，输出 exports/*.7z
  └─ 媒体类型注册点（当前仅 ComicItem）
       │
       ├─ downloads/                 正式书库，只读
       ├─ downloads/.incoming/       下载临时区，不进入索引
       ├─ JMComic-Crawler-Python/    上游下载器，不修改
       └─ JMComic-WebUI/data/        Web UI 数据、缓存、备份
```

默认服务地址为 `127.0.0.1:8765`。HTTP 服务使用 Python 标准库，前端资源全部本地提供，无 CDN。

## 下载状态机

```text
waiting → running → completed
                 ├→ failed   → retry
                 └→ cancelled（保留 .part）
```

下载任务为每个候选建立独立 `.part` 根目录。JM 下载器回调只更新任务，不让浏览器直接接触临时目录。完成后检查图片数量，再在同一文件系统内 `os.replace` 到正式目录并设置只读权限。

## 扫描策略

启动时扫描所有正式顶层目录；普通扫描使用目录内部文件的指纹（相对路径、大小、内部修改时间）跳过未变化项，不再只依赖根目录 `mtime_ns`。下载完成、手动重新扫描和未来文件监控都可以传入变化目录集合；详情页的“重新检查本书”会通过 `POST /api/library/{id}/rescan` 强制检查该目录及全部图片。每本漫画的页面顺序、封面相对路径、问题 JSON 和媒体类型都持久化，扫描时只重建自动标签，手动锁定标签不被覆盖。

批量下载脚本与 WebUI 下载服务共用同一入库约束：先写 `downloads/.incoming/*.part`，验证图片可读后设置只读权限，再使用同磁盘 `os.replace()` 进入正式目录，并尽力通知本机 WebUI 做增量扫描。重复 JM 编号在下载开始前被拒绝，失败或取消的 `.part` 保留供人工处理。

任务中心支持按状态和类型查询、清理已完成/已取消记录；清理只删除 SQLite 任务历史，不删除 7z 文件或漫画媒体。

## 安全路径策略

客户端只传 item ID、页码和任务 ID。后端从 SQLite 取相对路径，再 `resolve()` 后检查 `relative_to(downloads_root)`；媒体接口不会接收可任意读取的文件路径。导出和 Finder 显示同样只接受数据库任务记录或书库记录。

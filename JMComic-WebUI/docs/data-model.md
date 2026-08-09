# 数据模型

SQLite 位于 `data/library.db`，使用 WAL 和 `schema_version` 元数据，为后续迁移保留入口。

| 表 | 用途 |
|---|---|
| `library_items` | 统一 `LibraryItem` 基础字段：`media_type`、编号、标题、目录、封面、页数、大小、目录 `fingerprint`、问题、隐藏、评分、备注 |
| `pages` | 漫画的稳定页序和相对路径；读取页面只用 item ID + page index |
| `tags` | 规范化标签、角色/作品/IP/主题类别、来源和待确认状态 |
| `item_tags` | 漫画与标签关系，含 `auto/manual`、`locked` 和置信度 |
| `aliases` | 本地别名词典；重扫时自动标签经过别名归并 |
| `library_fts` | 搜索索引内容；包含编号、标题、作者、备注、标签的组合文本 |
| `tasks` | 扫描、下载、导出任务状态、进度、当前文件、错误和重试参数 |
| `recommendations` | 随机看看候选、最近展示时间、展示次数和不再推荐状态 |
| `actions` | 隐藏/恢复/安全回收等未来可撤销操作的审计记录 |
| `meta` | schema 版本、最近扫描时间等 Web UI 元数据 |

`library_items.fingerprint` 由目录内文件的相对路径、字节数和内部 `mtime_ns` 计算，用于增量扫描；数据库启动时会将旧库从 schema 1 自动迁移到 schema 2。JM545789 这类多册漫画仍使用一个 `LibraryItem`，页面接口额外按 `(P1)-...` 一级目录返回 `books[]`，阅读器据此切换册次。

当前 `ComicItem` 通过 `media_type='comic'` 存储。未来的视频和电子书沿用 `library_items`、标签、评分、隐藏和任务表，再通过各自 metadata adapter / viewer 注册器扩展，不需要改写首页查询模型。

## 评分

UI 显示“未评分”、1–5 星和特别样式“5 星+”；数据库用 `0–6`，不存半星。

## 问题记录

`issues_json` 是扫描发现的结构化数组，例如 `empty_comic`、`empty_chapter`、`unreadable_image`、`unsupported_file`、`abnormal_size`。`issue_ignored` 仅代表用户暂时接受问题，不改变原始文件，也不抑制详情页审计信息。

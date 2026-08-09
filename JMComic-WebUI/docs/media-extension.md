# 多媒体扩展边界

## 统一接口

```text
LibraryItem
├── media_type: comic | video | ebook
├── title / external_id / cover / note / rating / tags / hidden
├── metadata_json
└── media adapter
    ├── ComicAdapter    pages + adaptive single/double-page reader
    ├── VideoAdapter    duration + player entry（未来）
    └── EbookAdapter    format + reader entry（未来）
```

首页只依赖统一列表字段、标签、评分、隐藏和缩略图接口。详情页根据 `media_type` 注册不同的内容区和打开动作；第一版只注册 ComicAdapter。漫画阅读器在新浏览器标签页打开，使用受控 item ID 读取页面；视频播放和电子书阅读器暂不实现。

## 未来注册点

1. `media_type` 对应的扫描器：发现目录、抽取元数据、报告问题。
2. `metadata_json` 的适配器：保存媒体特有字段，不污染通用表。
3. `pages` 的同类资源表或媒体资源迭代器：前端仍使用受控的资源 ID。
4. viewer/player 组件注册表：详情页按钮只调用当前类型的 `open()`。
5. 导出器按媒体类型选择归档内容，但沿用任务中心和进度模型。

这样新增视频或电子书只需添加适配器和组件，不需要重写书库首页、搜索、标签和隐藏机制。

# 连续条漫处理模块

该模块用于自然排序章节和图片，并以流式方式把同一章节的切片上下拼接后重新切片。处理过程中不会生成整话巨型长图，也不会修改源漫画。

## 分析目录

```zsh
cd "/Users/wang/Documents/Codex/Codex Proj/jm下载/JMComic-WebUI"
../JMComic-Crawler-Python/.venv/bin/python -m continuous_comic \
  "../downloads/1081229 催眠手機 催眠手機" \
  --analyze-only
```

## 生成连续切片

```zsh
cd "/Users/wang/Documents/Codex/Codex Proj/jm下载/JMComic-WebUI"
../JMComic-Crawler-Python/.venv/bin/python -m continuous_comic \
  "../downloads/1081229 催眠手機 催眠手機" \
  "/path/to/output" \
  --target-height 8192 \
  --format jpg \
  --quality 92
```

输出目录必须为空。程序按章节生成子目录，并在根目录生成 `manifest.json` 和 `处理报告.md`。

## 参数

- `--target-height`：每张派生图片的目标高度，默认 8192。
- `--format`：`jpg`、`webp` 或 `png`。
- `--quality`：JPEG/WebP 编码质量。
- `--width-mode pad`：窄图居中补白，宽图只向下缩小。
- `--width-mode resize`：所有宽度不同的图片统一缩放到章节常见宽度。

源文件始终只读；所有输出均为可删除、可重新生成的派生文件。

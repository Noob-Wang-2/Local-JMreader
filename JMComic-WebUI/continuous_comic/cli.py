from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from .processor import analyze_library, process_library


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="连续条漫自然排序、流式拼接与重新切片")
    parser.add_argument("source", type=Path, help="源漫画目录")
    parser.add_argument("output", type=Path, nargs="?", help="输出目录")
    parser.add_argument("--analyze-only", action="store_true", help="只分析，不生成图片")
    parser.add_argument("--target-height", type=int, default=8192, help="输出图片目标高度，默认 8192")
    parser.add_argument("--format", choices=("jpg", "webp", "png"), default="jpg", help="输出格式")
    parser.add_argument("--quality", type=int, default=92, help="JPEG/WebP 质量，默认 92")
    parser.add_argument("--width-mode", choices=("pad", "resize"), default="pad", help="宽度不一致时补边或缩放")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.analyze_only:
        analyses = analyze_library(args.source)
        print(json.dumps([asdict(value) for value in analyses], ensure_ascii=False, indent=2))
        return 0
    if args.output is None:
        raise SystemExit("生成图片时必须提供输出目录")

    def show_progress(index: int, total: int, title: str) -> None:
        print(f"[{index}/{total}] {title}", flush=True)

    result = process_library(
        args.source,
        args.output,
        target_height=args.target_height,
        output_format=args.format,
        quality=args.quality,
        width_mode=args.width_mode,
        progress=show_progress,
    )
    print(
        f"完成：{len(result.chapters)} 话，{result.source_images} 张原图 → "
        f"{result.output_images} 张输出，{result.output_total_bytes / 1024 / 1024:.1f}MB"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

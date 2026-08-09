from __future__ import annotations

import json
import shutil
import uuid
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable

from PIL import Image

from .sorting import natural_path_key, natural_text_key


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class Chapter:
    chapter_id: str
    title: str
    source_dir: Path
    files: tuple[Path, ...]


@dataclass(frozen=True)
class ChapterAnalysis:
    chapter_id: str
    title: str
    source_images: int
    common_width: int
    width_consistency: float
    min_height: int
    max_height: int
    source_total_height: int


@dataclass(frozen=True)
class ChapterResult:
    chapter_id: str
    title: str
    source_images: int
    output_images: int
    target_width: int
    normalized_total_height: int
    output_total_bytes: int
    output_dir: str


@dataclass(frozen=True)
class LibraryResult:
    source_root: str
    output_root: str
    target_height: int
    output_format: str
    chapters: tuple[ChapterResult, ...]
    created_at: str

    @property
    def source_images(self) -> int:
        return sum(chapter.source_images for chapter in self.chapters)

    @property
    def output_images(self) -> int:
        return sum(chapter.output_images for chapter in self.chapters)

    @property
    def output_total_bytes(self) -> int:
        return sum(chapter.output_total_bytes for chapter in self.chapters)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _iter_images(root: Path, *, recursive: bool) -> Iterable[Path]:
    candidates = root.rglob("*") if recursive else root.iterdir()
    for path in candidates:
        try:
            relative_parts = path.relative_to(root).parts
        except ValueError:
            continue
        if (
            path.is_file()
            and not path.is_symlink()
            and path.suffix.lower() in IMAGE_EXTENSIONS
            and not any(part.startswith(".") for part in relative_parts)
        ):
            yield path


def discover_chapters(source_root: Path) -> tuple[Chapter, ...]:
    source_root = source_root.resolve()
    if not source_root.is_dir():
        raise FileNotFoundError(f"找不到漫画目录：{source_root}")

    chapters: list[Chapter] = []
    root_files = tuple(sorted(_iter_images(source_root, recursive=False), key=lambda path: natural_path_key(path, source_root)))
    if root_files:
        chapters.append(Chapter("__root__", "根目录", source_root, root_files))

    child_dirs = sorted(
        (path for path in source_root.iterdir() if path.is_dir() and not path.is_symlink() and not path.name.startswith(".")),
        key=lambda path: natural_text_key(path.name),
    )
    for child in child_dirs:
        files = tuple(sorted(_iter_images(child, recursive=True), key=lambda path: natural_path_key(path, child)))
        if files:
            chapters.append(Chapter(child.name, child.name, child, files))

    if not chapters:
        raise ValueError(f"目录中没有可处理的图片：{source_root}")
    return tuple(chapters)


def _image_size(path: Path) -> tuple[int, int]:
    with Image.open(path) as image:
        return image.size


def analyze_chapter(chapter: Chapter) -> ChapterAnalysis:
    sizes = [_image_size(path) for path in chapter.files]
    widths = Counter(width for width, _ in sizes)
    common_width, common_count = widths.most_common(1)[0]
    heights = [height for _, height in sizes]
    return ChapterAnalysis(
        chapter_id=chapter.chapter_id,
        title=chapter.title,
        source_images=len(chapter.files),
        common_width=common_width,
        width_consistency=common_count / len(sizes),
        min_height=min(heights),
        max_height=max(heights),
        source_total_height=sum(heights),
    )


def analyze_library(source_root: Path) -> tuple[ChapterAnalysis, ...]:
    return tuple(analyze_chapter(chapter) for chapter in discover_chapters(source_root))


def _flatten_to_rgb(image: Image.Image, background: tuple[int, int, int]) -> Image.Image:
    if image.mode in {"RGBA", "LA"} or "transparency" in image.info:
        rgba = image.convert("RGBA")
        flattened = Image.new("RGB", rgba.size, background)
        flattened.paste(rgba, mask=rgba.getchannel("A"))
        return flattened
    return image.convert("RGB")


def _normalize_image(
    path: Path,
    target_width: int,
    width_mode: str,
    background: tuple[int, int, int],
) -> Image.Image:
    with Image.open(path) as source:
        source.load()
        image = _flatten_to_rgb(source, background)

    if image.width == target_width:
        return image
    if width_mode == "resize":
        target_height = max(1, round(image.height * target_width / image.width))
        resized = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
        image.close()
        return resized
    if image.width > target_width:
        target_height = max(1, round(image.height * target_width / image.width))
        resized = image.resize((target_width, target_height), Image.Resampling.LANCZOS)
        image.close()
        return resized

    canvas = Image.new("RGB", (target_width, image.height), background)
    canvas.paste(image, ((target_width - image.width) // 2, 0))
    image.close()
    return canvas


def _save_image(
    image: Image.Image,
    destination: Path,
    output_format: str,
    quality: int,
) -> None:
    output_format = output_format.lower()
    temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
    if output_format in {"jpg", "jpeg"}:
        image.save(temporary, format="JPEG", quality=quality, optimize=False, progressive=True)
    elif output_format == "webp":
        image.save(temporary, format="WEBP", quality=quality, method=4)
    elif output_format == "png":
        image.save(temporary, format="PNG", compress_level=6)
    else:
        raise ValueError(f"不支持的输出格式：{output_format}")
    temporary.replace(destination)


class _StreamingSliceWriter:
    def __init__(
        self,
        output_dir: Path,
        target_width: int,
        target_height: int,
        output_format: str,
        quality: int,
        background: tuple[int, int, int],
    ) -> None:
        self.output_dir = output_dir
        self.target_width = target_width
        self.target_height = target_height
        self.output_format = "jpg" if output_format.lower() == "jpeg" else output_format.lower()
        self.quality = quality
        self.background = background
        self.canvas = Image.new("RGB", (target_width, target_height), background)
        self.filled = 0
        self.output_count = 0
        self.total_height = 0
        self.total_bytes = 0

    def append(self, image: Image.Image) -> None:
        source_y = 0
        while source_y < image.height:
            available = self.target_height - self.filled
            take = min(available, image.height - source_y)
            region = image.crop((0, source_y, self.target_width, source_y + take))
            self.canvas.paste(region, (0, self.filled))
            region.close()
            source_y += take
            self.filled += take
            self.total_height += take
            if self.filled == self.target_height:
                self._flush(full=True)

    def _flush(self, *, full: bool) -> None:
        if not self.filled:
            return
        output_image = self.canvas if full else self.canvas.crop((0, 0, self.target_width, self.filled))
        self.output_count += 1
        destination = self.output_dir / f"{self.output_count:05d}.{self.output_format}"
        _save_image(output_image, destination, self.output_format, self.quality)
        self.total_bytes += destination.stat().st_size
        if output_image is not self.canvas:
            output_image.close()
        self.canvas.close()
        self.canvas = Image.new("RGB", (self.target_width, self.target_height), self.background)
        self.filled = 0

    def finish(self) -> None:
        self._flush(full=False)
        self.canvas.close()


def process_chapter(
    chapter: Chapter,
    output_root: Path,
    *,
    target_height: int,
    output_format: str,
    quality: int,
    width_mode: str,
    background: tuple[int, int, int],
) -> ChapterResult:
    analysis = analyze_chapter(chapter)
    final_dir = output_root / chapter.chapter_id
    if final_dir.exists():
        raise FileExistsError(f"输出章节已存在：{final_dir}")
    temporary_dir = output_root / f".processing-{uuid.uuid4().hex}"
    temporary_dir.mkdir(parents=False)
    writer = _StreamingSliceWriter(
        temporary_dir,
        analysis.common_width,
        target_height,
        output_format,
        quality,
        background,
    )
    try:
        for path in chapter.files:
            image = _normalize_image(path, analysis.common_width, width_mode, background)
            try:
                writer.append(image)
            finally:
                image.close()
        writer.finish()
        temporary_dir.replace(final_dir)
    except Exception:
        writer.canvas.close()
        shutil.rmtree(temporary_dir, ignore_errors=True)
        raise

    return ChapterResult(
        chapter_id=chapter.chapter_id,
        title=chapter.title,
        source_images=len(chapter.files),
        output_images=writer.output_count,
        target_width=analysis.common_width,
        normalized_total_height=writer.total_height,
        output_total_bytes=writer.total_bytes,
        output_dir=final_dir.name,
    )


def _write_manifest(result: LibraryResult, output_root: Path) -> None:
    payload = asdict(result)
    payload["summary"] = {
        "chapters": len(result.chapters),
        "source_images": result.source_images,
        "output_images": result.output_images,
        "output_total_bytes": result.output_total_bytes,
    }
    temporary = output_root / ".manifest.json.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(output_root / "manifest.json")


def _write_report(result: LibraryResult, output_root: Path) -> None:
    lines = [
        "# 连续条漫处理报告",
        "",
        f"- 源目录：`{result.source_root}`",
        f"- 输出目录：`{result.output_root}`",
        f"- 创建时间：{result.created_at}",
        f"- 章节数：{len(result.chapters)}",
        f"- 原始切片：{result.source_images}",
        f"- 输出切片：{result.output_images}",
        f"- 目标高度：{result.target_height}px",
        f"- 输出格式：{result.output_format}",
        f"- 输出大小：{result.output_total_bytes / 1024 / 1024:.1f}MB",
        "",
        "## 章节明细",
        "",
        "| 章节 | 原图 | 输出 | 宽度 | 合并总高度 | 输出大小 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for chapter in result.chapters:
        lines.append(
            f"| {chapter.title.replace('|', '｜')} | {chapter.source_images} | {chapter.output_images} | "
            f"{chapter.target_width}px | {chapter.normalized_total_height}px | {chapter.output_total_bytes / 1024 / 1024:.1f}MB |"
        )
    temporary = output_root / ".处理报告.md.tmp"
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    temporary.replace(output_root / "处理报告.md")


def process_library(
    source_root: Path,
    output_root: Path,
    *,
    target_height: int = 8192,
    output_format: str = "jpg",
    quality: int = 92,
    width_mode: str = "pad",
    background: tuple[int, int, int] = (255, 255, 255),
    progress: ProgressCallback | None = None,
) -> LibraryResult:
    if target_height < 256:
        raise ValueError("目标高度不能小于 256 像素")
    if output_format.lower() not in {"jpg", "jpeg", "webp", "png"}:
        raise ValueError("输出格式必须是 jpg、webp 或 png")
    if not 1 <= quality <= 100:
        raise ValueError("quality 必须在 1–100 之间")
    if width_mode not in {"pad", "resize"}:
        raise ValueError("width_mode 必须是 pad 或 resize")

    source_root = source_root.resolve()
    output_root = output_root.resolve()
    if output_root == source_root or source_root in output_root.parents:
        raise ValueError("输出目录不能位于源漫画目录内")
    if output_root.exists() and any(output_root.iterdir()):
        raise FileExistsError(f"输出目录不是空目录：{output_root}")
    output_root.mkdir(parents=True, exist_ok=True)

    chapters = discover_chapters(source_root)
    results: list[ChapterResult] = []
    for index, chapter in enumerate(chapters, start=1):
        if progress:
            progress(index, len(chapters), chapter.title)
        results.append(
            process_chapter(
                chapter,
                output_root,
                target_height=target_height,
                output_format=output_format,
                quality=quality,
                width_mode=width_mode,
                background=background,
            )
        )

    result = LibraryResult(
        source_root=str(source_root),
        output_root=str(output_root),
        target_height=target_height,
        output_format="jpg" if output_format.lower() == "jpeg" else output_format.lower(),
        chapters=tuple(results),
        created_at=utc_now(),
    )
    _write_manifest(result, output_root)
    _write_report(result, output_root)
    return result

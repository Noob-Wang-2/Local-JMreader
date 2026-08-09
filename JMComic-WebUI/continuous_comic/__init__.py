"""Utilities for detecting, ordering, merging, and re-slicing vertical comics."""

# Keep the lightweight sorting helpers importable by the scanner even when the
# optional image-processing runtime is unavailable. Processor APIs live in
# continuous_comic.processor and load Pillow only when the tool is used.
from .sorting import natural_path_key, natural_text_key

__all__ = [
    "natural_path_key",
    "natural_text_key",
]

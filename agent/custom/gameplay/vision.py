from pathlib import Path

import numpy as np
from PIL import Image

PROJECT = Path(__file__).resolve().parents[3]
BASE = (PROJECT / "assets" if (PROJECT / "assets/interface.json").is_file() else PROJECT) / "resource/base"
if not BASE.is_dir():
    BASE = Path.cwd() / "resource/base"


def image_at(path):
    try:
        with Image.open(path) as img:
            return np.asarray(img.convert("RGB"))[:, :, ::-1].copy()
    except OSError:
        return None


def match_template(image, template):
    """按通道去均值的归一化互相关。只在小 ROI 中使用，滑窗是只读视图。"""
    h, w = template.shape[:2]
    pixels = image.astype(np.float32)
    pattern = template.astype(np.float32)
    pattern -= pattern.mean(axis=(0, 1), dtype=np.float64)
    views = np.lib.stride_tricks.sliding_window_view(pixels, (h, w), axis=(0, 1))
    dot = np.einsum("ijcyx,yxc->ij", views, pattern)

    def sums(array):
        table = np.pad(array.cumsum(0, dtype=np.float64).cumsum(1), ((1, 0), (1, 0), (0, 0)))
        return table[h:, w:] - table[:-h, w:] - table[h:, :-w] + table[:-h, :-w]

    variance = (sums(pixels * pixels) - sums(pixels) ** 2 / (h * w)).sum(axis=2)
    norm = np.sqrt(np.maximum(variance, 0) * np.sum(pattern * pattern, dtype=np.float64))
    return np.divide(dot, norm, out=np.zeros_like(norm), where=norm > 0)


def best(scores):
    y, x = np.unravel_index(scores.argmax(), scores.shape)
    return float(scores[y, x]), (int(x), int(y))

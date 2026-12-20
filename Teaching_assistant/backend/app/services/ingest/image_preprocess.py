"""基于纯 Pillow 的图像软件预处理（可选 OpenCV 四点透视矫正）。"""

from dataclasses import dataclass
from typing import Literal

from PIL import (
    Image,
    ImageChops,
    ImageEnhance,
    ImageFilter,
    ImageMath,
    ImageOps,
    ImageStat,
)

MAX_PIXEL_AREA = 25_000_000
MAX_EDGE_PX = 2048
UPSCALE_TRIGGER_MAX_EDGE = 600
UPSCALE_MIN_EDGE = 32
UPSCALE_TARGET_EDGE = 1200
UPSCALE_MAX_FACTOR = 2.5
UNIFORM_STDDEV_THRESHOLD = 2.0
MIN_VALID_EDGE = 8
DARK_BOARD_MEDIAN_Y = 95.0
DESKEW_MIN_ANGLE_DEG = 1.5
DESKEW_MIN_GAIN_RATIO = 1.08


@dataclass(frozen=True, slots=True)
class PreprocessResult:
    """软件图像预处理结果与执行轨迹。"""

    image: Image.Image
    original_size: tuple[int, int]
    processed_size: tuple[int, int]
    applied_steps: tuple[str, ...]
    detected_skew_deg: float
    illumination_corrected: bool
    perspective_warped: bool
    is_dark_board: bool


def _try_perspective_warp(rgb: Image.Image) -> tuple[Image.Image, bool]:
    """仅当检测到完整位于画面内部的主四边形时执行可选透视矫正。"""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return rgb, False

    w, h = rgb.size
    min_x, max_x = 0.02 * w, 0.98 * w
    min_y, max_y = 0.02 * h, 0.98 * h
    min_area = 0.45 * w * h

    try:
        pixels = np.asarray(rgb)
        gray = cv2.cvtColor(pixels, cv2.COLOR_RGB2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        edges = cv2.Canny(blurred, 60, 160)
        contours, _ = cv2.findContours(edges, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for contour in sorted(contours, key=cv2.contourArea, reverse=True)[:5]:
            if cv2.contourArea(contour) < min_area:
                break
            quad = cv2.approxPolyDP(contour, 0.02 * cv2.arcLength(contour, True), True)
            if len(quad) != 4 or not cv2.isContourConvex(quad):
                continue
            points = quad.reshape(4, 2).astype(np.float32)
            if not all(min_x < float(x) < max_x and min_y < float(y) < max_y for x, y in points):
                continue
            sums = points.sum(axis=1)
            diffs = points[:, 1] - points[:, 0]
            order = [
                int(sums.argmin()),
                int(diffs.argmin()),
                int(sums.argmax()),
                int(diffs.argmax()),
            ]
            if len(set(order)) != 4:
                continue
            corners = np.float32([[0, 0], [w - 1, 0], [w - 1, h - 1], [0, h - 1]])
            matrix = cv2.getPerspectiveTransform(points[order], corners)
            warped = cv2.warpPerspective(pixels, matrix, (w, h))
            return Image.fromarray(warped), True
    except cv2.error:
        return rgb, False
    return rgb, False


def _projection_variance(edge_map: Image.Image, angle_deg: float) -> float:
    """计算指定旋转角度下的水平投影行和方差。"""
    rotated = (
        edge_map
        if angle_deg == 0.0
        else edge_map.rotate(
            angle_deg,
            resample=Image.Resampling.BILINEAR,
            expand=True,
            fillcolor=0,
        )
    )
    row_img = rotated.resize((1, rotated.height), Image.Resampling.BOX)
    reader = getattr(row_img, "get_flattened_data", row_img.getdata)
    row_sums = [float(mean_val) * rotated.width for mean_val in reader() if mean_val > 0]
    if len(row_sums) < 2:
        return 0.0
    mean_sum = sum(row_sums) / len(row_sums)
    return sum((val - mean_sum) ** 2 for val in row_sums) / len(row_sums)


def _detect_and_correct_skew(
    rgb: Image.Image,
    y_band: Image.Image,
    bg_median_rgb: tuple[int, int, int],
) -> tuple[Image.Image, float, bool]:
    """基于纯 Pillow 水平投影方差进行 -12°~+12° 轻量纠偏。"""
    w, h = y_band.size
    if min(w, h) < 16:
        return rgb, 0.0, False

    scale = 200.0 / max(w, h) if max(w, h) > 200 else 1.0
    sw, sh = max(16, round(w * scale)), max(16, round(h * scale))
    small = y_band.resize((sw, sh), Image.Resampling.BILINEAR)
    edges = small.filter(ImageFilter.FIND_EDGES)

    # 屏蔽最外圈 3px 边框边缘，避免图像边界主导 0° 投影得分。
    margin = min(3, sw // 6, sh // 6)
    if margin > 0:
        mask = Image.new("L", (sw, sh), 0)
        inner = Image.new("L", (sw - 2 * margin, sh - 2 * margin), 255)
        mask.paste(inner, (margin, margin))
        edges = ImageChops.multiply(edges, mask)

    zero_score = _projection_variance(edges, 0.0)
    if zero_score <= 1e-6:
        return rgb, 0.0, False

    coarse_angles = [step * 1.5 for step in range(-8, 9)]
    coarse_scores = {
        angle: (zero_score if angle == 0.0 else _projection_variance(edges, angle))
        for angle in coarse_angles
    }
    best_coarse = max(coarse_scores, key=lambda angle: coarse_scores[angle])

    fine_angles = sorted({
        round(max(-12.0, min(12.0, best_coarse + offset)), 1)
        for offset in (-1.0, -0.5, 0.0, 0.5, 1.0)
    })
    fine_scores = {
        angle: (
            coarse_scores[angle]
            if angle in coarse_scores
            else _projection_variance(edges, angle)
        )
        for angle in fine_angles
    }
    best_angle = max(fine_scores, key=lambda angle: fine_scores[angle])
    best_score = fine_scores[best_angle]

    if abs(best_angle) < DESKEW_MIN_ANGLE_DEG or best_score < zero_score * DESKEW_MIN_GAIN_RATIO:
        return rgb, 0.0, False

    deskewed = rgb.rotate(
        best_angle,
        resample=Image.Resampling.BICUBIC,
        expand=True,
        fillcolor=bg_median_rgb,
    )
    return deskewed, float(best_angle), True


def _correct_illumination_ycbcr(rgb: Image.Image, *, is_dark_board: bool) -> Image.Image:
    """在 YCbCr 亮度通道上消除阴影与反光，完整保留板书与笔迹色度。"""
    y, cb, cr = rgb.convert("YCbCr").split()
    w, h = rgb.size
    bg_small = y.resize((max(1, w // 8), max(1, h // 8)), Image.Resampling.BILINEAR)
    blur_radius = max(6, min(w, h) // 48)
    bg = bg_small.filter(ImageFilter.GaussianBlur(radius=blur_radius)).resize(
        (w, h),
        Image.Resampling.BICUBIC,
    )

    if not is_dark_board:
        y_norm = ImageMath.lambda_eval(
            lambda env: env["convert"](
                env["min"](env["max"](env["y"] * 224 / env["max"](env["bg"], 24), 0), 255),
                "L",
            ),
            y=y,
            bg=bg,
        )
        y_norm = ImageOps.autocontrast(y_norm, cutoff=(0.5, 0.5))
    else:
        y_norm = ImageMath.lambda_eval(
            lambda env: env["convert"](
                env["min"](env["max"]((env["y"] - env["bg"] * 0.65) * 1.45 + 32, 0), 255),
                "L",
            ),
            y=y,
            bg=bg,
        )
        y_norm = ImageOps.autocontrast(y_norm, cutoff=(0.5, 1.0))

    return Image.merge("YCbCr", (y_norm, cb, cr)).convert("RGB")


def _normalize_to_rgb(image: Image.Image) -> Image.Image:
    """将高比特深度灰度图等任意模式安全归一化到 8 位 RGB。"""
    if image.mode.startswith("I") or image.mode == "F":
        work = image.convert("I") if image.mode.startswith("I") and image.mode != "I" else image
        lo, hi = work.getextrema()
        if hi > lo:
            if image.mode.startswith("I") and lo >= 0 and hi <= 255:
                gray = work.convert("L")
            else:
                scale = 255.0 / (hi - lo)
                gray = ImageMath.lambda_eval(
                    lambda env: env["convert"](
                        env["min"](env["max"]((env["img"] - lo) * scale, 0), 255),
                        "L",
                    ),
                    img=work,
                )
        else:
            fill_val = max(0, min(255, int(round(lo))))
            gray = Image.new("L", work.size, fill_val)
        return gray.convert("RGB")
    return image.convert("RGB")


def preprocess_image(
    image: Image.Image,
    *,
    mode: Literal["auto", "document", "board"] = "auto",
) -> PreprocessResult:
    """对课堂板书照片或扫描讲义页执行安全的软件图像增强。"""
    if mode not in {"auto", "document", "board"}:
        raise ValueError(f"不支持的预处理模式: {mode}")
    if image.width * image.height > MAX_PIXEL_AREA:
        raise ValueError("图像像素面积超限")

    transposed = ImageOps.exif_transpose(image)
    if transposed.width * transposed.height > MAX_PIXEL_AREA:
        raise ValueError("图像像素面积超限")

    original_size = transposed.size
    rgb = _normalize_to_rgb(transposed)
    applied_steps: list[str] = []

    w, h = rgb.size
    max_edge = max(w, h)
    min_edge = min(w, h)
    if max_edge > MAX_EDGE_PX:
        scale = MAX_EDGE_PX / max_edge
        rgb = rgb.resize(
            (max(1, round(w * scale)), max(1, round(h * scale))),
            Image.Resampling.LANCZOS,
        )
        applied_steps.append("downscale")
    elif max_edge < UPSCALE_TRIGGER_MAX_EDGE and min_edge >= UPSCALE_MIN_EDGE:
        scale = min(UPSCALE_MAX_FACTOR, UPSCALE_TARGET_EDGE / max_edge)
        rgb = rgb.resize(
            (max(1, round(w * scale)), max(1, round(h * scale))),
            Image.Resampling.LANCZOS,
        )
        applied_steps.append("upscale")

    y_band = rgb.convert("YCbCr").getchannel("Y")
    y_stat = ImageStat.Stat(y_band)
    stddev = float(y_stat.stddev[0])
    median_y = float(y_stat.median[0])

    if stddev < UNIFORM_STDDEV_THRESHOLD or min(rgb.size) < MIN_VALID_EDGE:
        return PreprocessResult(
            image=rgb,
            original_size=original_size,
            processed_size=rgb.size,
            applied_steps=("noop_uniform",),
            detected_skew_deg=0.0,
            illumination_corrected=False,
            perspective_warped=False,
            is_dark_board=False,
        )

    is_dark_board = (median_y < DARK_BOARD_MEDIAN_Y) if mode in {"auto", "board"} else False

    rgb, perspective_warped = _try_perspective_warp(rgb)
    if perspective_warped:
        applied_steps.append("perspective_warp")
        y_band = rgb.convert("YCbCr").getchannel("Y")
        median_y = float(ImageStat.Stat(y_band).median[0])
        is_dark_board = (median_y < DARK_BOARD_MEDIAN_Y) if mode in {"auto", "board"} else False

    rgb_stat = ImageStat.Stat(rgb)
    bg_median_rgb = (
        int(rgb_stat.median[0]),
        int(rgb_stat.median[1]),
        int(rgb_stat.median[2]),
    )
    rgb, detected_skew_deg, deskewed = _detect_and_correct_skew(rgb, y_band, bg_median_rgb)
    if deskewed:
        applied_steps.append("deskew")
        dw, dh = rgb.size
        d_max = max(dw, dh)
        if d_max > MAX_EDGE_PX:
            scale = MAX_EDGE_PX / d_max
            rgb = rgb.resize(
                (max(1, round(dw * scale)), max(1, round(dh * scale))),
                Image.Resampling.LANCZOS,
            )

    rgb = _correct_illumination_ycbcr(rgb, is_dark_board=is_dark_board)
    applied_steps.append("illumination_ycbcr")

    y_after = rgb.convert("YCbCr").getchannel("Y")
    noise_diff = float(
        ImageStat.Stat(
            ImageChops.difference(y_after, y_after.filter(ImageFilter.MedianFilter(3)))
        ).mean[0]
    )
    if noise_diff > 6.0:
        rgb = rgb.filter(ImageFilter.MedianFilter(3))
        applied_steps.append("denoise_median")
    else:
        rgb = rgb.filter(ImageFilter.GaussianBlur(0.4))
        applied_steps.append("denoise_light")

    rgb = rgb.filter(ImageFilter.UnsharpMask(radius=1.4, percent=120, threshold=3))
    rgb = ImageEnhance.Contrast(rgb).enhance(1.12)
    applied_steps.append("sharpen_contrast")

    return PreprocessResult(
        image=rgb,
        original_size=original_size,
        processed_size=rgb.size,
        applied_steps=tuple(applied_steps),
        detected_skew_deg=detected_skew_deg,
        illumination_corrected=True,
        perspective_warped=perspective_warped,
        is_dark_board=is_dark_board,
    )

"""Live2D-style anatomical mesh animator & transparent WebP pack builder for StarCat (Gemini娘).

Features:
- Clean exterior + enclosed hair-loop white background matting with premultiplied edge decontamination
- Zone-based continuous 2D displacement field rigging (independent flowing hair waves,
  curved fluffy cat-tail wagging, perky cat-ear twitches, springy ahoge bounce,
  fluttering starry skirt ribbons, neck-pivoted head nod/tilt, grounded locked feet)
- Anime micro-expressions (3-stage natural smooth blinking with half-lidded transition,
  subtle pupil glance in thinking, singing mouth rhythm in happy, warm cheek blush pulse,
  sparkling eye starlight highlights)
- Mathematically periodic seamless loops (104-frame 24fps idle matching Bailong's rhythm)
  and smoothstep anticipation/overshoot pose blending for seamless action transitions
"""

from __future__ import annotations

import json
import math
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
KEYFRAMES = ROOT / "i2v_pipeline" / "keyframes"
ASSETS = ROOT / "src" / "tripet" / "assets"
PACK_DIR = ASSETS / "starcat_pack"
LOCAL_QA = ROOT / ".local" / "starcat-cutout-qa.png"
LOCAL_STRIP = ROOT / ".local" / "starcat-motion-strip.png"

SIZE = 512
FPS = 24


# ---------------------------------------------------------------------------
# 1. Precision Alpha Matting (exterior + enclosed hair/ribbon pockets)
# ---------------------------------------------------------------------------


def matte_white_bg(img: Image.Image) -> Image.Image:
    """Remove exterior pure-white background and trapped white pockets inside hair/ribbons."""
    rgba = np.array(img.convert("RGBA"), dtype=np.float32)
    h, w, _ = rgba.shape
    rgb = rgba[:, :, :3]
    min_c = rgb.min(axis=2)
    max_c = rgb.max(axis=2)
    chroma = max_c - min_c

    bg_candidate = (min_c >= 232) & (chroma <= 22)
    visited = np.zeros((h, w), dtype=bool)
    bg = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()

    for x in range(w):
        for y in (0, h - 1):
            if bg_candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                bg[y, x] = True
                q.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if bg_candidate[y, x] and not visited[y, x]:
                visited[y, x] = True
                bg[y, x] = True
                q.append((y, x))

    while q:
        cy, cx = q.popleft()
        for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
            if 0 <= ny < h and 0 <= nx < w and not visited[ny, nx] and bg_candidate[ny, nx]:
                visited[ny, nx] = True
                bg[ny, nx] = True
                q.append((ny, nx))

    # Detect enclosed pure-white background pockets (between hair curls, ribbons, and legs)
    # while strictly protecting white socks, white skirt ruffles, eye sclera, and inner ear fur.
    pure_white = (min_c >= 247) & (chroma <= 9) & (~bg)
    comp_visited = np.zeros((h, w), dtype=bool)
    ys, xs = np.nonzero(pure_white)
    for sy, sx in zip(ys.tolist(), xs.tolist()):
        if comp_visited[sy, sx]:
            continue
        comp: list[tuple[int, int]] = []
        cq: deque[tuple[int, int]] = deque([(sy, sx)])
        comp_visited[sy, sx] = True
        min_y = max_y = sy
        min_x = max_x = sx
        while cq:
            cy, cx = cq.popleft()
            comp.append((cy, cx))
            min_y = min(min_y, cy)
            max_y = max(max_y, cy)
            min_x = min(min_x, cx)
            max_x = max(max_x, cx)
            for ny, nx in ((cy - 1, cx), (cy + 1, cx), (cy, cx - 1), (cy, cx + 1)):
                if 0 <= ny < h and 0 <= nx < w and not comp_visited[ny, nx] and pure_white[ny, nx]:
                    comp_visited[ny, nx] = True
                    cq.append((ny, nx))
        if len(comp) < 40:
            continue
        cy_n = (min_y + max_y) / 2 / h
        cx_n = (min_x + max_x) / 2 / w

        # Strictly protect inner ear tufts (upper outer-head band) & face/eyes
        if 0.14 <= cy_n <= 0.30 and (0.28 <= cx_n <= 0.43 or 0.57 <= cx_n <= 0.72):
            continue
        if 0.28 <= cy_n <= 0.56 and 0.34 <= cx_n <= 0.66:
            continue
        # Strictly protect torso/collar/ruffles/socks (central column below chin)
        if (
            0.52 <= cy_n <= 0.89
            and 0.37 <= cx_n <= 0.63
            and not (0.68 <= cy_n <= 0.87 and 0.45 <= cx_n <= 0.55)
        ):
            continue

        # Outer hair-loop pockets (left x < 0.34 or right x > 0.66, y > 0.34) have purple/indigo borders
        comp_set = set(comp)
        border_colored = 0
        border_dark = 0
        border_total = 0
        for py, px in comp:
            for ny, nx in ((py - 1, px), (py + 1, px), (py, px - 1), (py, px + 1)):
                if 0 <= ny < h and 0 <= nx < w and (ny, nx) not in comp_set:
                    border_total += 1
                    if min_c[ny, nx] < 215:
                        border_dark += 1
                    if chroma[ny, nx] > 18 or min_c[ny, nx] < 225:
                        border_colored += 1
        in_outer_hair = (cx_n < 0.35 or cx_n > 0.65) and cy_n > 0.32
        is_pocket = border_total > 0 and (
            (border_dark / border_total) >= 0.38
            or (in_outer_hair and (border_colored / border_total) >= 0.45)
        )
        if is_pocket:
            for py, px in comp:
                bg[py, px] = True
                for ny, nx in ((py - 1, px), (py + 1, px), (py, px - 1), (py, px + 1)):
                    if 0 <= ny < h and 0 <= nx < w and bg_candidate[ny, nx] and not bg[ny, nx]:
                        bg[ny, nx] = True

    alpha = np.where(bg, 0.0, 1.0).astype(np.float32)

    bg_dil1 = np.zeros_like(bg)
    bg_dil1[1:, :] |= bg[:-1, :]
    bg_dil1[:-1, :] |= bg[1:, :]
    bg_dil1[:, 1:] |= bg[:, :-1]
    bg_dil1[:, :-1] |= bg[:, 1:]
    rim1 = bg_dil1 & (~bg)

    bg_dil2 = np.zeros_like(bg_dil1)
    bg_dil2[1:, :] |= bg_dil1[:-1, :]
    bg_dil2[:-1, :] |= bg_dil1[1:, :]
    bg_dil2[:, 1:] |= bg_dil1[:, :-1]
    bg_dil2[:, :-1] |= bg_dil1[:, 1:]
    rim2 = bg_dil2 & (~bg) & (~rim1)

    luma = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]
    rim1_soft = np.clip((252.0 - luma) / 74.0, 0.0, 1.0)
    rim2_soft = np.clip((254.0 - luma) / 44.0, 0.0, 1.0)

    rim1_mask = rim1 & (luma > 176)
    rim2_mask = rim2 & (luma > 212)
    alpha[rim1_mask] = rim1_soft[rim1_mask]
    alpha[rim2_mask] = np.minimum(alpha[rim2_mask], rim2_soft[rim2_mask])

    semi = (alpha > 0.02) & (alpha < 0.99)
    a_safe = np.maximum(alpha[semi, None], 0.12)
    rgb_out = rgb.copy()
    rgb_out[semi] = np.clip((rgb[semi] - (1.0 - alpha[semi, None]) * 255.0) / a_safe, 0.0, 255.0)
    rgb_out[alpha <= 0.02] = 0.0

    out = np.zeros((h, w, 4), dtype=np.uint8)
    out[:, :, :3] = np.round(rgb_out).astype(np.uint8)
    out[:, :, 3] = np.round(alpha * 255.0).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def normalize_sprite(
    img: Image.Image, target_h: int = 432, baseline_y: int = 486, canvas: int = SIZE
) -> Image.Image:
    bbox = img.getbbox()
    if not bbox:
        return Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    cropped = img.crop(bbox)
    cw, ch = cropped.size
    scale = min((canvas - 56) / cw, target_h / ch)
    nw, nh = max(1, round(cw * scale)), max(1, round(ch * scale))
    resized = cropped.resize((nw, nh), Image.Resampling.LANCZOS)
    out = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    out.alpha_composite(resized, ((canvas - nw) // 2, baseline_y - nh))
    return out


# ---------------------------------------------------------------------------
# 2. Vectorized Premultiplied Bilinear Mesh Warping & Smooth Masks
# ---------------------------------------------------------------------------

YY, XX = np.mgrid[0:SIZE, 0:SIZE].astype(np.float32)


def smoothstep(edge0: float, edge1: float, x: np.ndarray | float) -> np.ndarray | float:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def ellipse_mask(cx: float, cy: float, rx: float, ry: float, softness: float = 0.35) -> np.ndarray:
    d = np.sqrt(((XX - cx) / rx) ** 2 + ((YY - cy) / ry) ** 2)
    return 1.0 - smoothstep(1.0 - softness, 1.0 + softness, d)


def to_premul(img: Image.Image) -> np.ndarray:
    arr = np.array(img.convert("RGBA"), dtype=np.float32) / 255.0
    pre = arr.copy()
    pre[:, :, :3] *= arr[:, :, 3:4]
    return pre


def from_premul(pre: np.ndarray) -> Image.Image:
    a = np.clip(pre[:, :, 3:4], 0.0, 1.0)
    rgb = np.where(a > 1e-4, np.clip(pre[:, :, :3] / np.maximum(a, 1e-4), 0.0, 1.0), 0.0)
    out = np.zeros((pre.shape[0], pre.shape[1], 4), dtype=np.uint8)
    out[:, :, :3] = np.round(rgb * 255.0).astype(np.uint8)
    out[:, :, 3] = np.round(a[:, :, 0] * 255.0).astype(np.uint8)
    return Image.fromarray(out, "RGBA")


def warp_premul(pre: np.ndarray, disp_x: np.ndarray, disp_y: np.ndarray) -> np.ndarray:
    """Inverse-map premultiplied RGBA with smooth bilinear sampling (zero edge halo)."""
    src_x = XX - disp_x
    src_y = YY - disp_y

    valid = (src_x >= 0.0) & (src_x <= SIZE - 1.001) & (src_y >= 0.0) & (src_y <= SIZE - 1.001)
    sx = np.clip(src_x, 0.0, SIZE - 1.001)
    sy = np.clip(src_y, 0.0, SIZE - 1.001)

    x0 = np.floor(sx).astype(np.int32)
    y0 = np.floor(sy).astype(np.int32)
    x1 = x0 + 1
    y1 = y0 + 1

    fx = (sx - x0)[:, :, None]
    fy = (sy - y0)[:, :, None]

    top = pre[y0, x0] * (1.0 - fx) + pre[y0, x1] * fx
    bot = pre[y1, x0] * (1.0 - fx) + pre[y1, x1] * fx
    res = top * (1.0 - fy) + bot * fy
    res[~valid] = 0.0
    return res


def rotate_disp(
    cx: float, cy: float, angle_deg: float | np.ndarray, mask: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Forward displacement for a smooth local rotation around (cx, cy) weighted by mask."""
    rad = np.deg2rad(angle_deg)
    ca = np.cos(rad)
    sa = np.sin(rad)
    rx = XX - cx
    ry = YY - cy
    dx = (rx * (ca - 1.0) - ry * sa) * mask
    dy = (rx * sa + ry * (ca - 1.0)) * mask
    return dx, dy


# ---------------------------------------------------------------------------
# 3. Pixel-Exact Anatomical Rig Masks (calibrated on starcat-rig-grid.png)
# ---------------------------------------------------------------------------

# Standing rig masks (shared across idle, idle_blink, thinking, happy, touch, drag, wink)
M_GROUND_FREE = 1.0 - smoothstep(426.0, 470.0, YY)  # 0 at shoes, 1 above knees
M_TORSO_UP = 1.0 - smoothstep(355.0, 445.0, YY)
M_HEAD = 1.0 - smoothstep(252.0, 298.0, YY)
M_FACE_LOCK = ellipse_mask(256.0, 212.0, 82.0, 56.0, softness=0.22)

M_AHOGE = ellipse_mask(258.0, 68.0, 38.0, 30.0, softness=0.32) * (1.0 - smoothstep(82.0, 96.0, YY))
M_EAR_L = ellipse_mask(166.0, 102.0, 42.0, 46.0, softness=0.28) * (1.0 - smoothstep(130.0, 152.0, YY))
M_EAR_R = ellipse_mask(344.0, 102.0, 42.0, 46.0, softness=0.28) * (1.0 - smoothstep(130.0, 152.0, YY))

# Left & right flowing long wavy hair (strictly excluded from face & inner body)
M_HAIR_L = (1.0 - smoothstep(148.0, 206.0, XX)) * smoothstep(130.0, 210.0, YY) * (1.0 - M_FACE_LOCK)
M_HAIR_R = smoothstep(306.0, 364.0, XX) * smoothstep(130.0, 210.0, YY) * (1.0 - M_FACE_LOCK)

# Fluffy blue-purple cat tail in lower-right (root at 330, 405; extends to 440, 472)
M_TAIL = (
    smoothstep(322.0, 350.0, XX)
    * smoothstep(362.0, 392.0, YY)
    * (1.0 - smoothstep(452.0, 488.0, XX))
    * (1.0 - smoothstep(478.0, 504.0, YY))
)
# Exclude tail from right hair mask so tail wags purely on its own harmonic
M_HAIR_R = M_HAIR_R * (1.0 - M_TAIL * 0.85)

# Trailing starry skirt ribbons (lower-left & lower-right)
M_RIBBON_L = (1.0 - smoothstep(155.0, 198.0, XX)) * smoothstep(340.0, 390.0, YY)
M_RIBBON_R = smoothstep(316.0, 355.0, XX) * smoothstep(355.0, 405.0, YY) * (1.0 - M_TAIL)

# Eyes & Mouth masks (standing poses)
M_EYE_L = ellipse_mask(214.0, 224.0, 27.0, 22.0, softness=0.28)
M_EYE_R = ellipse_mask(298.0, 224.0, 27.0, 22.0, softness=0.28)
M_EYES = np.clip(M_EYE_L + M_EYE_R, 0.0, 1.0)
M_IRIS_L = ellipse_mask(214.0, 225.0, 19.0, 17.0, softness=0.25)
M_IRIS_R = ellipse_mask(298.0, 225.0, 19.0, 17.0, softness=0.25)
M_IRISES = np.clip(M_IRIS_L + M_IRIS_R, 0.0, 1.0)
M_MOUTH = ellipse_mask(256.0, 250.0, 17.0, 11.0, softness=0.35)
M_CHEEKS = np.clip(
    ellipse_mask(196.0, 249.0, 22.0, 11.0, softness=0.55)
    + ellipse_mask(316.0, 249.0, 22.0, 11.0, softness=0.55),
    0.0,
    1.0,
)

# Working (seated) rig masks (calibrated on top-right panel of starcat-rig-grid.png)
W_GROUND_FREE = 1.0 - smoothstep(426.0, 462.0, YY)
W_HEAD = 1.0 - smoothstep(268.0, 308.0, YY)
W_FACE_LOCK = ellipse_mask(256.0, 230.0, 74.0, 50.0, softness=0.22)
W_AHOGE = ellipse_mask(260.0, 100.0, 36.0, 28.0, softness=0.32) * (1.0 - smoothstep(112.0, 128.0, YY))
W_EAR_L = ellipse_mask(178.0, 134.0, 38.0, 40.0, softness=0.28) * (1.0 - smoothstep(160.0, 178.0, YY))
W_EAR_R = ellipse_mask(334.0, 134.0, 38.0, 40.0, softness=0.28) * (1.0 - smoothstep(160.0, 178.0, YY))
W_HAIR_L = (
    (1.0 - smoothstep(160.0, 208.0, XX))
    * smoothstep(158.0, 226.0, YY)
    * (1.0 - W_FACE_LOCK)
    * (1.0 - smoothstep(325.0, 380.0, YY))
)
W_HAIR_R = (
    smoothstep(308.0, 356.0, XX)
    * smoothstep(158.0, 226.0, YY)
    * (1.0 - W_FACE_LOCK)
    * (1.0 - smoothstep(340.0, 385.0, YY))
)
W_PLUSH = ellipse_mask(354.0, 360.0, 38.0, 46.0, softness=0.25)
W_TAIL = smoothstep(360.0, 385.0, XX) * smoothstep(365.0, 395.0, YY) * (1.0 - W_PLUSH * 0.7)
W_HANDS = ellipse_mask(256.0, 368.0, 44.0, 28.0, softness=0.32)
W_EYES = np.clip(
    ellipse_mask(218.0, 241.0, 24.0, 19.0, softness=0.28)
    + ellipse_mask(294.0, 241.0, 24.0, 19.0, softness=0.28),
    0.0,
    1.0,
)

# Sleeping rig masks (calibrated on bottom-right panel of starcat-rig-grid.png)
S_GROUND_FREE = 1.0 - smoothstep(436.0, 476.0, YY)
S_CHEST = ellipse_mask(258.0, 316.0, 130.0, 96.0, softness=0.45) * S_GROUND_FREE
S_EAR_L = ellipse_mask(162.0, 228.0, 40.0, 40.0, softness=0.30)
S_EAR_R = ellipse_mask(300.0, 186.0, 40.0, 40.0, softness=0.30)
S_AHOGE = ellipse_mask(222.0, 182.0, 48.0, 36.0, softness=0.32)
S_HAIR_R = smoothstep(315.0, 375.0, XX) * smoothstep(235.0, 315.0, YY)
S_TAIL = ellipse_mask(154.0, 434.0, 68.0, 46.0, softness=0.35)


# ---------------------------------------------------------------------------
# 4. Micro-Expression Helpers (3-stage Blink, Blush Pulse, Eye Sparkle)
# ---------------------------------------------------------------------------


def apply_standing_blink(
    base_pre: np.ndarray,
    blink_closed_pre: np.ndarray,
    blink_amount: float,
    *,
    is_idle_pair: bool = False,
) -> np.ndarray:
    """Apply smooth 3-stage eye blink (0.0=open, 0.5=half-lidded, 1.0=closed)."""
    if blink_amount <= 0.01:
        return base_pre
    out = base_pre.copy()
    if is_idle_pair:
        # Half-lidded intermediate lowers upper eyelid subtly before blending cleanly into closed frame
        lid_drop = 6.0 * math.sin(blink_amount * math.pi)
        lid_mask = M_EYES * (1.0 - smoothstep(220.0, 238.0, YY))
        warped_open = warp_premul(base_pre, np.zeros_like(XX), lid_drop * lid_mask)
        w = smoothstep(0.0, 1.0, blink_amount)
        blend_mask = (M_EYES * w)[:, :, None]
        out = warped_open * (1.0 - blend_mask) + blink_closed_pre * blend_mask
    else:
        # Transfer gentle closed-eyelid region from idle_blink with soft feathered mask
        lid_drop = 5.5 * math.sin(blink_amount * math.pi)
        lid_mask = M_EYES * (1.0 - smoothstep(220.0, 238.0, YY))
        warped = warp_premul(base_pre, np.zeros_like(XX), lid_drop * lid_mask)
        w = smoothstep(0.0, 1.0, blink_amount) * 0.94
        m = (M_EYES * w)[:, :, None]
        out = warped * (1.0 - m) + blink_closed_pre * m
    return out


def apply_working_blink(base_pre: np.ndarray, blink_amount: float) -> np.ndarray:
    """Synthesize a clean soft anime eyelid closure on seated working pose."""
    if blink_amount <= 0.01:
        return base_pre
    # Gently compress upper/lower eyelids toward eye midline y=242
    dy = (242.0 - YY) * (0.72 * blink_amount) * W_EYES
    out = warp_premul(base_pre, np.zeros_like(XX), dy)
    # Soft warm skin-tone upper lid tint + subtle dark lash line at full closure
    if blink_amount > 0.35:
        lid_band = W_EYES * smoothstep(233.0, 238.0, YY) * (1.0 - smoothstep(243.0, 248.0, YY))
        skin = np.array([254.0 / 255.0, 234.0 / 255.0, 224.0 / 255.0, 1.0], dtype=np.float32)
        upper = W_EYES * (1.0 - smoothstep(236.0, 243.0, YY))
        w_skin = (upper * blink_amount * 0.78)[:, :, None]
        out = out * (1.0 - w_skin) + skin * w_skin
        lash = np.array([72.0 / 255.0, 36.0 / 255.0, 62.0 / 255.0, 1.0], dtype=np.float32)
        w_lash = (lid_band * ((blink_amount - 0.35) / 0.65) * 0.65)[:, :, None]
        out = out * (1.0 - w_lash) + lash * w_lash
    return out


def apply_blush_and_sparkle(
    pre: np.ndarray,
    *,
    blush_boost: float = 0.0,
    eye_glint: float = 0.0,
    left_eye_only: bool = False,
) -> np.ndarray:
    out = pre.copy()
    if blush_boost > 0.01:
        pink = np.array([1.0, 0.48, 0.64], dtype=np.float32)
        m = (M_CHEEKS * blush_boost * out[:, :, 3])[:, :, None]
        out[:, :, :3] = out[:, :, :3] * (1.0 - m * 0.38) + pink * (m * 0.38)
    if eye_glint > 0.01:
        # Subtle bright specular twinkle inside her anime eyes
        g1 = ellipse_mask(206.0, 217.0, 5.5, 5.5, softness=0.7)
        g2 = ellipse_mask(290.0, 217.0, 5.5, 5.5, softness=0.7) if not left_eye_only else 0.0
        g = np.clip(g1 + g2, 0.0, 1.0) * eye_glint * out[:, :, 3]
        out[:, :, :3] = np.clip(out[:, :, :3] + g[:, :, None] * 0.32, 0.0, 1.0)
    return out


# ---------------------------------------------------------------------------
# 5. Live2D-Style Standing / Working / Sleeping Displacement Builders
# ---------------------------------------------------------------------------


def deform_standing(
    pre: np.ndarray,
    *,
    breath: float = 0.0,
    head_tilt: float = 0.0,
    head_nod: float = 0.0,
    hair_phase: float = 0.0,
    hair_amp: float = 5.5,
    tail_phase: float = 0.0,
    tail_amp: float = 11.0,
    ear_l_deg: float = 0.0,
    ear_r_deg: float = 0.0,
    ahoge_deg: float = 0.0,
    body_bounce_y: float = 0.0,
    body_sway_deg: float = 0.0,
    squash_x: float = 0.0,
    squash_y: float = 0.0,
    pupil_dx: float = 0.0,
    pupil_dy: float = 0.0,
    mouth_open: float = 0.0,
    collar_swing_deg: float = 0.0,
) -> np.ndarray:
    dx = np.zeros_like(XX)
    dy = np.zeros_like(YY)

    if abs(collar_swing_deg) > 1e-4:
        # Collar-anchored pendulum swing for dragged state (feet swing freely!)
        cdx, cdy = rotate_disp(256.0, 148.0, collar_swing_deg, np.ones_like(XX))
        dx += cdx
        dy += cdy + body_bounce_y
    else:
        # Whole-body gentle sway & elastic bounce anchored firmly at feet (256, 486)
        if abs(body_sway_deg) > 1e-4:
            bdx, bdy = rotate_disp(256.0, 486.0, body_sway_deg, M_GROUND_FREE)
            dx += bdx
            dy += bdy
        # Breathing & elastic squash-stretch (feet stay locked at y=486!)
        dy += (-2.8 * breath + body_bounce_y) * M_TORSO_UP
        if abs(squash_x) > 1e-4 or abs(squash_y) > 1e-4:
            dx += (XX - 256.0) * squash_x * M_GROUND_FREE
            dy += (YY - 486.0) * squash_y * M_GROUND_FREE

    # Independent neck-pivoted head tilt & blink-nod (face stays 100% rigid/crisp!)
    if abs(head_tilt) > 1e-4:
        hdx, hdy = rotate_disp(256.0, 272.0, head_tilt, M_HEAD)
        dx += hdx
        dy += hdy
    if abs(head_nod) > 1e-4:
        dy += head_nod * M_HEAD

    # Independent perky cat ears
    if abs(ear_l_deg) > 1e-4:
        edx, edy = rotate_disp(186.0, 128.0, ear_l_deg, M_EAR_L)
        dx += edx
        dy += edy
    if abs(ear_r_deg) > 1e-4:
        edx, edy = rotate_disp(324.0, 128.0, ear_r_deg, M_EAR_R)
        dx += edx
        dy += edy

    # Springy ahoge bob & whip
    if abs(ahoge_deg) > 1e-4:
        adx, ady = rotate_disp(248.0, 86.0, ahoge_deg, M_AHOGE)
        dx += adx
        dy += ady

    # Flowing wavy long hair (true traveling sine wave down the hair locks, phase-lagged!)
    if abs(hair_amp) > 1e-4:
        depth = np.clip((YY - 135.0) / 305.0, 0.0, 1.0)
        envelope = depth**1.42
        wave_l = np.sin(hair_phase - depth * 2.55) + 0.30 * np.sin(hair_phase * 2.0 - depth * 4.2 + 0.7)
        wave_r = np.sin(hair_phase - depth * 2.55 - 0.55) + 0.30 * np.sin(
            hair_phase * 2.0 - depth * 4.2 + 0.1
        )
        dx += hair_amp * envelope * wave_l * M_HAIR_L
        dy += (hair_amp * 0.28) * envelope * np.cos(hair_phase - depth * 2.4) * M_HAIR_L
        dx += hair_amp * envelope * wave_r * M_HAIR_R
        dy += (hair_amp * 0.28) * envelope * np.cos(hair_phase - depth * 2.4 - 0.55) * M_HAIR_R
        # Flutter trailing starry skirt ribbons gently
        dx += (hair_amp * 0.85) * np.sin(hair_phase - 1.4) * M_RIBBON_L
        dx += (hair_amp * 0.85) * np.sin(hair_phase - 1.9) * M_RIBBON_R

    # Independent flexible fluffy cat-tail wagging (curved whip from tail root 330, 405!)
    if abs(tail_amp) > 1e-4:
        dist = np.hypot(XX - 330.0, YY - 405.0)
        t_norm = np.clip(dist / 108.0, 0.0, 1.35)
        tail_angle = tail_amp * (t_norm**1.15) * np.sin(tail_phase - t_norm * 1.15)
        tdx, tdy = rotate_disp(330.0, 405.0, tail_angle, M_TAIL)
        dx += tdx
        dy += tdy

    # Subtle pupil glance inside irises (thinking/curiosity!)
    if abs(pupil_dx) > 1e-4 or abs(pupil_dy) > 1e-4:
        dx += pupil_dx * M_IRISES
        dy += pupil_dy * M_IRISES

    # Rhythmic singing mouth stretch (happy!)
    if abs(mouth_open) > 1e-4:
        dy += (YY - 249.0) * mouth_open * M_MOUTH

    return warp_premul(pre, dx, dy)


def deform_working(
    pre: np.ndarray,
    *,
    breath: float,
    tap: float,
    head_tilt: float,
    hair_phase: float,
    tail_phase: float,
    ear_r_deg: float,
    ahoge_deg: float,
) -> np.ndarray:
    dx = np.zeros_like(XX)
    dy = np.zeros_like(YY)

    # Seated body gentle breathing + crisp typing hand rhythm (seated legs locked!)
    dy += (-2.2 * breath) * W_GROUND_FREE
    dy += (-3.4 * tap) * W_HANDS
    dx += (1.2 * math.sin(hair_phase * 2)) * W_HANDS

    # Head tilts & focuses slightly
    hdx, hdy = rotate_disp(256.0, 286.0, head_tilt, W_HEAD)
    dx += hdx
    dy += hdy + (-1.0 * tap) * W_HEAD

    # Ear twitch & ahoge bounce
    edx, edy = rotate_disp(318.0, 154.0, ear_r_deg, W_EAR_R)
    dx += edx
    dy += edy
    adx, ady = rotate_disp(252.0, 114.0, ahoge_deg, W_AHOGE)
    dx += adx
    dy += ady

    # Flowing side hair
    depth = np.clip((YY - 160.0) / 210.0, 0.0, 1.0)
    env = depth**1.35
    dx += 4.2 * env * np.sin(hair_phase - depth * 2.2) * W_HAIR_L
    dx += 4.2 * env * np.sin(hair_phase - depth * 2.2 - 0.6) * W_HAIR_R

    # Little black starry cat plushie gently bobs along!
    pdx, pdy = rotate_disp(354.0, 405.0, 3.2 * math.sin(hair_phase), W_PLUSH)
    dx += pdx
    dy += pdy - 1.6 * tap * W_PLUSH

    # Tail wags happily behind plushie!
    dist = np.hypot(XX - 365.0, YY - 412.0)
    t_norm = np.clip(dist / 86.0, 0.0, 1.3)
    tdx, tdy = rotate_disp(365.0, 412.0, 10.5 * (t_norm**1.1) * np.sin(tail_phase - t_norm), W_TAIL)
    dx += tdx
    dy += tdy

    return warp_premul(pre, dx, dy)


def deform_sleeping(
    pre: np.ndarray,
    *,
    breath: float,
    hair_phase: float,
    ear_twitch: float,
) -> np.ndarray:
    dx = np.zeros_like(XX)
    dy = np.zeros_like(YY)

    # Deep cozy sleeping breath expanding chest/plushie gently
    dy += (-4.2 * breath) * S_CHEST
    dx += (XX - 258.0) * (0.016 * breath) * S_CHEST

    # Occasional dreamy ear twitch & ahoge settle
    edx, edy = rotate_disp(292.0, 206.0, ear_twitch, S_EAR_R)
    dx += edx
    dy += edy
    adx, ady = rotate_disp(226.0, 200.0, 3.2 * breath, S_AHOGE)
    dx += adx
    dy += ady

    # Soft breathing hair & curled tail drift
    dx += 3.2 * np.sin(hair_phase) * S_HAIR_R
    tdx, tdy = rotate_disp(212.0, 434.0, 4.2 * math.sin(hair_phase + 0.5), S_TAIL)
    dx += tdx
    dy += tdy

    return warp_premul(pre, dx, dy)


# ---------------------------------------------------------------------------
# 6. Subtle Polished Particle Overlays (used sparingly only on emote states)
# ---------------------------------------------------------------------------


def draw_four_point_star(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    if r <= 0.5 or color[3] <= 0:
        return
    inner = r * 0.28
    pts = [
        (cx, cy - r),
        (cx + inner, cy - inner),
        (cx + r, cy),
        (cx + inner, cy + inner),
        (cx, cy + r),
        (cx - inner, cy + inner),
        (cx - r, cy),
        (cx - inner, cy - inner),
    ]
    draw.polygon(pts, fill=color)


def draw_heart(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    if r <= 0.5 or color[3] <= 0:
        return
    pts = []
    for k in range(24):
        t = 2 * math.pi * k / 24
        hx = 16 * (math.sin(t) ** 3)
        hy = -(13 * math.cos(t) - 5 * math.cos(2 * t) - 2 * math.cos(3 * t) - math.cos(4 * t))
        pts.append((cx + hx * r / 17.0, cy + hy * r / 17.0))
    draw.polygon(pts, fill=color)


def draw_note(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    if r <= 0.5 or color[3] <= 0:
        return
    draw.ellipse((cx - r * 0.55, cy + r * 0.15, cx + r * 0.2, cy + r * 0.78), fill=color)
    draw.line(
        (cx + r * 0.12, cy + r * 0.42, cx + r * 0.12, cy - r * 0.75),
        fill=color,
        width=max(2, int(r * 0.18)),
    )
    draw.line(
        (cx + r * 0.12, cy - r * 0.75, cx + r * 0.72, cy - r * 0.42),
        fill=color,
        width=max(2, int(r * 0.22)),
    )


def draw_z(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    if r <= 0.5 or color[3] <= 0:
        return
    w = max(2, int(r * 0.22))
    draw.line((cx - r * 0.45, cy - r * 0.48, cx + r * 0.45, cy - r * 0.48), fill=color, width=w)
    draw.line((cx + r * 0.45, cy - r * 0.48, cx - r * 0.45, cy + r * 0.48), fill=color, width=w)
    draw.line((cx - r * 0.45, cy + r * 0.48, cx + r * 0.45, cy + r * 0.48), fill=color, width=w)


def draw_exclamation(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    if r <= 0.5 or color[3] <= 0:
        return
    w = max(3, int(r * 0.28))
    draw.rounded_rectangle(
        (cx - w / 2, cy - r * 0.75, cx + w / 2, cy + r * 0.15), radius=w / 2, fill=color
    )
    draw.ellipse((cx - w * 0.55, cy + r * 0.35, cx + w * 0.55, cy + r * 0.35 + w * 1.1), fill=color)


def draw_alert_badge(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    """Crisp anime rounded coral alert badge with white outline and bold exclamation mark."""
    if r <= 1.0 or color[3] <= 0:
        return
    a = color[3]
    # Outer white sticker border
    ow = r + 3.2
    draw.ellipse((cx - ow, cy - ow, cx + ow, cy + ow), fill=(255, 255, 255, a))
    # Main badge circle
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=color)
    # Soft glossy highlight arc at top-left
    hr = r * 0.34
    draw.ellipse(
        (cx - r * 0.52, cy - r * 0.62, cx - r * 0.52 + hr * 1.4, cy - r * 0.62 + hr),
        fill=(255, 255, 255, int(a * 0.45)),
    )
    # Bold white exclamation mark centered inside
    w = max(3.5, r * 0.27)
    draw.rounded_rectangle(
        (cx - w / 2, cy - r * 0.54, cx + w / 2, cy + r * 0.14),
        radius=w / 2,
        fill=(255, 255, 255, a),
    )
    dot_r = max(2.2, r * 0.155)
    draw.ellipse(
        (cx - dot_r, cy + r * 0.32, cx + dot_r, cy + r * 0.32 + dot_r * 2),
        fill=(255, 255, 255, a),
    )


def draw_sweat(
    draw: ImageDraw.ImageDraw, cx: float, cy: float, r: float, color: tuple[int, int, int, int]
) -> None:
    """Glossy anime teardrop sweat drop with white outline and specular highlight."""
    if r <= 1.0 or color[3] <= 0:
        return
    a = color[3]

    def drop_poly(rad: float) -> list[tuple[float, float]]:
        pts = [(cx, cy - rad * 1.45)]
        for k in range(17):
            ang = math.pi * (0.05 + 0.90 * k / 16.0)
            pts.append((cx + math.cos(ang) * rad * 0.78, cy + math.sin(ang) * rad * 0.92))
        return pts

    draw.polygon(drop_poly(r + 2.2), fill=(255, 255, 255, int(a * 0.92)))
    draw.polygon(drop_poly(r), fill=color)
    draw.ellipse(
        (cx - r * 0.38, cy + r * 0.02, cx - r * 0.08, cy + r * 0.38),
        fill=(255, 255, 255, int(a * 0.85)),
    )


def add_particles(
    frame: Image.Image, specs: list[tuple[str, float, float, float, tuple[int, int, int, int]]]
) -> Image.Image:
    if not specs:
        return frame
    overlay = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    glow = Image.new("RGBA", frame.size, (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    gd = ImageDraw.Draw(glow)
    for kind, x, y, r, color in specs:
        gcol = (color[0], color[1], color[2], int(color[3] * 0.42))
        if kind == "star":
            draw_four_point_star(gd, x, y, r * 1.35, gcol)
            draw_four_point_star(od, x, y, r, color)
        elif kind == "heart":
            draw_heart(gd, x, y, r * 1.25, gcol)
            draw_heart(od, x, y, r, color)
        elif kind == "note":
            draw_note(gd, x, y, r * 1.15, gcol)
            draw_note(od, x, y, r, color)
        elif kind == "dot":
            gd.ellipse((x - r * 1.3, y - r * 1.3, x + r * 1.3, y + r * 1.3), fill=gcol)
            od.ellipse((x - r, y - r, x + r, y + r), fill=color)
        elif kind == "z":
            draw_z(gd, x, y, r * 1.15, gcol)
            draw_z(od, x, y, r, color)
        elif kind == "bang":
            draw_exclamation(gd, x, y, r * 1.2, gcol)
            draw_exclamation(od, x, y, r, color)
        elif kind == "alert_badge":
            gd.ellipse((x - r * 1.25, y - r * 1.25, x + r * 1.25, y + r * 1.25), fill=gcol)
            draw_alert_badge(od, x, y, r, color)
        elif kind == "sweat":
            draw_sweat(od, x, y, r, color)
    glow = glow.filter(ImageFilter.GaussianBlur(radius=3.0))
    out = frame.copy()
    out.alpha_composite(glow)
    out.alpha_composite(overlay)
    return out


def blink_envelope(i: int, centers: list[int]) -> float:
    """5-frame natural anime blink: 0 -> 0.55 -> 1.0 -> 1.0 -> 0.50 -> 0."""
    val = 0.0
    for c in centers:
        d = abs(i - c)
        if d <= 0.5:
            val = max(val, 1.0)
        elif d <= 1.5:
            val = max(val, 0.85)
        elif d <= 2.5:
            val = max(val, 0.45)
    return val


def ear_twitch_envelope(i: int, center: int, amp: float = 9.0) -> float:
    d = i - center
    if -4 <= d <= 5:
        u = (d + 4) / 9.0
        return amp * math.sin(u * math.pi * 2.0) * math.sin(u * math.pi)
    return 0.0


def blend_premul(a: np.ndarray, b: np.ndarray, t: float) -> np.ndarray:
    u = float(smoothstep(0.0, 1.0, t))
    return a * (1.0 - u) + b * u


# ---------------------------------------------------------------------------
# 7. Clip Generators (all mathematically periodic at 24fps!)
# ---------------------------------------------------------------------------


def make_idle(idle_pre: np.ndarray, blink_pre: np.ndarray) -> list[Image.Image]:
    """104 frames @ 24fps (4.33s) matching Bailong's organic rhythm — pure hair/tail/ear/blink life."""
    n = 104
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        breath = math.sin(p * 2)  # 2 gentle breaths per cycle
        blink = blink_envelope(i, [28, 72, 81])  # single blink + playful double-blink
        # Subtle Bailong-style head dip & tilt when blinking
        nod = 2.4 * blink + 0.8 * math.sin(p * 2 - 0.5)
        tilt = 1.9 * math.sin(p) + 0.6 * math.sin(p * 2 + 0.3)
        ear_l = ear_twitch_envelope(i, 18, 9.5) + 1.4 * math.sin(p * 2 + 0.4)
        ear_r = ear_twitch_envelope(i, 62, -10.0) - 1.4 * math.sin(p * 2 + 0.4)
        ahoge = 6.5 * math.sin(p * 2 - 0.7) + 4.0 * math.sin(p * 4)

        expr = apply_standing_blink(idle_pre, blink_pre, blink, is_idle_pair=True)
        expr = apply_blush_and_sparkle(expr, eye_glint=0.45 + 0.35 * math.sin(p * 3))
        warped = deform_standing(
            expr,
            breath=breath,
            head_tilt=tilt,
            head_nod=nod,
            hair_phase=p * 2,
            hair_amp=6.8,
            tail_phase=p * 3,
            tail_amp=13.5,
            ear_l_deg=ear_l,
            ear_r_deg=ear_r,
            ahoge_deg=ahoge,
            body_sway_deg=0.75 * math.sin(p),
        )
        frames.append(from_premul(warped))
    return frames


def make_thinking(thinking_pre: np.ndarray, blink_pre: np.ndarray) -> list[Image.Image]:
    n = 72  # 3.0s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        breath = math.sin(p * 2)
        blink = blink_envelope(i, [36])
        tilt = -3.2 + 2.4 * math.sin(p)
        pupil_x = 2.6 * math.sin(p)
        pupil_y = -1.6 * (0.5 + 0.5 * math.cos(p))

        expr = apply_standing_blink(thinking_pre, blink_pre, blink, is_idle_pair=False)
        warped = deform_standing(
            expr,
            breath=breath,
            head_tilt=tilt,
            head_nod=1.8 * blink,
            hair_phase=p * 2,
            hair_amp=5.4,
            tail_phase=p * 2,
            tail_amp=9.5,
            ear_l_deg=ear_twitch_envelope(i, 24, 8.0) - 2.0,
            ear_r_deg=ear_twitch_envelope(i, 52, -7.5) + 1.5,
            ahoge_deg=5.0 * math.sin(p * 2 - 0.6),
            pupil_dx=pupil_x,
            pupil_dy=pupil_y,
        )
        particles = []
        for idx in range(3):
            phase = ((i / n) + idx * 0.33) % 1.0
            a = int(195 * math.sin(phase * math.pi))
            r = 4.5 + idx * 2.0
            x = 384 + idx * 12 + math.sin(phase * math.pi * 2) * 3
            y = 166 - phase * 62
            col = (158, 178, 255, a) if idx != 1 else (228, 172, 255, a)
            particles.append(("star" if idx == 2 else "dot", x, y, r, col))
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_working(working_pre: np.ndarray) -> list[Image.Image]:
    n = 60  # 2.5s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        breath = math.sin(p * 2)
        tap = abs(math.sin(p * 5))
        blink = blink_envelope(i, [26])
        expr = apply_working_blink(working_pre, blink)
        warped = deform_working(
            expr,
            breath=breath,
            tap=tap,
            head_tilt=1.6 * math.sin(p * 2) + 1.2 * blink,
            hair_phase=p * 2,
            tail_phase=p * 4,
            ear_r_deg=ear_twitch_envelope(i, 42, -8.5),
            ahoge_deg=7.5 * math.sin(p * 4),
        )
        particles = []
        for idx in range(2):
            phase = ((i / n) + idx * 0.5) % 1.0
            a = int(185 * math.sin(phase * math.pi))
            x = 136 + idx * 24 + math.sin(phase * 4) * 4
            y = 264 - phase * 52
            col = (142, 224, 255, a) if idx == 0 else (206, 166, 255, a)
            particles.append(("star", x, y, 5.5 + 3.5 * math.sin(phase * math.pi), col))
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_happy(happy_pre: np.ndarray) -> list[Image.Image]:
    n = 60  # 2.5s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        hop = abs(math.sin(p * 2))
        # Rhythmic idol singing mouth & sparkle
        sing = 0.24 * (0.5 + 0.5 * math.sin(p * 4))
        expr = apply_blush_and_sparkle(
            happy_pre, blush_boost=0.35 + 0.25 * hop, eye_glint=0.6 + 0.4 * hop, left_eye_only=True
        )
        warped = deform_standing(
            expr,
            breath=math.sin(p * 2),
            head_tilt=3.8 * math.sin(p * 2),
            hair_phase=p * 3,
            hair_amp=10.5,
            tail_phase=p * 4,
            tail_amp=16.5,
            ear_l_deg=6.0 * hop,
            ear_r_deg=-6.0 * hop,
            ahoge_deg=11.0 * math.sin(p * 4 - 0.5),
            body_bounce_y=-11.0 * hop,
            body_sway_deg=2.6 * math.sin(p * 2),
            squash_x=-0.018 * hop + 0.014 * (1 - hop),
            squash_y=0.022 * hop - 0.016 * (1 - hop),
            mouth_open=sing,
        )
        particles = []
        for idx, (kind, bx, by, col) in enumerate(
            [
                ("note", 104, 158, (255, 148, 214)),
                ("star", 412, 132, (255, 214, 118)),
                ("note", 398, 194, (158, 186, 255)),
            ]
        ):
            phase = ((i / n) + idx * 0.33) % 1.0
            a = int(225 * math.sin(phase * math.pi))
            particles.append(
                (kind, bx + math.sin(phase * math.pi * 2) * 7, by - phase * 44, 10.5, (*col, a))
            )
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_touch(touch_pre: np.ndarray) -> list[Image.Image]:
    n = 60  # 2.5s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        squish = math.sin(p * 2)
        blush = 0.55 + 0.45 * (0.5 + 0.5 * math.sin(p * 2))
        expr = apply_blush_and_sparkle(touch_pre, blush_boost=blush)
        warped = deform_standing(
            expr,
            breath=squish,
            head_tilt=3.6 * math.sin(p),
            head_nod=2.2 * max(0.0, squish),
            hair_phase=p * 3,
            hair_amp=8.0,
            tail_phase=p * 5,  # fast joyful tail wag on headpat!
            tail_amp=18.0,
            ear_l_deg=-7.5 * abs(math.sin(p * 2)),
            ear_r_deg=7.5 * abs(math.sin(p * 2)),
            ahoge_deg=9.0 * math.sin(p * 3),
            squash_x=0.020 * squish,
            squash_y=-0.022 * squish,
            body_bounce_y=-4.5 * max(0.0, -squish),
        )
        particles = []
        for idx, (bx, by, col) in enumerate(
            [
                (136, 116, (255, 128, 178)),
                (382, 110, (255, 160, 206)),
                (258, 76, (255, 198, 132)),
            ]
        ):
            phase = ((i / n) + idx * 0.33) % 1.0
            a = int(225 * math.sin(phase * math.pi))
            kind = "star" if idx == 2 else "heart"
            particles.append((kind, bx + math.sin(phase * 4) * 5, by - phase * 40, 10.5, (*col, a)))
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_drag(drag_pre: np.ndarray, blink_pre: np.ndarray) -> list[Image.Image]:
    n = 48  # 2.0s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        swing = math.sin(p)
        kick = math.sin(p * 2)
        blink = blink_envelope(i, [24])
        expr = apply_standing_blink(drag_pre, blink_pre, blink * 0.85, is_idle_pair=False)
        warped = deform_standing(
            expr,
            collar_swing_deg=8.2 * swing,
            body_bounce_y=3.2 * kick,
            hair_phase=p * 2 + 0.8,  # hair lags behind collar swing!
            hair_amp=12.0,
            tail_phase=p * 3 + 0.6,
            tail_amp=15.0,
            ear_l_deg=-6.0 - 3.5 * abs(swing),
            ear_r_deg=6.0 + 3.5 * abs(swing),
            ahoge_deg=-10.0 * math.cos(p),
        )
        frames.append(from_premul(warped))
    return frames


M_FIST_L = ellipse_mask(212.0, 326.0, 26.0, 22.0, softness=0.35)
M_FIST_R = ellipse_mask(298.0, 326.0, 26.0, 22.0, softness=0.35)


def compose_warning_base(idle_pre: np.ndarray, drag_pre: np.ndarray) -> np.ndarray:
    """Keep drag's expressive worried face & fists, grounded cleanly onto idle's standing legs."""
    leg_zone = (
        smoothstep(392.0, 412.0, YY)
        * smoothstep(182.0, 198.0, XX)
        * (1.0 - smoothstep(314.0, 330.0, XX))
    )[:, :, None]
    return drag_pre * (1.0 - leg_zone) + idle_pre * leg_zone


def make_warning(warn_pre: np.ndarray, blink_pre: np.ndarray) -> list[Image.Image]:
    """Lively 3-beat grounded flustered alert: startled hop -> look left/right + sweat -> blink settle."""
    n = 60  # 2.5s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n

        # Beat 1 (0..16): elastic startled hop on landing; Beat 2 (16..44): anxious sway; Beat 3: settle
        if i < 16:
            u = i / 16.0
            hop = math.sin(u * math.pi) ** 0.85
            squash = -0.024 * hop + 0.020 * math.sin(min(1.0, max(0.0, (u - 0.65) / 0.35)) * math.pi)
            sway = 0.0
            tilt = -2.2 * math.sin(u * math.pi)
            pupil_dx = 0.0
            ear_perk = 5.5 * hop
            fist_l = -5.5 * hop
            fist_r = -5.5 * hop
            gasp = 0.22 * hop
        elif i < 44:
            u = (i - 16) / 28.0
            wave = math.sin(u * 2 * math.pi)
            hop = 0.25 * abs(math.sin(u * 2 * math.pi))
            squash = -0.010 * hop
            sway = 2.6 * wave
            tilt = 4.6 * wave
            pupil_dx = 2.8 * wave
            ear_perk = 2.5 + 2.5 * abs(wave)
            fist_l = -4.2 * max(0.0, math.sin(u * 4 * math.pi))
            fist_r = -4.2 * max(0.0, -math.sin(u * 4 * math.pi))
            gasp = 0.14 * (0.5 + 0.5 * math.cos(u * 4 * math.pi))
        else:
            u = (i - 44) / 16.0
            hop = 0.0
            squash = 0.014 * math.sin(u * math.pi)
            sway = 0.0
            tilt = 0.0
            pupil_dx = 0.0
            ear_perk = 1.5 * math.sin(u * math.pi)
            fist_l = 0.0
            fist_r = 0.0
            gasp = 0.08 * math.sin(u * math.pi)

        blink = blink_envelope(i, [48])
        expr = apply_standing_blink(warn_pre, blink_pre, blink * 0.9, is_idle_pair=False)
        expr = apply_blush_and_sparkle(expr, blush_boost=0.55 + 0.25 * hop, eye_glint=0.75)

        # Gentle flustered hand-fidget displacement before full body rig
        if abs(fist_l) > 1e-3 or abs(fist_r) > 1e-3:
            fdy = fist_l * M_FIST_L + fist_r * M_FIST_R
            fdx = (fist_l * 0.35) * M_FIST_L - (fist_r * 0.35) * M_FIST_R
            expr = warp_premul(expr, fdx, fdy)

        warped = deform_standing(
            expr,
            breath=0.8 * math.sin(p * 2),
            head_tilt=tilt,
            head_nod=2.2 * blink,
            hair_phase=p * 3,
            hair_amp=9.5,
            tail_phase=p * 5,
            tail_amp=16.5,
            ear_l_deg=ear_perk,
            ear_r_deg=-ear_perk,
            ahoge_deg=11.0 * math.sin(p * 4) + 5.0 * hop,
            body_bounce_y=-10.5 * hop,
            body_sway_deg=sway,
            squash_x=-squash,
            squash_y=squash,
            pupil_dx=pupil_dx,
            mouth_open=gasp,
        )

        # Anime alert badge (! pop-in with elastic overshoot) + sliding blue sweat-drop
        if i < 10:
            s = i / 10.0
            badge_scale = 1.15 * math.sin(s * math.pi * 0.65)
            badge_alpha = int(255 * min(1.0, s * 2.2))
        elif i < 52:
            badge_scale = 1.0 + 0.07 * math.sin((i - 10) * 0.35)
            badge_alpha = 250
        else:
            s = (60 - i) / 8.0
            badge_scale = 0.8 + 0.2 * s
            badge_alpha = int(250 * s)

        particles: list[tuple[str, float, float, float, tuple[int, int, int, int]]] = [
            (
                "alert_badge",
                414.0,
                100.0 - 5.0 * hop,
                21.0 * max(0.1, badge_scale),
                (244, 108, 108, max(0, min(255, badge_alpha))),
            ),
        ]
        # Glossy anime sweat drop sliding down near her temple during Beat 2 (frames 12..46)
        if 12 <= i <= 46:
            su = (i - 12) / 34.0
            sa = int(235 * math.sin(su * math.pi))
            particles.append(
                ("sweat", 324.0 + sway * 1.4, 182.0 + su * 28.0, 9.0, (124, 206, 255, sa))
            )
        # Small sparkling alert star on upper-left during hop
        if i < 26:
            tu = i / 26.0
            ta = int(225 * math.sin(tu * math.pi))
            particles.append(("star", 112.0, 126.0 - tu * 16.0, 10.5, (255, 210, 112, ta)))

        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_sleep(sleep_pre: np.ndarray) -> list[Image.Image]:
    n = 80  # 3.33s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        breath = math.sin(p)
        ear_tw = ear_twitch_envelope(i, 48, 7.5)
        warped = deform_sleeping(sleep_pre, breath=breath, hair_phase=p, ear_twitch=ear_tw)
        particles = []
        for idx in range(3):
            phase = ((i / n) + idx * 0.33) % 1.0
            a = int(205 * math.sin(phase * math.pi))
            r = 8.0 + idx * 2.8
            x = 368 + phase * 36 + math.sin(phase * math.pi * 2) * 5
            y = 196 - phase * 92
            particles.append(("z", x, y, r, (156, 154, 248, a)))
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_wink(idle_pre: np.ndarray, blink_pre: np.ndarray, wink_pre: np.ndarray) -> list[Image.Image]:
    """Smooth idle -> anticipation -> crisp 3-frame hop-swap into wink -> smooth settle back to idle."""
    n = 64  # 2.67s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        if i < 6:
            u = i / 6.0
            mix = 0.0
            hop = -0.35 * math.sin(u * math.pi)
            tilt = -1.5 * math.sin(u * math.pi)
        elif i < 9:
            # Crisp 3-frame bounce-peak blend (zero ghosting!)
            mix = (i - 5) / 4.0
            hop = 0.4 + 0.6 * math.sin(mix * math.pi * 0.5)
            tilt = 3.2 * mix
        elif i < 50:
            sub = (i - 9) / 41.0
            mix = 1.0
            hop = 0.55 + 0.45 * math.cos(sub * math.pi * 2)
            tilt = 3.0 * math.cos(sub * math.pi * 2)
        elif i < 53:
            u = (i - 49) / 4.0
            mix = 1.0 - u
            hop = 0.35 * (1.0 - u)
            tilt = 1.8 * (1.0 - u)
        else:
            mix = 0.0
            hop = 0.0
            tilt = 0.0

        idle_expr = apply_standing_blink(idle_pre, blink_pre, blink_envelope(i, [57]), is_idle_pair=True)
        wink_expr = apply_blush_and_sparkle(
            wink_pre, blush_boost=0.45, eye_glint=0.75, left_eye_only=True
        )
        base = (
            idle_expr
            if mix <= 0.0
            else wink_expr
            if mix >= 1.0
            else blend_premul(idle_expr, wink_expr, mix)
        )

        warped = deform_standing(
            base,
            breath=math.sin(p * 2),
            head_tilt=tilt,
            hair_phase=p * 2,
            hair_amp=8.2,
            tail_phase=p * 4,
            tail_amp=15.0,
            ear_l_deg=5.0 * max(0.0, hop),
            ear_r_deg=-5.0 * max(0.0, hop),
            ahoge_deg=8.0 * math.sin(p * 3),
            body_bounce_y=-7.5 * hop,
            squash_x=-0.015 * hop,
            squash_y=0.019 * hop,
        )
        particles = []
        if 9 <= i <= 50:
            sub = (i - 9) / 41.0
            a = int(225 * math.sin(sub * math.pi))
            particles = [
                ("star", 104, 144 - 18 * sub, 12.0, (255, 168, 224, a)),
                ("star", 412, 128 - 16 * sub, 10.5, (148, 212, 255, a)),
            ]
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_quota(
    idle_pre: np.ndarray, thinking_pre: np.ndarray, wink_pre: np.ndarray, blink_pre: np.ndarray
) -> list[Image.Image]:
    """Antigravity quota check: crisp idle -> curious thinking -> confident star wink -> idle."""
    n = 72  # 3.0s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        if i < 4:
            base = blend_premul(idle_pre, thinking_pre, i / 4.0)
            tilt, hop = -2.4 * (i / 4.0), 0.0
        elif i < 31:
            sub = (i - 4) / 27.0
            base = apply_standing_blink(
                thinking_pre, blink_pre, blink_envelope(i, [18]), is_idle_pair=False
            )
            tilt, hop = -2.6 + 1.4 * math.sin(sub * math.pi), 0.0
        elif i < 35:
            u = (i - 30) / 4.0
            base = blend_premul(thinking_pre, wink_pre, u)
            tilt, hop = -1.5 * (1 - u) + 3.0 * u, math.sin(u * math.pi)
        elif i < 65:
            sub = (i - 35) / 30.0
            base = apply_blush_and_sparkle(wink_pre, blush_boost=0.4, eye_glint=0.8, left_eye_only=True)
            tilt, hop = 2.6 * math.cos(sub * math.pi), 0.7 * math.sin(sub * math.pi)
        elif i < 69:
            u = (i - 64) / 4.0
            base = blend_premul(wink_pre, idle_pre, u)
            tilt, hop = 1.2 * (1 - u), 0.0
        else:
            base = idle_pre
            tilt, hop = 0.0, 0.0

        warped = deform_standing(
            base,
            breath=math.sin(p * 2),
            head_tilt=tilt,
            hair_phase=p * 2,
            hair_amp=7.6,
            tail_phase=p * 3,
            tail_amp=14.0,
            ear_l_deg=ear_twitch_envelope(i, 16, 8.0),
            ear_r_deg=ear_twitch_envelope(i, 42, -8.0),
            ahoge_deg=7.0 * math.sin(p * 3),
            body_bounce_y=-7.0 * hop,
            squash_x=-0.014 * hop,
            squash_y=0.018 * hop,
        )
        particles = []
        if 34 <= i <= 65:
            sub = (i - 34) / 31.0
            a = int(230 * math.sin(sub * math.pi))
            particles = [
                ("star", 412, 122 - 20 * sub, 13.0, (140, 224, 255, a)),
                ("star", 104, 138 - 16 * sub, 11.5, (242, 162, 255, a)),
                ("star", 256, 62 - 12 * sub, 10.5, (255, 222, 128, a)),
            ]
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_cheer(idle_pre: np.ndarray, happy_pre: np.ndarray, wink_pre: np.ndarray) -> list[Image.Image]:
    """Crisp idol cheer: idle -> happy bounce -> playful wink -> idle."""
    n = 72  # 3.0s @ 24fps
    frames = []
    for i in range(n):
        p = 2 * math.pi * i / n
        if i < 4:
            base = blend_premul(idle_pre, happy_pre, i / 4.0)
            hop, tilt = math.sin((i / 4.0) * math.pi * 0.5), 2.5 * (i / 4.0)
        elif i < 35:
            sub = (i - 4) / 31.0
            base = apply_blush_and_sparkle(happy_pre, blush_boost=0.4, eye_glint=0.7, left_eye_only=True)
            hop, tilt = abs(math.sin(sub * math.pi * 2)), 3.2 * math.sin(sub * math.pi * 2)
        elif i < 39:
            u = (i - 34) / 4.0
            base = blend_premul(happy_pre, wink_pre, u)
            hop, tilt = math.sin(u * math.pi), -2.5 * u
        elif i < 66:
            sub = (i - 39) / 27.0
            base = apply_blush_and_sparkle(wink_pre, blush_boost=0.4, eye_glint=0.7, left_eye_only=True)
            hop, tilt = abs(math.sin(sub * math.pi)), -2.8 * math.sin(sub * math.pi)
        elif i < 70:
            u = (i - 65) / 4.0
            base = blend_premul(wink_pre, idle_pre, u)
            hop, tilt = 0.0, -1.2 * (1 - u)
        else:
            base = idle_pre
            hop, tilt = 0.0, 0.0

        warped = deform_standing(
            base,
            breath=math.sin(p * 2),
            head_tilt=tilt,
            hair_phase=p * 3,
            hair_amp=9.8,
            tail_phase=p * 4,
            tail_amp=16.0,
            ear_l_deg=5.0 * hop,
            ear_r_deg=-5.0 * hop,
            ahoge_deg=9.5 * math.sin(p * 4),
            body_bounce_y=-9.5 * hop,
            squash_x=-0.017 * hop,
            squash_y=0.021 * hop,
        )
        particles = []
        if 4 <= i <= 66:
            sub = ((i - 4) % 31) / 31.0
            a = int(225 * math.sin(sub * math.pi))
            particles = [
                ("star", 106, 126 - 22 * sub, 12.0, (255, 212, 118, a)),
                ("star", 408, 126 - 22 * sub, 12.0, (162, 206, 255, a)),
            ]
        frames.append(add_particles(from_premul(warped), particles))
    return frames


def make_landing(idle_pre: np.ndarray, blink_pre: np.ndarray) -> list[Image.Image]:
    """18-frame (0.75s) elastic landing cushion after drag with hair/ear/tail follow-through."""
    n = 18
    frames = []
    for i in range(n):
        u = i / (n - 1)
        # Damped spring landing: drops slightly, squashes at u=0.22, rebounds cleanly to 0 at u=1
        damp = math.exp(-4.2 * u) * math.sin(u * math.pi * 2.2)
        squash = math.exp(-5.0 * u) * math.sin(u * math.pi * 1.8)
        blink = blink_envelope(i, [4])
        expr = apply_standing_blink(idle_pre, blink_pre, blink, is_idle_pair=True)
        warped = deform_standing(
            expr,
            head_nod=5.5 * squash,
            hair_phase=u * math.pi * 2.5,
            hair_amp=11.0 * math.exp(-2.8 * u),
            tail_phase=u * math.pi * 3.0,
            tail_amp=16.0 * math.exp(-2.5 * u),
            ear_l_deg=-10.0 * squash,
            ear_r_deg=10.0 * squash,
            ahoge_deg=-14.0 * damp,
            body_bounce_y=-10.0 * (1.0 - min(1.0, u * 4.5)) + 6.0 * squash,
            squash_x=0.045 * squash,
            squash_y=-0.055 * squash,
        )
        frames.append(from_premul(warped))
    return frames


def make_bridge(
    src_pre: np.ndarray, dst_pre: np.ndarray, *, drop_px: float = 0.0, frames_count: int = 8
) -> list[Image.Image]:
    """Crisp 8-frame (0.33s) Live2D-cushioned transition bridge between idle and posture clips."""
    frames = []
    for i in range(frames_count):
        u = i / (frames_count - 1)
        # Fast 3-frame core crossfade centered around u=0.5 with subtle anticipation dip
        mix = float(smoothstep(0.28, 0.72, u))
        base = blend_premul(src_pre, dst_pre, mix)
        arc = math.sin(u * math.pi)
        warped = deform_standing(
            base,
            head_nod=drop_px * arc,
            hair_phase=u * math.pi * 1.5,
            hair_amp=7.5 * arc,
            tail_phase=u * math.pi * 2.0,
            tail_amp=10.0 * arc,
            squash_x=0.022 * arc,
            squash_y=-0.028 * arc,
        )
        frames.append(from_premul(warped))
    return frames


def save_webp(path: Path, frames: list[Image.Image], fps: int = FPS) -> None:
    duration_ms = round(1000 / fps)
    path.parent.mkdir(parents=True, exist_ok=True)
    frames[0].save(
        path,
        format="WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        lossless=False,
        quality=84,
        method=4,
    )


def make_contact_sheet(sprites: dict[str, Image.Image], dest: Path) -> None:
    cols = 4
    rows = math.ceil(len(sprites) / cols)
    cell = 280
    sheet = Image.new("RGBA", (cols * cell, rows * cell), (26, 24, 48, 255))
    draw = ImageDraw.Draw(sheet)
    for idx, (label, sp) in enumerate(sprites.items()):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell, r * cell
        for by in range(0, cell, 20):
            for bx in range(0, cell, 20):
                col = (34, 32, 62, 255) if ((bx // 20 + by // 20) % 2 == 0) else (24, 22, 46, 255)
                draw.rectangle((x0 + bx, y0 + by, x0 + bx + 20, y0 + by + 20), fill=col)
        thumb = sp.resize((248, 248), Image.Resampling.LANCZOS)
        sheet.alpha_composite(thumb, (x0 + 16, y0 + 24))
        draw.rectangle((x0 + 8, y0 + 6, x0 + 170, y0 + 28), fill=(15, 14, 32, 210))
        draw.text((x0 + 14, y0 + 10), label, fill=(240, 244, 255, 255))
    dest.parent.mkdir(parents=True, exist_ok=True)
    sheet.convert("RGB").save(dest)


def make_motion_strip(
    idle_frames: list[Image.Image], wink_frames: list[Image.Image], dest: Path
) -> None:
    """Render 6-frame motion strip (idle blink + hair/tail sway + wink blend) for visual QA."""
    samples = [
        ("idle f0 (open)", idle_frames[0]),
        ("idle f26 (half-blink)", idle_frames[26]),
        ("idle f28 (closed+nod)", idle_frames[28]),
        ("idle f52 (tail+hair)", idle_frames[52]),
        ("wink f9 (blend-in)", wink_frames[9]),
        ("wink f24 (peak wink)", wink_frames[24]),
    ]
    w = 256
    strip = Image.new("RGBA", (w * len(samples), w + 28), (24, 22, 46, 255))
    draw = ImageDraw.Draw(strip)
    for idx, (title, frame) in enumerate(samples):
        x0 = idx * w
        thumb = frame.resize((w, w), Image.Resampling.LANCZOS)
        strip.alpha_composite(thumb, (x0, 24))
        draw.text((x0 + 8, 6), title, fill=(238, 242, 255, 255))
    dest.parent.mkdir(parents=True, exist_ok=True)
    strip.convert("RGB").save(dest)


def main() -> None:
    raw_files = {
        "idle": (KEYFRAMES / "01_idle.jpg", 436),
        "idle_blink": (KEYFRAMES / "01b_idle_blink.jpg", 436),
        "thinking": (KEYFRAMES / "02_thinking.jpg", 436),
        "working": (KEYFRAMES / "03_working.jpg", 398),
        "happy": (KEYFRAMES / "04_happy.jpg", 436),
        "touch": (KEYFRAMES / "05_touch.jpg", 436),
        "drag": (KEYFRAMES / "06_drag.jpg", 432),
        "wink": (KEYFRAMES / "12_wink.jpg", 436),
    }

    cutouts: dict[str, Image.Image] = {}
    pre: dict[str, np.ndarray] = {}
    cutout_dir = ROOT / "i2v_pipeline" / "cutouts"
    cutout_dir.mkdir(parents=True, exist_ok=True)

    for key, (src_path, target_h) in raw_files.items():
        matted = matte_white_bg(Image.open(src_path))
        norm = normalize_sprite(matted, target_h=target_h)
        cutouts[key] = norm
        pre[key] = to_premul(norm)
        norm.save(cutout_dir / f"{key}.png")

    sleep_raw = Image.open(ASSETS / "cat-sleep.png").convert("RGBA")
    cutouts["sleep"] = normalize_sprite(sleep_raw, target_h=388)
    pre["sleep"] = to_premul(cutouts["sleep"])
    cutouts["sleep"].save(cutout_dir / "sleep.png")

    # Update fallback static built-in PNGs with cleaner hair-pocket cutouts too
    cutouts["idle"].save(ASSETS / "cat.png")
    cutouts["working"].save(ASSETS / "cat-working.png")
    cutouts["happy"].save(ASSETS / "cat-happy.png")

    make_contact_sheet(cutouts, LOCAL_QA)

    PACK_DIR.mkdir(parents=True, exist_ok=True)
    # Remove stale legacy webp files before rebuilding unified pack
    for old in PACK_DIR.glob("*.webp"):
        old.unlink()

    idle_frames = make_idle(pre["idle"], pre["idle_blink"])
    wink_frames = make_wink(pre["idle"], pre["idle_blink"], pre["wink"])
    make_motion_strip(idle_frames, wink_frames, LOCAL_STRIP)

    warn_kf = KEYFRAMES / "07_warning.jpg"
    if warn_kf.is_file():
        warn_norm = normalize_sprite(matte_white_bg(Image.open(warn_kf)), target_h=436)
        pre["warning"] = to_premul(warn_norm)
        cutouts["warning"] = warn_norm
    else:
        pre["warning"] = compose_warning_base(pre["idle"], pre["drag"])
        cutouts["warning"] = from_premul(pre["warning"])
    cutouts["warning"].save(cutout_dir / "warning.png")

    # Fresh cushioned enter/leave bridge clips for seamless posture transitions
    bridge_defs = {
        "thinking": ("thinking-in.webp", "thinking-out.webp", pre["thinking"], 2.0),
        "working": ("working-in.webp", "working-out.webp", pre["working"], 6.0),
        "sleep": ("sleep-in.webp", "sleep-out.webp", pre["sleep"], 7.0),
        "warning": ("warning-in.webp", "warning-out.webp", pre["warning"], 3.0),
    }
    bridge_meta: dict[str, dict[str, str]] = {}
    for bkey, (enter_f, leave_f, target_pre, drop) in bridge_defs.items():
        save_webp(PACK_DIR / enter_f, make_bridge(pre["idle"], target_pre, drop_px=drop), fps=FPS)
        save_webp(PACK_DIR / leave_f, make_bridge(target_pre, pre["idle"], drop_px=-drop * 0.5), fps=FPS)
        bridge_meta[bkey] = {"enter": enter_f, "leave": leave_f}
    save_webp(
        PACK_DIR / "drag-in.webp",
        make_bridge(pre["idle"], pre["drag"], drop_px=-4.0, frames_count=6),
        fps=FPS,
    )
    bridge_meta["drag"] = {"enter": "drag-in.webp"}

    clips_spec = [
        ("idle", "双星日常待机", "待机与互动", idle_frames),
        ("touch", "害羞摸头回应", "表情与卖萌", make_touch(pre["touch"])),
        ("wink", "双星眨眼卖萌", "表情与卖萌", wink_frames),
        ("drag", "被拎起晃脚", "待机与互动", make_drag(pre["drag"], pre["idle_blink"])),
        ("landing", "轻盈落地回弹", "待机与互动", make_landing(pre["idle"], pre["idle_blink"])),
        ("thinking", "托腮好奇思考", "任务", make_thinking(pre["thinking"], pre["idle_blink"])),
        ("working", "专注敲猫猫电脑", "任务", make_working(pre["working"])),
        ("happy", "闪耀舞台开唱", "表演与日常", make_happy(pre["happy"])),
        ("cheer", "双星应援打call", "表演与日常", make_cheer(pre["idle"], pre["happy"], pre["wink"])),
        ("warning", "低额度慌张提醒", "任务", make_warning(pre["warning"], pre["idle_blink"])),
        ("sleep", "抱小黑猫充电小憩", "待机与互动", make_sleep(pre["sleep"])),
        (
            "quota",
            "查阅 Antigravity 额度",
            "额度",
            make_quota(pre["idle"], pre["thinking"], pre["wink"], pre["idle_blink"]),
        ),
    ]

    manifest_clips = []
    for key, title, category, frames in clips_spec:
        filename = f"{key}.webp"
        save_webp(PACK_DIR / filename, frames, fps=FPS)
        entry = {
            "id": key,
            "name": title,
            "category": category,
            "file": filename,
            "fps": FPS,
            "frames": len(frames),
        }
        entry.update(bridge_meta.get(key, {}))
        manifest_clips.append(entry)

    manifest = {
        "schema": "tripet.pack.v1",
        "name": "Gemini",
        "clips": manifest_clips,
        "actions": {
            "idle": ["idle"],
            "touch": ["touch", "wink"],
            "drag": ["drag"],
            "landing": ["landing"],
            "started": ["cheer"],
            "thinking": ["thinking"],
            "working": ["working"],
            "editing": ["working"],
            "replying": ["wink", "thinking"],
            "waiting": ["warning"],
            "error": ["warning"],
            "happy": ["happy", "cheer"],
            "warning": ["warning"],
            "sleep": ["sleep"],
            "quota": ["quota"],
            "balance": ["quota"],
            "music": ["happy", "cheer"],
            "random": ["wink", "happy", "cheer", "touch", "thinking", "quota"],
        },
    }
    (PACK_DIR / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    total_kb = sum(p.stat().st_size for p in PACK_DIR.glob("*.webp")) / 1024
    print(
        f"Built Live2D-rigged StarCat pack: {len(manifest_clips)} clips @ {FPS}fps ({total_kb:.1f} KB total)"
    )
    print(f"QA sheets: {LOCAL_QA} | {LOCAL_STRIP}")


if __name__ == "__main__":
    main()

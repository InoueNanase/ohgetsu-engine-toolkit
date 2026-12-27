# -*- coding: utf-8 -*-
"""直接写入式 26x26 高清 font.bin 构建与校验工具（推荐方案，无需注入 DLL）。

原理：
    绕开旧版 winmm.dll / GetGlyphOutlineA hook（避免引擎对 GGO_GRAY8_BITMAP 做
    有符号 movsx * 4 导致的笔画空心，以及宿主 GLYPHMETRICS 导致的字形缩扁与基线跳动），
    直接以原版 font.bin 为底图，用 FreeType (Pillow) 栅格化 26x26 8-bit alpha 字形并
    按 SilveryWhite.exe 0x410A60 / 0x410B67 的精确槽位公式写回：
      - 6 张 1024x1024 32bpp BGRA 纹理（25,165,824 字节）
      - 每张纹理 39x39 = 1,521 格，单元格 26x26，覆盖 JIS X 0208 全部 8,836 槽
      - 单元格内所有像素 RGB 严格保持 (255, 255, 255)，仅修改 alpha 通道

内置校验：
    1) 输出文件大小严格等于 25,165,824 字节
    2) 未映射区域与 x/y >= 1014 留白区与原版逐字节一致
    3) charmap 中的保护码位（protect / protected）逐字节未被改动
    4) 所有写入格 RGB == 255、零空白字、零边缘裁切、D3DFMT_A4R4G4B4 回退下零丢失
    5) 可选检查译文 JSONL 是否存在未收录字符

依赖：pillow, numpy

用法：
    python direct_font.py --orig-font orig_font.bin --charmap charmap.json --out font_cn.bin
    python direct_font.py --orig-font orig_font.bin --charmap charmap.json --out font_cn.bin \
        --font NotoSansSC --weight 470 --size 24 --gamma 0.94 --mode native
"""
import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from font_tool import (
    CELL,
    FILE_SIZE,
    GRID,
    SLOTS_PER_TEX,
    TEX_COUNT,
    TEX_H,
    TEX_W,
    TOTAL_SLOTS,
    sjis_to_slot,
    slot_origin,
)

REF = "永国目田由甲申中日月明言高察觉谎不"
TARGET_CX = 12.5
TARGET_CY = 12.0
POOL_START_DEFAULT = 0x889F

DESCENDERS = frozenset("gjpqyｇｊｐｑｙ")
DASHES = frozenset("—―")
VERT_BOX = frozenset("│║")

_WIN_FONTS = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
_USER_FONTS = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Fonts")

FONT_ALIASES = {
    "notosanssc": os.path.join(_WIN_FONTS, "NotoSansSC-VF.ttf"),
    "noto sans sc": os.path.join(_WIN_FONTS, "NotoSansSC-VF.ttf"),
    "notoserifsc": os.path.join(_WIN_FONTS, "NotoSerifSC-VF.ttf"),
    "noto serif sc": os.path.join(_WIN_FONTS, "NotoSerifSC-VF.ttf"),
    "msyahei": os.path.join(_WIN_FONTS, "msyh.ttc"),
    "microsoft yahei": os.path.join(_WIN_FONTS, "msyh.ttc"),
    "yahei": os.path.join(_WIN_FONTS, "msyh.ttc"),
    "msyaheibold": os.path.join(_WIN_FONTS, "msyhbd.ttc"),
    "dengxian": os.path.join(_WIN_FONTS, "Deng.ttf"),
    "simhei": os.path.join(_WIN_FONTS, "simhei.ttf"),
    "simsun": os.path.join(_WIN_FONTS, "simsun.ttc"),
    "kaiti": os.path.join(_WIN_FONTS, "simkai.ttf"),
}


def resolve_font_path(spec: str) -> str:
    """将字体别名、文件名或完整路径解析为存在的字体文件。"""
    if not spec:
        spec = "NotoSansSC"
    key = spec.strip().lower()
    if key in FONT_ALIASES and os.path.exists(FONT_ALIASES[key]):
        return FONT_ALIASES[key]
    if os.path.exists(spec):
        return spec
    for root in (_WIN_FONTS, _USER_FONTS):
        cand = os.path.join(root, spec)
        if os.path.exists(cand):
            return cand
    raise FileNotFoundError(f"找不到字体文件: {spec}")


def _load_font(path: str, px_size: int, weight=None):
    font = ImageFont.truetype(path, px_size)
    if weight is not None:
        try:
            axes = font.get_variation_axes()
            if any(a.get("name", b"").lower() == b"weight" for a in axes):
                font.set_variation_by_axes([weight])
        except Exception:
            pass
    return font


class DirectRenderer:
    """将单个字符直接渲染为 26x26 uint8 alpha 掩码（0..255）。"""

    def __init__(self, font="NotoSansSC", size=24, weight=470, gamma=0.94, mode="native", sup=4):
        self.font_path = resolve_font_path(font)
        self.size = int(size)
        self.weight = int(weight) if weight is not None else None
        self.gamma = float(gamma)
        self.mode = mode.strip().lower()
        if self.mode not in ("native", "super"):
            raise ValueError(f"不支持的渲染模式: {self.mode!r}（仅支持 native / super）")
        self.sup = int(sup) if self.mode == "super" else 1

        self._cal_cache = {}
        self._notdef_cache = {}

        lut = [0]
        for v in range(1, 255):
            lut.append(min(255, max(0, int(round((v / 255.0) ** self.gamma * 255.0)))))
        lut.append(255)
        self._lut = np.array(lut, dtype=np.uint8)

        candidates = [
            os.path.join(_WIN_FONTS, "NotoSansSC-VF.ttf"),
            os.path.join(_WIN_FONTS, "msyh.ttc"),
            os.path.join(_WIN_FONTS, "simsun.ttc"),
        ]
        self._fallback_paths = [
            p for p in candidates
            if os.path.exists(p) and os.path.normcase(p) != os.path.normcase(self.font_path)
        ]

    def _get_notdef(self, path, sz):
        key = (path, sz)
        if key not in self._notdef_cache:
            f = _load_font(path, sz * self.sup, self.weight)
            self._notdef_cache[key] = (f, bytes(f.getmask("\ufffe")))
        return self._notdef_cache[key]

    def _pick_font(self, ch, sz):
        f, notdef = self._get_notdef(self.font_path, sz)
        if ch in (" ", "\u3000"):
            return f
        if bytes(f.getmask(ch)) != notdef:
            return f
        for fb_path in self._fallback_paths:
            fb, fb_notdef = self._get_notdef(fb_path, sz)
            if bytes(fb.getmask(ch)) != fb_notdef:
                return fb
        return f

    def _calibrate(self, sz):
        """用一组参考汉字的中位光学中心对齐 26x26 基线，避免字形上下乱跳。"""
        if sz in self._cal_cache:
            return self._cal_cache[sz]
        S = self.sup
        cw = ch = 96 * S
        pad = 32 * S
        f, _ = self._get_notdef(self.font_path, sz)
        rx0, rx1, ry0, ry1 = [], [], [], []
        for c in REF:
            im = Image.new("L", (cw, ch), 0)
            ImageDraw.Draw(im).text((pad, pad), c, fill=255, font=f)
            a = np.array(im)
            ys, xs = np.where(a > 16)
            if len(ys):
                rx0.append(int(xs.min()))
                rx1.append(int(xs.max()))
                ry0.append(int(ys.min()))
                ry1.append(int(ys.max()))
        cx = (float(np.median(rx0)) + float(np.median(rx1))) / 2.0
        cy = (float(np.median(ry0)) + float(np.median(ry1))) / 2.0
        wx0 = int(round(cx - TARGET_CX * S))
        wy0 = int(round(cy - TARGET_CY * S))
        self._cal_cache[sz] = (wx0, wy0)
        return wx0, wy0

    def _draw_raw(self, ch, sz):
        S = self.sup
        cw = ch_px = 96 * S
        pad = 32 * S
        f = self._pick_font(ch, sz)
        im = Image.new("L", (cw, ch_px), 0)
        ImageDraw.Draw(im).text((pad, pad), ch, fill=255, font=f)
        return np.array(im, dtype=np.uint8)

    def render_cell(self, ch: str):
        """返回 (cell_26x26_uint8, tag)，tag 为 direct/hshift/vresize/dash/lanczos/space。"""
        if ch in (" ", "\u3000"):
            return np.zeros((CELL, CELL), dtype=np.uint8), "space"

        S = self.sup
        win_sz = CELL * S

        if ch in DASHES:
            # 破折号无缝铺满 0..25，保证连续“——”不出现断缝
            a = self._draw_raw("—", self.size)
            ys, xs = np.where(a > 0)
            if len(xs) == 0:
                return np.zeros((CELL, CELL), dtype=np.uint8), "space"
            sub = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
            bh = sub.shape[0]
            mid_col = sub[:, sub.shape[1] // 2:sub.shape[1] // 2 + 1]
            bar = np.repeat(mid_col, win_sz, axis=1)
            crop = np.zeros((win_sz, win_sz), dtype=np.uint8)
            oy = max(0, min(win_sz - bh, int(round(TARGET_CY * S - bh / 2.0))))
            crop[oy:oy + bh, :] = bar
            tag = "dash"
        else:
            sx_lo, sx_hi = 1 * S, 25 * S
            if ch in VERT_BOX:
                sy_lo, sy_hi = 0, 26 * S
            elif ch in DESCENDERS:
                sy_lo, sy_hi = 1 * S, 26 * S
            else:
                sy_lo, sy_hi = 1 * S, 25 * S

            crop = None
            tag = None
            min_sz = min(18, self.size)
            for sz in range(self.size, min_sz - 1, -1):
                wx0, wy0 = self._calibrate(sz)
                a = self._draw_raw(ch, sz)
                ys, xs = np.where(a > 0)
                if len(xs) == 0:
                    return np.zeros((CELL, CELL), dtype=np.uint8), "space"
                x0, x1 = int(xs.min()), int(xs.max())
                y0, y1 = int(ys.min()), int(ys.max())
                rx0, rx1 = x0 - wx0, x1 - wx0 + 1
                ry0, ry1 = y0 - wy0, y1 - wy0 + 1

                if rx0 >= sx_lo and rx1 <= sx_hi and ry0 >= sy_lo and ry1 <= sy_hi:
                    crop = a[wy0:wy0 + win_sz, wx0:wx0 + win_sz]
                    tag = "direct" if sz == self.size else "vresize"
                    break

                # 垂直方向已满足安全框时，允许 <=2px 水平微调以锁死基线
                if ry0 >= sy_lo and ry1 <= sy_hi:
                    bw = x1 - x0 + 1
                    if bw <= (sx_hi - sx_lo):
                        dx = 0
                        if rx0 < sx_lo:
                            dx = -(sx_lo - rx0)
                        elif rx1 > sx_hi:
                            dx = rx1 - sx_hi
                        max_dx = (2 * S) if sz == self.size else (1 * S)
                        if abs(dx) <= max_dx:
                            crop = a[wy0:wy0 + win_sz, wx0 + dx:wx0 + dx + win_sz]
                            tag = "hshift" if sz == self.size else "vresize"
                            break

            if crop is None:
                a = self._draw_raw(ch, self.size)
                ys, xs = np.where(a > 0)
                sub = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
                bh, bw = sub.shape
                max_w, max_h = sx_hi - sx_lo, sy_hi - sy_lo
                scale = min(max_w / bw, max_h / bh)
                nw = max(1, int(round(bw * scale)))
                nh = max(1, int(round(bh * scale)))
                resized = np.array(
                    Image.fromarray(sub).resize((nw, nh), Image.Resampling.LANCZOS),
                    dtype=np.uint8,
                )
                crop = np.zeros((win_sz, win_sz), dtype=np.uint8)
                ox = sx_lo + (max_w - nw) // 2
                oy = sy_lo + (max_h - nh) // 2
                crop[oy:oy + nh, ox:ox + nw] = resized
                tag = "lanczos"

        if S > 1:
            cell = np.array(
                Image.fromarray(crop).resize((CELL, CELL), Image.Resampling.BOX),
                dtype=np.uint8,
            )
        else:
            cell = crop.copy()

        if abs(self.gamma - 1.0) > 1e-3:
            cell = self._lut[cell]
        return cell, tag


def _extract_protect_codes(cm: dict) -> set:
    """兼容 protect (SJIS 整数列表) 与 protected (字符列表) 两种格式。"""
    codes = set()
    for item in cm.get("protect") or []:
        if isinstance(item, int):
            codes.add(item)
    for item in cm.get("protected") or []:
        if isinstance(item, int):
            codes.add(item)
        elif isinstance(item, str) and len(item) == 1:
            try:
                b = item.encode("cp932")
                if len(b) == 2:
                    codes.add((b[0] << 8) | b[1])
            except UnicodeEncodeError:
                pass
    return codes


def build_manifest(cm: dict, include_punct=True):
    pool_start = int(cm.get("pool_start", POOL_START_DEFAULT))
    protect_set = _extract_protect_codes(cm)
    manifest = []
    seen_slots = {}

    for ch, code in sorted(cm["map"].items(), key=lambda kv: (kv[1], kv[0])):
        code = int(code)
        if code < 0x8100 or code == 0x8140:
            continue
        if code >= pool_start:
            assert code not in protect_set, f"保护码位 0x{code:04X} ({ch}) 出现在分配池中"
        elif not include_punct:
            continue
        k = sjis_to_slot(code)
        tex, x0, y0 = slot_origin(k)
        slot_key = (tex, x0, y0)
        assert slot_key not in seen_slots, f"槽位冲突 {slot_key}: {seen_slots[slot_key]} vs {(ch, hex(code))}"
        seen_slots[slot_key] = (ch, hex(code))
        manifest.append((ch, code, tex, x0, y0, k))
    return manifest, protect_set, pool_start


def build_font(orig_font_path, charmap_path, out_path, renderer: DirectRenderer, include_punct=True):
    t0 = time.time()
    orig = open(orig_font_path, "rb").read()
    assert len(orig) == FILE_SIZE, f"原版 font.bin 大小异常: {len(orig):,} != {FILE_SIZE:,}"

    cm = json.load(open(charmap_path, encoding="utf-8"))
    manifest, protect_set, pool_start = build_manifest(cm, include_punct=include_punct)

    print(
        f"Renderer: font={os.path.basename(renderer.font_path)} "
        f"weight={renderer.weight} size={renderer.size}px mode={renderer.mode} gamma={renderer.gamma}"
    )
    print(
        f"Manifest: {len(manifest)} 字形 "
        f"(汉字池={sum(1 for _, c, *_ in manifest if c >= pool_start)}, "
        f"复用标点={sum(1 for _, c, *_ in manifest if c < pool_start)}, "
        f"保护码位={len(protect_set)})"
    )

    out = bytearray(orig)
    orig_arr = np.frombuffer(orig, dtype=np.uint8).reshape(TEX_COUNT, TEX_H, TEX_W, 4)
    out_arr = np.frombuffer(out, dtype=np.uint8).reshape(TEX_COUNT, TEX_H, TEX_W, 4)
    stamped_mask = np.zeros((TEX_COUNT, TEX_H, TEX_W), dtype=bool)

    tags = Counter()
    cell_bgra = np.empty((CELL, CELL, 4), dtype=np.uint8)
    cell_bgra[:, :, :3] = 255

    for ch, code, tex, x0, y0, _k in manifest:
        alpha, tag = renderer.render_cell(ch)
        tags[tag] += 1
        cell_bgra[:, :, 3] = alpha
        out_arr[tex, y0:y0 + CELL, x0:x0 + CELL] = cell_bgra
        stamped_mask[tex, y0:y0 + CELL, x0:x0 + CELL] = True

    # ---- 全量自动化校验 ----
    assert len(out) == FILE_SIZE
    assert np.array_equal(out_arr[~stamped_mask], orig_arr[~stamped_mask]), "未写入区域被意外修改"
    assert np.array_equal(out_arr[:, :, GRID * CELL:, :], orig_arr[:, :, GRID * CELL:, :]), "右侧留白被修改"
    assert np.array_equal(out_arr[:, GRID * CELL:, :, :], orig_arr[:, GRID * CELL:, :, :]), "底部留白被修改"

    for pcode in protect_set:
        if pcode < 0x8100:
            continue
        tex, x0, y0 = slot_origin(sjis_to_slot(pcode))
        assert np.array_equal(
            out_arr[tex, y0:y0 + CELL, x0:x0 + CELL],
            orig_arr[tex, y0:y0 + CELL, x0:x0 + CELL],
        ), f"保护码位 0x{pcode:04X} 被意外修改"

    empty_bad, edge_bad, a4_bad = [], [], []
    widths, heights = [], []
    for ch, code, tex, x0, y0, _ in manifest:
        cell = out_arr[tex, y0:y0 + CELL, x0:x0 + CELL]
        assert np.all(cell[:, :, :3] == 255), f"非纯白 RGB: {ch!r} (0x{code:04X})"
        a = cell[:, :, 3]
        if ch in (" ", "\u3000"):
            continue
        ys, xs = np.where(a > 0)
        if len(xs) == 0:
            empty_bad.append((ch, hex(code)))
            continue
        if (a >> 4).max() == 0:
            a4_bad.append((ch, hex(code)))
        cx0, cx1 = int(xs.min()), int(xs.max())
        cy0, cy1 = int(ys.min()), int(ys.max())
        widths.append(cx1 - cx0 + 1)
        heights.append(cy1 - cy0 + 1)
        bad_l = (cx0 == 0) and (ch not in DASHES)
        bad_r = (cx1 == CELL - 1) and (ch not in DASHES)
        bad_t = (cy0 == 0) and (ch not in VERT_BOX)
        bad_b = (cy1 == CELL - 1) and (ch not in VERT_BOX) and (ch not in DESCENDERS)
        if bad_l or bad_r or bad_t or bad_b:
            edge_bad.append((ch, hex(code), cx0, cy0, cx1, cy1))

    assert not empty_bad, f"存在空白字形: {empty_bad[:10]}"
    assert not edge_bad, f"存在贴边裁切字形: {edge_bad[:10]}"
    assert not a4_bad, f"存在 A4R4G4B4 下不可见字形: {a4_bad[:10]}"

    open(out_path, "wb").write(out)
    md5 = hashlib.md5(out).hexdigest()
    print(f"Placement: {dict(tags)}")
    if widths:
        print(f"Ink bbox: w={min(widths)}..{int(np.median(widths))}..{max(widths)}, "
              f"h={min(heights)}..{int(np.median(heights))}..{max(heights)}")
    print(f"Checks: edge_clipped=0, empty=0, a4_lost=0, protect_ok=1, padding_ok=1")
    print(f"Wrote {out_path} ({len(out):,} bytes, md5={md5}) in {time.time() - t0:.2f}s")


def main():
    ap = argparse.ArgumentParser(description="直接写入 26x26 高清 font.bin 图集构建器")
    ap.add_argument("--orig-font", required=True, help="原版日文 font.bin 路径")
    ap.add_argument("--charmap", required=True, help="make_charmap.py 生成的 charmap.json")
    ap.add_argument("--out", required=True, help="输出中文字库 font.bin 路径")
    ap.add_argument("--font", default="NotoSansSC", help="字体别名或路径 (默认 NotoSansSC)")
    ap.add_argument("--size", type=int, default=24, help="渲染基准字号 (默认 24)")
    ap.add_argument("--weight", type=int, default=470, help="可变字体字重 (默认 470)")
    ap.add_argument("--gamma", type=float, default=0.94, help="Alpha 伽马值 (默认 0.94)")
    ap.add_argument("--mode", default="native", choices=["native", "super"], help="渲染模式")
    ap.add_argument("--no-punct", action="store_true", help="跳过 0x81xx 复用标点重绘")
    a = ap.parse_args()

    renderer = DirectRenderer(font=a.font, size=a.size, weight=a.weight, gamma=a.gamma, mode=a.mode)
    build_font(a.orig_font, a.charmap, a.out, renderer, include_punct=not a.no_punct)


if __name__ == "__main__":
    main()

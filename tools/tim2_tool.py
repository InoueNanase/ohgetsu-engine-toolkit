# -*- coding: utf-8 -*-
"""桜月引擎 TIM2 v4 纹理工具 —— 从 VISUAL.PAC 提取 / 查看 / 转 PNG / 回写 .TM2

引擎支持直接通过 `游戏目录/data/VIS/VIS?????.TM2` 覆盖 VISUAL.PAC 中的贴图，
无需重打包 464 MB 的 VISUAL.PAC。本工具用于：
  1) info        查看单个 TIM2 纹理头信息
  2) extract-pac 按 EXE 索引表从 VISUAL.PAC 解出指定编号范围的原始 .TM2（自动 LZS 解压）
  3) to-png      把 32bpp RGBA (img_type=3) 或 8bpp 索引 (img_type=5) TIM2 转成 PNG
  4) from-png    把修改后的 RGBA PNG 回写进原 TIM2 模板（保持文件头与总字节数一致）

依赖: pillow, numpy (仅 to-png / from-png 需要)

用法:
    python tim2_tool.py info <VIS60001.TM2>
    python tim2_tool.py extract-pac <orig.exe> <VISUAL.PAC> <out_dir> [--ids 60001-60120]
    python tim2_tool.py to-png <in.tm2> <out.png>
    python tim2_tool.py from-png <orig.tm2> <edited.png> <out.tm2>
"""
import argparse
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import lzss

VISUAL_TABLE_OFF_DEFAULT = 0x3F2A0


def parse_tim2_header(data: bytes) -> dict:
    """解析 TIM2 v4 头部（单图），返回元数据字典。"""
    if len(data) < 64 or data[:4] != b"TIM2":
        raise ValueError("不是合法的 TIM2 文件（缺少 TIM2 魔数）")
    ver = data[4]
    align = data[5]
    pic_count = struct.unpack_from("<H", data, 6)[0]
    pic_off = 128 if align == 1 else 16
    total_sz, clut_sz, img_sz, hdr_sz, clut_colors = struct.unpack_from("<IIIHH", data, pic_off)
    pict_fmt, mipmaps, clut_type, img_type, w, h = struct.unpack_from("<BBBBHH", data, pic_off + 16)
    pix_off = pic_off + hdr_sz
    clut_off = pix_off + img_sz
    return {
        "ver": ver,
        "align": align,
        "pic_count": pic_count,
        "pic_off": pic_off,
        "total_sz": total_sz,
        "clut_sz": clut_sz,
        "img_sz": img_sz,
        "hdr_sz": hdr_sz,
        "clut_colors": clut_colors,
        "pict_fmt": pict_fmt,
        "mipmaps": mipmaps,
        "clut_type": clut_type,
        "img_type": img_type,
        "w": w,
        "h": h,
        "pix_off": pix_off,
        "clut_off": clut_off,
    }


def decode_tim2_rgba(data: bytes):
    """将 TIM2 解码为 (meta, rgba_uint8_HxWx4)。支持 img_type=3 (RGBA32) 与 img_type=5 (8bpp CLUT)。"""
    import numpy as np

    meta = parse_tim2_header(data)
    w, h = meta["w"], meta["h"]
    t = meta["img_type"]
    pix_off = meta["pix_off"]

    if t == 3:  # 32bpp RGBA
        arr = np.frombuffer(data, dtype=np.uint8, count=w * h * 4, offset=pix_off).reshape(h, w, 4).copy()
        return meta, arr

    if t == 5:  # 8bpp indexed + RGBA32 CLUT
        idx = np.frombuffer(data, dtype=np.uint8, count=w * h, offset=pix_off).reshape(h, w)
        clut_off = meta["clut_off"]
        clut_raw = np.frombuffer(data, dtype=np.uint8, count=256 * 4, offset=clut_off).reshape(256, 4).copy()
        # PS2 TIM2 CSM1 CLUT swizzle: swap blocks [8..15] and [16..23] in every 32-entry group
        if (meta["clut_type"] & 0x80) == 0:
            clut = clut_raw.copy()
            for base in range(0, 256, 32):
                clut[base + 8:base + 16] = clut_raw[base + 16:base + 24]
                clut[base + 16:base + 24] = clut_raw[base + 8:base + 16]
        else:
            clut = clut_raw
        arr = clut[idx]
        return meta, arr

    raise ValueError(f"暂不支持的 TIM2 img_type={t}（仅支持 3=RGBA32, 5=8bpp 索引）")


def pack_tim2_rgba32(orig_bytes: bytes, new_rgba) -> bytes:
    """把修改后的 RGBA32 数组写回原 TIM2 模板，保持文件头和字节长度严格一致。"""
    import numpy as np

    meta = parse_tim2_header(orig_bytes)
    if meta["img_type"] != 3:
        raise ValueError(f"from-png 目前仅支持 32bpp RGBA TIM2 (img_type=3)，当前为 {meta['img_type']}")
    h, w = meta["h"], meta["w"]
    arr = np.asarray(new_rgba, dtype=np.uint8)
    if arr.shape != (h, w, 4):
        raise ValueError(f"PNG 尺寸 {arr.shape[1]}x{arr.shape[0]} 与原 TIM2 {w}x{h} 不一致")
    pix_off = meta["pix_off"]
    nbytes = w * h * 4
    out = bytearray(orig_bytes)
    out[pix_off:pix_off + nbytes] = arr.tobytes()
    assert len(out) == len(orig_bytes)
    return bytes(out)


def read_pac_table(exe_bytes: bytes, table_off: int, pac_size: int):
    """从 EXE 中读取 ExeEntry {u16 is_compressed, u16 rid, u32 off, u32 len} 索引表。"""
    entries = []
    p = table_off
    while p + 12 <= len(exe_bytes):
        ic, rid, off, ln = struct.unpack_from("<HHII", exe_bytes, p)
        if rid == 0 and off == ln and off > 0:
            break
        if off + ln > pac_size:
            raise ValueError(f"PAC 表越界: rid={rid} off={off} len={ln} > size={pac_size}")
        entries.append((rid, ic, off, ln))
        p += 12
    return entries


def _parse_id_filter(spec: str):
    if not spec:
        return None
    wanted = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            lo, hi = part.split("-", 1)
            wanted.update(range(int(lo), int(hi) + 1))
        else:
            wanted.add(int(part))
    return wanted


def cmd_info(path: str):
    data = open(path, "rb").read()
    m = parse_tim2_header(data)
    type_names = {1: "16bpp", 2: "24bpp", 3: "32bpp RGBA", 4: "4bpp indexed", 5: "8bpp indexed"}
    print(f"{path}: {len(data):,} 字节")
    print(f"  TIM2 v{m['ver']}  align={m['align']} (pic_off={m['pic_off']})  pics={m['pic_count']}")
    print(f"  尺寸: {m['w']}x{m['h']}  类型: {m['img_type']} ({type_names.get(m['img_type'], 'unknown')})")
    print(f"  hdr={m['hdr_sz']}  img={m['img_sz']:,} (@0x{m['pix_off']:X})  clut={m['clut_sz']:,} ({m['clut_colors']} 色)")


def cmd_to_png(src: str, dst: str):
    from PIL import Image

    data = open(src, "rb").read()
    meta, arr = decode_tim2_rgba(data)
    Image.fromarray(arr, mode="RGBA").save(dst)
    print(f"{src} ({meta['w']}x{meta['h']}, img_type={meta['img_type']}) -> {dst}")


def cmd_from_png(orig_tm2: str, png_path: str, out_tm2: str):
    import numpy as np
    from PIL import Image

    orig = open(orig_tm2, "rb").read()
    im = Image.open(png_path).convert("RGBA")
    out = pack_tim2_rgba32(orig, np.array(im, dtype=np.uint8))
    open(out_tm2, "wb").write(out)
    print(f"{png_path} + {orig_tm2} -> {out_tm2} ({len(out):,} 字节)")


def cmd_extract_pac(exe_path: str, pac_path: str, out_dir: str, table_off: int, ids_spec: str, to_png: bool):
    exe_bytes = open(exe_path, "rb").read()
    pac_size = os.path.getsize(pac_path)
    entries = read_pac_table(exe_bytes, table_off, pac_size)
    wanted = _parse_id_filter(ids_spec)
    os.makedirs(out_dir, exist_ok=True)

    count = 0
    with open(pac_path, "rb") as f:
        for rid, ic, off, ln in entries:
            if wanted is not None and rid not in wanted:
                continue
            f.seek(off)
            raw = f.read(ln)
            if ic and raw[:4] == b"LZS\x00":
                out_sz = struct.unpack_from("<I", raw, 4)[0]
                dec = lzss.decompress(raw[8:], out_sz)
            else:
                dec = raw
            tm2_path = os.path.join(out_dir, f"VIS{rid:05d}.TM2")
            open(tm2_path, "wb").write(dec)
            if to_png and dec[:4] == b"TIM2":
                try:
                    from PIL import Image
                    _, arr = decode_tim2_rgba(dec)
                    Image.fromarray(arr, mode="RGBA").save(os.path.join(out_dir, f"VIS{rid:05d}.png"))
                except Exception as ex:
                    print(f"  跳过 PNG 导出 VIS{rid:05d}: {ex}")
            count += 1
    print(f"从 {os.path.basename(pac_path)} 解出 {count} 个资源 -> {out_dir}")


def main():
    ap = argparse.ArgumentParser(description="桜月引擎 TIM2 纹理提取与回写工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("info", help="查看 TIM2 头部信息")
    s.add_argument("tm2")

    s = sub.add_parser("to-png", help="将 TIM2 转为 PNG")
    s.add_argument("src")
    s.add_argument("dst")

    s = sub.add_parser("from-png", help="将编辑后的 PNG 回写到 TIM2 模板")
    s.add_argument("orig_tm2")
    s.add_argument("png")
    s.add_argument("out_tm2")

    s = sub.add_parser("extract-pac", help="按 EXE 索引表从 VISUAL.PAC 解包 TIM2")
    s.add_argument("exe")
    s.add_argument("pac")
    s.add_argument("out_dir")
    s.add_argument("--table-off", default=hex(VISUAL_TABLE_OFF_DEFAULT), help="VISUAL 索引表在 EXE 中的偏移")
    s.add_argument("--ids", default=None, help="只解出指定 ID，如 '60001-60120,61546'")
    s.add_argument("--png", action="store_true", help="同时导出 PNG 方便编辑")

    a = ap.parse_args()
    if a.cmd == "info":
        cmd_info(a.tm2)
    elif a.cmd == "to-png":
        cmd_to_png(a.src, a.dst)
    elif a.cmd == "from-png":
        cmd_from_png(a.orig_tm2, a.png, a.out_tm2)
    elif a.cmd == "extract-pac":
        cmd_extract_pac(a.exe, a.pac, a.out_dir, int(a.table_off, 0), a.ids, a.png)


if __name__ == "__main__":
    main()

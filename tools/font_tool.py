# -*- coding: utf-8 -*-
"""font.bin 字体图集工具 —— 查看 / 导出字形 / 写入字形 / 生成预览

引擎真实图集布局（反汇编 SilveryWhite.exe 0x407140 / 0x4078C0 / 0x410A60 / 0x410B67 验证）:
    - 固定大小: 25,165,824 字节 (0x1800000) = 6 张 1024x1024 的 32bpp BGRA 纹理
    - 前景 RGB 必须恒为 (255, 255, 255)，灰度 alpha 在第 4 字节（供 D3D9 TEXTURE * DIFFUSE 着色）
    - 单元格: 26 x 26 像素，每行 39 格，每张纹理 39 x 39 = 1,521 格（x/y >= 1014 为留白）
    - 总槽位: JIS X 0208 全部 94 x 94 = 8,836 槽
    - 槽位换算:
        sjis -> jis -> k = (jhi - 0x21) * 94 + (jlo - 0x21)
        tex = k // 1521, rem = k % 1521
        x0 = (rem % 39) * 26, y0 = (rem // 39) * 26

用法:
    python font_tool.py info  <font.bin>
    python font_tool.py dump  <font.bin> <slot_or_0xSJIS> <out.png>
    python font_tool.py sheet <font.bin> <start_slot> <count> <out.png> [cols]
    python font_tool.py stamp <font.bin> <glyphs/index.json> <out.bin> [charmap.json]
"""
import json
import os
import struct
import sys
import zlib

TEX_W = 1024
TEX_H = 1024
TEX_COUNT = 6
CELL = 26
GRID = 39                           # 39 * 26 = 1014 <= 1024
SLOTS_PER_TEX = GRID * GRID         # 1,521 (0x5F1)
TOTAL_SLOTS = 94 * 94               # 8,836 (0x2284)
TEX_BYTES = TEX_W * TEX_H * 4       # 4,194,304 (0x400000)
FILE_SIZE = TEX_BYTES * TEX_COUNT   # 25,165,824 (0x1800000)


def sjis_to_jis(sjis: int) -> int:
    """精确复刻 SilveryWhite.exe 0x410A60 的 Shift-JIS -> JIS X 0208 转换。"""
    hi = (sjis >> 8) & 0xFF
    lo = sjis & 0xFF
    if 0x81 <= hi <= 0x9F:
        hi -= 0x81
    elif 0xE0 <= hi <= 0xEF:
        hi -= 0xC1
    else:
        raise ValueError(f"非法 SJIS 首字节: 0x{sjis:04X}")
    hi <<= 1
    if 0x40 <= lo <= 0x7E:
        lo -= 0x40
    elif 0x80 <= lo <= 0x9E:
        lo -= 0x41
    elif 0x9F <= lo <= 0xFC:
        lo -= 0x9F
        hi += 1
    else:
        raise ValueError(f"非法 SJIS 次字节: 0x{sjis:04X}")
    return ((hi + 1) << 8) + lo + 0x2021


def sjis_to_slot(sjis: int) -> int:
    """精确复刻 SilveryWhite.exe 0x410B67..0x410BD3 的槽位索引 k (0..8835)。"""
    jis = sjis_to_jis(sjis)
    jhi = (jis >> 8) & 0xFF
    jlo = jis & 0xFF
    if not (0x21 <= jhi <= 0x7E and 0x21 <= jlo <= 0x7E):
        raise ValueError(f"JIS 超界: 0x{jis:04X} (来自 SJIS 0x{sjis:04X})")
    return (jhi - 0x21) * 94 + (jlo - 0x21)


def slot_origin(k: int):
    """槽位 k (0..8835) -> (tex, x0, y0) 纹理内左上角像素坐标。"""
    if not (0 <= k < TOTAL_SLOTS):
        raise ValueError(f"槽位越界: {k} (范围 0..{TOTAL_SLOTS - 1})")
    tex = k // SLOTS_PER_TEX
    rem = k % SLOTS_PER_TEX
    x0 = (rem % GRID) * CELL
    y0 = (rem // GRID) * CELL
    return tex, x0, y0


def parse_slot_arg(s: str) -> int:
    """支持直接传槽位号 (如 1410) 或十六进制 SJIS 码位 (如 0x889F)。"""
    s = s.strip()
    if s.lower().startswith("0x"):
        val = int(s, 16)
        return sjis_to_slot(val) if val >= 0x8100 else val
    val = int(s)
    return sjis_to_slot(val) if val >= 0x8100 else val


def read_cell(d: bytes, k: int):
    """读出一个 26x26 槽位的 alpha 灰度 (rows[26][26])。"""
    tex, x0, y0 = slot_origin(k)
    tex_base = tex * TEX_BYTES
    rows = []
    for y in range(CELL):
        base = tex_base + ((y0 + y) * TEX_W + x0) * 4
        rows.append([d[base + x * 4 + 3] for x in range(CELL)])
    return rows


def write_cell(d: bytearray, k: int, mask):
    """把灰度掩码居中写入 26x26 槽位，强制 RGB=(255,255,255)。"""
    tex, x0, y0 = slot_origin(k)
    tex_base = tex * TEX_BYTES
    for y in range(CELL):
        base = tex_base + ((y0 + y) * TEX_W + x0) * 4
        for x in range(CELL):
            p = base + x * 4
            d[p] = d[p + 1] = d[p + 2] = 255
            d[p + 3] = 0
    h, w = len(mask), len(mask[0])
    if w > CELL or h > CELL:
        raise ValueError(f"字形 {w}x{h} 超出 26x26 单元格（请改用 tools/direct_font.py 生成精确 26x26 字形）")
    dx = (CELL - w) // 2
    dy = (CELL - h) // 2
    for y in range(h):
        base = tex_base + ((y0 + dy + y) * TEX_W + x0 + dx) * 4
        row = mask[y]
        for x in range(w):
            p = base + x * 4
            d[p] = d[p + 1] = d[p + 2] = 255
            d[p + 3] = row[x]


# ---------- PGM / PNG ----------

def read_pgm(path):
    data = open(path, "rb").read()
    if not data.startswith(b"P5"):
        raise ValueError("仅支持 P5 二进制 PGM")
    fields, i = [], 2
    while len(fields) < 3:
        while i < len(data) and data[i] in b" \t\r\n":
            i += 1
        if data[i:i + 1] == b"#":
            while i < len(data) and data[i] not in b"\r\n":
                i += 1
            continue
        j = i
        while j < len(data) and data[j] not in b" \t\r\n":
            j += 1
        fields.append(int(data[i:j]))
        i = j
    w, h, _ = fields
    i += 1
    px = data[i:i + w * h]
    return w, h, [list(px[y * w:(y + 1) * w]) for y in range(h)]


def write_pgm(path, rows):
    h, w = len(rows), len(rows[0])
    with open(path, "wb") as f:
        f.write(b"P5\n%d %d\n255\n" % (w, h))
        f.write(bytes(v for row in rows for v in row))


def write_png(path, rows, scale=1):
    h, w = len(rows), len(rows[0])
    if scale > 1:
        rows = [[v for v in row for _ in range(scale)] for row in rows for _ in range(scale)]
        h, w = h * scale, w * scale
    raw = b"".join(b"\x00" + bytes(row) for row in rows)

    def chunk(tag, data):
        c = struct.pack(">I", len(data)) + tag + data
        return c + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    open(path, "wb").write(png)


# ---------- 命令 ----------

def cmd_info(path):
    size = os.path.getsize(path)
    print(f"{path}: {size:,} 字节")
    print(f"  图集 {TEX_COUNT} x ({TEX_W}x{TEX_H}) BGRA  单元格 {CELL}x{CELL} ({GRID}x{GRID}/纹理)  总槽位 {TOTAL_SLOTS}")
    if size != FILE_SIZE:
        print(f"  !! 大小与预期 {FILE_SIZE:,} 不符（可能是别的版本或未生成完）")
        return
    d = open(path, "rb").read()
    filled = 0
    step = 29
    checked = 0
    for k in range(0, TOTAL_SLOTS, step):
        checked += 1
        rows = read_cell(d, k)
        if any(any(r) for r in rows):
            filled += 1
    print(f"  抽样填充率 ≈ {filled / max(checked, 1) * 100:.1f}% ({filled}/{checked})")


def cmd_dump(path, slot_arg, out):
    d = open(path, "rb").read()
    k = parse_slot_arg(slot_arg)
    tex, x0, y0 = slot_origin(k)
    rows = read_cell(d, k)
    if out.lower().endswith(".pgm"):
        write_pgm(out, rows)
    else:
        write_png(out, rows, scale=4)
    print(f"槽位 {k} (tex={tex}, x={x0}, y={y0}) -> {out}")


def cmd_sheet(path, start, count, out, cols=16, scale=2):
    d = open(path, "rb").read()
    start, count, cols = parse_slot_arg(str(start)), int(count), int(cols)
    rows_n = (count + cols - 1) // cols
    pad = 1
    cell_step = CELL + pad
    sheet_w = cols * cell_step + pad
    sheet_h = rows_n * cell_step + pad
    sheet = [[32] * sheet_w for _ in range(sheet_h)]
    for i in range(count):
        k = start + i
        if k >= TOTAL_SLOTS:
            break
        rx, ry = i % cols, i // cols
        ox, oy = pad + rx * cell_step, pad + ry * cell_step
        cell = read_cell(d, k)
        for y in range(CELL):
            sheet[oy + y][ox:ox + CELL] = cell[y]
    write_png(out, sheet, scale=scale)
    print(f"槽位 {start}..{min(start + count - 1, TOTAL_SLOTS - 1)} -> {out} ({cols} 列, 26x26 网格)")


def cmd_stamp(font_in, index_json, font_out, charmap_json=None):
    d = bytearray(open(font_in, "rb").read())
    if len(d) != FILE_SIZE:
        raise SystemExit(f"!! font.bin 大小 {len(d):,} != 预期 {FILE_SIZE:,}")
    idx = json.load(open(index_json, encoding="utf-8"))
    cmap = {}
    if charmap_json and os.path.exists(charmap_json):
        cm = json.load(open(charmap_json, encoding="utf-8"))
        cmap = cm.get("map", cm)
    base_dir = os.path.dirname(os.path.abspath(index_json))
    n = 0
    for rec in idx:
        code = int(cmap.get(rec.get("char", ""), rec["code"]))
        if code < 0x8100 or code == 0x8140:
            continue
        k = sjis_to_slot(code)
        w, h, rows = read_pgm(os.path.join(base_dir, rec["file"]))
        write_cell(d, k, rows)
        n += 1
    open(font_out, "wb").write(d)
    print(f"写入 {n} 个 26x26 字形 -> {font_out}")


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return
    cmd = sys.argv[1]
    if cmd == "info":
        cmd_info(sys.argv[2])
    elif cmd == "dump":
        cmd_dump(sys.argv[2], sys.argv[3], sys.argv[4])
    elif cmd == "sheet":
        cols = int(sys.argv[6]) if len(sys.argv) > 6 else 16
        cmd_sheet(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5], cols=cols)
    elif cmd == "stamp":
        cmd_stamp(*sys.argv[2:6])
    else:
        print(__doc__)


if __name__ == "__main__":
    main()

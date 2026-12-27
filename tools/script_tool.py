# -*- coding: utf-8 -*-
"""桜月引擎脚本工具 —— 解析 / 导出 / 定长回写

解压后的脚本是「指令流 + 内联文本」：

    指令 (4 字节): [u8 opcode][u24 param]
    文本条目    : AA 00 <index:u16 le> + Shift-JIS 文本 + [00 00] + AB 00 00 00

文本没有长度字段，只能读到第一个非法 Shift-JIS 字节为止。

重要注意事项（实机验证）：
    定长回写时，译文比原文短产生的剩余字节 **绝对不能用 0x00 填充**，也不要吃掉
    条目末尾的 00 00！引擎会把文本区之后的 0x00 当指令流解析，导致对话停滞卡死。
    正确做法是用 Shift-JIS 全角空格 (81 40) 填满余量，若剩 1 字节再补半角空格 (20)。

用法:
    python script_tool.py parse  <script_dec.bin> [out.json]
    python script_tool.py apply  <script_dec.bin> <trans.jsonl> <out.bin> [--charmap charmap.json]
    python script_tool.py verify <src.bin> <dst.bin>

trans.jsonl 每行:
    {"off": 1238, "text": "中文译文"}   （也兼容 "zh" 字段）
"""
import argparse
import json
import sys

AA, AB = 0xAA, 0xAB

OPCODES = {
    0xA0: "scene/visual/effect",
    0xA1: "audio/control",
    0xA2: "var/branch",
    0xA3: "script_jump",
    0xA4: "choice/menu",
    0xA7: "resource_id",
    0xA8: "speaker_name",
    0xA9: "speaker_end",
    0xAA: "text_begin",
    0xAB: "text_end",
    0xAC: "offset_jump",
    0xAD: "flag/branch",
}


def is_sjis_lead(c: int) -> bool:
    return 0x81 <= c <= 0x9F or 0xE0 <= c <= 0xEF


def is_sjis_pair(c1: int, c2: int) -> bool:
    return is_sjis_lead(c1) and (0x40 <= c2 <= 0x7E or 0x80 <= c2 <= 0xFC)


def read_text(buf: bytearray, p: int):
    """从 p 读 SJIS 文本，返回 (text_bytes, end_offset)。"""
    start, n = p, len(buf)
    while p < n:
        c = buf[p]
        if c == 0:
            break
        if p + 1 < n and is_sjis_pair(c, buf[p + 1]):
            p += 2
            continue
        if 0x20 <= c < 0x7F:
            p += 1
            continue
        break
    return bytes(buf[start:p]), p


def parse(buf: bytearray):
    """扫描全部 0xAA 文本条目。"""
    entries, n, i = [], len(buf), 0
    while i < n - 4:
        if buf[i] == AA and buf[i + 1] == 0x00:
            index = buf[i + 2] | (buf[i + 3] << 8)
            text, end = read_text(buf, i + 4)
            if text:
                tail = 0
                if end + 1 < n and buf[end] == 0 and buf[end + 1] == 0:
                    tail = 2
                entries.append({
                    "index": index,
                    "hdr_off": i,
                    "text_off": i + 4,
                    "text_len": len(text),
                    "tail": tail,
                    "sjis": text.decode("cp932", "replace"),
                    "raw_hex": text.hex(),
                })
                i = end
                continue
        i += 1
    return entries


def encode_text(text: str, charmap: dict = None) -> bytes:
    """按 charmap.json 编码为自定义 Shift-JIS 码位流；未提供 charmap 时退回 GBK。"""
    if charmap is None:
        return text.encode("gbk")
    out = bytearray()
    for ch in text:
        if ch not in charmap:
            raise KeyError(ch)
        code = int(charmap[ch])
        if code < 0x100:
            out.append(code)
        else:
            out.append((code >> 8) & 0xFF)
            out.append(code & 0xFF)
    return bytes(out)


def pad_sjis_spaces(length: int) -> bytes:
    """生成指定字节长度的 Shift-JIS 空格填充（全角 81 40 + 奇数尾字节 20）。"""
    return b"\x81\x40" * (length // 2) + (b"\x20" if (length % 2) else b"")


def apply_translations(buf: bytearray, trans: dict, charmap: dict = None) -> tuple:
    """定长回写。trans: {text_off: 译文}

    返回 (命中数, 跳过列表)。译文长度超过原文字节数时跳过（不截断、不吃尾部 00 00）。
    余量使用 Shift-JIS 全角空格 (81 40) 填满，避免 0x00 填充引发引擎对话卡死。
    """
    entries = parse(buf)
    by_off = {e["text_off"]: e for e in entries}
    done, skipped = 0, []
    for off, text in trans.items():
        e = by_off.get(off)
        if e is None:
            skipped.append((off, "偏移未命中"))
            continue
        try:
            enc = encode_text(text, charmap)
        except KeyError as ex:
            skipped.append((off, f"charmap 缺字符: {ex}"))
            continue
        except UnicodeEncodeError as ex:
            skipped.append((off, f"编码失败: {ex}"))
            continue
        cap = e["text_len"]
        if len(enc) > cap:
            skipped.append((off, f"超长 {len(enc)} > {cap}"))
            continue
        start = e["text_off"]
        buf[start:start + cap] = enc + pad_sjis_spaces(cap - len(enc))
        done += 1
    return done, skipped


def _load_trans(path: str) -> dict:
    out = {}
    for line in open(path, encoding="utf-8-sig"):
        line = line.strip()
        if not line:
            continue
        r = json.loads(line)
        txt = r["text"] if "text" in r else r["zh"]
        out[int(r["off"])] = txt
    return out


def main():
    ap = argparse.ArgumentParser(description="桜月引擎脚本解析与定长回写工具")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_parse = sub.add_parser("parse", help="解析脚本中的全部文本条目")
    p_parse.add_argument("src")
    p_parse.add_argument("out", nargs="?", default=None)

    p_apply = sub.add_parser("apply", help="定长回写译文（用 SJIS 空格填充余量）")
    p_apply.add_argument("src")
    p_apply.add_argument("trans")
    p_apply.add_argument("dst")
    p_apply.add_argument("--charmap", default=None, help="make_charmap.py 生成的 charmap.json")

    p_verify = sub.add_parser("verify", help="校验回写前后脚本条目结构一致性")
    p_verify.add_argument("src")
    p_verify.add_argument("dst")

    a = ap.parse_args()

    if a.cmd == "parse":
        buf = bytearray(open(a.src, "rb").read())
        ents = parse(buf)
        chars = sum(len(e["sjis"]) for e in ents)
        print(f"{a.src}: {len(buf):,} 字节  条目 {len(ents):,}  字符 {chars:,}")
        if a.out:
            json.dump(ents, open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            print(f"-> {a.out}")

    elif a.cmd == "apply":
        buf = bytearray(open(a.src, "rb").read())
        trans = _load_trans(a.trans)
        cmap = None
        if a.charmap:
            cm = json.load(open(a.charmap, encoding="utf-8"))
            cmap = cm.get("map", cm)
        done, skipped = apply_translations(buf, trans, charmap=cmap)
        open(a.dst, "wb").write(buf)
        print(f"回写 {done}/{len(trans)} 条 -> {a.dst}（长度不变: {len(buf):,}）")
        for off, why in skipped[:20]:
            print(f"  跳过 off={off}: {why}")
        if len(skipped) > 20:
            print(f"  ... 共 {len(skipped)} 条跳过")

    elif a.cmd == "verify":
        a_buf = bytearray(open(a.src, "rb").read())
        b_buf = bytearray(open(a.dst, "rb").read())
        if len(a_buf) != len(b_buf):
            print(f"!! 长度不一致: {len(a_buf):,} vs {len(b_buf):,}")
            return
        ea, eb = parse(a_buf), parse(b_buf)
        print(f"条目数 {len(ea)} vs {len(eb)}")
        bad = [(x["text_off"], y["text_off"]) for x, y in zip(ea, eb)
               if x["text_off"] != y["text_off"] or x["text_len"] != y["text_len"]]
        print("结构一致" if not bad else f"!! {len(bad)} 条结构变化: {bad[:5]}")


if __name__ == "__main__":
    main()

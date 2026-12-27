# 02 · 脚本格式

## 1. 解压后的结构

脚本条目解压后是「指令流 + 内联文本」的混合结构，没有任何全局头部。

```
指令 4 字节:  [u8 opcode][u24 param]        小端
常见 opcode:
  0xA0  场景 / 画面 / 演出控制（如 0xA0 0x05/0x08 后常跟 0xA7 资源 ID）
  0xA1  音频 / 系统控制
  0xA2  变量 / 分支条件
  0xA3  脚本跳转（目标 script ID）
  0xA4  选项 / 菜单
  0xA7  视觉资源 ID（16 位小端）
  0xA8  说话人名起始（后接 Shift-JIS 人名 + 0xA9 结束）
  0xAA  正文对话起始
  0xAB  正文对话结束
  0xAC  脚本内 24 位字节偏移跳转
  0xAD  标志位 / 回想条件
```

正文文本不是独立资源，而是**内联在 `0xAA` 指令后面**：

```
AA 00 <index:u16 le>  +  Shift-JIS 文本  +  [00 00]  +  AB 00 00 00
 ^^^^^^^^^^^^^^^^ 4 字节头
```

关键：**文本没有长度字段**。解析器只能「一直读到第一个非法 Shift-JIS 字节」。
判定规则：

```
0x00                        -> 结束
0x81..0x9F / 0xE0..0xEF + 后续字节在合法范围  -> 双字节字符，跳过 2
0x20..0x7E                  -> 单字节 ASCII，跳过 1
其他                        -> 结束
```

`index` 是该文本的编号（同一脚本内唯一），调试时可以靠它对上原文。

## 2. 解析

```bash
python tools/script_tool.py parse dec.bin entries.json
```

输出每条文本的：

```json
{ "index": 12, "hdr_off": 1234, "text_off": 1238,
  "text_len": 46, "tail": 2,
  "sjis": "……原文……", "raw_hex": "..." }
```

- `hdr_off`：`AA 00` 指令起始位置
- `text_off`：文本起始位置
- `text_len`：原文**字节数**（不是字符数）
- `tail`：文本后紧跟的 `00 00` 数量（0 或 2）

## 3. 回写策略：定长替换与致命 `0x00` 填充坑

中文译文通常比日文（Shift-JIS）短，所以采用**定长覆盖**，使后续所有 `0xAC` 跳转偏移与 `index` 无需重算：

```
新文本字节数 <= 原文本字节数 (text_len)
剩余空隙必须用 Shift-JIS 全角空格 (81 40) 填满；若剩 1 字节再补半角空格 (20)
```

### ⚠️ 致命坑：绝对不能用 `0x00` 填充，也不能吃掉尾部 `00 00`

初版曾用 `0x00` 补齐剩余字节并吃掉条目后的 `00 00`，实机运行会出现**第一句正常显示、随后彻底卡死**（CPU 0%、窗口响应消息但点击无法推进对话）。

原因：引擎读到第一个 `0x00` 后即结束文本解析，并把后面的字节当作**指令流**执行；连续的 `0x00` 填充破坏了原本的 `[文本 N 字节][00 00][AB 00 00 00]` 边界对齐。

正确填充逻辑（已在 `tools/script_tool.py` 修复）：

```python
pad = cap - len(enc)
fill = b"\x81\x40" * (pad // 2) + (b"\x20" if pad % 2 else b"")
buf[off:off + cap] = enc + fill
```

命令行用法：

```bash
# 推荐：配合 make_charmap.py 生成的 charmap.json，把中文编码为自定义 JIS 码位
python tools/script_tool.py apply dec.bin trans.jsonl out.bin --charmap charmap.json

# 校验回写后条目结构与字节长度严格不变
python tools/script_tool.py verify dec.bin out.bin
```

`apply` 会做三件事：

1. 按 `text_off` 定位原文；
2. 校验编码长度 ≤ `text_len`（超长直接跳过并报错，绝不静默截断，也不吃掉尾部 `00 00`）；
3. 写入并用 `81 40` / `20` 空格补齐。

## 4. 编码选择

| 环节 | 编码 | 理由 |
|---|---|---|
| 原文读取 | CP932（Shift-JIS） | 引擎原生编码 |
| 正文回写 | 自定义 Shift-JIS 码位（`charmap.json`） | 与 `font.bin` 的 JIS X 0208 槽位一一对应，绕开系统区域限制 |
| EXE 标题/弹窗 | GBK（CP936） | Windows 原生窗口标题栏与 `MessageBoxA` 直接走系统编码 |

由于自绘字库映射池全部落在合法的 Shift-JIS 双字节区间（`0x889F..0xEAA4`），
因此既满足脚本解析器的 Shift-JIS 字节合法性检查，又与原日文单字等宽（2 字节），
且在任意系统区域下都不依赖 Locale Emulator 即可正常显示剧情中文。

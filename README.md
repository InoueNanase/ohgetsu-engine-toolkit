# Ohgetsu Engine Toolkit

![Ohgetsu Engine Toolkit：桜月引擎逆向笔记与汉化工具集](docs/readme-hero.svg)

> 桜月（Ohgetsu）引擎逆向笔记与汉化工具集 —— 以《Silvery White ～君と出逢った理由～》(2006) 为样本整理。

一套可复用的工具和文档，用于处理这个 2006 年老引擎的完整汉化与逆向移植需求：
脚本解包/定长回写、**26×26 高清直写式自绘字库**、**TIM2 纹理与 `data\VIS\` 外挂 UI 汉化**、
EXE 补丁（标题、7 处原生确认弹窗、高 DPI/高刷屏全屏崩溃修复）、运行时追踪，以及引擎静态表索引。

**本仓库不含任何游戏本体、剧本原文、译文、字库或图片资源**，只包含工具代码与格式文档。
使用前请自备正版游戏。

---

## 这个引擎的特点

| 项目 | 结论 |
|---|---|
| 引擎 | 桜月 / Ohgetsu，2006 年，x86 PE |
| 图形 | Direct3D 9，固定 800×600，1:1 点采样 |
| 输入 | DirectInput 8（独占，键盘注入无效） |
| 音频 | DSOUND + Ogg Vorbis（vorbis.dll / ogg.dll） |
| 归档 | `*.PAC`，12 字节 `ExeEntry` 索引写在 **EXE 内部**，条目为 LZSS 压缩 |
| 图像 / UI | TIM2 v4 纹理（RGBA32 / 8bpp 索引），支持 **`data\VIS\VIS?????.TM2` 散文件热覆盖**，免重打包 `VISUAL.PAC` |
| 脚本 | 指令流 + 内联 Shift-JIS 文本（`0xAA` 对话、`0xA8` 说话人），无长度字段；**短译文必须用 `81 40` 空格填充，严禁补 `0x00`** |
| 字体 | 预生成纹理 `font.bin`（6 张 1024×1024 BGRA，**`26×26` 像素格**，`39×39`/纹理，共 **8,836** JIS 槽位，RGB 恒白 255） |
| 汉化核心 | 直接以 FreeType 栅格化 26×26 字形写入 `font.bin` 槽位（零 DLL hook、彻底避开原引擎 `movsx * 4` 符号扩展空心坑） |

---

## 目录

```
docs/
  01-container-and-lzss.md      PAC 容器、5 张 EXE 索引表 + LZSS 压缩格式
  02-script-format.md           脚本指令流、文本条目、定长回写与 0x00 卡死避坑
  03-font-atlas-and-glyph.md    font.bin 真实 26x26 图集模型 + 直写字库管线 + 旧 hook 坑复盘
  04-exe-patches.md             EXE 补丁：标题、7 处系统确认弹窗、全屏崩溃修复（dmFields + 代码洞）
  05-runtime-tracing.md         D3D9 代理 / IAT 打点方法论、vtable 索引坑
  06-translation-pipeline.md    完整汉化流水线、繁简例外与回归验证经验
  07-tim2-and-ui-localization.md TIM2 v4 格式、data/VIS 外挂 UI 汉化与引擎静态表索引

tools/
  lzss.py                LZSS 解压 / 压缩（纯 Python）
  script_tool.py         脚本解析、导出 JSON、定长回写（支持 --charmap 与 81 40 空格填充）
  make_charmap.py        码位分配（JIS 汉字池 / 保护集 / 标点复用）
  direct_font.py         [推荐] FreeType 26x26 直写式高清 font.bin 构建器与全量校验
  font_tool.py           font.bin 26x26 图集查看 / 导出 / 写入 / 网格预览（纯 stdlib）
  tim2_tool.py           VISUAL.PAC TIM2 提取、头部查看、TIM2 <-> PNG 互转（UI 汉化）
  patch_exe.py           EXE 补丁工具（标题 + 7 处原生确认弹窗 + 全屏修复，幂等）
  d3d9_proxy.c           D3D9 诊断代理 DLL 源码（IAT 打点 + vtable 补丁）
  gdirender.py           [历史参考] Windows GDI 字形渲染画布
  glyph_render.py        [历史参考] GDI 墨迹并集窗口字形渲染管线
  winmm_glyph_hook.c     [历史参考] 旧版 winmm 代理 + GetGlyphOutlineA 拦截源码
  winmm_fwd.def          [历史参考] winmm 全导出转发表
  Makefile               32 位 MinGW 构建脚本
```

---

## 快速上手

### 1. 解包与解析脚本

容器索引在 EXE 里，先用现成工具（如 `OhgetsuPacArchiveTool`）解出条目，再用本仓库处理条目内部格式：

```bash
python tools/lzss.py d SCRIPT_0001.bin out_dec.bin
python tools/script_tool.py parse out_dec.bin entries.json
```

### 2. 分配码位并直写 26×26 高清字库（推荐方案，无需 DLL）

```bash
# 1) 分配码位（保留角色名等保护字）
python tools/make_charmap.py used_chars.txt charmap.json --protect protected.txt

# 2) 直接以原版 font.bin 为底图，用 FreeType 生成高清 26x26 中文字库并自动校验
python tools/direct_font.py --orig-font orig_font.bin --charmap charmap.json \
    --out font_cn.bin --font NotoSansSC --weight 470 --size 24 --gamma 0.94

# 3) 导出 26x26 网格预览图肉眼验收
python tools/font_tool.py sheet font_cn.bin 0x889F 128 preview_cn.png
```

### 3. 回写译文

```bash
python tools/script_tool.py apply out_dec.bin trans.jsonl out_new.bin --charmap charmap.json
python tools/script_tool.py verify out_dec.bin out_new.bin
```

定长替换：编码后字节数不得超过原文 `text_len`，余量自动用 Shift-JIS 全角空格 `81 40`（奇数补 `20`）填充，绝不写入 `0x00`，后续指令偏移无需重算。

### 4. UI 贴图提取与外挂汉化

```bash
python tools/tim2_tool.py extract-pac orig_game.exe VISUAL.PAC ui_raw/ --ids 60001-60120 --png
# 编辑 PNG 后回写为 byte-compatible 的 .TM2，放到 游戏根目录/data/VIS/VIS?????.TM2 即可生效
python tools/tim2_tool.py from-png ui_raw/VIS60001.TM2 VIS60001_cn.png data/VIS/VIS60001.TM2
```

### 5. EXE 补丁

```bash
python tools/patch_exe.py all game.exe --title "SilveryWhite ～与你相遇的理由～"
python tools/patch_exe.py status game.exe
```

---

## 关键结论速查

- **PAC 索引在 EXE 内**：`ExeEntry { u16 is_compressed; u16 resource_id; u32 offset; u32 length; }`（12 字节），2048 字节对齐。
- **UI 热覆盖**：引擎优先加载 `data\VIS\VIS?????.TM2`（未压缩 TIM2 v4），无需重打包 `VISUAL.PAC`。
- **LZSS**：Okumura 经典实现，`N=4096`、`F=18`、初始填充 `0x20`、写指针从 `4078` 起，匹配长度 = 低 4 位 + 3。
- **脚本文本**：`AA 00 <u16 index>` + SJIS 文本 + `[00 00]` + `AB 00 00 00`，**没有长度字段**；回写空隙必须补 `81 40` 全角空格，补 `0x00` 会导致对话卡死。
- **字体图集**：固定 25,165,824 B = 6 张 1024×1024 32bpp BGRA 纹理，**`26×26` 像素格**（39×39 = 1,521 格/纹理，共 8,836 个 JIS X 0208 槽位），RGB 必须恒为 `(255,255,255)`。
- **旧 hook 空心根因**：原版 EXE 读取 `GGO_GRAY8_BITMAP`（0..64）时执行 `movsx * 4`，喂入 0..255 会符号溢出回绕产生笔画空洞 → 改用直写图集彻底根治。
- **全屏崩溃**：`ChangeDisplaySettingsA` 传 `dmDisplayFrequency=0` + DPI 逻辑分辨率 → `DISP_CHANGE_BADMODE` → 隐藏窗口无限重试。
- **诊断利器**：app-local `d3d9.dll` 代理 + IAT 打点，比调试器好用得多（详见 `docs/05`）。

---

## 致谢与声明

- 引擎与游戏版权归 桜月 / 原作者 所有；本仓库仅用于技术研究与本地化学习，**不提供、不包含任何游戏资源**。
- 请支持正版。若权利人认为本仓库内容不妥，请联系删除。
- 工具代码以 MIT 协议发布，详见 `LICENSE`。

祝折腾愉快。

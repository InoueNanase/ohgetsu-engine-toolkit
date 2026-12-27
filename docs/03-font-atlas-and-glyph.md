# 03 · 字体图集与专用字库（v2 直写方案）

这是整个汉化工程里最核心、也最容易翻车的部分。

> **重要更正（v2 反汇编实证）**：早期笔记曾误将图集单元格写成 `32×16`、总槽位 `12,288`，
> 并采用 `winmm.dll` 运行时 hook 拦截 `GetGlyphOutlineA`。后经完整反汇编 `SilveryWhite.exe`
>（`0x407140` / `0x407340` / `0x4077CD` / `0x4078C0` / `0x410A60` / `0x410B67`）查明了
> 引擎真实模型与旧方案笔画空心的根因，**现已全面切换为直接写入 26×26 图集槽位的零失真方案**。

---

## 1. 引擎的真实字体模型（已从二进制反汇编验证）

游戏启动时检查 `font.bin` 是否存在；若不存在，则用 `gdi32!GetGlyphOutlineA` 将
JIS X 0208 字符集栅格化并落盘为 `font.bin`。运行期只从 `font.bin` 贴图，不调用系统字体。

| 项目 | 真实规格 |
|---|---|
| 文件大小 | 固定 **25,165,824 字节**（`0x1800000`） |
| 纹理结构 | **6 张 1024×1024** 纹理，32bpp BGRA（`D3DFMT_A8R8G8B8`，低配回退 `D3DFMT_A4R4G4B4`） |
| 像素约定 | 前景 RGB **必须恒为 `(255, 255, 255)`**，灰度 alpha 存放在第 4 字节 |
| 单元格尺寸 | **`26 × 26` 像素**（每行 `39` 格，每张纹理 `39 × 39 = 1,521` 格，`x/y >= 1014` 为留白） |
| 总槽位数 | JIS X 0208 全部 `94 × 94 = 8,836` 槽 |
| D3D9 渲染 | 800×600 后备缓冲上 1:1 `26×26` 点采样贴图（`D3DTEXF_POINT`，`-0.5f` 像素中心偏移）；先在 `(+2,+2)` 画纯黑阴影，再在 `(0,0)` 用 `TEXTURE * DIFFUSE` 做 sRGB Alpha 混合 |

精确槽位换算公式（`0x410A60` + `0x410B67..0x410BD3`，已在 `tools/font_tool.py` 实现）：

```python
# 1) Shift-JIS -> JIS X 0208 (jhi, jlo 均在 0x21..0x7E)
k = (jhi - 0x21) * 94 + (jlo - 0x21)   # 0 .. 8835
tex = k // 1521                        # 0 .. 5
rem = k % 1521
x0 = (rem % 39) * 26                   # 0 .. 988 (x0 + 26 <= 1014)
y0 = (rem // 39) * 26                  # 0 .. 988 (y0 + 26 <= 1014)
```

> **切记保持 RGB = (255, 255, 255)**：即使 `alpha == 0` 的透明像素，RGB 也应保持 255；
> 否则游戏绘制彩色文字（白/青/黄/红等 `TEXTURE * DIFFUSE` 乘法）时会出现灰边或变色。

---

## 2. 推荐方案：直接写入 26×26 高清图集（`tools/direct_font.py`）

不再编译/注入 `winmm.dll`，也不需要启动游戏生成缓存；直接以原版日文 `font.bin` 为底图，
用 FreeType（Pillow）高精度栅格化每个字形并精确写入对应的 `26×26` 槽位（3,200+ 字耗时 < 1 秒）：

```bash
# 1) 分配码位（JIS 汉字池 0x889F..0xEAA4 + 保护集 + 标点复用）
python tools/make_charmap.py used_chars.txt charmap.json --protect protected.txt

# 2) 直接生成并全量校验中文字库 font.bin
python tools/direct_font.py \
    --orig-font orig_font.bin \
    --charmap charmap.json \
    --out font_cn.bin \
    --font NotoSansSC --weight 470 --size 24 --gamma 0.94 --mode native

# 3) 生成图集网格预览图（26x26 网格，用于肉眼验收）
python tools/font_tool.py info  font_cn.bin
python tools/font_tool.py sheet font_cn.bin 0 128 preview_punct.png
python tools/font_tool.py sheet font_cn.bin 0x889F 128 preview_cn.png
```

### 高清观感与零裁切的 4 个关键设计

1. **全局基线校准**：先对一组典型结构参考汉字（`永国目田由甲申中日月明言高察觉谎不`）取中位光学中心，
   锁定对齐到 26×26 槽位内的 `(12.5, 12.0)`，彻底消除字形上下跳动。
2. **零裁切放置级联**：严格检查所有 `alpha > 0` 像素不出 `[1..24]` 安全框（上下左右各留 1px 呼吸，防点采样渗色与截断）：
   - `direct`：基准字号（24px）直接放入；
   - `hshift`：垂直合法时允许 ≤ 2px 水平微调（锁死基线）；
   - `vresize`：超宽/超高字按 23..18px 矢量重栅格化（保持清晰度）；
   - `dash`：破折号（`—`/`―`）横向无缝铺满 `0..25`，保证连续“——”无断缝；
   - `lanczos`：极端笔画字按比例兜底缩放。
3. **统一重绘复用的 `0x81xx` 标点**：默认一并重绘被复用的 32 个全角标点，避免日文原版细标点与新中文字体风格割裂（加 `--no-punct` 可跳过）。
4. **轻度 Alpha 伽马（`γ = 0.94`）与自动校验**：兼顾白色前景抗锯齿锐度与 `(+2,+2)` 纯黑阴影不发胖；写入后自动验证文件大小、保护码位逐字节一致、留白区一致、RGB=255、零贴边裁切、零空白以及 `A4R4G4B4` 低配回退下可见性。

---

## 3. 码位分配（`tools/make_charmap.py`）

| 规则 | 说明 |
|---|---|
| 分配池 | `0x889F .. 0xEAA4`（JIS 第一/第二水准汉字区，共 6,398 个槽位） |
| 保护集 | 保留日文字形的码位（如角色名、未汉化硬编码菜单字），绝不覆盖 |
| ASCII | 直接用原单字节码位（不占汉字槽） |
| 标点复用 | 「」『』、。！？等复用原 `0x81xx` 码位，并由 `direct_font.py` 统一重绘字形 |
| 简体汉字 | 从分配池顺序分配；全量 34,702 条对话实测使用 ~3,214 槽，余量充足 |

> **切勿随意改动已发布补丁的 `charmap.json` 顺序**：`SCRIPT.PAC` 已按该映射编码；
> 后续补字只能**追加新码位**，然后同时重跑 `direct_font.py` 与 `script_tool.py`。

---

## 4. 历史方案与踩坑记录：为什么淘汰 `winmm.dll` hook

仓库仍保留了早期 `tools/winmm_glyph_hook.c`、`tools/winmm_fwd.def`、`tools/gdirender.py` 与 `tools/glyph_render.py` 供逆向参考，但**不建议在新项目中使用 hook 方式造字**，原因如下（均已从反汇编证实）：

1. **致命的 `movsx * 4` 符号扩展漏洞（笔画空心根因）**：
   Windows `GGO_GRAY8_BITMAP` 返回的灰度范围是 **`0..64`**（共 65 级），而非 `0..255`！
   `SilveryWhite.exe`（`0x4077CD..0x40780D`）读取字节后执行的是**有符号扩展乘 4**（`movsx edx, byte ptr [esi]; imul edx, 4`）：
   - `64..127` 全部饱和成 `255`（抗锯齿退化成硬锯齿）；
   - `128..255` 被当成负数，低 8 位回绕产生透明空洞（导致笔画内部被挖空、边缘发灰）。
   *(若仍要使用 `winmm_glyph_hook.c`，必须先把 0..255 量化映射到 0..64 再写入缓冲！)*
2. **宿主 `GLYPHMETRICS` 污染**：
   hook 回调未同步改写 `lpgm->gmBlackBoxX/Y` 与 `gmptGlyphOrigin`，导致中文字被强行挤进该 SJIS 码位原日文汉字的随机尺寸框里，实际只剩约 `19×20px` 且基线乱跳。
3. **维护成本高**：需要 32 位 MinGW 工具链、转发全部 192 个 winmm 导出、绕过 GCC stdcall 栈平衡 bug（改写返回地址尾跳），且需要真实启动一次游戏才能落盘 `font.bin`。

相比之下，`tools/direct_font.py` 纯 Python 离线直写，不到 1 秒即可产出像素级完美的 26×26 字库，且无需任何 DLL。

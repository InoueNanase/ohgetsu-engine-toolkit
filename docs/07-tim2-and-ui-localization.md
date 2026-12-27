# 07 · TIM2 纹理、UI 贴图汉化与引擎静态表索引

## 1. 无需重打包 `VISUAL.PAC`：散文件热覆盖机制

`VISUAL.PAC` 体积高达 464 MB（含 1,807 块 LZSS 压缩的 TIM2 纹理）。
实测桜月引擎加载编号为 `N` 的图像资源时，会**优先尝试从磁盘读取散文件**：

```
游戏根目录\data\VIS\VIS{N:05d}.TM2     （未压缩的原始 TIM2 文件）
```

只有当该散文件不存在时，引擎才回退到 `VISUAL.PAC` 中按 EXE 索引表读取并解压。

这意味着**全系统 UI 汉化完全不需要修改或重打包 464 MB 的 `VISUAL.PAC`**：
只需将修改后的贴图按 `VIS?????.TM2` 放进 `data\VIS\` 即可立即生效（例如《Silvery White》v0.2 补丁全 UI 汉化共 148 个 `.TM2`，压缩后仅约 3.5 MB）。

---

## 2. TIM2 v4 文件格式

`VISUAL.PAC` 内全部 1,807 个有效块解压后均为 Sony PS2 标准 **TIM2 v4**（魔数 `"TIM2"`）单图纹理：

```
文件头 (16 字节):
  0x00  char[4]   "TIM2"
  0x04  uint8     version (= 4)
  0x05  uint8     alignment (0 -> 图片头在 0x10; 1 -> 图片头在 0x80)
  0x06  uint16    picture_count (= 1)
  0x08  byte[8]   reserved (0)

图片头 (位于 pic_off = 128 if align==1 else 16):
  +0x00 uint32    total_size
  +0x04 uint32    clut_size
  +0x08 uint32    image_size
  +0x0C uint16    header_size (通常 48)
  +0x0E uint16    clut_colors
  +0x10 uint8     pict_format
  +0x11 uint8     mipmaps
  +0x12 uint8     clut_type
  +0x13 uint8     image_type  (3 = 32bpp RGBA, 5 = 8bpp 索引 + CLUT)
  +0x14 uint16    width
  +0x16 uint16    height

像素数据:
  起始于 pic_off + header_size，长度 image_size
  - img_type == 3 (全部 UI 贴图 & 含透明立绘): 线性 W * H * 4 字节 RGBA（注意是 RGBA，不是 BGRA）
  - img_type == 5 (800x600 不透明 CG/背景): W * H 字节 8bpp 索引 + 紧随其后的 256*4 字节 CLUT
    (CSM1 调色板需在每 32 项中交换 [8..15] 与 [16..23]，除非 clut_type & 0x80 置位)
```

---

## 3. 使用 `tools/tim2_tool.py` 提取与回写 UI

```bash
# 1) 从 VISUAL.PAC 提取指定范围的 UI 贴图并同时导出 PNG 预览
python tools/tim2_tool.py extract-pac orig_SilveryWhite.exe VISUAL.PAC ui_raw/ \
    --ids 60001-60120,61001-61600 --png

# 2) 查看单个 TIM2 头信息
python tools/tim2_tool.py info ui_raw/VIS60001.TM2

# 3) 单独转 PNG / 把编辑后的 PNG 写回与原版字节等长的 TIM2
python tools/tim2_tool.py to-png   ui_raw/VIS60001.TM2 VIS60001.png
python tools/tim2_tool.py from-png ui_raw/VIS60001.TM2 VIS60001_cn.png data/VIS/VIS60001.TM2
```

### UI 文字合成的 Alpha 避坑要点

多数 UI 按钮是带半透明边缘与发光效果的 32bpp RGBA 贴图：

- **禁止直接在带透明通道的原图上做 RGB 覆盖擦除后直接画字**：透明像素的 RGB 若为 `(0,0,0)`，双线性/抗锯齿混合会产生明显的黑边（black fringe）。
- **推荐做法**：先用 `alpha_composite` 在独立透明层上渲染中文文字与投影/外发光，再与修复后的背景层做预乘 Alpha 合成；最后写回 `img_type=3` 模板，保持尺寸和总字节数与原 TIM2 完全一致。
- **保留原版视觉标识**：如标题 Logo（`VIS60117`）与音乐室日文歌词图（`VIS61546`/`VIS61547`）可按需原样保留。

---

## 4. 引擎内部静态数据表索引（供跨平台移植 / 重实现参考）

在构建独立的跨平台解释器（如 Android 重实现）时，可以直接从原版 `SilveryWhite.exe`（442,368 字节，ImageBase `0x400000`）只读提取所有引擎表，而无需硬编码游戏资源。以下为已验证的表地址：

| 表名 | 文件偏移 | VA | 结构与用途 |
|---|---|---|---|
| `SCRIPT.PAC` 索引表 | `0x3F180` | `0x43F180` | `ExeEntry[]`（12B/项，23 条脚本） |
| `VISUAL.PAC` 索引表 | `0x3F2A0` | `0x43F2A0` | `ExeEntry[]`（12B/项，全部视觉 TIM2） |
| `MUSIC.PAC` 索引表 | `0x448C8` | `0x4448C8` | `ExeEntry[]`（BGM Ogg 索引） |
| `SE.PAC` 索引表 | `0x44A10` | `0x444A10` | `ExeEntry[]`（音效索引） |
| `VOICE.PAC` 索引表 | `0x44CF8` | `0x444CF8` | `ExeEntry[]`（语音索引） |
| 角色立绘 4D 映射表 | `0x3A744` | `0x43A744` | `charId(1..35) -> costume(0..32) -> pose(0..9) -> expr(0..46) -> uint16 visId`（边界见 `0x4209A0`） |
| 角色名指针表 | `0x3A944` | `0x43A944` | `charId -> char*`（CP932） |
| 立绘水平站位表 `slotX` | `0x3BB78` | `0x43BB78` | `int16[10]`，对应屏幕 10 个立绘槽 X 坐标 |
| CG 鉴赏表 | `0x3B2E4` | `0x43B2E4` | 6 组指针（`0x3B2FC` 起 6 字节为各组数量），每项 `{uint16 variantCount, uint16 baseVis}` |
| 音乐鉴赏曲目表 | `0x3B320` | `0x43B320` | `uint8[22]`，22 首 BGM 的资源 ID 顺序 |
| 角色语音静音分段表 | `0x3B354` | `0x43B354` | 6 组 `{uint32 minId, uint32 maxId}`，对应环境设置中 6 个角色语音开关 |
| 说话人 → 语音槽映射表 | `0x685E0` | `0x4685E0` | 55 项固定 64 字节 CP932 字符串，按索引 1..55 对应脚本 `0xA8` 说话人语音槽 |

> 注：以上地址均为《Silvery White》2006-09-29 版 PE 偏移；其他桜月引擎作品表结构相近，但地址需按特征扫描重新定位。

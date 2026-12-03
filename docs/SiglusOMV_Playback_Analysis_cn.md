# SiglusEngine OMV 视频播放逻辑与编码格式分析

> 本文基于对 `SiglusEngine_CHS_RECOMPILE.exe`（并与日文原版 `SiglusEngine_JPN.exe` 交叉比对）、`SiglusMovieFF.dll`、`mov/` 目录下全部 100 个 `.omv` 文件的逆向与结构分析，同时参考 `siglus-ssu` 源码及官方手册整理而成。  
> 文中涉及的虚拟地址（VA）均对应 `SiglusEngine_CHS_RECOMPILE.exe` 默认基址 `0x400000`。

---

## 1. 引擎中的两套独立视频播放管线

在分析 `SiglusEngine_CHS_RECOMPILE.exe` 时，首先必须区分引擎内两套完全不同的视频播放机制：

| 维度 | 全屏独立视频（`mov(...)` 等命令） | 对象视频（`Object.create_movie` 等命令） |
|---|---|---|
| **调用接口** | Windows MCI（`winmm.dll!mciSendStringW`） | 引擎原生内置的 `libogg` + `libtheora` + Direct3D 9 动态纹理 |
| **扩展名查找表** | 原版 `wmv / mpg / avi`；汉化版 `.rdata`（`0xA6DE68`–`0xA6DE78`）已改为 `wmv / mp4 / mkv` | 硬编码 `omv`（`0xA6DE60`），在 `mov\` 目录下查找 |
| **是否经过 `SiglusMovieFF.dll`** | **是**（通过导入 `SmfImportAnchor` Hook `mciSendStringW`，由 FFmpeg 解码播放） | **否**（完全不经过 MCI 与 `SiglusMovieFF.dll`） |
| **`CHS_RECOMPILE` 代码改动** | 仅修改了 `.rdata` 扩展名表并添加 DLL 导入项 | 对比 `SiglusEngine_JPN.exe` 的 `.text` 段，**无任何代码补丁** |
| **音频支持** | 支持（由 MCI / FFmpeg 输出音频） | **不支持**（纯视频流，需在脚本中配合 `bgm.*` 手动同步） |
| **渲染方式** | 独立子窗口覆盖渲染 | 上传至 D3D9 纹理，作为普通 Object 精灵参与缩放、旋转、透明混合、层级叠加 |

---

## 2. `Object.create_movie` 播放 OMV 的完整运行逻辑

### 2.1 运行流程总览

```text
脚本 Object.create_movie(...) [0x55B420]
  │
  ▼
设置对象类型=9 与播放标志 → 创建视频对象 [0x602DE0]
  │
  ├─► 路径查找 mov\<name>.omv [0x61DB90]
  │
  ├─► 打开并解析 OMV 容器与索引表 (C_omv_player::open) [0x6F67F0]
  │     ├─ 校验 168 字节外层头 (版本 1.1)
  │     ├─ 载入 Table A (Ogg 页索引表) 与 Table B (帧索引表)
  │     └─ 读取 3 个 Theora 头包 (0x80/0x81/0x82) 并初始化解码器 [0x6FDB20 / 0x6F9680]
  │
  └─► 创建 D3D9 动态纹理 (D3DUSAGE_DYNAMIC, D3DFMT_A8R8G8B8) [0x6ADA00]
        │
        ▼ (游戏主循环每帧更新)
推进播放时钟 [0x5FB9D6] → 更新视频帧 [0x5FCEF8 → 0x6033E0]
  │
  ├─► 毫秒时间查 Table B 映射目标帧号 [0x6F78F0]
  │     └─ 若帧号未变：直接复用当前纹理，跳过解码
  │
  ├─► 锁定 D3D9 纹理 (D3DLOCK_DISCARD) [0x708240]
  │
  ├─► 按需流式读 Ogg 页 + 关键帧跳转 + Theora 解码 [0x6F7C00]
  │     ├─ 顺播同 GOP：顺序读页 → ogg_stream_packetout → th_decode_packetin
  │     └─ 跳帧/循环：按 Table B/A 跳转至最近关键帧页 → 解码至目标帧
  │
  └─► 像素解包与色彩转换 (Mode 0 / 1 / 2) 写入 BGRA 纹理 [0x6F81A0] → 解锁渲染
```

### 2.2 分阶段详细说明

#### （1）脚本指令解析（`0x55B420`）
- 解析位置参数（`$file`, `$disp`, `$x`, `$y`）与具名参数，并将状态写入当前 Object 结构体：
  - `[esi + 0x1AC] = 9`：标记对象类型为视频对象（Movie Object）。
  - `[esi + 0xD84]`：保存视频文件名。
  - `[esi + 0x268]`：`loop`（由 `create_movie_loop` 等指令码决定）。
  - `[esi + 0x269]`：`auto_free`（播放完毕后是否自动释放对象）。
  - `[esi + 0x26A]`：`real_time`（是否按真实经过时间同步播放）。
  - `[esi + 0x26B]`：`ready_only`（初始暂停/仅预备，不自动推进时钟）。
- 调用 `0x602DE0` 执行视频加载与对象初始化；若指令属于等待型（如 `create_movie_wait`），随后调用 `0x6036E0` 进入等待状态。

#### （2）路径定位与容器解析（`0x602DE0` → `0x61DB90` → `0x6F67F0`）
- `0x61DB90` 固定拼接扩展名 `omv`，在 `mov\` 目录下查找文件。
- 分配 `0x310` 字节的播放器对象，调用 `C_omv_player::open`（`0x6F67F0`）以二进制只读（`"rb"`）方式打开文件。
- 读取 **168 字节（`0xA8`）外层头**，强制校验版本号：
  - 文件偏移 `0x04`（主版本）必须为 `1`，偏移 `0x05`（次版本）必须为 `1`（即 `v1.1`），否则报错 `omv バージョンが違います`。
- 紧随外层头依次读入两张常驻内存的索引表，并计算 Ogg 负载起始偏移（`[edi + 0x114]`）：
  - **Table A（Ogg 页索引表，每项 28 字节，项数见外层头 `dword_4c`）**：记录 `page_no`、`is_eos`、`is_packet_start`、`page_bytes`、在 Ogg 数据区中的字节偏移 `x0`、跨页包回溯页 `back_link` 等。
  - **Table B（帧索引表，每项 32 字节，项数见外层头 `dword_50`）**：记录帧序号 `seq`、所在页 `page_no`、页内帧号 `frame_no`、关键帧标志 `flags`、最近关键帧 `last_key_seq` / `last_key_page`，以及显示时间区间 `[prev_time, time_ms]`（单位毫秒）。
- 总时长 `[edi + 0xDC]` 直接取 Table B 最后一帧的 `time_ms`。

#### （3）Ogg 流与 Theora 解码器初始化（`0x6F6A66`–`0x6F6EC5`）
- 使用外层头偏移 `0x40` 记录的 `serial` 初始化 `ogg_stream_state`。
- 按页读取并提取前 3 个 Ogg Packet，送入内置 `libtheora` 的 `th_decode_headerin`（`0x6FDB20`）：
  1. `0x80 + "theora"`（Identification Header，由 `oc_info_unpack` @ `0x6FD500` 解析版本、画面尺寸、帧率、色度格式等）
  2. `0x81 + "theora"`（Comment Header）
  3. `0x82 + "theora"`（Setup Header，解析量化矩阵与霍夫曼码表）
- 分配并初始化 Theora 解码器上下文（`0x6F9680`，约 `0xDF60` 字节）。

#### （4）Direct3D 9 动态纹理创建（`0x603186`–`0x603370`）
- 按外层头指定的显示分辨率（`dword_2c × qword_30`）调用 `0x6ADA00`，创建 `D3DUSAGE_DYNAMIC`（`0x200`）、`D3DFMT_A8R8G8B8`（`0x15`）的 D3D9 纹理，并绑定到 Object 的精灵渲染槽位。

#### （5）每帧时钟推进、时间映射与按需流式解码（`0x5FB9D6` & `0x6033E0`）
- **时钟推进（`0x5FB9D6`）**：当对象类型为 `9` 且未处于暂停/准备状态（`+0x26B == 0`）时，每帧向播放计时器 `[esi + 0x15F8]` 累加毫秒数：
  - `real_time == 1`：累加真实经过毫秒数（丢帧保同步，适合与 BGM 对齐）。
  - `real_time == 0`：累加游戏逻辑帧步进时间。
  - 播放到尾帧结束后，若 `auto_free == 1` 自动释放对象，否则置 `+0x26B = 1` 停止推进。
- **时间→帧号映射（`0x6F78F0`）**：
  - 循环模式下将当前毫秒对总时长取模；
  - 在 Table B 中查找落入 `[prev_time, time_ms]` 的帧号。若与上次已解码帧号（`[player + 0x124]`）相同，直接跳过解码与显存上传。
- **磁盘按页流式读取与关键帧跳转（`0x6F7C00` / `0x6F7290`）**：
  - 默认不会把整段视频读入内存，而是每次通过 `Table A` 的 `x0` 和 `page_bytes` 执行 `fseek`（`0x6C7F10`）+ `fread`（`0x6C73B0`）按需读取单个 Ogg 页，依次送入 `ogg_sync_pageout`（`0x6F8D50`）和 `ogg_stream_pagein`（`0x6F8F30`）。
  - **顺播同 GOP**：继续从当前流调用 `ogg_stream_packetout`（`0x6F9430`）→ `th_decode_packetin`（`0x6FCAF0`）解码至目标帧。
  - **跳帧 / 循环回绕 / 跨 GOP**：重置 `ogg_stream`，利用 Table B 的 `last_key_page` 与 Table A 的 `back_link` 定位到最近关键帧所在的 Ogg 页，跳过无关包并从关键帧解码到目标帧。

#### （6）像素解包、色彩转换与纹理上传（`0x603550` → `0x6F81A0`）
- 锁定 D3D9 纹理（`0x708240`，标志 `D3DLOCK_DISCARD = 0x2000`）。
- 调用 `th_decode_ycbcr_out`（`0x6FDE40`）取出解码后的 3 个平面（该函数同时对 stride 取负并调整首行指针，将 Theora 自底向上的存储翻转为自顶向下）。
- 调用 `0x6F81A0` 按外层头偏移 `0x28` 的 **Mode**（保存到 `[player + 0xC4]`）逐像素写入 32-bit `A8R8G8B8`（小端字节序 `[B, G, R, A]`），随后解锁纹理提交渲染：

| Mode（外层头 `0x28`） | 3 个 Theora 平面的实际含义 | 引擎解包逻辑（`0x6F81A0`） | Theora 编码高度 |
|---|---|---|---|
| **Mode `0`** | `Plane 0 = B`, `Plane 1 = G`, `Plane 2 = R` | **不做 YUV 转换**，直接 1:1 拼接为 `(B, G, R, 0xFF)` | `H` |
| **Mode `1`** | 前 `H` 行为 `B / G / R`；每个平面第 `H` 行之后再附 `ceil(H / 3)` 行 Alpha | **不做 YUV 转换**；前 `H` 行拼 `B, G, R`，随后按 `Plane 0 → Plane 1 → Plane 2` 顺序拼接三段 Alpha 还原完整 `H` 行透明通道 | `H + ceil(H / 3)` |
| **Mode `2`** | 标准 `Y / U(Cb) / V(Cr)` 平面 | 查 64 MB 3D LUT：`LUT[(Y << 16) + (U << 8) + V]` 输出 `(B, G, R, 0xFF)` | `H` |

- **Mode 2 的 64 MB YUV→BGRA 查找表（`0x6F8050`）**：
  - 首次播放时在 `.data` 段 `0xBA2700`–`0x4BA2700` 一次性生成 `256 × 256 × 256 × 4 = 67,108,864` 字节（64 MB）的全空间查找表（这也是 EXE `.data` 虚拟体积达 ~67 MB 的原因）。
  - 反汇编读取 `.rdata` 中的双精度浮点常量（`0xA86C40`、`0xA86C68`、`0xA86CB0`、`0xA86CD0`），其精确公式为 **Full Range（PC Range, 0–255）BT.601（JPEG）矩阵**，结果钳位到 `[0, 255]` 且 `A = 255`：
    $$R = Y + 1.402\,(V - 128)$$
    $$G = Y - 0.34414\,(U - 128) - 0.71414\,(V - 128)$$
    $$B = Y + 1.772\,(U - 128)$$

---

## 3. 最终转化为 OMV 的视频流支持哪些编码格式？

必须明确区分**“转码前的原始视频素材”**与**“最终封装进 `.omv` 容器内部的压缩视频流”**：

- **转码前的原始素材**：任意能被 FFmpeg 解码的格式（MP4/H.264、MKV/HEVC、MOV/ProRes、WebM/VP9、AV1、PNG 序列等）都可作为源输入，但**不能直接封装成 OMV**。
- **封装进 `.omv` 内部的视频流**：有如下极其严格的硬性限制：

### 3.1 容器与视频编码：唯一支持 Ogg Theora

1. **封装格式**：必须是 **Ogg**（`OggS` 分页流），且 OMV 仅索引并播放外层头 `dword_40` 指定的**单条视频逻辑流**。
   - **不支持音频流或字幕流**：Vorbis、Opus 等内嵌音轨不会被播放，打包为 `.omv` 时只应保留纯视频流。
2. **视频编码**：**仅支持 Theora（Bitstream Version ≤ 3.2.x）**。
   - `0x6FDB20` 硬编码校验头包魔数 `0x80..0x82 + "theora"`，`0x6FD58A` 校验版本号 `major < 3 || (major == 3 && minor <= 2)`。
   - 引擎内部没有链接任何其他视频解码器（不支持 H.264/AVC、HEVC/H.265、VP8/VP9、AV1、MPEG-4/Xvid、WMV 等），也不会调用 DirectShow、MediaFoundation 或 `SiglusMovieFF.dll`。

### 3.2 像素格式硬约束：必须为 `YUV444P`（`pixel_fmt = 3`）

这是制作 OMV 时最容易踩坑的技术细节：

- 虽然引擎静态链接的 `libtheora` 在头解析函数 `oc_info_unpack`（`0x6FD7CE`）中只拒绝保留值 `1`（协议上接受 `0 = 4:2:0`、`2 = 4:2:2`、`3 = 4:4:4`），
- **但 SiglusEngine 自己的像素解包函数 `0x6F81A0` 对 Mode 0、Mode 1、Mode 2 全部假设三个平面均为 1:1 全分辨率**（每像素从三个平面各递增 1 字节，每行回绕 `stride - width`），**完全没有实现 4:2:0 或 4:2:2 的色度上采样逻辑**。
- 因此，如果误用常见的 `yuv420p`（`pixel_fmt = 0`）或 `yuv422p`（`pixel_fmt = 2`）编码 Theora 再封装成 `.omv`，播放时不仅会严重花屏/色彩错位，还会因按全尺寸 `W × H` 读取半尺寸色度平面而触发**堆内存越界读取甚至崩溃**。
- **实测验证**：扫描本项目 `mov/` 目录下的全部 100 个 `.omv` 文件（包含 90 个 Mode 1 特效视频与 10 个 Mode 2 视频），**100% 均为 `v1.1` + `theora` + `pixel_fmt = 3`（`YUV444P`）**。

### 3.3 各 Mode 的编码与打包要求

1. **Mode 2（普通不透明视频，最常用）**
   - 必须转换为 **Full Range（`pc`）+ BT.601 + `yuv444p`** 的 Theora 流（若使用 Limited/TV Range 或 BT.709，配合引擎的 Full-Range BT.601 查表会出现发灰或轻微偏色）：
   ```bash
   # 1. 使用 FFmpeg 转为 Full Range BT.601 YUV444P 的 Ogg Theora (.ogv)
   ffmpeg -i input_video -map 0:v:0 -an \
     -vf "scale=out_range=full:out_color_matrix=bt601,format=yuv444p" \
     -c:v libtheora -q:v 8 -color_range pc output.ogv

   # 2. 使用 siglus-ssu 生成 OMV 外层头与 Table A/B 索引
   siglus-ssu -v --c output.ogv output.omv --mode 2
   ```

2. **Mode 0 / Mode 1（直接 RGB 或带透明通道视频）**
   - Theora 在这两种模式下仅被当作三平面 8-bit 通用压缩器使用；**不能**直接送入常规 YUV 视频。
   - 必须先将每帧像素重排为三张全分辨率平面：
     - **Mode 0**：`Plane 0 = B`、`Plane 1 = G`、`Plane 2 = R`（尺寸 `W × H`）。
     - **Mode 1**：前 `H` 行为 `B / G / R`，每个平面底部各追加 `ceil(H / 3)` 行 Alpha（按顺序将完整的 `H` 行 Alpha 切分为三段分别拼接到 `Plane 0 / 1 / 2` 尾部，总编码高度为 `H + ceil(H / 3)`，例如 `H = 1080` 时编码高度为 `1440`）。
   - 将重排后的三平面数据以**不做色彩转换的 `yuv444p`** 直接送入 `libtheora` 编码为 `.ogv`，再用 `siglus-ssu -v --c ... --mode 0`（或 `--mode 1`）封装。

---

## 4. 关键函数地址速查表（`SiglusEngine_CHS_RECOMPILE.exe`）

| 虚拟地址（VA） | 模块 / 功能说明 |
|---|---|
| `0x55B420` | 脚本命令 `Object.create_movie` / `create_movie_loop` / `create_movie_wait` 解析入口 |
| `0x5FB9D6` | Object 每帧时钟更新（处理 `real_time`、`ready_only`、`auto_free`） |
| `0x602DE0` | 创建 Movie Object、打开 OMV、分配 D3D9 动态纹理 |
| `0x6033E0` | 每帧视频纹理刷新（由 `0x5FCEF8` 调用）：时间查帧、锁纹理、解码解包、解锁提交 |
| `0x61DB90` | `mov\<name>.omv` 文件路径查找（硬编码 `L"omv"` @ `0xA6DE60`） |
| `0x6F67F0` | `C_omv_player::open`：校验 v1.1 头、读取 Table A/B、解析 3 个 Theora 头包并建解码器 |
| `0x6F7070` / `0x6F7290` | 按 Table A 页索引 `fseek` + `fread` 流式读取 Ogg 页并喂入 `ogg_stream` |
| `0x6F78F0` | 播放毫秒时间戳查 Table B 映射为目标帧号（含循环取模逻辑） |
| `0x6F7C00` | 目标帧解码与关键帧跳转调度（按需跳过或重置流至最近关键帧页） |
| `0x6F8050` | 生成 64 MB 24-bit Full-Range BT.601 YUV→BGRA 查找表（`0xBA2700`–`0x4BA2700`） |
| `0x6F81A0` | 三平面像素解包与写入 `A8R8G8B8` 纹理（分支处理 Mode `0` / `1` / `2`） |
| `0x6F9680` | 内置 `libtheora`：`oc_dec_init`（解码器初始化） |
| `0x6FCAF0` | 内置 `libtheora`：`th_decode_packetin`（单帧解码） |
| `0x6FD500` | 内置 `libtheora`：`oc_info_unpack`（Theora 标识头版本与参数校验） |
| `0x6FDB20` | 内置 `libtheora`：`th_decode_headerin`（校验 `0x80..0x82 + "theora"`） |
| `0x6FDE40` | 内置 `libtheora`：`th_decode_ycbcr_out`（输出翻转后的三平面指针与步长） |

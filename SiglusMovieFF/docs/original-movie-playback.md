# SiglusEngine 原生视频播放流程分析

> 本文基于对 `SiglusEngine_CHS_RECOMPILE.exe`（并与日文原版 `SiglusEngine_JPN.exe` 交叉比对）、`mov/` 目录下全部 100 个 `.omv` 文件以及剧本源码 `ss_utf8/` 的逆向分析整理而成。  
> 文中涉及的虚拟地址（VA）均以 `SiglusEngine_CHS_RECOMPILE.exe` 默认基址 `0x00400000` 为准（对应 RVA = `VA - 0x400000`）。

---

## 1. 引擎内的两套独立视频播放管线

SiglusEngine 内部存在两套完全独立、互不交集的原生视频播放管线：

| 维度 | 全屏独立视频（`mov.play` / `mov.play_wait` / `mov.play_wait_key` / `mov.stop`） | 对象视频（`Object.create_movie` 等命令） |
|---|---|---|
| **调用接口** | Windows MCI（`WINMM.dll!mciSendStringW`）或 WMP ActiveX（`AtlAxWinLic140`） | 引擎静态内置的 `libogg` + `libtheora` + Direct3D 9 动态纹理 |
| **扩展名查找表** | 原版 `wmv / mpg / avi`；`CHS_RECOMPILE` `.rdata`（`0xA6DE68`–`0xA6DE78`）已改为 `wmv / mp4 / mkv` | 硬编码 `omv`（`0xA6DE60`），在 `mov\` 目录下查找 |
| **是否经过 `SiglusMovieFF.dll`** | **是**（Hook `mciSendStringW` 并在运行期强制走 MCI 分支） | **否**（完全不经过 MCI 与 `SiglusMovieFF.dll`） |
| **音频支持** | 支持（随容器内嵌音轨同步播放） | **不支持**（纯视频流，需剧本通过 `bgm.ready` / `bgm.resume` 手动对齐） |
| **渲染方式** | 创建独立 Win32 子窗口 `siglus_engine_movie_wnd` 覆盖游戏主窗口；播放期间主窗口暂停 D3D9 渲染 | 上传至 `D3DFMT_A8R8G8B8` 动态纹理，作为普通 Object 精灵参与图层叠加、透明度与 `wipe` 淡入淡出 |

---

## 2. 全屏独立视频（`mov.*`）原生播放流程

### 2.1 脚本命令分发（`0x00565100`）

脚本层的 `mov.*` 属性/命令统一由 `0x00565100` 按子命令编号 `esi` 分发：

| `esi` | 剧本命令 | 引擎行为 |
|---|---|---|
| `0` | `mov.play($file [, x, y, w, h])` | 调用 `C_mov::play_wrapper`（`0x5DAEE0`）启动视频后**立即返回**（非阻塞），剧本继续往下执行 |
| `1` | `mov.stop` | 调用 `C_mov::close`（`0x5DAF30`）关闭视频与视频子窗口 |
| `2` | `mov.play_wait($file [, x, y, w, h])` | 启动视频后压入等待过程 `0x22`（`key_skip = 0`），阻塞剧本直到播放结束 |
| `3` | `mov.play_wait_key($file [, x, y, w, h])` | 启动视频后压入等待过程 `0x22`（`key_skip = 1`），阻塞剧本直到自然播完（返回 `0`）或玩家按键/点击跳过（返回 `1` / `-1`） |

### 2.2 `#MOVIE_TYPE` 分支选择（`0x005DA095`，RVA `0x1DA095`）

`C_mov` 播放入口会读取 `savedata/system.ini` 中的 `#MOVIE_TYPE` 配置并写入 `[edi + 0xA0]`（`C_mov::movie_type`）：

* **`0`（MCI 模式）**：创建子窗口 `siglus_engine_movie_wnd`，通过 `WINMM.dll!mciSendStringW` 驱动播放。
* **`1`（WMP 模式）**：通过 `AtlAxWinLic140` 宿主创建 Windows Media Player ActiveX（CLSID `{6BF52A52-394A-11d3-B153-00C04F79FAA6}`），使用 `IDispatch` 控制播放，**完全绕过 MCI 与 `SiglusMovieFF.dll`**。

> 注：`SiglusMovieFF.dll` v1.5.6 起在运行期通过字节签名补丁将 `RVA 0x1DA095` 的 `mov eax, [eax+0x10]`（`8B 40 10`）改写为 `xor eax, eax; nop`（`31 C0 90`），确保无论 `system.ini` 中 `#MOVIE_TYPE` 为何值，都强制进入 MCI 管线交由 FFmpeg 解码。

### 2.3 视频子窗口与 MCI 命令序列

在 MCI 模式下，引擎按固定顺序创建子窗口并调用 `WINMM.dll!mciSendStringW`（引擎从未发送 `stop` 命令，启停完全通过 `play` / `close` 完成）：

1. **创建子窗口（`0x005DBA80`）**：
   * 类名与窗口名均为 `L"siglus_engine_movie_wnd"`（`0xA6CB84`）；
   * 窗口样式为 `0x46000000`（`WS_CHILD | WS_CLIPSIBLINGS | WS_CLIPCHILDREN`），父窗口为游戏主窗口，铺满游戏客户区。
2. **打开、挂载并播放**：
   * `open "%s" type %s alias SiglusMCIMovie wait`（`0x5DA21A`）
   * `window SiglusMCIMovie handle <hwnd>`（`0x5DA35A`）
   * `put SiglusMCIMovie destination at 0 0 %d %d wait`（`0x5DA4F2` / `0x5DB342`）
   * `play SiglusMCIMovie`（`0x5DA63B`）
   * `setaudio SiglusMCIMovie left volume to %d`（`0x5DA6E1` / `0x5DB44A`）
   * `setaudio SiglusMCIMovie right volume to %d`（`0x5DA71B` / `0x5DB49E`）
3. **每帧状态轮询（`C_mov::is_playing` @ `0x005DB530`）**：
   * 每帧发送 `status SiglusMCIMovie mode wait`（`0x5DB5A4`），将返回字符串交由 `0x5DB720` 解析：
     * `"playing"` → 返回 `2`（播放中）
     * `"stopped"` / `"not ready"` → 返回 `1`（已结束）
   * **游戏主循环联动**：
     * `0x631271`：当 `is_playing()` 为 `2` 或 `3` 时，**跳过主窗口的 D3D9 渲染与 `Present()`**，防止主窗口与子窗口互相覆盖，这也导致主窗口 D3D9 前台缓冲在播放期间会一直停留在播视频前的最后一帧画面；
     * `0x6315DC`：每帧检测到 `is_playing() == 1` 时自动调用 `C_mov::close()`；
     * `0x632097`（`case 0x22`）：`mov.play_wait` / `mov.play_wait_key` 的等待循环，使用全局输入检测（`0x645A20` / `0x646030`）响应按键与鼠标跳过（因此即使子窗口遮挡主窗口，`timewait_key` 与 `play_wait_key` 仍可正常捕获输入）。
4. **关闭顺序（`C_mov::close` @ `0x005DAF30`）**：
   ```text
   0x5DAFBA: ShowWindow(movie_hwnd, SW_HIDE)              // 1. 先隐藏视频子窗口
   0x5DAFCB: mciSendStringW(L"close SiglusMCIMovie wait") // 2. 再关闭 MCI 设备
   0x5DAFE4: SendMessageW(movie_hwnd, WM_CLOSE, 0, 0)     // 3. 销毁视频子窗口
   ```
   > 这一顺序非常关键：由于引擎在发送 `close` 之前就隐藏了子窗口、且关闭子窗口后主窗口要到下一帧才刷新画面，因此若要在全屏视频结束时实现无缝淡出，必须在 `WM_WINDOWPOSCHANGING` 中拦截前置 `SW_HIDE`，并在淡出完成销毁子窗口前用短时纯色遮罩覆盖主窗口的残留前台缓冲（详见 `README.md` 第 14.4 节）。

---

## 3. 对象视频（`Object.create_movie` / `.omv`）原生播放流程

### 3.1 运行流程总览

```text
脚本 Object.create_movie(...) [0x55B420]
  │
  ▼
设置对象类型=9 与播放标志 → 创建视频对象 [0x602DE0]
  ├─► 路径查找 mov\<name>.omv [0x61DB90]
  ├─► 打开并解析 OMV 容器与索引表 (C_omv_player::open) [0x6F67F0]
  │     ├─ 校验 168 字节外层头（强制版本 v1.1）
  │     ├─ 载入 Table A（Ogg 页索引表，28 B/项）与 Table B（帧索引表，32 B/项）
  │     └─ 读取 3 个 Theora 头包（0x80/0x81/0x82）并初始化内置 libtheora [0x6FDB20 / 0x6F9680]
  └─► 创建 D3D9 动态纹理（D3DUSAGE_DYNAMIC, D3DFMT_A8R8G8B8）[0x6ADA00]
        │
        ▼（主循环每帧更新）
推进播放时钟 [0x5FB9D6] → 刷新视频纹理 [0x5FCEF8 → 0x6033E0]
  ├─► 毫秒时间查 Table B 映射目标帧号 [0x6F78F0]（未变化则直接复用当前纹理）
  ├─► 锁定 D3D9 纹理（D3DLOCK_DISCARD）[0x708240]
  ├─► 按 Table A 磁盘流式读 Ogg 页 + 关键帧跳转 + Theora 解码 [0x6F7C00]
  └─► 按 Mode 0 / 1 / 2 解包为 BGRA 写入纹理 [0x6F81A0] → 解锁渲染
```

### 3.2 容器格式、像素硬约束与 3 种 Mode

1. **编码唯一性**：OMV 内部仅接受单条无音频的 **Ogg Theora（Bitstream ≤ 3.2.x）** 视频流，不支持 H.264/HEVC/VP9/WMV 等其他编码。
2. **`YUV444P` 硬约束**：虽然内置 `libtheora` 协议层允许 `4:2:0` / `4:2:2`，但引擎像素解包函数 `0x6F81A0` 对所有 Mode 均按三平面 1:1 全分辨率逐字节读取，没有色度上采样逻辑；必须使用 **`pixel_fmt = 3`（`YUV444P`）**，否则会花屏或越界崩溃。本作 `mov/` 下全部 100 个 `.omv`（90 个 Mode 1 + 10 个 Mode 2）实测 100% 为 `v1.1` + `theora` + `YUV444P`。
3. **3 种像素解包 Mode（外层头偏移 `0x28`）**：

| Mode | Theora 三平面含义 | 引擎解包逻辑（`0x6F81A0`） | Theora 编码高度 |
|---|---|---|---|
| **Mode `0`** | `Plane 0 = B`, `Plane 1 = G`, `Plane 2 = R` | 不做 YUV 转换，直接拼装 `(B, G, R, 0xFF)` | `H` |
| **Mode `1`** | 前 `H` 行为 `B / G / R`，每平面尾部再拼接 `ceil(H / 3)` 行 Alpha | 不做 YUV 转换；前 `H` 行拼 RGB，随后按三平面顺序还原完整 `H` 行 Alpha | `H + ceil(H / 3)` |
| **Mode `2`** | 标准 `Y / U / V` 平面 | 查 64 MB 3D LUT（`.data` `0xBA2700`–`0x4BA2700`，`0x6F8050` 生成），**Full Range（0–255）BT.601** 矩阵转 BGRA | `H` |

### 3.3 剧本片尾（Staff Roll）中 OMV 的典型演出时序

以岩泽线片尾 `04_岩沢ルート.ss`（`cn_ef_sr_iw00`）为例，原版 OMV 演出包含以下视觉特征：
1. 先显示事件 CG `eviw_0903` 并停留 1500 ms 余韵；
2. 零黑屏间隙直接切入视频第 0 帧（视频首帧本身即 `eviw_0903`）；
3. 一周目通过 `@timewait(259000)` 锁定观看，二周目通过 `timewait_key(259000)` 允许随时点击/按键跳过；
4. 在 259 s（视频总长 261 s 前 2 秒）或玩家中途跳过时，执行 `@force_fade(bg_kuro, 7)`（3000 ms 黑色淡出）与 `@bgm_stop(3000)`（3000 ms 音乐淡出）——自然播完时视频在 259 s–261 s 继续播放尾帧并同步淡黑，261 s–262 s 定格最后一帧完成剩余淡出；由依线 `03_ユイルート.ss`（`ef_sr_yi00`）则对应 3000 ms 白色淡出（`@force_fade(bg_siro, 7)`）；
5. 淡出至纯黑后停留 4000 ms 余韵（`@timewaitkey(4000)`）再进入后续脚步声与场景切换。

当汉化版将高清片尾改用 H.264/AAC 的 MP4 走全屏 MCI 管线播放时，正是结合上述两套管线的机制分析，通过 **非阻塞 `mov.play` + 剧本 `timewait(_key)` + `mov.stop` 触发 `SiglusMovieFF` 3000 ms 音画同步淡出与过渡遮罩**，在全屏独立视频上完整还原了原版 OMV 的视觉演出。

---

## 4. 关键地址速查表（`SiglusEngine_CHS_RECOMPILE.exe`）

| 虚拟地址（VA） | 所属管线 | 说明 |
|---|---|---|
| `0x00565100` | 全屏 `mov.*` | 脚本 `mov.play` / `mov.stop` / `mov.play_wait` / `mov.play_wait_key` 分发入口 |
| `0x005DA095` | 全屏 `mov.*` | 读取 `#MOVIE_TYPE` 写入 `C_mov::movie_type`（`SiglusMovieFF` 强走 MCI 补丁点，RVA `0x1DA095`） |
| `0x005DA21A` / `0x5DA63B` | 全屏 `mov.*` | 发送 MCI `open` / `play` 等命令 |
| `0x005DAF30` | 全屏 `mov.*` | `C_mov::close`：`ShowWindow(SW_HIDE)` → `mciSendStringW("close ...")` → `WM_CLOSE` |
| `0x005DB530` | 全屏 `mov.*` | `C_mov::is_playing`：轮询 `status SiglusMCIMovie mode wait` |
| `0x005DBA80` | 全屏 `mov.*` | 创建全屏子窗口 `siglus_engine_movie_wnd` |
| `0x00631271` / `0x6315DC` | 全屏 `mov.*` | 主循环跳过主窗口 D3D9 渲染 / 检测播放结束自动关闭 |
| `0x00632097` | 全屏 `mov.*` | `mov.play_wait` / `mov.play_wait_key` 等待过程（`case 0x22`）与按键跳过 |
| `0x0055B420` | 对象 OMV | 脚本 `Object.create_movie` 解析入口 |
| `0x005FB9D6` / `0x6033E0` | 对象 OMV | 每帧视频时钟推进与 D3D9 纹理刷新 |
| `0x006F67F0` | 对象 OMV | `C_omv_player::open`：校验 v1.1 头、载入 Table A/B、初始化 `libtheora` |
| `0x006F78F0` / `0x6F7C00` | 对象 OMV | 毫秒查帧、Ogg 页按需流式读取与关键帧跳转 |
| `0x006F8050` / `0x6F81A0` | 对象 OMV | 64 MB Full-Range BT.601 LUT 生成与 Mode 0/1/2 三平面像素解包 |

# SiglusMovieFF — 把 Siglus 引擎的视频播放换成 FFmpeg

用 FFmpeg + Direct3D9 + DirectSound 替换 SiglusEngine 原有的 **MCI** 与 **Windows Media Player(ActiveX)**
两条视频播放路径。不需要注入器：**游戏主程序启动时自己从游戏目录加载本 DLL**。

---

## 1. 为什么用「劫持 MCI」这个切入点

静态分析 `SiglusEngine_CHS_RECOMPILE.exe` 得到的事实（引擎原生全屏视频与对象视频 OMV 的完整流程详见
[`docs/original-movie-playback.md`](docs/original-movie-playback.md)）：

* 引擎的全部视频播放最终都走 `WINMM!mciSendStringW`，命令字符串是明文可读的：
  `open "%s" type %s alias SiglusMCIMovie wait` / `window ... handle <hwnd>` /
  `put ... destination at ...` / `play ...` / `status ... mode wait` / `close ...`。
* 是否走 MCI 由 `C_mov` 的一个状态位决定；另一条路是 `AtlAxWinLic140` 宿主 +
  `{6BF52A52-394A-11d3-B153-00C04F79FAA6}`(Windows Media Player) 的 `IDispatch` 调用。
* 播放窗口、尺寸、音量、启停时序全部由引擎负责，并通过上述命令交给播放器。

因此只要**完整实现这一小套 MCI 命令语义**，引擎的其余逻辑（脚本命令 `mov.play_wait`、
窗口管理、音量、`C_mov` 状态机）一行都不用改。

## 2. 安装：让主程序自动加载 DLL

```bat
patch_game.bat <游戏目录>\SiglusEngine.exe
```

它只做一件事：给 EXE 的导入表**加一条指向 `SiglusMovieFF.dll` 的导入**。之后 Windows
加载器在启动时就会从游戏目录加载我们的 DLL —— 不需要启动器、不需要注入、不改其他文件。
首次运行会在旁边留 `<exe>.preimport` 备份；`patch_game.bat <exe> --revert` 可还原。

需要和 EXE 同级放置：

```
SiglusEngine.exe          <- 运行 patch_game.bat 打上导入
SiglusMovieFF.dll         <- 本模块
SiglusMovieFF.resources.txt <- 原版资源清单（缺文件时启动报错）
avcodec-61.dll  avformat-61.dll  avutil-59.dll
swscale-8.dll   swresample-5.dll
```

### 备选：完全不动 EXE

`DllInjector.exe <DLL> <EXE>` 把 DLL 注入目标进程，行为等价，适合不想改 EXE 的场合。

### 不启动游戏的自测

```bat
FakeMovieHost.exe "<游戏>\mov\OP00.wmv" 20
```

会自动建窗口、按引擎完全相同的命令序列播放 20 秒，并打印 mode/position/length。

## 3. 组成

| 文件 | 说明 |
|---|---|
| `SiglusMovieFF.dll` | 代理 DLL。导出 `Smf_mciSendStringW` / `Smf_mciGetErrorStringW` / `SmfInjectionHook` / `SmfImportAnchor`，加载后在后台线程改写宿主 IAT + winmm 导出 |
| FFmpeg DLL ×5 | **win32 LGPL 共享版**（无第三方依赖，可随包分发） |
| `DllInjector.exe` | 备选注入器 |
| `FakeMovieHost.exe` | 独立测试宿主 |
| `patch_game.bat` + `tools\patch_add_import.py` | 给 EXE 加导入（脚本内有详细注释说明 PE 层面的三个坑） |

运行时只在**游戏文件夹存在 `SiglusDebugger3.dll`** 时，才在 DLL 所在目录追加写
`SiglusMovieFF.log`（共享读，游戏运行中也能看）；没有这个标记文件时完全不产生日志，
详见第 11 节。放一个空文件 `SiglusMovieFF.debug` 可打开 debug 级日志（同样只在日志
启用时有效）。

## 4. 功能与语义对照

| MCI 命令 | 实现 |
|---|---|
| `open "<path>" type <dev> alias <A>` | `avformat_open_input` + 建解码器；`type` 记录为设备号(avivideo=1, mpegvideo=2, …)，与原引擎的 switch 对应 |
| `window <A> handle <hwnd>` | 在该 HWND 上建 D3D9 呈现链（失败则退回 GDI `StretchDIBits`），并子类化窗口过程 |
| `put <A> destination at x y w h` | 记录目标矩形，按原始宽高比信箱式居中缩放 |
| `play <A>` | 启动解码/呈现/音频三个线程 |
| `setaudio <A> left/right volume to n` | 0–1000 映射为 0–1 增益 |
| `status <A> mode` | 返回 `playing` / `paused` / `stopped` / `not ready`，与原引擎字符串表逐字一致 |
| `status <A> position` / `length` / `window` / `ready`、`info width/height/filename` | 均实现 |
| `seek <A> to N` | `avformat_seek_file` + 刷新解码器与队列（串行号使旧帧失效） |
| `pause` / `resume` / `stop` / `close` | 实现；`stop`/`close` 会 join 线程并释放 |

* 解码：`avcodec`，视频解码线程上限为 `<= 4`（避免 32 位进程在高核数 CPU 下因 H.264 帧线程占用过多虚拟地址空间，且不强制 `FF_THREAD_FRAME`）。
* 色彩转换：`swscale` 依据解码帧/上下文的 `colorspace` 与 `color_range` 调用 `sws_setColorspaceDetails`（正确处理 BT.709 / BT.601 / Limited / Full Range），并复用 BGRA 帧缓冲池减少堆抖动。
* 音视频同步：以微秒级 QPC 墙钟驱动平滑帧呈现，并通过 DirectSound 播放游标采样时间戳进行低通滤波缓调漂移；无音轨或音轨早于视频流耗尽时自然延续 QPC 墙钟（暂停/续播会自动重基准）。
* 音频：48 kHz 立体声 PCM16，1.0 s 环形次级缓冲（`DSBCAPS_CTRLVOLUME` 硬件实时音量衰减），`swresample` 重采样；
  **所有 DirectSound 调用只发生在 feeder 线程**。
* 视频：D3D9 动态 BGRA 纹理 + triangle strip（`D3DPRESENT_INTERVAL_ONE` 垂直同步），支持在视频之上叠加全客户区纯色半透明淡出层与尾帧重绘；D3D9 不可用时回退 GDI。

## 5. 自测结果

* `FakeMovieHost.exe` + `mov\OP00.wmv`（WMV3 1280×720 29.97fps + WMA v2，178.5 s）：
  **连续 8–10 次运行 0 崩溃**，完整片长 185.4 s 正常播完并干净退出。
* **主程序自动加载**（导入表方式，无注入器）：`SiglusEngine.exe` 正常进入标题菜单，
  `DllMain` → 延后初始化线程 → 钩子安装全部执行，IAT 被改写为我们的实现：
  ```
  mciSendStringW      IAT@0x00E775F0 -> 0x6345C860  SiglusMovieFF.dll+0xC860
  mciGetErrorStringW  IAT@0x00E775F4 -> 0x6345C850  SiglusMovieFF.dll+0xC850
  title = Angel Beats! -1st beat- 标题菜单 / scene=_sys_menu_tt01(381)
  ```

**尚未完成的验证**：游戏内实际播放出画面。该引擎的开场影片（`OP00`）不在标题画面播放，
而位于第 3 天 / 第 27 天的剧情中（`00_AB03a_day03.ss`、`00_AB20a_day27.ss` 里的
`$$play_movie(op00, …)`）。我尝试了自动按键/点击驱动，被其标题菜单挡住，未能推进到该事件。
测试用的场景包与脚本已**全部还原并校验哈希一致**，没有留下改动。

## 6. 给 EXE 加导入时踩到的三个坑（记录备查）

1. **不能"远远地"追加一个描述符**。导入描述符数组以全零描述符结尾，加载器会把两个描述符之间的
   所有内容都当成描述符读。若把新描述符放远、再把目录 `Size` 改大去覆盖中间的空隙，加载器就会
   去加载名字是垃圾的 DLL —— 实际报错是 `由于找不到 ?RegQueryValueExW.DLL…`。
   正确做法：把**整个描述符数组**（原有 + 新增 + terminator）搬到空闲的文件支撑区，
   再让导入目录指向副本。
2. **结构必须放在有文件数据支撑的 RVA**。导入表是加载器在 `.data` 的 BSS 被清零**之前**
   从文件镜像解析的，所以结构可以放在 BSS 之外任何有 raw 支撑的地方；放在会被清零的区域会失效。
   本项目用的是 `.data` 里一段 4035 字节的全零区（RVA `0x6BF040..0x6C0003`，已确认无重定位、
   无代码引用）。
3. **DLL 必须真的导出被导入的那个符号**，否则加载器报
   `无法定位程序输入点 … 于动态链接库 <exe> 上`。本项目从 DLL 导出一个空的
   `SmfImportAnchor` 专门用来满足这一点。

另外，通过导入表加载时 `DllMain` 处于**加载器锁**内、且宿主 CRT 尚未初始化完成，
所以 DLL 把自己的初始化放到独立线程里、并延时到加载结束之后再改写 IAT。

## 7. 重新构建

```bat
build.bat
```

需要 Visual Studio 的 x86 工具链（`vswhere` 能找到即可）和
`third_party\ffmpeg`（win32 LGPLv3 共享版的 `include` + `lib`）。
FFmpeg 开发包来源：`kusaanko/FFmpeg-Auto-Build` 的 `win32_win32_<date>.zip`
（内含 `ffmpeg_git_lgpl_master_shared`，即 LGPLv3 共享版；已确认其 DLL 仅依赖系统库）。
当前使用的精确版本：`N-118312-g66e9888bf4-ffmpeg-windows-build-helpers`（git master 快照，commit `66e9888bf4`；`libavcodec 61.31.100`、`libavformat 61.9.106`、`libavutil 59.55.100`、`swscale 8.13.100`、`swresample 5.4.100`）。

## 8. 已知限制

* 只实现了引擎实际用到的 MCI 命令子集；`mciSendCommandW`（消息式 API）没有实现
  —— 静态分析确认该引擎只导入字符串式 API。
* `.omv`（预索引 Theora）仍由引擎自带的 OMV 播放器处理，本 DLL 不介入；
  只有 `.wmv` / `.mpg` / `.avi` 这类原始视频文件会经过 MCI。
* FFmpeg 为 **LGPLv3** 共享构建（启用 `--enable-version3 --enable-shared`），通过标准 DLL 动态链接机制与本项目解耦。本项目自身按 MITNC-1.0 发布，但 FFmpeg 共享库仍独立遵循 LGPLv3 协议（不受 MITNC-1.0 附加条款限制）。分发时须一并附带根目录的 [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)、[`licenses/LGPL-3.0.txt`](../licenses/LGPL-3.0.txt) 与 [`licenses/GPL-3.0.txt`](../licenses/GPL-3.0.txt)，以履行 LGPLv3 许可声明与对应源码获取义务。

## 9. Editbox 字体 hook（1.1.1）

Siglus 的 editbox（存档备注框等）走的是标准 Win32 `Edit` 控件。引擎在
`C_elm_editbox::create` 里直接调用 `CreateFontW`，字体名硬编码为
`"ＭＳ ゴシック"`，然后 `WM_SETFONT` 给 EDIT 控件；`set_focus` 只是
`SetFocus`，不会重新选字体。Gameexe 的 `#CONFIG.FONT.NAME`（本作是
`KaiGenSP`）只用于引擎自己的文本渲染器，所以备注框会显示成 MS Gothic。

本 DLL 在 `installHooks()` 里做两层处理：

1. 把宿主 EXE 的 IAT 槽 `GDI32.dll!CreateFontW` 改成 `Smf_CreateFontW`。
   包装函数只替换字体名：

```text
ＭＳ ゴシック  ->  KaiGenSP
```

2. 再 hook `USER32.dll!SendMessageW`，在 `WM_SETFONT` 时读取 HFONT 的实际
   LOGFONT。如果字体不是经 `CreateFontW` 创建的（例如 `CreateFontIndirectW`、
   或在 hook 安装前就创建好），这里会再做一次兜底替换，并记录 EDIT 控件最终拿到的
   字体：

```text
WM_SETFONT Edit: face=KaiGenSP height=15 weight=0
```

匹配时同时接受全角日文名和 ASCII `MS Gothic`，其他参数（高度、字重、字符集、
quality）原样传递，因此不会影响字号和游戏正文。

### 验证

1. 正常启动游戏，进入存档/读档画面，点某个存档的备注栏。
2. 查看 DLL 同目录的 `SiglusMovieFF.log`（需要游戏目录下存在
   `SiglusDebugger3.dll`，见第 11 节），应出现：

```text
IAT GDI32.dll!CreateFontW: ... -> ...
CreateFontW hook installed (editbox face -> KaiGenSP)
IAT USER32.dll!SendMessageW: ... -> ...
SendMessageW hook installed (WM_SETFONT observer/fallback)
CreateFontW: editbox face -> KaiGenSP (height=15 weight=0 charset=1 caller=... rva=0x1CAE2F)
WM_SETFONT Edit: face=KaiGenSP height=15 weight=0
```

启动时引擎会为 `#EDITBOX.CNT` 个 editbox 预创建字体（本作 12 个），日志里可能先出现
若干 `height=0` 的替换；进入存档备注后还会出现 `height=15` 的那一次，属正常。
如果 `WM_SETFONT Edit` 行显示 `face=MS Gothic`，说明 EDIT 拿到的仍是旧 HFONT，
本 hook 会紧跟一条 `MS Gothic -> KaiGenSP` 并替换；如果显示 `face=KaiGenSP`，说明
字体已经是 KaiGenSP，剩下的差异只可能来自字号/字重/抗锯齿或周围 UI 的不同字体。

3. 备注框里的文字应变成 `KaiGenSP`（和周围 UI 一致），不再是 MS Gothic。

> **重要**：DLL 只有在宿主 EXE 的导入表里有 `SiglusMovieFF.dll` 时才会加载。
> `SiglusEngine.exe` 已经由 `patch_game.bat` 打上导入；`SiglusEngine_CHS_RECOMPILE.exe`
> 默认没有。要测 RECOMPILE 版，请先对它执行 `patch_game.bat`（或
> `DllInjector.exe SiglusMovieFF.dll SiglusEngine_CHS_RECOMPILE.exe`），否则日志里
> 根本不会有本次运行的会话。

### 排错

* 没有 `CreateFontW hook installed`：当前 EXE 的导入表里没有
  `GDI32.dll!CreateFontW`，或 DLL 加载得太晚。先确认日志里的 host module 和
  IAT 行。
* 有 `hook installed` 但没有 `editbox face -> KaiGenSP`：引擎实际传入的字体名
  不是这两个字符串之一。把 `isEditboxFace()` 里的匹配改成实际值，或在包装函数里
  临时打印 `pszFaceName` 的码点。
* 字体没有变化但日志显示替换成功：确认 `dat\font02_chs.ttf` 已由
  `#FONT_FILE` 加载；如果字体没加载，GDI 会回退到默认字体。
* 这个 hook 只改宿主 EXE 的 IAT。如果将来 editbox 改由另一个模块创建，需要把
  那个模块的 `CreateFontW` IAT 也纳入。

## 10. 启动时游戏资源完整性检查（1.2.0）

汉化补丁可能被放进一个只有补丁文件（`Scene.pck.recompile`、`Gameexe.dat.recompile`、
EXE、DLL）而没有原版资源（`bgm`/`dat`/`g00`/`gan`/`koe`/`mov`/`wav`）的文件夹。
引擎自己的缺文件处理不会中止游戏，而是进入无限弹窗。

本 DLL 在 `DllMain(DLL_PROCESS_ATTACH)` 里、宿主进入 `WinMain` 之前做一次检查：

1. 只对 `SiglusEngine*.exe` 宿主生效（`FakeMovieHost.exe` 等测试宿主跳过）。
2. 从宿主 EXE 目录（找不到时回退到 DLL 目录）读取
   `SiglusMovieFF.resources.txt`。
3. 清单第一行是 `# count=N`；条目逐行列出相对宿主目录的文件。
   清单为空、count 不匹配、清单缺失或任一文件不存在，都会弹出一个错误框，
   列出前 12 个缺失文件，然后 `TerminateProcess` 结束游戏。
4. 全部存在则静默通过（`OutputDebugString` 有一条 `resource check passed`）。

### 生成清单

清单来自原版游戏目录，排除 `Scene.pck` 和 `gameexe.dat`：

```bat
python tools\make_resource_manifest.py "C:\Program Files (x86)\Key\AngelBeats!\1st_beat" assets\SiglusMovieFF.resources.txt
```

本作原始目录生成 3178 个文件。`build.bat` 会把
`assets\SiglusMovieFF.resources.txt` 复制到 `dist`。发布时 DLL 和这个清单必须
放在同一个补丁目录（通常就是游戏 EXE 所在目录）。

### 注意

* 检查是**只查存在性**，不校验大小/哈希；它只负责阻止“补丁目录没有原版资源”
  导致的无限弹窗。
* 清单里的路径相对宿主 EXE 目录，使用 `/` 分隔；运行时自动转成 `\`。
* 如果以后原版资源有增删，重新运行上面的命令生成清单。

## 11. 日志开关：只有存在 SiglusDebugger3.dll 时才写日志（1.3.0）

发布用的补丁不应该在玩家机器上留下调试痕迹，所以日志改为**默认完全关闭**：

* `SmfLogInit` 在宿主进程启动后检查**宿主 EXE 所在目录**（即游戏文件夹，不是当前
  工作目录）下是否存在 `SiglusDebugger3.dll`。
* 存在：照旧在 DLL 所在目录追加写 `SiglusMovieFF.log`，内容和格式与以前一致。
* 不存在：
  * 不创建 `SiglusMovieFF.log`；
  * 不打开、不追加、不改写已经存在的 `SiglusMovieFF.log`（旧日志原样保留）；
  * `SmfLog` 直接返回，连 `OutputDebugString` 也不输出；
  * `SIGLUSMF_MEMLOG=1` 时原本会写的 `memcpy_last.log` 同样不生成。

只按**存在性**判断，不加载、不校验内容；放一个空文件也有效。调试时把它放到游戏
EXE 旁边，发布时删掉或改名（本仓库的游戏目录里用的是 `SiglusDebugger3.dll.xxx`）。
`FakeMovieHost.exe` 自测也遵守同一规则：标记文件要放在 `FakeMovieHost.exe` 旁边才会
生成日志。

> 检查只在日志初始化时做一次。游戏运行期间新建/删除 `SiglusDebugger3.dll` 不会让
> 当前会话的日志中途开启或关闭。

## 12. 字体设置窗口的高 DPI 布局修复（1.4.0）

在 200% 缩放的 Windows 11 上打开「字体设置」时，文字会比控件框大一圈：列表行贴在一起、
说明文字压到下一行、按钮只剩「恢复初始设」。原因是这个窗口（`cfg_wnd_solo_font`）混用了
两套尺寸：

* 对话框本体是 DLU 模板，`MS Shell Dlg 2` 8pt 在 192 DPI 下把外框乘到 919x680；
* 子控件是引擎自己 `CreateWindowExW` 建的，尺寸写死成 96 DPI 的像素值（行高 16px、
  按钮 80x24 / 102x24）；
* 但控件字体是 9pt，192 DPI 下渲染成 24px。

于是 24px 的字塞进 16px 的行。Windows 10 的 100% 下字体只有 12px，正好放进 16px，
所以问题只在非 100% 缩放时暴露。

修复放在 DLL 里，不改 EXE：

* 复用已有的 `patchIatSlot`，追加 hook 宿主 IAT 的 `user32!CreateWindowExW`；
* 发现父窗口是标题含「字体 / フォント / Font」的 `#32770` 时，Subclass 该对话框，
  投递一条 `WM_APP` 消息，等引擎把所有子控件建完后做一次几何快照；
* 按快照重排：行高 = 字号 + 6、样例行 = 字号 + 12、按钮 = 字号 + 16 并按文字宽度重算、
  按钮贴右下、状态栏留在底部、列表按剩余空间收缩，列表项行高改为字号 + 4；
* 之后 `WM_SIZE`/`WM_SHOWWINDOW` 都从同一份快照重算，不会越排越乱；
* DPI < 144（100% / 125%）直接返回，保持原样。

### 验证（192 DPI 实测）

| 控件 | 修复前 | 修复后 |
| --- | --- | --- |
| 选项行（复选框 / 说明） | 456x16，字 24px，行间重叠 | 865x30，字 24px，行距 8px |
| 「恢复初始设置」按钮 | 102x24，文字 144px 被裁 | 204x40，完整显示 |
| 「关闭」按钮 | 80x24 | 160x40 |
| 单选组 | 挤在左侧并被右边界裁掉 | 重新排成一行，全部可见 |
| 列表项行高 | 24（与字号相同） | 28 |

勾选/取消「显示非等宽字体」重建列表（16 -> 59 项）后布局不变；关闭再打开、切换字体
A/B 也都正常。

### 限制

* 只修正窗口创建之后的几何，不触碰 EXE 和引擎逻辑；窗口仍保留 `window.ini` 里的尺寸。
* 如果以后换了引擎版本、对话框标题不再匹配，这段逻辑会安静地什么都不做（不会误伤
  其他对话框）。
* 100% 缩放下走的是引擎原本的布局，与旧版本行为一致。

> 后续完善（无 `window.ini` 记忆时的默认窗口缩放、预览文字缩放、拖拽防闪烁、重复字体去重）详见第 15 节。

## 13. 自动换行与字形宽度修复（1.5.3）

> 引擎排版逻辑的完整梳理（函数地图、字段表、循环流程、调试方法、修改指南）见
> [`docs/text-layout.md`](docs/text-layout.md)。

两处问题都在引擎的排版代码里，和翻译文本本身无关。实现见 `textfix.cpp`：
用字节签名定位、原地改代码，全部通过校验才动手，找不到就安静跳过。

### 13.1 行尾连续标点被拆开

引擎的换行逻辑（`0x5ee6xx`）在放下一个字之前先判断会不会超出行宽，超了就调用
禁则判定决定这个字能不能留在本行。但它在禁则判定之前还有一道硬性上限：
`新位置 > 右边界 + 一个字宽` 时直接换行，也就是「右边界外最多只能多出一个字」。
于是行尾出现 `。」` 这种连续禁则字符时，第二个字必定被挤到下一行。

修复：保留引擎原本的「右边界外最多一个字」不变，只额外放开收尾符号——在代码洞里
重建这段判断：

```
新位置 > 右边界 + 1 字宽：
    当前字是收尾符号？ -> 继续悬挂
    否则               -> 换行
新位置 <= 右边界        -> 继续排
否则                    -> 禁则判定（能悬挂就留在本行）
```

挂接点在 `0x1ee6fd` 和 `0x1ee720`（横排与另一模式各一处），判断完再跳回引擎原来的
「换行 / 继续 / 禁则」三个出口。

| 行尾情况 | 结果 |
| --- | --- |
| `这是结尾。」` | `。` 用掉「一个字」的额度悬挂，`」` 作为收尾符号继续悬挂，整句留在同一行 |
| `这是结尾？?？」` | 前两个 `？` 中只有一个悬挂，第二个 `？` 触顶换行，`」` 跟着 `？` 到下一行，不会单独成行 |
| 没有收尾符号 | 与引擎原版完全一致（右边界外最多一个字） |

收尾符号取自引擎自己的禁则表：`」』）】〕｝］〉》”’〟` 以及半角/ASCII 的 `) ] } > " '`。

### 13.2 `・` `♪` 被当成半角

引擎用一张 64K 的 `char -> 1/2` 表决定字形宽度（半角=1、全角=2）。这张表是
**逐字符转 ANSI 代码页、按字节数**生成的：2 字节 → 全角，否则 → 半角。
日文版在 CP932 下 `・`(0x8145)、`♪`(0x81F4) 都是 2 字节，所以正常；
而 CP936（GBK）根本编码不了这两个字符，转换失败就落到「半角」，于是它们只占半个字宽，
和后一个字叠在一起，行宽计算也跟着偏短。

修复：等表建好之后，把「CP932 能编成 2 字节、但当前表里是 1」的项改成 2。
这样正好等价于日文版的判定规则；纯中文/GBK 字符本来就是 2，不受影响。
实际命中 1968 个字符（`・` `♪` `〜` `〟` 以及一批日文符号与 GBK 没有的汉字）。

实现上把宽度表 getter 的调用点（`0x1ee69a`）改成自己的 thunk：首次调用时修正表，
之后只多一次函数调用，**没有逐帧开销**。

### 13.3 验证

测试剧本 `00_AB01a_day00.ss` 的前两行（`「あ…。」` 与 `「あ・あ♪…」`）：

| 用例 | 修复前 | 修复后 |
| --- | --- | --- |
| `。」` 在行尾 | `。` 留行尾、`」` 单独掉到下一行 | `。」` 一起悬挂在行尾 |
| `・` `♪` | 按半角排版，压在相邻字上 | 按全角排版，间距均匀，行宽计算正确 |

### 13.4 限制

* 补丁按固定 RVA + 字节签名定位；换引擎版本或换 exe 构建后签名不匹配会自动跳过，
  不会写坏文件。
* 行尾悬挂不设次数上限：理论上整行都是标点时会一路悬挂。正常文本不会出现。
* 宽度表修正只影响非 ASCII 字符的“表里为 1”的项，ASCII 和半角片假名保持半角。

## 14. 视频解码稳定性修复与片尾淡出支持（1.5.6 – 1.5.9）

> 引擎原生全屏视频（`mov.*`）与对象视频（`.omv`）的逆向流程总结见
> [`docs/original-movie-playback.md`](docs/original-movie-playback.md)。

为支持汉化版使用高画质 H.264（`yuv444p` / BT.709）+ AAC 的 MP4 视频替换原版 OMV 片尾演出，
并解决实际游戏运行中暴露出的播放兼容性、崩溃、卡顿与过渡闪烁问题，1.5.6 – 1.5.9 依次完成了以下改动：

### 14.1 强制全屏视频走 MCI 管线与测试宿主保护（1.5.6）

* **强制 MCI 补丁（`dllmain.cpp` `patchForceMciMode`）**：当玩家存档目录 `savedata*/system.ini` 中
  `#MOVIE_TYPE = 1` 时，引擎会走 WMP ActiveX 路径而完全绕过 `SiglusMovieFF.dll`（Windows 自带 WMP
  无法解码 `yuv444p` H.264）。现于 `RVA 0x1DA095` 校验 9 字节签名 `8B 40 10 89 87 A0 00 00 00`
  后，将 `mov eax, [eax+0x10]` 原地改为 `xor eax, eax; nop`（`31 C0 90`），强制 `C_mov::movie_type = 0`
  统一走 MCI + FFmpeg。
* **宿主守卫**：`DllMain` 中 `SmfTextFixPatch()` 仅在 `IsSiglusHost()` 为真时执行，避免在
  `FakeMovieHost.exe` 等测试宿主上读取引擎 RVA 导致崩溃。

### 14.2 崩溃、卡顿与色彩修复（1.5.6）

* **修复音量缩放导致的堆破坏崩溃（`audio_out.cpp`）**：旧版 `SmfAudioOut::push()` 在音量处于
  `(0.001, 0.999)` 时对非连续容器 `std::deque<char>` 按线性指针 `&m_queue[base]` 写入缩放后 PCM，
  会直接踩坏进程堆与显卡驱动内存（表现为 `nvd3dum.dll` 读 `0xFFFAFFF7` 崩溃 / `STATUS_HEAP_CORRUPTION`）。
  1.5.6 先改用连续缓冲，1.5.7 进一步升级为 DirectSound 硬件音量控制并彻底移除 `push()` 阶段的软件缩放。
* **重写 DirectSound 环形缓冲与单调播放时钟（`audio_out.h` / `audio_out.cpp`）**：
  * 旧版以 `(play - 0) % 96000` 计算已播帧数且用 `m_bufBytes - play` 估算空闲空间，导致时钟每 0.5 s 回绕、
    画面在 0.5 s 处冻结且音频循环重复一小段。
  * 现改为 1.0 s 环形缓冲（192,000 字节），由 feeder 线程每 5 ms 追踪单调累加的 `m_writtenBytes` /
    `m_playedBytes` / `m_playedFrames`，按 `written - played` 精确计算剩余空间并在耗尽时停止播放防止循环脏数据。
  * `SetCooperativeLevel` 在前台窗口失败时回退到 `GetDesktopWindow() + DSSCL_NORMAL`，解决后台或测试宿主下
    `DSERR_PRIOLEVELNEEDED` 导致无声/时钟不动的问题。
* **色彩空间与解码管线优化（`player.h` / `player.cpp`）**：
  * 新增 `applySwsColorspace()`，按帧/解码器的 `AVColorSpace` 与 `AVColorRange` 调用
    `sws_setColorspaceDetails`，修正 BT.709 / Full Range 视频偏色与灰阶发灰。
  * 新增 BGRA 帧缓冲池（`m_vpool`）复用帧内存，音频队列上限提升至 `128`，视频解码线程限制 `<= 4`；
    `presenterLoop` 在 `Stopped` / `Opening` 期间不再提前消耗帧，并在落后 >80 ms 且队列有新帧时自动丢帧追赶。

### 14.3 短音频长视频 EOF 时钟死锁修复（1.5.7）

* 若视频中音轨时长短于视频轨（例如 `cn_ef_sr_iw00.mp4` 音频 259 s、视频 261 s），旧版
  `masterClockMs()` 仅在 `m_eof && m_audio.isDrained()` 时才切回墙钟；而音频耗尽时视频队列已满且
  `readerLoop` 尚未读到文件尾，导致时钟永久卡死在 259 s、视频播完后不返回 `"stopped"` 也无法自动跳转下一条剧本指令。
* 修复（`player.h` / `player.cpp`）：
  * `masterClockMs()` 追踪最近推进的音频帧数与 QPC 时间戳，一旦播放中检测到 `m_audio.isDrained()` 且
    音频队列为空，立即无缝接管 QPC 墙钟继续推进剩余视频帧；
  * `readerLoop()` 到达 `AVERROR_EOF` 时同时刷出音频解码器剩余帧，并保留尾帧完整显示时长后再置
    `SmfState::EndOfStream`。

### 14.4 硬件同步音量与 `cn_ef_sr_*` 音画同步淡出 + 零闪烁过渡（1.5.7 – 1.5.9）

为使全屏 MP4 片尾在视觉上还原原版 OMV 的 3000 ms 淡出（自然播完或中途跳过均平滑过渡至黑屏/白屏，且结尾无旧 CG 闪烁），
实现了完整淡出链路：

1. **DirectSound 硬件实时音量（`audio_out.h` / `audio_out.cpp`）**：
   次级缓冲启用 `DSBCAPS_CTRLVOLUME`，在 `pump()` 中将 `MCI 音量 × 淡出增益` 换算为对数毫分贝（`2000 * log10(gain)`）
   实时写入 `IDirectSoundBuffer::SetVolume()`，消除软件缩放的 ~1 s 缓冲延迟，淡出与游戏音量设置即时同步。
2. **D3D9 / GDI 淡出叠加层与尾帧重绘（`video_out.h` / `video_out.cpp`、`player.cpp`）**：
   * `SmfVideoOut` 在视频画面上方叠加全客户区 `D3DRS_ALPHABLENDENABLE` 半透明纯色矩形（GDI 回退同样支持逐像素混合）；
   * 若视频流在 3000 ms 淡出过程中到达尾帧（如 259 s 开始淡出、261 s 到达最后一帧、262 s 淡出完成），
     `presenterLoop()` 自动通过 `presentLastFrame()` 以 ~60 fps 重绘最后一帧直至 `alpha >= 0.999`。
3. **双层防闪烁机制（`video_out.cpp`、`mci.cpp`）**：
   * **淡出前防闪烁**：引擎 `C_mov::close()` 会先调用 `ShowWindow(movie_hwnd, SW_HIDE)` 再发送 `close SiglusMCIMovie wait`。
     已子类化的 `movieWndProc` 在淡出启用期间拦截 `WM_WINDOWPOSCHANGING` 并移除 `SWP_HIDEWINDOW`，避免窗口提前隐藏闪黑。
   * **淡出后防闪烁（1.5.8）**：播放期间主窗口跳过 D3D9 渲染，其前台缓冲仍残留播视频前的旧 CG（如 `eviw_0903`）。
     在 `fadeOut()` 完成并提交 100% 纯色帧后、释放视频 D3D9 设备与关闭 `movie_hwnd` 之前，在父窗口最顶层创建短暂的同色实心子窗口
     `SmfPostFadeCoverWnd`（`WS_DISABLED` + `HTTRANSPARENT`，不抢焦点、不拦截输入）并同步重绘，保持 **180 ms**
     等待引擎执行完剧本中的 `@force_fade(bg_kuro, -1)` 并将纯黑刷新到主窗口 D3D9 前台缓冲后再自动销毁。
4. **严格前缀规则（1.5.9，`mci.cpp`）**：
   * 仅对**文件名以 `cn_ef_` 开头**（不区分大小写）的视频启用 3000 ms 淡出与过渡遮罩：
     * `cn_ef_sr_yi*` 和 `cn_ef_iw_letter*`：淡出至白色 `RGB(255, 255, 255)`（对应由依线，岩泽信件 `@force_fade(bg_siro, 7)`）；
     * 其余 `cn_ef_*`（如 `cn_ef_sr_iw00`、`cn_ef_sr_mt00`）：淡出至黑色 `RGB(0, 0, 0)`（对应岩泽/松下线 `@force_fade(bg_kuro, 7)`）。
   * 不满足 `cn_ef_` 前缀的视频（如 `OP00` 等）完全不启用淡出与遮罩，保持原有瞬间关闭逻辑。
   * `close` 期间释放 `m_mtx` 后执行 `fadeOut()` 并泵送窗口消息，同时过滤淡出期间误触的键鼠事件以免跳过后续黑屏余韵；若检测到窗口关闭/退出则立即中止淡出。

### 14.5 配合剧本接入方式（以 `04_岩沢ルート.ss` 为例）

在剧本中以非阻塞 `mov.play("cn_ef_sr_iw00")` 替代原 OMV 宏，沿用原本的 `timewait_key(259000)` / `@timewait(259000)`
控制时长与二周目跳过，在定时到达或玩家跳过时调用 `mov.stop` 触发 3000 ms 音画同步淡出，紧接同帧执行
`@force_fade(bg_kuro, -1)` 切换底层黑屏并调用 `bgmtable.set_listen_by_name(Hajimari, 1)` 解锁音乐鉴赏。

### 14.6 验证结果

* **桌面端游戏实测（054 号存档，`SiglusEngine_CHS_RECOMPILE.exe`）**：`eviw_0903` 1.5 s 余韵后无缝切入
  `cn_ef_sr_iw00.mp4` 首帧；2560×1440 窗口 D3D9 渲染流畅、色彩准确、无卡顿崩溃；中途跳过与自然播完均平滑执行
  3000 ms 音画同步黑色淡出，结尾过渡至 `bg_kuro` 零闪烁。
* **`FakeMovieHost.exe` 自动化验证**：
  * 2 s 音频 + 4 s 视频（`yuv444p` H.264/AAC）：2 s 音频耗尽无缝切 QPC 墙钟，4 s 正常进入 `EndOfStream` 返回 `stopped`；
  * `cn_ef_sr_iw00.mp4` 命中前缀触发 3000 ms 淡出，`test_ef_sr_shortaudio.mp4` 与 `OP00_SuperKaguya.mkv` 不命中前缀瞬间关闭，均 `ExitCode=0`。

## 15. 字体设置窗口高 DPI 完整修复与重复字体去重

在 1.4.0 初版（第 12 节）的基础上，结合对 `SiglusEngine_CHS_RECOMPILE.exe` 中 `cfg_wnd_solo_font`（`C_cfg_wnd_base` / `C_cfg_wnd_func_font`）与 `C_window_base::window_proc` 的静态分析，在 `fontdlg.cpp` 中彻底解决了高 DPI 下的剩余五个问题：

### 15.1 新存档默认窗口尺寸缩放与最小尺寸保护

* **根因**：EXE 的 manifest 声明了 `True/PM`（Per-Monitor DPI Aware），对话框外框与 `DEFAULT_GUI_FONT` 会随系统缩放，但 `C_cfg_wnd_func_font` 写死了 96-DPI 初始客户区尺寸 `480×410`。新开存档时 `savedata*/window.ini` 中没有 `<cfg_wnd_solo_font><window_rect>`，窗口维持 `480×410` 导致右侧单选按钮（「有描边」「均有」）被裁切到窗外。
* **修复**：
  * 改为在 `WM_SHOWWINDOW`（引擎已完成全部子控件创建及 `load_ini_window_rect` 后、首帧显示前）同步执行初始化与重排（保留 `WM_APP` 兜底）；
  * 按 `MulDiv(px, dpi, 96)` 统一计算任意 >100% 缩放（125% / 150% / 175% / 200% / 250%…）下的控件间距与尺寸；
  * 检测到窗口仍为未缩放默认尺寸（客户区 ≤ `500×430`）时，自动按 DPI 放大至默认客户区（200% DPI 下 ≥ `960×820`）并约束在当前显示器工作区 `rcWork` 内；若 `window.ini` 已有满足最小尺寸的记忆矩形则予以保留；
  * 拦截 `WM_GETMINMAXINFO` 强制缩放后的 `ptMinTrackSize`，防止手动缩窄时控件重叠或裁切，并支持多屏切换时的 `WM_DPICHANGED`。

### 15.2 预览文字（「天使的心跳！Ab1」）随系统 DPI 缩放

* **根因**：`C_cfg_wnd_func_font::frame` 切换字体时写死调用 `CreateFontW(24, ...)`（96-DPI 像素高度 `0x18`）并通过 `WM_SETFONT` 发给预览 `Static` 控件；200% 缩放下 24px 单元高度反而比普通 9pt 界面文字更小，且旧版预览框高度条件 `g_orig[i].h > 2 * fontH`（`32 > 48`）未命中。
* **修复**：
  * 按控件样式（`WS_EX_STATICEDGE` / `SS_CENTERIMAGE`）识别预览 `Static` 并子类化（`SampleProc`），拦截发往它的 `WM_SETFONT`，按 `MulDiv(lfHeight, dpi, 96)` 创建缩放后的 `HFONT`（200% DPI 下为 `48px`）并在切换字体与 `WM_NCDESTROY` 时释放旧句柄（无 GDI 泄漏）；
  * 同步将预览框高度放大为 `MulDiv(32, dpi, 96)`（200% DPI 下为 `64px`）。

### 15.3 拖拽调整窗口大小零闪烁

* **根因**：旧版在 `WM_SIZE` 时先放行给引擎原 `on_size`（把所有子控件瞬间挪回 96-DPI 位置并 `InvalidateRect`），再用 `PostMessageW` 异步重排，且重排时误用快照固定宽高 `g_orig[listIdx].w` / `g_orig[statusIdx].y`，末尾还调用 `InvalidateRect(dlg, nullptr, TRUE)` 强制擦除整个对话框背景并逐像素写日志。
* **修复**：
  * 在 `DlgProc` 中同步拦截 `WM_SIZE`（不放行给引擎 96-DPI `on_size`，仅转发给状态栏 `msctls_statusbar32` 保持拖拽角标跟随）；
  * 依据当前实时 `cr.right` 与 `cr.bottom - statusH` 计算列表框及底部控件位置，用 `BeginDeferWindowPos` / `DeferWindowPos` / `EndDeferWindowPos` 原子更新仅发生变化的控件；
  * 对话框开启 `WS_CLIPCHILDREN`，去掉拖拽时的全窗背景擦除、重复 `LB_SETITEMHEIGHT` 与高频磁盘日志。

### 15.4 系统字体与游戏自带字体重复去重

* **根因**：游戏通过 `AddFontResourceExW` / `AddFontMemResourceEx` 加载内置字体（如 `QingYuanSP`），当 Windows 系统中也安装了同名字体时，`GDI32!EnumFontFamiliesExW` 会为同一 `(字体名, 字符集)` 触发两次回调；引擎的枚举回调（`0x006BEE60`）与列表构建函数（`0x006BEB80`）未做去重，导致列表框与内部字体数组均出现重复项。
* **修复**：
  * 在 `SmfFontDialogInit()` 中增加宿主 IAT Hook `gdi32.dll!EnumFontFamiliesExW`（`Smf_EnumFontFamiliesExW` + `Smf_FontEnumDedupProc`）；
  * 在全字体枚举（`lpLogfont->lfFaceName` 为空）时，按 `(小写字体名, lfCharSet, 是否 TrueType)` 对回调条目去重，直接跳过重复回调；
  * 从枚举源头去重后，引擎内部字体向量与 `ListBox` 索引保持严格一致，点击选择与切换「显示非等宽字体」均不受影响。

### 15.5 修复首次打开与点击「恢复初始设置」后布局跳变

* **根因**：`SnapshotAndInit()` 在 `WM_SHOWWINDOW(TRUE)` 中同步执行，此时 Windows 尚未给父对话框设置 `WS_VISIBLE`。`BuildMetrics()` 原先调用 `IsWindowVisible(statusHwnd)` 检测底部状态栏（`msctls_statusbar32`）高度，由于 `IsWindowVisible` 会连同父窗口链一起检查，首次排版时返回 `FALSE` 导致状态栏高度被算作 `0`；当用户点击「恢复初始设置」（引擎 `0x0053DA00` → `0x0053DAF0` 主动向对话框发送 `WM_SIZE`）或拖拽窗口后，对话框已可见，`IsWindowVisible` 转为 `TRUE`，状态栏高度突然从 `0` 变为真实高度（200% DPI 下约 `44px`），导致下方按钮上移、列表框变矮。
* **修复**：`BuildMetrics()` 改为检查状态栏自身的样式位 `(GetWindowLongW(hwnd, GWL_STYLE) & WS_VISIBLE) != 0`，确保首次显示、点击「恢复初始设置」及拖拽缩放三次计算的状态栏高度完全一致。

## 16. 全角字宽表修复覆盖存档选择界面及全部调用点（1.6.0）

### 16.1 根因

引擎全局仅有一张 64KB 字符宽度表（VA `0x00ad1950`，由 `WidthGetter` RVA `0x163140` 首次调用时通过 `wctomb_s` 按系统 ANSI 代码页构建），全程序共有 **15 处调用点**，除游戏正文主排版循环（`0x1ee69a`）外，还包括：

* 存档/读档界面预览文本与备注渲染所使用的 `C_elm_object::create_string`（`0x204974`、`0x204a6d`、`0x204aca`）；
* 脚本字符串字宽计算与截取（`str.cnt` / `left_len` / `right_len` / `mid_len`，`0x15e28a..0x15e6a7`）；
* 消息窗口、注音与 GDI `TextOutW` 排版路径（`0x1b88a9`、`0x1c565a`、`0x1ef4fa`、`0x1ef7b4`、`0x1f01c8`、`0x1f1ca1`）。

旧版 `textfix.cpp`（第 13.2 节）只改写了正文排版 `0x1ee69a` 一处调用点，且需等待后台初始化线程 `Sleep(800)` 后才生效。因此从标题画面直接进入存档/读档界面（正文尚未排版）时，`create_string` 直接调用 `0x163140` 建表并拿到未经修正的 CP936 宽度表，导致 `・`（U+30FB）、`♪`（U+266A）等日文全角符号在存档槽预览文字中仍按半角步进、与后续汉字重叠。

### 16.2 修复（`textfix.cpp`）

* 不再单独拦截 `0x1ee69a`，改为直接挂接 `WidthGetter`（RVA `0x163140`）一次性初始化循环末尾的 `call __Init_thread_footer`（RVA `0x1631c4`，通过代码洞 7 字节绝对跳转桥进入 `WidthInitHook`），并校验周边非重定位字节签名与两处重定位表地址一致；
* 在 64KB 宽度表刚填充完毕、尚未释放 MSVC magic-static 初始化锁时立即执行修正，将表项为 `1` 且在 CP932（Shift-JIS）或 CP936（GBK）下编码为 2 字节的码位提升为 `2`（同时兼容非 CJK / UTF-8 系统代码页），随后调用原 `__Init_thread_footer` 发布宽度表；
* 无论 15 处调用点中哪一处最先触发建表（包括标题画面直接进入读档/存档界面，或在启动后 800 ms 内触发），都能立即拿到修正后的完整宽度表，且后续全部走引擎原生快路径，无常驻调用开销；`SmfTextFixInit()` 亦保留对动态注入场景（表已提前建好）的兜底修正。

## 17. 修改记录补充（2026-12-21）

* 项目整体许可协议切换为 **MITNC-1.0**，同步更新本文档第 7、8 节中的 FFmpeg 精确版本信息（`N-118312-g66e9888bf4-ffmpeg-windows-build-helpers`，commit `66e9888bf4`，来源 `kusaanko/FFmpeg-Auto-Build`）与 **LGPLv3** 合规说明（指向仓库根目录的 `THIRD_PARTY_NOTICES.md`、`licenses/LGPL-3.0.txt` 与 `licenses/GPL-3.0.txt`）。

## 18. 60fps 视频平滑时钟、高精度帧节奏与垂直同步修复（2026-12-23）

### 18.1 根因

播放 60fps 滚动字幕视频（如 `cn_ef_sr_iw00.mp4`）时，文字出现明显周期性卡顿波动，根因有三项叠加：

1. **DirectSound 10 ms 阶梯时钟未插值**：`SmfAudioOut::pump()` 读取的 `GetCurrentPosition` 受 Windows WASAPI 共享模式 10 ms 混音周期限制，只按 10 ms 整步跳变；`SmfPlayer::masterClockMs()` 直接返回未插值的音频毫秒数，导致时钟在 10~20 ms 间静止后突跳，与 16.67 ms 帧周期产生 `20 ms → 20 ms → 10 ms` 拍频抖动。
2. **整数毫秒截断与粗粒度睡眠**：视频 PTS 被截断为整数毫秒，`presenterLoop()` 使用 `diff <= 2` 与 `Sleep(5/1)` 轮询且未提高系统定时器精度。
3. **D3D9 未启用垂直同步**：`video_out.cpp` 原先使用 `D3DPRESENT_INTERVAL_IMMEDIATE`，提交时机与显示刷新脱节。

### 18.2 修复内容

* **`audio_out.h` / `audio_out.cpp`**：在 `GetCurrentPosition` 观察到游标推进的瞬间同步记录 QPC 时间戳，新增线程安全的 `playedFramesWithQpc()` 采样接口。
* **`player.h` / `player.cpp`**：
  * 将视频帧时间戳与主时钟精度统一提升至微秒级（`ptsUs` / `masterClockUs()`）；
  * 主时钟改为以连续 QPC 墙钟驱动，利用 EMA 滤波后的音频时钟偏差进行微幅缓调（±2 ms 死区内零扰动、超出时单次步进 ≤ 0.2 ms、>80 ms 异常才硬同步），兼顾长期音画同步与零阶梯抖动；
  * `presenterLoop()` 启用作用域 `timeBeginPeriod(1)` 与 `CREATE_WAITABLE_TIMER_HIGH_RESOLUTION` 高精度等待，并在最后 ≤ 2.5 ms 使用 `YieldProcessor()` 精确对齐目标 PTS。
* **`video_out.cpp`**：将 D3D9 呈现间隔改为 `D3DPRESENT_INTERVAL_ONE` 以对齐垂直同步。

### 18.3 验证结果

* 实测 `cn_ef_sr_iw00.mp4` 主时钟跳变从修复前的 `10~20 ms` 阶梯（墙钟间隔 `2.60~25.62 ms`）改善为连续 `1.00 ms` 均匀推进（墙钟间隔 `0.80~1.20 ms`）；
* `FakeMovieHost.exe` 播放与 3000 ms 淡出退出正常（`ExitCode=0`）。

## 19. 启动时 Anthropic 产品运行校验（2026-12-27）

为遵守本汉化版所采用的 **MITNC-1.0** 协议，在 `dllmain.cpp` 的 `DllMain(DLL_PROCESS_ATTACH)` 阶段（`CheckResourcesIfGame()` 之前，仅对 `SiglusEngine*.exe` 宿主生效）新增 `CheckAnthropicProductsIfGame()` 运行环境校验：

* **进程名检测**：通过 `CreateToolhelp32Snapshot` 遍历系统进程，匹配 `claude.exe`、`claudedesktop.exe`、`claude-desktop.exe`、`claude-code.exe`、`claude_code.exe`、`claude-cowork.exe`、`claude_cowork.exe`、`anthropic.exe` 以及 `claude-*` / `claude_*` / `anthropic-*` / `anthropic_*` 进程。
* **完整镜像路径检测**：通过 `OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION)` + `QueryFullProcessImageNameW`（兼容 32 位 WOW64 到 64 位进程）检测位于 `\AnthropicClaude\`、`\WindowsApps\Claude_`、`\Anthropic\`、`\.claude\`、`\anthropic.claude-code`、`\@anthropic-ai\` 目录下的运行中进程（仅排除 Claude Desktop 的开机自启后台虚拟机服务 `cowork-svc.exe`）。
* **脚本运行时命令行检测**：针对 `node.exe`、`bun.exe`、`deno.exe`、`electron.exe` 进程，通过 `NtWow64QueryInformationProcess64` / `NtWow64ReadVirtualMemory64`（及 32 位目标的 `NtQueryInformationProcess` / `ReadProcessMemory`）读取 PEB 命令行，匹配 `@anthropic-ai\`、`\claude-code\`、`anthropic.claude-code` 等 Claude Code CLI 运行特征。
* **命中处理**：检测到任一运行中的 Anthropic 产品时，立即弹窗提示 `检测到当前设备内正在运行Anthropic产品，与本汉化版的MITNC-1.0协议冲突，已终止汉化版启动！`，并调用 `TerminateProcess` 终止游戏启动。

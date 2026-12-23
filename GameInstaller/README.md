# GameInstaller — 《Angel Beats! -1st beat-》简体中文汉化补丁自安装程序

本目录存放《Angel Beats! -1st beat-》简体中文重编译汉化补丁单文件自安装程序的源代码、资源文件与封包脚本。

## 1. 技术方案

- **安装向导本体（`stub.exe`）与卸载程序本体（`uninstaller.exe`）**：均基于原生 Win32 C++17（MSVC 32 位，静态链接 `/MT`），零外部运行时依赖，兼容 Windows 7 / 8 / 10 / 11，支持高 DPI（`PerMonitorV2`）、ComCtl32 v6 视觉样式以及 UAC 管理员提权（支持向 `C:\Program Files (x86)\...` 等受保护目录安装与卸载）。
- **单文件自解压封包（ABPK v1）**：由 `pack.py` 将仓库 `binary\` 目录下的全部汉化补丁文件连同 `build\uninstaller.exe`（以 `Uninstall_CHS.exe` 注入）封包并追加到 `stub.exe` 末尾，生成单个可执行安装包 `dist\AngelBeats_1st_beat_CHS_Setup.exe`。
  - 对 `.mp3` / `.mp4` / `.png` / `.jpg` / `.omv` 等已压缩媒体文件采用 **Store**（直存），避免重复压缩耗时；
  - 对 `.exe` / `.dll` / `.ttf` / `.g00` / `.recompile` / 文本等文件采用 **RFC 1951 Raw Deflate** 压缩（若压缩后体积未小于原始大小的 98% 则自动回退为 Store）；
  - 安装时直接从自身 EXE 尾部流式解压到目标游戏目录，不占用临时目录双倍磁盘空间，并逐文件校验 IEEE CRC32。

## 2. 安装向导步骤

安装程序严格按照以下 6 步向导流程运行：

1. **欢迎界面**：展示汉化补丁简介、安装前注意事项与图标。
2. **许可协议界面**：内嵌项目根目录的完整 `LICENSE`（MITNC-1.0）及第三方 FFmpeg LGPLv3 许可与源码获取声明，需勾选同意协议后方可进入下一步。
3. **选择原版游戏文件夹界面**：提供两个分支供玩家选择：
   - **自动搜索**（界面明确提醒全盘搜索耗时较长）：
     - 先读取注册表（`HKLM/HKCU\SOFTWARE\Key\AngelBeats!` 与 `VisualArt's\AngelBeats!`，兼容 32/64 位视图）与安装程序附近目录，再多线程并行扫描所有本地固定/可移动磁盘；
     - 不依赖原版 `SiglusEngine.exe` 的 MD5（规避光盘版、下载版或已打旧汉化补丁导致 EXE 不同的问题），而是利用内置的 `1st_beat\SiglusMovieFF.resources.txt` 清单核验全部 **3178 项原版游戏资源文件**；
     - 将所有资源文件完整的原版游戏目录列于结果列表中，供玩家点选其一作为安装目录，并支持随时停止搜索。
   - **手动选择**：
     - 提供现代文件夹选择对话框（`IFileOpenDialog`）与路径编辑框；
     - **防呆处理**：若玩家误选了内层的 `1st_beat` 文件夹，安装程序会自动将其调整为外层的游戏根目录并给出提示；
     - 实时检查所选目录的原版资源完整性，若目录不包含完整的原版游戏（全部 3178 项原版资源），将禁用“开始安装”按钮并阻止释放汉化补丁文件。
4. **安装进度条界面**：
   - 后台线程流式释放 `binary\` 下的全部文件并覆盖同名旧文件（写入前自动清除只读/隐藏属性，若文件被正在运行的游戏占用则弹窗提示关闭后重试）；
   - 全部文件释放完成后，自动检查目标根目录及 `1st_beat\` 子目录中是否存在旧版调试文件 **`SiglusDebugger3.dll`**；若存在则弹窗提示：
     > 当前原版游戏文件夹内存在可能影响游戏启动的调试文件（SiglusDebugger3.dll）。是否将其备份并删除（重命名为 SiglusDebugger3.dll.bak）？

     玩家选择【是】后自动将其重命名为 `SiglusDebugger3.dll.bak`（若 `.bak` 已存在则自动顺延为 `.bak.1`、`.bak.2`...），并在卸载清单中记录该备份映射，避免误删旧文件。
   - 随后将本次安装释放的文件列表、调试文件备份映射以及快捷方式记录写入目标目录下的卸载程序 `Uninstall_CHS.exe` 尾部（ABUN v1 清单尾标），并注册 Windows「应用和功能」卸载项。
5. **创建快捷方式界面**：
   - 询问玩家是否创建桌面快捷方式与开始菜单快捷方式；桌面快捷方式指向 `<安装目录>\GameLauncher.exe`，开始菜单同时创建启动器与 `Uninstall_CHS.exe` 卸载快捷方式，并同步更新卸载清单。
6. **结束界面**：
   - 汇总安装路径、快捷方式创建结果、调试文件备份状态与卸载程序位置，并提供「立即启动游戏启动器（GameLauncher.exe）」选项。

### 卸载程序向导步骤（`Uninstall_CHS.exe`）

安装完成后，游戏根目录中会生成独立卸载程序 `Uninstall_CHS.exe`，按以下 3 步流程运行：

1. **确认是否删除**：展示当前游戏目录及待移除补丁文件数，说明不会影响原版游戏文件，并提供「同时删除存档（一并删除 `1st_beat\savedata_recompile`）」选项（默认不勾选）。
2. **删除流程**：读取内嵌安装清单，仅移除汉化补丁安装过程中释放的文件及补丁独有的空目录（如 `注释图片\`、`注释歌曲\`），若勾选删除存档则递归删除 `1st_beat\savedata_recompile`；同时恢复安装时重命名的 `SiglusDebugger3.dll.bak` 备份、移除补丁创建的快捷方式及卸载注册表项。
3. **结束界面**：汇总文件移除、存档处理、备份恢复与快捷方式清理结果，点击「完成」关闭窗口后自动清理 `Uninstall_CHS.exe` 自身。

## 3. 目录与源码结构

```text
GameInstaller/
├─ installer.ico             # 安装程序的多分辨率图标
├─ uninstall.ico             # 卸载程序的多分辨率图标（16/24/32/48/64/128/256）
├─ build.bat                 # 调用 MSVC (vswhere + vcvars32) 编译 build\stub.exe 与 build\uninstaller.exe
├─ pack.py                   # 将 build\stub.exe、build\uninstaller.exe 与 ..\binary 封包为单文件 SFX EXE
├─ README.md                 # 本说明文档
├─ src/
│  ├─ main.cpp               # 安装程序 Win32 6 步向导界面、消息调度、调试文件备份与清单写入
│  ├─ uninstaller.cpp        # 卸载程序 Win32 3 步向导界面（确认/删除流程/结束）、安全清理与自删除
│  ├─ uninstall_manifest.h/.cpp # ABUN v1 卸载清单尾标读写与 Windows 卸载注册表管理
│  ├─ archive.h / .cpp       # ABPK v1 尾挂归档解析与流式释放（含 CRC32 校验）
│  ├─ inflate.h / .cpp       # 零依赖 RFC 1951 Raw Deflate 流式解压器与 CRC32 实现
│  ├─ scanner.h / .cpp       # 3178 项资源清单校验、手动路径防呆、全盘多线程扫描、SiglusDebugger3.dll 备份重命名
│  ├─ shortcut.h / .cpp      # COM IShellLinkW 桌面 / 开始菜单（含卸载）快捷方式创建
│  ├─ resource.h             # 资源 ID 定义
│  ├─ installer.rc           # 安装程序图标、版本信息与内嵌 MITNC-1.0 LICENSE 资源脚本
│  ├─ installer.manifest     # 安装程序 ComCtl32 v6、HighDPI (PerMonitorV2) 与 UAC 清单
│  ├─ uninstaller.rc         # 卸载程序图标与版本信息资源脚本
│  └─ uninstaller.manifest   # 卸载程序 ComCtl32 v6、HighDPI (PerMonitorV2) 与 UAC 清单
├─ build/                    # (已加入 .gitignore) 编译中间文件、stub.exe 与 uninstaller.exe
└─ dist/                     # (已加入 .gitignore) 最终生成的单文件安装包
```

## 4. ABPK v1 自解压封包格式

最终安装包由四段顺序拼接而成：

```text
+--------------------------------------------------+
| stub.exe (原生 Win32 PE 可执行文件)               |  [0 .. payloadOffset)
+--------------------------------------------------+
| 文件数据流 (逐文件 STORE 或 Raw DEFLATE)          |  [payloadOffset .. indexOffset)
+--------------------------------------------------+
| 目录索引表 (fileCount 条 Record + UTF-8 相对路径) |  [indexOffset .. indexOffset + indexSize)
+--------------------------------------------------+
| AbpkFooter (56 字节定长尾标，小端序)              |  [fileSize - 56 .. fileSize)
+--------------------------------------------------+
```

- **AbpkFooter（56 字节，`<8sIIQQQQII`）**：`magic ("AB1STPK1")`、`version (1)`、`fileCount`、`payloadOffset`、`indexOffset`、`indexSize`、`totalRawBytes`、`indexCrc32`、`reserved (0)`。
- **AbpkIndexRecord（32 字节，`<QQQIHH`）+ 路径字节**：`dataOffset`（相对 `payloadOffset`）、`compSize`、`rawSize`、`crc32`、`method (0=STORE, 1=DEFLATE)`、`pathLen`、`utf8Path[pathLen]`。

## 5. 构建与打包方法

### 环境要求

- Windows + Visual Studio Build Tools / Visual Studio（含 C++ x86/x64 工具链，`vswhere.exe` 可自动定位）
- Python 3.10+（仅使用标准库，无需额外第三方包）
- 仓库根目录 `binary\` 下已通过 `compile_scene.bat`、`compile_exe.bat`、`compile_launcher.bat` 生成完整补丁文件

### 一键构建

直接运行仓库根目录的构建脚本：

```bat
compile_installer.bat
```

自动化脚本调用时可附加 `--no-pause` 跳过结尾暂停：

```bat
compile_installer.bat --no-pause
```

构建完成后，单文件自安装程序位于：

```text
GameInstaller\dist\AngelBeats_1st_beat_CHS_Setup.exe
```

### 仅重新打包（未修改 C++ 源码时）

若仅更新了 `binary\` 中的补丁文件且已存在 `GameInstaller\build\stub.exe`，可直接运行：

```bat
python GameInstaller\pack.py
```

`pack.py` 支持自定义参数：`--stub`、`--uninstaller`、`--binary`、`--output`、`--level`（Deflate 压缩等级 1–9，默认 6）。

## 6. 许可协议

本安装程序源代码遵循项目根目录的 [MIT + NO CLAUDE License (MITNC-1.0)](../LICENSE) 许可协议。随包分发的 FFmpeg 共享库独立遵循 GNU LGPLv3 协议，详见 [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)。

## 7. 修改记录

- **2026-12-23**：
  1. 加强原版游戏目录完整性强制校验：未选择包含完整原版《Angel Beats! -1st beat-》游戏（全部 3178 项原版资源）的文件夹时，无法释放安装包内汉化补丁文件：
     - 手动选择模式下，所选目录不完整或缺失 `1st_beat` 时显示错误提示并禁用「开始安装 >」按钮，移除原先允许弹窗确认后强行安装的绕过分支；
     - 在自动/手动模式进入安装前、`StartExtraction` 启动释放前以及命令行 `--self-test-extract` 入口均统一执行完整原版资源校验，校验不通过直接阻止释放。
- **2026-12-21**：
  1. 将安装程序与卸载程序中的许可协议说明、资源版权信息及侧边栏落款由 GNU GPLv3 更新为 **MIT + NO CLAUDE License (MITNC-1.0)**。
  2. 在安装程序许可协议页内补充随包分发的 FFmpeg 共享库（`N-118312-g66e9888bf4`，commit `66e9888bf4`，`kusaanko/FFmpeg-Auto-Build`）之 **GNU LGPLv3** 版权声明、协议文本位置与对应源代码获取说明。
- **2026-12-14**：
  1. 将 `1st_beat\SiglusMovieFF.log` 加入到默认的卸载文件清单。
- **2026-12-13**：
  1. 修复卸载程序 `Uninstall_CHS.exe` 从确认页切换至卸载进度页时界面错乱（左侧蓝底侧边栏残留与进度页控件重叠、进度条刷新滞后）的问题：切换页面前先初始化进度页控件文本，改用 `RedrawWindow(..., RDW_INVALIDATE | RDW_ERASE | RDW_UPDATENOW | RDW_ALLCHILDREN)` 同步完成页面重绘后再启动后台卸载线程；为 `OnPaint` 增加双缓冲并拦截 `WM_ERASEBKGND` 消除闪烁与局部擦除残影；对后台线程的 `WM_APP_UNINST_PROGRESS` 投递进行约 33ms 限流，并修正进度条即时更新。
  2. 为确认页「开始卸载 >」按钮增加二次确认对话框（`您确定要卸载《Angel Beats! -1st beat-》简体中文汉化补丁吗？`，默认按钮为「否」；若勾选了「同时删除存档」则额外以警告图标提醒存档将被永久删除），防止误触直接开始卸载。
- **2026-12-12（更新 3）**：
  1. 规避 Windows 11 开始菜单自动隐藏“卸载”快捷方式并拍平单项目二级文件夹的行为：将开始菜单卸载快捷方式更名为 `移除 Angel Beats! -1st beat- 简体中文汉化补丁.lnk`，为其写入独立的 `System.AppUserModel.ID` 与 `System.AppUserModel.ExcludedFromLauncher = 0`，并在重装时自动清理旧版 `卸载 ...lnk`。
- **2026-12-12（更新 2）**：
  1. 将启动器音乐播放器的持久化配置文件 `glconfig.ini` 加入卸载程序的 `ABUN v1` 卸载清单，确保卸载补丁时一并清理；同时明确开始菜单快捷方式勾选提示并完善卸载快捷方式（位于开始菜单二级菜单 `Angel Beats! -1st beat-` 内，与启动器快捷方式并列）的错误回报。
  2. 新增由 `uninstall.png` 生成的 7 尺寸多分辨率图标 `GameInstaller\uninstall.ico`（含 16×16、24×24、32×32、48×48、64×64、128×128、256×256），切换 `uninstaller.rc` 与 `uninstaller.cpp` 使用该独立图标，并为卸载程序侧边栏图标添加圆角白底衬托。
- **2026-12-12**：
  1. 将安装完成后检测到 `SiglusDebugger3.dll` 的处理方式由直接删除调整为「备份并删除」（重命名为 `SiglusDebugger3.dll.bak`，若已存在则自动顺延为 `.bak.1` 等），并在卸载清单中记录备份映射以便卸载时自动恢复。
  2. 新增独立汉化补丁卸载程序 `Uninstall_CHS.exe`（由 `build.bat` 编译并通过 `pack.py` 打包进安装包，安装后写入内嵌 ABUN v1 安装清单并同步创建开始菜单卸载快捷方式与 Windows 卸载注册表项）：
     - 界面流程为：**确认是否删除**（含「同时删除存档」可选项，勾选后一并删除 `1st_beat\savedata_recompile`）→ **删除流程**（严格依据安装清单仅移除汉化补丁释放的文件、补丁独有空目录、快捷方式并恢复备份文件，不改动原版游戏文件）→ **结束界面**（关闭后自动清理卸载程序自身）。

# AGENTS.md

本项目是针对 VisualArt's 旗下的 Key 工作室发布的文字冒险游戏 《Angel Beats! -1st beat-》 的简体中文翻译补丁。通过对原版Scene.pck的代码反编译，并在翻译后重新编译的方式，结合外部挂载的启动器文件和DLL运行库，将游戏翻译为简体中文。

## 1、项目环境

- 项目构成
  - 游戏本体: VisualArt's 自研的 SiglusEngine 引擎。本汉化版基于 《anemoi》 的DL版使用的 SiglusEngine 版本进行构建。
  - SiglusMovieFF: 基于 C++ 构建的外部DLL运行库。在尽量不改动EXE本体的情况下，对原版EXE的内部函数实现修改。提供游戏完整性检查、字体修复、视频解码等功能。
  - 外部启动器: 基于 Python 构建的独立启动器。提供汇率管理功能，在启动游戏前修改静态数据库文件，从而动态改变游戏内汇率；同时提供音乐播放器功能，播放麻枝准在游戏内致敬的音乐。
  - 自安装程序: 基于原生 Win32 C++ 与 Python 封包脚本构建的单个自解压 EXE 安装程序，提供 MITNC-1.0 许可协议及第三方 FFmpeg LGPLv3 声明确认、原版游戏目录自动搜索（基于 3178 项原版资源清单完整性校验）与手动防呆选择、补丁释放覆盖、旧版调试文件（`SiglusDebugger3.dll`）检测清理以及 `GameLauncher.exe` 快捷方式创建功能。

## 2、Siglus引擎技术介绍

关于 Siglus 引擎的技术介绍文档如下:
- `docs\SiglusManual_cn.txt`: 基于官方早期日文版文档翻译的中文版文档，对绝大多数的引擎技术基础函数的用法进行了介绍。
- `docs\Siglus3D_Syntax_Guide_cn.md`: 针对官方文档内没有收录，但在新版 Siglus 引擎中引入的3D渲染功能的技术分析报告。
- `docs\SiglusOMV_Playback_Analysis_cn.md`: 通过分析原版EXE的二进制文件，确认的 Siglus 引擎中OMV视频文件的解码和播放逻辑。
- `docs\siglus-ssu manual_cn.md`: 第三方Python库`siglus-ssu`的技术文档。提供了创建并更改 Siglus 引擎资源文件的方式，并补充说明了Siglus引擎的语法逻辑。

## 3、项目目录结构（排除临时文件、中间过程性文件）

- 游戏内代码
  - `ss_utf8`: 从 Scene.pck 中反编译出的游戏脚本文件，包含游戏运行所需的主要代码和剧本文本。所有的剧情文本，以及在剧情内控制游戏内演出效果的代码都在这个文件夹内。
  - `misc`: 对游戏内的脚本进行预处理的 Python 脚本，使其变为单行内双语注释格式，并用半角引号包裹所有剧情文本。
  - `lyrics`: 存放原始的lrc格式歌词。这些歌词会在构建汉化补丁时，自动编译为dbs格式的文件
  - `dat`: 存放歌词，汇率表等游戏内dbs数据库文件对应的源文件。
- 外部启动器与安装程序
  - `GameLauncher`: 基于 Python 构建的独立启动器的源代码，用于实现汇率换算，音乐播放等功能。
  - `GameInstaller`: 基于原生 Win32 C++（MSVC）与 Python SFX 打包脚本（`pack.py`）构建的单文件汉化补丁自安装程序源代码及资源文件。
  - `注释歌曲`: 提供给 GameLauncher 的音乐播放数据，包含麻枝准在游戏内确认致敬的歌曲及其歌词。
- Siglus引擎相关
  - `docs`: 关于 Siglus 引擎的相关文档。
  - `SiglusEngine`: 导出原始EXE中的明文字符串，并在翻译后将其重新注入EXE内，实现EXE内各个界面的汉化。
  - `SiglusMovieFF`: 基于 C++ 构建的外部DLL运行库的源代码，对原版EXE的内部函数实现修改。用于实现游戏完整性检查、字体修复、视频解码等功能。
- 构建脚本
  - 所有的生成文件将会按照原游戏预期的结构被输出到 `binary` 文件夹，方便一次性复制到完整游戏的文件夹内进行调试。
  - `compile_exe.bat`: 调用 `SiglusEngine` 文件夹下的 Python 脚本，将翻译后的明文字符串注入到 `binary\1st_beat\SiglusEngine_CHS_RECOMPILE.exe` 内；随后调用 `SiglusMovieFF\build.bat` 编译 `SiglusMovieFF.dll`，并将生成的 DLL 复制到 `binary\1st_beat\SiglusMovieFF.dll`。
  - `compile_launcher.bat`: 编译 `GameLauncher` 启动器。
  - `compile_scene.bat`: 将 `ss_utf8` 编译为 `Scene.pck`，并调用 `comment_check.py` 检查游戏内是否有格式不当的注释和标点，且调用 `lrc_to_csv.py` 和 `siglus-ssu` ，将原始的lrc歌词文件编译为dbs格式的游戏内数据库。
  - `compile_installer.bat`: 调用 `GameInstaller\build.bat` 编译原生安装向导 `stub.exe`，随后调用 `GameInstaller\pack.py` 将 `binary` 文件夹内的所有汉化补丁文件封包为单个自安装程序 `GameInstaller\dist\AngelBeats_1st_beat_CHS_Setup.exe`。
- 其他 
  - `注释表.md`: 对游戏内出现的日本饮食、外国文化、棒球规则等内容进行注释。 
  - `注释图片`: 在 `注释表.md` 中引用的图片。 
  - `movie`: 用于渲染出无字幕版视频CG，并重新叠加翻译后字幕的可复现脚本（仓库内未包含构建所需的音轨文件）。

## 4、完整游戏所在目录
- 当前电脑的可运行的完整游戏位于 `..\binary` 文件夹下。可执行主程序 `SiglusEngine_CHS_RECOMPILE.exe` 则在该文件夹下的 `1st_beat` 文件夹内。

## 5、操作规范流程
- 对 SiglusMovieFF 或 GameInstaller 做修改后，须在对应文件夹的`README.md`下备注本次的修改内容。
- 不要改动文本文件的编码和换行方式。
- 临时测试文件放在仓库文件夹的外面，不要影响Git仓库本身。
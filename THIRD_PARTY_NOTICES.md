# 第三方组件许可声明与源代码获取说明（Third-Party Notices）

本项目自身原创的程序源代码与汉化文本依据根目录的 [LICENSE](LICENSE)（**MIT + NO CLAUDE License, MITNC-1.0**）发布。

本项目同时包含或动态链接了以下第三方开源组件。**各第三方组件均独立受其各自原有的开源许可协议约束，不受本项目 MITNC-1.0 协议中附加限制条款的制约。**

---

## FFmpeg

- **许可协议**：GNU Lesser General Public License v3.0（**LGPLv3**）
- **版权声明**：Copyright (c) 2000-2025 the FFmpeg developers (<https://ffmpeg.org/>)
- **项目中的使用方式**：
  - `1st_beat\SiglusMovieFF.dll` 通过标准动态链接库（DLL）机制调用 FFmpeg 共享库，用于替换游戏原版视频播放管线。
  - 随汉化补丁分发的 FFmpeg 运行时共享库文件（位于 `1st_beat\` 目录）为未做任何源码修改的 win32 LGPL 共享构建版本。

### 1. 分发的 FFmpeg 版本信息

- **FFmpeg 版本号**：`N-118312-g66e9888bf4-ffmpeg-windows-build-helpers`（Git `master` 分支快照，Commit `66e9888bf4`）
- **随包分发的共享库及版本号**：
  - `avcodec-61.dll` — `libavcodec 61.31.100`
  - `avformat-61.dll` — `libavformat 61.9.106`
  - `avutil-59.dll` — `libavutil 59.55.100`
  - `swscale-8.dll` — `swscale 8.13.100`
  - `swresample-5.dll` — `swresample 5.4.100`
- **源码修改状态**：**未修改（Unmodified）**。本项目未对 FFmpeg 源代码进行任何改动，直接使用 `kusaanko/FFmpeg-Auto-Build` 构建的 win32 LGPLv3 共享版（`ffmpeg_git_lgpl_master_shared`）。

### 2. 对应源代码与构建脚本获取方式（LGPLv3 第 4 条 / GPLv3 第 6 条）

依据 **GNU LGPLv3** 协议要求，您可通过以下渠道免费获取与本项目分发之 FFmpeg 动态库完全对应的源代码、构建脚本及编译配置：

1. **本项目同源源码归档包（推荐）**：
   - 本项目 GitHub Releases 页面随发行版一并提供打包好的对应源码与构建脚本归档附件：`ffmpeg-N-118312-g66e9888bf4-source.tar.xz`（内含 FFmpeg `66e9888bf4` 完整源码、`kusaanko/FFmpeg-Auto-Build` 与 `rdp/ffmpeg-windows-build-helpers` 构建脚本、完整 `./configure` 编译参数以及 `LGPL-3.0.txt` / `GPL-3.0.txt`）。
   - Releases 页面：<https://github.com/Spmario233/ab1st_decompile_translate/releases>
2. **FFmpeg 精确版本上游源代码（Commit `66e9888bf4`）**：
   - 官方 Git 仓库提交记录：<https://git.ffmpeg.org/gitweb/ffmpeg.git/commit/66e9888bf4>
   - GitHub 官方镜像源码树：<https://github.com/FFmpeg/FFmpeg/tree/66e9888bf4>
   - 源码归档直链（`.tar.gz`）：<https://github.com/FFmpeg/FFmpeg/archive/66e9888bf4.tar.gz>
3. **自动化构建脚本上游仓库**：
   - 构建仓库：<https://github.com/kusaanko/FFmpeg-Auto-Build>（基于 `rdp/ffmpeg-windows-build-helpers` 交叉编译，对应 `win32` / `ffmpeg_git_lgpl_master_shared` 构建产物）
4. **编译配置参数（取自 `avutil-59.dll` 内置配置字符串）**：
   ```text
   --pkg-config=pkg-config --pkg-config-flags=--static --extra-version=ffmpeg-windows-build-helpers --enable-version3 --disable-debug --disable-w32threads --arch=x86 --target-os=mingw32 --cross-prefix=/home/runner/work/FFmpeg-Auto-Build/FFmpeg-Auto-Build/ffmpeg-windows-build-helpers/sandbox/cross_compilers/mingw-w64-i686/bin/i686-w64-mingw32- --enable-libcaca --enable-gray --enable-libtesseract --enable-fontconfig --enable-gmp --enable-libass --enable-libbluray --enable-libbs2b --enable-libflite --enable-libfreetype --enable-libfribidi --enable-libgme --enable-libgsm --enable-libilbc --enable-libmodplug --enable-libmp3lame --enable-libopencore-amrnb --enable-libopencore-amrwb --enable-libopus --enable-libsnappy --enable-libsoxr --enable-libspeex --enable-libtheora --enable-libtwolame --enable-libvo-amrwbenc --enable-libvorbis --enable-libwebp --enable-libzimg --enable-libzvbi --enable-libmysofa --enable-libopenjpeg --enable-libopenh264 --enable-libvmaf --enable-libsrt --enable-libxml2 --enable-opengl --enable-libdav1d --enable-gnutls --enable-libvpx --enable-libaom --enable-nvenc --enable-nvdec --extra-libs=-lz --extra-libs=-lpng --extra-libs=-lm --extra-libs=-lfreetype --extra-libs=-lshlwapi --extra-libs=-lmpg123 --extra-libs=-lpthread --extra-cflags=-DLIBTWOLAME_STATIC --extra-cflags=-DMODPLUG_STATIC --extra-cflags=-DCACA_STATIC --enable-amf --enable-libmfx --enable-libaribcaption --extra-cflags='-mtune=generic' --extra-cflags=-O3 --enable-shared --disable-static --prefix=/home/runner/work/FFmpeg-Auto-Build/FFmpeg-Auto-Build/ffmpeg-windows-build-helpers/sandbox/win32/ffmpeg_git_lgpl_master_shared
   ```
5. **书面源码提供承诺（Written Offer）**：
   - 如上述上游链接因任何原因失效，自本补丁最后一次分发之日起至少 **三年** 内，任何合法获取本补丁二进制副本的用户均可通过本项目仓库 Issue 页面（<https://github.com/Spmario233/ab1st_decompile_translate/issues>）联系维护者，免费获取上述对应版本的 FFmpeg 完整源代码及构建脚本（若要求物理介质邮寄，仅收取不超过实际物理分发成本的费用）。

### 3. 动态链接与库替换说明（LGPLv3 第 4(d)(1) 条）

`SiglusMovieFF.dll` 与 FFmpeg 之间采用标准的 Windows 共享库动态链接（Dynamic Linking）。您完全可以自行修改并重新编译 ABI 兼容的 32 位（x86）FFmpeg 共享库，并直接替换游戏 `1st_beat\` 目录下的以下 5 个 DLL 文件，无需重新编译本项目的其他部分：

- `avcodec-61.dll`
- `avformat-61.dll`
- `avutil-59.dll`
- `swscale-8.dll`
- `swresample-5.dll`

### 4. 完整许可协议文本（LGPLv3 第 4(b) 条）

依据 GNU LGPLv3 第 4(b) 条规定，本项目随包附带 GNU LGPLv3 与 GNU GPLv3 的完整原始协议文本：

- [licenses/LGPL-3.0.txt](licenses/LGPL-3.0.txt) — GNU Lesser General Public License, Version 3
- [licenses/GPL-3.0.txt](licenses/GPL-3.0.txt) — GNU General Public License, Version 3

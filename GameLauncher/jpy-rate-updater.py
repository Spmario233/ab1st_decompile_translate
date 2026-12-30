#实时汇率更新工具，在汉化版游戏启动前先行启动，用于实时更新游戏内日元换算后的金额
#汇率数据来源：ExchangeRate.fun API（https://api.exchangerate.fun/）
#本工具仅提供参考汇率。

import configparser
import ctypes
import csv
import os
import sys
import time
from pathlib import Path
import requests
import siglus_dbs as dbs
import subprocess
from datetime import datetime

import tkinter as tk
from tkinter import font as tkfont
from tkinter import scrolledtext
from tkinter import ttk
from PIL import Image, ImageTk
from engine_config import EngineConfigTab
from music_player import MusicPlayer
from xinput_gamepad import GamepadController
import threading
import io

if getattr(sys, "frozen", False):
    BASE_DIR = Path(sys.executable).parent
else:
    BASE_DIR = Path(__file__).parent

os.chdir(BASE_DIR)

API_URL = "https://open.er-api.com/v6/latest/JPY"

CSV_FILE = BASE_DIR / "1st_beat" / "dat" / "jpyrate.csv"
DBS_FILE = BASE_DIR / "1st_beat" / "dat" / "jpyrate.dbs"
SIGLUS_ENGINE = BASE_DIR / "1st_beat" / "SiglusEngine_CHS_RECOMPILE.exe"
CONFIG_FILE = BASE_DIR / "glconfig.ini"
CONFIG_SECTION_LAUNCHER = "launcher"
CONFIG_KEY_UPDATE_RATE = "update_rate_on_launch"

def resource_path(relative_path):
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / relative_path

    return Path(__file__).parent / relative_path

ICON_FILE = resource_path("icon.png")
YUNOSEEK_FILE = resource_path("yunoseek.png")

ABOUT_TEXT = """《Angel Beats! -1st beat-》简体中文重编译汉化版

原版汉化：死了没法儿忍汉化组

翻译：苏婆玛丽奥

引擎技术支持：Jirehlov、FFmpeg

引用来源：ExchangeRate.fun API（动态汇率引用）

外围辅助AI：DeepSeek、ChatGPT、Qwen-Image、Gemini
"""

OLD_TRANSLATE_TEXT = """====================================================================== 

本汉化项目自身原创的程序和文本基于 MIT + NO CLAUDE License（MITNC-1.0）
协议发布。除本协议第二条定义的受排除方（Anthropic,PBC及其关联方与系统）
外，您可在遵循该许可证的前提下自由使用、修改、二次分发或跨平台移植本汉
化补丁，所有副本及衍生作品均须保留版权声明、许可声明与第二条条款。

====================================================================== 

旧版汉化制作人员名单（排名不分先后）：

英化： ALKA Translation

技术支持：Hanavi、able1214、X'moe、ALKA Translation

翻译： 苏婆玛丽奥、姜姜QAQ

校对＆润色：古河羽未、苏婆玛丽奥、篝酱的丝带、姜姜QAQ

修图：苏婆玛丽奥

视频特效字幕：AyErti

鸣谢：鸢泽由理、晚安Sion、~л☆Γе←、幻剑之子、邻苍、Spoalove、
hengxin、小小星法、王者凯旋、加拿大妹子、homeee9、无糖柠檬水、
鬼畜评鉴师天狐、久岛旋律、虐、42、Angel、奏、秋风、历历乐乐、
-库特莉亚芙卡-、kawaws66、mint julep

歌词翻译参考：Shika_zigaa、虎纹鲨鱼子

====================================================================== 

【第三方组件声明（FFmpeg, 基于 GNU LGPLv3发布）】

本补丁的视频播放模块（1st_beat\\SiglusMovieFF.dll）动态链接并随包分发了
FFmpeg 共享库，版本为：

  libavcodec 61.31.100
  libavformat 61.9.106
  libavutil 59.55.100
  swscale 8.13.100
  swresample 5.4.100

FFmpeg Copyright (c) 2000-2025 the FFmpeg developers.

上述部分独立适用GNU LGPLv3协议（不受MITNC-1.0附加限制约束）。

对应源码与构建脚本（kusaanko/FFmpeg-Auto-Build）获取方式详见
随包附带的THIRD_PARTY_NOTICES.md。
完整协议文本见licenses\\LGPL-3.0.txt与licenses\\GPL-3.0.txt。

====================================================================== 

"""

MAX_RETRY = 3
RETRY_INTERVAL = 2  # 秒

update_rate_var = None
custom_rate_var = None
custom_rate_entry = None
request_close_launcher = None

program_running = False


def load_update_rate_config():
    """从 glconfig.ini 读取“启动时更新汇率”勾选状态，返回 (是否勾选, 配置是否有效)。"""
    if not CONFIG_FILE.is_file():
        return True, False

    parser = configparser.ConfigParser(interpolation=None)
    try:
        with CONFIG_FILE.open("r", encoding="utf-8-sig") as f:
            parser.read_file(f)
    except Exception:
        return True, False

    if not parser.has_option(CONFIG_SECTION_LAUNCHER, CONFIG_KEY_UPDATE_RATE):
        return True, False

    try:
        return parser.getboolean(CONFIG_SECTION_LAUNCHER, CONFIG_KEY_UPDATE_RATE), True
    except ValueError:
        return True, False


def save_update_rate_config(enabled):
    """将“启动时更新汇率”勾选状态写入 glconfig.ini，保留其他配置节。"""
    parser = configparser.ConfigParser(interpolation=None)
    if CONFIG_FILE.is_file():
        try:
            with CONFIG_FILE.open("r", encoding="utf-8-sig") as f:
                parser.read_file(f)
        except Exception:
            parser = configparser.ConfigParser(interpolation=None)

    if not parser.has_section(CONFIG_SECTION_LAUNCHER):
        parser.add_section(CONFIG_SECTION_LAUNCHER)

    parser.set(
        CONFIG_SECTION_LAUNCHER,
        CONFIG_KEY_UPDATE_RATE,
        "true" if enabled else "false",
    )

    try:
        with CONFIG_FILE.open("w", encoding="utf-8") as f:
            parser.write(f)
    except Exception:
        pass

def compile_dbs(csv_file, dbs_file,
                m_type=1,
                shuffle_seed=1):

    dbs.reset_msvcrt_rand(shuffle_seed)

    dbs.create_one_dbs_from_csv(
        str(csv_file),
        str(dbs_file),
        m_type=m_type,
    )

def get_rate():
    """获取10000日元对应的人民币价值（四舍五入）"""

    print("正在联网获取当日最新日元汇率... 数据来源：ExchangeRate.fun (https://api.exchangerate.fun/)")

    for attempt in range(1, MAX_RETRY + 1):
        try:
            print(f"正在连接API获取数据（第 {attempt} 次尝试获取）...")

            response = requests.get(API_URL, timeout=1000)
            response.raise_for_status()

            data = response.json()

            rate = data["rates"]["CNY"]

            amount = round(10000 * rate)

            print(f"当前汇率：1 日元 = {rate:.8f} 人民币")
            #print(f"10000 JPY = {amount} CNY")

            return amount

        except Exception as e:
            print(f"获取失败：{e}")

            if attempt < MAX_RETRY:
                print(f"{RETRY_INTERVAL} 秒后重试...\n")
                time.sleep(RETRY_INTERVAL)

    raise RuntimeError("错误：无法获取在线汇率。请检查网络连接。")

def boot_loading_csv():
    if not CSV_FILE.exists():
        raise FileNotFoundError(f"错误：找不到 {CSV_FILE}")
    
    with CSV_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))

    if len(rows) < 5:
        raise RuntimeError("错误：CSV文件不足5行。")

    if len(rows[4]) < 3:
        raise RuntimeError("错误：CSV文件列数不足3列。")

    old_date = rows[4][1]
    old = rows[4][2]

    print(f"本地当前保存的汇率为：10000 日元 = { old } 人民币, 更新时间: { old_date }")

def modify_csv(value):
    print("汇率已经获取成功。正在将汇率写入本地csv文件...")
    """修改第五行第三列"""

    if not CSV_FILE.exists():
        raise FileNotFoundError(f"错误：找不到 {CSV_FILE}")

    with CSV_FILE.open("r", encoding="utf-8-sig", newline="") as f:
        rows = list(csv.reader(f))

    if len(rows) < 5:
        raise RuntimeError("错误：CSV文件不足5行。")
    
    if len(rows[4]) < 3:
        raise RuntimeError("错误：CSV文件列数不足3列。")

    old = rows[4][2]
    rows[4][2] = str(value)

    today_str = datetime.now().strftime('%Y-%m-%d')
    rows[4][1] = today_str

    with CSV_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)

    print(f"CSV已更新: {old} -> {value}, 更新时间: {today_str}")


def build_dbs():
    print("正在生成游戏内dbs数据库...")
    compile_dbs(CSV_FILE, DBS_FILE)
    print("游戏内dbs数据已生成。")

class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


def _inspect_process_windows(pid):
    """检查目标进程当前的可见顶层窗口，返回 (has_game_window, has_blocking_dialog)。"""
    user32 = ctypes.windll.user32
    has_game_window = False
    has_blocking_dialog = False

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def enum_cb(hwnd, _lparam):
        nonlocal has_game_window, has_blocking_dialog
        win_pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if win_pid.value != pid:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True

        cls_buf = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls_buf, 256)
        cls_name = cls_buf.value

        if cls_name == "#32770":
            has_blocking_dialog = True
        else:
            rect = _RECT()
            if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                w = rect.right - rect.left
                h = rect.bottom - rect.top
                if w >= 320 and h >= 240:
                    has_game_window = True
        return True

    try:
        user32.EnumWindows(enum_cb, 0)
    except Exception:
        pass
    return has_game_window, has_blocking_dialog


def _wait_for_game_launch(proc, timeout=30.0):
    """等待游戏主窗口出现并确认未触发资源检查、Claude 检查或多重启动阻断。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            print("错误：游戏进程未成功启动。")
            return False

        has_game_window, has_blocking_dialog = _inspect_process_windows(proc.pid)
        if has_blocking_dialog:
            print("错误：游戏进程启动过程中出现错误。")
            return False

        if has_game_window:
            # 短暂复核，确认主窗口稳定且未弹出阻断对话框
            time.sleep(0.2)
            if proc.poll() is not None:
                print("错误：游戏进程未成功启动。")
                return False
            _, has_blocking_dialog = _inspect_process_windows(proc.pid)
            if has_blocking_dialog:
                print("错误：游戏进程启动过程中出现错误。")
                return False
            return True

        time.sleep(0.1)

    return False


def launch_siglus(mode_arg=None):
    """启动 SiglusEngine.exe；若成功进入游戏主窗口且无阻断，自动关闭启动器。"""
    if mode_arg == "/window":
        print("正在以窗口模式启动游戏...")
    elif mode_arg == "/fullscreen":
        print("正在以全屏模式启动游戏...")
    else:
        print("正在启动游戏...")

    if not SIGLUS_ENGINE.exists():
        print(f"启动游戏时错误：未找到 {SIGLUS_ENGINE}")
        return

    cmd = [str(SIGLUS_ENGINE)]
    if mode_arg:
        cmd.append(mode_arg)

    try:
        proc = subprocess.Popen(
            cmd,
            cwd=str(BASE_DIR)
        )
    except Exception as e:
        print(f"启动游戏失败：{e}")
        return

    if _wait_for_game_launch(proc):
        print("游戏已成功启动，正在自动关闭启动器...")
        if request_close_launcher is not None:
            request_close_launcher()


def update_and_launch(use_custom, custom_value, mode_arg=None):
    global program_running
    if program_running:
        return
    program_running = True
    print("开始获取最新汇率，并写入到游戏内...")
    try:
        if use_custom:
            value = custom_value.strip()
            try:
                amount = int(value)
                print(f"使用自定义汇率：10000 日元 = {amount} 人民币")
            except ValueError:
                print("自定义汇率输入无效，将使用在线汇率")
                amount = get_rate()
        else:
            amount = get_rate()

        modify_csv(amount)
        build_dbs()

    except Exception as e:
        print("\n更新汇率时发生错误:")
        print(e)

    launch_siglus(mode_arg)
    program_running = False


def direct_launch(mode_arg=None):
    global program_running
    if program_running:
        return
    program_running = True
    launch_siglus(mode_arg)
    program_running = False

class RedirectOutput(io.StringIO):
    def __init__(self, textbox):
        self.textbox = textbox

    def write(self, text):
        self.textbox.after(
            0,
            self._write,
            text
        )

    def _write(self, text):
        self.textbox.insert(
            tk.END,
            text
        )
        self.textbox.see(tk.END)

    def flush(self):
        pass


def run_launch(mode_arg):
    should_update = update_rate_var.get()
    if should_update:
        use_custom = custom_rate_var.get()
        value = custom_rate_entry.get()
        threading.Thread(
            target=update_and_launch,
            args=(use_custom, value, mode_arg),
            daemon=True
        ).start()
    else:
        threading.Thread(
            target=direct_launch,
            args=(mode_arg,),
            daemon=True
        ).start()


def run_launch_window():
    run_launch("/window")


def run_launch_fullscreen():
    run_launch("/fullscreen")


def enable_high_dpi():
    """在 Windows 上启用系统级 DPI 感知，使界面按屏幕原生分辨率渲染，避免低分辨率拉伸模糊。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


class ScaledCheckbutton(tk.Canvas):
    """原生 tk.Checkbutton 的勾选框尺寸为固定像素，不随 DPI 缩放，这里用 Canvas 自绘一个等比放大的勾选框。"""

    def __init__(self, master, text="", variable=None, scale=1.0):
        self.var = variable if variable is not None else tk.BooleanVar()
        self.scale = scale
        self.text = text
        self.font = tkfont.nametofont("TkDefaultFont")
        self._gamepad_focused = False
        self._base_bg = master.cget("bg")
        self.box = max(3, round(13 * scale))
        self.gap = round(5 * scale)
        self.pad = round(2 * scale)
        text_w = self.font.measure(text)
        w = self.box + self.gap + text_w + 2 * self.pad
        h = max(self.box, self.font.metrics("linespace")) + 2 * self.pad
        super().__init__(
            master,
            width=w,
            height=h,
            bg=self._base_bg,
            highlightthickness=0,
            bd=0,
            takefocus=1,
        )
        self.var.trace_add("write", self._redraw)
        self.bind("<Button-1>", self._toggle)
        self.bind("<space>", self._toggle)
        self._redraw()

    def set_gamepad_focus(self, focused):
        focused = bool(focused)
        if self._gamepad_focused != focused:
            self._gamepad_focused = focused
            self.config(bg="#E5F1FB" if focused else self._base_bg)
            self._redraw()

    def toggle(self):
        self._toggle()

    def _redraw(self, *args):
        self.delete("all")
        s = self.scale
        b = self.box
        p = self.pad
        req_w = self.winfo_reqwidth()
        req_h = self.winfo_reqheight()
        cy = req_h // 2
        if self._gamepad_focused:
            bw = max(1, round(1.5 * s))
            self.create_rectangle(
                bw // 2, bw // 2,
                req_w - max(1, bw), req_h - max(1, bw),
                outline="#0078D7",
                width=bw,
            )
        x0 = p
        y0 = cy - b // 2
        x1 = x0 + b
        y1 = y0 + b
        self.create_rectangle(
            x0, y0, x1, y1,
            fill="white",
            outline="#0078D7" if self._gamepad_focused else "#6b6b6b",
            width=max(1, round(1 * s)),
        )
        if self.var.get():
            w = max(1, round(0.13 * b))
            self.create_line(
                x0 + 0.22 * b, y0 + 0.52 * b,
                x0 + 0.44 * b, y0 + 0.72 * b,
                x0 + 0.80 * b, y0 + 0.26 * b,
                width=w,
                fill="black",
                capstyle="round",
                joinstyle="round",
            )
        self.create_text(
            x1 + self.gap,
            cy,
            text=self.text,
            anchor="w",
            font=self.font,
            fill="black",
        )

    def _toggle(self, event=None):
        self.var.set(not self.var.get())
        if event is not None:
            self.focus_set()
        return "break"


def create_gui():

    global update_rate_var
    global custom_rate_var
    global custom_rate_entry
    global request_close_launcher

    enable_high_dpi()

    root = tk.Tk()
    scale = root.winfo_fpixels('1i') / 96.0
    root.title("Angel Beats! -1st beat- 简体中文重编译汉化版启动器")
    root.geometry(
        f"{round(700 * scale)}x{round(450 * scale)}"
    )
    root.resizable(False, False)
    root.iconbitmap(
        resource_path("jpyrate.ico")
    )

    # ===== 选项卡 =====
    notebook = ttk.Notebook(root)
    notebook.pack(
        fill=tk.BOTH,
        expand=True
    )

    # ===== “启动游戏”选项卡 =====
    launch_tab = ttk.Frame(notebook)
    notebook.add(launch_tab, text=" 启动游戏 ")

    # ===== 顶部区域 =====
    top = tk.Frame(launch_tab)
    top.pack(
        fill=tk.X,
        padx=10 * scale,
        pady=10 * scale
    )

    # 左侧图片
    if ICON_FILE.exists():
        img = Image.open(ICON_FILE)
        img.thumbnail(
            (round(200 * scale), round(200 * scale))
        )
        icon = ImageTk.PhotoImage(img)
        img_label = tk.Label(top,image=icon)
        img_label.image = icon
        img_label.pack(side=tk.LEFT)
    # 右侧按钮
    btn_frame = tk.Frame(top)
    btn_frame.pack(
        side=tk.RIGHT,
        fill=tk.BOTH,
        expand=True,
        padx=10 * scale
    )

    btn1 = tk.Button(
        btn_frame,
        text="启动游戏（窗口模式）",
        height=2,
        command=run_launch_window
    )
    btn1.pack(
        fill=tk.X,
        pady=10 * scale
    )

    btn2 = tk.Button(
        btn_frame,
        text="启动游戏（全屏模式）",
        height=2,
        command=run_launch_fullscreen
    )
    btn2.pack(
        fill=tk.X,
        pady=10 * scale
    )

    # 汇率选项区域（同一行并排：左侧“启动时更新汇率”，右侧“自定义汇率”）
    options_frame = tk.Frame(btn_frame)
    options_frame.pack(
        fill=tk.X,
        pady=20 * scale
    )

    saved_update_rate, update_rate_config_valid = load_update_rate_config()
    update_rate_var = tk.BooleanVar(value=saved_update_rate)
    if not update_rate_config_valid:
        save_update_rate_config(saved_update_rate)

    update_rate_var.trace_add(
        "write",
        lambda *args: save_update_rate_config(update_rate_var.get())
    )

    update_rate_check = ScaledCheckbutton(
        options_frame,
        text="启动游戏时联网更新汇率",
        variable=update_rate_var,
        scale=scale
    )
    update_rate_check.pack(side=tk.LEFT)

    custom_group = tk.Frame(options_frame)
    custom_group.pack(side=tk.RIGHT)

    custom_rate_var = tk.BooleanVar()

    custom_check = ScaledCheckbutton(
        custom_group,
        text="自定义汇率：10000日元=",
        variable=custom_rate_var,
        scale=scale
    )
    custom_check.pack(side=tk.LEFT)

    custom_rate_entry = tk.Entry(
        custom_group,
        width=5
    )
    custom_rate_entry.pack(
        side=tk.LEFT,
        padx=round(2 * scale)
    )

    custom_unit_label = tk.Label(
        custom_group,
        text="人民币"
    )
    custom_unit_label.pack(side=tk.LEFT)


    # ===== 输出窗口 =====

    output = scrolledtext.ScrolledText(
        launch_tab,
        height=18
    )

    output.pack(
        fill=tk.BOTH,
        expand=True,
        padx=10 * scale,
        pady=10 * scale
    )

    # ===== “音乐播放”选项卡 =====
    music_tab = ttk.Frame(notebook)
    notebook.add(music_tab, text=" 音乐播放 ")
    music_player = MusicPlayer(
        music_tab,
        root,
        scale,
        BASE_DIR
    )

    # ===== “环境设置”选项卡 =====
    config_tab = ttk.Frame(notebook)
    notebook.add(config_tab, text=" 环境设置 ")
    engine_config = EngineConfigTab(
        config_tab,
        root,
        scale,
        BASE_DIR,
        ScaledCheckbutton,
    )

    # ===== “关于”选项卡 =====
    about_tab = ttk.Frame(notebook)
    notebook.add(about_tab, text=" 关于 ")

    about_top = tk.Frame(about_tab)
    about_top.pack(
        fill=tk.X,
        padx=10 * scale,
        pady=10 * scale
    )

    # 左上角 yunoseek.png，位置和大小与前两个选项卡保持一致。
    if YUNOSEEK_FILE.exists():
        about_img = Image.open(YUNOSEEK_FILE)
        about_img.thumbnail(
            (round(200 * scale), round(200 * scale))
        )
        about_icon = ImageTk.PhotoImage(about_img)
        about_img_label = tk.Label(about_top, image=about_icon)
        about_img_label.image = about_icon
        about_img_label.pack(side=tk.LEFT)

    # 右侧关于文本。
    about_text_label = tk.Label(
        about_top,
        text=ABOUT_TEXT,
        justify=tk.LEFT,
        anchor="nw",
        wraplength=round(400 * scale),
    )
    about_text_label.pack(
        side=tk.RIGHT,
        fill=tk.BOTH,
        expand=True,
        padx=10 * scale,
        pady=10 * scale
    )

    # 下方大文本框，展示 LICENSE 文件内容。
    about_license = scrolledtext.ScrolledText(
        about_tab,
        height=18
    )
    about_license.pack(
        fill=tk.BOTH,
        expand=True,
        padx=10 * scale,
        pady=10 * scale
    )
    try:
        license_content = (BASE_DIR / "LICENSE").read_text(
            encoding="utf-8",
            errors="replace"
        )
    except Exception:
        license_content = "关于 MIT + NO CLAUDE License (MITNC-1.0) 的具体条款，请查阅：<https://github.com/the-shop/mitnc>"

    about_license.insert(tk.END, OLD_TRANSLATE_TEXT)
    about_license.insert(tk.END, license_content)
    about_license.configure(state=tk.DISABLED)

    # ===== 手柄连接提示栏（仅在检测到 XInput 手柄时显示） =====
    gamepad_hint_label = tk.Label(
        root,
        text="",
        anchor="w",
        bg="#E8F0FA",
        fg="#1B4F72",
        padx=round(8 * scale),
        pady=round(2 * scale),
    )

    gamepad = GamepadController(
        root=root,
        notebook=notebook,
        launch_items=[
            btn1,
            btn2,
            update_rate_check,
            custom_check,
            custom_rate_entry,
        ],
        output_text=output,
        music_player=music_player,
        engine_config=engine_config,
        about_text=about_license,
        hint_label=gamepad_hint_label,
    )
    gamepad.start()

    # 重定向 print

    sys.stdout = RedirectOutput(output)
    sys.stderr = RedirectOutput(output)

    closing = False

    def on_close():
        nonlocal closing
        if closing:
            return
        closing = True
        gamepad.destroy()
        music_player.destroy()
        root.destroy()

    def _schedule_close():
        try:
            root.after(0, on_close)
        except Exception:
            pass

    request_close_launcher = _schedule_close
    root.protocol("WM_DELETE_WINDOW", on_close)

    boot()

    root.mainloop()

def boot():
    print("Angel Beats! -1st -beat- 简体中文重编译汉化版")
    print("Originally translated by 死了没法儿忍汉化组, 2020-2021")
    print("====================================================================")
    try:
        boot_loading_csv()
    except Exception as e:
        print("本地文件丢失！请检查 1st_beat\\dat\\jpyrate.csv 是否存在！")
        print(e)

if __name__ == "__main__":
    create_gui()
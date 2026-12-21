#实时汇率更新工具，在汉化版游戏启动前先行启动，用于实时更新游戏内日元换算后的金额
#汇率数据来源：ExchangeRate.fun API（https://api.exchangerate.fun/）
#本工具仅提供参考汇率。

import ctypes
import csv
import os
import sys
import time
from pathlib import Path
import requests
#虽然5.0版本以后的siglus-ssu内建了const.py，但鉴于这里只导入了dbs，还是需要手动把const.py写入编译库
from siglus_ssu import dbs
import subprocess
from datetime import datetime

import tkinter as tk
from tkinter import font as tkfont
from tkinter import scrolledtext
from tkinter import ttk
from PIL import Image, ImageTk
from music_player import MusicPlayer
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

OLD_TRANSLATE_TEXT = """==================================================================== 

本汉化项目自身原创的程序和文本基于 MIT + NO CLAUDE License (MITNC-1.0)
协议发布（https://github.com/the-shop/mitnc）。除协议第 2 条定义的受排除方
（Anthropic, PBC 及其关联方与系统）外，您可在遵循该许可证的前提下自由使
用、修改、二次分发或跨平台移植本汉化补丁，所有副本及衍生作品均须保留版权
声明、许可声明与第 2 条条款。

第三方组件声明（FFmpeg / GNU LGPLv3）：
本补丁的视频播放模块（1st_beat\\SiglusMovieFF.dll）动态链接并随包分发了
FFmpeg 共享库（avcodec-61.dll、avformat-61.dll、avutil-59.dll、
swscale-8.dll、swresample-5.dll），版本为：
  N-118312-g66e9888bf4-ffmpeg-windows-build-helpers（commit 66e9888bf4）
  libavcodec 61.31.100 / libavformat 61.9.106 / libavutil 59.55.100
  swscale 8.13.100 / swresample 5.4.100
FFmpeg Copyright (c) 2000-2025 the FFmpeg developers，独立适用 GNU
LGPLv3 协议（不受 MITNC-1.0 附加限制约束）。对应源码与构建脚本
（kusaanko/FFmpeg-Auto-Build）获取方式详见随包附带的
THIRD_PARTY_NOTICES.md，完整协议文本见 licenses\\LGPL-3.0.txt 与
licenses\\GPL-3.0.txt。

==================================================================== 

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

==================================================================== 

"""

MAX_RETRY = 3
RETRY_INTERVAL = 2  # 秒

custom_rate_var = None
custom_rate_entry = None

program_running = False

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
    print("正在调用siglus-ssu, 生成游戏内dbs数据库...")
    compile_dbs(CSV_FILE, DBS_FILE)
    print("游戏内dbs数据已生成。")

def launch_siglus():
    """启动 SiglusEngine.exe 后立即返回"""
    print("正在启动游戏...")
    
    if not SIGLUS_ENGINE.exists():
        print(f"启动游戏时错误：未找到 {SIGLUS_ENGINE}")
        return

    subprocess.Popen(
        [str(SIGLUS_ENGINE)],
        cwd=str(BASE_DIR)
    )



def update_and_launch(use_custom, custom_value):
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

    launch_siglus()
    program_running = False


def direct_launch():
    global program_running
    if program_running:
        return
    program_running = True
    launch_siglus()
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


def run_update():
    use_custom = custom_rate_var.get()
    value = custom_rate_entry.get()
    threading.Thread(
        target=update_and_launch,
        args=(use_custom,value),
        daemon=True
    ).start()


def run_direct():
    threading.Thread(
        target=direct_launch,
        daemon=True
    ).start()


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
            bg=master.cget("bg"),
            highlightthickness=0,
            bd=0,
            takefocus=1,
        )
        self.var.trace_add("write", self._redraw)
        self.bind("<Button-1>", self._toggle)
        self.bind("<space>", self._toggle)
        self._redraw()

    def _redraw(self, *args):
        self.delete("all")
        s = self.scale
        b = self.box
        p = self.pad
        cx = self.winfo_reqwidth() // 2
        cy = self.winfo_reqheight() // 2
        x0 = p
        y0 = cy - b // 2
        x1 = x0 + b
        y1 = y0 + b
        self.create_rectangle(
            x0, y0, x1, y1,
            fill="white",
            outline="#6b6b6b",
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

    global custom_rate_var
    global custom_rate_entry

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
        padx=10 * scale
    )

    btn1 = tk.Button(
        btn_frame,
        text="更新汇率并启动游戏",
        width=100,
        height=2,
        command=run_update
    )
    btn1.pack(
        pady=10 * scale
    )

    btn2 = tk.Button(
        btn_frame,
        text="直接启动游戏",
        width=100,
        height=2,
        command=run_direct
    )
    btn2.pack(
        pady=10 * scale
    )

    # 自定义汇率区域

    custom_frame = tk.Frame(btn_frame)

    custom_frame.pack(
        pady=20 * scale
    )

    custom_rate_var = tk.BooleanVar()


    custom_check = ScaledCheckbutton(
        custom_frame,
        text="使用自定义汇率（输入10000日元的兑换金额）",
        variable=custom_rate_var,
        scale=scale
    )

    custom_check.pack(
        side=tk.LEFT
    )



    custom_rate_entry = tk.Entry(
        custom_frame,
        width=76
    )

    custom_rate_entry.pack(
        side=tk.LEFT
    )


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

    # 重定向 print

    sys.stdout = RedirectOutput(output)
    sys.stderr = RedirectOutput(output)

    def on_close():
        music_player.destroy()
        root.destroy()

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
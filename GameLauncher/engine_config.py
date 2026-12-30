# -*- coding: utf-8 -*-
"""Siglus 引擎环境设置模块（复刻官方 Config.exe，不含视频播放方式）。

负责读写 1st_beat\\savedata_recompile\\system.ini 中的 6 项 Direct3D / DirectSound 兼容选项，
并在保存时保留原有的 #MOVIE_TYPE 等未在界面中展示的配置项。
"""

import re
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

SYSTEM_INI_REL = Path("1st_beat") / "savedata_recompile" / "system.ini"

DEFAULT_CONFIG = {
    "D3D.ADAPTER_NO": 0,
    "D3D.HARDWARE_VERTEX": 1,
    "D3D.PRESENT_INTERVAL": 1,
    "D3D.USE_MIPMAP": 1,
    "D3D.WIPE_BUFFER_COUNT": 2,
    "DS.PLAY_SILENT_SOUND": 0,
}

DEFAULT_MOVIE_TYPE = 1

KEY_ORDER = (
    "D3D.ADAPTER_NO",
    "D3D.HARDWARE_VERTEX",
    "D3D.PRESENT_INTERVAL",
    "D3D.USE_MIPMAP",
    "D3D.WIPE_BUFFER_COUNT",
    "DS.PLAY_SILENT_SOUND",
    "MOVIE_TYPE",
)

_LINE_RE = re.compile(r"^\s*#([A-Za-z0-9_.]+)\s*=\s*(-?\d+)\s*$")

DEFAULT_HINT_TEXT = (
    "本页面为 Siglus 引擎底层兼容设置（对应官方 Config.exe）。\n"
    "游戏运行正常时无需修改；将鼠标悬停或选中任意选项可查看详细说明。"
)

OPTION_DESCRIPTIONS = {
    "D3D.ADAPTER_NO": (
        "【Direct3D 显示适配器编号】\n"
        "指定创建 Direct3D 设备时使用的显卡/显示器适配器编号（0~15）。"
        "多显示器或双显卡环境下若出现画面异常，可尝试调整此数值。（默认：0）"
    ),
    "D3D.HARDWARE_VERTEX": (
        "【硬件顶点处理】\n"
        "使用显卡硬件进行顶点计算以提升渲染速度。"
        "若画面出现错乱、花屏或异常崩溃，可尝试取消勾选改用软件顶点处理。（默认：开）"
    ),
    "D3D.PRESENT_INTERVAL": (
        "【绘制时等待垂直同步】\n"
        "使画面刷新与显示器垂直同步（VSync），防止画面撕裂。"
        "若出现明显卡顿或画面异常抖动，可尝试取消勾选。（默认：开）"
    ),
    "D3D.USE_MIPMAP": (
        "【使用 Mipmap 纹理过滤】\n"
        "启用 Mipmap 使立绘与贴图缩放时过渡更平滑。"
        "若在部分显卡上出现画面黑屏或贴图异常，可尝试取消勾选。（默认：开）"
    ),
    "D3D.WIPE_BUFFER_COUNT": (
        "【转场缓冲（Wipe Buffer）枚数】\n"
        "指定画面转场效果使用的显存缓冲区数量。"
        "若提示「显存不足」等相关错误，可将其从 2 枚减少为 1 枚。（默认：2 枚）"
    ),
    "DS.PLAY_SILENT_SOUND": (
        "【后台持续播放静音】\n"
        "在后台通过 DirectSound 持续播放无声流。"
        "若切换语音/音效时出现轻微“噼啪”爆音，可尝试勾选此项。（默认：关）"
    ),
    "RESET": (
        "【恢复默认】\n"
        "将上方所有选项恢复为 Siglus 引擎官方出厂默认值（需点击「保存设置」写入文件）。"
    ),
    "SAVE": (
        "【保存设置】\n"
        "将当前设置写入 1st_beat\\savedata_recompile\\system.ini，下次启动游戏时生效。"
    ),
}


def load_system_ini(ini_path):
    """读取 system.ini，返回 (values_dict, extra_lines, file_exists)。"""
    values = dict(DEFAULT_CONFIG)
    values["MOVIE_TYPE"] = DEFAULT_MOVIE_TYPE
    extra_lines = []
    ini_path = Path(ini_path)

    if not ini_path.is_file():
        return values, extra_lines, False

    try:
        raw_text = ini_path.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return values, extra_lines, False

    for line in raw_text.splitlines():
        m = _LINE_RE.match(line)
        if m:
            key, raw_val = m.group(1), int(m.group(2))
            if key == "D3D.ADAPTER_NO":
                values[key] = max(0, min(15, raw_val))
            elif key == "D3D.WIPE_BUFFER_COUNT":
                values[key] = 1 if raw_val == 1 else 2
            elif key in (
                "D3D.HARDWARE_VERTEX",
                "D3D.PRESENT_INTERVAL",
                "D3D.USE_MIPMAP",
                "DS.PLAY_SILENT_SOUND",
            ):
                values[key] = 1 if raw_val != 0 else 0
            elif key == "MOVIE_TYPE":
                values[key] = raw_val
            else:
                extra_lines.append(line)
        elif line.strip():
            extra_lines.append(line)

    return values, extra_lines, True


def save_system_ini(ini_path, values, extra_lines=None):
    """将配置以 Siglus 原生格式（ASCII/UTF-8 无 BOM + CRLF）写入 system.ini。"""
    ini_path = Path(ini_path)
    ini_path.parent.mkdir(parents=True, exist_ok=True)

    # 读取现有文件以保留 #MOVIE_TYPE 和其他未知行
    existing_vals, existing_extra, exists = load_system_ini(ini_path)
    movie_type = existing_vals.get("MOVIE_TYPE", DEFAULT_MOVIE_TYPE)
    if "MOVIE_TYPE" in values:
        movie_type = values["MOVIE_TYPE"]

    merged = dict(DEFAULT_CONFIG)
    merged.update(values)
    merged["MOVIE_TYPE"] = movie_type

    lines = [f"#{k} = {int(merged[k])}" for k in KEY_ORDER]
    extras = extra_lines if extra_lines is not None else (existing_extra if exists else [])
    for line in extras:
        if line.strip():
            lines.append(line.strip())

    content = "\r\n".join(lines)
    ini_path.write_bytes(content.encode("utf-8"))


class ScaledRadiobutton(tk.Canvas):
    """原生 tk.Radiobutton 的圆点在 Windows 高 DPI 下不缩放，用 Canvas 自绘等比缩放单选框。"""

    def __init__(self, master, text="", variable=None, value=0, scale=1.0):
        self.var = variable if variable is not None else tk.IntVar()
        self.value = value
        self.scale = scale
        self.text = text
        self.font = tkfont.nametofont("TkDefaultFont")
        self._base_bg = master.cget("bg")
        self.dia = max(6, round(13 * scale))
        self.gap = round(5 * scale)
        self.pad = round(2 * scale)
        text_w = self.font.measure(text)
        w = self.dia + self.gap + text_w + 2 * self.pad
        h = max(self.dia, self.font.metrics("linespace")) + 2 * self.pad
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
        self.bind("<Button-1>", self._select)
        self.bind("<space>", self._select)
        self._redraw()

    def set_bg(self, bg):
        self.config(bg=bg)

    def _redraw(self, *args):
        self.delete("all")
        s = self.scale
        d = self.dia
        p = self.pad
        cy = self.winfo_reqheight() // 2
        x0 = p
        y0 = cy - d // 2
        x1 = x0 + d
        y1 = y0 + d
        selected = self.var.get() == self.value
        self.create_oval(
            x0, y0, x1, y1,
            fill="white",
            outline="#0078D7" if selected else "#6b6b6b",
            width=max(1, round(1.2 * s)),
        )
        if selected:
            inset = max(2, round(d * 0.27))
            self.create_oval(
                x0 + inset, y0 + inset,
                x1 - inset, y1 - inset,
                fill="#0078D7",
                outline="",
            )
        self.create_text(
            x1 + self.gap,
            cy,
            text=self.text,
            anchor="w",
            font=self.font,
            fill="black",
        )

    def _select(self, event=None):
        self.var.set(self.value)
        if event is not None:
            self.focus_set()
        return "break"


class EngineConfigTab:
    """“环境设置”选项卡界面与逻辑。"""

    def __init__(self, parent, root, scale, base_dir, checkbutton_cls):
        self.root = root
        self.scale = scale
        self.base_dir = Path(base_dir)
        self.ini_path = self.base_dir / SYSTEM_INI_REL
        self.checkbutton_cls = checkbutton_cls

        self._extra_lines = []
        self._movie_type = DEFAULT_MOVIE_TYPE
        self._focus_idx = 0
        self._highlight_active = False
        self._saved_styles = {}

        # Tk 变量
        self.adapter_var = tk.IntVar(value=DEFAULT_CONFIG["D3D.ADAPTER_NO"])
        self.hw_vertex_var = tk.BooleanVar(value=bool(DEFAULT_CONFIG["D3D.HARDWARE_VERTEX"]))
        self.vsync_var = tk.BooleanVar(value=bool(DEFAULT_CONFIG["D3D.PRESENT_INTERVAL"]))
        self.mipmap_var = tk.BooleanVar(value=bool(DEFAULT_CONFIG["D3D.USE_MIPMAP"]))
        self.wipe_var = tk.IntVar(value=DEFAULT_CONFIG["D3D.WIPE_BUFFER_COUNT"])
        self.silent_sound_var = tk.BooleanVar(value=bool(DEFAULT_CONFIG["DS.PLAY_SILENT_SOUND"]))

        self._build_ui(parent)
        self.reload_from_disk()

    def _s(self, px):
        return round(px * self.scale)

    def _build_ui(self, parent):
        margin = self._s(10)
        parent_bg = parent.winfo_toplevel().cget("bg")

        outer = tk.Frame(parent, bg=parent_bg)
        outer.pack(fill=tk.BOTH, expand=True, padx=margin, pady=margin)

        # ===== 顶部路径栏 =====
        path_frame = tk.Frame(outer, bg=parent_bg)
        path_frame.pack(fill=tk.X, pady=(0, self._s(6)))

        tk.Label(
            path_frame,
            text=f"配置文件：{SYSTEM_INI_REL}",
            bg=parent_bg,
            fg="#333333",
            anchor="w",
        ).pack(side=tk.LEFT)

        self.file_badge_label = tk.Label(
            path_frame,
            text="",
            bg=parent_bg,
            fg="#666666",
            anchor="e",
        )
        self.file_badge_label.pack(side=tk.RIGHT)

        # ===== Direct3D 设置分组 =====
        d3d_group = tk.LabelFrame(
            outer,
            text=" Direct3D 图形设置 ",
            bg=parent_bg,
            padx=self._s(12),
            pady=self._s(6),
        )
        d3d_group.pack(fill=tk.X, pady=(0, self._s(6)))

        # 第一行：显示适配器编号 + 转场缓冲枚数（左右排布，紧凑不拥挤）
        row_top = tk.Frame(d3d_group, bg=parent_bg)
        row_top.pack(fill=tk.X, pady=(0, self._s(4)))

        self.adapter_row = tk.Frame(row_top, bg=parent_bg, padx=self._s(4), pady=self._s(2))
        self.adapter_row.pack(side=tk.LEFT)
        tk.Label(
            self.adapter_row,
            text="显示适配器编号：",
            bg=parent_bg,
        ).pack(side=tk.LEFT)
        self.adapter_spin = tk.Spinbox(
            self.adapter_row,
            from_=0,
            to=15,
            width=4,
            textvariable=self.adapter_var,
            state="readonly",
            readonlybackground="white",
        )
        self.adapter_spin.pack(side=tk.LEFT, padx=(self._s(2), 0))
        self._bind_desc(self.adapter_row, "D3D.ADAPTER_NO")
        self._bind_desc(self.adapter_spin, "D3D.ADAPTER_NO")

        self.wipe_row = tk.Frame(row_top, bg=parent_bg, padx=self._s(4), pady=self._s(2))
        self.wipe_row.pack(side=tk.RIGHT)
        tk.Label(
            self.wipe_row,
            text="转场缓冲（Wipe Buffer）枚数：",
            bg=parent_bg,
        ).pack(side=tk.LEFT)
        self.wipe_radio_1 = ScaledRadiobutton(
            self.wipe_row,
            text="1 枚",
            variable=self.wipe_var,
            value=1,
            scale=self.scale,
        )
        self.wipe_radio_1.pack(side=tk.LEFT, padx=(self._s(2), self._s(8)))
        self.wipe_radio_2 = ScaledRadiobutton(
            self.wipe_row,
            text="2 枚（默认）",
            variable=self.wipe_var,
            value=2,
            scale=self.scale,
        )
        self.wipe_radio_2.pack(side=tk.LEFT)
        for w in (self.wipe_row, self.wipe_radio_1, self.wipe_radio_2):
            self._bind_desc(w, "D3D.WIPE_BUFFER_COUNT")

        # 三个 Direct3D 勾选框
        self.hw_vertex_chk = self.checkbutton_cls(
            d3d_group,
            text="使用硬件顶点处理（默认：开）",
            variable=self.hw_vertex_var,
            scale=self.scale,
        )
        self.hw_vertex_chk.pack(anchor="w", pady=self._s(2))
        self._bind_desc(self.hw_vertex_chk, "D3D.HARDWARE_VERTEX")

        self.vsync_chk = self.checkbutton_cls(
            d3d_group,
            text="绘制时等待垂直同步（默认：开）",
            variable=self.vsync_var,
            scale=self.scale,
        )
        self.vsync_chk.pack(anchor="w", pady=self._s(2))
        self._bind_desc(self.vsync_chk, "D3D.PRESENT_INTERVAL")

        self.mipmap_chk = self.checkbutton_cls(
            d3d_group,
            text="使用 Mipmap 纹理过滤（默认：开）",
            variable=self.mipmap_var,
            scale=self.scale,
        )
        self.mipmap_chk.pack(anchor="w", pady=self._s(2))
        self._bind_desc(self.mipmap_chk, "D3D.USE_MIPMAP")

        # ===== DirectSound 设置分组 =====
        ds_group = tk.LabelFrame(
            outer,
            text=" DirectSound 音频设置 ",
            bg=parent_bg,
            padx=self._s(12),
            pady=self._s(6),
        )
        ds_group.pack(fill=tk.X, pady=(0, self._s(6)))

        self.silent_sound_chk = self.checkbutton_cls(
            ds_group,
            text="在后台持续播放静音（默认：关）",
            variable=self.silent_sound_var,
            scale=self.scale,
        )
        self.silent_sound_chk.pack(anchor="w", pady=self._s(2))
        self._bind_desc(self.silent_sound_chk, "DS.PLAY_SILENT_SOUND")

        # ===== 选项说明区域 =====
        desc_group = tk.LabelFrame(
            outer,
            text=" 选项说明 ",
            bg=parent_bg,
            padx=self._s(10),
            pady=self._s(6),
        )
        desc_group.pack(fill=tk.BOTH, expand=True, pady=(0, self._s(8)))

        self.desc_label = tk.Label(
            desc_group,
            text=DEFAULT_HINT_TEXT,
            bg=parent_bg,
            fg="#333333",
            anchor="nw",
            justify=tk.LEFT,
            wraplength=self._s(630),
        )
        self.desc_label.pack(fill=tk.BOTH, expand=True)

        # ===== 底部操作栏 =====
        bottom_bar = tk.Frame(outer, bg=parent_bg)
        bottom_bar.pack(fill=tk.X)

        self.status_label = tk.Label(
            bottom_bar,
            text="",
            bg=parent_bg,
            fg="#1B4F72",
            anchor="w",
        )
        self.status_label.pack(side=tk.LEFT, fill=tk.X, expand=True)

        self.save_btn = tk.Button(
            bottom_bar,
            text="保存设置",
            width=14,
            command=self.save_to_disk,
        )
        self.save_btn.pack(side=tk.RIGHT, padx=(self._s(8), 0))
        self._bind_desc(self.save_btn, "SAVE")

        self.reset_btn = tk.Button(
            bottom_bar,
            text="恢复默认",
            width=14,
            command=self.reset_defaults,
        )
        self.reset_btn.pack(side=tk.RIGHT)
        self._bind_desc(self.reset_btn, "RESET")

        # 手柄导航项顺序（与视觉顺序一致）：
        # 0: 显示适配器编号   1: 转场缓冲枚数
        # 2: 硬件顶点处理     3: 垂直同步
        # 4: Mipmap          5: 后台静音
        # 6: 恢复默认         7: 保存设置
        self._nav_items = [
            ("D3D.ADAPTER_NO", self.adapter_row),
            ("D3D.WIPE_BUFFER_COUNT", self.wipe_row),
            ("D3D.HARDWARE_VERTEX", self.hw_vertex_chk),
            ("D3D.PRESENT_INTERVAL", self.vsync_chk),
            ("D3D.USE_MIPMAP", self.mipmap_chk),
            ("DS.PLAY_SILENT_SOUND", self.silent_sound_chk),
            ("RESET", self.reset_btn),
            ("SAVE", self.save_btn),
        ]

    def _bind_desc(self, widget, key):
        widget.bind("<Enter>", lambda _e, k=key: self._show_desc(k), add="+")
        widget.bind("<FocusIn>", lambda _e, k=key: self._show_desc(k), add="+")

    def _show_desc(self, key):
        text = OPTION_DESCRIPTIONS.get(key, DEFAULT_HINT_TEXT)
        if self.desc_label.cget("text") != text:
            self.desc_label.config(text=text)

    def _collect_values(self):
        try:
            adapter = max(0, min(15, int(self.adapter_var.get())))
        except (TypeError, ValueError, tk.TclError):
            adapter = DEFAULT_CONFIG["D3D.ADAPTER_NO"]
        return {
            "D3D.ADAPTER_NO": adapter,
            "D3D.HARDWARE_VERTEX": 1 if self.hw_vertex_var.get() else 0,
            "D3D.PRESENT_INTERVAL": 1 if self.vsync_var.get() else 0,
            "D3D.USE_MIPMAP": 1 if self.mipmap_var.get() else 0,
            "D3D.WIPE_BUFFER_COUNT": 1 if self.wipe_var.get() == 1 else 2,
            "DS.PLAY_SILENT_SOUND": 1 if self.silent_sound_var.get() else 0,
            "MOVIE_TYPE": self._movie_type,
        }

    def _apply_values(self, values):
        self.adapter_var.set(int(values.get("D3D.ADAPTER_NO", 0)))
        self.hw_vertex_var.set(bool(values.get("D3D.HARDWARE_VERTEX", 1)))
        self.vsync_var.set(bool(values.get("D3D.PRESENT_INTERVAL", 1)))
        self.mipmap_var.set(bool(values.get("D3D.USE_MIPMAP", 1)))
        self.wipe_var.set(1 if values.get("D3D.WIPE_BUFFER_COUNT", 2) == 1 else 2)
        self.silent_sound_var.set(bool(values.get("DS.PLAY_SILENT_SOUND", 0)))

    def reload_from_disk(self):
        values, extra_lines, exists = load_system_ini(self.ini_path)
        self._extra_lines = extra_lines
        self._movie_type = values.get("MOVIE_TYPE", DEFAULT_MOVIE_TYPE)
        self._apply_values(values)
        if exists:
            self.file_badge_label.config(text="状态：已读取现有配置", fg="#2E7D32")
        else:
            self.file_badge_label.config(text="状态：尚未创建（显示默认值）", fg="#666666")

    def reset_defaults(self):
        self._apply_values(DEFAULT_CONFIG)
        self.status_label.config(text="已恢复默认设置，点击「保存设置」写入文件。", fg="#8A5A00")

    def save_to_disk(self):
        try:
            save_system_ini(self.ini_path, self._collect_values(), self._extra_lines)
            self.file_badge_label.config(text="状态：已读取现有配置", fg="#2E7D32")
            self.status_label.config(text="设置已保存，下次启动游戏时生效。", fg="#2E7D32")
        except Exception as e:
            self.status_label.config(text=f"保存失败：{e}", fg="#C62828")

    # ===== 手柄导航接口 =====

    def clear_gamepad_focus(self):
        self._highlight_active = False
        for _key, widget in self._nav_items:
            if hasattr(widget, "set_gamepad_focus"):
                widget.set_gamepad_focus(False)
            elif widget in self._saved_styles:
                try:
                    widget.config(**self._saved_styles[widget])
                except Exception:
                    pass
                if isinstance(widget, tk.Frame):
                    base_bg = self._saved_styles[widget].get("bg")
                    if base_bg is not None:
                        for child in widget.winfo_children():
                            if isinstance(child, (tk.Label, ScaledRadiobutton)):
                                try:
                                    child.config(bg=base_bg)
                                except Exception:
                                    pass

    def _apply_focus(self, index):
        self.clear_gamepad_focus()
        index = max(0, min(len(self._nav_items) - 1, index))
        self._focus_idx = index
        self._highlight_active = True
        key, widget = self._nav_items[index]
        self._show_desc(key)

        if hasattr(widget, "set_gamepad_focus"):
            widget.set_gamepad_focus(True)
            widget.focus_set()
            return

        if widget not in self._saved_styles:
            saved = {}
            try:
                saved["bg"] = widget.cget("bg")
            except Exception:
                pass
            self._saved_styles[widget] = saved

        try:
            hl_bg = "#CCE4F7" if isinstance(widget, tk.Button) else "#E5F1FB"
            widget.config(bg=hl_bg)
            if isinstance(widget, tk.Frame):
                for child in widget.winfo_children():
                    if isinstance(child, (tk.Label, ScaledRadiobutton)):
                        try:
                            child.config(bg=hl_bg)
                        except Exception:
                            pass
            widget.focus_set()
        except Exception:
            pass

    def handle_gamepad_event(self, ev):
        if not self._highlight_active and ev in ("UP", "DOWN", "DPAD_LEFT", "DPAD_RIGHT", "LS_LEFT", "LS_RIGHT", "A"):
            self._apply_focus(self._focus_idx)
            if ev != "A":
                return

        idx = self._focus_idx
        if ev == "UP":
            if idx in (0, 1):
                self._apply_focus(7)
            elif idx == 2:
                self._apply_focus(0)
            elif idx in (6, 7):
                self._apply_focus(5)
            else:
                self._apply_focus(idx - 1)
        elif ev == "DOWN":
            if idx in (0, 1):
                self._apply_focus(2)
            elif idx == 5:
                self._apply_focus(7)
            elif idx in (6, 7):
                self._apply_focus(0)
            else:
                self._apply_focus(idx + 1)
        elif ev in ("DPAD_LEFT", "LS_LEFT"):
            if idx == 0:
                self.adapter_var.set(max(0, self.adapter_var.get() - 1))
            elif idx == 1:
                self.wipe_var.set(1)
            elif idx == 7:
                self._apply_focus(6)
            elif idx == 6:
                self._apply_focus(7)
        elif ev in ("DPAD_RIGHT", "LS_RIGHT"):
            if idx == 0:
                self.adapter_var.set(min(15, self.adapter_var.get() + 1))
            elif idx == 1:
                self.wipe_var.set(2)
            elif idx == 6:
                self._apply_focus(7)
            elif idx == 7:
                self._apply_focus(6)
        elif ev == "A":
            _key, widget = self._nav_items[idx]
            if idx == 0:
                self._apply_focus(1)
            elif idx == 1:
                self.wipe_var.set(2 if self.wipe_var.get() == 1 else 1)
            elif hasattr(widget, "toggle"):
                widget.toggle()
            elif isinstance(widget, tk.Button):
                widget.invoke()

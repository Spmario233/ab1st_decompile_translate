# -*- coding: utf-8 -*-
"""Windows XInput 手柄支持模块（纯 ctypes，无第三方依赖）。

负责：
1. 动态加载系统内置 XInput DLL（xinput1_4 -> xinput1_3 -> xinput9_1_0）。
2. 仅在启动器窗口处于前台激活状态时轮询手柄输入，避免游戏运行期间后台误触。
3. 提供按键沿触发、方向键/摇杆防抖连发，以及三个选项卡的统一手柄交互控制。
"""

import ctypes
import time
import tkinter as tk

# XInput 按键位掩码
XINPUT_GAMEPAD_DPAD_UP = 0x0001
XINPUT_GAMEPAD_DPAD_DOWN = 0x0002
XINPUT_GAMEPAD_DPAD_LEFT = 0x0004
XINPUT_GAMEPAD_DPAD_RIGHT = 0x0008
XINPUT_GAMEPAD_START = 0x0010
XINPUT_GAMEPAD_BACK = 0x0020
XINPUT_GAMEPAD_LEFT_SHOULDER = 0x0100
XINPUT_GAMEPAD_RIGHT_SHOULDER = 0x0200
XINPUT_GAMEPAD_A = 0x1000
XINPUT_GAMEPAD_B = 0x2000
XINPUT_GAMEPAD_X = 0x4000
XINPUT_GAMEPAD_Y = 0x8000

ERROR_SUCCESS = 0
GA_ROOT = 2

LEFT_STICK_DEADZONE = 12000
RIGHT_STICK_DEADZONE = 10000
TRIGGER_THRESHOLD = 100

POLL_INTERVAL_MS = 25
DIR_INITIAL_DELAY = 0.36
DIR_REPEAT_INTERVAL = 0.11
SCROLL_REPEAT_INTERVAL = 0.09
TRIGGER_REPEAT_INTERVAL = 0.16


class XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]


class XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_uint32),
        ("Gamepad", XINPUT_GAMEPAD),
    ]


def _load_xinput_get_state():
    """按优先级动态加载系统 XInput DLL，返回 XInputGetState 函数或 None。"""
    for dll_name in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
        try:
            dll = ctypes.windll.LoadLibrary(dll_name)
            fn = dll.XInputGetState
            fn.argtypes = [ctypes.c_uint32, ctypes.POINTER(XINPUT_STATE)]
            fn.restype = ctypes.c_uint32
            return fn
        except OSError:
            continue
    return None


def _is_window_foreground(root):
    """检查 Tk 顶层窗口当前是否为 Windows 前台激活窗口。"""
    try:
        hwnd = root.winfo_id()
        if not hwnd:
            return False
        user32 = ctypes.windll.user32
        top_hwnd = user32.GetAncestor(hwnd, GA_ROOT) or hwnd
        fg_hwnd = user32.GetForegroundWindow()
        return bool(fg_hwnd) and (fg_hwnd == top_hwnd or fg_hwnd == hwnd)
    except Exception:
        return False


class XInputPoller:
    """封装 XInput 状态读取、连接检测与按键边沿/连发逻辑。"""

    def __init__(self, get_state_fn=None):
        self._get_state = get_state_fn if get_state_fn is not None else _load_xinput_get_state()
        self.connected = False
        self.active_index = None
        self._prev_buttons = 0
        self._repeat_next = {}

    @property
    def available(self):
        return self._get_state is not None

    def reset_input_state(self):
        """窗口失焦或手柄断开时重置连发计时，防止重新聚焦时误触发残留按键。"""
        self._repeat_next.clear()

    def _read_first_connected(self):
        if self._get_state is None:
            return None, None
        state = XINPUT_STATE()
        # 优先检查当前已连接的手柄槽位，减少多余调用
        order = list(range(4))
        if self.active_index in order:
            order.remove(self.active_index)
            order.insert(0, self.active_index)

        for idx in order:
            try:
                res = self._get_state(idx, ctypes.byref(state))
            except Exception:
                return None, None
            if res == ERROR_SUCCESS:
                return idx, state
        return None, None

    def poll(self, allow_events=True, now=None):
        """轮询一次手柄状态，返回 (connected: bool, events: list[str])。"""
        if now is None:
            now = time.monotonic()

        idx, state = self._read_first_connected()
        if state is None:
            self.connected = False
            self.active_index = None
            self._prev_buttons = 0
            self._repeat_next.clear()
            return False, []

        self.connected = True
        self.active_index = idx
        gp = state.Gamepad
        buttons = int(gp.wButtons)

        if not allow_events:
            # 后台运行时仅同步按钮状态并清空连发，切回前台时不会误触
            self._prev_buttons = buttons
            self._repeat_next.clear()
            return True, []

        pressed = buttons & ~self._prev_buttons
        self._prev_buttons = buttons
        events = []

        # 1. 单次边沿触发的功能键
        edge_map = (
            (XINPUT_GAMEPAD_A, "A"),
            (XINPUT_GAMEPAD_B, "B"),
            (XINPUT_GAMEPAD_X, "X"),
            (XINPUT_GAMEPAD_Y, "Y"),
            (XINPUT_GAMEPAD_LEFT_SHOULDER, "LB"),
            (XINPUT_GAMEPAD_RIGHT_SHOULDER, "RB"),
            (XINPUT_GAMEPAD_START, "START"),
            (XINPUT_GAMEPAD_BACK, "BACK"),
        )
        for mask, name in edge_map:
            if pressed & mask:
                events.append(name)

        # 2. 方向键与左摇杆（带首次延迟 + 连发）
        #    将十字键左右与左摇杆左右分开，避免在音乐列表上下选曲时左摇杆轻微偏移误触切歌
        active_dirs = {
            "UP": bool(buttons & XINPUT_GAMEPAD_DPAD_UP) or gp.sThumbLY > LEFT_STICK_DEADZONE,
            "DOWN": bool(buttons & XINPUT_GAMEPAD_DPAD_DOWN) or gp.sThumbLY < -LEFT_STICK_DEADZONE,
            "DPAD_LEFT": bool(buttons & XINPUT_GAMEPAD_DPAD_LEFT),
            "DPAD_RIGHT": bool(buttons & XINPUT_GAMEPAD_DPAD_RIGHT),
            "LS_LEFT": gp.sThumbLX < -LEFT_STICK_DEADZONE,
            "LS_RIGHT": gp.sThumbLX > LEFT_STICK_DEADZONE,
        }
        for name, is_held in active_dirs.items():
            if is_held:
                next_t = self._repeat_next.get(name)
                if next_t is None:
                    events.append(name)
                    self._repeat_next[name] = now + DIR_INITIAL_DELAY
                elif now >= next_t:
                    events.append(name)
                    self._repeat_next[name] = now + DIR_REPEAT_INTERVAL
            else:
                self._repeat_next.pop(name, None)

        # 3. 右摇杆（上下用于滚屏，左右用于横向音量滑块）
        active_rstick = {
            "R_UP": gp.sThumbRY > RIGHT_STICK_DEADZONE,
            "R_DOWN": gp.sThumbRY < -RIGHT_STICK_DEADZONE,
            "R_LEFT": gp.sThumbRX < -RIGHT_STICK_DEADZONE,
            "R_RIGHT": gp.sThumbRX > RIGHT_STICK_DEADZONE,
        }
        for name, is_held in active_rstick.items():
            if is_held:
                next_t = self._repeat_next.get(name)
                if next_t is None or now >= next_t:
                    events.append(name)
                    self._repeat_next[name] = now + SCROLL_REPEAT_INTERVAL
            else:
                self._repeat_next.pop(name, None)

        # 4. 扳机键 LT / RT（音乐快退/快进 或 自定义汇率快速增减）
        active_triggers = {
            "LT": gp.bLeftTrigger > TRIGGER_THRESHOLD,
            "RT": gp.bRightTrigger > TRIGGER_THRESHOLD,
        }
        for name, is_held in active_triggers.items():
            if is_held:
                next_t = self._repeat_next.get(name)
                if next_t is None:
                    events.append(name)
                    self._repeat_next[name] = now + DIR_INITIAL_DELAY
                elif now >= next_t:
                    events.append(name)
                    self._repeat_next[name] = now + TRIGGER_REPEAT_INTERVAL
            else:
                self._repeat_next.pop(name, None)

        return True, events


class GamepadController:
    """将 XInput 事件绑定到 GameLauncher 三个选项卡的交互控制器。"""

    HINT_BY_TAB = {
        0: "手柄已连接  |  LB/RB 切换标签  |  方向键 选择  |  A 确认  |  右摇杆 滚屏",
        1: "手柄已连接  |  LB/RB 切换标签  |  ↑↓ 选曲  |  A 播放  |  X 暂停  |  B 停止  |  十字键←→ 切歌  |  Y 循环  |  LT/RT 进度  |  右摇杆←→ 音量",
        2: "手柄已连接  |  LB/RB 切换标签  |  ↑↓ 选择选项  |  ←→ 调整数值  |  A 勾选/确认",
        3: "手柄已连接  |  LB/RB 切换标签  |  摇杆/方向键 滚动文本",
    }

    def __init__(
        self,
        root,
        notebook,
        launch_items,
        output_text,
        music_player,
        about_text,
        hint_label,
        engine_config=None,
        poller=None,
    ):
        """
        launch_items: 长度为 4 或 5 的列表，按顺序对应“启动游戏”页的可交互项：
          [btn_window, btn_fullscreen, chk_update_rate, chk_custom_rate, entry_custom_rate]
        """
        self.root = root
        self.notebook = notebook
        self.launch_items = list(launch_items)
        self.output_text = output_text
        self.music_player = music_player
        self.engine_config = engine_config
        self.about_text = about_text
        self.hint_label = hint_label

        self.poller = poller if poller is not None else XInputPoller()
        self._after_id = None
        self._destroyed = False
        self._hint_visible = False

        self._focus_idx = 0
        self._highlight_active = False
        self._saved_styles = {}

        # 鼠标点击或切标签时同步/清除手柄高亮状态
        self.notebook.bind("<<NotebookTabChanged>>", self._on_tab_changed, add="+")
        self.root.bind("<Button-1>", self._on_mouse_click, add="+")

    def start(self):
        if not self.poller.available:
            return
        self._schedule_poll()

    def destroy(self):
        self._destroyed = True
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        self._clear_highlight()

    def _schedule_poll(self):
        if self._destroyed:
            return
        self._after_id = self.root.after(POLL_INTERVAL_MS, self._poll_tick)

    def _poll_tick(self):
        self._after_id = None
        if self._destroyed:
            return

        is_fg = _is_window_foreground(self.root)
        connected, events = self.poller.poll(allow_events=is_fg)
        self._update_hint(connected)

        if connected and is_fg and events:
            for ev in events:
                self.handle_event(ev)

        self._schedule_poll()

    def _current_tab_index(self):
        try:
            current = self.notebook.select()
            return self.notebook.index(current)
        except Exception:
            return 0

    def _update_hint(self, connected):
        if self.hint_label is None:
            return
        if connected:
            tab_idx = self._current_tab_index()
            text = self.HINT_BY_TAB.get(tab_idx, self.HINT_BY_TAB[0])
            if self.hint_label.cget("text") != text:
                self.hint_label.config(text=text)
            if not self._hint_visible:
                self.hint_label.pack(
                    side=tk.BOTTOM,
                    fill=tk.X,
                    before=self.notebook,
                )
                self._hint_visible = True
        else:
            if self._hint_visible:
                self.hint_label.pack_forget()
                self._hint_visible = False
            if self._highlight_active:
                self._clear_highlight()
            if self.engine_config is not None:
                self.engine_config.clear_gamepad_focus()

    def _on_tab_changed(self, event=None):
        tab_idx = self._current_tab_index()
        if self._hint_visible:
            text = self.HINT_BY_TAB.get(tab_idx, self.HINT_BY_TAB[0])
            self.hint_label.config(text=text)
        if tab_idx == 0 and self._highlight_active:
            self._apply_highlight(self._focus_idx)
        elif tab_idx != 0:
            self._clear_highlight(keep_active_flag=True)
        if tab_idx != 2 and self.engine_config is not None:
            self.engine_config.clear_gamepad_focus()

    def _on_mouse_click(self, event=None):
        if self._highlight_active:
            self._clear_highlight()
        if self.engine_config is not None:
            self.engine_config.clear_gamepad_focus()

    def _apply_highlight(self, index):
        self._clear_highlight(keep_active_flag=True)
        if not self.launch_items:
            return
        index = max(0, min(len(self.launch_items) - 1, index))
        self._focus_idx = index
        self._highlight_active = True
        widget = self.launch_items[index]

        if hasattr(widget, "set_gamepad_focus"):
            widget.set_gamepad_focus(True)
            widget.focus_set()
            return

        if widget not in self._saved_styles:
            saved = {}
            for key in ("bg", "highlightbackground", "highlightcolor"):
                try:
                    saved[key] = widget.cget(key)
                except Exception:
                    pass
            self._saved_styles[widget] = saved

        try:
            if isinstance(widget, tk.Button):
                widget.config(bg="#CCE4F7")
            else:
                widget.config(bg="#E5F1FB")
            widget.focus_set()
        except Exception:
            pass

    def _clear_highlight(self, keep_active_flag=False):
        if not keep_active_flag:
            self._highlight_active = False
        for widget in self.launch_items:
            if hasattr(widget, "set_gamepad_focus"):
                widget.set_gamepad_focus(False)
            elif widget in self._saved_styles:
                try:
                    widget.config(**self._saved_styles[widget])
                except Exception:
                    pass

    def _adjust_custom_rate(self, delta):
        if len(self.launch_items) < 5:
            return
        entry = self.launch_items[4]
        raw = entry.get().strip()
        try:
            val = int(raw)
        except ValueError:
            val = 500
        val = max(1, min(9999, val + delta))
        entry.delete(0, tk.END)
        entry.insert(0, str(val))

    def _handle_launch_tab(self, ev):
        # 启动游戏页布局：
        # 0: 启动游戏（窗口模式）
        # 1: 启动游戏（全屏模式）
        # 2: 勾选框 - 启动时更新汇率（左下）
        # 3: 勾选框 - 自定义汇率（右下）
        # 4: 输入框 - 自定义汇率金额（右下）
        if ev == "R_UP":
            self.output_text.yview_scroll(-3, "units")
            return
        if ev == "R_DOWN":
            self.output_text.yview_scroll(3, "units")
            return

        if not self._highlight_active and ev in ("UP", "DOWN", "DPAD_LEFT", "DPAD_RIGHT", "LS_LEFT", "LS_RIGHT", "A"):
            self._apply_highlight(self._focus_idx)
            if ev != "A":
                return

        idx = self._focus_idx
        if ev == "UP":
            if idx == 4:
                self._adjust_custom_rate(1)
            elif idx in (2, 3):
                self._apply_highlight(1)
            elif idx == 1:
                self._apply_highlight(0)
            else:
                self._apply_highlight(2)
        elif ev == "DOWN":
            if idx == 4:
                self._adjust_custom_rate(-1)
            elif idx == 0:
                self._apply_highlight(1)
            elif idx == 1:
                self._apply_highlight(2)
            else:
                self._apply_highlight(0)
        elif ev in ("DPAD_LEFT", "LS_LEFT"):
            if idx == 4:
                self._apply_highlight(3)
            elif idx == 3:
                self._apply_highlight(2)
            elif idx == 2:
                self._apply_highlight(4 if len(self.launch_items) >= 5 else 3)
        elif ev in ("DPAD_RIGHT", "LS_RIGHT"):
            if idx == 2:
                self._apply_highlight(3)
            elif idx == 3:
                self._apply_highlight(4 if len(self.launch_items) >= 5 else 2)
            elif idx == 4:
                self._apply_highlight(2)
        elif ev == "LT":
            if idx == 4:
                self._adjust_custom_rate(-10)
        elif ev == "RT":
            if idx == 4:
                self._adjust_custom_rate(10)
        elif ev == "B":
            if idx == 4:
                self._apply_highlight(3)
        elif ev == "A":
            widget = self.launch_items[idx]
            if isinstance(widget, tk.Button):
                widget.invoke()
            elif hasattr(widget, "toggle"):
                widget.toggle()
            elif idx == 4:
                # 在输入框按 A 跳回“自定义汇率”勾选框
                self._apply_highlight(3)

    def _handle_music_tab(self, ev):
        mp = self.music_player
        if mp is None:
            return
        if ev == "UP":
            mp.select_relative(-1)
        elif ev == "DOWN":
            mp.select_relative(1)
        elif ev == "A":
            mp.play_selected()
        elif ev == "X":
            mp.play_pause()
        elif ev == "B":
            mp.stop()
        elif ev == "DPAD_LEFT":
            mp.previous()
        elif ev == "DPAD_RIGHT":
            mp.next()
        elif ev == "Y":
            mp.cycle_order()
        elif ev == "LT":
            mp.seek_relative(-5)
        elif ev == "RT":
            mp.seek_relative(5)
        elif ev == "R_LEFT":
            mp.adjust_volume(-5)
        elif ev == "R_RIGHT":
            mp.adjust_volume(5)

    def _handle_about_tab(self, ev):
        if self.about_text is None:
            return
        if ev in ("UP", "R_UP"):
            self.about_text.yview_scroll(-3, "units")
        elif ev in ("DOWN", "R_DOWN"):
            self.about_text.yview_scroll(3, "units")
        elif ev == "LT":
            self.about_text.yview_scroll(-1, "pages")
        elif ev == "RT":
            self.about_text.yview_scroll(1, "pages")

    def handle_event(self, ev):
        """分发单个手柄事件。"""
        if ev in ("LB", "RB"):
            tabs = self.notebook.tabs()
            if tabs:
                cur = self._current_tab_index()
                nxt = (cur - 1) % len(tabs) if ev == "LB" else (cur + 1) % len(tabs)
                self.notebook.select(tabs[nxt])
            return

        tab_idx = self._current_tab_index()
        if tab_idx == 0:
            self._handle_launch_tab(ev)
        elif tab_idx == 1:
            self._handle_music_tab(ev)
        elif tab_idx == 2:
            if self.engine_config is not None:
                self.engine_config.handle_gamepad_event(ev)
        elif tab_idx == 3:
            self._handle_about_tab(ev)

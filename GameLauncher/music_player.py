# -*- coding: utf-8 -*-
"""简单的音乐播放器模块：读取“注释歌曲”目录下的 MP3 文件并播放。"""

import configparser
import io
import os
import random
import re
import time
from pathlib import Path

# 隐藏 pygame 启动时在控制台输出的版本提示
os.environ.setdefault("PYGAME_HIDE_SUPPORT_PROMPT", "1")

import tkinter as tk
from tkinter import ttk
from tkinter import font as tkfont
from PIL import Image, ImageTk

try:
    import pygame
    from mutagen.mp3 import MP3
    AUDIO_DEPS_READY = True
except Exception:
    pygame = None
    MP3 = None
    AUDIO_DEPS_READY = False

MUSIC_FOLDER_NAME = "注释歌曲"
CONFIG_FILE_NAME = "glconfig.ini"
CONFIG_SECTION_MUSIC = "music"
ORDER_SEQUENTIAL = "顺序播放"
ORDER_SINGLE_LOOP = "单曲循环"
ORDER_RANDOM = "随机播放"
ORDER_MODES = (ORDER_SEQUENTIAL, ORDER_SINGLE_LOOP, ORDER_RANDOM)


def _format_time(ms):
    """把毫秒格式化为 m:ss 或 h:mm:ss。"""
    try:
        ms = int(ms)
    except (TypeError, ValueError):
        ms = 0
    if ms < 0:
        ms = 0

    total_seconds = ms // 1000
    seconds = total_seconds % 60
    minutes = (total_seconds // 60) % 60
    hours = total_seconds // 3600
    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes}:{seconds:02d}"


def load_music_playlist(base_dir):
    """返回当前目录下“注释歌曲”文件夹中的所有 mp3 文件。"""
    music_dir = Path(base_dir) / MUSIC_FOLDER_NAME
    if not music_dir.is_dir():
        return []

    files = []
    for pattern in ("*.mp3", "*.MP3"):
        files.extend(music_dir.glob(pattern))
    # 去重后按文件名排序
    unique = {}
    for path in files:
        if path.is_file():
            unique[str(path)] = path
    return [unique[k] for k in sorted(unique, key=lambda x: Path(x).name.lower())]


def _read_mp3_info(path):
    """读取 MP3 时长和第一张内嵌封面。返回 (时长秒, 封面数据 bytes 或 None)。"""
    if MP3 is None:
        return 0.0, None

    try:
        audio = MP3(path)
        length = float(getattr(audio.info, "length", 0.0))
        cover = None
        if audio.tags is not None:
            for tag in audio.tags.getall("APIC"):
                if getattr(tag, "data", None):
                    cover = bytes(tag.data)
                    break
        return length, cover
    except Exception:
        return 0.0, None


_LRC_TIME_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")


def _lrc_time_to_ms(minutes, seconds, fraction):
    minutes = int(minutes)
    seconds = int(seconds)
    fraction_text = fraction or "0"

    if len(fraction_text) == 2:
        millis = int(fraction_text) * 10
    elif len(fraction_text) == 3:
        millis = int(fraction_text)
    elif len(fraction_text) == 1:
        millis = int(fraction_text) * 100
    else:
        millis = int(fraction_text[:3])

    return minutes * 60000 + seconds * 1000 + millis


def load_lrc_lyrics(mp3_path):
    """读取与 mp3 同名的 .lrc 文件，返回按时间排序的 [(时间ms, 歌词文本)] 列表。"""
    lrc_path = Path(mp3_path).with_suffix(".lrc")
    if not lrc_path.exists():
        return []

    try:
        text = lrc_path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return []

    lyrics = []
    for raw_line in text.splitlines():
        timestamps = []
        for match in _LRC_TIME_RE.finditer(raw_line):
            timestamps.append(
                _lrc_time_to_ms(
                    match.group(1),
                    match.group(2),
                    match.group(3),
                )
            )

        if not timestamps:
            continue

        line_text = _LRC_TIME_RE.sub("", raw_line).strip()
        for timestamp in timestamps:
            lyrics.append((timestamp, line_text))

    # sort 是稳定的，因此同一时间戳的多条歌词仍保持文件中的原始顺序。
    lyrics.sort(key=lambda item: item[0])
    return lyrics


def get_lyrics_at_position(lyrics, position_ms):
    """返回当前时间应显示的全部歌词行；同一时间戳有多条时按顺序返回。"""
    if not lyrics:
        return []

    latest_time = None
    lines = []

    for timestamp, line_text in lyrics:
        if timestamp <= position_ms:
            if latest_time is None or timestamp > latest_time:
                latest_time = timestamp
                lines = [line_text]
            elif timestamp == latest_time:
                lines.append(line_text)
        else:
            break

    return lines


class MusicPlayer:
    """音乐播放选项卡的界面和播放控制。"""

    def __init__(self, parent, root, scale, base_dir):
        self.root = root
        self.scale = scale
        self.base_dir = Path(base_dir)
        self.config_path = self.base_dir / CONFIG_FILE_NAME

        self.playlist = load_music_playlist(self.base_dir)
        self.lyrics = []
        self.has_lrc_file = False
        self.current_index = -1
        self.playing = False
        self.paused = False
        self.order = ORDER_SEQUENTIAL
        self.volume = 1.0
        self._loading_config = True
        self._last_saved_state = None
        self._saved_track_name = ""

        # 以下三个变量用于在 pygame 上维护一个较准确的播放进度。
        self._length_ms = 0
        self._base_pos_ms = 0
        self._play_start_time = time.monotonic()
        self._paused_pos_ms = 0

        self.cover_photo = None
        self.audio_ready = False

        config_loaded_cleanly = self._load_config()
        self._build_ui(parent)

        if AUDIO_DEPS_READY:
            try:
                # 增大音频缓冲，减少播放时出现断断续续的情况。
                pygame.mixer.pre_init(44100, -16, 2, 4096)
                pygame.mixer.init()
                self.audio_ready = True
                self._apply_volume()
                self.status_label.config(text=f"已加载 {len(self.playlist)} 首歌曲")
            except Exception:
                try:
                    pygame.mixer.init()
                    self.audio_ready = True
                    self._apply_volume()
                    self.status_label.config(text=f"已加载 {len(self.playlist)} 首歌曲")
                except Exception as e:
                    self.audio_ready = False
                    self.status_label.config(text=f"音频设备初始化失败：{e}")
        else:
            self.status_label.config(text="缺少 pygame 或 mutagen，无法播放音频")

        self._restore_saved_track()
        self._loading_config = False
        if not config_loaded_cleanly or not self.config_path.is_file():
            self._save_config(force=True)
        else:
            self._last_saved_state = self._get_config_state()

        self.root.after(500, self._poll)

    def _get_config_state(self):
        track_name = ""
        if 0 <= self.current_index < len(self.playlist):
            track_name = self.playlist[self.current_index].name
        volume_percent = max(0, min(100, round(self.volume * 100)))
        return (track_name, self.order, volume_percent)

    def _load_config(self):
        """从 GameLauncher.exe 同级目录的 glconfig.ini 读取音乐播放器设置。"""
        if not self.config_path.is_file():
            return False

        parser = configparser.ConfigParser(interpolation=None)
        try:
            with self.config_path.open("r", encoding="utf-8-sig") as f:
                parser.read_file(f)
        except Exception:
            return False

        if not parser.has_section(CONFIG_SECTION_MUSIC):
            return False

        section = parser[CONFIG_SECTION_MUSIC]
        valid = True

        saved_order = section.get("order", "").strip()
        if saved_order in ORDER_MODES:
            self.order = saved_order
        else:
            valid = False

        saved_volume_raw = section.get("volume", "").strip()
        if saved_volume_raw:
            try:
                percent = max(0, min(100, round(float(saved_volume_raw))))
                self.volume = percent / 100.0
            except (TypeError, ValueError):
                valid = False
        else:
            valid = False

        self._saved_track_name = section.get("track", "").strip()
        return valid

    def _find_track_index_by_name(self, track_name):
        if not track_name or not self.playlist:
            return None
        target = track_name.lower()
        for idx, path in enumerate(self.playlist):
            if path.name.lower() == target:
                return idx
        for idx, path in enumerate(self.playlist):
            if path.stem.lower() == target:
                return idx
        return None

    def _restore_saved_track(self):
        saved_index = self._find_track_index_by_name(self._saved_track_name)
        if saved_index is None:
            return

        if self.audio_ready:
            self._load_track(saved_index, autoplay=False)
        else:
            path = self.playlist[saved_index]
            self.current_index = saved_index
            self.listbox.selection_clear(0, tk.END)
            self.listbox.selection_set(saved_index)
            self.listbox.see(saved_index)
            self._load_cover()
            self._load_lyrics()
            self.title_label.config(text=path.stem)

    def _save_config(self, force=False):
        """将当前曲目、循环模式和音量实时写入 glconfig.ini。"""
        if self._loading_config:
            return

        state = self._get_config_state()
        if not force and state == self._last_saved_state:
            return

        track_name, order_mode, volume_percent = state
        parser = configparser.ConfigParser(interpolation=None)
        if self.config_path.is_file():
            try:
                with self.config_path.open("r", encoding="utf-8-sig") as f:
                    parser.read_file(f)
            except Exception:
                parser = configparser.ConfigParser(interpolation=None)

        if not parser.has_section(CONFIG_SECTION_MUSIC):
            parser.add_section(CONFIG_SECTION_MUSIC)

        parser.set(CONFIG_SECTION_MUSIC, "track", track_name)
        parser.set(CONFIG_SECTION_MUSIC, "order", order_mode)
        parser.set(CONFIG_SECTION_MUSIC, "volume", str(volume_percent))

        try:
            with self.config_path.open("w", encoding="utf-8") as f:
                parser.write(f)
            self._last_saved_state = state
        except Exception:
            pass

    def _build_ui(self, parent):
        margin = round(10 * self.scale)
        cover_size = round(200 * self.scale)

        parent_bg = parent.winfo_toplevel().cget("bg")
        outer = tk.Frame(parent, bg=parent_bg)
        outer.pack(fill=tk.BOTH, expand=True, padx=margin, pady=margin)

        # 上方区域：左侧封面 + 右侧控制区。
        top = tk.Frame(outer, bg=outer.cget("bg"))
        top.pack(fill=tk.X)

        # 左侧：复制“启动游戏”页左上角图片的位置和大小。
        left = tk.Frame(top, bg=top.cget("bg"))
        left.pack(side=tk.LEFT, fill=tk.Y)

        self.cover_frame = tk.Frame(
            left,
            width=cover_size,
            height=cover_size,
            bg=top.cget("bg"),
            highlightthickness=1,
            highlightbackground="#c0c0c0",
        )
        self.cover_frame.pack_propagate(False)
        self.cover_frame.pack(anchor="n")

        self.cover_label = tk.Label(
            self.cover_frame,
            text="无封面",
            bg=top.cget("bg"),
            fg="#808080",
        )
        self.cover_label.pack(expand=True)

        # 下方：与“启动游戏”选项卡等宽的歌曲选择框。
        self.list_frame = tk.Frame(outer, bg=outer.cget("bg"))
        self.list_frame.pack(fill=tk.BOTH, expand=True, pady=(2 * margin, 0))

        self.listbox = tk.Listbox(
            self.list_frame,
            selectmode=tk.SINGLE,
            exportselection=False,
            activestyle="none",
        )
        scrollbar = tk.Scrollbar(
            self.list_frame,
            orient=tk.VERTICAL,
            command=self.listbox.yview,
        )
        self.listbox.config(yscrollcommand=scrollbar.set)
        self.listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)

        for path in self.playlist:
            self.listbox.insert(tk.END, path.stem)

        self.listbox.bind("<Double-Button-1>", self._on_list_double_click)
        self.listbox.bind("<Return>", self._on_list_double_click)

        # 右上方：播放控制区域。
        right = tk.Frame(top, bg=top.cget("bg"))
        right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True, padx=(margin, 0))

        self.title_label = tk.Label(
            right,
            text="未播放",
            font=(tkfont.nametofont("TkDefaultFont").actual("family"), 12),
            bg=right.cget("bg"),
            anchor="center",
        )
        self.title_label.pack(fill=tk.X, pady=(0, margin))

        controls = tk.Frame(right, bg=right.cget("bg"))
        controls.pack(anchor=tk.CENTER)

        self.prev_btn = tk.Button(
            controls,
            text="上一首",
            width=10,
            command=self.previous,
        )
        self.prev_btn.pack(side=tk.LEFT, padx=2)

        self.play_btn = tk.Button(
            controls,
            text="播放",
            width=10,
            command=self.play_pause,
        )
        self.play_btn.pack(side=tk.LEFT, padx=2)

        self.next_btn = tk.Button(
            controls,
            text="下一首",
            width=10,
            command=self.next,
        )
        self.next_btn.pack(side=tk.LEFT, padx=2)

        self.stop_btn = tk.Button(
            controls,
            text="停止",
            width=10,
            command=self.stop,
        )
        self.stop_btn.pack(side=tk.LEFT, padx=2)

        # 进度条区域。
        progress_frame = tk.Frame(right, bg=right.cget("bg"))
        progress_frame.pack(fill=tk.X, pady=(margin, 0))

        self.cur_time_label = tk.Label(
            progress_frame,
            text="0:00",
            width=6,
            bg=progress_frame.cget("bg"),
        )
        self.cur_time_label.pack(side=tk.LEFT)

        self.progress_var = tk.DoubleVar(value=0)
        self.progress_scale = tk.Scale(
            progress_frame,
            from_=0,
            to=100,
            orient=tk.HORIZONTAL,
            showvalue=0,
            variable=self.progress_var,
            command=self._on_seek,
            bg=progress_frame.cget("bg"),
            highlightthickness=0,
            bd=1,
        )
        self.progress_scale.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=4)

        self.total_time_label = tk.Label(
            progress_frame,
            text="0:00",
            width=6,
            bg=progress_frame.cget("bg"),
        )
        self.total_time_label.pack(side=tk.LEFT)

        # 播放顺序选择与音量控制。
        order_frame = tk.Frame(right, bg=right.cget("bg"))
        order_frame.pack(fill=tk.X, pady=(margin, 0))

        tk.Label(
            order_frame,
            text="播放顺序：",
            bg=order_frame.cget("bg"),
        ).pack(side=tk.LEFT)

        self.order_var = tk.StringVar(value=self.order)
        self.order_combo = ttk.Combobox(
            order_frame,
            textvariable=self.order_var,
            values=ORDER_MODES,
            state="readonly",
            width=10,
        )
        self.order_combo.pack(side=tk.LEFT, padx=4)
        self.order_combo.bind("<<ComboboxSelected>>", self._on_order_change)

        volume_frame = tk.Frame(order_frame, bg=order_frame.cget("bg"))
        volume_frame.pack(side=tk.RIGHT)

        tk.Label(
            volume_frame,
            text="音量：",
            bg=volume_frame.cget("bg"),
        ).pack(side=tk.LEFT)

        self.volume_var = tk.IntVar(value=round(self.volume * 100))
        self.volume_scale = tk.Scale(
            volume_frame,
            from_=0,
            to=100,
            orient=tk.HORIZONTAL,
            showvalue=0,
            length=round(92 * self.scale),
            variable=self.volume_var,
            command=self._on_volume_change,
            bg=volume_frame.cget("bg"),
            highlightthickness=0,
            bd=1,
        )
        self.volume_scale.pack(side=tk.LEFT, padx=4)

        self.volume_value_label = tk.Label(
            volume_frame,
            text=f"{self.volume_var.get()}%",
            width=6,
            bg=volume_frame.cget("bg"),
        )
        self.volume_value_label.pack(side=tk.LEFT)

        self.status_label = tk.Label(
            right,
            text="",
            bg=right.cget("bg"),
            anchor="w",
            wraplength=round(450 * self.scale),
        )
        self.status_label.pack(fill=tk.X, pady=(margin, 0))

        # 歌词显示：与状态栏相同格式的文本区域，位于 status_label 下方。
        self.lyrics_label = tk.Label(
            right,
            text="",
            bg=right.cget("bg"),
            anchor="nw",
            justify="left",
            wraplength=round(450 * self.scale),
        )
        self.lyrics_label.pack(fill=tk.X, pady=(margin, 0))

    def _on_list_double_click(self, event=None):
        selection = self.listbox.curselection()
        if selection:
            self.play_index(selection[0])

    def _on_order_change(self, event=None):
        self.order = self.order_var.get()
        self._save_config()
        #self.status_label.config(text=f"播放顺序：{self.order}")

    def _apply_volume(self):
        if not self.audio_ready:
            return
        try:
            pygame.mixer.music.set_volume(self.volume)
        except Exception:
            pass

    def _on_volume_change(self, value):
        try:
            percent = max(0, min(100, round(float(value))))
        except (TypeError, ValueError):
            return
        self.volume = percent / 100.0
        if hasattr(self, "volume_value_label"):
            self.volume_value_label.config(text=f"{percent}%")
        self._apply_volume()
        self._save_config()

    def _current_track_name(self):
        if self.current_index < 0 or self.current_index >= len(self.playlist):
            return ""
        return self.playlist[self.current_index].stem

    def _load_cover(self):
        if self.current_index < 0:
            if self.cover_photo is not None:
                self.cover_photo = None
                self.cover_label.config(image="", text="无封面")
            return

        if not AUDIO_DEPS_READY or MP3 is None:
            self.cover_label.config(image="", text="无封面")
            return

        _, cover_bytes = _read_mp3_info(self.playlist[self.current_index])
        if not cover_bytes:
            self.cover_photo = None
            self.cover_label.config(image="", text="无封面")
            return

        try:
            image = Image.open(io.BytesIO(cover_bytes))
            image.thumbnail((round(200 * self.scale), round(200 * self.scale)))
            self.cover_photo = ImageTk.PhotoImage(image)
            self.cover_label.config(image=self.cover_photo, text="")
        except Exception:
            self.cover_photo = None
            self.cover_label.config(image="", text="无封面")

    def _load_lyrics(self):
        if self.current_index < 0:
            self.lyrics = []
            self.has_lrc_file = False
            self.lyrics_label.config(text="")
            return

        mp3_path = self.playlist[self.current_index]
        self.has_lrc_file = Path(mp3_path).with_suffix(".lrc").is_file()
        self.lyrics = load_lrc_lyrics(mp3_path) if self.has_lrc_file else []
        if not self.has_lrc_file:
            self.lyrics_label.config(text="（纯音乐，无歌词）")
        else:
            self.lyrics_label.config(text="")

    def _update_lyrics(self, position_ms):
        if self.current_index < 0:
            self.lyrics_label.config(text="")
            return

        if not self.has_lrc_file:
            self.lyrics_label.config(text="（纯音乐，无歌词）")
            return

        if not self.lyrics:
            self.lyrics_label.config(text="")
            return

        lines = get_lyrics_at_position(self.lyrics, position_ms)
        if lines:
            self.lyrics_label.config(text="\n".join(lines))
        else:
            self.lyrics_label.config(text="")

    def _load_track(self, index, autoplay=True):
        if not self.playlist:
            return
        if index < 0 or index >= len(self.playlist):
            return

        if not self.audio_ready:
            self.status_label.config(text="音频组件不可用，无法播放")
            return

        path = self.playlist[index]
        try:
            pygame.mixer.music.stop()
            pygame.mixer.music.load(str(path))
            length, _ = _read_mp3_info(path)
            self._length_ms = round(length * 1000)
        except Exception as e:
            self.status_label.config(text=f"加载失败：{e}")
            return

        self.current_index = index
        self.playing = False
        self.paused = False
        self._base_pos_ms = 0
        self._paused_pos_ms = 0

        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(index)
        self.listbox.see(index)

        self._load_cover()
        self._load_lyrics()
        self.title_label.config(text=path.stem)
        self.total_time_label.config(text=_format_time(self._length_ms))
        self._update_progress_view(0)
        self._save_config()

        if autoplay:
            self._start_playback(0)
        else:
            self.play_btn.config(text="播放")
            self.status_label.config(text=f"已选择：{path.stem}")

    def _start_playback(self, from_ms):
        self._base_pos_ms = int(from_ms)
        self._play_start_time = time.monotonic()
        self.playing = True
        self.paused = False
        try:
            self._apply_volume()
            if self._base_pos_ms <= 0:
                pygame.mixer.music.play()
            else:
                pygame.mixer.music.play(start=self._base_pos_ms / 1000.0)
        except Exception as e:
            self.playing = False
            self.status_label.config(text=f"播放失败：{e}")
            return
        self.play_btn.config(text="暂停")
        self.status_label.config(text=f"正在播放：{self._current_track_name()}")

    def play_index(self, index):
        self._load_track(index, autoplay=True)

    def play_pause(self):
        if not self.playlist:
            return
        if not self.audio_ready:
            return

        if self.current_index < 0:
            self.play_index(0)
            return

        if self.playing and not self.paused:
            # 正在播放 -> 暂停
            self._paused_pos_ms = self.get_position_ms()
            try:
                pygame.mixer.music.pause()
            except Exception:
                pass
            self.paused = True
            self.play_btn.config(text="播放")
            self.status_label.config(text=f"已暂停：{self._current_track_name()}")
        elif self.playing and self.paused:
            # 暂停 -> 继续
            try:
                pygame.mixer.music.unpause()
            except Exception:
                pass
            self._base_pos_ms = self._paused_pos_ms
            self._play_start_time = time.monotonic()
            self.playing = True
            self.paused = False
            self.play_btn.config(text="暂停")
            self.status_label.config(text=f"正在播放：{self._current_track_name()}")
        else:
            # 未播放/已停止 -> 从头或当前位置开始
            self._start_playback(self._paused_pos_ms if self._paused_pos_ms else 0)

    def stop(self):
        if not self.audio_ready:
            return
        try:
            pygame.mixer.music.stop()
        except Exception:
            pass
        self.playing = False
        self.paused = False
        self._base_pos_ms = 0
        self._paused_pos_ms = 0
        self.play_btn.config(text="播放")
        if self.current_index >= 0:
            self._update_progress_view(0)

    def next(self):
        if self.playlist:
            self.play_index((self.current_index + 1) % len(self.playlist))

    def previous(self):
        if self.playlist:
            # 播放超过 3 秒时，切上一首先回到本曲开头。
            if self.current_index >= 0 and self.get_position_ms() > 3000:
                self._start_playback(0)
            else:
                self.play_index((self.current_index - 1) % len(self.playlist))

    def select_relative(self, delta):
        """在歌曲列表中相对移动选中项（供手柄方向键调用）。"""
        count = len(self.playlist)
        if count == 0:
            return
        selection = self.listbox.curselection()
        if selection:
            idx = (selection[0] + delta) % count
        elif self.current_index >= 0:
            idx = (self.current_index + delta) % count
        else:
            idx = 0
        self.listbox.selection_clear(0, tk.END)
        self.listbox.selection_set(idx)
        self.listbox.activate(idx)
        self.listbox.see(idx)

    def play_selected(self):
        """播放列表当前选中曲目；若已选中当前曲目则切换播放/暂停。"""
        if not self.playlist:
            return
        selection = self.listbox.curselection()
        if not selection:
            self.play_pause()
            return
        idx = selection[0]
        if idx == self.current_index:
            self.play_pause()
        else:
            self.play_index(idx)

    def cycle_order(self):
        """循环切换播放顺序模式。"""
        try:
            idx = ORDER_MODES.index(self.order)
        except ValueError:
            idx = 0
        next_mode = ORDER_MODES[(idx + 1) % len(ORDER_MODES)]
        self.order_var.set(next_mode)
        self._on_order_change()

    def seek_relative(self, delta_seconds):
        """相对当前播放进度快进/快退指定秒数。"""
        if not self.audio_ready or self.current_index < 0 or self._length_ms <= 0:
            return
        cur_ms = self.get_position_ms()
        target_ms = max(0, min(self._length_ms, cur_ms + delta_seconds * 1000))
        percent = target_ms / self._length_ms * 100.0
        self._on_seek(percent)

    def adjust_volume(self, delta_percent):
        """相对当前音量增减指定百分比。"""
        cur_percent = round(self.volume * 100)
        new_percent = max(0, min(100, cur_percent + delta_percent))
        self.volume_var.set(new_percent)
        self._on_volume_change(new_percent)

    def get_position_ms(self):
        if not self.playing:
            return self._paused_pos_ms if self.paused else 0
        if self.paused:
            return self._paused_pos_ms
        elapsed = (time.monotonic() - self._play_start_time) * 1000
        return min(self._base_pos_ms + elapsed, self._length_ms)

    def _update_progress_view(self, pos_ms):
        self.cur_time_label.config(text=_format_time(pos_ms))
        self.total_time_label.config(text=_format_time(self._length_ms))
        if self._length_ms > 0:
            percent = min(100.0, max(0.0, pos_ms / self._length_ms * 100.0))
        else:
            percent = 0
        # 使用变量更新进度条：程序自动更新不会触发 command，避免误判为用户拖动进度条。
        self.progress_var.set(percent)

        # 同步刷新歌词显示。
        self._update_lyrics(pos_ms)

    def _on_seek(self, value):
        if not self.audio_ready or self.current_index < 0:
            return
        if self._length_ms <= 0:
            return

        try:
            percent = float(value)
        except (TypeError, ValueError):
            return

        target_ms = int(self._length_ms * percent / 100.0)
        if self.playing and self.paused:
            # 暂停状态下拖动进度条：更新位置，下次继续从该处播放。
            self._paused_pos_ms = target_ms
            try:
                if target_ms <= 0:
                    pygame.mixer.music.play()
                else:
                    pygame.mixer.music.play(start=target_ms / 1000.0)
                pygame.mixer.music.pause()
            except Exception:
                pass
        elif self.playing:
            self._base_pos_ms = target_ms
            self._play_start_time = time.monotonic()
            try:
                if target_ms <= 0:
                    pygame.mixer.music.play()
                else:
                    pygame.mixer.music.play(start=target_ms / 1000.0)
            except Exception:
                pass
        else:
            # 未播放时拖动进度条：仅记录位置。
            self._paused_pos_ms = target_ms
        self._update_progress_view(target_ms)

    def _on_track_end(self):
        if not self.playlist:
            return

        current = self.current_index
        if self.order == ORDER_SEQUENTIAL:
            self.play_index((current + 1) % len(self.playlist))
        elif self.order == ORDER_SINGLE_LOOP:
            self.play_index(current)
        else:  # 随机播放
            if len(self.playlist) <= 1:
                self.play_index(0)
            else:
                candidates = [i for i in range(len(self.playlist)) if i != current]
                self.play_index(random.choice(candidates))

    def _poll(self):
        if self.current_index >= 0 and self.audio_ready:
            # 暂停时 get_busy() 也可能为 False，因此只在“正在播放且未暂停”时判断是否播完。
            if self.playing and not self.paused and not pygame.mixer.music.get_busy():
                self._on_track_end()
            elif self.playing or self.paused:
                self._update_progress_view(self.get_position_ms())

        self.root.after(100, self._poll)

    def destroy(self):
        self._save_config()
        if self.audio_ready:
            try:
                pygame.mixer.music.stop()
                pygame.mixer.quit()
            except Exception:
                pass

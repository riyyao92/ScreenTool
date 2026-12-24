import os
import sys
import time
import ctypes
import shutil
import wave
import tempfile
import threading
import subprocess
import warnings
import traceback
from ctypes import wintypes
from datetime import datetime

import tkinter as tk
from tkinter import ttk, filedialog, messagebox

import numpy as np
import cv2
import mss
import mss.tools

warnings.filterwarnings("ignore", module="soundcard")

try:
    import soundcard as sc
    SC_OK = True
except Exception:
    sc = None
    SC_OK = False

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = None

IS_WIN = sys.platform == "win32"
APP_TITLE = "截图 & 录屏工具"
APP_VERSION = "v2.0"
AUTHOR = "平潭阿标"

# 高DPI下获取真实像素坐标，必须在创建窗口前设置
if IS_WIN:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

RESOLUTIONS = {"720p": (1280, 720), "1080p": (1920, 1080)}
FPS_OPTIONS = ["15", "24", "30", "60"]
SOURCE_OPTIONS = ["整个屏幕", "指定窗口", "框选区域"]

GIF_WIDTHS = {"360px": 360, "480px": 480, "640px": 640}
GIF_FPS_OPTIONS = ["8", "10", "12", "15"]
GIF_SECONDS = {"10秒": 10, "15秒": 15, "30秒": 30}
WECHAT_LIMIT_MB = 5.0
MB = 1024 * 1024

# ---------------- 配色与字体 ----------------
C = {
    "bg": "#0E1018",
    "card": "#171B26",
    "card2": "#1F2435",
    "line": "#2A3146",
    "text": "#E8EAF2",
    "muted": "#8B93A7",
    "accent": "#7C5CFF",
    "accent2": "#22D3EE",
    "rec": "#FF4D6D",
}
FONT = ("Microsoft YaHei UI", 10)
FONT_B = ("Microsoft YaHei UI", 10, "bold")
FONT_T = ("Microsoft YaHei UI", 18, "bold")
FONT_S = ("Microsoft YaHei UI", 9)
FONT_TIMER = ("Consolas", 30, "bold")


# ---------------- Windows 窗口相关（ctypes，无需额外依赖） ----------------
if IS_WIN:
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def get_window_rect(hwnd):
    """返回窗口可见边框的矩形（去掉Win10的隐形阴影边框）"""
    rect = wintypes.RECT()
    DWMWA_EXTENDED_FRAME_BOUNDS = 9
    hr = dwmapi.DwmGetWindowAttribute(
        wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS,
        ctypes.byref(rect), ctypes.sizeof(rect))
    if hr != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    w = rect.right - rect.left
    h = rect.bottom - rect.top
    if w < 100 or h < 100:
        return None
    return {"left": rect.left, "top": rect.top, "width": w, "height": h}


def list_windows(exclude_title=""):
    result = []
    if not IS_WIN:
        return result

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value
        if title and title != exclude_title and get_window_rect(hwnd):
            result.append((title, hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(cb), 0)
    return result


def window_region_getter(hwnd):
    """每帧重新获取窗口位置，窗口移动/缩放时录制区域自动跟随"""
    def getter():
        if not user32.IsWindow(hwnd) or user32.IsIconic(hwnd):
            return None
        return get_window_rect(hwnd)
    return getter


# ---------------- 工具函数 ----------------
def default_dir():
    d = os.path.join(os.path.expanduser("~"), "Documents", "ScreenTool")
    os.makedirs(d, exist_ok=True)
    return d


def timestamp():
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def letterbox(frame, W, H):
    """等比缩放到 W×H，不足部分填黑边"""
    h, w = frame.shape[:2]
    scale = min(W / w, H / h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    interp = cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR
    resized = cv2.resize(frame, (nw, nh), interpolation=interp)
    canvas = np.zeros((H, W, 3), dtype=np.uint8)
    ox, oy = (W - nw) // 2, (H - nh) // 2
    canvas[oy:oy + nh, ox:ox + nw] = resized
    return canvas


def run_ffmpeg(cmd):
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=flags)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-500:] or "ffmpeg 执行失败")


def lighten(hex_color, f=0.15):
    h = hex_color.lstrip("#")
    r, g, b = [int(h[i:i + 2], 16) for i in (0, 2, 4)]
    r = min(255, int(r + (255 - r) * f))
    g = min(255, int(g + (255 - g) * f))
    b = min(255, int(b + (255 - b) * f))
    return f"#{r:02x}{g:02x}{b:02x}"


# ---------------- 视频录制 ----------------
class VideoRecorder:
    """后台线程：按 get_region() 获取区域 -> 抓屏 -> 缩放 -> 写入临时视频（无声）"""

    def __init__(self, get_region, res_key, fps, out_path):
        self.get_region = get_region
        self.W, self.H = RESOLUTIONS[res_key]
        self.fps = fps
        self.out_path = out_path
        self.running = False
        self.thread = None
        self.error = None

    def start(self):
        self.running = True
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def stop(self):
        self.running = False
        if self.thread:
            self.thread.join()

    def _run(self):
        try:
            writer = cv2.VideoWriter(self.out_path, cv2.VideoWriter_fourcc(*"mp4v"),
                                     self.fps, (self.W, self.H))
            interval = 1.0 / self.fps
            last = None
            with mss.mss() as sct:           # mss 必须在录制线程内创建
                while self.running:
                    t0 = time.time()
                    region = self.get_region()
                    if region:
                        last = region
                    if last is not None:
                        try:
                            img = np.asarray(sct.grab(last))
                            frame = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
                            writer.write(letterbox(frame, self.W, self.H))
                        except Exception:
                            pass
                    spent = time.time() - t0
                    if spent < interval:
                        time.sleep(interval - spent)
            writer.release()
        except Exception as e:
            self.error = str(e)


# ---------------- 音频录制 ----------------
class AudioRecorder:
    """录制系统声音（WASAPI Loopback）和/或麦克风，最后混音保存为 WAV"""
    RATE = 48000
    BLOCK = 4800  # 0.1 秒

    def __init__(self, use_system, use_mic):
        self.use_system = use_system
        self.use_mic = use_mic
        self.buffers = {}
        self.threads = []
        self.errors = []
        self.running = False

    def start(self):
        self.running = True
        if self.use_system:
            self._spawn("system", self._get_loopback)
        if self.use_mic:
            self._spawn("mic", self._get_mic)

    def stop(self):
        self.running = False
        for t in self.threads:
            t.join(timeout=3)

    def _spawn(self, key, getter):
        self.buffers[key] = []
        t = threading.Thread(target=self._loop, args=(key, getter), daemon=True)
        t.start()
        self.threads.append(t)

    @staticmethod
    def _get_loopback():
        spk = sc.default_speaker()
        return sc.get_microphone(id=str(spk.name), include_loopback=True)

    @staticmethod
    def _get_mic():
        return sc.default_microphone()

    @staticmethod
    def _to_stereo(data):
        data = np.asarray(data, dtype=np.float32)
        if data.ndim == 1:
            data = data[:, None]
        if data.shape[1] == 1:
            data = np.repeat(data, 2, axis=1)
        elif data.shape[1] > 2:
            data = data[:, :2]
        return data

    def _loop(self, key, getter):
        try:
            dev = getter()
            with dev.recorder(samplerate=self.RATE) as rec:
                while self.running:
                    data = rec.record(numframes=self.BLOCK)
                    self.buffers[key].append(self._to_stereo(data))
        except Exception as e:
            self.errors.append(f"{key}: {e}")

    def save_wav(self, path):
        arrays = [np.concatenate(b) for b in self.buffers.values() if b]
        if not arrays:
            return False
        n = max(len(a) for a in arrays)
        mix = np.zeros((n, 2), dtype=np.float32)
        for a in arrays:
            mix[:len(a)] += a
        pcm = (np.clip(mix, -1.0, 1.0) * 32767).astype(np.int16)
        with wave.open(path, "wb") as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(self.RATE)
            wf.writeframes(pcm.tobytes())
        return True


# ---------------- 音视频合成 & GIF 转换（均使用内置 ffmpeg） ----------------
def mux(video_tmp, audio_tmp, out_path):
    if FFMPEG is None:
        raise RuntimeError("未找到 ffmpeg，请确认已安装 imageio-ffmpeg")
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-i", video_tmp]
    if audio_tmp:
        cmd += ["-i", audio_tmp, "-map", "0:v:0", "-map", "1:a:0",
                "-c:a", "aac", "-b:a", "192k", "-shortest"]
    cmd += ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path]
    run_ffmpeg(cmd)


def video_to_gif(src, dst, width, fps, max_seconds):
    """两段式调色板生成 GIF，画质好且体积比直接转换小很多"""
    if FFMPEG is None:
        raise RuntimeError("未找到 ffmpeg，请确认已安装 imageio-ffmpeg")
    vf = (f"fps={fps},scale={width}:-2:flags=lanczos,split[s0][s1];"
          f"[s0]palettegen=max_colors=128:stats_mode=diff[p];"
          f"[s1][p]paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle")
    cmd = [FFMPEG, "-y", "-loglevel", "error", "-t", str(max_seconds), "-i", src,
           "-filter_complex", vf, "-loop", "0", dst]
    run_ffmpeg(cmd)


def convert_to_wechat_gif(src, dst, width, fps, max_seconds):
    """转为 GIF；超过微信建议大小时自动降为 360px 重新生成"""
    video_to_gif(src, dst, width, fps, max_seconds)
    size = os.path.getsize(dst) / MB
    used = width
    if size > WECHAT_LIMIT_MB and width > 360:
        used = 360
        video_to_gif(src, dst, 360, min(fps, 10), max_seconds)
        size = os.path.getsize(dst) / MB
    note = f"，已自动降为 {used}px" if used != width else ""
    if size > WECHAT_LIMIT_MB:
        note += "，仍超过 5MB，建议缩短时长或降低帧率"
    return size, note


# ---------------- 自定义界面组件 ----------------
class PillButton(tk.Canvas):
    """圆角按钮，支持悬停高亮"""

    def __init__(self, master, text, command, color, width=200, height=44,
                 fg="#FFFFFF", bg=None):
        super().__init__(master, width=width, height=height, bg=bg or C["card"],
                         highlightthickness=0, bd=0, cursor="hand2")
        self.text = text
        self.command = command
        self.color = color
        self.fg = fg
        self.w, self.h = width, height
        self.hover = False
        self.enabled = True
        self.bind("<Enter>", lambda e: self._hover(True))
        self.bind("<Leave>", lambda e: self._hover(False))
        self.bind("<Button-1>", self._click)
        self.draw()

    def _hover(self, v):
        self.hover = v
        self.draw()

    def _click(self, e):
        if self.enabled and self.command:
            self.command()

    def set_text(self, text):
        self.text = text
        self.draw()

    def set_style(self, text, color):
        self.text = text
        self.color = color
        self.draw()

    def set_enabled(self, v):
        self.enabled = v
        self.config(cursor="hand2" if v else "arrow")
        self.draw()

    def draw(self):
        self.delete("all")
        if not self.enabled:
            col = C["card2"]
            fg = C["muted"]
        else:
            col = lighten(self.color) if self.hover else self.color
            fg = self.fg
        r = self.h // 2
        x1, y1, x2, y2 = 2, 2, self.w - 2, self.h - 2
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
               x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        self.create_polygon(pts, smooth=True, fill=col, outline="")
        self.create_text(self.w // 2, self.h // 2, text=self.text, fill=fg, font=FONT_B)


class Chips(tk.Frame):
    """分段选择器（单选）"""

    def __init__(self, master, options, var, on_change=None):
        super().__init__(master, bg=C["card"])
        self.var = var
        self.on_change = on_change
        self.labels = {}
        for opt in options:
            lb = tk.Label(self, text=opt, padx=12, pady=4, font=FONT, cursor="hand2")
            lb.pack(side="left", padx=(0, 6))
            lb.bind("<Button-1>", lambda e, o=opt: self._select(o))
            self.labels[opt] = lb
        var.trace_add("write", lambda *a: self._refresh())
        self._refresh()

    def _select(self, opt):
        self.var.set(opt)
        if self.on_change:
            self.on_change(opt)

    def _refresh(self):
        cur = self.var.get()
        for o, lb in self.labels.items():
            on = (o == cur)
            lb.config(bg=C["accent"] if on else C["card2"],
                      fg="#FFFFFF" if on else C["muted"])


class Toggle(tk.Label):
    """开关按钮（复选框样式）"""

    def __init__(self, master, text, var):
        super().__init__(master, text=text, font=FONT, padx=12, pady=4, cursor="hand2")
        self.text = text
        self.var = var
        self.bind("<Button-1>", lambda e: self.var.set(not self.var.get()))
        var.trace_add("write", lambda *a: self._refresh())
        self._refresh()

    def _refresh(self):
        on = self.var.get()
        self.config(bg=C["accent2"] if on else C["card2"],
                    fg="#0E1018" if on else C["muted"])


def gradient_bar(cv, width, h=4):
    cv.delete("all")
    c1, c2 = (124, 92, 255), (34, 211, 238)
    steps = max(1, width // 4)
    seg = width / steps
    for i in range(steps):
        t = i / (steps - 1) if steps > 1 else 0
        col = "#%02x%02x%02x" % tuple(int(c1[k] + (c2[k] - c1[k]) * t) for k in range(3))
        cv.create_rectangle(i * seg, 0, (i + 1) * seg + 1, h, fill=col, outline=col)


# ---------------- 界面 ----------------
class App:
    def __init__(self, root):
        self.root = root
        root.title(f"{APP_TITLE} · 开发者：{AUTHOR}")
        root.configure(bg=C["bg"])
        root.resizable(False, False)

        with mss.mss() as sct:
            self.virtual = sct.monitors[0]     # 所有显示器合并的虚拟屏幕
            self.monitors = sct.monitors[1:]

        self._setup_style()

        self.out_dir = tk.StringVar(value=default_dir())
        self.src_var = tk.StringVar(value=SOURCE_OPTIONS[0])
        self.res_var = tk.StringVar(value="1080p")
        self.fps_var = tk.StringVar(value="30")
        self.sys_audio = tk.BooleanVar(value=True)
        self.mic_audio = tk.BooleanVar(value=False)
        self.auto_gif = tk.BooleanVar(value=True)
        self.gif_w_var = tk.StringVar(value="480px")
        self.gif_fps_var = tk.StringVar(value="10")
        self.gif_sec_var = tk.StringVar(value="15秒")
        self.status_var = tk.StringVar(value="准备就绪")
        self.time_var = tk.StringVar(value="00:00:00")

        self.win_hwnds = []
        self.region = None
        self.vrec = None
        self.arec = None
        self.rec_start = None
        self.tmp_dir = None
        self.tmp_audio = None
        self.out_path = None
        self._dot_on = False

        self._build_ui()
        self._on_source_change()
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- 样式 ----------
    def _setup_style(self):
        self.root.option_add("*TCombobox*Listbox.background", C["card2"])
        self.root.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        self.root.option_add("*TCombobox*Listbox.font", FONT)
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Dark.TCombobox", fieldbackground=C["card2"], background=C["card2"],
                        foreground=C["text"], arrowcolor=C["text"], bordercolor=C["line"],
                        lightcolor=C["card2"], darkcolor=C["card2"], padding=4)
        style.map("Dark.TCombobox",
                  fieldbackground=[("readonly", C["card2"]), ("disabled", C["card"])],
                  foreground=[("readonly", C["text"]), ("disabled", C["muted"])],
                  selectbackground=[("readonly", C["card2"])],
                  selectforeground=[("readonly", C["text"])])

    def _card(self, parent, title):
        outer = tk.Frame(parent, bg=C["card"], highlightthickness=1,
                         highlightbackground=C["line"])
        tk.Label(outer, text=title, bg=C["card"], fg=C["accent2"], font=FONT_B).pack(
            anchor="w", padx=18, pady=(14, 8))
        body = tk.Frame(outer, bg=C["card"])
        body.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        return outer, body

    def _row(self, parent, label):
        r = tk.Frame(parent, bg=C["card"])
        r.pack(fill="x", pady=5)
        tk.Label(r, text=label, bg=C["card"], fg=C["muted"], font=FONT,
                 width=6, anchor="w").pack(side="left")
        inner = tk.Frame(r, bg=C["card"])
        inner.pack(side="left", fill="x", expand=True)
        return inner

    def _chip_btn(self, parent, text, cmd):
        lb = tk.Label(parent, text=text, bg=C["card2"], fg=C["text"], font=FONT,
                      padx=12, pady=4, cursor="hand2")
        lb.bind("<Button-1>", lambda e: cmd())
        return lb

    # ---------- 布局 ----------
    def _build_ui(self):
        # 顶部渐变条与标题
        bar = tk.Canvas(self.root, height=4, bg=C["bg"], highlightthickness=0)
        bar.pack(fill="x")
        bar.bind("<Configure>", lambda e: gradient_bar(bar, e.width))

        top = tk.Frame(self.root, bg=C["bg"])
        top.pack(fill="x", padx=24, pady=(16, 4))
        tk.Label(top, text=APP_TITLE, bg=C["bg"], fg=C["text"], font=FONT_T).pack(side="left")
        tk.Label(top, text="SCREEN STUDIO", bg=C["bg"], fg=C["muted"],
                 font=FONT_S).pack(side="left", padx=12, pady=(8, 0))

        body = tk.Frame(self.root, bg=C["bg"])
        body.pack(fill="both", padx=16)

        def place(card, r, c):
            card.grid(row=r, column=c, sticky="nsew", padx=8, pady=8)

        # ① 录制来源
        c1, b1 = self._card(body, "①  录制来源")
        place(c1, 0, 0)
        Chips(b1, SOURCE_OPTIONS, self.src_var, on_change=lambda v: self._on_source_change()
              ).pack(anchor="w", pady=(0, 10))
        self.src_panels = [tk.Frame(b1, bg=C["card"]) for _ in SOURCE_OPTIONS]

        p0 = self.src_panels[0]
        names = [f"屏幕{i + 1}   {m['width']}×{m['height']}" for i, m in enumerate(self.monitors)]
        self.mon_box = ttk.Combobox(p0, values=names, state="readonly",
                                    style="Dark.TCombobox", width=32)
        self.mon_box.current(0)
        self.mon_box.pack(anchor="w")

        p1 = self.src_panels[1]
        self.win_box = ttk.Combobox(p1, state="readonly", style="Dark.TCombobox", width=26)
        self.win_box.pack(side="left")
        self._chip_btn(p1, "刷新", self.refresh_windows).pack(side="left", padx=8)

        p2 = self.src_panels[2]
        self._chip_btn(p2, "框选区域…", self.select_region).pack(side="left")
        self.region_lbl = tk.Label(p2, text="未选择", bg=C["card"], fg=C["muted"], font=FONT)
        self.region_lbl.pack(side="left", padx=10)

        # ② 输出设置
        c2, b2 = self._card(body, "②  输出设置")
        place(c2, 0, 1)
        r = self._row(b2, "清晰度")
        Chips(r, ["720p", "1080p"], self.res_var).pack(side="left")
        r = self._row(b2, "帧率")
        Chips(r, FPS_OPTIONS, self.fps_var).pack(side="left")
        tk.Label(r, text="FPS", bg=C["card"], fg=C["muted"], font=FONT_S).pack(side="left", padx=6)
        r = self._row(b2, "声音")
        Toggle(r, "系统声音", self.sys_audio).pack(side="left")
        Toggle(r, "麦克风", self.mic_audio).pack(side="left", padx=8)
        r = self._row(b2, "保存到")
        tk.Entry(r, textvariable=self.out_dir, bg=C["card2"], fg=C["text"],
                 insertbackground=C["text"], relief="flat", font=FONT_S, width=26
                 ).pack(side="left", ipady=4)
        self._chip_btn(r, "选择", self.choose_dir).pack(side="left", padx=6)

        # ③ 微信 GIF 转换
        c3, b3 = self._card(body, "③  微信 GIF 转换")
        place(c3, 1, 0)
        Toggle(b3, "录制完成后自动生成 GIF", self.auto_gif).pack(anchor="w", pady=(0, 4))
        r = self._row(b3, "宽度")
        Chips(r, list(GIF_WIDTHS), self.gif_w_var).pack(side="left")
        r = self._row(b3, "帧率")
        Chips(r, GIF_FPS_OPTIONS, self.gif_fps_var).pack(side="left")
        r = self._row(b3, "时长")
        Chips(r, list(GIF_SECONDS), self.gif_sec_var).pack(side="left")
        self.gif_btn = PillButton(b3, "选择视频转 GIF…", self.convert_file, C["card2"],
                                  width=250, height=38, fg=C["text"], bg=C["card"])
        self.gif_btn.pack(anchor="w", pady=(12, 6))
        tk.Label(b3, text="微信发送建议 5MB 以内，超出会自动降为 360px",
                 bg=C["card"], fg=C["muted"], font=FONT_S).pack(anchor="w")

        # ④ 操作
        c4, b4 = self._card(body, "④  开始")
        place(c4, 1, 1)
        top4 = tk.Frame(b4, bg=C["card"])
        top4.pack(fill="x")
        self.dot = tk.Label(top4, text="●", bg=C["card"], fg=C["card"], font=FONT_B)
        self.dot.pack(side="left")
        tk.Label(top4, textvariable=self.time_var, bg=C["card"], fg=C["text"],
                 font=FONT_TIMER).pack(side="left", padx=8)

        self.btn_shot = PillButton(b4, "截图", self.screenshot, C["accent"],
                                   width=300, height=46, bg=C["card"])
        self.btn_shot.pack(pady=(12, 6))
        self.btn_rec = PillButton(b4, "开始录制", self.toggle_record, C["rec"],
                                  width=300, height=46, bg=C["card"])
        self.btn_rec.pack(pady=6)
        tk.Label(b4, textvariable=self.status_var, bg=C["card"], fg=C["muted"],
                 font=FONT_S, wraplength=320, justify="left").pack(anchor="w", pady=(10, 0))

        # 页脚：开发者署名
        foot = tk.Frame(self.root, bg=C["bg"])
        foot.pack(fill="x", padx=24, pady=(4, 14))
        author = tk.Label(foot, text=f"开发者：{AUTHOR}", bg=C["bg"], fg=C["accent2"],
                          font=FONT_S, cursor="hand2")
        author.pack(side="left")
        author.bind("<Button-1>", lambda e: messagebox.showinfo(
            "关于", f"{APP_TITLE} {APP_VERSION}\n开发者：{AUTHOR}"))
        tk.Label(foot, text=APP_VERSION, bg=C["bg"], fg=C["muted"], font=FONT_S).pack(side="right")

    # ---------- 来源切换 ----------
    def _on_source_change(self):
        idx = SOURCE_OPTIONS.index(self.src_var.get())
        for i, p in enumerate(self.src_panels):
            if i == idx:
                p.pack(fill="x")
            else:
                p.pack_forget()
        if idx == 1 and not self.win_hwnds:
            self.refresh_windows()

    def refresh_windows(self):
        items = list_windows(exclude_title=self.root.title())
        self.win_hwnds = [h for _, h in items]
        self.win_box["values"] = [t for t, _ in items]
        if items:
            self.win_box.current(0)
        else:
            self.win_box.set("")

    # ---------- 框选区域 ----------
    def select_region(self):
        if self.vrec is not None:
            return
        self.root.withdraw()
        self.root.after(300, self._open_overlay)

    def _open_overlay(self):
        v = self.virtual
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.geometry(f"{v['width']}x{v['height']}+{v['left']}+{v['top']}")
        top.attributes("-topmost", True)
        top.attributes("-alpha", 0.3)
        top.configure(bg="black", cursor="crosshair")

        canvas = tk.Canvas(top, bg="black", highlightthickness=0)
        canvas.pack(fill="both", expand=True)
        hint = "拖动鼠标框选录制区域，按 Esc 取消"

        def draw_hint():
            canvas.create_text(v["width"] // 2, 40, fill="white",
                               font=("Microsoft YaHei UI", 16), text=hint)
        draw_hint()

        st = {"x0": 0, "y0": 0, "sx": 0, "sy": 0, "rect": None}

        def close(keep_region=None):
            top.destroy()
            if keep_region:
                self.region = keep_region
                self.region_lbl.config(
                    text=f"{keep_region['width']}×{keep_region['height']}  "
                         f"@ ({keep_region['left']}, {keep_region['top']})")
            self.root.deiconify()

        def on_press(e):
            st["x0"], st["y0"] = e.x_root, e.y_root
            st["sx"], st["sy"] = e.x, e.y
            st["rect"] = canvas.create_rectangle(e.x, e.y, e.x, e.y, outline=C["accent2"], width=2)

        def on_drag(e):
            if st["rect"]:
                canvas.coords(st["rect"], st["sx"], st["sy"], e.x, e.y)

        def on_release(e):
            x1, y1 = min(st["x0"], e.x_root), min(st["y0"], e.y_root)
            x2, y2 = max(st["x0"], e.x_root), max(st["y0"], e.y_root)
            w, h = x2 - x1, y2 - y1
            if w >= 100 and h >= 100:
                close({"left": x1, "top": y1, "width": w, "height": h})
            else:
                messagebox.showinfo("提示", "区域太小，请重新框选（至少 100×100）", parent=top)
                canvas.delete("all")
                st["rect"] = None
                draw_hint()

        canvas.bind("<ButtonPress-1>", on_press)
        canvas.bind("<B1-Motion>", on_drag)
        canvas.bind("<ButtonRelease-1>", on_release)
        top.bind("<Escape>", lambda e: close(None))
        top.focus_force()

    # ---------- 通用 ----------
    def choose_dir(self):
        d = filedialog.askdirectory(initialdir=self.out_dir.get())
        if d:
            self.out_dir.set(d)

    def _check_dir(self):
        d = self.out_dir.get()
        try:
            os.makedirs(d, exist_ok=True)
            return d
        except Exception:
            messagebox.showerror("错误", f"无法创建保存目录：\n{d}")
            return None

    def _resolve_target(self):
        """根据当前录制来源，返回一个 getter（每次调用返回 mss 区域字典或 None）"""
        src = SOURCE_OPTIONS.index(self.src_var.get())
        if src == 0:
            mon = self.monitors[self.mon_box.current()]
            return lambda: mon
        if src == 1:
            i = self.win_box.current()
            if i < 0 or i >= len(self.win_hwnds):
                messagebox.showwarning("提示", "请先在列表中选择一个窗口（可点击“刷新”）")
                return None
            return window_region_getter(self.win_hwnds[i])
        if not self.region:
            messagebox.showwarning("提示", "请先点击“框选区域”选择录制范围")
            return None
        reg = self.region
        return lambda: reg

    # ---------- 截图 ----------
    def screenshot(self):
        if self.vrec is not None:
            return
        getter = self._resolve_target()
        if getter is None or not self._check_dir():
            return
        self.root.withdraw()
        self.root.after(400, lambda: self._do_screenshot(getter))

    def _do_screenshot(self, getter):
        try:
            region = getter()
            if region is None:
                raise RuntimeError("窗口不可见或已最小化")
            path = os.path.join(self.out_dir.get(), f"截图_{timestamp()}.png")
            with mss.mss() as sct:
                shot = sct.grab(region)
                mss.tools.to_png(shot.rgb, shot.size, output=path)
            self.status_var.set(f"截图已保存：{path}")
        except Exception as e:
            self.status_var.set(f"截图失败：{e}")
        finally:
            self.root.deiconify()

    # ---------- 录屏 ----------
    def toggle_record(self):
        if self.vrec is None:
            self.start_record()
        else:
            self.stop_record()

    def start_record(self):
        getter = self._resolve_target()
        if getter is None or not self._check_dir():
            return

        want_audio = self.sys_audio.get() or self.mic_audio.get()
        if want_audio and not SC_OK:
            messagebox.showerror("错误", "未安装 soundcard 库，无法录制声音")
            return

        self.tmp_dir = tempfile.mkdtemp(prefix="screentool_")
        tmp_video = os.path.join(self.tmp_dir, "video.mp4")
        self.tmp_audio = os.path.join(self.tmp_dir, "audio.wav")
        self.out_path = os.path.join(self.out_dir.get(), f"录屏_{timestamp()}.mp4")

        self.arec = AudioRecorder(self.sys_audio.get(), self.mic_audio.get()) if want_audio else None
        if self.arec:
            self.arec.start()
        self.vrec = VideoRecorder(getter, self.res_var.get(), int(self.fps_var.get()), tmp_video)
        self.vrec.start()

        self.rec_start = time.time()
        self.btn_rec.set_style("停止录制", C["rec"])
        self.btn_shot.set_enabled(False)
        self.gif_btn.set_enabled(False)
        self.status_var.set(f"录制中 · {self.res_var.get()} · {self.fps_var.get()} FPS")
        self._tick()

    def _reset_rec_ui(self):
        self.btn_rec.set_style("开始录制", C["rec"])
        self.btn_shot.set_enabled(True)
        self.gif_btn.set_enabled(True)
        self.time_var.set("00:00:00")
        self.dot.config(fg=C["card"])

    def stop_record(self):
        vrec, arec = self.vrec, self.arec
        self.vrec = None
        self.arec = None

        vrec.stop()
        has_audio = False
        if arec:
            arec.stop()
            has_audio = arec.save_wav(self.tmp_audio)
        self._reset_rec_ui()

        warnings_list = []
        if vrec.error:
            warnings_list.append(f"视频: {vrec.error}")
        if arec and arec.errors:
            warnings_list.extend(arec.errors)

        video_tmp = os.path.join(self.tmp_dir, "video.mp4")
        if not os.path.exists(video_tmp):
            self.status_var.set("录制失败：没有生成视频画面")
            shutil.rmtree(self.tmp_dir, ignore_errors=True)
            return

        self.root.config(cursor="watch")
        self.status_var.set("正在合成视频与声音，请稍候…")
        self.root.update()
        try:
            mux(video_tmp, self.tmp_audio if has_audio else None, self.out_path)
            msg = f"视频已保存：{self.out_path}"
            if self.auto_gif.get():
                self.status_var.set("正在生成微信 GIF…")
                self.root.update()
                msg += "\n" + self._make_gif(self.out_path)
            if warnings_list:
                msg += "\n注意：" + "；".join(warnings_list)
            self.status_var.set(msg)
        except Exception as e:
            self.status_var.set(f"处理失败：{e}")
        finally:
            self.root.config(cursor="")
            shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _tick(self):
        if self.vrec is None:
            return
        sec = int(time.time() - self.rec_start)
        self.time_var.set(f"{sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}")
        self._dot_on = not self._dot_on
        self.dot.config(fg=C["rec"] if self._dot_on else C["card"])
        self.root.after(500, self._tick)

    # ---------- GIF ----------
    def _make_gif(self, src, dst=None):
        dst = dst or os.path.splitext(src)[0] + ".gif"
        width = GIF_WIDTHS[self.gif_w_var.get()]
        fps = int(self.gif_fps_var.get())
        secs = GIF_SECONDS[self.gif_sec_var.get()]
        size, note = convert_to_wechat_gif(src, dst, width, fps, secs)
        return f"GIF已保存：{dst}（{size:.1f} MB{note}）"

    def convert_file(self):
        if self.vrec is not None:
            return
        src = filedialog.askopenfilename(
            title="选择要转换的视频",
            initialdir=self.out_dir.get(),
            filetypes=[("视频文件", "*.mp4 *.mov *.avi *.mkv"), ("所有文件", "*.*")])
        if not src:
            return
        self.root.config(cursor="watch")
        self.status_var.set("正在转换为 GIF，请稍候…")
        self.root.update()
        try:
            self.status_var.set(self._make_gif(src))
        except Exception as e:
            self.status_var.set(f"转换失败：{e}")
        finally:
            self.root.config(cursor="")

    def on_close(self):
        if self.vrec is not None:
            self.stop_record()
        self.root.destroy()


def write_error_log():
    """出错时把详细信息写入 文档\\ScreenTool\\error.log，方便排查（exe 没有命令行窗口）"""
    try:
        path = os.path.join(default_dir(), "error.log")
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"\n[{datetime.now():%Y-%m-%d %H:%M:%S}]\n")
            f.write(traceback.format_exc())
        return path
    except Exception:
        return None


def main():
    root = tk.Tk()
    try:
        App(root)
        root.mainloop()
    except Exception:
        log = write_error_log()
        msg = "程序运行出错。"
        if log:
            msg += f"\n详细信息已保存到：\n{log}"
        messagebox.showerror("出错", msg, parent=root)
        try:
            root.destroy()
        except Exception:
            pass


if __name__ == "__main__":
    main()

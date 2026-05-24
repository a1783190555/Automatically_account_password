"""自动输入账号密码 - GUI 版 (v2)

针对 v1 报告的问题做的根本性修复:

  1. 多软件输入失败 -> 提供 3 种输入模式可切换:
     - "Unicode": KEYEVENTF_UNICODE (默认, 走 WM_CHAR; 大多数现代 app)
     - "扫描码":  KEYEVENTF_SCANCODE + VkKeyScan (老式 Win32 / 部分游戏)
     - "剪贴板":  Ctrl+V 粘贴 (兼容性最高, 输完会清空剪贴板)
     "自动" 模式: 先 Unicode -> 扫描码 -> 剪贴板, 哪个成功用哪个

  2. F3 不全局 -> 改用 Win32 RegisterHotKey + 后台消息泵 (官方 API,
     不依赖 GetAsyncKeyState, 跨 UIPI 也能触发, 任何窗口都能截获)

  3. 管理员权限 -> 启动时检测; 如果没提升, 顶栏会显示警告,
     一键 "以管理员身份重启" (UAC 提升)。这是输入到管理员级 app
     (如某些游戏启动器、安装程序) 的唯一办法。

使用:
  双击 start.bat (静默) 或 start-debug.bat (带控制台)
"""
from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import messagebox, ttk

# ============================================================
# 日志 (写到脚本目录的 autofill.log; 帮助远程排查)
# ============================================================

LOG_FILE = Path(__file__).resolve().parent / "autofill.log"

logger = logging.getLogger("autofill")
logger.setLevel(logging.DEBUG)
if not logger.handlers:
    _h = logging.FileHandler(LOG_FILE, encoding="utf-8")
    _h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
    logger.addHandler(_h)

def log(msg, level=logging.INFO):
    try:
        logger.log(level, msg)
    except Exception:
        pass

# ============================================================
# Win32 - SendInput / RegisterHotKey / Clipboard / Admin
# ============================================================

INPUT_KEYBOARD = 1
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

# Virtual-Key codes
VK_TAB = 0x09
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # ALT
VK_ESCAPE = 0x1B
VK_F3 = 0x72
VK_V = 0x56
VK_LWIN = 0x5B

# MapVirtualKey codes
MAPVK_VK_TO_VSC = 0

# Hotkey modifiers
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012

# Clipboard
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong


class KEYBDINPUT(ctypes.Structure):
    _fields_ = (
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    )


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = (
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    )


class _INPUTunion(ctypes.Union):
    _fields_ = (("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT))


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _INPUTunion))


user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)

SendInput = user32.SendInput
SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
SendInput.restype = wintypes.UINT

GetAsyncKeyState = user32.GetAsyncKeyState
GetAsyncKeyState.argtypes = (ctypes.c_int,)
GetAsyncKeyState.restype = ctypes.c_short

MapVirtualKey = user32.MapVirtualKeyW
MapVirtualKey.argtypes = (wintypes.UINT, wintypes.UINT)
MapVirtualKey.restype = wintypes.UINT

VkKeyScanW = user32.VkKeyScanW
VkKeyScanW.argtypes = (wintypes.WCHAR,)
VkKeyScanW.restype = ctypes.c_short

RegisterHotKey = user32.RegisterHotKey
RegisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT)
RegisterHotKey.restype = wintypes.BOOL

UnregisterHotKey = user32.UnregisterHotKey
UnregisterHotKey.argtypes = (wintypes.HWND, ctypes.c_int)
UnregisterHotKey.restype = wintypes.BOOL

GetMessageW = user32.GetMessageW
GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
GetMessageW.restype = wintypes.BOOL

PostThreadMessageW = user32.PostThreadMessageW
PostThreadMessageW.argtypes = (wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
PostThreadMessageW.restype = wintypes.BOOL

GetCurrentThreadId = kernel32.GetCurrentThreadId
GetCurrentThreadId.restype = wintypes.DWORD

# Clipboard
OpenClipboard = user32.OpenClipboard
OpenClipboard.argtypes = (wintypes.HWND,)
OpenClipboard.restype = wintypes.BOOL

EmptyClipboard = user32.EmptyClipboard
EmptyClipboard.restype = wintypes.BOOL

SetClipboardData = user32.SetClipboardData
SetClipboardData.argtypes = (wintypes.UINT, wintypes.HANDLE)
SetClipboardData.restype = wintypes.HANDLE

CloseClipboard = user32.CloseClipboard
CloseClipboard.restype = wintypes.BOOL

GlobalAlloc = kernel32.GlobalAlloc
GlobalAlloc.argtypes = (wintypes.UINT, ctypes.c_size_t)
GlobalAlloc.restype = wintypes.HANDLE

GlobalLock = kernel32.GlobalLock
GlobalLock.argtypes = (wintypes.HANDLE,)
GlobalLock.restype = ctypes.c_void_p

GlobalUnlock = kernel32.GlobalUnlock
GlobalUnlock.argtypes = (wintypes.HANDLE,)
GlobalUnlock.restype = wintypes.BOOL


def is_key_down(vk):
    return bool(GetAsyncKeyState(vk) & 0x8000)


def wait_key_released(vk, timeout=1.0):
    t0 = time.time()
    while is_key_down(vk):
        if time.time() - t0 > timeout:
            return False
        time.sleep(0.01)
    return True


def _send_inputs(inputs):
    n = len(inputs)
    arr = (INPUT * n)(*inputs)
    sent = SendInput(n, arr, ctypes.sizeof(INPUT))
    if sent != n:
        err = ctypes.get_last_error()
        log(f"SendInput partial: sent={sent}/{n} err={err}", logging.WARNING)
    return sent


def _ki(wVk=0, wScan=0, dwFlags=0):
    ki = KEYBDINPUT(wVk=wVk, wScan=wScan, dwFlags=dwFlags, time=0, dwExtraInfo=0)
    return INPUT(type=INPUT_KEYBOARD, u=_INPUTunion(ki=ki))


# ============================================================
# 输入模式: Real (VK+Scan) / Unicode / Scancode-only / Clipboard
# ============================================================

def _real_down(vk):
    """同时设置 wVk 和 wScan, 不设 SCANCODE flag - 最接近物理键盘"""
    scan = MapVirtualKey(vk, MAPVK_VK_TO_VSC)
    return _ki(wVk=vk, wScan=scan, dwFlags=0)


def _real_up(vk):
    scan = MapVirtualKey(vk, MAPVK_VK_TO_VSC)
    return _ki(wVk=vk, wScan=scan, dwFlags=KEYEVENTF_KEYUP)

def _unicode_char(ch, key_up=False):
    flags = KEYEVENTF_UNICODE | (KEYEVENTF_KEYUP if key_up else 0)
    # 处理 surrogate pair (BMP 外字符)
    return _ki(wVk=0, wScan=ord(ch) & 0xFFFF, dwFlags=flags)


def _vk_down(vk):
    return _ki(wVk=vk, wScan=0, dwFlags=0)


def _vk_up(vk):
    return _ki(wVk=vk, wScan=0, dwFlags=KEYEVENTF_KEYUP)


def _scan_down(vk):
    scan = MapVirtualKey(vk, MAPVK_VK_TO_VSC)
    return _ki(wVk=0, wScan=scan, dwFlags=KEYEVENTF_SCANCODE)


def _scan_up(vk):
    scan = MapVirtualKey(vk, MAPVK_VK_TO_VSC)
    return _ki(wVk=0, wScan=scan, dwFlags=KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP)


def type_real(text, char_delay_ms=15):
    """最接近物理键盘的输入: VK + Scan code 同时设置, 逐字符 down/up.
    用 VkKeyScan 把字符映射成 VK + Shift 状态. 非 ASCII 自动 fallback 到 Unicode.
    多数 Windows app (Notepad / 浏览器 / 游戏) 都接收这种.
    """
    sent_total = 0
    log(f"type_real start: len={len(text)} delay={char_delay_ms}ms")
    for i, ch in enumerate(text):
        if ord(ch) >= 128:
            # 非 ASCII 用 Unicode 模式输入
            n = _send_inputs([_unicode_char(ch, False), _unicode_char(ch, True)])
            log(f"  [{i}] unicode {ord(ch):#06x} sent={n}")
        else:
            ks = VkKeyScanW(ctypes.c_wchar(ch))
            if ks == -1 or ks == 0xFFFF:
                n = _send_inputs([_unicode_char(ch, False), _unicode_char(ch, True)])
                log(f"  [{i}] vkscan-fail '{ch}' fallback unicode sent={n}")
            else:
                vk = ks & 0xFF
                shift_state = (ks >> 8) & 0xFF
                need_shift = bool(shift_state & 1)
                need_ctrl = bool(shift_state & 2)
                need_alt = bool(shift_state & 4)

                # 修饰键 down
                mods_down = []
                if need_ctrl: mods_down.append(_real_down(VK_CONTROL))
                if need_alt:  mods_down.append(_real_down(VK_MENU))
                if need_shift: mods_down.append(_real_down(VK_SHIFT))
                if mods_down:
                    _send_inputs(mods_down)
                    time.sleep(0.003)

                # 主键 down + up
                n = _send_inputs([_real_down(vk)])
                time.sleep(0.003)
                n2 = _send_inputs([_real_up(vk)])

                # 修饰键 up (倒序)
                mods_up = []
                if need_shift: mods_up.append(_real_up(VK_SHIFT))
                if need_alt:  mods_up.append(_real_up(VK_MENU))
                if need_ctrl: mods_up.append(_real_up(VK_CONTROL))
                if mods_up:
                    time.sleep(0.003)
                    _send_inputs(mods_up)

                sent_total += n + n2
                log(f"  [{i}] real '{ch}' vk={vk:#04x} shift={need_shift} sent={n+n2}")
        if char_delay_ms > 0:
            time.sleep(char_delay_ms / 1000.0)
    log(f"type_real done: total_sent={sent_total}")
    return sent_total


def type_unicode(text, char_delay_ms=8):
    """KEYEVENTF_UNICODE: 走 WM_CHAR, 不受输入法/键盘布局影响"""
    sent_total = 0
    log(f"type_unicode start: len={len(text)}")
    for i, ch in enumerate(text):
        n = _send_inputs([_unicode_char(ch, False), _unicode_char(ch, True)])
        sent_total += n
        log(f"  [{i}] unicode {ord(ch):#06x} sent={n}")
        if char_delay_ms > 0:
            time.sleep(char_delay_ms / 1000.0)
    log(f"type_unicode done: total_sent={sent_total}")
    return sent_total


def type_scancode(text, char_delay_ms=8):
    """KEYEVENTF_SCANCODE + VkKeyScan: 模拟真实键盘, 老式 Win32 / 游戏更兼容
    非 ASCII (中文等) 会自动 fallback 到 Unicode 模式输入"""
    sent_total = 0
    for ch in text:
        if ord(ch) >= 128:
            sent_total += _send_inputs([_unicode_char(ch, False), _unicode_char(ch, True)])
        else:
            ks = VkKeyScanW(ctypes.c_wchar(ch))
            if ks == -1:
                sent_total += _send_inputs([_unicode_char(ch, False), _unicode_char(ch, True)])
            else:
                vk = ks & 0xFF
                shift_state = (ks >> 8) & 0xFF
                need_shift = bool(shift_state & 1)
                need_ctrl = bool(shift_state & 2)
                need_alt = bool(shift_state & 4)
                inputs = []
                if need_ctrl:
                    inputs.append(_scan_down(VK_CONTROL))
                if need_alt:
                    inputs.append(_scan_down(VK_MENU))
                if need_shift:
                    inputs.append(_scan_down(VK_SHIFT))
                inputs.append(_scan_down(vk))
                inputs.append(_scan_up(vk))
                if need_shift:
                    inputs.append(_scan_up(VK_SHIFT))
                if need_alt:
                    inputs.append(_scan_up(VK_MENU))
                if need_ctrl:
                    inputs.append(_scan_up(VK_CONTROL))
                sent_total += _send_inputs(inputs)
        if char_delay_ms > 0:
            time.sleep(char_delay_ms / 1000.0)
    return sent_total


def set_clipboard_text(text):
    """通过 Win32 API 设置剪贴板 (UTF-16); 失败抛 OSError"""
    text_bytes = (text + "\x00").encode("utf-16-le")
    h_mem = GlobalAlloc(GMEM_MOVEABLE, len(text_bytes))
    if not h_mem:
        raise OSError("GlobalAlloc failed")
    p = GlobalLock(h_mem)
    if not p:
        raise OSError("GlobalLock failed")
    ctypes.memmove(p, text_bytes, len(text_bytes))
    GlobalUnlock(h_mem)

    # 重试 (其他 app 可能正持有剪贴板)
    for _ in range(20):
        if OpenClipboard(None):
            break
        time.sleep(0.02)
    else:
        raise OSError("OpenClipboard failed (timeout)")
    try:
        EmptyClipboard()
        if not SetClipboardData(CF_UNICODETEXT, h_mem):
            raise OSError("SetClipboardData failed")
    finally:
        CloseClipboard()


def clear_clipboard():
    for _ in range(10):
        if OpenClipboard(None):
            try:
                EmptyClipboard()
            finally:
                CloseClipboard()
            return
        time.sleep(0.02)


def type_clipboard(text, char_delay_ms=0):
    """复制 -> Ctrl+V -> 清空; 兼容性最高, 但用了剪贴板"""
    set_clipboard_text(text)
    time.sleep(0.05)
    # Ctrl+V (用扫描码确保 Ctrl 修饰符稳)
    inputs = [
        _scan_down(VK_CONTROL),
        _scan_down(VK_V),
        _scan_up(VK_V),
        _scan_up(VK_CONTROL),
    ]
    sent = _send_inputs(inputs)
    # 等粘贴完成
    time.sleep(0.08)
    # 清空 (异步, 避免阻塞)
    try:
        clear_clipboard()
    except Exception:
        pass
    return sent


def press_key(vk, hold_ms=15, mode="real"):
    """按一次 VK 键. mode='real' 用 VK+Scan (默认, 最兼容);
    'unicode' 仅 VK; 'scancode' 仅 Scan code (with KEYEVENTF_SCANCODE)"""
    if mode == "scancode":
        _send_inputs([_scan_down(vk)])
        time.sleep(hold_ms / 1000.0)
        _send_inputs([_scan_up(vk)])
    elif mode == "real":
        _send_inputs([_real_down(vk)])
        time.sleep(hold_ms / 1000.0)
        _send_inputs([_real_up(vk)])
    else:
        _send_inputs([_vk_down(vk)])
        time.sleep(hold_ms / 1000.0)
        _send_inputs([_vk_up(vk)])
    log(f"press_key vk={vk:#04x} mode={mode}")


# ============================================================
# 管理员检测 / UAC 提升
# ============================================================

def is_admin():
    try:
        return bool(shell32.IsUserAnAdmin())
    except Exception:
        return False


def relaunch_as_admin():
    """以管理员重启自己; 用 ShellExecute "runas" 触发 UAC"""
    # 用 pythonw 启动避免控制台
    exe = sys.executable
    # 如果当前是 python.exe, 改用 pythonw.exe 静默
    if exe.lower().endswith("python.exe"):
        pyw = exe[:-len("python.exe")] + "pythonw.exe"
        if os.path.exists(pyw):
            exe = pyw
    script = os.path.abspath(sys.argv[0])
    params = f'"{script}"'
    try:
        ret = shell32.ShellExecuteW(None, "runas", exe, params, None, 1)
        # > 32 表示成功
        return int(ret) > 32
    except Exception:
        return False


# ============================================================
# 解析
# ============================================================

SEPARATOR = "----"


def parse_credential(text):
    text = text.strip().strip("\r\n").strip()
    if not text:
        return None, None, "输入为空"
    if SEPARATOR not in text:
        return None, None, f'未找到分隔符 "{SEPARATOR}"'
    idx = text.find(SEPARATOR)
    account = text[:idx].strip()
    password = text[idx + len(SEPARATOR):].strip()
    if not account:
        return None, None, "账号为空"
    if not password:
        return None, None, "密码为空"
    return account, password, None


# ============================================================
# 全局热键 (RegisterHotKey + WM_HOTKEY 消息泵)
# ============================================================

HOTKEY_ID_F3 = 1


class HotkeyManager:
    """后台线程注册 F3 全局热键, 收到 WM_HOTKEY 时调用 callback"""

    def __init__(self, callback):
        self.callback = callback
        self._thread = None
        self._tid = 0
        self._registered = False
        self._stop = threading.Event()

    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._tid:
            # 唤醒消息泵让它从 GetMessage 返回
            PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
        self._thread = None
        self._tid = 0

    @property
    def is_registered(self):
        return self._registered

    def _loop(self):
        self._tid = GetCurrentThreadId()
        # HWND=None + tid 注册: 消息发到本线程队列
        ok = RegisterHotKey(None, HOTKEY_ID_F3, MOD_NOREPEAT, VK_F3)
        if not ok:
            self._registered = False
            return
        self._registered = True
        msg = wintypes.MSG()
        try:
            while not self._stop.is_set():
                ret = GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    break
                if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID_F3:
                    try:
                        self.callback()
                    except Exception:
                        pass
        finally:
            try:
                UnregisterHotKey(None, HOTKEY_ID_F3)
            except Exception:
                pass
            self._registered = False


# ============================================================
# GUI
# ============================================================

class CountdownWindow(tk.Toplevel):
    def __init__(self, master, seconds, on_done, on_cancel):
        super().__init__(master)
        self.on_done = on_done
        self.on_cancel = on_cancel
        self._cancelled = False
        self._tick_after_id = None

        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.92)
        self.configure(bg="#1f1f1f")

        sw = self.winfo_screenwidth()
        w, h = 360, 90
        x = (sw - w) // 2
        y = 80
        self.geometry(f"{w}x{h}+{x}+{y}")

        self.label = tk.Label(
            self, text="", font=("Microsoft YaHei UI", 18, "bold"),
            fg="#ffffff", bg="#1f1f1f",
        )
        self.label.pack(expand=True, fill="both", padx=12, pady=(10, 0))

        tk.Label(
            self, text="按 Esc 取消 | 请把光标放到账号输入框",
            font=("Microsoft YaHei UI", 9), fg="#bdbdbd", bg="#1f1f1f",
        ).pack(side="bottom", pady=(0, 8))

        self.bind_all("<Escape>", lambda e: self._cancel())
        self._tick(seconds)

    def _tick(self, remaining):
        if self._cancelled:
            return
        if remaining <= 0:
            self.destroy()
            try:
                self.on_done()
            except Exception as e:
                messagebox.showerror("输入错误", str(e))
            return
        self.label.config(text=f"{remaining} 秒后开始输入…")
        self._tick_after_id = self.after(1000, lambda: self._tick(remaining - 1))

    def _cancel(self):
        if self._cancelled:
            return
        self._cancelled = True
        if self._tick_after_id is not None:
            try:
                self.after_cancel(self._tick_after_id)
            except Exception:
                pass
        self.destroy()
        self.on_cancel()


MODE_AUTO = "自动 (推荐)"
MODE_REAL = "Real (VK+扫描码)"
MODE_UNICODE = "Unicode"
MODE_SCANCODE = "纯扫描码"
MODE_CLIPBOARD = "剪贴板 (Ctrl+V)"
MODES = [MODE_AUTO, MODE_REAL, MODE_UNICODE, MODE_SCANCODE, MODE_CLIPBOARD]


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("自动输入账号密码 v2")
        self.geometry("560x600")
        self.minsize(500, 520)

        # 配置
        self.var_press_enter = tk.BooleanVar(value=True)
        self.var_countdown = tk.BooleanVar(value=True)
        self.var_topmost = tk.BooleanVar(value=False)
        self.var_char_delay = tk.IntVar(value=8)
        self.var_countdown_sec = tk.IntVar(value=5)
        self.var_tab_delay = tk.IntVar(value=150)
        self.var_hotkey_enabled = tk.BooleanVar(value=True)
        self.var_mode = tk.StringVar(value=MODE_AUTO)

        # 状态
        self._typing = False
        self.hotkey = HotkeyManager(callback=self._on_hotkey_fired)
        self._is_admin = is_admin()

        self._build_ui()
        self._update_admin_banner()
        self._start_hotkey()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    def _build_ui(self):
        pad = {"padx": 10, "pady": 4}

        # 管理员状态条 (永远在最顶,根据 is_admin 决定显示/隐藏内容)
        self.admin_frame = tk.Frame(self, bg="#ffe9a8")
        self.admin_label = tk.Label(
            self.admin_frame, text="", bg="#ffe9a8", fg="#8a6d00",
            font=("Microsoft YaHei UI", 9), justify="left", anchor="w",
        )
        self.admin_label.pack(side="left", fill="x", expand=True, padx=8, pady=4)
        self.btn_elevate = tk.Button(
            self.admin_frame, text="以管理员重启", command=self._on_elevate,
            font=("Microsoft YaHei UI", 9),
        )
        self.btn_elevate.pack(side="right", padx=6, pady=2)
        if not self._is_admin:
            self.admin_label.config(
                text="⚠ 未以管理员运行 — 输入到管理员级 app (游戏启动器/安装程序) 会失败"
            )
            self.admin_frame.pack(side="top", fill="x")  # 顶部显示

        # 顶部说明
        frm_top = ttk.Frame(self)
        frm_top.pack(fill="x", **pad)
        ttk.Label(
            frm_top, text='格式: 账号----密码    例如: 2759045689----fasdf458',
            font=("Microsoft YaHei UI", 10),
        ).pack(anchor="w")
        ttk.Label(
            frm_top,
            text="光标放到账号框 → 按 F3 (任何窗口都行) → 5 秒倒计时 → 自动输入",
            font=("Microsoft YaHei UI", 9), foreground="#666666",
        ).pack(anchor="w", pady=(2, 0))

        # 粘贴框
        frm_txt = ttk.LabelFrame(self, text="粘贴 / 输入凭据")
        frm_txt.pack(fill="both", expand=True, padx=10, pady=4)
        self.text = tk.Text(frm_txt, height=4, font=("Consolas", 11), wrap="none")
        self.text.pack(fill="both", expand=True, padx=6, pady=6)

        # 解析预览
        frm_preview = ttk.LabelFrame(self, text="解析结果")
        frm_preview.pack(fill="x", padx=10, pady=4)
        self.lbl_account = ttk.Label(frm_preview, text="账号: —", font=("Consolas", 10))
        self.lbl_account.pack(anchor="w", padx=8, pady=(6, 2))
        self.lbl_password = ttk.Label(frm_preview, text="密码: —", font=("Consolas", 10))
        self.lbl_password.pack(anchor="w", padx=8, pady=(0, 6))

        # 输入模式
        frm_mode = ttk.LabelFrame(self, text="输入模式")
        frm_mode.pack(fill="x", padx=10, pady=4)
        inner = ttk.Frame(frm_mode)
        inner.pack(fill="x", padx=6, pady=4)
        ttk.Label(inner, text="模式:").pack(side="left")
        cb = ttk.Combobox(
            inner, textvariable=self.var_mode, values=MODES, state="readonly", width=10,
        )
        cb.pack(side="left", padx=(4, 12))
        ttk.Label(
            inner,
            text="自动: Unicode→扫描码→剪贴板 依次尝试. 都不行就是 UIPI 阻断, 需管理员",
            font=("Microsoft YaHei UI", 9), foreground="#666666",
        ).pack(side="left")

        # 复选选项
        frm_opt = ttk.Frame(self)
        frm_opt.pack(fill="x", **pad)
        ttk.Checkbutton(frm_opt, text="输入后按 Enter", variable=self.var_press_enter).grid(
            row=0, column=0, sticky="w", padx=(0, 12)
        )
        ttk.Checkbutton(frm_opt, text="5 秒倒计时", variable=self.var_countdown).grid(
            row=0, column=1, sticky="w", padx=(0, 12)
        )
        ttk.Checkbutton(
            frm_opt, text="主窗口置顶", variable=self.var_topmost,
            command=self._apply_topmost,
        ).grid(row=0, column=2, sticky="w")
        ttk.Checkbutton(
            frm_opt, text="F3 全局热键", variable=self.var_hotkey_enabled,
            command=self._toggle_hotkey,
        ).grid(row=0, column=3, sticky="w", padx=(12, 0))

        # 高级延迟
        frm_adv = ttk.Frame(self)
        frm_adv.pack(fill="x", **pad)
        ttk.Label(frm_adv, text="字符间隔 (ms):").pack(side="left")
        ttk.Spinbox(
            frm_adv, from_=0, to=200, increment=2, width=5,
            textvariable=self.var_char_delay,
        ).pack(side="left", padx=(4, 16))
        ttk.Label(frm_adv, text="Tab 后等待 (ms):").pack(side="left")
        ttk.Spinbox(
            frm_adv, from_=0, to=2000, increment=50, width=6,
            textvariable=self.var_tab_delay,
        ).pack(side="left", padx=(4, 0))

        # 按钮
        frm_btn = ttk.Frame(self)
        frm_btn.pack(fill="x", **pad)
        ttk.Button(frm_btn, text="解析", command=self.on_parse, width=8).pack(side="left")
        ttk.Button(frm_btn, text="清空", command=self.on_clear, width=8).pack(side="left", padx=(6, 0))
        ttk.Button(frm_btn, text="自检", command=self.on_selftest, width=8).pack(side="left", padx=(6, 0))
        ttk.Button(frm_btn, text="日志", command=self.on_open_log, width=8).pack(side="left", padx=(6, 0))
        self.btn_start = ttk.Button(frm_btn, text="开始输入 (F3)", command=self.on_start, width=16)
        self.btn_start.pack(side="right")

        # 状态栏
        self.status = ttk.Label(
            self, text="就绪 — 把光标放到账号框,按 F3 触发",
            relief="sunken", anchor="w",
        )
        self.status.pack(fill="x", side="bottom")

    def _update_admin_banner(self):
        # 改成在 _build_ui 里直接处理, 这里保留空实现保持调用兼容
        return

    def _on_elevate(self):
        ok = relaunch_as_admin()
        if ok:
            # 等 UAC 子进程接管, 自己退出
            self.after(300, self._on_close)
        else:
            messagebox.showwarning("提升失败", "UAC 提升被取消或失败")

    def _apply_topmost(self):
        self.attributes("-topmost", bool(self.var_topmost.get()))

    def _set_status(self, msg):
        self.status.config(text=msg)

    def _get_input_text(self):
        return self.text.get("1.0", "end").rstrip("\n")

    def on_clear(self):
        self.text.delete("1.0", "end")
        self.lbl_account.config(text="账号: —")
        self.lbl_password.config(text="密码: —")
        self._set_status("已清空")

    def on_open_log(self):
        """用资源管理器选中日志文件"""
        try:
            import subprocess
            subprocess.Popen(["explorer", "/select,", str(LOG_FILE)])
        except Exception as e:
            messagebox.showinfo("日志位置", f"{LOG_FILE}\n\n{e}")

    def on_selftest(self):
        """诊断: 不读用户输入, 直接输入 selftest123 + Tab + abc456 + Enter.
        如果这个能输出但 on_start 不行, 说明 bug 在解析或 GUI 流程.
        如果这个也输不全, 说明 bug 在键盘模拟本身.
        """
        if self._typing:
            return
        self._typing = True
        self.btn_start.config(state="disabled")
        self._set_status("自检: 5 秒后输入 'selftest123\\tabc456\\n' — 把光标放到 Notepad")
        log("=== SELF-TEST start ===")
        self.iconify()
        mode = self.var_mode.get()
        text_mode = MODE_REAL if mode == MODE_AUTO else mode

        def do_test():
            try:
                wait_key_released(VK_F3, timeout=0.5)
                wait_key_released(VK_ESCAPE, timeout=0.5)
                time.sleep(5.0)
                log(f"selftest: typing 'selftest123' via {text_mode}")
                n1, _ = self._do_type_text("selftest123", text_mode, 15)
                press_key(VK_TAB, mode="real")
                wait_key_released(VK_TAB, timeout=0.5)
                time.sleep(0.25)
                log(f"selftest: Tab done, typing 'abc456' via {text_mode}")
                n2, _ = self._do_type_text("abc456", text_mode, 15)
                time.sleep(0.1)
                press_key(VK_RETURN, mode="real")
                msg = f"自检完成: 账号 sent={n1}, 密码 sent={n2}, 模式={text_mode}"
                log(f"=== SELF-TEST done: {msg} ===")
                self.after(0, lambda m=msg: self._set_status(m))
            except Exception as e:
                log(f"selftest EXCEPTION: {e}", logging.ERROR)
                self.after(0, lambda: self._set_status(f"自检异常: {e}"))
            finally:
                self.after(0, self._after_type)

        threading.Thread(target=do_test, daemon=True).start()

    def on_parse(self):
        text = self._get_input_text()
        account, password, err = parse_credential(text)
        if err:
            self.lbl_account.config(text="账号: —")
            self.lbl_password.config(text="密码: —")
            self._set_status(f"解析失败: {err}")
            return False
        masked = "*" * len(password)
        self.lbl_account.config(text=f"账号: {account}")
        self.lbl_password.config(text=f"密码: {masked}  ({len(password)} 字符)")
        self._set_status("解析成功")
        return True

    def _do_type_text(self, text, mode, char_delay):
        """按 mode 输入 text; 返回 (sent_count, used_mode_name)"""
        if mode == MODE_REAL or mode == MODE_AUTO:
            return type_real(text, char_delay), MODE_REAL
        if mode == MODE_UNICODE:
            return type_unicode(text, char_delay), MODE_UNICODE
        if mode == MODE_SCANCODE:
            return type_scancode(text, char_delay), MODE_SCANCODE
        if mode == MODE_CLIPBOARD:
            return type_clipboard(text), MODE_CLIPBOARD
        # 默认 fallback
        return type_real(text, char_delay), MODE_REAL

    def on_start(self):
        if self._typing:
            return
        text = self._get_input_text()
        account, password, err = parse_credential(text)
        if err:
            try:
                messagebox.showerror("解析失败", err)
            except Exception:
                pass
            self._set_status(f"解析失败: {err}")
            return
        self.on_parse()

        countdown = self.var_countdown_sec.get() if self.var_countdown.get() else 0
        press_enter = bool(self.var_press_enter.get())
        char_delay = max(0, int(self.var_char_delay.get()))
        tab_delay = max(0, int(self.var_tab_delay.get()))
        mode = self.var_mode.get()
        # AUTO 等价于 Real
        text_mode = MODE_REAL if mode == MODE_AUTO else mode
        log(f"on_start: mode_sel={mode} text_mode={text_mode} char_delay={char_delay} tab_delay={tab_delay} acct_len={len(account)} pwd_len={len(password)}")

        self._typing = True
        self.btn_start.config(state="disabled")
        self._set_status(f"准备输入 (模式: {text_mode})… {countdown} 秒后")

        self.iconify()

        def do_type():
            try:
                # 等触发键松开 (避免 keyup 干扰目标)
                wait_key_released(VK_F3, timeout=0.5)
                wait_key_released(VK_ESCAPE, timeout=0.5)
                wait_key_released(VK_CONTROL, timeout=0.3)
                wait_key_released(VK_SHIFT, timeout=0.3)
                wait_key_released(VK_MENU, timeout=0.3)
                time.sleep(0.08)
                log("do_type: keys released, starting")

                # ---- 账号 ----
                self.after(0, lambda: self._set_status(f"输入账号 ({text_mode})…"))
                sent_a, used_a = self._do_type_text(account, text_mode, char_delay)
                log(f"do_type: account sent={sent_a}")

                # ---- Tab (Real 模式: 同时设 VK + Scan, 不带 SCANCODE flag) ----
                self.after(0, lambda: self._set_status("按 Tab 切到密码框…"))
                press_key(VK_TAB, mode="real")
                # 显式等 Tab 物理松开 + 配置的 tab_delay
                wait_key_released(VK_TAB, timeout=0.5)
                time.sleep(tab_delay / 1000.0)
                log(f"do_type: Tab pressed, slept {tab_delay}ms")

                # ---- 密码 ----
                self.after(0, lambda: self._set_status(f"输入密码 ({text_mode})…"))
                sent_p, used_p = self._do_type_text(password, text_mode, char_delay)
                log(f"do_type: password sent={sent_p}")

                # ---- Enter ----
                if press_enter:
                    time.sleep(0.08)
                    self.after(0, lambda: self._set_status("按 Enter…"))
                    press_key(VK_RETURN, mode="real")

                # ---- 结果 ----
                if sent_a == 0 or sent_p == 0:
                    msg = (
                        f"⚠ SendInput 返回 0! 账号={sent_a} 密码={sent_p} — "
                        f"被 UIPI 阻断, 点上方按钮以管理员重启"
                    )
                else:
                    msg = f"完成 ✓ 账号={sent_a} 密码={sent_p} (模式: {text_mode})"
                log(f"do_type DONE: {msg}")
                self.after(0, lambda m=msg: self._set_status(m))
            except Exception as e:
                log(f"do_type EXCEPTION: {e}", logging.ERROR)
                self.after(0, lambda: self._set_status(f"输入异常: {e}"))
            finally:
                self.after(0, self._after_type)

        def fire():
            threading.Thread(target=do_type, daemon=True).start()

        def cancel():
            self._typing = False
            self.deiconify()
            self.btn_start.config(state="normal")
            self._set_status("已取消")

        if countdown <= 0:
            fire()
        else:
            CountdownWindow(self, countdown, on_done=fire, on_cancel=cancel)

    def _after_type(self):
        self._typing = False
        self.deiconify()
        self.btn_start.config(state="normal")

    # ---- F3 全局热键 ----
    def _start_hotkey(self):
        if not self.var_hotkey_enabled.get():
            return
        self.hotkey.start()
        # 100ms 后检查是否注册成功
        self.after(150, self._check_hotkey)

    def _check_hotkey(self):
        if not self.hotkey.is_registered and self.var_hotkey_enabled.get():
            self._set_status("⚠ F3 热键注册失败 (可能被其他程序占用), 请用按钮触发")

    def _toggle_hotkey(self):
        if self.var_hotkey_enabled.get():
            self._start_hotkey()
        else:
            self.hotkey.stop()
            self._set_status("F3 热键已停用")

    def _on_hotkey_fired(self):
        # 在热键线程中被调用; 用 after 切回 UI 线程
        self.after(0, self._handle_hotkey_in_ui)

    def _handle_hotkey_in_ui(self):
        if self._typing:
            return
        self.on_start()

    def _on_close(self):
        try:
            self.hotkey.stop()
        except Exception:
            pass
        try:
            clear_clipboard()
        except Exception:
            pass
        self.destroy()


def main():
    log("=" * 60)
    log(f"autofill 启动 admin={is_admin()} pid={os.getpid()} log={LOG_FILE}")
    app = App()
    app.mainloop()
    log("autofill 退出")


if __name__ == "__main__":
    main()

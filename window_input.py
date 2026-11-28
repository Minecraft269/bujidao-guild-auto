# -*- coding: utf-8 -*-
"""
window_input.py —— 窗口操作与模拟输入
======================================
职责:
  * 按关键词查找游戏窗口并置前(ctypes,零额外依赖)
  * 聊天键解析:auto(读 options.txt key_key.chat)/ 中文别名 / 直接键名
  * 模拟人工输入:聊天键 → 剪贴板粘贴 → 回车,带随机延时
"""
import ctypes
import random
import time
from ctypes import wintypes

import pyautogui
import pyperclip

from config import KEY_ALIASES

# ---------------------------------------------------------------------------
# Windows 窗口 API(ctypes)
# ---------------------------------------------------------------------------
user32 = ctypes.windll.user32
SW_RESTORE = 9
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002


def _enum_windows():
    """枚举所有可见窗口,返回 [(hwnd, 标题), ...]。"""
    results = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length > 0:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                results.append((hwnd, buf.value))
        return True

    user32.EnumWindows(_cb, 0)
    return results


def find_game_window(keywords):
    """按关键词(列表,大小写不敏感)查找游戏窗口,返回 hwnd 或 None。
    实现按窗口 z-order 顺序枚举,关键词按配置列表顺序匹配(首个命中关键词优先);
    窗口间顺序由系统决定,若存在多个候选窗口,建议 window_keywords 更精确。"""
    if not keywords:
        return None
    lowered = [str(k).lower() for k in keywords]
    for win in _enum_windows():
        title = win[1].lower()
        for kw in lowered:
            if kw in title:
                return win[0]
    return None


def activate_window(hwnd):
    """置前并恢复窗口(最小化则还原)。SetForegroundWindow 受限时用 Alt 键解锁。"""
    user32.ShowWindow(hwnd, SW_RESTORE)
    # 绕过 SetForegroundWindow 的焦点限制:模拟一次 Alt 按下/抬起
    user32.keybd_event(VK_MENU, 0, 0, 0)
    user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
    ok = user32.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    return bool(ok)


# ---------------------------------------------------------------------------
# 键名解析
# ---------------------------------------------------------------------------
# Minecraft options.txt 键名 → pyautogui 键名
MC_KEY_TO_PYAUTOGUI = {
    "key.keyboard.enter": "enter",
    "key.keyboard.space": "space",
    "key.keyboard.escape": "esc",
    "key.keyboard.tab": "tab",
    "key.keyboard.backspace": "backspace",
    "key.keyboard.delete": "delete",
    "key.keyboard.home": "home",
    "key.keyboard.end": "end",
    "key.keyboard.up": "up",
    "key.keyboard.down": "down",
    "key.keyboard.left": "left",
    "key.keyboard.right": "right",
    "key.keyboard.slash": "/",
    "key.keyboard.period": ".",
    "key.keyboard.comma": ",",
    "key.keyboard.minus": "-",
    "key.keyboard.equal": "=",
    "key.keyboard.left.bracket": "[",
    "key.keyboard.right.bracket": "]",
    "key.keyboard.backslash": "\\",
    "key.keyboard.semicolon": ";",
    "key.keyboard.apostrophe": "'",
    "key.keyboard.grave.accent": "`",
    "key.keyboard.left.shift": "shift",
    "key.keyboard.right.shift": "shiftright",
    "key.keyboard.left.control": "ctrl",
    "key.keyboard.right.control": "ctrlright",
    "key.keyboard.left.alt": "alt",
    "key.keyboard.right.alt": "altright",
    "key.keyboard.caps.lock": "capslock",
    "key.keyboard.print.screen": "printscreen",
    "key.keyboard.scroll.lock": "scrolllock",
    "key.keyboard.pause": "pause",
    "key.keyboard.insert": "insert",
    "key.keyboard.page.up": "pageup",
    "key.keyboard.page.down": "pagedown",
    "key.keyboard.num.lock": "numlock",
}
for _i in range(10):
    MC_KEY_TO_PYAUTOGUI[f"key.keyboard.{_i}"] = str(_i)
for _c in "abcdefghijklmnopqrstuvwxyz":
    MC_KEY_TO_PYAUTOGUI[f"key.keyboard.{_c}"] = _c
for _i in range(1, 13):
    MC_KEY_TO_PYAUTOGUI[f"key.keyboard.f{_i}"] = f"f{_i}"


def read_chat_key_from_options(options_path):
    """读取 options.txt 的 key_key.chat 值,返回 pyautogui 键名;失败返回 None。
    编码兼容:依次尝试 utf-8 / gbk / gb2312。"""
    try:
        raw = None
        with open(options_path, "rb") as f:
            data = f.read()
        for enc in ("utf-8", "gbk", "gb2312"):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            text = data.decode("gbk", errors="replace")
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("key_key.chat:"):
                raw = line.split(":", 1)[1].strip()
                break
    except OSError:
        return None
    if not raw:
        return None
    return MC_KEY_TO_PYAUTOGUI.get(raw)


def resolve_chat_key(cfg):
    """解析聊天键配置,返回 pyautogui 键名。
    支持:
      * "auto" —— 读 options.txt 的 key_key.chat(读取失败回退默认 't')
      * 中文别名 —— 如 "回车" → "enter"(见 config.KEY_ALIASES)
      * 直接 pyautogui 键名 —— 如 "t" / "enter" / "space"
    """
    key = str(cfg.get("chat_key", "auto")).strip()
    if key == "auto":
        resolved = read_chat_key_from_options(cfg.get("game_options", ""))
        if resolved:
            return resolved
        return "t"  # 回退:原脚本默认聊天键
    if key in KEY_ALIASES:
        return KEY_ALIASES[key]
    return key.lower()


# ---------------------------------------------------------------------------
# 模拟人工输入
# ---------------------------------------------------------------------------
class HumanInput:
    """模拟人工的键鼠输入(剪贴板粘贴中文,随机延时防检测)。"""

    def __init__(self, cfg):
        self.chat_key = resolve_chat_key(cfg)
        self.delays = cfg.get("delays", {})

    def _rand(self, key_min, key_max):
        return random.uniform(self.delays.get(key_min, 0.3), self.delays.get(key_max, 0.6))

    def wait_between_commands(self):
        """命令间随机等待。"""
        time.sleep(self._rand("min_send_interval", "max_send_interval"))

    def _open_chat(self):
        pyautogui.press(self.chat_key)
        time.sleep(self._rand("min_chat_key_delay", "max_chat_key_delay"))

    def send_chat_text(self, text):
        """发送一条聊天/命令:开聊天 → 粘贴 → 回车。"""
        self._open_chat()
        pyperclip.copy(text)
        time.sleep(0.05)
        pyautogui.hotkey("ctrl", "v")
        time.sleep(self._rand("min_paste_to_enter", "max_paste_to_enter"))
        pyautogui.press("enter")

    def send_command(self, cmd, wait=True):
        """发送游戏命令;wait=True 时附加命令间随机等待。"""
        self.send_chat_text(cmd)
        if wait:
            self.wait_between_commands()

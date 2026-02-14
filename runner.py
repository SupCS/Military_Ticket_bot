import os
import sys
import time
from pathlib import Path
import tkinter as tk
import threading
import ctypes

import cv2
import numpy as np
import pyautogui
import pyperclip
import keyboard
import configparser


def get_base_dir() -> Path:
    # Если запущено как собранный exe (PyInstaller)
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # Если запущено как обычный .py
    return Path(__file__).resolve().parent


BASE = get_base_dir()
TMP = BASE / "temp"
TMP.mkdir(parents=True, exist_ok=True)

SETTINGS_INI = BASE / "settings.ini"

COMMANDS_FILE = BASE / "commands.txt"
FOUND_FILE = BASE / "found_zeros.txt"
PROCESSED_LOG = BASE / "processed_log.txt"

ZERO_IMG = BASE / "zero.png"
ONE_IMG = BASE / "one.png"
CAP_LAST = TMP / "cap_last.png"

SLEEP_AFTER_PASTE = 0.12
SLEEP_AFTER_ENTER = 0.90
SLEEP_BEFORE_CHECK = 0.35
SLEEP_BETWEEN_LINES = 0.70

ZERO_THRESH = 0.90
ONE_THRESH = 0.90

TOGGLE_KEY = "F8"
EXIT_KEY = "F10"

stop_flag = False
running = False
runner_thread = None
overlay = None
exiting = False

# ---------------- SETTINGS (INI) ----------------

DEFAULT_COORDS = (845, 580, 1080, 630)

def ensure_settings_ini():
    if SETTINGS_INI.exists():
        return
    cfg = configparser.ConfigParser()
    cfg["screen_region"] = {
        "x1": str(DEFAULT_COORDS[0]),
        "y1": str(DEFAULT_COORDS[1]),
        "x2": str(DEFAULT_COORDS[2]),
        "y2": str(DEFAULT_COORDS[3]),
    }
    with SETTINGS_INI.open("w", encoding="utf-8") as f:
        cfg.write(f)

def load_coords_from_ini():
    ensure_settings_ini()

    cfg = configparser.ConfigParser()
    cfg.read(SETTINGS_INI, encoding="utf-8")

    if not cfg.has_section("screen_region"):
        raise ValueError(f"В {SETTINGS_INI} нет секции [screen_region]")

    x1 = cfg.getint("screen_region", "x1", fallback=DEFAULT_COORDS[0])
    y1 = cfg.getint("screen_region", "y1", fallback=DEFAULT_COORDS[1])
    x2 = cfg.getint("screen_region", "x2", fallback=DEFAULT_COORDS[2])
    y2 = cfg.getint("screen_region", "y2", fallback=DEFAULT_COORDS[3])

    if x2 <= x1 or y2 <= y1:
        raise ValueError(f"Некорректные координаты в {SETTINGS_INI}: x2<=x1 или y2<=y1")

    return x1, y1, x2, y2

X1, Y1, X2, Y2 = load_coords_from_ini()

# ---------------- Windows no-activate overlay ----------------

user32 = ctypes.windll.user32
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080

def make_window_noactivate(hwnd: int):
    ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    ex_style |= (WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW)
    user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style)

# ---------------- OVERLAY ----------------

class Overlay:
    def __init__(self, x: int, y: int):
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#111111")

        self.var = tk.StringVar(value="F8 = старт/стоп | F10 = выход")

        frame = tk.Frame(self.root, bg="#111111", padx=2, pady=2)
        frame.pack()

        self.label = tk.Label(
            frame,
            textvariable=self.var,
            font=("Consolas", 11),
            fg="white",
            bg="black",
            justify="left",
            padx=8,
            pady=6
        )
        self.label.pack()

        self.root.geometry(f"+{x}+{y}")

        self.root.update_idletasks()
        hwnd = self.root.winfo_id()
        make_window_noactivate(hwnd)

        self.root.protocol("WM_DELETE_WINDOW", request_exit)

    def set_text(self, text: str):
        self.root.after(0, lambda: self.var.set(text))

# ---------------- CORE ----------------

def load_gray(path: Path) -> np.ndarray:
    img = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
    if img is None:
        raise FileNotFoundError(f"Не читается картинка: {path}")
    return img

def grab_region_gray(x1, y1, x2, y2) -> np.ndarray:
    w = x2 - x1
    h = y2 - y1
    shot = pyautogui.screenshot(region=(x1, y1, w, h))
    shot.save(str(CAP_LAST))
    arr = np.array(shot)
    return cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)

def match_template(gray: np.ndarray, templ: np.ndarray, thresh: float):
    if templ.shape[0] > gray.shape[0] or templ.shape[1] > gray.shape[1]:
        return False, 0.0
    res = cv2.matchTemplate(gray, templ, cv2.TM_CCOEFF_NORMED)
    _, max_val, _, _ = cv2.minMaxLoc(res)
    return (max_val >= thresh), float(max_val)

def is_zero_in_region(gray: np.ndarray, zero_t: np.ndarray, one_t: np.ndarray):
    zero_ok, zero_score = match_template(gray, zero_t, ZERO_THRESH)
    one_ok, one_score = match_template(gray, one_t, ONE_THRESH)
    return (zero_ok and (not one_ok)), {"zero_score": zero_score, "one_score": one_score}

def send_command(cmd: str):
    pyperclip.copy(cmd)
    pyautogui.hotkey("ctrl", "v")
    time.sleep(SLEEP_AFTER_PASTE)
    pyautogui.press("enter")
    time.sleep(SLEEP_AFTER_ENTER)

def ensure_commands_file():
    if COMMANDS_FILE.exists():
        return
    COMMANDS_FILE.write_text("", encoding="utf-8")

def read_commands():
    ensure_commands_file()
    text = COMMANDS_FILE.read_text(encoding="utf-8", errors="ignore")
    lines = [ln.strip() for ln in text.splitlines()]
    return [ln for ln in lines if ln]

def append_line(path: Path, line: str):
    with path.open("a", encoding="utf-8", newline="") as f:
        f.write(line + "\n")

def clear_output_files():
    for p in [FOUND_FILE, PROCESSED_LOG]:
        with p.open("w", encoding="utf-8"):
            pass

# ---------------- RUNNER ----------------

def run_batch():
    global stop_flag, running

    if running:
        return

    running = True
    stop_flag = False

    try:
        zero_t = load_gray(ZERO_IMG)
        one_t = load_gray(ONE_IMG)

        cmds = read_commands()
        if not cmds:
            print("commands.txt пустой")
            if overlay is not None:
                overlay.set_text("commands.txt пустой")
            return

        print("RUN: активируй окно ввода")
        if overlay is not None:
            overlay.set_text("RUN: активируй окно ввода...")

        time.sleep(0.6)

        for i, cmd in enumerate(cmds, start=1):
            if stop_flag or exiting:
                print("STOPPED")
                if overlay is not None:
                    overlay.set_text("STOPPED")
                break

            append_line(PROCESSED_LOG, cmd)

            send_command(cmd)
            time.sleep(SLEEP_BEFORE_CHECK)

            gray = grab_region_gray(X1, Y1, X2, Y2)
            found, dbg = is_zero_in_region(gray, zero_t, one_t)

            status = "ZERO" if found else "no"
            msg = f"[{i}/{len(cmds)}] {status} | {cmd} | z={dbg['zero_score']:.3f} o={dbg['one_score']:.3f}"
            print(msg)
            if overlay is not None:
                overlay.set_text(msg)

            if found:
                append_line(FOUND_FILE, cmd)

            time.sleep(SLEEP_BETWEEN_LINES)

        if not stop_flag and not exiting:
            print("DONE")
            if overlay is not None:
                overlay.set_text("DONE")

    finally:
        running = False
        stop_flag = False

def start_runner_thread():
    global runner_thread
    if runner_thread is not None and runner_thread.is_alive():
        return
    runner_thread = threading.Thread(target=run_batch, daemon=True)
    runner_thread.start()

def toggle_f8():
    global stop_flag
    if exiting:
        return

    if running:
        stop_flag = True
        print("STOP requested (F8)")
        if overlay is not None:
            overlay.set_text("STOP requested (F8)")
        return

    start_runner_thread()

# ---------------- CLEAN EXIT ----------------

def request_exit():
    global exiting, stop_flag
    if exiting:
        return

    exiting = True
    stop_flag = True

    print("EXIT requested")
    if overlay is not None:
        overlay.set_text("EXIT...")

    def _do_exit():
        for _ in range(20):
            if not running:
                break
            time.sleep(0.05)

        try:
            keyboard.unhook_all_hotkeys()
        except Exception:
            pass

        try:
            if overlay is not None:
                overlay.root.quit()
                overlay.root.destroy()
        except Exception:
            pass

        os._exit(0)

    threading.Thread(target=_do_exit, daemon=True).start()

# ---------------- INIT ----------------

def main():
    global overlay

    for p in [ZERO_IMG, ONE_IMG]:
        if not p.exists():
            raise FileNotFoundError(f"Нет файла: {p}")

    ensure_commands_file()
    clear_output_files()

    ox = X2 + 12
    oy = Y1
    overlay = Overlay(ox, oy)

    print("Готово.")
    print("F8 = старт/стоп")
    print("F10 = выход")
    print(f"Base dir: {BASE}")
    print(f"settings.ini: {SETTINGS_INI}")
    print(f"Регион: X1={X1}, Y1={Y1}, X2={X2}, Y2={Y2}")
    print(f"Последний скрин будет тут: {CAP_LAST}")

    keyboard.add_hotkey(TOGGLE_KEY, toggle_f8)
    keyboard.add_hotkey(EXIT_KEY, request_exit)

    overlay.root.mainloop()

if __name__ == "__main__":
    main()

"""共用 CLI UI 元件：rich 彩色輸出 + questionary 方向鍵互動"""
import ctypes
import os
import sys
from rich import box
from rich.console import Console
from rich.panel import Panel
from prompt_toolkit import PromptSession
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys
import questionary
from questionary import Choice

# [reason] Windows Terminal 下 prompt_toolkit 會探測 ENABLE_VIRTUAL_TERMINAL_INPUT（幾乎必成功）
# 並改用 Vt100ConsoleInputReader：單獨的 ESC 鍵被當成 escape 序列前綴緩衝，派發依賴 0.5 秒 flush
# timer，且 timer 會被任何後續輸入事件（KEYUP、滑鼠移動）重置，造成 ESC「完全沒反應」。
# 強制走傳統 ConsoleInputReader（VK 碼路徑）：ESC 立即派發；方向鍵、Ctrl+Enter、貼上批次偵測行為不變。
if sys.platform == "win32":
    import prompt_toolkit.input.defaults as _pt_input_defaults
    from prompt_toolkit.input import win32 as _pt_win32

    class _ClassicWin32Input(_pt_win32.Win32Input):
        def __init__(self, stdin=None):
            _pt_win32._Win32InputBase.__init__(self)
            self.console_input_reader = _pt_win32.ConsoleInputReader()

        def raw_mode(self):
            return _pt_win32.raw_mode(use_win10_virtual_terminal_input=False)

    _pt_input_defaults.create_input = (
        lambda stdin=None, always_prefer_tty=False: _ClassicWin32Input(stdin)
    )

    # [reason] 共用的 windll.kernel32 函式物件不可改 argtypes：prompt_toolkit 以
    # DWORD(c_ulong) 傳 STD_INPUT_HANDLE，全域改型別會令其爆 ArgumentError
    # （主選單無限重繪閃爍的根因）。私有實例隔離，互不干擾。
    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _K32.GetStdHandle.argtypes = (ctypes.c_int,)
    _K32.GetStdHandle.restype = ctypes.c_void_p
    _K32.GetNumberOfConsoleInputEvents.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint))
    _K32.FlushConsoleInputBuffer.argtypes = (ctypes.c_void_p,)
else:
    _K32 = None

# [reason] 未經 start.bat 啟動時（如 cp950 主控台），強制 UTF-8 輸出避免符號編碼崩潰
if os.name == "nt":
    for _stream in (sys.stdout, sys.stderr):
        try:
            if _stream and _stream.encoding and _stream.encoding.lower().replace("-", "") != "utf8":
                _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

def _enable_windows_vt():
    """[reason] 傳統 conhost 未開 VT 時：rich Live 每次重繪會換行堆疊、
    prompt_toolkit 反白與 ❯ 箭頭因 CJK 寬度計算錯位。啟用後兩者改走 ANSI/VT 路徑。"""
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        pass

_enable_windows_vt()

console = Console()

# [reason] verbose 以 SCRAPER_VERBOSE 環境變數初始化：子程序（main.py / scrape_to_markdown.py）
# 由 cli_interface.py 帶環境變數啟動，import 時即自動繼承開關狀態
VERBOSE = os.environ.get("SCRAPER_VERBOSE", "0").strip().lower() in ("1", "true", "yes", "y")

def set_verbose(enabled):
    """切換詳細輸出模式（--verbose 或偏好設定用）"""
    global VERBOSE
    VERBOSE = bool(enabled)

def debug(msg):
    """詳細輸出：僅 verbose 模式顯示，暗灰色識別"""
    if VERBOSE:
        console.print(f"[dim]· {msg}[/dim]")

def ok(msg):
    console.print(f"[green]✔[/green] {msg}")

def err(msg):
    console.print(f"[red]✘ {msg}[/red]")

def warn(msg):
    console.print(f"[yellow]⚠ {msg}[/yellow]")

def info(msg):
    console.print(f"[cyan]ℹ[/cyan] {msg}")

def plain(msg=""):
    console.print(msg)

def banner(title=None):
    """區塊大標題：雙線框面板"""
    console.print(Panel(
        f"[bold cyan]{title}[/bold cyan]" if title else "",
        box=box.DOUBLE, border_style="cyan", padding=(0, 2),
    ))

def panel(lines, title=None, style="cyan"):
    """彩色框資訊區塊：lines 為字串或字串清單（可含 rich markup）"""
    if isinstance(lines, str):
        lines = [lines]
    console.print(Panel(
        "\n".join(lines),
        box=box.ROUNDED, border_style=style,
        title=title, title_align="left", padding=(0, 2),
    ))

# [reason] questionary 2.1.1 預設樣式漏定義 class:highlighted，select 指向行反白隱形
# （可見的反白只是終端游標停在該行，與箭頭視覺分離造成錯位錯覺），故自訂樣式補上底色
STYLE = questionary.Style([
    ("highlighted", "bg:#5f819d"),
    ("pointer", "bold cyan"),
    ("answer", "bold cyan"),
    # [reason] prompt_toolkit 內建 ("selected","reverse") 優先級較高會給 default 行永久反白，須以 noreverse 反制
    ("selected", "noreverse"),
])

# [reason] questionary select 把 default 命中走 class:selected（checkbox 殘留機制），
# 且該分支優先於指向高亮，導致箭頭在 default 行上時底色消失；select 場景 Enter 回傳值
# 只看 pointed_at 與 selected 無關，故直接淨空使指向行一律套 class:highlighted
from questionary.prompts.common import InquirerControl
InquirerControl._is_selected = lambda self, choice: False

def _drain_console_input():
    """[reason] 偵測/爬蟲子程序期間（無提示在讀鍵）按下的 ESC/Enter 會滯留主控台輸入佇列，
    被下一個提示瞬間吞掉造成誤中止（幽靈取消）；提示前清空佇列。非 Windows 或非主控台靜默略過"""
    if os.name != "nt":
        return
    try:
        _K32.FlushConsoleInputBuffer(_K32.GetStdHandle(-10))  # STD_INPUT_HANDLE
    except Exception:
        pass

# [reason] questionary text/confirm 經 PromptSession 會把綁定合併成 _MergedKeyBindings
# （KeyBindingsBase 刻意不提供 add），無法事後注入，須以 key_bindings kwarg 傳入；
# select 的 Application 直接掛 KeyBindings，可事後注入。handler 無狀態，可跨提示共用。
_ESC_KB = KeyBindings()

@_ESC_KB.add("escape", eager=True)
def _esc_abort_event(event):
    """ESC=中止：與 questionary 內建 Ctrl-C 同路徑，.ask() 回 None。
    [reason] 實體 Ctrl+Enter 被 classic reader 編碼為 [Escape, ControlJ]（META-Enter
    模擬，win32.py 499-509 行）；序列中的 ControlJ 到來時吞掉整組、不中止"""
    kp = event.app.key_processor
    if kp.input_queue and kp.input_queue[0].key == Keys.ControlJ:
        kp.input_queue.popleft()
        return
    event.app.exit(exception=KeyboardInterrupt, style="class:aborting")

def bind_esc_abort(question):
    """[reason] 於既有 question 物件事後注入 ESC=中止（與內建 Ctrl-C 同路徑），.ask() 回 None。
    eager=True 必要：預設綁定在 app 綁定之後合併，非 eager 會被 matches[-1] 蓋掉。
    registry 不支援 add 時（如 text 的 _MergedKeyBindings）僅記錄，絕不阻斷提示本身"""
    try:
        question.application.key_bindings.add("escape", eager=True)(_esc_abort_event)
    except AttributeError:
        debug("ESC 注入不支援此 prompt 型別，略過")
    return question

def _safe(fn, *args, **kwargs):
    """ESC / Ctrl-C / 非終端環境 回傳 None，呼叫端視為取消"""
    _drain_console_input()
    try:
        return bind_esc_abort(fn(*args, **kwargs)).ask()
    except Exception as e:
        debug(f"prompt 例外（視為取消）: {e!r}")
        return None

def select(message, choices, default=None, **kwargs):
    return _safe(questionary.select, message, choices=choices, default=default, style=STYLE, **kwargs)

def confirm(message, default=True, **kwargs):
    return _safe(questionary.confirm, message, default=default, style=STYLE, **kwargs)

def text(message, default="", **kwargs):
    kwargs.setdefault("key_bindings", _ESC_KB)
    return _safe(questionary.text, message, default=default, style=STYLE, **kwargs)

# ==================== 多行網址輸入 ====================

class _COORD(ctypes.Structure):
    _fields_ = [("X", ctypes.c_short), ("Y", ctypes.c_short)]

class _KEY_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("bKeyDown", ctypes.c_int),
        ("wRepeatCount", ctypes.c_ushort),
        ("wVirtualKeyCode", ctypes.c_ushort),
        ("wVirtualScanCode", ctypes.c_ushort),
        ("uChar", ctypes.c_wchar),
        ("dwControlKeyState", ctypes.c_uint),
    ]

class _MOUSE_EVENT_RECORD(ctypes.Structure):
    _fields_ = [
        ("dwMousePosition", _COORD),
        ("dwButtonState", ctypes.c_uint),
        ("dwControlKeyState", ctypes.c_uint),
        ("dwEventFlags", ctypes.c_uint),
    ]

class _EVENT_UNION(ctypes.Union):
    _fields_ = [
        ("KeyEvent", _KEY_EVENT_RECORD),
        ("MouseEvent", _MOUSE_EVENT_RECORD),
        ("WindowBufferSizeEvent", _COORD),
        ("MenuEvent", ctypes.c_uint),
        ("FocusEvent", ctypes.c_int),
    ]

class _INPUT_RECORD(ctypes.Structure):
    _fields_ = [("EventType", ctypes.c_ushort), ("Event", _EVENT_UNION)]

if _K32 is not None:
    _K32.PeekConsoleInputW.argtypes = (
        ctypes.c_void_p, ctypes.POINTER(_INPUT_RECORD), ctypes.c_uint,
        ctypes.POINTER(ctypes.c_uint))

def _console_pending_keydown():
    """[reason] 主控台把長貼上切成多批時，批次尾端可能只剩換行（非 BracketedPaste），
    若不擋會把貼到一半的內容當成整份網址送出。送出前檢查佇列是否仍有 KeyDown
    按鍵事件（忽略 Shift/Ctrl/Alt 修飾鍵與滑鼠/焦點事件）；非 Windows 或非主控台回 False"""
    if os.name != "nt":
        return False
    try:
        handle = _K32.GetStdHandle(-10)  # STD_INPUT_HANDLE
        count = ctypes.c_uint()
        if not _K32.GetNumberOfConsoleInputEvents(handle, ctypes.byref(count)):
            return False
        if not count.value:
            return False
        records = (_INPUT_RECORD * count.value)()
        read = ctypes.c_uint()
        if not _K32.PeekConsoleInputW(handle, records, count.value, ctypes.byref(read)):
            return False
        return any(
            rec.EventType == 1  # KEY_EVENT
            and rec.Event.KeyEvent.bKeyDown
            and rec.Event.KeyEvent.wVirtualKeyCode not in (16, 17, 18)
            for rec in records[:read.value]
        )
    except Exception:
        return False

def url_input(message):
    """多行網址輸入框：Enter 一次送出（貼上不再需要空行收尾）、
    Ctrl+Enter 手動換行、Esc/非終端環境回 None（呼叫端視為中止任務）。
    [reason] win32 貼上批次會被 _is_paste 整段轉為 BracketedPaste 事件插入，
    但僅當批次同時含文字與換行；批次切在換行處時退回 KeyDown 佇列檢查判斷是否續行"""
    kb = KeyBindings()

    @kb.add("enter", eager=True)
    def _submit(event):
        if _console_pending_keydown():
            # 後續貼上內容還沒進來：先當普通換行續行，不送出
            event.current_buffer.insert_text("\n")
        else:
            event.current_buffer.validate_and_handle()

    # Ctrl+Enter 在 Windows 主控台以 \n (ControlJ) 傳遞；Shift+Enter 無法識別（同 \r）
    @kb.add("c-j", eager=True)
    def _manual_newline(event):
        event.current_buffer.insert_text("\n")

    @kb.add("escape", eager=True)
    def _abort(event):
        # [reason] 實體 Ctrl+Enter 經 classic reader 編碼為 [Escape, ControlJ]
        # （META-Enter 模擬）；佇列下一鍵是 ControlJ 時這是換行，不是中止
        kp = event.app.key_processor
        if kp.input_queue and kp.input_queue[0].key == Keys.ControlJ:
            kp.input_queue.popleft()
            event.current_buffer.insert_text("\n")
            return
        event.app.exit(exception=KeyboardInterrupt, style="class:aborting")

    _drain_console_input()
    try:
        session = PromptSession(message, multiline=True, key_bindings=kb)
        return session.prompt()
    except KeyboardInterrupt:
        return None
    except Exception:
        return None

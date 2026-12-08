"""Windows tray launcher for the MAX notification forwarder."""

import ctypes as ct
import os
import sys
import winreg
from ctypes import wintypes as wt
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread

import max_forwarder


APP_NAME = "MAX Bridge"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
WM_DESTROY = 0x0002
WM_CONTEXTMENU = 0x007B
WM_TIMER = 0x0113
WM_TRAY = 0x8001
WM_RESULT = 0x8002
ICON_RETRY_TIMER = 1
ICON_ATTEMPTS = 30
NIN_SELECT = 0x0400
NIN_KEYSELECT = 0x0401
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIM_SETFOCUS, NIM_SETVERSION = range(5)
NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_SHOWTIP = 0x01, 0x02, 0x04, 0x80
MENU_TEST, MENU_STARTUP, MENU_EXIT, MENU_RECEIVER = 1, 2, 3, 4
MB_ICONERROR, MB_ICONINFORMATION, MB_SETFOREGROUND = 0x10, 0x40, 0x10000
IMAGE_ICON, LR_LOADFROMFILE = 1, 0x0010
SM_CXSMICON, SM_CYSMICON = 49, 50
IDI_APPLICATION = 32512
WNDPROC = ct.WINFUNCTYPE(ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)


class WindowClass(ct.Structure):
    _fields_ = [
        ("style", wt.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ct.c_int), ("cbWndExtra", ct.c_int),
        ("hInstance", wt.HINSTANCE), ("hIcon", wt.HICON),
        ("hCursor", wt.HANDLE), ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR),
    ]


class NotifyIconData(ct.Structure):
    _fields_ = [
        ("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT),
        ("uFlags", wt.UINT), ("uCallbackMessage", wt.UINT), ("hIcon", wt.HICON),
        ("szTip", wt.WCHAR * 128), ("dwState", wt.DWORD),
        ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256),
        ("uVersion", wt.UINT), ("szInfoTitle", wt.WCHAR * 64),
        ("dwInfoFlags", wt.DWORD), ("guidItem", wt.BYTE * 16),
        ("hBalloonIcon", wt.HICON),
    ]


class Message(ct.Structure):
    _fields_ = wt.MSG._fields_ + [("lPrivate", wt.DWORD)]


def bind(dll, name, result, *args):
    fn = getattr(dll, name)
    fn.restype = result
    fn.argtypes = args
    return fn


user32 = ct.WinDLL("user32", use_last_error=True)
kernel32 = ct.WinDLL("kernel32", use_last_error=True)
shell32 = ct.WinDLL("shell32", use_last_error=True)
get_module = bind(kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
create_mutex = bind(kernel32, "CreateMutexW", wt.HANDLE, ct.c_void_p, wt.BOOL, wt.LPCWSTR)
close_handle = bind(kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
register_message = bind(user32, "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)
register_class = bind(user32, "RegisterClassW", wt.ATOM, ct.POINTER(WindowClass))
create_window = bind(
    user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR,
    wt.DWORD, ct.c_int, ct.c_int, ct.c_int, ct.c_int, wt.HWND, wt.HMENU,
    wt.HINSTANCE, ct.c_void_p,
)
destroy_window = bind(user32, "DestroyWindow", wt.BOOL, wt.HWND)
default_proc = bind(user32, "DefWindowProcW", ct.c_ssize_t, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
get_message = bind(user32, "GetMessageW", wt.BOOL, ct.POINTER(Message), wt.HWND, wt.UINT, wt.UINT)
dispatch_message = bind(user32, "DispatchMessageW", ct.c_ssize_t, ct.POINTER(Message))
post_message = bind(user32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
post_quit = bind(user32, "PostQuitMessage", None, ct.c_int)
set_timer = bind(user32, "SetTimer", ct.c_size_t, wt.HWND, ct.c_size_t, wt.UINT, ct.c_void_p)
kill_timer = bind(user32, "KillTimer", wt.BOOL, wt.HWND, ct.c_size_t)
system_metric = bind(user32, "GetSystemMetrics", ct.c_int, ct.c_int)
load_image = bind(user32, "LoadImageW", wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR,
                  wt.UINT, ct.c_int, ct.c_int, wt.UINT)
load_icon = bind(user32, "LoadIconW", wt.HICON, wt.HINSTANCE, ct.c_void_p)
destroy_icon = bind(user32, "DestroyIcon", wt.BOOL, wt.HICON)
notify_icon = bind(shell32, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, ct.POINTER(NotifyIconData))
create_menu = bind(user32, "CreatePopupMenu", wt.HMENU)
append_menu = bind(user32, "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, ct.c_size_t, wt.LPCWSTR)
destroy_menu = bind(user32, "DestroyMenu", wt.BOOL, wt.HMENU)
track_menu = bind(user32, "TrackPopupMenu", wt.BOOL, wt.HMENU, wt.UINT,
                  ct.c_int, ct.c_int, ct.c_int, wt.HWND, ct.c_void_p)
set_foreground = bind(user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
message_box = bind(user32, "MessageBoxW", ct.c_int, wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT)


def startup_command():
    executable = Path(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{executable}"'
    return f'"{executable.with_name("pythonw.exe")}" "{Path(__file__).absolute()}"'


def starts_at_login():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            command, kind = winreg.QueryValueEx(key, APP_NAME)
    except FileNotFoundError:
        return False
    return kind == winreg.REG_SZ and command == startup_command()


def set_startup(enabled):
    if enabled:
        command = startup_command()
        if len(command.encode("utf-16-le")) // 2 > 260:
            raise OSError("Путь к MAX Bridge слишком длинный для автозапуска. Переместите программу в папку с более коротким путём.")
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
    else:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, APP_NAME)
        except FileNotFoundError:
            pass


class Tray:
    def __init__(self):
        self.stop = Event()
        self.results = SimpleQueue()
        self.status = "Запуск…"
        self.testing = False
        self.window = None
        self.icon = None
        self.own_icon = None
        self.icon_attempts_left = 0
        self.window_proc = WNDPROC(self.handle_message)
        self.taskbar_created = register_message("TaskbarCreated")

    def run(self):
        instance = get_module(None)
        window_class = WindowClass(lpfnWndProc=self.window_proc, hInstance=instance,
                                   lpszClassName="MAXBridgeTray")
        if not register_class(ct.byref(window_class)):
            raise ct.WinError(ct.get_last_error())
        self.window = create_window(0, window_class.lpszClassName, APP_NAME, 0,
                                    0, 0, 0, 0, None, None, instance, None)
        if not self.window:
            raise ct.WinError(ct.get_last_error())
        try:
            icon_path = Path(__file__).with_name("AppIcon.ico")
            if not icon_path.is_file():
                icon_path = icon_path.parent.parent / "icons" / icon_path.name
            self.own_icon = load_image(None, str(icon_path), IMAGE_ICON,
                                       system_metric(SM_CXSMICON), system_metric(SM_CYSMICON),
                                       LR_LOADFROMFILE)
            self.icon = NotifyIconData(
                cbSize=ct.sizeof(NotifyIconData), hWnd=self.window, uID=1,
                uFlags=NIF_MESSAGE | NIF_ICON | NIF_TIP | NIF_SHOWTIP,
                uCallbackMessage=WM_TRAY, hIcon=self.own_icon or load_icon(None, IDI_APPLICATION),
                uVersion=4,
            )
            self.restore_icon()
            Thread(target=max_forwarder.watch, args=(self.stop, self.report_status),
                   daemon=True).start()
            message = Message()
            while True:
                result = get_message(ct.byref(message), None, 0, 0)
                if result == 0:
                    if message.wParam:
                        raise OSError("Не удалось добавить значок в область уведомлений Windows.")
                    break
                if result == -1:
                    raise ct.WinError(ct.get_last_error())
                dispatch_message(ct.byref(message))
        finally:
            if self.window:
                destroy_window(self.window)
            if self.own_icon:
                destroy_icon(self.own_icon)

    def restore_icon(self):
        self.icon_attempts_left = ICON_ATTEMPTS
        self.try_add_icon()

    def try_add_icon(self):
        self.icon.szTip = f"{APP_NAME} · {self.status}"
        icon = ct.byref(self.icon)
        if notify_icon(NIM_ADD, icon) or notify_icon(NIM_MODIFY, icon):
            notify_icon(NIM_SETVERSION, icon)
            kill_timer(self.window, ICON_RETRY_TIMER)
            self.icon_attempts_left = 0
        else:
            # Explorer может ещё запускаться после входа в Windows.
            self.icon_attempts_left -= 1
            if not self.icon_attempts_left or not set_timer(self.window, ICON_RETRY_TIMER, 1000, None):
                post_quit(1)

    def report_status(self, status):
        self.post_result("status", status)

    def post_result(self, kind, message):
        window = self.window
        if window and not self.stop.is_set():
            self.results.put((kind, message))
            post_message(window, WM_RESULT, 0, 0)

    def handle_message(self, window, message, wparam, lparam):
        if message == WM_TRAY:
            event = lparam & 0xFFFF
            if event in (WM_CONTEXTMENU, NIN_SELECT, NIN_KEYSELECT):
                x = ct.c_short(wparam & 0xFFFF).value
                y = ct.c_short((wparam >> 16) & 0xFFFF).value
                self.show_menu(window, x, y)
            return 0
        if message == WM_RESULT:
            self.show_results()
            return 0
        if message == WM_TIMER and wparam == ICON_RETRY_TIMER:
            if self.icon_attempts_left:
                self.try_add_icon()
            return 0
        if self.taskbar_created and message == self.taskbar_created and self.icon is not None:
            self.restore_icon()
            return 0
        if message == WM_DESTROY:
            self.stop.set()
            if self.icon is not None:
                notify_icon(NIM_DELETE, ct.byref(self.icon))
            self.window = None
            post_quit(0)
            return 0
        return default_proc(window, message, wparam, lparam)

    def show_menu(self, window, x, y):
        menu = create_menu()
        if not menu:
            return
        try:
            mf_grayed, mf_checked, mf_separator = 0x0001, 0x0008, 0x0800
            append_menu(menu, mf_grayed, 0, self.status)
            append_menu(menu, mf_separator, 0, None)
            test_label = "Проверка связи с Mac…" if self.testing else "Отправить тест на Mac"
            append_menu(menu, mf_grayed if self.testing else 0, MENU_TEST, test_label)
            append_menu(menu, 0, MENU_RECEIVER, "Адрес приёмника…")
            try:
                startup_flags = mf_checked if starts_at_login() else 0
            except OSError:
                startup_flags = 0
            append_menu(menu, startup_flags, MENU_STARTUP, "Запускать при входе в Windows")
            append_menu(menu, 0, MENU_EXIT, "Выход")
            set_foreground(window)
            tpm_rightbutton, tpm_returncmd = 0x0002, 0x0100
            selected = track_menu(menu, tpm_rightbutton | tpm_returncmd, x, y, 0, window, None)
            post_message(window, 0, 0, 0)
            notify_icon(NIM_SETFOCUS, ct.byref(self.icon))
        finally:
            destroy_menu(menu)
        if selected == MENU_TEST and not self.testing:
            self.testing = True
            Thread(target=self.send_test, daemon=True).start()
        elif selected == MENU_RECEIVER:
            try:
                os.startfile(max_forwarder.connection_settings_file())
            except OSError as error:
                message_box(window, f"Не удалось открыть настройки адреса.\n\n{error}", APP_NAME,
                            MB_ICONERROR | MB_SETFOREGROUND)
        elif selected == MENU_STARTUP:
            try:
                set_startup(not starts_at_login())
            except OSError as error:
                message_box(window, f"Не удалось изменить автозапуск.\n\n{error}", APP_NAME,
                            MB_ICONERROR | MB_SETFOREGROUND)
        elif selected == MENU_EXIT:
            destroy_window(window)

    def send_test(self):
        try:
            max_forwarder.send_test()
        except OSError as error:
            self.post_result("test_error", str(error))
        else:
            self.post_result("test_ok", "Отправлено. Проверьте баннер на Mac.")

    def show_results(self):
        while True:
            try:
                kind, message = self.results.get_nowait()
            except Empty:
                return
            if kind == "status":
                self.status = message
                self.icon.szTip = f"{APP_NAME} · {message}"
                notify_icon(NIM_MODIFY, ct.byref(self.icon))
            else:
                flags = MB_ICONERROR if kind == "test_error" else MB_ICONINFORMATION
                message_box(self.window, message, APP_NAME, flags | MB_SETFOREGROUND)
                self.testing = False


def main():
    mutex = None
    try:
        mutex = create_mutex(None, False, r"Local\MAXBridgeTray")
        error = ct.get_last_error()
        if not mutex:
            raise ct.WinError(error)
        if error == 183:  # ERROR_ALREADY_EXISTS
            message_box(None, "MAX Bridge уже работает в трее.", APP_NAME,
                        MB_ICONINFORMATION | MB_SETFOREGROUND)
            return
        Tray().run()
    except OSError as error:
        message_box(None, str(error), APP_NAME, MB_ICONERROR | MB_SETFOREGROUND)
    finally:
        if mutex:
            close_handle(mutex)


if __name__ == "__main__":
    main()

"""A tray icon with a small menu, straight on the Windows API (standard library only)."""
import ctypes
import ctypes.wintypes as wt

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WM_TRAY = 0x8001


class WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE), ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE),
                ("lpszMenuName", wt.LPCWSTR), ("lpszClassName", wt.LPCWSTR)]


class NOTIFYICONDATA(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HANDLE), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD), ("guidItem", ctypes.c_byte * 16),
                ("hBalloonIcon", wt.HANDLE)]


u = ctypes.WinDLL("user32")
sh = ctypes.WinDLL("shell32")
k = ctypes.WinDLL("kernel32")
k.GetModuleHandleW.argtypes, k.GetModuleHandleW.restype = [wt.LPCWSTR], wt.HMODULE
u.DefWindowProcW.argtypes, u.DefWindowProcW.restype = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM], LRESULT
u.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASS)]
u.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD] + [ctypes.c_int] * 4 + \
                             [wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
u.CreateWindowExW.restype = wt.HWND
u.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
u.LoadImageW.restype = wt.HANDLE
u.CreatePopupMenu.restype = wt.HMENU
u.AppendMenuW.argtypes = [wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR]
u.TrackPopupMenu.argtypes = [wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID]
u.DestroyMenu.argtypes = [wt.HMENU]
u.SetForegroundWindow.argtypes = [wt.HWND]
u.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
u.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
u.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
sh.Shell_NotifyIconW.argtypes = [wt.DWORD, ctypes.POINTER(NOTIFYICONDATA)]


class Tray:
    """menu() returns [(text, function or None)]; open() runs on a click. run() blocks, so give it a thread."""

    def __init__(self, icon, menu, open, ending):
        self.icon, self.menu, self.open, self.ending = icon, menu, open, ending   # ending(): Windows shuts down or signs out
        self.data = None

    def tip(self, text):
        if self.data and self.data.szTip != text[:127]:
            self.data.szTip = text[:127]
            sh.Shell_NotifyIconW(1, ctypes.byref(self.data))

    def remove(self):
        if self.data:
            sh.Shell_NotifyIconW(2, ctypes.byref(self.data))

    def show_menu(self, hwnd):
        items, m = self.menu(), u.CreatePopupMenu()
        for i, (text, fn) in enumerate(items):
            u.AppendMenuW(m, 0 if fn else 1, i + 1, text)   # 1: grey
        p = wt.POINT()
        u.GetCursorPos(ctypes.byref(p))
        u.SetForegroundWindow(hwnd)   # otherwise the menu stays open when you click elsewhere
        n = u.TrackPopupMenu(m, 0x0102, p.x, p.y, 0, hwnd, None)   # returns the choice
        u.DestroyMenu(m)
        if n and items[n - 1][1]:
            items[n - 1][1]()

    def run(self):
        restarted = u.RegisterWindowMessageW("TaskbarCreated")

        def proc(hwnd, msg, w, l):
            try:
                if msg == WM_TRAY and l == 0x0202:
                    self.open()
                elif msg == WM_TRAY and l == 0x0205:
                    self.show_menu(hwnd)
                elif msg == 0x16 and w:   # WM_ENDSESSION
                    self.ending()
                elif msg == restarted:   # Explorer restarted and forgot its icons
                    sh.Shell_NotifyIconW(0, ctypes.byref(self.data))
            except Exception as e:  # noqa: BLE001  never let an error reach Windows
                print("tray:", e, flush=True)
            return u.DefWindowProcW(hwnd, msg, w, l)

        self.proc = WNDPROC(proc)   # keep it alive
        inst = k.GetModuleHandleW(None)
        wc = WNDCLASS(lpfnWndProc=self.proc, hInstance=inst, lpszClassName="WisprPC")
        u.RegisterClassW(ctypes.byref(wc))
        hwnd = u.CreateWindowExW(0, "WisprPC", "Wispr", 0, 0, 0, 0, 0, None, None, inst, None)
        icon = u.LoadImageW(None, self.icon, 1, u.GetSystemMetrics(49), u.GetSystemMetrics(50), 0x10)
        self.data = NOTIFYICONDATA(cbSize=ctypes.sizeof(NOTIFYICONDATA), hWnd=hwnd, uID=1, uFlags=7,
                                   uCallbackMessage=WM_TRAY, hIcon=icon, szTip="Wispr")
        ok = sh.Shell_NotifyIconW(0, ctypes.byref(self.data))
        print("tray icon", "added" if ok else "FAILED", flush=True)
        msg = wt.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.DispatchMessageW(ctypes.byref(msg))

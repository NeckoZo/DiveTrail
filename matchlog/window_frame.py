"""Keep the custom title bar while allowing Windows to size the window."""

import ctypes as C
from ctypes import wintypes as W
from math import ceil


MIN_WINDOW_WIDTH = 1080
MIN_WINDOW_HEIGHT = 680
GWL_STYLE = -16
WS_THICKFRAME = 0x00040000
SWP_FRAMECHANGED = 0x0020
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCDESTROY = 0x0082
WM_NCPAINT = 0x0085
WM_NCACTIVATE = 0x0086
WM_NCLBUTTONDOWN = 0x00A1
DWMWA_NCRENDERING_POLICY = 2
DWMWA_BORDER_COLOR = 34
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWA_COLOR_NONE = 0xfffffffe
RESIZE_HITS = {'w': 10, 'e': 11, 'n': 12, 'nw': 13, 'ne': 14, 's': 15, 'sw': 16, 'se': 17}

# Match the title bar's --sidebar colors in desktop.css.
FRAME_SURFACES = {'dark': '#1b1c21', 'slate': '#343c42', 'light': '#ebe8e3'}


def set_window_frame_theme(window, theme):
    window.background_color = FRAME_SURFACES.get(theme, FRAME_SURFACES['dark'])
    refresh = getattr(window, '_divetrail_refresh_frame', None)
    if refresh is not None:
        refresh()


class _MonitorInfo(C.Structure):
    _fields_ = [('size', W.DWORD), ('monitor', W.RECT), ('work', W.RECT), ('flags', W.DWORD)]


def begin_window_resize(window, edge):
    """Start Win32's resize loop for an invisible hit area inside the WebView."""
    form = window.native
    if form is None or not isinstance(edge, str) or edge not in RESIZE_HITS:
        return False
    from System import Action

    user32 = C.WinDLL('user32')
    user32.GetAsyncKeyState.argtypes = [C.c_int]
    user32.GetAsyncKeyState.restype = C.c_short
    user32.GetCursorPos.argtypes = [C.POINTER(W.POINT)]
    user32.IsZoomed.argtypes = [W.HWND]
    user32.PostMessageW.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    started = False

    def resize():
        nonlocal started
        if form.IsDisposed or not (user32.GetAsyncKeyState(1) & 0x8000):
            return
        hwnd = form.Handle.ToInt64()
        point = W.POINT()
        if user32.IsZoomed(hwnd) or not user32.GetCursorPos(C.byref(point)):
            return
        user32.ReleaseCapture()
        position = (point.x & 0xffff) | ((point.y & 0xffff) << 16)
        started = bool(user32.PostMessageW(hwnd, WM_NCLBUTTONDOWN, RESIZE_HITS[edge], position))

    if form.InvokeRequired:
        form.Invoke(Action(resize))
    else:
        resize()
    return started


def install_frame(window):
    """Keep a neutral custom frame and let Windows handle resizing."""
    form = window.native
    if form is None:
        return False
    from System import Action
    from System.Drawing import ColorTranslator

    subclass_proc = C.WINFUNCTYPE(C.c_ssize_t, W.HWND, W.UINT, W.WPARAM, W.LPARAM, C.c_size_t, C.c_size_t)
    user32 = C.WinDLL('user32', use_last_error=True)
    user32.GetWindowLongW.argtypes = [W.HWND, C.c_int]
    user32.GetWindowLongW.restype = W.LONG
    user32.SetWindowLongW.argtypes = [W.HWND, C.c_int, W.LONG]
    user32.SetWindowLongW.restype = W.LONG
    user32.SetWindowPos.argtypes = [W.HWND, W.HWND, C.c_int, C.c_int, C.c_int, C.c_int, W.UINT]
    user32.SetWindowPos.restype = W.BOOL
    user32.GetWindowRect.argtypes = [W.HWND, C.POINTER(W.RECT)]
    user32.IsZoomed.argtypes = [W.HWND]
    user32.IsIconic.argtypes = [W.HWND]
    user32.GetDpiForWindow.argtypes = [W.HWND]
    user32.GetDpiForWindow.restype = W.UINT
    user32.MonitorFromRect.argtypes = [C.POINTER(W.RECT), W.DWORD]
    user32.MonitorFromRect.restype = W.HANDLE
    user32.GetMonitorInfoW.argtypes = [W.HANDLE, C.POINTER(_MonitorInfo)]

    controls = C.WinDLL('comctl32')
    controls.SetWindowSubclass.argtypes = [W.HWND, subclass_proc, C.c_size_t, C.c_size_t]
    controls.RemoveWindowSubclass.argtypes = [W.HWND, subclass_proc, C.c_size_t]
    controls.DefSubclassProc.argtypes = [W.HWND, W.UINT, W.WPARAM, W.LPARAM]
    controls.DefSubclassProc.restype = C.c_ssize_t

    dwm = C.WinDLL('dwmapi')
    dwm.DwmSetWindowAttribute.argtypes = [W.HWND, W.DWORD, C.c_void_p, W.DWORD]
    dwm.DwmSetWindowAttribute.restype = W.LONG

    def edge(hwnd):
        return ceil(4 * (user32.GetDpiForWindow(hwnd) or 96) / 96)

    def resize_hit(hwnd, position):
        bounds = W.RECT()
        if not user32.GetWindowRect(hwnd, C.byref(bounds)):
            return None
        x = C.c_short(position & 0xffff).value
        y = C.c_short((position >> 16) & 0xffff).value
        border = edge(hwnd)
        column = 0 if x < bounds.left + border else 2 if x >= bounds.right - border else 1
        row = 0 if y < bounds.top + border else 2 if y >= bounds.bottom - border else 1
        # The values are the Win32 HTTOPLEFT through HTBOTTOMRIGHT mouse regions.
        return ((13, 12, 14), (10, None, 11), (16, 15, 17))[row][column]

    @subclass_proc
    def frame_proc(hwnd, message, wparam, lparam, ident, _data):
        if message == WM_NCCALCSIZE and wparam:
            if user32.IsZoomed(hwnd):
                proposed = W.RECT.from_address(lparam)
                monitor = user32.MonitorFromRect(C.byref(proposed), 2)
                info = _MonitorInfo(size=C.sizeof(_MonitorInfo))
                if monitor and user32.GetMonitorInfoW(monitor, C.byref(info)):
                    proposed.left = max(proposed.left, info.work.left)
                    proposed.top = max(proposed.top, info.work.top)
                    proposed.right = min(proposed.right, info.work.right)
                    proposed.bottom = min(proposed.bottom, info.work.bottom)
            return 0
        if message == WM_NCHITTEST and not user32.IsZoomed(hwnd):
            hit = resize_hit(hwnd, lparam)
            if hit is not None:
                return hit
        if message == WM_NCPAINT and not user32.IsIconic(hwnd):
            return 0
        if message == WM_NCACTIVATE and not user32.IsIconic(hwnd):
            # Let Windows complete the focus change without drawing its own frame.
            return controls.DefSubclassProc(hwnd, message, wparam, -1)
        if message == WM_NCDESTROY:
            controls.RemoveWindowSubclass(hwnd, frame_proc, ident)
        return controls.DefSubclassProc(hwnd, message, wparam, lparam)

    def paint_frame():
        if form.IsDisposed:
            return
        hwnd = form.Handle.ToInt64()
        surface = ColorTranslator.FromHtml(window.background_color)
        if form.BackColor != surface:
            form.BackColor = surface
        color = W.DWORD(DWMWA_COLOR_NONE)
        border = dwm.DwmSetWindowAttribute(hwnd, DWMWA_BORDER_COLOR, C.byref(color), C.sizeof(color))
        corners = C.c_int(1)  # DWMWCP_DONOTROUND
        dwm.DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, C.byref(corners), C.sizeof(corners))
        if border != 0:
            # Older Windows can disable nonclient painting instead of using a custom border color.
            policy = C.c_int(1)  # DWMNCRP_DISABLED
            dwm.DwmSetWindowAttribute(hwnd, DWMWA_NCRENDERING_POLICY, C.byref(policy), C.sizeof(policy))

    def refresh_frame():
        if form.IsDisposed:
            return
        if form.InvokeRequired:
            form.Invoke(Action(paint_frame))
        else:
            paint_frame()

    def apply():
        if form.IsDisposed:
            return
        hwnd = form.Handle.ToInt64()
        if not controls.SetWindowSubclass(hwnd, frame_proc, 1, 0):
            return
        C.set_last_error(0)
        style = user32.GetWindowLongW(hwnd, GWL_STYLE)
        if style or not C.get_last_error():
            if not style & WS_THICKFRAME:
                C.set_last_error(0)
                previous = user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_THICKFRAME)
                if not previous and C.get_last_error():
                    controls.RemoveWindowSubclass(hwnd, frame_proc, 1)
                    return
        flags = SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE
        user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, flags)
        paint_frame()

    def on_window_change(sender, event):
        apply()

    def on_activate(sender, event):
        paint_frame()

    def attach():
        apply()
        form.Activated += on_activate
        form.HandleCreated += on_window_change

    if form.InvokeRequired:
        form.Invoke(Action(attach))
    else:
        attach()
    window._divetrail_frame_proc = frame_proc
    window._divetrail_refresh_frame = refresh_frame
    return True


def set_window_minimum(window):
    """Set one DPI-aware minimum size per display."""
    form = window.native
    if form is None:
        return False

    from System import Action
    from System.Drawing import Size
    from System.Windows.Forms import FormWindowState, Screen

    user32 = C.WinDLL('user32', use_last_error=True)
    user32.GetDpiForWindow.argtypes = [W.HWND]
    user32.GetDpiForWindow.restype = W.UINT
    applied = False

    def update():
        nonlocal applied
        if form.IsDisposed or form.WindowState == FormWindowState.Minimized:
            return
        chrome_width = max(0, form.Width - form.ClientSize.Width)
        chrome_height = max(0, form.Height - form.ClientSize.Height)
        dpi_scale = (user32.GetDpiForWindow(form.Handle.ToInt64()) or 96) / 96
        width = ceil(MIN_WINDOW_WIDTH * dpi_scale) + chrome_width
        height = ceil(MIN_WINDOW_HEIGHT * dpi_scale) + chrome_height
        work_area = Screen.FromControl(form).WorkingArea
        minimum = Size(min(width, work_area.Width), min(height, work_area.Height))
        if form.MinimumSize != minimum:
            form.MinimumSize = minimum
        applied = True

    if form.InvokeRequired:
        form.Invoke(Action(update))
    else:
        update()
    return applied

using System;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace CortexScope
{
    public sealed class WinChrome : NativeWindow
    {
        private const int WM_SIZE = 0x0005;
        private const int WM_ACTIVATE = 0x0006;
        private const int WM_CLOSE = 0x0010;
        private const int WM_NCCALCSIZE = 0x0083;
        private const int WM_NCHITTEST = 0x0084;
        private const int WM_NCACTIVATE = 0x0086;
        private const int WM_NCMOUSEMOVE = 0x00A0;
        private const int WM_NCLBUTTONDOWN = 0x00A1;
        private const int WM_NCLBUTTONUP = 0x00A2;
        private const int WM_NCLBUTTONDBLCLK = 0x00A3;
        private const int WM_NCMOUSELEAVE = 0x02A2;
        private const int WM_DPICHANGED = 0x02E0;

        private const int HTCAPTION = 2;
        private const int HTMINBUTTON = 8;
        private const int HTMAXBUTTON = 9;
        private const int HTTOP = 12;
        private const int HTTOPLEFT = 13;
        private const int HTTOPRIGHT = 14;
        private const int HTCLOSE = 20;

        private const int SM_CXFRAME = 32;
        private const int SM_CYFRAME = 33;
        private const int SM_CXPADDEDBORDER = 92;

        private const uint SWP_NOSIZE = 0x0001;
        private const uint SWP_NOMOVE = 0x0002;
        private const uint SWP_NOZORDER = 0x0004;
        private const uint SWP_NOACTIVATE = 0x0010;
        private const uint SWP_FRAMECHANGED = 0x0020;

        private const int SW_RESTORE = 9;
        private const int SW_MAXIMIZE = 3;
        private const int SW_MINIMIZE = 6;

        private const uint MONITOR_DEFAULTTONEAREST = 0x00000002;
        private const uint ABM_GETSTATE = 0x00000004;
        private const uint ABM_GETTASKBARPOS = 0x00000005;
        private const uint ABS_AUTOHIDE = 0x00000001;
        private const uint ABE_LEFT = 0;
        private const uint ABE_TOP = 1;
        private const uint ABE_RIGHT = 2;
        private const uint ABE_BOTTOM = 3;

        private const uint TME_LEAVE = 0x00000002;
        private const uint TME_NONCLIENT = 0x00000010;

        private const int DWMWA_USE_IMMERSIVE_DARK_MODE = 20;
        private const int DWMWA_WINDOW_CORNER_PREFERENCE = 33;
        private const int DWMWA_BORDER_COLOR = 34;
        private const int DWMWCP_ROUND = 2;
        private const int JB_BORDER_BGR = 0x00403B39; // #393b40 in COLORREF (BGR)

        private static readonly Color JbPanelBg = Color.FromArgb(0x2B, 0x2D, 0x30);
        private static readonly Color JbBorder = Color.FromArgb(0x39, 0x3B, 0x40);
        private static readonly Color JbHover = Color.FromArgb(0x39, 0x3B, 0x40);
        private static readonly Color JbPressed = Color.FromArgb(0x43, 0x45, 0x4A);
        private static readonly Color JbCloseHover = Color.FromArgb(0xC9, 0x4F, 0x4F);
        private static readonly Color JbClosePressed = Color.FromArgb(0xB3, 0x40, 0x40);
        private static readonly Color JbGlyph = Color.FromArgb(0xBC, 0xBE, 0xC4);
        private static readonly Color JbGlyphInactive = Color.FromArgb(0x78, 0x7B, 0x82);

        private struct ChromeMetrics
        {
            public double Scale;
            public int TitleH;
            public int BtnW;
            public int StripW;
            public int TopInset;
            public int TopBorder;
            public int CornerW;
        }

        private bool _isDark = true;
        private int _borderBgr = JB_BORDER_BGR;
        private Color _panelBg = JbPanelBg;
        private Color _border = JbBorder;
        private Color _hover = JbHover;
        private Color _pressed = JbPressed;
        private Color _glyph = JbGlyph;
        private Color _glyphInactive = JbGlyphInactive;

        private readonly Form _form;
        private readonly Control _webview;
        private readonly int _titleHeightDip;
        private readonly int _btnWidthDip;

        private object _coreWebView2;
        private MethodInfo _execScriptMethod;
        private bool _lastMaximized;
        private bool _isActive = true;
        private int _hoveredBtn;
        private int _pressedBtn;
        private int _hitTestCount;
        private bool _inLayout;
        private int _lastLayoutW = -1;
        private int _lastLayoutH = -1;
        private uint _lastLayoutDpi;
        private bool _lastLayoutMax;

        [StructLayout(LayoutKind.Sequential)]
        private struct RECT
        {
            public int Left;
            public int Top;
            public int Right;
            public int Bottom;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct NCCALCSIZE_PARAMS
        {
            public RECT rgrc0;
            public RECT rgrc1;
            public RECT rgrc2;
            public IntPtr lppos;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct POINT
        {
            public int X;
            public int Y;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MARGINS
        {
            public int cxLeftWidth;
            public int cxRightWidth;
            public int cyTopHeight;
            public int cyBottomHeight;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct MONITORINFO
        {
            public uint cbSize;
            public RECT rcMonitor;
            public RECT rcWork;
            public uint dwFlags;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct APPBARDATA
        {
            public uint cbSize;
            public IntPtr hWnd;
            public uint uCallbackMessage;
            public uint uEdge;
            public RECT rc;
            public IntPtr lParam;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct TRACKMOUSEEVENT
        {
            public uint cbSize;
            public uint dwFlags;
            public IntPtr hwndTrack;
            public uint dwHoverTime;
        }

        [DllImport("user32.dll")]
        private static extern bool IsZoomed(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern bool IsIconic(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern uint GetDpiForWindow(IntPtr hWnd);

        [DllImport("user32.dll")]
        private static extern int GetSystemMetricsForDpi(int nIndex, uint dpi);

        [DllImport("user32.dll")]
        private static extern bool ScreenToClient(IntPtr hWnd, ref POINT lpPoint);

        [DllImport("user32.dll")]
        private static extern bool GetClientRect(IntPtr hWnd, out RECT lpRect);

        [DllImport("user32.dll")]
        private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);

        [DllImport("user32.dll")]
        private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);

        [DllImport("user32.dll")]
        private static extern bool ReleaseCapture();

        [DllImport("user32.dll")]
        private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern bool PostMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        private static extern IntPtr MonitorFromWindow(IntPtr hWnd, uint dwFlags);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        private static extern bool GetMonitorInfoW(IntPtr hMonitor, ref MONITORINFO lpmi);

        [DllImport("user32.dll")]
        private static extern bool TrackMouseEvent(ref TRACKMOUSEEVENT lpEventTrack);

        [DllImport("shell32.dll")]
        private static extern UIntPtr SHAppBarMessage(uint dwMessage, ref APPBARDATA pData);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int attrValue, int attrSize);

        [DllImport("dwmapi.dll")]
        private static extern int DwmExtendFrameIntoClientArea(IntPtr hWnd, ref MARGINS pMarInset);

        private WinChrome(Form form, Control webview, int titleHeightDip, int btnWidthDip)
        {
            _form = form;
            _webview = webview;
            _titleHeightDip = titleHeightDip;
            _btnWidthDip = btnWidthDip;

            _form.BackColor = _panelBg;
            _webview.Dock = DockStyle.None;

            MethodInfo setStyle = typeof(Control).GetMethod("SetStyle", BindingFlags.NonPublic | BindingFlags.Instance);
            if (setStyle != null)
            {
                setStyle.Invoke(_form, new object[]
                {
                    ControlStyles.OptimizedDoubleBuffer | ControlStyles.AllPaintingInWmPaint | ControlStyles.ResizeRedraw,
                    true
                });
            }

            AssignHandle(_form.Handle);
            _lastMaximized = IsZoomed(Handle);

            ApplyDwmStyles();
            LayoutWebView();

            _form.Paint += OnFormPaint;
            _form.Layout += (s, e) => LayoutWebView();
            _form.SizeChanged += (s, e) => LayoutWebView();
            _form.HandleDestroyed += (s, e) => ReleaseHandle();

            SetWindowPos(
                Handle,
                IntPtr.Zero,
                0, 0, 0, 0,
                SWP_FRAMECHANGED | SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE);
        }

        public static WinChrome Attach(Form form, Control webview, int titleHeightDip, int btnWidthDip)
        {
            if (form == null) throw new ArgumentNullException("form");
            if (webview == null) throw new ArgumentNullException("webview");
            return new WinChrome(form, webview, titleHeightDip, btnWidthDip);
        }

        public void SetCoreWebView2(object coreWebView2)
        {
            _coreWebView2 = coreWebView2;
            _execScriptMethod = coreWebView2 == null
                ? null
                : coreWebView2.GetType().GetMethod("ExecuteScriptAsync", new[] { typeof(string) });
            if (_execScriptMethod != null)
            {
                bool isMax = IsZoomed(Handle);
                _lastMaximized = isMax;
                RunJs(isMax ? "window.__onWindowState&&window.__onWindowState(true)" : "window.__onWindowState&&window.__onWindowState(false)");
            }
        }

        public bool IsMaximized()
        {
            return Handle != IntPtr.Zero && IsZoomed(Handle);
        }

        public bool ToggleMaximize()
        {
            if (Handle == IntPtr.Zero) return false;
            bool result = false;
            Action act = () =>
            {
                bool nextMax = !IsZoomed(Handle);
                ShowWindow(Handle, nextMax ? SW_MAXIMIZE : SW_RESTORE);
                result = IsZoomed(Handle);
            };
            if (_form.InvokeRequired) _form.Invoke(act);
            else act();
            return result;
        }

        public void Minimize()
        {
            if (Handle == IntPtr.Zero) return;
            Action act = () => ShowWindow(Handle, SW_MINIMIZE);
            if (_form.InvokeRequired) _form.Invoke(act);
            else act();
        }

        public void StartDrag()
        {
            if (Handle == IntPtr.Zero) return;
            Action act = () =>
            {
                ReleaseCapture();
                SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
            };
            if (_form.InvokeRequired) _form.Invoke(act);
            else act();
        }

        public int GetLastHitTestCount()
        {
            return _hitTestCount;
        }

        private static Color ColorFromRgb(int rgb)
        {
            return Color.FromArgb((rgb >> 16) & 0xFF, (rgb >> 8) & 0xFF, rgb & 0xFF);
        }

        private static int RgbToBgr(int rgb)
        {
            int r = (rgb >> 16) & 0xFF;
            int g = (rgb >> 8) & 0xFF;
            int b = rgb & 0xFF;
            return (b << 16) | (g << 8) | r;
        }

        public void SetTheme(bool isDark, int bgRgb, int borderRgb, int hoverRgb, int pressedRgb, int glyphRgb, int glyphInactiveRgb)
        {
            if (Handle == IntPtr.Zero) return;
            Action act = () =>
            {
                _isDark = isDark;
                _panelBg = ColorFromRgb(bgRgb);
                _border = ColorFromRgb(borderRgb);
                _borderBgr = RgbToBgr(borderRgb);
                _hover = ColorFromRgb(hoverRgb);
                _pressed = ColorFromRgb(pressedRgb);
                _glyph = ColorFromRgb(glyphRgb);
                _glyphInactive = ColorFromRgb(glyphInactiveRgb);
                _form.BackColor = _panelBg;
                ApplyDwmStyles();
                _form.Invalidate(true);
            };
            if (_form.InvokeRequired) _form.Invoke(act);
            else act();
        }

        private uint GetDpi()
        {
            if (Handle == IntPtr.Zero) return 96;
            uint dpi = GetDpiForWindow(Handle);
            return dpi > 0 ? dpi : 96;
        }

        private void ApplyDwmStyles()
        {
            if (Handle == IntPtr.Zero) return;
            int dark = _isDark ? 1 : 0;
            DwmSetWindowAttribute(Handle, DWMWA_USE_IMMERSIVE_DARK_MODE, ref dark, 4);
            int corner = DWMWCP_ROUND;
            DwmSetWindowAttribute(Handle, DWMWA_WINDOW_CORNER_PREFERENCE, ref corner, 4);
            int border = _borderBgr;
            DwmSetWindowAttribute(Handle, DWMWA_BORDER_COLOR, ref border, 4);
            MARGINS m = new MARGINS { cxLeftWidth = 0, cxRightWidth = 0, cyTopHeight = 1, cyBottomHeight = 0 };
            DwmExtendFrameIntoClientArea(Handle, ref m);
        }

        private ChromeMetrics GetMetrics(bool isMax, uint dpi)
        {
            double scale = dpi / 96.0;
            int btnW = (int)Math.Round(_btnWidthDip * scale);
            return new ChromeMetrics
            {
                Scale = scale,
                TitleH = (int)Math.Round(_titleHeightDip * scale),
                BtnW = btnW,
                StripW = btnW * 3,
                TopInset = isMax ? 0 : Math.Max(3, (int)Math.Round(4.0 * scale)),
                TopBorder = Math.Max(4, (int)Math.Round(5.0 * scale)),
                CornerW = Math.Max(8, (int)Math.Round(10.0 * scale)),
            };
        }

        private void LayoutWebView()
        {
            if (_inLayout || Handle == IntPtr.Zero || _webview.IsDisposed) return;
            _inLayout = true;
            try
            {
                RECT cr;
                if (!GetClientRect(Handle, out cr)) return;
                int clientW = Math.Max(0, cr.Right - cr.Left);
                int clientH = Math.Max(0, cr.Bottom - cr.Top);
                uint dpi = GetDpi();
                bool isMax = IsZoomed(Handle);
                if (clientW == _lastLayoutW && clientH == _lastLayoutH && dpi == _lastLayoutDpi && isMax == _lastLayoutMax)
                {
                    return;
                }
                _lastLayoutW = clientW;
                _lastLayoutH = clientH;
                _lastLayoutDpi = dpi;
                _lastLayoutMax = isMax;

                ChromeMetrics m = GetMetrics(isMax, dpi);
                Rectangle desired = new Rectangle(0, m.TopInset, clientW, Math.Max(0, clientH - m.TopInset));
                if (_webview.Bounds != desired)
                {
                    _webview.Bounds = desired;
                }

                // Cut out the exact top-right caption-button strip using unified ChromeMetrics
                // so painting, hit-test, and Region stay pixel-aligned at 125%/150%/175% DPI.
                int cutH = Math.Max(0, m.TitleH - m.TopInset);
                Region rgn = new Region(new Rectangle(0, 0, desired.Width, desired.Height));
                if (m.StripW > 0 && cutH > 0 && desired.Width > 0)
                {
                    rgn.Exclude(new Rectangle(Math.Max(0, desired.Width - m.StripW), 0, m.StripW, cutH));
                }
                Region old = _webview.Region;
                _webview.Region = rgn;
                if (old != null) old.Dispose();

                InvalidateCaption();
            }
            finally
            {
                _inLayout = false;
            }
        }

        private void InvalidateCaption()
        {
            if (Handle == IntPtr.Zero || _form.IsDisposed) return;
            RECT cr;
            if (!GetClientRect(Handle, out cr)) return;
            int clientW = cr.Right - cr.Left;
            ChromeMetrics m = GetMetrics(IsZoomed(Handle), GetDpi());
            _form.Invalidate(new Rectangle(Math.Max(0, clientW - m.StripW), 0, m.StripW, m.TitleH));
        }

        private void OnFormPaint(object sender, PaintEventArgs e)
        {
            if (Handle == IntPtr.Zero) return;
            RECT cr;
            if (!GetClientRect(Handle, out cr)) return;
            int clientW = cr.Right - cr.Left;
            bool isMax = IsZoomed(Handle);
            ChromeMetrics m = GetMetrics(isMax, GetDpi());
            double scale = m.Scale;
            int titleH = m.TitleH;
            int btnW = m.BtnW;
            int stripW = m.StripW;
            int stripLeft = Math.Max(0, clientW - stripW);

            Graphics g = e.Graphics;
            using (SolidBrush bgBrush = new SolidBrush(_panelBg))
            {
                g.FillRectangle(bgBrush, 0, 0, clientW, titleH);
            }

            int[] btns = { HTMINBUTTON, HTMAXBUTTON, HTCLOSE };
            for (int i = 0; i < 3; i++)
            {
                int ht = btns[i];
                Rectangle r = new Rectangle(stripLeft + i * btnW, 0, btnW, Math.Max(1, titleH - 1));
                bool hovered = _hoveredBtn == ht;
                bool pressed = _pressedBtn == ht;

                if (pressed || hovered)
                {
                    Color fill = ht == HTCLOSE
                        ? (pressed ? JbClosePressed : JbCloseHover)
                        : (pressed ? _pressed : _hover);
                    using (SolidBrush b = new SolidBrush(fill))
                    {
                        g.FillRectangle(b, r);
                    }
                }

                Color glyphColor = (hovered || pressed)
                    ? (ht == HTCLOSE ? Color.White : (_isDark ? Color.White : _glyph))
                    : (_isActive ? _glyph : _glyphInactive);
                float cx = r.Left + r.Width / 2f;
                float cy = r.Top + r.Height / 2f;
                float penW = Math.Max(1.0f, (float)scale);

                using (Pen pen = new Pen(glyphColor, penW))
                {
                    if (ht == HTMINBUTTON)
                    {
                        float half = 5.0f * (float)scale;
                        g.SmoothingMode = SmoothingMode.None;
                        g.DrawLine(pen, cx - half, cy, cx + half, cy);
                    }
                    else if (ht == HTMAXBUTTON)
                    {
                        g.SmoothingMode = SmoothingMode.None;
                        if (!isMax)
                        {
                            float sz = 9.0f * (float)scale;
                            g.DrawRectangle(pen, cx - sz / 2f, cy - sz / 2f, sz, sz);
                        }
                        else
                        {
                            float sz = 7.5f * (float)scale;
                            float off = 2.0f * (float)scale;
                            float fx = cx - sz / 2f - off / 2f;
                            float fy = cy - sz / 2f + off / 2f;
                            // Back overlapping frame
                            g.DrawLine(pen, fx + off, fy - off, fx + off + sz, fy - off);
                            g.DrawLine(pen, fx + off + sz, fy - off, fx + off + sz, fy - off + sz);
                            g.DrawLine(pen, fx + off, fy - off, fx + off, fy);
                            g.DrawLine(pen, fx + sz, fy - off + sz, fx + off + sz, fy - off + sz);
                            // Front square
                            g.DrawRectangle(pen, fx, fy, sz, sz);
                        }
                    }
                    else if (ht == HTCLOSE)
                    {
                        float half = 4.6f * (float)scale;
                        g.SmoothingMode = SmoothingMode.AntiAlias;
                        g.DrawLine(pen, cx - half, cy - half, cx + half, cy + half);
                        g.DrawLine(pen, cx + half, cy - half, cx - half, cy + half);
                        g.SmoothingMode = SmoothingMode.None;
                    }
                }
            }

            // Bottom hairline aligned with HTML header border-bottom
            using (Pen borderPen = new Pen(_border, 1f))
            {
                g.DrawLine(borderPen, stripLeft, titleH - 1, clientW, titleH - 1);
            }
        }

        private void RunJs(string script)
        {
            if (_coreWebView2 == null || _execScriptMethod == null) return;
            try
            {
                _execScriptMethod.Invoke(_coreWebView2, new object[] { script });
            }
            catch
            {
                // Ignore if WebView2 is tearing down during close.
            }
        }

        private static bool IsCaptionButton(int ht)
        {
            return ht == HTMINBUTTON || ht == HTMAXBUTTON || ht == HTCLOSE;
        }

        protected override void WndProc(ref Message m)
        {
            switch (m.Msg)
            {
                case WM_ACTIVATE:
                {
                    bool active = (m.WParam.ToInt64() & 0xFFFF) != 0;
                    if (active != _isActive)
                    {
                        _isActive = active;
                        InvalidateCaption();
                    }
                    break;
                }

                case WM_NCCALCSIZE:
                    if (m.WParam != IntPtr.Zero)
                    {
                        HandleNcCalcSize(ref m);
                        return;
                    }
                    break;

                case WM_NCACTIVATE:
                    if (!IsIconic(Handle))
                    {
                        m.LParam = new IntPtr(-1);
                    }
                    base.WndProc(ref m);
                    return;

                case WM_NCHITTEST:
                    _hitTestCount++;
                    if (HandleNcHitTest(ref m))
                    {
                        return;
                    }
                    break;

                case WM_NCMOUSEMOVE:
                {
                    int ht = (int)m.WParam.ToInt64();
                    int nextHover = IsCaptionButton(ht) ? ht : 0;
                    if (nextHover != _hoveredBtn)
                    {
                        _hoveredBtn = nextHover;
                        InvalidateCaption();
                    }
                    if (nextHover != 0)
                    {
                        TRACKMOUSEEVENT tme = new TRACKMOUSEEVENT
                        {
                            cbSize = (uint)Marshal.SizeOf(typeof(TRACKMOUSEEVENT)),
                            dwFlags = TME_NONCLIENT | TME_LEAVE,
                            hwndTrack = Handle,
                            dwHoverTime = 0
                        };
                        TrackMouseEvent(ref tme);
                    }
                    break; // Allow base WndProc so Windows 11 Snap Layouts timer fires!
                }

                case WM_NCMOUSELEAVE:
                    if (_hoveredBtn != 0 || _pressedBtn != 0)
                    {
                        _hoveredBtn = 0;
                        _pressedBtn = 0;
                        InvalidateCaption();
                    }
                    break;

                case WM_NCLBUTTONDOWN:
                case WM_NCLBUTTONDBLCLK:
                {
                    int ht = (int)m.WParam.ToInt64();
                    if (IsCaptionButton(ht))
                    {
                        _pressedBtn = ht;
                        InvalidateCaption();
                        m.Result = IntPtr.Zero;
                        return;
                    }
                    break;
                }

                case WM_NCLBUTTONUP:
                {
                    int ht = (int)m.WParam.ToInt64();
                    if (IsCaptionButton(ht))
                    {
                        bool fire = (_pressedBtn == ht);
                        _pressedBtn = 0;
                        InvalidateCaption();
                        if (fire)
                        {
                            if (ht == HTMINBUTTON) ShowWindow(Handle, SW_MINIMIZE);
                            else if (ht == HTMAXBUTTON) ShowWindow(Handle, IsZoomed(Handle) ? SW_RESTORE : SW_MAXIMIZE);
                            else if (ht == HTCLOSE) PostMessage(Handle, WM_CLOSE, IntPtr.Zero, IntPtr.Zero);
                        }
                        m.Result = IntPtr.Zero;
                        return;
                    }
                    break;
                }

                case WM_DPICHANGED:
                    base.WndProc(ref m);
                    ApplyDwmStyles();
                    LayoutWebView();
                    return;

                case WM_SIZE:
                    base.WndProc(ref m);
                    LayoutWebView();
                    bool isMax = IsZoomed(Handle);
                    if (isMax != _lastMaximized)
                    {
                        _lastMaximized = isMax;
                        _hoveredBtn = 0;
                        _pressedBtn = 0;
                        InvalidateCaption();
                        RunJs(isMax
                            ? "window.__onWindowState&&window.__onWindowState(true)"
                            : "window.__onWindowState&&window.__onWindowState(false)");
                    }
                    return;
            }

            base.WndProc(ref m);
        }

        private void HandleNcCalcSize(ref Message m)
        {
            NCCALCSIZE_PARAMS ncParams = (NCCALCSIZE_PARAMS)Marshal.PtrToStructure(m.LParam, typeof(NCCALCSIZE_PARAMS));
            uint dpi = GetDpi();
            int padded = GetSystemMetricsForDpi(SM_CXPADDEDBORDER, dpi);
            int frameX = GetSystemMetricsForDpi(SM_CXFRAME, dpi) + padded;
            int frameY = GetSystemMetricsForDpi(SM_CYFRAME, dpi) + padded;

            if (IsZoomed(Handle))
            {
                ncParams.rgrc0.Left += frameX;
                ncParams.rgrc0.Right -= frameX;
                ncParams.rgrc0.Top += frameY;
                ncParams.rgrc0.Bottom -= frameY;

                IntPtr monitor = MonitorFromWindow(Handle, MONITOR_DEFAULTTONEAREST);
                MONITORINFO mi = new MONITORINFO { cbSize = (uint)Marshal.SizeOf(typeof(MONITORINFO)) };
                if (GetMonitorInfoW(monitor, ref mi))
                {
                    APPBARDATA abd = new APPBARDATA { cbSize = (uint)Marshal.SizeOf(typeof(APPBARDATA)) };
                    bool autoHide = (SHAppBarMessage(ABM_GETSTATE, ref abd).ToUInt64() & ABS_AUTOHIDE) != 0;
                    if (autoHide &&
                        mi.rcWork.Left == mi.rcMonitor.Left &&
                        mi.rcWork.Top == mi.rcMonitor.Top &&
                        mi.rcWork.Right == mi.rcMonitor.Right &&
                        mi.rcWork.Bottom == mi.rcMonitor.Bottom)
                    {
                        APPBARDATA pos = new APPBARDATA { cbSize = (uint)Marshal.SizeOf(typeof(APPBARDATA)) };
                        if (SHAppBarMessage(ABM_GETTASKBARPOS, ref pos) != UIntPtr.Zero)
                        {
                            if (pos.uEdge == ABE_LEFT) ncParams.rgrc0.Left += 2;
                            else if (pos.uEdge == ABE_TOP) ncParams.rgrc0.Top += 2;
                            else if (pos.uEdge == ABE_RIGHT) ncParams.rgrc0.Right -= 2;
                            else ncParams.rgrc0.Bottom -= 2;
                        }
                        else
                        {
                            ncParams.rgrc0.Bottom -= 2;
                        }
                    }
                }
            }
            else
            {
                ncParams.rgrc0.Left += frameX;
                ncParams.rgrc0.Right -= frameX;
                ncParams.rgrc0.Bottom -= frameY;
            }

            Marshal.StructureToPtr(ncParams, m.LParam, false);
            m.Result = IntPtr.Zero;
        }

        private bool HandleNcHitTest(ref Message m)
        {
            long lp = m.LParam.ToInt64();
            int sx = (short)(lp & 0xFFFF);
            int sy = (short)((lp >> 16) & 0xFFFF);
            POINT pt = new POINT { X = sx, Y = sy };
            if (!ScreenToClient(Handle, ref pt)) return false;

            RECT cr;
            if (!GetClientRect(Handle, out cr)) return false;
            int clientW = cr.Right - cr.Left;

            bool isMax = IsZoomed(Handle);
            ChromeMetrics cm = GetMetrics(isMax, GetDpi());
            int topBorder = cm.TopBorder;
            int cornerW = cm.CornerW;
            int titleH = cm.TitleH;
            int btnW = cm.BtnW;

            if (!isMax && pt.Y >= 0 && pt.Y < topBorder)
            {
                if (pt.X < cornerW)
                {
                    m.Result = (IntPtr)HTTOPLEFT;
                    return true;
                }
                if (pt.X >= clientW - cornerW)
                {
                    m.Result = (IntPtr)HTTOPRIGHT;
                    return true;
                }
                m.Result = (IntPtr)HTTOP;
                return true;
            }

            if (pt.Y >= 0 && pt.Y < titleH)
            {
                if (pt.X >= clientW - btnW)
                {
                    m.Result = (IntPtr)HTCLOSE;
                    return true;
                }
                if (pt.X >= clientW - 2 * btnW)
                {
                    m.Result = (IntPtr)HTMAXBUTTON;
                    return true;
                }
                if (pt.X >= clientW - 3 * btnW)
                {
                    m.Result = (IntPtr)HTMINBUTTON;
                    return true;
                }
                m.Result = (IntPtr)HTCAPTION;
                return true;
            }

            return false;
        }
    }
}

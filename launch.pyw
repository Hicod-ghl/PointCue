import ctypes
import traceback

try:
    from main import main
    raise SystemExit(main())
except Exception:
    ctypes.windll.user32.MessageBoxW(None, traceback.format_exc(), "PointCue 启动失败", 0x10)
    raise

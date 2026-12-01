"""Single product entry point used by the portable build.

No arguments starts the GUI and hides the console allocated for the
double-clicked executable.  Any argument is treated as a CLI command, so
CleanTool.exe --version and CleanTool.exe diagnostics keep working with a
visible console.
"""
from __future__ import annotations

import ctypes
import sys


def _hide_console() -> None:
    if sys.platform != "win32":
        return
    try:
        hwnd = ctypes.windll.kernel32.GetConsoleWindow()
        if hwnd:
            ctypes.windll.user32.ShowWindow(hwnd, 0)
    except Exception:  # noqa: BLE001 - hiding the console must never block the GUI
        pass


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    from cleantool.logs import setup_logging

    setup_logging()
    if not args:
        _hide_console()
        from cleantool.gui import main as gui_main

        gui_main()
        return 0
    from cleantool.cli import main as cli_main

    return int(cli_main(args))


if __name__ == "__main__":
    raise SystemExit(main())

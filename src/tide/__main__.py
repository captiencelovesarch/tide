"""tide entry point — `python -m tide` or installed `tide` script."""
from __future__ import annotations

import sys


def main() -> int:
    # the sign-in window's own process (signin_window): pywebview, and
    # nothing of the app, since Qt must not load next to it
    if len(sys.argv) >= 3 and sys.argv[1] == "--signin":
        from .signin_window import child_main
        return child_main(sys.argv[2])
    # the windows build's audio capture child (wasapi_capture): numpy and
    # ctypes only, raw audio on stdout
    if len(sys.argv) >= 3 and sys.argv[1] == "--capture":
        from .wasapi_capture import child_main as capture_main
        return capture_main(sys.argv[2:])
    from .app import run
    return run()


if __name__ == "__main__":
    sys.exit(main())

"""Application entry point for the Casper visual orb milestone."""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from interface.orb import CasperWindow


def main() -> int:
    """Start the Qt application and display the floating orb."""

    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)

    app.setApplicationName("Casper")
    app.setApplicationDisplayName("Casper")
    app.setQuitOnLastWindowClosed(False)

    window = CasperWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

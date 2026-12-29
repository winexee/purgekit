#!/usr/bin/env python3
"""ClearBox GUI entry point (always runs as a normal unprivileged user)."""

import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from clearbox_app.backend import ClearBoxBackend
from clearbox_app.window import ClearBoxWindow


class ClearBoxApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="tr.clearbox.ClearBox")
        self.backend = ClearBoxBackend()

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = ClearBoxWindow(self, self.backend)
        win.present()


def main() -> int:
    if os.geteuid() == 0:
        print(
            "Refusing to run ClearBox GUI as root. Launch ClearBox as a normal user; "
            "system items will request elevation via pkexec when needed.",
            file=sys.stderr,
        )
        return 1

    app = ClearBoxApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

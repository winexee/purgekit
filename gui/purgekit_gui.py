#!/usr/bin/env python3
"""PurgeKit GUI entry point (always runs as a normal unprivileged user)."""

import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw  # noqa: E402

from purgekit_app.backend import PurgeKitBackend
from purgekit_app.window import PurgeKitWindow


class PurgeKitApplication(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id="tr.purgekit.PurgeKit")
        self.backend = PurgeKitBackend()

    def do_activate(self) -> None:
        win = self.props.active_window
        if not win:
            win = PurgeKitWindow(self, self.backend)
        win.present()


def main() -> int:
    if os.geteuid() == 0:
        print(
            "Refusing to run PurgeKit GUI as root. Launch PurgeKit as a normal user; "
            "system items will request elevation via pkexec when needed.",
            file=sys.stderr,
        )
        return 1

    app = PurgeKitApplication()
    return app.run(sys.argv)


if __name__ == "__main__":
    raise SystemExit(main())

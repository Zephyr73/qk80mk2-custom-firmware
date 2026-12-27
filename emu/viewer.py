"""Interactive tkinter live 320x172 preview window for QK80 MK2 PLC emulator."""

from __future__ import annotations

import tkinter as tk
from pathlib import Path
from PIL import Image, ImageTk

from .machine import (
    KEY_DOWN,
    KEY_ENTER,
    KEY_ESC,
    KEY_FN,
    KEY_LEFT,
    KEY_RIGHT,
    KEY_SPACE,
    KEY_UP,
    QK80PLCEmulator,
)
from .peripherals import LCD_HEIGHT, LCD_WIDTH


class EmulatorViewer:
    """Runs QK80PLCEmulator inside a tkinter window scaled for inspection."""

    def __init__(self, fw_path: str | Path | None = None, scale: int = 3) -> None:
        self.scale = scale
        self.emu = QK80PLCEmulator(fw_path=fw_path)
        self.emu.boot()

        self.root = tk.Tk()
        self.root.title("QK80 MK2 PLC Emulator (320×172)")
        self.root.configure(bg="#1a1a1a")

        self.canvas = tk.Label(self.root, bg="black", bd=0)
        self.canvas.pack(padx=12, pady=(12, 6))

        self.status_var = tk.StringVar(value="Booting...")
        tk.Label(
            self.root,
            textvariable=self.status_var,
            fg="#d0d0d0",
            bg="#1a1a1a",
            font=("Consolas", 10),
        ).pack(pady=(0, 6))

        btn_frame = tk.Frame(self.root, bg="#1a1a1a")
        btn_frame.pack(pady=(0, 12))
        buttons = [
            ("Menu", lambda: self._run_action(self.emu.open_menu)),
            ("Back", lambda: self._run_action(self.emu.menu_back)),
            ("◀", lambda: self._run_action(self.emu.menu_left)),
            ("▲", lambda: self._run_action(self.emu.menu_up)),
            ("▼", lambda: self._run_action(self.emu.menu_down)),
            ("▶", lambda: self._run_action(self.emu.menu_right)),
            ("Space", lambda: self._send_combo([KEY_SPACE])),
            ("Next Theme", lambda: self._run_action(self.emu.next_theme)),
            ("Screenshot", self._save_screenshot),
        ]
        for label, cmd in buttons:
            tk.Button(btn_frame, text=label, command=cmd, width=10).pack(side=tk.LEFT, padx=3)

        # Keyboard shortcuts
        self.root.bind("<Left>", lambda _: self._run_action(self.emu.menu_left))
        self.root.bind("<Right>", lambda _: self._run_action(self.emu.menu_right))
        self.root.bind("<Up>", lambda _: self._run_action(self.emu.menu_up))
        self.root.bind("<Down>", lambda _: self._run_action(self.emu.menu_down))
        self.root.bind("<Return>", lambda _: self._run_action(self.emu.open_menu))
        self.root.bind("<Escape>", lambda _: self._run_action(self.emu.menu_back))
        self.root.bind("<space>", lambda _: self._send_combo([KEY_SPACE]))
        self.root.bind("m", lambda _: self._run_action(self.emu.open_menu))

        self._photo: ImageTk.PhotoImage | None = None
        self._last_flush = -1
        self._tick()

    def _run_action(self, fn) -> None:
        fn()
        self._refresh()

    def _send_combo(self, keys: list[tuple[int, int]]) -> None:
        self.emu.press_combo(keys, hold_ms=60, release_ms=60)
        self._refresh()

    def _save_screenshot(self) -> None:
        path = Path("scratch") / f"viewer_{self.emu.periph.virtual_ms}ms.png"
        self.emu.save_screenshot(path)
        self.status_var.set(f"Saved {path}")

    def _refresh(self) -> None:
        if self.emu.periph.lcd.flush_count != self._last_flush:
            self._last_flush = self.emu.periph.lcd.flush_count
            img = self.emu.get_image().resize(
                (LCD_WIDTH * self.scale, LCD_HEIGHT * self.scale),
                Image.Resampling.NEAREST,
            )
            self._photo = ImageTk.PhotoImage(img)
            self.canvas.configure(image=self._photo)
        self.status_var.set(
            f"t={self.emu.periph.virtual_ms} ms | flushes={self.emu.periph.lcd.flush_count} "
            f"| theme={self.emu.get_current_theme_id()} "
            f"| QSPI E={self.emu.periph.qspi.erase_count} P={self.emu.periph.qspi.program_count}"
        )

    def _tick(self) -> None:
        if not self.emu.periph.reset_requested:
            self.emu.run_ms(40, step_ms=20, insns_per_step=300_000)
            self._refresh()
        self.root.after(20, self._tick)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    import sys

    fw_path = sys.argv[1] if len(sys.argv) > 1 else None
    EmulatorViewer(fw_path=fw_path).run()


if __name__ == "__main__":
    main()

"""İlk açılış karşılaması ve kısa kullanım rehberi."""

from __future__ import annotations

import tkinter as tk

from core.config import PROJECT_DIR
from core.i18n import t

from .theme import (
    ACCENT,
    ACCENT_SOFT,
    BG,
    BG_SOFT,
    BORDER,
    CARD,
    GREEN,
    GREEN_SOFT,
    MUTED,
    TEXT,
    TEXT_DIM,
    font,
    make_button,
)


def _center(window: tk.Toplevel, parent: tk.Misc, width: int, height: int) -> None:
    try:
        window.update_idletasks()
        x = parent.winfo_rootx() + max(0, (parent.winfo_width() - width) // 2)
        y = parent.winfo_rooty() + max(0, (parent.winfo_height() - height) // 2)
        window.geometry(f"{width}x{height}+{x}+{y}")
    except tk.TclError:
        window.geometry(f"{width}x{height}")


def _logo(parent: tk.Misc, size: int = 64) -> tk.Label | tk.Canvas:
    try:
        image = tk.PhotoImage(file=str(PROJECT_DIR / "assets" / "icon-256.png"))
        factor = max(1, 256 // size)
        image = image.subsample(factor, factor)
        label = tk.Label(parent, image=image, bg=BG, bd=0)
        label.image = image  # type: ignore[attr-defined]
        return label
    except Exception:
        canvas = tk.Canvas(parent, width=size, height=size, bg=BG, highlightthickness=0, bd=0)
        canvas.create_oval(2, 2, size - 2, size - 2, fill=ACCENT_SOFT, outline="")
        canvas.create_polygon(
            size * 0.38, size * 0.28,
            size * 0.38, size * 0.72,
            size * 0.74, size * 0.50,
            fill=ACCENT,
            outline="",
        )
        return canvas


def _step(parent: tk.Misc, number: int, title: str, description: str, bg: str = CARD) -> None:
    row = tk.Frame(parent, bg=bg)
    row.pack(fill="x", pady=(0, 12))

    marker = tk.Canvas(row, width=34, height=34, bg=bg, highlightthickness=0, bd=0)
    marker.pack(side="left", padx=(0, 12), anchor="n")
    marker.create_oval(1, 1, 33, 33, fill=ACCENT_SOFT, outline="")
    marker.create_text(17, 17, text=str(number), fill=ACCENT, font=font(11, "bold"))

    texts = tk.Frame(row, bg=bg)
    texts.pack(side="left", fill="x", expand=True)
    tk.Label(
        texts,
        text=title,
        bg=bg,
        fg=TEXT,
        font=font(10, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        texts,
        text=description,
        bg=bg,
        fg=MUTED,
        font=font(9),
        anchor="w",
        justify="left",
        wraplength=470,
    ).pack(fill="x", pady=(2, 0))


class WelcomeDialog(tk.Toplevel):
    """İlk açılışta gösterilen kısa tanıtım."""

    def __init__(self, parent: tk.Misc, app):
        super().__init__(parent)
        self.app = app
        self._closed = False
        self.title(t("welcome.title"))
        self.configure(bg=BG)
        self.resizable(False, False)
        self.transient(parent)
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _event: self.close())
        self._build()
        _center(self, parent, 640, 520)
        self.after(80, self._focus_me)

    def _focus_me(self) -> None:
        try:
            self.focus_force()
        except tk.TclError:
            pass

    def _build(self) -> None:
        hero = tk.Frame(self, bg=BG)
        hero.pack(fill="x", padx=30, pady=(24, 0))
        logo = _logo(hero)
        logo.pack(side="left", padx=(0, 16))
        hero_text = tk.Frame(hero, bg=BG)
        hero_text.pack(side="left", fill="x", expand=True)
        tk.Label(
            hero_text,
            text=t("welcome.title"),
            bg=BG,
            fg=TEXT,
            font=font(19, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            hero_text,
            text=t("welcome.subtitle"),
            bg=BG,
            fg=MUTED,
            font=font(10),
            anchor="w",
        ).pack(fill="x", pady=(4, 0))

        card = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="x", padx=30, pady=(20, 0))
        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="x", padx=20, pady=18)

        _step(inner, 1, t("welcome.step1_title"), t("welcome.step1_desc"))
        _step(inner, 2, t("welcome.step2_title"), t("welcome.step2_desc"))
        _step(inner, 3, t("welcome.step3_title"), t("welcome.step3_desc"))

        tip = tk.Frame(self, bg=GREEN_SOFT, highlightthickness=1, highlightbackground=GREEN)
        tip.pack(fill="x", padx=30, pady=(14, 0))
        tk.Label(
            tip,
            text=t("welcome.extension_tip"),
            bg=GREEN_SOFT,
            fg=GREEN,
            font=font(9),
            anchor="w",
            justify="left",
            wraplength=540,
            padx=12,
            pady=10,
        ).pack(fill="x")

        buttons = tk.Frame(self, bg=BG)
        buttons.pack(fill="x", padx=30, pady=(18, 24))
        make_button(
            buttons,
            t("welcome.setup_extension"),
            self.open_extension,
            kind="subtle",
            size=10,
            padx=18,
            pady=9,
        ).pack(side="left")
        make_button(
            buttons,
            t("welcome.start"),
            self.close,
            kind="primary",
            size=10,
            padx=24,
            pady=9,
        ).pack(side="right")

    def open_extension(self) -> None:
        self.close()
        try:
            self.app.show_page("extension")
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.app.cfg.set("onboarded", True)
            self.app.cfg.save()
        except Exception:
            pass
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()


def show_quick_guide(parent: tk.Misc, app) -> None:
    """Yardım düğmesinden açılan kısa kullanım rehberi."""
    window = tk.Toplevel(parent)
    window.title(t("welcome.guide_title"))
    window.configure(bg=BG)
    window.resizable(False, False)
    window.transient(parent)
    window.grab_set()
    window.bind("<Escape>", lambda _event: window.destroy())

    head = tk.Frame(window, bg=BG)
    head.pack(fill="x", padx=28, pady=(24, 0))
    tk.Label(
        head,
        text=t("welcome.guide_title"),
        bg=BG,
        fg=TEXT,
        font=font(18, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        head,
        text=t("welcome.guide_desc"),
        bg=BG,
        fg=MUTED,
        font=font(10),
        anchor="w",
    ).pack(fill="x", pady=(4, 0))

    card = tk.Frame(window, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
    card.pack(fill="x", padx=28, pady=(18, 0))
    inner = tk.Frame(card, bg=CARD)
    inner.pack(fill="x", padx=20, pady=18)
    _step(inner, 1, t("welcome.guide_way1_title"), t("welcome.guide_way1_desc"))
    _step(inner, 2, t("welcome.guide_way2_title"), t("welcome.guide_way2_desc"))
    _step(inner, 3, t("welcome.guide_way3_title"), t("welcome.guide_way3_desc"))

    hint = tk.Label(
        window,
        text=t("downloads.hero_hint"),
        bg=BG_SOFT,
        fg=TEXT_DIM,
        font=font(9),
        anchor="w",
        justify="left",
        wraplength=560,
        padx=12,
        pady=9,
    )
    hint.pack(fill="x", padx=28, pady=(14, 0))

    buttons = tk.Frame(window, bg=BG)
    buttons.pack(fill="x", padx=28, pady=(18, 24))

    def open_extension() -> None:
        window.destroy()
        try:
            app.show_page("extension")
        except Exception:
            pass

    make_button(
        buttons,
        t("welcome.guide_open_extension"),
        open_extension,
        kind="subtle",
        size=10,
        padx=18,
        pady=9,
    ).pack(side="left")
    make_button(
        buttons,
        t("welcome.guide_close"),
        window.destroy,
        kind="primary",
        size=10,
        padx=24,
        pady=9,
    ).pack(side="right")

    _center(window, parent, 640, 500)
    window.after(80, window.focus_force)

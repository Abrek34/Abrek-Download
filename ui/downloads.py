"""İndirilenler sayfası: yeni indirme, filtreler ve görev kartları."""

from __future__ import annotations

import re
import threading
import tkinter as tk
from collections import deque
from tkinter import messagebox, ttk

from core.i18n import t
from core.models import QUALITY_LABELS
from core.utils import looks_like_playlist_url

from . import theme
from .theme import (
    ACCENT,
    ACCENT_SOFT,
    BG,
    BORDER,
    CARD,
    CARD_ALT,
    CARD_HOVER,
    MUTED,
    RED,
    TEXT,
    TEXT_DIM,
    font,
    make_button,
)
from .widgets import EmptyState, PlaceholderEntry, ScrollFrame, TaskCard

QUALITY_ORDER = ["best", "2160", "1440", "1080", "720", "480", "audio"]
QUALITY_TO_LABEL = {code: QUALITY_LABELS[code] for code in QUALITY_ORDER}
LABEL_TO_QUALITY = {label: code for code, label in QUALITY_TO_LABEL.items()}

FILTER_KEYS = [
    ("all", "downloads.filter.all"),
    ("active", "downloads.filter.active"),
    ("completed", "downloads.filter.completed"),
    ("error", "downloads.filter.error"),
]

STATUS_PRIORITY = {
    "starting": 0,
    "analyzing": 0,
    "downloading": 0,
    "processing": 0,
    "pausing": 0,
    "canceling": 0,
    "queued": 1,
    "paused": 2,
    "error": 3,
    "completed": 4,
    "canceled": 5,
}


class DownloadsPage(tk.Frame):
    def __init__(self, parent: tk.Misc, app):
        super().__init__(parent, bg=BG)
        self.app = app
        self.cards: dict[str, TaskCard] = {}
        self._order: tuple[str, ...] = ()
        self._filter = "all"
        self._filter_buttons: dict[str, tk.Button] = {}
        self._tasks: list[dict] = []
        self._search_query = ""
        self._checking_playlist = False
        self._visible_limit = 80
        self._shown_count = 0
        self._build()

    # ------------------------------------------------------------------ kurulum
    def _build(self) -> None:
        self._build_add_card()
        self._build_filter_bar()
        self._build_stats_bar()

        self.scroll = ScrollFrame(self)
        self.scroll.pack(fill="both", expand=True, pady=(14, 0))

        self.empty = EmptyState(
            self.scroll.inner,
            "↓",
            t("downloads.empty_title"),
            t("downloads.empty_message"),
            t("downloads.empty_action_captures"),
            lambda: self.app.show_page("extension"),
            steps=[
                (t("downloads.empty_step1_title"), t("downloads.empty_step1_desc")),
                (t("downloads.empty_step2_title"), t("downloads.empty_step2_desc")),
                (t("downloads.empty_step3_title"), t("downloads.empty_step3_desc")),
            ],
        )
        self.empty.pack(fill="x")

    def _build_add_card(self) -> None:
        card = tk.Frame(self, bg=CARD, highlightthickness=1, highlightbackground=BORDER)
        card.pack(fill="x")

        accent = tk.Frame(card, bg=ACCENT, width=4)
        accent.pack(side="left", fill="y")

        inner = tk.Frame(card, bg=CARD)
        inner.pack(side="left", fill="both", expand=True, padx=20, pady=(16, 16))

        head = tk.Frame(inner, bg=CARD)
        head.pack(fill="x", pady=(0, 12))
        title_box = tk.Frame(head, bg=CARD)
        title_box.pack(side="left", fill="x", expand=True)
        tk.Label(
            title_box,
            text=t("downloads.new_download"),
            bg=CARD,
            fg=TEXT,
            font=font(15, "bold"),
            anchor="w",
        ).pack(fill="x")
        tk.Label(
            title_box,
            text=t("downloads.new_download_subtitle"),
            bg=CARD,
            fg=MUTED,
            font=font(9),
            anchor="w",
            justify="left",
            wraplength=640,
        ).pack(fill="x", pady=(3, 0))

        make_button(
            head,
            t("downloads.open_folder"),
            self.app.open_download_folder,
            kind="link",
            size=9,
            bg=CARD,
            pady=2,
        ).pack(side="right", anchor="n")
        make_button(
            head,
            t("downloads.batch"),
            self.open_batch_dialog,
            kind="link",
            size=9,
            bg=CARD,
            pady=2,
        ).pack(side="right", anchor="n", padx=(0, 10))

        row = tk.Frame(inner, bg=CARD)
        row.pack(fill="x")

        self.url_entry = PlaceholderEntry(
            row,
            placeholder=t("downloads.url_placeholder"),
            bg=theme.CARD_ALT,
            font=font(12),
        )
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=9)
        self.url_entry.bind("<Return>", lambda _event: self.add_download())

        make_button(
            row,
            t("downloads.paste"),
            self.paste_from_clipboard,
            kind="subtle",
            size=10,
            padx=14,
            pady=9,
        ).pack(side="left", padx=(8, 0))

        self.quality_combo = ttk.Combobox(
            row,
            state="readonly",
            values=[QUALITY_TO_LABEL[code] for code in QUALITY_ORDER],
            width=18,
            font=font(10),
        )
        self.quality_combo.pack(side="left", padx=(8, 0), ipady=4)
        default_quality = str(self.app.cfg.get("default_quality", "best") or "best")
        self.quality_combo.set(QUALITY_TO_LABEL.get(default_quality, QUALITY_TO_LABEL["best"]))

        self.add_button = make_button(
            row,
            t("downloads.download"),
            self.add_download,
            kind="primary",
            size=10,
            padx=20,
            pady=9,
        )
        self.add_button.pack(side="left", padx=(8, 0))

        tk.Label(
            inner,
            text=t("downloads.hero_hint"),
            bg=CARD,
            fg=MUTED,
            font=font(8),
            anchor="w",
        ).pack(fill="x", pady=(10, 0))

    def _build_filter_bar(self) -> None:
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", pady=(16, 0))

        chips = tk.Frame(bar, bg=BG)
        chips.pack(side="left")
        for key, text_key in FILTER_KEYS:
            button = tk.Button(
                chips,
                text=t(text_key),
                command=lambda k=key: self.set_filter(k),
                bg=BG,
                fg=TEXT_DIM,
                activebackground=CARD_HOVER,
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                highlightthickness=1,
                highlightbackground=BORDER,
                cursor="hand2",
                font=font(9, "bold"),
                padx=12,
                pady=5,
                takefocus=0,
            )
            button.pack(side="left", padx=(0, 7))
            self._filter_buttons[key] = button

        self.search_entry = PlaceholderEntry(
            chips,
            placeholder=t("downloads.search_placeholder"),
            bg=CARD,
            fg=TEXT,
            width=20,
            font=font(9),
        )
        self.search_entry.pack(side="left", padx=(10, 0), ipady=3)
        self.search_entry.bind("<KeyRelease>", lambda _e: self._on_search_change())

        actions = tk.Frame(bar, bg=BG)
        actions.pack(side="right")
        self.more_button = make_button(
            actions,
            t("downloads.more"),
            self._open_more_menu,
            kind="ghost",
            size=9,
            bg=BG,
            padx=14,
            pady=6,
        )
        self.more_button.pack(side="left")

        self._more_menu = theme.make_menu(self)
        self._more_menu.add_command(label=t("downloads.sort_by_created"), command=lambda: self._sort_by("created"))
        self._more_menu.add_command(label=t("downloads.sort_by_size"), command=lambda: self._sort_by("size"))
        self._more_menu.add_command(label=t("downloads.sort_by_title"), command=lambda: self._sort_by("title"))
        self._more_menu.add_separator()
        self._more_menu.add_command(label=t("downloads.pause_all"), command=self.pause_all)
        self._more_menu.add_command(label=t("downloads.resume_all"), command=self.resume_all)
        self._more_menu.add_command(label=t("downloads.retry_failed"), command=self.retry_failed)
        self._more_menu.add_separator()
        self._more_menu.add_command(label=t("downloads.clear_finished"), command=self.clear_finished)
        self._more_menu.add_command(
            label=t("downloads.clear_all"),
            command=self.clear_all,
            foreground=RED,
            activeforeground=RED,
        )

        self._paint_filters()

    def _open_more_menu(self) -> None:
        theme.popup_menu(self.more_button, self._more_menu)

    def _sort_by(self, key: str) -> None:
        self.app.manager.sort_queue(key)
        self.app.refresh_now()

    # ------------------------------------------------------------------ eylemler
    def add_download(self) -> None:
        if self._checking_playlist:
            return
        url = self.url_entry.value()
        if not url:
            self.app.toast(t("downloads.toast.no_url"), "warning")
            self.url_entry.focus_set()
            return
        label = self.quality_combo.get()
        quality = LABEL_TO_QUALITY.get(label, "best")

        # Ağ isteği Tk ana iş parçacığını kilitlememeli; liste kontrolünü
        # arka planda yapıp sonucu ``app.post`` ile arayüze taşı.
        if looks_like_playlist_url(url):
            self._check_playlist_async(url, quality)
            return
        self._queue_url(url, quality)

    def _check_playlist_async(self, url: str, quality: str) -> None:
        self._checking_playlist = True
        self.add_button.configure(state="disabled", text=t("downloads.checking_playlist"))

        def worker() -> None:
            try:
                info = self.app.manager.check_playlist(url)
            except Exception:
                info = None
            self.app.post(lambda: self._playlist_result(url, quality, info))

        threading.Thread(
            target=worker,
            name="videoavci-playlist-check",
            daemon=True,
        ).start()

    def _playlist_result(self, url: str, quality: str, info: dict | None) -> None:
        self._checking_playlist = False
        try:
            self.add_button.configure(state="normal", text=t("downloads.download"))
        except tk.TclError:
            return
        try:
            items = list((info or {}).get("items") or [])
            if len(items) > 1:
                title = (info or {}).get("title") or t("downloads.playlist_default_title")
                ans = messagebox.askyesnocancel(
                    t("downloads.playlist_dialog_title"),
                    t("downloads.playlist_dialog_msg", title=title, count=len(items)),
                    parent=self,
                )
                if ans is True:
                    added = self.app.manager.add_playlist_items(items, quality=quality)
                    self.app.toast(t("downloads.toast.playlist_queued", count=added), "success")
                    self.url_entry.clear()
                    self.app.refresh_now()
                    return
                if ans is None:
                    return
        except Exception:
            pass
        self._queue_url(url, quality)

    def _queue_url(self, url: str, quality: str) -> None:
        try:
            task, duplicate = self.app.manager.add_url(url, quality=quality)
        except ValueError:
            self.app.toast(t("downloads.toast.invalid_url"), "error")
            return
        except Exception as exc:
            self.app.toast(t("downloads.toast.add_failed", error=exc), "error")
            return
        if duplicate:
            self.app.toast(t("downloads.toast.already_queued"), "warning")
        else:
            self.app.toast(t("downloads.toast.queued", title=task.display_title()), "success")
            self.url_entry.clear()
        self.app.refresh_now()

    def paste_from_clipboard(self) -> None:
        try:
            text = self.clipboard_get()
        except tk.TclError:
            self.app.toast(t("downloads.toast.no_clipboard"), "warning")
            return
        text = (text or "").strip()
        if not text:
            self.app.toast(t("downloads.toast.no_clipboard"), "warning")
            return
        self.url_entry.set_value(text)
        self.url_entry.icursor("end")
        self.url_entry.focus_set()

    def open_batch_dialog(self) -> None:
        """Birden çok bağlantıyı tek pencerede kuyruğa ekleme."""
        dialog = tk.Toplevel(self)
        dialog.title(t("downloads.batch_title"))
        dialog.configure(bg=BG)
        dialog.transient(self.winfo_toplevel())
        dialog.geometry("680x430")
        dialog.minsize(520, 340)
        dialog.grab_set()

        card = tk.Frame(
            dialog,
            bg=CARD,
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        card.pack(fill="both", expand=True, padx=18, pady=18)

        inner = tk.Frame(card, bg=CARD)
        inner.pack(fill="both", expand=True, padx=18, pady=16)

        tk.Label(
            inner,
            text=t("downloads.batch_hint"),
            bg=CARD,
            fg=MUTED,
            font=font(9),
            anchor="w",
            justify="left",
            wraplength=620,
        ).pack(fill="x", pady=(0, 10))

        editor = tk.Frame(inner, bg=CARD)
        editor.pack(fill="both", expand=True)
        text = tk.Text(
            editor,
            bg=theme.CARD_ALT,
            fg=TEXT,
            insertbackground=TEXT,
            selectbackground=ACCENT_SOFT,
            relief="flat",
            bd=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            font=font(10),
            wrap="none",
            undo=True,
            padx=10,
            pady=8,
        )
        text.pack(side="left", fill="both", expand=True)
        scrollbar = tk.Scrollbar(
            editor,
            orient="vertical",
            command=text.yview,
            bg=CARD_ALT,
            troughcolor=CARD,
            relief="flat",
            bd=0,
        )
        scrollbar.pack(side="right", fill="y")
        text.configure(yscrollcommand=scrollbar.set)
        placeholder = t("downloads.batch_placeholder")
        text.insert("1.0", placeholder)
        text.configure(fg=TEXT_DIM)

        def clear_placeholder(_event=None):
            if text.get("1.0", "end").strip() == placeholder.strip():
                text.delete("1.0", "end")
                text.configure(fg=TEXT)

        def restore_placeholder(_event=None):
            if not text.get("1.0", "end").strip():
                text.insert("1.0", placeholder)
                text.configure(fg=TEXT_DIM)

        text.bind("<FocusIn>", clear_placeholder)
        text.bind("<FocusOut>", restore_placeholder)

        actions = tk.Frame(inner, bg=CARD)
        actions.pack(fill="x", pady=(12, 0))
        make_button(
            actions,
            t("downloads.batch_cancel"),
            dialog.destroy,
            kind="ghost",
            size=9,
            bg=CARD,
        ).pack(side="right")
        add_button = make_button(
            actions,
            t("downloads.batch_add"),
            lambda: self._add_batch(dialog, text),
            kind="primary",
            size=9,
            padx=18,
            pady=7,
        )
        add_button.pack(side="right", padx=(0, 8))

        dialog.bind("<Escape>", lambda _event: dialog.destroy())
        text.bind("<Control-Return>", lambda _event: self._add_batch(dialog, text))
        text.bind("<Control-a>", self._select_all_text)
        dialog.after(50, text.focus_set)

    @staticmethod
    def _select_all_text(event) -> str:
        widget = event.widget
        widget.tag_add("sel", "1.0", "end-1c")
        widget.mark_set("insert", "1.0")
        widget.see("insert")
        return "break"

    def _add_batch(self, dialog: tk.Toplevel, text: tk.Text) -> None:
        raw = text.get("1.0", "end").strip()
        if raw == t("downloads.batch_placeholder").strip():
            raw = ""
        links = [part for part in re.split(r"[\s,]+", raw) if part]
        if not links:
            self.app.toast(t("downloads.toast.no_url"), "warning")
            return
        label = self.quality_combo.get()
        quality = LABEL_TO_QUALITY.get(label, "best")
        try:
            added, duplicate, invalid = self.app.manager.add_urls(links, quality=quality)
        except Exception as exc:
            self.app.toast(t("downloads.toast.add_failed", error=exc), "error")
            return
        dialog.destroy()
        if not added and not duplicate and not invalid:
            self.app.toast(t("downloads.toast.batch_none"), "warning")
        else:
            message = t(
                "downloads.toast.batch_summary",
                added=added,
                duplicate=duplicate,
                invalid=invalid,
            )
            if added:
                self.app.toast(message, "success")
            else:
                self.app.toast(message, "warning")
        self.app.refresh_now()

    def _load_more(self, filtered: list) -> None:
        self._visible_limit += 80
        self.update_tasks(filtered if False else self._tasks)

    def set_filter(self, key: str) -> None:
        if key == self._filter:
            return
        self._filter = key
        self._paint_filters()
        self._order = ()
        self.update_tasks(self._tasks)

    def _paint_filters(self) -> None:
        for key, button in self._filter_buttons.items():
            if key == self._filter:
                button.configure(bg=ACCENT_SOFT, fg=ACCENT, highlightbackground=ACCENT)
            else:
                button.configure(bg=BG, fg=TEXT_DIM, highlightbackground=BORDER)

    def pause_all(self) -> None:
        self.app.manager.pause_all()
        self.app.toast(t("downloads.toast.all_paused"), "info")
        self.app.refresh_now()

    def resume_all(self) -> None:
        self.app.manager.resume_all()
        self.app.toast(t("downloads.toast.all_resumed"), "success")
        self.app.refresh_now()

    def retry_failed(self) -> None:
        count = self.app.manager.retry_failed()
        if count:
            self.app.toast(t("downloads.toast.retry_failed", count=count), "success")
        else:
            self.app.toast(t("downloads.toast.no_failed"), "info")
        self.app.refresh_now()

    def clear_finished(self) -> None:
        if not messagebox.askyesno(
            t("downloads.confirm_clear_title"),
            t("downloads.confirm_clear_message"),
            parent=self,
        ):
            return
        self.app.manager.clear_finished()
        self.app.refresh_now()

    def clear_all(self) -> None:
        if not messagebox.askyesno(
            t("downloads.confirm_clear_all_title"),
            t("downloads.confirm_clear_all_message"),
            parent=self,
        ):
            return
        self.app.manager.clear_queue()
        self.app.toast(t("downloads.toast.cleared_all"), "info")
        self.app.refresh_now()

    def focus_url(self) -> None:
        self.url_entry.focus_set()
        self.url_entry.select_range(0, "end")

    def sync_default_quality(self) -> None:
        """Ayarlardan değişen varsayılan kaliteyi açılır listeye yansıt."""
        quality = str(self.app.cfg.get("default_quality", "best") or "best")
        label = QUALITY_TO_LABEL.get(quality, QUALITY_TO_LABEL["best"])
        if self.quality_combo.get() != label:
            self.quality_combo.set(label)

    def on_show(self) -> None:
        self.sync_default_quality()

    def _build_stats_bar(self) -> None:
        bar = tk.Frame(self, bg=BG)
        bar.pack(fill="x", pady=(8, 0))
        top = tk.Frame(bar, bg=BG)
        top.pack(fill="x")
        self.stats_label = tk.Label(top, text="", bg=BG, fg=MUTED, font=font(8), anchor="w")
        self.stats_label.pack(side="left")
        self.extra_stats_label = tk.Label(top, text="", bg=BG, fg=MUTED, font=font(8), anchor="e")
        self.extra_stats_label.pack(side="right")
        self._speed_history: deque[float] = deque(maxlen=90)
        self.speed_graph = tk.Canvas(
            bar,
            height=44,
            bg=CARD,
            highlightthickness=1,
            highlightbackground=BORDER,
            bd=0,
        )
        self.speed_graph.pack(fill="x", pady=(6, 0))
        self.speed_graph.bind("<Configure>", lambda _event: self._draw_speed_graph())

    def _draw_speed_graph(self) -> None:
        """Son ~1 dakikalık toplam indirme hızını küçük bir alan grafiğiyle çizer."""
        canvas = getattr(self, "speed_graph", None)
        if canvas is None:
            return
        try:
            width = max(1, canvas.winfo_width())
            height = max(1, canvas.winfo_height())
            canvas.delete("all")
            values = list(getattr(self, "_speed_history", []) or [])
            if len(values) < 2:
                return
            peak = max(max(values), 1.0)
            count = len(values)
            points: list[float] = []
            for index, value in enumerate(values):
                x = width * index / (count - 1)
                y = height - 4 - (max(0.0, value) / peak) * (height - 12)
                points.extend((x, y))
            polygon = [0.0, float(height), *points, float(width), float(height)]
            canvas.create_polygon(polygon, fill=ACCENT_SOFT, outline="")
            canvas.create_line(*points, fill=ACCENT, width=2, smooth=True)
            from core.utils import human_speed

            canvas.create_text(
                width - 8,
                10,
                text=human_speed(peak),
                anchor="e",
                fill=MUTED,
                font=font(8),
            )
        except Exception:
            pass

    def _on_search_change(self) -> None:
        self._search_query = self.search_entry.value().strip()
        self.update_tasks(self._tasks)

    # ------------------------------------------------------------------ güncelle
    def update_snapshot(self, snapshot: dict) -> None:
        self._tasks = list(snapshot.get("tasks") or [])
        self.update_tasks(self._tasks)
        try:
            stats = self.app.manager.stats()
            completed = stats.get("completed", 0)
            errors = stats.get("errors", 0)
            total_dl = sum(int(t.get("downloaded") or 0) for t in self._tasks)
            from core.utils import human_size, human_speed
            speed_value = float(stats.get("speed", 0) or 0)
            self.stats_label.configure(
                text=t(
                    "downloads.stats",
                    completed=completed,
                    errors=errors,
                    size=human_size(total_dl),
                    speed=human_speed(speed_value),
                )
            )
            self._speed_history.append(speed_value)
            self._draw_speed_graph()
            if hasattr(self, "extra_stats_label"):
                today_text = human_size(int(stats.get("today_bytes", 0) or 0))
                peak_text = human_speed(float(stats.get("peak_speed", 0) or 0))
                rate = int(round(float(stats.get("success_rate", 0) or 0) * 100))
                self.extra_stats_label.configure(
                    text=t(
                        "downloads.stats.extra",
                        today=today_text,
                        peak=peak_text,
                        rate=rate,
                    )
                )
        except Exception:
            pass

    def update_tasks(self, tasks: list[dict]) -> None:
        counts = {
            "all": len(tasks),
            "active": sum(1 for t_item in tasks if t_item.get("status") not in {"completed", "error", "canceled"}),
            "completed": sum(1 for t_item in tasks if t_item.get("status") == "completed"),
            "error": sum(1 for t_item in tasks if t_item.get("status") == "error"),
        }
        for key, text_key in FILTER_KEYS:
            self._filter_buttons[key].configure(text=f"{t(text_key)}  {counts[key]}")

        filtered = tasks
        if self._search_query:
            q = self._search_query.lower()
            filtered = [
                t_item for t_item in filtered
                if q in (t_item.get("display_title") or "").lower() or q in (t_item.get("url") or "").lower()
            ]

        if self._filter == "active":
            filtered = [
                t_item for t_item in filtered
                if t_item.get("status") not in {"completed", "error", "canceled"}
            ]
        elif self._filter == "completed":
            filtered = [t_item for t_item in filtered if t_item.get("status") == "completed"]
        elif self._filter == "error":
            filtered = [t_item for t_item in filtered if t_item.get("status") == "error"]

        filtered = sorted(
            filtered,
            key=lambda t_item: (
                STATUS_PRIORITY.get(str(t_item.get("status")), 9),
                -float(t_item.get("created_at") or 0),
            ),
        )
        desired = tuple(str(t_item.get("id")) for t_item in filtered)

        for task_id in list(self.cards):
            if task_id not in desired:
                self.cards.pop(task_id).destroy()

        visible = filtered[:self._visible_limit]
        desired = tuple(str(t_item.get("id")) for t_item in visible)

        for task in visible:
            task_id = str(task.get("id"))
            card = self.cards.get(task_id)
            if card is None:
                card = TaskCard(self.scroll.inner, self.app, task)
                self.cards[task_id] = card
            else:
                card.update_data(task)

        # Görünmeyen kartları temizle.
        visible_ids = set(desired)
        for task_id in list(self.cards):
            if task_id not in visible_ids:
                self.cards.pop(task_id).destroy()

        if desired != self._order:
            for task_id in desired:
                self.cards[task_id].pack_forget()
            for task_id in desired:
                self.cards[task_id].pack(fill="x", pady=(0, 10))
            self._order = desired

        # "Daha fazla yükle" düğmesi.
        if not hasattr(self, "_load_more_btn") or self._load_more_btn is None or not self._load_more_btn.winfo_exists():
            self._load_more_btn = make_button(self.scroll.inner, "", lambda: self._load_more(filtered), kind="ghost", size=9, bg=BG)
        if len(filtered) > self._visible_limit:
            self._load_more_btn.configure(text=t("downloads.load_more", count=len(filtered) - self._visible_limit))
            if not self._load_more_btn.winfo_manager():
                self._load_more_btn.pack(fill="x", pady=(0, 10))
        else:
            if self._load_more_btn.winfo_manager():
                self._load_more_btn.pack_forget()

        if filtered:
            self.empty.pack_forget()
        else:
            if tasks:
                self.empty.title_label.configure(text=t("downloads.empty_filtered_title"))
                self.empty.message_label.configure(
                    text=t("downloads.empty_filtered_message")
                )
            else:
                self.empty.title_label.configure(text=t("downloads.empty_title"))
                self.empty.message_label.configure(
                    text=t("downloads.empty_message")
                )
            self.empty.pack(fill="x")

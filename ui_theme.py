"""Fantasy panel styling for the Tk desktop views."""

from pathlib import Path
import tkinter as tk
from tkinter import font, ttk

from PIL import Image, ImageTk


BG = "#10191e"
CARD = "#19242a"
FIELD = "#0e171c"
BORDER = "#725b37"
TEXT = "#eee5d3"
MUTED = "#bdad92"
GOLD = "#e3bf76"
ACCENT = "#67d9ee"
ERROR = "#ff9caa"
WARN = "#edc481"


def apply_theme(root):
    root.configure(bg=BG)
    body = font.Font(root, family="Segoe UI", size=10)
    families = {name.casefold() for name in font.families(root)}
    serif = "Georgia" if "georgia" in families else "Times New Roman"
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure(".", background=BG, foreground=TEXT, font=body)
    style.configure("Card.TFrame", background=CARD)
    style.configure("Card.TLabel", background=CARD)
    style.configure("Hint.TLabel", foreground=MUTED)
    style.configure("CardHint.TLabel", background=CARD, foreground=MUTED)
    style.configure("Error.TLabel", foreground=ERROR)
    style.configure("Title.TLabel", foreground=GOLD, font=(serif, 17, "bold"))
    style.configure("Section.TLabel", background=CARD, foreground=GOLD,
                    font=(serif, 11, "bold"))
    style.configure("Status.TLabel", foreground=TEXT, font=("Segoe UI", 11, "bold"))
    style.configure("Stat.TLabel", background=CARD, foreground=GOLD,
                    font=(serif, 16, "bold"))
    for name, field_color, border_color in (
        ("TEntry", FIELD, BORDER), ("Bad.TEntry", "#402533", ERROR)
    ):
        style.configure(name, fieldbackground=field_color, insertcolor=TEXT, borderwidth=1,
                        bordercolor=border_color, lightcolor=FIELD, darkcolor=FIELD,
                        padding=(7, 4))
        style.map(name, bordercolor=[("focus", ACCENT if name == "TEntry" else ERROR)])
    style.configure("Card.TCheckbutton", background=CARD, indicatorbackground=FIELD,
                    indicatorforeground=TEXT, focuscolor=ACCENT)
    style.map("Card.TCheckbutton", background=[("active", CARD)],
              indicatorbackground=[("selected", "#4b8b92")])
    for name, bg, fg, hover, edge in (
        ("Primary", "#493820", "#ffe4a3", "#614b2c", "#b9924e"),
        ("Secondary", "#253238", TEXT, "#34464e", BORDER),
    ):
        button = f"{name}.TButton"
        style.configure(button, background=bg, foreground=fg, bordercolor=edge,
                        lightcolor=bg, darkcolor=bg, focuscolor=ACCENT,
                        padding=(10, 5), font=("Segoe UI", 10, "bold"))
        style.map(button, background=[("disabled", BG), ("active", hover)],
                  foreground=[("disabled", "#877e6d")],
                  bordercolor=[("focus", ACCENT)])
    style.configure("Audio.Horizontal.TProgressbar", background=ACCENT, troughcolor=FIELD,
                    bordercolor=FIELD, lightcolor=ACCENT, darkcolor=ACCENT, thickness=4)
    return body


class FantasyPanel(tk.Canvas):
    """Fit the illustrated border around either view at the current DPI."""

    def __init__(self, parent, body_font):
        super().__init__(parent, bg=BG, highlightthickness=0, borderwidth=0)
        line = body_font.metrics("linespace")
        self.inset = max(18, round(line * 1.1))
        self.top = max(42, round(line * 2.7))
        self.bottom = max(18, round(line * 1.2))
        self.content = ttk.Frame(self)
        self._background = self.create_image(0, 0, anchor="nw")
        self.create_window(self.inset, self.top, window=self.content, anchor="nw")
        self._size = None
        self._photo = None
        self._source = None
        try:
            with Image.open(Path(__file__).with_name("assets") / "fantasy-frame.webp") as image:
                self._source = image.convert("RGB")
        except OSError:
            # Controls stay usable if a user copies the scripts without assets.
            self.create_rectangle(6, 6, 20, 20, outline=BORDER, tags="fallback")
        self.content.bind("<Configure>", self._fit)

    def _fit(self, event):
        size = (event.width + self.inset * 2, event.height + self.top + self.bottom)
        if size == self._size:
            return
        self._size = size
        self.configure(width=size[0], height=size[1])
        if self._source is not None:
            resized = self._source.resize(size, Image.Resampling.LANCZOS)
            self._photo = ImageTk.PhotoImage(resized, master=self)
            self.itemconfigure(self._background, image=self._photo)
        else:
            self.coords("fallback", 6, 6, size[0] - 6, size[1] - 6)

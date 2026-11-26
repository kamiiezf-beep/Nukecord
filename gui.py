"""
Klyde Config Builder v4.0 — Nukecord Console (Multi-Bot Edition)
"""

import customtkinter as ctk
from tkinter import messagebox
from tkinter import Menu
from customtkinter import filedialog
import asyncio
import json
import os
import re
import subprocess
import tempfile
import threading
import sys
from datetime import datetime


def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".")  # Assumes script is run from project root
    return os.path.join(base_path, relative_path)


# The Deploy tab is a view over tools/deploy.py. Loaded lazily so a missing
# tools folder leaves the rest of the console working instead of killing import.
# In a frozen build the tools ride inside the bundle (see Nuked.spec datas), so
# prefer the extracted copy and fall back to a source checkout beside the exe.
TOOLS_DIR = resource_path("tools")
if not os.path.isdir(TOOLS_DIR):
    TOOLS_DIR = os.path.join(os.getcwd(), "tools")
_DEPLOY_MODULE = None


def deploy_backend():
    global _DEPLOY_MODULE
    if _DEPLOY_MODULE is None:
        if TOOLS_DIR not in sys.path:
            sys.path.insert(0, TOOLS_DIR)
        import deploy as backend
        _DEPLOY_MODULE = backend
    return _DEPLOY_MODULE


def backend_avatar(record):
    """Path to the avatar already cached for an account or bot record."""
    try:
        me = (record or {}).get("me") or {}
        if not me.get("id"):
            return None
        return deploy_backend().avatar_file(me)
    except Exception:
        return None


OMEGA_PHASES = (
    "rebrand", "invites", "roles", "emoji", "purge", "create",
    "flood", "webhooks", "threads", "ban", "god", "dm",
)

# Define paths using resource_path
BUNDLED_CONFIG_PATH = resource_path("config.json")
FUNCTIONS_DIR = resource_path("functions")

# User-specific writable config path
USER_CONFIG_DIR = os.path.join(os.getcwd(), "NukeBotConfig")
USER_CONFIG_PATH = os.path.join(USER_CONFIG_DIR, "config.json")
LAST_CONFIG_PATH_FILE = os.path.join(USER_CONFIG_DIR, "last_config_path.json")


# ---------------------------------------------------------------------------
# design system
# ---------------------------------------------------------------------------
C = {
    "bg": "#07080c",
    "surface": "#0b0d13",
    "card": "#10141c",
    "card_hi": "#151a25",
    "field": "#0c1017",
    "line": "#222a3a",
    "line_soft": "#1a2130",
    "text": "#e9edf6",
    "muted": "#8f99ae",
    "dim": "#5a6376",
    "red": "#ff3b52",
    "red_hi": "#ff6274",
    "red_lo": "#7d1220",
    "red_tint": "#1c0a0f",
    "violet": "#8b5cf6",
    "violet_hi": "#a78bfa",
    "violet_tint": "#150f26",
    "mint": "#3ddc97",
    "mint_tint": "#0a1f17",
    "amber": "#f5a524",
    "amber_tint": "#22190a",
    "cyan": "#38bdf8",
    "white": "#ffffff",
}

UI_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"

_FONT_CACHE = {}


def ui_font(size=10, weight="normal", family=UI_FAMILY):
    """Cached CTkFont. Tk allocates a font object per call, so cache them."""
    key = (family, size, weight)
    cached = _FONT_CACHE.get(key)
    if cached is None:
        cached = ctk.CTkFont(family=family, size=size, weight=weight)
        _FONT_CACHE[key] = cached
    return cached


def mono_font(size=9, weight="normal"):
    return ui_font(size, weight, MONO_FAMILY)


class ConfigBuilder(ctk.CTk):
    def __init__(self):
        super().__init__()

        # Ensure the default config directory exists
        os.makedirs(USER_CONFIG_DIR, exist_ok=True)

        self.title("Nukecord — Multi-Bot Console")
        self.configure(fg_color=C["bg"])

        # Set window icon
        try:
            ico_path = resource_path("bot_icon.ico")
            if not os.path.exists(ico_path) and getattr(sys, 'frozen', False):
                exe_dir = os.path.dirname(sys.executable)
                ico_path = os.path.join(exe_dir, "bot_icon.ico")
            if os.path.exists(ico_path):
                self.iconbitmap(ico_path)
        except Exception:
            pass

        sw = self.winfo_screenwidth()
        sh = self.winfo_screenheight()
        width = min(sw - 100, 1180)
        height = min(sh - 100, 800)
        self.geometry(f"{width}x{height}+{max(0, (sw - width) // 2)}+{max(0, (sh - height) // 2 - 20)}")
        self.minsize(960, 640)

        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")

        # Initialize configurable paths
        self.active_config_path = self._load_last_config_path()
        self.active_functions_dir = FUNCTIONS_DIR
        self._log(f"[DEBUG] Initial active_config_path: {self.active_config_path}\n")
        self._log(f"[DEBUG] Initial active_functions_dir: {self.active_functions_dir}\n")

        self.config = self._load_config()
        self.running_processes = {}
        self.bot_log_files = {}
        self.console = None  # Initialize console to None for safe early logging
        self._chip_labels = {}

        self._build_ui()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ====================== SHARED WIDGET HELPERS ======================
    def _card(self, parent, fg=None, border=None, radius=10, **kwargs):
        return ctk.CTkFrame(
            parent,
            fg_color=fg or C["card"],
            corner_radius=radius,
            border_width=1,
            border_color=border or C["line_soft"],
            **kwargs,
        )

    def _section_header(self, parent, title, subtitle=None, accent=None, pady=(0, 8)):
        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.pack(fill="x", pady=pady)

        rail = ctk.CTkFrame(wrap, width=3, height=18, fg_color=accent or C["red"], corner_radius=2)
        rail.pack(side="left", padx=(0, 8))
        rail.pack_propagate(False)

        text = ctk.CTkFrame(wrap, fg_color="transparent")
        text.pack(side="left", fill="x", expand=True)

        ctk.CTkLabel(
            text, text=title.upper(), text_color=C["text"],
            font=ui_font(12, "bold"), anchor="w", height=18,
        ).pack(anchor="w")
        if subtitle:
            ctk.CTkLabel(
                text, text=subtitle, text_color=C["muted"],
                font=ui_font(9), anchor="w", height=15,
            ).pack(anchor="w")
        return wrap

    def _chip(self, parent, key, text, color=None, bg=None):
        chip = ctk.CTkFrame(
            parent, fg_color=bg or C["card_hi"], corner_radius=6,
            border_width=1, border_color=color or C["line"],
        )
        chip.pack(side="left", padx=(0, 6))
        label = ctk.CTkLabel(
            chip, text=text, text_color=color or C["muted"],
            font=mono_font(8, "bold"),
        )
        label.pack(padx=(10, 12), pady=3)
        if key:
            self._chip_labels[key] = label
        return chip

    def _set_chip(self, key, text, color=None):
        label = self._chip_labels.get(key)
        if label is not None:
            label.configure(text=text, text_color=color or C["muted"])

    def _stat_tile(self, parent, label, value="0", accent=None):
        tile = ctk.CTkFrame(
            parent, fg_color=C["card_hi"], corner_radius=8,
            border_width=1, border_color=C["line_soft"],
        )
        tile.pack(side="left", fill="x", expand=True, padx=(0, 8))
        ctk.CTkLabel(
            tile, text=label.upper(), text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w", height=14,
        ).pack(anchor="w", padx=12, pady=(8, 0))
        value_label = ctk.CTkLabel(
            tile, text=value, text_color=accent or C["text"],
            font=ui_font(20, "bold"), anchor="w", height=28,
        )
        value_label.pack(anchor="w", padx=12, pady=(0, 8))
        return value_label

    # ====================== SHELL ======================
    def _build_ui(self):
        hdr = ctk.CTkFrame(self, height=62, fg_color=C["surface"], corner_radius=0)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)

        brand = ctk.CTkFrame(hdr, fg_color="transparent")
        brand.pack(side="left", padx=(16, 0), pady=10)

        mark = ctk.CTkFrame(brand, width=38, height=38, fg_color=C["red"], corner_radius=10)
        mark.pack(side="left", padx=(0, 12))
        mark.pack_propagate(False)
        ctk.CTkLabel(
            mark, text="NK", text_color=C["white"], font=ui_font(14, "bold"),
            fg_color=C["red"], corner_radius=10, width=38, height=38,
        ).pack(fill="both", expand=True)

        titles = ctk.CTkFrame(brand, fg_color="transparent")
        titles.pack(side="left")
        ctk.CTkLabel(
            titles, text="NUKECORD", text_color=C["text"],
            font=ui_font(17, "bold"), anchor="w", height=20,
        ).pack(anchor="w")
        ctk.CTkLabel(
            titles, text="multi-bot attack console", text_color=C["dim"],
            font=ui_font(9), anchor="w", height=14,
        ).pack(anchor="w")

        chips = ctk.CTkFrame(hdr, fg_color="transparent")
        chips.pack(side="right", padx=(0, 16))
        self._chip(chips, "processes", "RUNNING 0", C["dim"])
        self._chip(chips, "config", "CONFIG —", C["violet_hi"])
        self._chip(chips, "bots", "BOTS 0/10", C["amber"])

        actions = ctk.CTkFrame(hdr, fg_color="transparent")
        actions.pack(side="right", padx=(0, 12))
        for label, command in (
            ("OPEN", self._menu_open_config),
            ("SAVE AS", self._menu_save_config_as),
            ("FOLDERS", self._menu_select_modules_folder),
        ):
            ctk.CTkButton(
                actions, text=label, command=command,
                fg_color="transparent", hover_color=C["card_hi"], text_color=C["muted"],
                font=ui_font(8, "bold"), corner_radius=6, height=26, width=74,
                border_width=1, border_color=C["line_soft"],
            ).pack(side="left", padx=(0, 6))

        line = ctk.CTkFrame(self, height=1, fg_color=C["line"], corner_radius=0)
        line.pack(fill="x")

        nb = ctk.CTkTabview(
            self,
            anchor="nw",
            fg_color=C["surface"],
            border_width=0,
            corner_radius=10,
            segmented_button_fg_color=C["card"],
            segmented_button_selected_color=C["red"],
            segmented_button_selected_hover_color=C["red_hi"],
            segmented_button_unselected_color=C["card"],
            segmented_button_unselected_hover_color=C["card_hi"],
            text_color=C["text"],
            text_color_disabled=C["dim"],
            segmented_button_font=ui_font(10, "bold"),
        )
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 6))

        self._build_multibot_tab(nb.add("Multi Bots"))
        self._build_super_nuke_tab(nb.add("Super Nuke"))
        self._build_omega_tab(nb.add("Omega"))
        self._build_config_tab(nb.add("Config"))
        self._refresh_config_tab_ui()  # Populate Config tab UI after it's built

        self.modules_tab_parent = nb.add("Modules")
        self._build_module_tab(self.modules_tab_parent)

        self._build_console_tab(nb.add("Console"))
        self._build_deploy_tab(nb.add("Deploy"))

        self.tabs = nb
        nb.set("Multi Bots")

        bar = ctk.CTkFrame(self, height=56, fg_color=C["surface"], corner_radius=0)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)

        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=14, pady=10)

        status_wrap = ctk.CTkFrame(
            inner, fg_color=C["card"], corner_radius=8,
            border_width=1, border_color=C["line_soft"],
        )
        status_wrap.pack(side="left")
        self.status = ctk.CTkLabel(
            status_wrap, text="●  Ready", text_color=C["mint"],
            font=ui_font(10, "bold"),
        )
        self.status.pack(padx=12, pady=5)

        ctk.CTkButton(
            inner, text="LAUNCH ALL", fg_color=C["red"], hover_color=C["red_hi"],
            text_color=C["white"], font=ui_font(12, "bold"), corner_radius=8,
            height=36, width=150, command=self._run_all,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            inner, text="Save Config", fg_color=C["card_hi"], hover_color=C["line"],
            text_color=C["text"], font=ui_font(10), corner_radius=8,
            height=36, width=110, border_width=1, border_color=C["line"],
            command=self._save_config,
        ).pack(side="right", padx=(8, 0))

        ctk.CTkButton(
            inner, text="Simulate", fg_color=C["card_hi"], hover_color=C["line"],
            text_color=C["cyan"], font=ui_font(10), corner_radius=8,
            height=36, width=100, border_width=1, border_color=C["line"],
            command=self._simulate_launch,
        ).pack(side="right")

        self._refresh_status_chips()

        # Shortcuts mirror the footer actions.
        self.bind("<Control-s>", lambda _e: self._save_config())
        self.bind("<Control-o>", lambda _e: self._menu_open_config())
        self.bind("<F5>", lambda _e: self._run_all())

    def _refresh_status_chips(self):
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid")]
        self._set_chip("bots", f"BOTS {len(valid)}/{len(bots)}", C["amber"] if bots else C["dim"])
        config_name = os.path.basename(self.active_config_path) or "—"
        if len(config_name) > 22:
            config_name = config_name[:19] + "…"
        self._set_chip("config", f"CONFIG {config_name}", C["violet_hi"])
        self._set_chip(
            "processes",
            f"RUNNING {len(self.running_processes)}",
            C["mint"] if self.running_processes else C["dim"],
        )

    # ====================== MULTI BOTS TAB ======================
    def _build_multibot_tab(self, parent):
        scroll = ctk.CTkScrollableFrame(
            parent, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["violet"],
        )
        scroll.pack(fill="both", expand=True, padx=4, pady=4)

        head = ctk.CTkFrame(scroll, fg_color="transparent")
        head.pack(fill="x", pady=(0, 10))
        self._section_header(
            head, "Multi Bot Manager",
            "Add tokens, validate, assign one module per bot. Limit 10.",
            pady=(0, 0),
        )

        stats = ctk.CTkFrame(scroll, fg_color="transparent")
        stats.pack(fill="x", pady=(0, 10))
        self.mb_stat_bots = self._stat_tile(stats, "bots", "0")
        self.mb_stat_valid = self._stat_tile(stats, "validated", "0", C["mint"])
        self.mb_stat_mods = self._stat_tile(stats, "assigned", "0", C["violet_hi"])

        add = self._card(scroll, fg= C["card"], border=C["line_soft"])
        add.pack(fill="x", pady=(0, 10))
        add_inner = ctk.CTkFrame(add, fg_color="transparent")
        add_inner.pack(fill="x", padx=12, pady=10)

        ctk.CTkLabel(
            add_inner, text="BOT TOKEN", text_color=C["dim"],
            font=ui_font(8, "bold"), width=70, anchor="w",
        ).pack(side="left", padx=(0, 8))

        self.token_input = ctk.CTkEntry(
            add_inner, height=34, show="\u25cf",
            placeholder_text="Paste a bot token…",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=mono_font(9), corner_radius=8,
        )
        self.token_input.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.token_input.bind("<Return>", lambda _e: self._add_bot())

        ctk.CTkButton(
            add_inner, text="+  ADD BOT", fg_color=C["red"], hover_color=C["red_hi"],
            text_color=C["white"], font=ui_font(10, "bold"), corner_radius=8,
            height=34, width=110, command=self._add_bot,
        ).pack(side="left")

        inv = ctk.CTkFrame(
            scroll, fg_color=C["card"], corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        inv.pack(fill="x", pady=(0, 10), ipady=2)
        inv_inner = ctk.CTkFrame(inv, fg_color="transparent")
        inv_inner.pack(fill="x", padx=12, pady=8)
        ctk.CTkLabel(
            inv_inner, text="OAuth2 INVITE LINKS",
            text_color=C["dim"], font=ui_font(8, "bold"), width=150, anchor="w",
        ).pack(side="left")
        self.invite_status = ctk.CTkLabel(
            inv_inner, text="", text_color=C["mint"], font=ui_font(9, "bold"),
        )
        self.invite_status.pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            inv_inner, text="admin scope · clipboard", text_color=C["dim"], font=ui_font(9),
        ).pack(side="right", padx=(0, 8))
        ctk.CTkButton(
            inv_inner, text="Generate", command=self._gen_invites,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["violet_hi"],
            font=ui_font(9), corner_radius=6, height=26, width=90,
            border_width=1, border_color=C["line"],
        ).pack(side="right")

        self.bot_container = ctk.CTkFrame(scroll, fg_color="transparent")
        self.bot_container.pack(fill="both", expand=True)
        self._refresh_bots()

    def _gen_invites(self):
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid")]
        if not valid:
            messagebox.showwarning("No Bots", "No validated bots.")
            return
        links = []
        self._log(f"\n--- OAuth2 Links ({len(valid)} bots) ---\n")
        for b in valid:
            if b.get("bot_id"):
                url = f"https://discord.com/oauth2/authorize?client_id={b['bot_id']}&permissions=8&integration_type=0&scope=bot"
                links.append(url)
                self._log(f"{b['name']}: {url}\n")
        if links:
            self.clipboard_clear()
            self.clipboard_append("\n".join(links))
            self.invite_status.configure(text=f"{len(links)} copied to clipboard")
            self._log("Links copied to clipboard.\n")

    def _refresh_bots(self):
        for w in self.bot_container.winfo_children():
            w.destroy()

        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid")]
        assigned = [b for b in bots if b.get("assigned_module")]
        for attr, value in (
            ("mb_stat_bots", len(bots)),
            ("mb_stat_valid", len(valid)),
            ("mb_stat_mods", len(assigned)),
        ):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.configure(text=str(value))
        self._refresh_status_chips()

        if not bots:
            empty = ctk.CTkFrame(
                self.bot_container, fg_color=C["card"], corner_radius=10,
                border_width=1, border_color=C["line_soft"],
            )
            empty.pack(fill="x", pady=4)
            ctk.CTkLabel(
                empty, text="NO BOTS YET", text_color=C["dim"],
                font=ui_font(11, "bold"),
            ).pack(pady=(26, 4))
            ctk.CTkLabel(
                empty, text="Paste a token above and press Add Bot to validate it against Discord.",
                text_color=C["muted"], font=ui_font(9),
            ).pack(pady=(0, 26))
            return

        for idx, bot in enumerate(bots):
            self._build_bot_card(idx, bot)

    def _build_bot_card(self, idx, bot):
        valid = bot.get("valid", False)
        border = C["mint"] if valid else C["line"]
        accent = C["mint"] if valid else C["amber"]

        card = ctk.CTkFrame(
            self.bot_container, fg_color=C["card"], corner_radius=10,
            border_width=1, border_color=border,
        )
        card.pack(fill="x", pady=4)

        body = ctk.CTkFrame(card, fg_color="transparent")
        body.pack(fill="x", padx=12, pady=10)

        r1 = ctk.CTkFrame(body, fg_color="transparent")
        r1.pack(fill="x")

        badge = ctk.CTkLabel(
            r1, text=f"{idx + 1:02d}", text_color=C["bg"],
            fg_color=accent, corner_radius=6, width=30, height=24,
            font=mono_font(9, "bold"),
        )
        badge.pack(side="left", padx=(0, 10))

        token = bot.get("token", "")
        masked = token[:18] + "…" if len(token) > 20 else "••••••••"
        ctk.CTkLabel(
            r1, text=masked, font=mono_font(9), text_color=C["dim"],
        ).pack(side="left", padx=(0, 12))

        if valid:
            ctk.CTkLabel(
                r1, text=bot.get("name", "unknown"),
                text_color=C["mint"], font=ui_font(11, "bold"),
            ).pack(side="left", padx=(0, 8))
            ctk.CTkLabel(
                r1, text=f"ID {bot.get('bot_id')}",
                text_color=C["dim"], font=mono_font(8),
            ).pack(side="left")
            ctk.CTkButton(
                r1, text="Re-check", width=70, height=24, corner_radius=6,
                fg_color=C["card_hi"], hover_color=C["line"], text_color=C["cyan"],
                font=ui_font(8), border_width=1, border_color=C["line"],
                command=lambda i=idx: self._validate_bot(i),
            ).pack(side="left", padx=(10, 0))
        else:
            status = bot.get("name", "Unvalidated")
            color = C["amber"] if status == "Validating..." else C["red"]
            ctk.CTkLabel(
                r1, text=status, text_color=color, font=ui_font(10, "bold"),
            ).pack(side="left", padx=(0, 8))
            ctk.CTkButton(
                r1, text="Validate", width=70, height=24, corner_radius=6,
                fg_color=C["card_hi"], hover_color=C["line"], text_color=C["cyan"],
                font=ui_font(8), border_width=1, border_color=C["line"],
                command=lambda i=idx: self._validate_bot(i),
            ).pack(side="left")

        ctk.CTkButton(
            r1, text="✕", width=28, height=24, corner_radius=6,
            fg_color=C["red_tint"], hover_color=C["red_lo"], text_color=C["red"],
            font=ui_font(9, "bold"), command=lambda i=idx: self._remove_bot(i),
        ).pack(side="right")

        r2 = ctk.CTkFrame(body, fg_color="transparent")
        r2.pack(fill="x", pady=(8, 0))

        guilds = bot.get("guilds", [])
        if valid and guilds:
            names = ", ".join([g["name"] for g in guilds[:3]])
            if len(guilds) > 3:
                names += f"  +{len(guilds) - 3} more"
            ctk.CTkLabel(
                r2, text=f"GUILDS  {names}", text_color=C["muted"], font=ui_font(9),
            ).pack(side="left", padx=(0, 12))
        elif valid:
            ctk.CTkLabel(
                r2, text="GUILDS  none", text_color=C["dim"], font=ui_font(9),
            ).pack(side="left", padx=(0, 12))
        else:
            ctk.CTkLabel(
                r2, text="GUILDS  —", text_color=C["dim"], font=ui_font(9),
            ).pack(side="left", padx=(0, 12))

        ctk.CTkLabel(
            r2, text="MODULE", text_color=C["dim"], font=ui_font(8, "bold"),
        ).pack(side="left", padx=(0, 6))

        mods = self._get_available_modules()
        cur = bot.get("assigned_module")
        if cur and cur not in mods:
            mods.append(cur)

        menu = ctk.CTkOptionMenu(
            r2, values=mods if mods else [""], fg_color=C["field"],
            button_color=C["red"], button_hover_color=C["red_hi"],
            dropdown_fg_color=C["card_hi"], dropdown_hover_color=C["line"],
            dropdown_text_color=C["text"], text_color=C["text"],
            width=130, height=26, corner_radius=6,
            font=ui_font(9), dropdown_font=ui_font(9),
        )
        menu.set(cur if cur else "")
        menu.pack(side="left")

        def on_change(choice, i=idx):
            bots = self.config.get("bots", [])
            if i < len(bots):
                bots[i]["assigned_module"] = choice
                self.config["bots"] = bots
                self._save_config(quiet=True)
                self._log(f"[*] Bot {i + 1} module: {choice or 'None'}\n")
                self._refresh_bots()
        menu.configure(command=on_change)

    def _add_bot(self):
        token = self.token_input.get().strip()
        if not token:
            messagebox.showwarning("Error", "Token required")
            return
        bots = self.config.get("bots", [])
        if len(bots) >= 10:
            messagebox.showwarning("Limit", "Max 10 bots")
            return
        for b in bots:
            if b.get("token") == token:
                messagebox.showwarning("Duplicate", "Already added")
                return
        bots.append({"token": token, "name": "Validating...", "valid": False, "bot_id": None, "guilds": [], "assigned_module": ""})
        self.config["bots"] = bots
        self._save_config()
        self.token_input.delete(0, "end")
        self._refresh_bots()
        self._log(f"[+] Bot {len(bots)} added\n")
        self._validate_bot(len(bots) - 1)

    def _remove_bot(self, idx):
        bots = self.config.get("bots", [])
        if 0 <= idx < len(bots):
            bots.pop(idx)
            self.config["bots"] = bots
            self._save_config()
            self._refresh_bots()
            self._log("[-] Bot removed\n")

    def _validate_bot(self, idx):
        bots = self.config.get("bots", [])
        if idx >= len(bots):
            return
        token = bots[idx].get("token", "")
        if not token:
            return
        bots[idx]["name"] = "Validating..."
        self._refresh_bots()

        def run():
            try:
                import urllib.request
                req = urllib.request.Request("https://discord.com/api/v10/users/@me", headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot"})
                with urllib.request.urlopen(req, timeout=10) as r:
                    data = json.loads(r.read())
                bot_id = data["id"]
                bot_name = data["username"]
                greq = urllib.request.Request("https://discord.com/api/v10/users/@me/guilds", headers={"Authorization": f"Bot {token}", "User-Agent": "DiscordBot"})
                with urllib.request.urlopen(greq, timeout=10) as gr:
                    gdata = json.loads(gr.read())
                guilds = [{"id": g["id"], "name": g["name"]} for g in gdata]
                bots[idx]["name"] = bot_name
                bots[idx]["bot_id"] = bot_id
                bots[idx]["valid"] = True
                bots[idx]["guilds"] = guilds
                self.after(0, self._save_config)
                self.after(0, self._refresh_bots)
                self.after(0, lambda: self._log(f"[+] Validated: {bot_name} (ID: {bot_id}) - {len(guilds)} server(s)\n"))
                self.after(0, self._update_sn_status)
            except Exception as e:
                self.after(0, lambda: self._log(f"[-] Validation failed: {str(e)[:80]}\n"))
                bots[idx]["name"] = "Failed"
                bots[idx]["valid"] = False
                bots[idx]["guilds"] = []
                self.after(0, self._refresh_bots)
        threading.Thread(target=run, daemon=True).start()

    # ====================== SUPER NUKE TAB ======================
    def _build_super_nuke_tab(self, parent):
        df = ctk.CTkFrame(
            parent, fg_color=C["card"], corner_radius=12,
            border_width=1, border_color=C["red_lo"],
        )
        df.pack(fill="both", expand=True, padx=4, pady=4)

        c = ctk.CTkScrollableFrame(
            df, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["red"],
        )
        c.pack(fill="both", expand=True, padx=14, pady=12)

        hero = ctk.CTkFrame(c, fg_color="transparent")
        hero.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            hero, text="SUPER NUKE", text_color=C["red"],
            font=ui_font(26, "bold"), anchor="w", height=34,
        ).pack(anchor="w")
        ctk.CTkLabel(
            hero, text="Multi-bot channel saturation · 5+ bots in the same guild · coordinated ping wave",
            text_color=C["muted"], font=ui_font(9), anchor="w",
        ).pack(anchor="w")

        self.sn_status = ctk.CTkLabel(
            c, text="Click 'Check Bot Status' to verify bots",
            text_color=C["red"], font=ui_font(10, "bold"), anchor="w",
        )
        self.sn_status.pack(anchor="w", pady=(12, 10))

        conf = ctk.CTkFrame(
            c, fg_color=C["card_hi"], corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        conf.pack(fill="x", pady=(0, 12), ipady=4)

        rc = ctk.CTkFrame(conf, fg_color="transparent")
        rc.pack(fill="x", padx=12, pady=(10, 4))
        ctk.CTkLabel(
            rc, text="BOTS TO SPLIT ACROSS", text_color=C["dim"],
            font=ui_font(8, "bold"), width=170, anchor="w",
        ).pack(side="left")
        self.sn_count = ctk.CTkOptionMenu(
            rc, values=["5", "6", "7", "8", "9", "10"],
            fg_color=C["field"], button_color=C["red"], button_hover_color=C["red_hi"],
            dropdown_fg_color=C["card_hi"], dropdown_hover_color=C["line"],
            dropdown_text_color=C["text"], text_color=C["text"],
            width=70, height=28, corner_radius=6,
            font=mono_font(9, "bold"), dropdown_font=mono_font(9),
        )
        self.sn_count.set("5")
        self.sn_count.pack(side="left")

        dr = ctk.CTkFrame(conf, fg_color="transparent")
        dr.pack(fill="x", padx=12, pady=(4, 10))
        ctk.CTkLabel(
            dr, text="OPERATION LABEL", text_color=C["dim"],
            font=ui_font(8, "bold"), width=170, anchor="w",
        ).pack(side="left")
        self.sn_desc = ctk.CTkEntry(
            dr, placeholder_text="e.g. 50k ping attack",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=ui_font(9), height=30, corner_radius=6,
        )
        self.sn_desc.pack(side="left", fill="x", expand=True)

        # A duration turns the endless flood into a measured burst: the child
        # stops itself, logs its own ping total, and exits so the panel gets an
        # exit code. ∞ keeps the original run-until-killed behaviour.
        dur = ctk.CTkFrame(conf, fg_color="transparent")
        dur.pack(fill="x", padx=12, pady=(0, 10))
        ctk.CTkLabel(
            dur, text="BURST LENGTH", text_color=C["dim"],
            font=ui_font(8, "bold"), width=170, anchor="w",
        ).pack(side="left")
        self.sn_seconds = ctk.CTkOptionMenu(
            dur, values=["∞", "15s", "30s", "60s", "120s"],
            fg_color=C["field"], button_color=C["red"], button_hover_color=C["red_hi"],
            dropdown_fg_color=C["card_hi"], dropdown_hover_color=C["line"],
            dropdown_text_color=C["text"], text_color=C["text"],
            width=90, height=28, corner_radius=6,
            font=mono_font(9, "bold"), dropdown_font=mono_font(9),
        )
        self.sn_seconds.set("∞")
        self.sn_seconds.pack(side="left")
        ctk.CTkLabel(
            dur, text="0 = flood until stopped", text_color=C["dim"],
            font=ui_font(8), anchor="w",
        ).pack(side="left", padx=(10, 0))

        self._section_header(
            c, "message per bot", "Split on || for rotation. Each bot needs at least one.",
            accent=C["amber"], pady=(0, 6),
        )

        mf = ctk.CTkFrame(
            c, fg_color=C["card_hi"], corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        mf.pack(fill="x", pady=(0, 12))
        self.sn_msgs = []
        for i in range(10):
            r = ctk.CTkFrame(mf, fg_color="transparent")
            r.pack(fill="x", padx=10, pady=3)
            ctk.CTkLabel(
                r, text=f"B{i + 1}", width=26, text_color=C["dim"],
                font=mono_font(9, "bold"), anchor="w",
            ).pack(side="left", padx=(0, 8))
            e = ctk.CTkEntry(
                r, font=mono_font(9), placeholder_text=f"@everyone @here bot {i + 1}",
                fg_color=C["field"], border_color=C["line"], text_color=C["text"],
                placeholder_text_color=C["dim"], height=28, corner_radius=6,
            )
            e.pack(side="left", fill="x", expand=True)
            self.sn_msgs.append(e)

        ctk.CTkButton(
            c, text="CHECK BOT STATUS", command=self._update_sn_status,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["amber"],
            font=ui_font(10, "bold"), corner_radius=8, height=34,
            border_width=1, border_color=C["line"],
        ).pack(fill="x", pady=(0, 10))

        self.sn_btn = ctk.CTkButton(
            c, text="ACTIVATE SUPER NUKE", fg_color=C["red_lo"],
            hover_color=C["red"], text_color=C["white"],
            state="disabled", font=ui_font(15, "bold"), corner_radius=10,
            height=50, command=self._activate_sn,
        )
        self.sn_btn.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            c, text="250 channels · infinite spam · 50k+ pings",
            text_color=C["dim"], font=ui_font(9),
        ).pack()

    def _sn_seconds(self):
        """'∞' → 0 (flood until stopped); '30s' → 30."""
        raw = str(self.sn_seconds.get()).strip().lower().rstrip("s")
        if not raw or raw in ("∞", "inf", "0"):
            return 0
        try:
            return max(0, min(int(raw), 3600))
        except ValueError:
            return 0

    def _update_sn_status(self):
        """Check if Super Nuke requirements are met."""
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid") and b.get("guilds")]

        self._log(f"\n[SN] Checking Super Nuke requirements...\n")
        self._log(f"[SN] {len(valid)} bots with guild data\n")

        if len(valid) < 5:
            self.sn_status.configure(text=f"NEED 5+ BOTS IN SAME SERVER (have {len(valid)} validated)", text_color=C["red"])
            self.sn_btn.configure(state="disabled", fg_color=C["red_lo"])
            self._log(f"[SN] Need 5+ bots, only {len(valid)} available\n")
            return

        # Find common guilds
        common = None
        for b in valid:
            gids = {g["id"] for g in b.get("guilds", [])}
            self._log(f"[SN] {b['name']} guilds: {[g['name'] for g in b['guilds']]}\n")
            if common is None:
                common = gids
            else:
                common &= gids

        if common and len(common) > 0:
            gid = list(common)[0]
            gname = "Unknown"
            for b in valid:
                for g in b["guilds"]:
                    if g["id"] == gid:
                        gname = g["name"]
                        break
                if gname != "Unknown":
                    break
            self.sn_status.configure(text=f"READY · {len(valid)} bots in '{gname}'", text_color=C["mint"])
            self.sn_btn.configure(state="normal", fg_color=C["red"])
            self._log(f"[SN] All bots share server: {gname} ({gid}) - READY TO LAUNCH\n")
        else:
            self.sn_status.configure(text=f"{len(valid)} bots, but NO common server", text_color=C["red"])
            self.sn_btn.configure(state="disabled", fg_color=C["red_lo"])
            self._log(f"[SN] Bots are NOT in the same server\n")

    def _activate_sn(self):
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid") and b.get("guilds")]
        count = int(self.sn_count.get())

        if len(valid) < count:
            messagebox.showwarning("Not Enough", f"Need {count} bots, have {len(valid)}")
            return

        selected = valid[:count]

        for i, b in enumerate(selected):
            if not self.sn_msgs[i].get().strip():
                messagebox.showerror(f"Bot {i + 1}", f"Bot {i + 1} needs a message")
                return

        desc = self.sn_desc.get().strip() or "Super Nuke"
        script = os.path.join(self.active_functions_dir, "super_nuke.py")

        if not os.path.exists(script):
            messagebox.showerror("Missing", f"super_nuke.py not found in {self.active_functions_dir}")
            return

        if not messagebox.askyesno("CONFIRM", f"Super Nuke with {count} bots?\n{desc}"):
            return

        self._log(f"\nSUPER NUKE - {count} bots\n")
        self.status.configure(text=f"●  SN: {count} bots", text_color=C["red"])
        self._refresh_status_chips()

        def launch():
            for i, b in enumerate(selected):
                env = os.environ.copy()
                env["BOT_TOKEN"] = b["token"]
                env["BOT_INDEX"] = str(i)
                env["BOT_COUNT"] = str(count)
                env["BOT_MESSAGES"] = self.sn_msgs[i].get().strip()
                env["SN_CHANNELS"] = str(self._parse_cc())
                env["SN_SECONDS"] = str(self._sn_seconds())
                env["SN_CONCURRENCY"] = "24"
                env["SN_FLOOD_CONCURRENCY"] = "64"
                env["CONFIG_PATH"] = self.active_config_path
                env["ACTIVE_FUNCTIONS_DIR"] = self.active_functions_dir
                env["SERVER_ICON_PATH"] = self.config.get("server_icon_path", "")
                if getattr(sys, 'frozen', False):
                    process_cwd = sys._MEIPASS  # For PyInstaller, set CWD to the temporary extraction path
                    env["PYI_MEIPASS"] = sys._MEIPASS
                else:
                    process_cwd = self.active_functions_dir  # Use actual functions dir in dev mode
                self._log(f"[DEBUG] Launching SN bot {b['name']} with env: CONFIG_PATH={env.get('CONFIG_PATH')}, ACTIVE_FUNCTIONS_DIR={env.get('ACTIVE_FUNCTIONS_DIR')}, PYI_MEIPASS={env.get('PYI_MEIPASS')}, CWD={process_cwd}\n")
                p = subprocess.Popen([sys.executable, "-u", script], cwd=process_cwd,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     bufsize=0, encoding="utf-8", errors="replace", env=env)
                self.running_processes[f"SN-{b['name']}"] = p
                self.after(0, lambda n=b['name'], i=i: self._log(f"[SN-Bot{i + 1}] {n} launched\n"))
                self.after(0, self._refresh_status_chips)
                threading.Thread(target=self._reader, args=(f"SN-Bot{i + 1}", p), daemon=True).start()
                from time import sleep
                sleep(0.5)

        threading.Thread(target=launch, daemon=True).start()

    # ====================== OMEGA TAB ======================
    def _build_omega_tab(self, parent):
        frame = ctk.CTkFrame(
            parent, fg_color=C["card"], corner_radius=12,
            border_width=1, border_color=C["violet"],
        )
        frame.pack(fill="both", expand=True, padx=4, pady=4)
        s = ctk.CTkScrollableFrame(
            frame, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["violet"],
        )
        s.pack(fill="both", expand=True, padx=14, pady=12)

        hero = ctk.CTkFrame(s, fg_color="transparent")
        hero.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            hero, text="OMEGA", text_color=C["violet_hi"],
            font=ui_font(26, "bold"), anchor="w", height=34,
        ).pack(anchor="w")
        ctk.CTkLabel(
            hero, text="Full-spectrum takeover · 12-phase pipeline · bounded, 429-aware fan-out",
            text_color=C["muted"], font=ui_font(9), anchor="w",
        ).pack(anchor="w")

        self._section_header(
            s, "payload budgets", "Applied per guild, clamped in the module.",
            accent=C["violet"], pady=(12, 6),
        )

        tiles = ctk.CTkFrame(s, fg_color="transparent")
        tiles.pack(fill="x", pady=(0, 12))
        self.omega_channels = self._omega_int_field(tiles, 0, "channels", 250, "create budget")
        self.omega_msgs = self._omega_int_field(tiles, 1, "messages", 10, "per channel")
        self.omega_wh = self._omega_int_field(tiles, 2, "hook msgs", 30, "burst / webhook")
        self.omega_threads = self._omega_int_field(tiles, 3, "threads", 3, "per channel")
        self.omega_roles = self._omega_int_field(tiles, 4, "roles", 0, "admin to create")
        self.omega_whcount = self._omega_int_field(tiles, 5, "hook count", 5, "fleet total")

        self._section_header(
            s, "phases", "Order of execution. Ban before god so admin grants can't block bans.",
            accent=C["violet"], pady=(0, 6),
        )
        self.omega_vars = {}
        pf = ctk.CTkFrame(
            s, fg_color=C["card_hi"], corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        pf.pack(fill="x", pady=(0, 12))
        inner = ctk.CTkFrame(pf, fg_color="transparent")
        inner.pack(fill="x", padx=12, pady=10)
        for i, phase in enumerate(OMEGA_PHASES):
            var = ctk.BooleanVar(value=phase not in ("dm", "god"))
            self.omega_vars[phase] = var
            ctk.CTkCheckBox(
                inner, text=phase, variable=var, checkbox_width=18, checkbox_height=18,
                corner_radius=4, border_width=2, fg_color=C["violet"],
                hover_color=C["violet_hi"], border_color=C["line"],
                checkmark_color=C["white"], text_color=C["text"],
                font=mono_font(9), width=110,
            ).grid(row=i // 4, column=i % 4, sticky="w", padx=6, pady=4)

        self._section_header(
            s, "flags", "Gates and events.", accent=C["amber"], pady=(0, 6),
        )
        flags = [
            ("ban_members", "Mass ban", True),
            ("mass_dm", "Mass DM", False),
            ("god_role", "Give everyone admin", False),
            ("autonuke", "Autonuke on join/create", True),
            ("leave_after", "Leave when done", False),
        ]
        ff = ctk.CTkFrame(
            s, fg_color=C["card_hi"], corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        ff.pack(fill="x", pady=(0, 12))
        finner = ctk.CTkFrame(ff, fg_color="transparent")
        finner.pack(fill="x", padx=12, pady=10)
        for i, (key, label, default) in enumerate(flags):
            var = ctk.BooleanVar(value=default)
            self.omega_vars[key] = var
            ctk.CTkSwitch(
                finner, text=label, variable=var, onvalue=True, offvalue=False,
                switch_width=38, switch_height=18, button_length=14,
                progress_color=C["amber"], button_color="#cfd6e6",
                button_hover_color=C["white"], fg_color=C["line"],
                text_color=C["text"], font=ui_font(9),
            ).grid(row=i // 3, column=i % 3, sticky="w", padx=6, pady=6)

        ctk.CTkButton(
            s, text="LAUNCH OMEGA", command=self._launch_omega,
            fg_color=C["violet"], hover_color=C["violet_hi"],
            text_color=C["white"], font=ui_font(14, "bold"),
            corner_radius=10, height=46,
        ).pack(fill="x", pady=(0, 6))

        self.omega_status = ctk.CTkLabel(
            s, text="", text_color=C["violet_hi"], font=ui_font(9, "bold"), anchor="w",
        )
        self.omega_status.pack(anchor="w")

        ctk.CTkLabel(
            s, text="Runs with the first validated bot. Messages come from Config → Channel / DM / Webhook pools.",
            text_color=C["dim"], font=ui_font(9), anchor="w",
        ).pack(anchor="w", pady=(2, 0))

    def _launch_omega(self):
        if not self._save_config(quiet=True):
            return
        valid = [b for b in self.config.get("bots", []) if b.get("valid")]
        if not valid:
            messagebox.showwarning("No Bots", "Validate at least one bot first.")
            return
        script = os.path.join(self.active_functions_dir, "omega.py")
        if not os.path.exists(script):
            messagebox.showerror("Missing", f"omega.py not found in {self.active_functions_dir}")
            return
        bot = valid[0]
        env = os.environ.copy()
        env["BOT_TOKEN"] = bot["token"]
        env["NUKE_TOKEN"] = bot["token"]
        env["CONFIG_PATH"] = self.active_config_path
        env["ACTIVE_FUNCTIONS_DIR"] = self.active_functions_dir
        env["SERVER_ICON_PATH"] = self.config.get("server_icon_path", "")
        if getattr(sys, "frozen", False):
            process_cwd = sys._MEIPASS
            env["PYI_MEIPASS"] = sys._MEIPASS
        else:
            process_cwd = self.active_functions_dir
        proc = subprocess.Popen(
            [sys.executable, "-u", script],
            cwd=process_cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
            encoding="utf-8",
            errors="replace",
            env=env,
        )
        self.running_processes[f"OMEGA_{bot['name']}"] = proc
        self.omega_status.configure(text=f"Running with {bot['name']}", text_color=C["mint"])
        self.status.configure(text="●  OMEGA running", text_color=C["violet_hi"])
        self._log(f"\n[OMEGA] Launching with {bot['name']}\n")
        self._refresh_status_chips()
        threading.Thread(target=self._reader, args=("OMEGA", proc), daemon=True).start()

    def _omega_int_field(self, parent, row, label, default, hint):
        tile = ctk.CTkFrame(
            parent, fg_color=C["card_hi"], corner_radius=8,
            border_width=1, border_color=C["line_soft"],
        )
        tile.grid(row=0, column=row, sticky="ew", padx=(0, 8))
        parent.columnconfigure(row, weight=1)

        ctk.CTkLabel(
            tile, text=label.upper(), text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w", height=14,
        ).pack(anchor="w", padx=10, pady=(8, 0))
        ctk.CTkLabel(
            tile, text=hint, text_color=C["dim"], font=ui_font(8), anchor="w", height=13,
        ).pack(anchor="w", padx=10)

        entry = ctk.CTkEntry(
            tile, height=28, corner_radius=6,
            fg_color=C["field"], border_color=C["line"], text_color=C["violet_hi"],
            font=mono_font(12, "bold"), justify="left",
        )
        entry.insert(0, str(default))
        entry.pack(fill="x", padx=10, pady=(4, 10))
        return entry

    def _omega_refresh_ui(self):
        omega = self.config.get("omega", {})
        if not isinstance(omega, dict):
            omega = {}
        if not hasattr(self, "omega_channels"):
            return
        for entry, key, default in (
            (self.omega_channels, "channels", 250),
            (self.omega_msgs, "messages_per_channel", 10),
            (self.omega_wh, "webhook_messages_per_channel", 30),
            (self.omega_threads, "threads_per_channel", 3),
            (self.omega_roles, "roles_to_create", 0),
            (self.omega_whcount, "webhooks", 5),
        ):
            entry.delete(0, "end")
            entry.insert(0, str(omega.get(key, default)))
        phases = omega.get("phases")
        if not isinstance(phases, list):
            phases = list(OMEGA_PHASES)
        for phase in OMEGA_PHASES:
            if phase in self.omega_vars:
                self.omega_vars[phase].set(phase in phases)
        for key, default in (("ban_members", True), ("mass_dm", False),
                             ("god_role", False), ("autonuke", True),
                             ("leave_after", False)):
            if key in self.omega_vars:
                self.omega_vars[key].set(bool(omega.get(key, default)))

    def _omega_collect(self):
        def num(entry, default, low, high):
            try:
                return max(low, min(int(entry.get().strip()), high))
            except (ValueError, AttributeError):
                return default

        # Keys the form does not render (concurrency, anything a tool added)
        # survive a save; only the fields actually on screen are rewritten.
        block = dict(self.config.get("omega") or {}) if isinstance(self.config.get("omega"), dict) else {}
        block.update(
            {
                "channels": num(self.omega_channels, 250, 1, 500),
                "messages_per_channel": num(self.omega_msgs, 10, 1, 100),
                "webhook_messages_per_channel": num(self.omega_wh, 30, 1, 200),
                "webhooks": num(self.omega_whcount, 5, 0, 10),
                "threads_per_channel": num(self.omega_threads, 3, 0, 25),
                "roles_to_create": num(self.omega_roles, 0, 0, 50),
                "phases": [p for p in OMEGA_PHASES if p in self.omega_vars and self.omega_vars[p].get()],
                "ban_members": self.omega_vars["ban_members"].get(),
                "mass_dm": self.omega_vars["mass_dm"].get(),
                "god_role": self.omega_vars["god_role"].get(),
                "autonuke": self.omega_vars["autonuke"].get(),
                "leave_after": self.omega_vars["leave_after"].get(),
            }
        )
        return block

    # ====================== CONFIG TAB ======================
    def _build_config_tab(self, parent):
        s = ctk.CTkScrollableFrame(
            parent, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["red"],
        )
        s.pack(fill="both", expand=True, padx=4, pady=4)

        # --- paths ---
        paths = self._card(s)
        paths.pack(fill="x", pady=(0, 10))
        pin = ctk.CTkFrame(paths, fg_color="transparent")
        pin.pack(fill="x", padx=14, pady=12)

        self._section_header(
            pin, "paths", "Where the active config and module directory live.",
            pady=(0, 10),
        )

        ctk.CTkLabel(
            pin, text="ACTIVE CONFIG FILE", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        cp_frame = ctk.CTkFrame(pin, fg_color="transparent")
        cp_frame.pack(fill="x", pady=(3, 10))
        self.config_path_var = ctk.StringVar(value=self.active_config_path)
        self.config_path_entry = ctk.CTkEntry(
            cp_frame, textvariable=self.config_path_var, height=30,
            fg_color=C["field"], border_color=C["line"], text_color=C["muted"],
            font=mono_font(9), corner_radius=6,
        )
        self.config_path_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            cp_frame, text="Browse", command=self._browse_config_file,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["text"],
            font=ui_font(9), corner_radius=6, height=30, width=80,
            border_width=1, border_color=C["line"],
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            cp_frame, text="Load", command=self._load_config_from_ui_path,
            fg_color=C["red"], hover_color=C["red_hi"], text_color=C["white"],
            font=ui_font(9, "bold"), corner_radius=6, height=30, width=70,
        ).pack(side="left")

        ctk.CTkLabel(
            pin, text="MODULES FOLDER", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        mp_frame = ctk.CTkFrame(pin, fg_color="transparent")
        mp_frame.pack(fill="x", pady=(3, 0))
        self.modules_path_var = ctk.StringVar(value=self.active_functions_dir)
        self.modules_path_entry = ctk.CTkEntry(
            mp_frame, textvariable=self.modules_path_var, height=30,
            fg_color=C["field"], border_color=C["line"], text_color=C["muted"],
            font=mono_font(9), corner_radius=6,
        )
        self.modules_path_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            mp_frame, text="Browse", command=self._browse_modules_folder,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["text"],
            font=ui_font(9), corner_radius=6, height=30, width=80,
            border_width=1, border_color=C["line"],
        ).pack(side="left")

        # --- identity ---
        ident = self._card(s)
        ident.pack(fill="x", pady=(0, 10))
        iin = ctk.CTkFrame(ident, fg_color="transparent")
        iin.pack(fill="x", padx=14, pady=12)

        self._section_header(
            iin, "identity", "How the guild looks after the rebrand phase.",
            pady=(0, 10),
        )

        two = ctk.CTkFrame(iin, fg_color="transparent")
        two.pack(fill="x", pady=(0, 10))
        left = ctk.CTkFrame(two, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True, padx=(0, 8))
        right = ctk.CTkFrame(two, fg_color="transparent")
        right.pack(side="left", fill="x", expand=True, padx=(8, 0))

        ctk.CTkLabel(
            left, text="SERVER NAME", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.server_entry = ctk.CTkEntry(
            left, height=30, fg_color=C["field"], border_color=C["line"],
            text_color=C["text"], font=mono_font(10), corner_radius=6,
        )
        self.server_entry.pack(fill="x", pady=(3, 0))

        ctk.CTkLabel(
            right, text="CHANNEL NAME", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.chan_name = ctk.CTkEntry(
            right, height=30, fg_color=C["field"], border_color=C["line"],
            text_color=C["text"], font=mono_font(10), corner_radius=6,
        )
        self.chan_name.pack(fill="x", pady=(3, 0))

        ctk.CTkLabel(
            iin, text="SERVER ICON (optional)", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w", pady=(4, 0))
        ir = ctk.CTkFrame(iin, fg_color="transparent")
        ir.pack(fill="x", pady=(3, 10))
        self.icon_path = ctk.StringVar()
        self.icon_entry = ctk.CTkEntry(
            ir, textvariable=self.icon_path, height=30,
            fg_color=C["field"], border_color=C["line"], text_color=C["muted"],
            font=mono_font(9), corner_radius=6,
        )
        self.icon_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        ctk.CTkButton(
            ir, text="Browse", command=self._browse_icon,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["text"],
            font=ui_font(9), corner_radius=6, height=30, width=70,
            border_width=1, border_color=C["line"],
        ).pack(side="left", padx=(0, 6))
        ctk.CTkButton(
            ir, text="Clear", command=self._clear_icon,
            fg_color=C["red_tint"], hover_color=C["red_lo"], text_color=C["red"],
            font=ui_font(9), corner_radius=6, height=30, width=60,
        ).pack(side="left")

        self.icon_path_label = ctk.CTkLabel(
            ir, text="", font=ui_font(8), text_color=C["dim"],
        )
        self.icon_path_label.pack(side="left", padx=8)

        extra = ctk.CTkFrame(iin, fg_color="transparent")
        extra.pack(fill="x", pady=(0, 10))
        eleft = ctk.CTkFrame(extra, fg_color="transparent")
        eleft.pack(side="left", fill="x", expand=True, padx=(0, 8))
        eright = ctk.CTkFrame(extra, fg_color="transparent")
        eright.pack(side="left", fill="x", expand=True, padx=(8, 0))

        ctk.CTkLabel(
            eleft, text="SERVER DESCRIPTION", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.server_desc = ctk.CTkEntry(
            eleft, height=30, placeholder_text="shown on the server's about card",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=mono_font(10), corner_radius=6,
        )
        self.server_desc.pack(fill="x", pady=(3, 0))

        ctk.CTkLabel(
            eright, text="CHANNEL TOPIC", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.chan_topic = ctk.CTkEntry(
            eright, height=30, placeholder_text="topic for every created channel",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=mono_font(10), corner_radius=6,
        )
        self.chan_topic.pack(fill="x", pady=(3, 0))

        ctk.CTkLabel(
            iin, text="CHANNEL COUNT (max 500)", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.chan_count = ctk.CTkEntry(
            iin, width=110, height=30, fg_color=C["field"], border_color=C["line"],
            text_color=C["text"], font=mono_font(10), corner_radius=6,
        )
        self.chan_count.pack(anchor="w", pady=(3, 0))

        # --- message pools ---
        pools = self._card(s)
        pools.pack(fill="x", pady=(0, 10))
        qin = ctk.CTkFrame(pools, fg_color="transparent")
        qin.pack(fill="x", padx=14, pady=12)

        self._section_header(
            qin, "message pools", "One message per line. {rand}, {i} and {n} expand at send time.",
            accent=C["violet"], pady=(0, 10),
        )

        ctk.CTkLabel(
            qin, text="DM MESSAGES", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.dm_msgs = ctk.CTkTextbox(
            qin, height=74, wrap="word", font=mono_font(9),
            fg_color=C["field"], border_color=C["line"], border_width=1,
            text_color=C["text"], corner_radius=8,
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["violet"],
        )
        self.dm_msgs.pack(fill="x", pady=(3, 10))

        ctk.CTkLabel(
            qin, text="CHANNEL MESSAGES", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.ch_msgs = ctk.CTkTextbox(
            qin, height=74, wrap="word", font=mono_font(9),
            fg_color=C["field"], border_color=C["line"], border_width=1,
            text_color=C["text"], corner_radius=8,
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["violet"],
        )
        self.ch_msgs.pack(fill="x", pady=(3, 10))

        ctk.CTkLabel(
            qin, text="WEBHOOK MESSAGES", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.wh_msgs = ctk.CTkTextbox(
            qin, height=74, wrap="word", font=mono_font(9),
            fg_color=C["field"], border_color=C["line"], border_width=1,
            text_color=C["text"], corner_radius=8,
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["violet"],
        )
        self.wh_msgs.pack(fill="x", pady=(3, 10))

        ctk.CTkLabel(
            qin, text="WEBHOOK NAME", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(anchor="w")
        self.wh_name = ctk.CTkEntry(
            qin, height=30, fg_color=C["field"], border_color=C["line"],
            text_color=C["text"], font=mono_font(10), corner_radius=6,
        )
        self.wh_name.pack(fill="x", pady=(3, 0))

    def _refresh_config_tab_ui(self):
        """Refreshes the UI elements in the Config tab with current self.config values."""
        if hasattr(self, 'config_path_var'):
            self.config_path_var.set(self.active_config_path)
        if hasattr(self, 'modules_path_var'):
            self.modules_path_var.set(self.active_functions_dir)

        # Server Name
        self.server_entry.delete(0, "end")
        self.server_entry.insert(0, self.config.get("server_name", ""))

        # Server Icon Path
        icon_path_val = self.config.get("server_icon_path", "")
        self._log(f"[DEBUG] _refresh_config_tab_ui - icon_path_val from config: {icon_path_val}\n")
        self.icon_entry.delete(0, "end")  # Clear existing text
        self.icon_entry.insert(0, icon_path_val)  # Insert the new path
        self.icon_path.set(icon_path_val)
        self.icon_path_label.configure(text=os.path.basename(icon_path_val))

        # Channel Name
        self.chan_name.delete(0, "end")
        self.chan_name.insert(0, self.config.get("channel_name", ""))

        # Server description ("about") and the topic stamped on new channels
        self.server_desc.delete(0, "end")
        self.server_desc.insert(0, self.config.get("server_description", ""))
        self.chan_topic.delete(0, "end")
        self.chan_topic.insert(0, self.config.get("channel_topic", ""))

        # Channel Count
        self.chan_count.delete(0, "end")
        self.chan_count.insert(0, str(self.config.get("channel_count", 0)))

        # DM Messages
        self.dm_msgs.delete("1.0", "end")
        self.dm_msgs.insert("1.0", "\n".join(self.config.get("dm_messages", [])))

        # Channel Spam Messages
        self.ch_msgs.delete("1.0", "end")
        self.ch_msgs.insert("1.0", "\n".join(self.config.get("channel_messages", [])))

        # Webhook Messages
        self.wh_msgs.delete("1.0", "end")
        self.wh_msgs.insert("1.0", "\n".join(self.config.get("webhook_messages", [])))

        # Webhook Name
        self.wh_name.delete(0, "end")
        self.wh_name.insert(0, self.config.get("webhook_name", ""))

        # Omega block
        self._omega_refresh_ui()

    def _browse_icon(self):
        path = filedialog.askopenfilename(filetypes=[("Images", "*.png *.jpg *.jpeg *.gif")])
        if path:
            self.icon_path.set(path)
            self.icon_path_label.configure(text=os.path.basename(path))
            self._save_config(quiet=True)

    def _clear_icon(self):
        self.icon_path.set("")
        self.icon_path_label.configure(text="")
        self._save_config(quiet=True)

    # ====================== DEPLOY TAB ======================
    def _build_deploy_tab(self, parent):
        """The operator panel: pick a user session, pick a server, fill it with bots."""
        backend = deploy_backend()

        self._dp_images = {}
        self._dp_rows = {}
        self._dp_bot_vars = {}
        self._dp_state = {"accounts": {}, "bots": {}}
        self._dp_account_token = ""
        self._dp_guild_id = ""
        self._dp_loading = False
        self._dp_busy = False
        self._dp_proc = None
        self._dp_built = False
        self._dp_cache = {}
        self._dp_shown = None
        self._dp_version = 0
        self._dp_search_job = None
        self._dp_save_job = None
        self._dp_last_guild = {}
        self._dp_panel = backend.read_panel(self.active_config_path)
        self._dp_roster = backend.bot_roster(self.config)

        wrap = ctk.CTkFrame(parent, fg_color="transparent")
        wrap.pack(fill="both", expand=True, padx=2, pady=2)

        # ---------------- account switcher ----------------
        bar = self._card(wrap, fg=C["card"], border=C["line_soft"])
        bar.pack(fill="x", pady=(0, 8))
        bar_in = ctk.CTkFrame(bar, fg_color="transparent")
        bar_in.pack(fill="x", padx=10, pady=8)

        self.dp_account_box = ctk.CTkFrame(
            bar_in, fg_color=C["field"], corner_radius=8,
            border_width=1, border_color=C["line"],
        )
        self.dp_account_box.pack(side="left")
        self.dp_account_avatar = ctk.CTkLabel(
            self.dp_account_box, text="", width=26, height=26, fg_color="transparent",
        )
        self.dp_account_avatar.pack(side="left", padx=(8, 6), pady=4)

        acc_text = ctk.CTkFrame(self.dp_account_box, fg_color="transparent")
        acc_text.pack(side="left")
        self.dp_account_name = ctk.CTkLabel(
            acc_text, text="no account", text_color=C["text"],
            font=ui_font(10, "bold"), anchor="w", height=14,
        )
        self.dp_account_name.pack(anchor="w")
        self.dp_account_meta = ctk.CTkLabel(
            acc_text, text="operator · loading", text_color=C["dim"],
            font=mono_font(8), anchor="w", height=12,
        )
        self.dp_account_meta.pack(anchor="w")

        self.dp_account_caret = ctk.CTkLabel(
            self.dp_account_box, text="▾", text_color=C["muted"],
            font=ui_font(11, "bold"), width=18,
        )
        self.dp_account_caret.pack(side="left", padx=(0, 4))

        for widget in (
            self.dp_account_box, self.dp_account_avatar, acc_text,
            self.dp_account_name, self.dp_account_meta, self.dp_account_caret,
        ):
            widget.bind("<Button-1>", lambda _e: self._dp_account_menu())

        self.dp_token_entry = ctk.CTkEntry(
            bar_in, height=32, show="●",
            placeholder_text="paste a user token to add an account…",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=mono_font(9), corner_radius=8,
        )
        self.dp_token_entry.pack(side="left", fill="x", expand=True, padx=(10, 6))
        self.dp_token_entry.bind("<Return>", lambda _e: self._dp_add_token())

        ctk.CTkButton(
            bar_in, text="ADD", command=self._dp_add_token,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["cyan"],
            font=ui_font(9, "bold"), corner_radius=6, height=32, width=58,
            border_width=1, border_color=C["line"],
        ).pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            bar_in, text="RELOAD", command=self._dp_load,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["violet_hi"],
            font=ui_font(9, "bold"), corner_radius=6, height=32, width=70,
            border_width=1, border_color=C["line"],
        ).pack(side="left")

        # ---------------- toolbar ----------------
        tools = ctk.CTkFrame(wrap, fg_color="transparent")
        tools.pack(fill="x", pady=(0, 8))

        self.dp_search = ctk.CTkEntry(
            tools, height=30, width=230,
            placeholder_text="search servers…",
            fg_color=C["field"], border_color=C["line"], text_color=C["text"],
            placeholder_text_color=C["dim"], font=ui_font(9), corner_radius=6,
        )
        self.dp_search.pack(side="left")
        # No textvariable: CTkEntry drops its placeholder when one is attached,
        # and the debounce reads the widget directly anyway.
        self.dp_search.bind("<KeyRelease>", self._dp_on_search)

        ctk.CTkButton(
            tools, text="REFRESH", command=self._dp_load,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["muted"],
            font=ui_font(9, "bold"), corner_radius=6, height=30, width=84,
            border_width=1, border_color=C["line"],
        ).pack(side="left", padx=(8, 0))

        self.dp_dry = ctk.CTkSwitch(
            tools, text="dry run", switch_width=36, switch_height=17, button_length=13,
            progress_color=C["amber"], button_color="#cfd6e6", fg_color=C["line"],
            text_color=C["muted"], font=ui_font(9), command=self._dp_save_panel,
        )
        self.dp_dry.pack(side="left", padx=(14, 0))
        if self._dp_panel.get("dry_run"):
            self.dp_dry.select()

        self.dp_counts = ctk.CTkLabel(
            tools, text="", text_color=C["dim"], font=mono_font(8), anchor="e",
        )
        self.dp_counts.pack(side="right")

        # ---------------- split body ----------------
        body = ctk.CTkFrame(wrap, fg_color="transparent")
        body.pack(fill="both", expand=True)

        left = ctk.CTkFrame(body, fg_color="transparent")
        left.pack(side="left", fill="both", expand=True, padx=(0, 8))

        right = ctk.CTkFrame(body, fg_color="transparent", width=418)
        right.pack(side="left", fill="both")
        right.pack_propagate(False)

        # --- bot ticks ---
        bots_card = self._card(left)
        bots_card.pack(fill="x", pady=(0, 8))
        bots_in = ctk.CTkFrame(bots_card, fg_color="transparent")
        bots_in.pack(fill="x", padx=10, pady=8)

        bots_head = ctk.CTkFrame(bots_in, fg_color="transparent")
        bots_head.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(
            bots_head, text="BOTS TO DEPLOY", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            bots_head, text="untick a dead token — it stays in the fleet",
            text_color=C["dim"], font=ui_font(8), anchor="w",
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            bots_head, text="none", command=lambda: self._dp_tick_all(False),
            fg_color="transparent", hover_color=C["line"], text_color=C["muted"],
            font=ui_font(8), corner_radius=4, height=20, width=40,
        ).pack(side="right")
        ctk.CTkButton(
            bots_head, text="all", command=lambda: self._dp_tick_all(True),
            fg_color="transparent", hover_color=C["line"], text_color=C["muted"],
            font=ui_font(8), corner_radius=4, height=20, width=36,
        ).pack(side="right")

        self.dp_bot_row = ctk.CTkFrame(bots_in, fg_color="transparent")
        self.dp_bot_row.pack(fill="x")
        for column in range(3):
            self.dp_bot_row.columnconfigure(column, weight=1)

        # --- server list ---
        list_card = self._card(left)
        list_card.pack(fill="both", expand=True)
        list_head = ctk.CTkFrame(list_card, fg_color="transparent")
        list_head.pack(fill="x", padx=10, pady=(8, 4))
        ctk.CTkLabel(
            list_head, text="SERVERS", text_color=C["dim"],
            font=ui_font(8, "bold"), anchor="w",
        ).pack(side="left")
        self.dp_legend = ctk.CTkLabel(
            list_head, text="", text_color=C["dim"], font=mono_font(8), anchor="e",
        )
        self.dp_legend.pack(side="right")

        self.dp_list = ctk.CTkScrollableFrame(
            list_card, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["red"],
        )
        self.dp_list.pack(fill="both", expand=True, padx=6, pady=(0, 6))

        # --- action ---
        self.dp_action = ctk.CTkButton(
            right, text="select a server", command=self._dp_run_action,
            fg_color=C["card_hi"], hover_color=C["red"], text_color=C["dim"],
            text_color_disabled=C["dim"],
            font=ui_font(13, "bold"), corner_radius=9, height=44, state="disabled",
        )
        self.dp_action.pack(fill="x", pady=(0, 8))

        # --- log ---
        log_card = ctk.CTkFrame(
            right, fg_color="#05070a", corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        log_card.pack(fill="both", expand=True)

        strip = ctk.CTkFrame(log_card, height=24, fg_color=C["card"], corner_radius=10)
        strip.pack(fill="x", padx=1, pady=(1, 0))
        strip.pack_propagate(False)
        for dot_color in (C["red"], C["amber"], C["mint"]):
            ctk.CTkLabel(
                strip, text="●", text_color=dot_color, font=ui_font(9), width=13,
            ).pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            strip, text="deploy — grant log", text_color=C["dim"],
            font=mono_font(8), anchor="w",
        ).pack(side="left", padx=(8, 0))

        # Live throughput of the child process, read off its own stdout. The
        # omega reporter prints "msg/s" and "ping/s" every few seconds; this is
        # the same number the operator watches Discord's ping counter for.
        self.dp_rate = ctk.CTkLabel(
            strip, text="", text_color=C["mint"], font=mono_font(8), anchor="e",
        )
        self.dp_rate.pack(side="right", padx=(0, 8))

        self.dp_log_box = ctk.CTkTextbox(
            log_card, fg_color="#05070a", text_color=C["mint"], font=mono_font(9),
            state="disabled", corner_radius=0, border_width=0, wrap="word",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["mint"],
        )
        self.dp_log_box.pack(fill="both", expand=True, padx=1, pady=(0, 4))

        # --- nuke ---
        nuke_row = ctk.CTkFrame(right, fg_color="transparent")
        nuke_row.pack(fill="x", pady=(8, 0))

        self.dp_nuke_all = ctk.CTkSwitch(
            nuke_row, text="nuke all", switch_width=36, switch_height=17, button_length=13,
            progress_color=C["red"], button_color="#cfd6e6", fg_color=C["line"],
            text_color=C["muted"], font=ui_font(9), command=self._dp_save_panel,
        )
        self.dp_nuke_all.pack(side="left")
        if self._dp_panel.get("nuke_all"):
            self.dp_nuke_all.select()

        # Armed = the run does not stop when the pipeline finishes: the button
        # launches tools/autopilot.py, which nukes, reads the guild back from
        # Discord's side, heals what did not land, and goes again on a timer.
        self.dp_auto = ctk.CTkSwitch(
            nuke_row, text="autopilot", switch_width=36, switch_height=17, button_length=13,
            progress_color=C["mint"], button_color="#cfd6e6", fg_color=C["line"],
            text_color=C["muted"], font=ui_font(9), command=self._dp_save_panel,
        )
        self.dp_auto.pack(side="left", padx=(12, 0))
        if self._dp_panel.get("auto"):
            self.dp_auto.select()

        self.dp_nuke_btn = ctk.CTkButton(
            nuke_row, text="NUKE", command=self._dp_nuke,
            fg_color=C["red"], hover_color=C["red_hi"], text_color=C["white"],
            font=ui_font(12, "bold"), corner_radius=8, height=36, width=150,
        )
        self.dp_nuke_btn.pack(side="right")

        self._dp_render_bots()
        self._dp_render_account()
        self._dp_log("[deploy] panel ready — loading accounts…")
        self._dp_built = True

        # Kick the first hydrate after the widgets exist so callbacks can paint.
        self.after(120, self._dp_load)

    # -- backend bridge ----------------------------------------------------
    def _dp_load(self):
        """Hydrate every token once. One network pass, then repaint from memory."""
        backend = deploy_backend()
        if self._dp_loading:
            return
        self._dp_loading = True
        self.dp_counts.configure(text="loading…", text_color=C["amber"])

        def worker():
            try:
                state = asyncio.run(backend.hydrate(self.config, self.active_config_path))
                error = ""
            except Exception as exc:  # never let the panel die on a bad token
                state, error = None, f"{type(exc).__name__}: {exc}"[:200]
            self.after(0, lambda: self._dp_apply(state, error))

        threading.Thread(target=worker, daemon=True).start()

    def _dp_apply(self, state, error):
        backend = deploy_backend()
        self._dp_loading = False
        if state is None:
            self.dp_counts.configure(text="load failed", text_color=C["red"])
            self._dp_log(f"[deploy] load failed: {error}")
            return

        self._dp_state = state
        accounts = state.get("accounts") or {}
        self._dp_roster = backend.bot_roster(self.config)
        self._dp_panel = backend.read_panel(self.active_config_path)

        token = self._dp_account_token or self._dp_panel.get("account") or ""
        if token not in accounts:
            token = next((t for t, r in accounts.items() if r.get("ok")), "")
        if not token and accounts:
            token = next(iter(accounts))
        self._dp_account_token = token

        self._dp_guild_id = self._dp_valid_guild(token, self._dp_panel.get("last_guild") or "")
        if token:
            self._dp_last_guild[token] = self._dp_guild_id
        self._dp_version += 1
        self._dp_render_bots()
        self._dp_render_account()
        self._dp_render_servers()
        self._dp_update_action()

        live = sum(1 for r in (state.get("bots") or {}).values() if r.get("ok"))
        self._dp_log(
            f"[deploy] {len(accounts)} account(s), {live}/{len(self._dp_roster)} bots alive"
        )
        for record in (state.get("bots") or {}).values():
            if not record.get("ok"):
                self._dp_log(f"[deploy] {record.get('name', '?')}: {record.get('error') or 'dead'}")
        self._dp_save_panel()

    # -- account switcher --------------------------------------------------
    def _dp_account_menu(self):
        accounts = self._dp_state.get("accounts") or {}
        menu = Menu(
            self, tearoff=0, bg=C["card_hi"], fg=C["text"], bd=0,
            activebackground=C["red"], activeforeground=C["white"],
            font=("Segoe UI", 9),
        )
        if not accounts:
            menu.add_command(label="no accounts loaded", state="disabled")
        for token, record in accounts.items():
            label = record.get("label") or "account"
            guilds = len(record.get("manageable") or [])
            mark = "● " if token == self._dp_account_token else "   "
            suffix = f"   {guilds} servers" if record.get("ok") else "   dead"
            menu.add_command(
                label=f"{mark}{label}{suffix}",
                command=lambda t=token: self._dp_select_account(t),
            )
        try:
            menu.tk_popup(
                self.dp_account_box.winfo_rootx(),
                self.dp_account_box.winfo_rooty() + self.dp_account_box.winfo_height(),
            )
        finally:
            menu.grab_release()

    def _dp_select_account(self, token):
        if token == self._dp_account_token:
            return
        if self._dp_account_token:
            self._dp_last_guild[self._dp_account_token] = self._dp_guild_id
        self._dp_account_token = token
        # Zero fetches here: the guild list and every dot are already in memory.
        self._dp_guild_id = self._dp_valid_guild(
            token, self._dp_last_guild.get(token, "")
        )
        self._dp_render_account()
        self._dp_render_servers()
        self._dp_update_action()
        self._dp_save_panel()
        record = (self._dp_state.get("accounts") or {}).get(token) or {}
        self._dp_log(f"[deploy] switched to {record.get('label') or 'account'}")

    def _dp_valid_guild(self, token, gid):
        """A remembered guild is only restorable if this account can still manage it."""
        if not gid:
            return ""
        account = (self._dp_state.get("accounts") or {}).get(token) or {}
        for guild in account.get("manageable") or []:
            if str(guild.get("id")) == gid:
                return gid
        return ""

    def _dp_render_account(self):
        accounts = self._dp_state.get("accounts") or {}
        record = accounts.get(self._dp_account_token)
        if not record:
            self.dp_account_name.configure(text="no account")
            self.dp_account_meta.configure(text="paste a token to begin", text_color=C["dim"])
            self.dp_account_avatar.configure(image=None, text="◆", text_color=C["dim"])
            return
        avatar = self._dp_image(
            f"u{record.get('me', {}).get('id')}", backend_avatar(record), (24, 24), round_=True
        )
        self.dp_account_avatar.configure(
            image=avatar, text="" if avatar else "◆",
            text_color=C["dim"], width=24, height=24,
        )
        name = record.get("label") or "account"
        self.dp_account_name.configure(text=name[:28])
        if record.get("ok"):
            servers = len(record.get("manageable") or [])
            self.dp_account_meta.configure(
                text=f"operator · {servers} servers · {record.get('source', '')}",
                text_color=C["mint"],
            )
        else:
            self.dp_account_meta.configure(
                text=f"dead · {(record.get('error') or '')[:34]}", text_color=C["red"],
            )

    def _dp_add_token(self):
        token = self.dp_token_entry.get().strip()
        if not token:
            self._dp_log("[deploy] paste a token first")
            return
        for prefix in ("Bot ", "Bearer "):
            if token.startswith(prefix):
                token = token[len(prefix):].strip()
        if token in (self._dp_state.get("accounts") or {}):
            self.dp_token_entry.delete(0, "end")
            self._dp_select_account(token)
            return

        backend = deploy_backend()
        self._dp_log("[deploy] probing pasted token…")

        def worker():
            try:
                record = asyncio.run(backend.probe_account(token))
            except Exception as exc:
                record = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:160]}
            self.after(0, lambda: self._dp_token_added(token, record))

        threading.Thread(target=worker, daemon=True).start()

    def _dp_token_added(self, token, record):
        if not record.get("ok"):
            self._dp_log(f"[deploy] token rejected: {record.get('error') or 'invalid'}")
            return
        self.dp_token_entry.delete(0, "end")
        self._dp_state["accounts"][token] = record

        panel = self.config.setdefault("panel", {})
        saved = panel.setdefault("tokens", [])
        if isinstance(saved, list) and not any(
            isinstance(e, dict) and e.get("token") == token for e in saved
        ):
            saved.append({"token": token, "name": record.get("label") or "pasted"})
        self._save_config(quiet=True)

        self._dp_log(f"[deploy] added {record.get('label')} · {len(record.get('manageable') or [])} servers")
        self._dp_select_account(token)
        self._dp_render_account()
    # -- bot ticks ---------------------------------------------------------
    def _dp_render_bots(self):
        for widget in self.dp_bot_row.winfo_children():
            widget.destroy()

        stored = self._dp_panel.get("selected") or []
        keys = [bot["key"] for bot in self._dp_roster]
        default_on = {k for k in keys if k in stored} if stored else set(keys)
        bots_state = self._dp_state.get("bots") or {}

        for index, bot in enumerate(self._dp_roster):
            record = bots_state.get(bot["key"]) or {}
            dead = bool(record) and not record.get("ok")
            var = self._dp_bot_vars.get(bot["key"])
            if var is None:
                var = ctk.BooleanVar(value=bot["key"] in default_on)
                var.trace_add("write", lambda *_a: self._dp_on_tick())
                self._dp_bot_vars[bot["key"]] = var
            elif not self._dp_state.get("accounts") and bot["key"] in default_on:
                var.set(True)

            chip = ctk.CTkFrame(
                self.dp_bot_row, fg_color=C["field"], corner_radius=6,
                border_width=1, border_color=C["red_lo"] if dead else C["line"],
            )
            chip.grid(row=index // 3, column=index % 3, sticky="ew", padx=(0, 6), pady=3)

            ctk.CTkCheckBox(
                chip, text="", variable=var, width=16,
                checkbox_width=15, checkbox_height=15, corner_radius=4,
                border_width=2, fg_color=C["red"], hover_color=C["red_hi"],
                border_color=C["line"], checkmark_color=C["white"],
            ).pack(side="left", padx=(6, 2), pady=4)

            me = record.get("me") or {}
            avatar = self._dp_image(f"u{me.get('id')}", backend_avatar(record), (16, 16), round_=True)
            ctk.CTkLabel(
                chip, text="" if avatar else "◆", image=avatar,
                text_color=C["dim"], width=16, height=16,
            ).pack(side="left", padx=(0, 5))

            ctk.CTkLabel(
                chip, text=(bot["name"] or bot["key"])[:22],
                text_color=C["red"] if dead else C["text"],
                font=ui_font(9), anchor="w",
            ).pack(side="left", padx=(0, 8))

    def _dp_tick_all(self, state):
        for var in self._dp_bot_vars.values():
            var.set(bool(state))

    def _dp_on_tick(self):
        self._dp_update_action()
        self._dp_save_panel()

    def _dp_selected_keys(self):
        return [key for key, var in self._dp_bot_vars.items() if var.get()]

    # -- server list -------------------------------------------------------
    def _dp_on_search(self, *_args):
        """Debounce: each keystroke would otherwise rebuild every row."""
        if self._dp_search_job is not None:
            try:
                self.after_cancel(self._dp_search_job)
            except Exception:
                pass
        self._dp_search_job = self.after(200, self._dp_render_servers)

    def _dp_show(self, entry):
        frame = entry["frame"]
        if self._dp_shown is not frame:
            if self._dp_shown is not None:
                try:
                    self._dp_shown.pack_forget()
                except Exception:
                    pass
            frame.pack(fill="both", expand=True)
            self._dp_shown = frame
        self._dp_rows = entry["rows"]

    def _dp_counts_text(self, guilds, bots_state, total):
        full = sum(
            1 for guild in guilds
            if total and deploy_backend().present_count(
                self._dp_roster, bots_state, str(guild.get("id"))
            ) == total
        )
        self.dp_counts.configure(
            text=f"{len(guilds)} shown · {full} full · {total} bots",
            text_color=C["muted"],
        )
        self.dp_legend.configure(text=" ● in   ○ missing   · dead", text_color=C["dim"])

    def _dp_render_servers(self, force=False):
        """Paint the list. Cached per account — switching is a pack, not a build."""
        if not hasattr(self, "dp_list"):
            return
        self._dp_search_job = None
        backend = deploy_backend()

        account = (self._dp_state.get("accounts") or {}).get(self._dp_account_token) or {}
        all_guilds = list(account.get("manageable") or [])
        query = (self.dp_search.get() or "").strip().lower()
        bots_state = self._dp_state.get("bots") or {}
        total = len(self._dp_roster)

        signature = (query, self._dp_version)
        cached = self._dp_cache.get(self._dp_account_token)

        if cached and cached["sig"] == signature and not force:
            self._dp_show(cached)
            guilds = cached["guilds"]
            self._dp_counts_text(guilds, bots_state, total)
            return

        guilds = all_guilds
        if query:
            guilds = [
                g for g in guilds
                if query in (g.get("name") or "").lower() or query in str(g.get("id"))
            ]
        guilds = sorted(guilds, key=lambda g: (g.get("name") or "").lower())

        frame = ctk.CTkFrame(self.dp_list, fg_color="transparent")
        rows = {}
        self._dp_rows = rows

        if not all_guilds:
            reason = (
                "account is dead — paste a fresh token"
                if account and not account.get("ok")
                else "no servers with Manage Server for this account"
            )
            ctk.CTkLabel(
                frame, text=reason, text_color=C["dim"], font=ui_font(10),
            ).pack(pady=30)
        elif not guilds:
            ctk.CTkLabel(
                frame, text="nothing matches that search",
                text_color=C["dim"], font=ui_font(10),
            ).pack(pady=30)
        else:
            for guild in guilds:
                self._dp_row(frame, guild)

        entry = {
            "frame": frame,
            "sig": signature,
            "rows": rows,
            "guilds": guilds,
        }
        previous = self._dp_cache.get(self._dp_account_token)
        self._dp_cache[self._dp_account_token] = entry
        self._dp_show(entry)
        if previous is not None:
            try:
                previous["frame"].destroy()
            except Exception:
                pass
        self._dp_counts_text(guilds, bots_state, total)

    def _dp_dot(self, bots_state, key, gid):
        """(glyph, colour) for one bot in one server.

        Three states, not two: in, alive-but-missing, and dead token. A dead
        token's last known guild list is stale, so it renders dim rather than
        claiming a green dot the bot may no longer hold.
        """
        record = bots_state.get(key) or {}
        if record and not record.get("ok"):
            return "·", C["red_lo"]
        if gid in (record.get("guild_ids") or set()):
            return "●", C["mint"]
        return "○", C["dim"]

    def _dp_row(self, parent, guild):
        backend = deploy_backend()
        gid = str(guild.get("id"))
        bots_state = self._dp_state.get("bots") or {}
        total = len(self._dp_roster)

        row = ctk.CTkFrame(
            parent,
            fg_color=C["card_hi"] if gid == self._dp_guild_id else C["card"],
            corner_radius=8, border_width=1,
            border_color=C["red"] if gid == self._dp_guild_id else C["line_soft"],
        )
        row.pack(fill="x", pady=3)

        inner = ctk.CTkFrame(row, fg_color="transparent")
        inner.pack(fill="x", padx=9, pady=7)

        icon = self._dp_image(
            f"g{gid}", backend.guild_icon_file(guild), (24, 24), round_=True
        )
        ctk.CTkLabel(
            inner, text="" if icon else "◆", image=icon,
            text_color=C["dim"], width=24, height=24,
        ).pack(side="left", padx=(0, 9))

        meta = ctk.CTkFrame(inner, fg_color="transparent")
        meta.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(
            meta, text=(guild.get("name") or gid)[:34], text_color=C["text"],
            font=ui_font(10, "bold"), anchor="w", height=14,
        ).pack(anchor="w")
        members = guild.get("approximate_member_count")
        sub = f"{members:,} members" if isinstance(members, int) else "member count hidden"
        ctk.CTkLabel(
            meta, text=f"{sub} · {gid}", text_color=C["dim"],
            font=mono_font(8), anchor="w", height=12,
        ).pack(anchor="w")

        inside_count = backend.present_count(self._dp_roster, bots_state, gid)
        count = ctk.CTkLabel(
            inner, text=f"{inside_count}/{total} in",
            text_color=C["mint"] if inside_count == total else C["muted"],
            font=mono_font(8, "bold"), anchor="e", width=40,
        )
        count.pack(side="right", padx=(8, 0))

        dots = {}
        for bot in reversed(self._dp_roster):
            key = bot["key"]
            glyph, colour = self._dp_dot(bots_state, key, gid)
            label = ctk.CTkLabel(
                inner, text=glyph, text_color=colour,
                font=ui_font(11), width=13,
            )
            label.pack(side="right")
            dots[key] = label

        record = {"row": row, "dots": dots, "count": count, "gid": gid}
        self._dp_rows[gid] = record
        self._dp_bind(row, gid)

    def _dp_patch_row(self, record):
        """Repaint one row in place. Cheaper than rebuilding the frame."""
        gid = record["gid"]
        bots_state = self._dp_state.get("bots") or {}
        for key, label in record["dots"].items():
            glyph, colour = self._dp_dot(bots_state, key, gid)
            label.configure(text=glyph, text_color=colour)
        inside_count = deploy_backend().present_count(self._dp_roster, bots_state, gid)
        total = len(self._dp_roster) or 1
        record["count"].configure(
            text=f"{inside_count}/{total} in",
            text_color=C["mint"] if inside_count == total else C["muted"],
        )
        selected = gid == self._dp_guild_id
        record["row"].configure(
            fg_color=C["card_hi"] if selected else C["card"],
            border_color=C["red"] if selected else C["line_soft"],
        )

    def _dp_patch_rows(self):
        for record in list(self._dp_rows.values()):
            try:
                self._dp_patch_row(record)
            except Exception:
                pass

    def _dp_bind(self, widget, gid):
        widget.bind("<Button-1>", lambda _e, g=gid: self._dp_select_guild(g))
        for child in widget.winfo_children():
            self._dp_bind(child, gid)

    def _dp_select_guild(self, gid):
        if gid == self._dp_guild_id:
            return
        self._dp_guild_id = gid
        if self._dp_account_token:
            self._dp_last_guild[self._dp_account_token] = gid
        self._dp_patch_rows()
        self._dp_update_action()
        self._dp_save_panel()

    # -- action ------------------------------------------------------------
    def _dp_action_style(self, enabled, text):
        if enabled:
            self.dp_action.configure(
                text=text, state="normal", fg_color=C["red"], text_color=C["white"],
            )
        else:
            self.dp_action.configure(
                text=text, state="disabled", fg_color=C["card_hi"], text_color=C["dim"],
            )

    def _dp_update_action(self):
        backend = deploy_backend()
        if not hasattr(self, "dp_action"):
            return
        roster = self._dp_roster
        bots_state = self._dp_state.get("bots") or {}
        selected = self._dp_selected_keys()
        gid = self._dp_guild_id

        if not gid:
            self._dp_action_style(False, "select a server")
            return
        if not selected:
            self._dp_action_style(False, "no bots ticked")
            return

        missing = backend.missing_bots(roster, bots_state, gid, selected)
        if not missing:
            self._dp_action_style(False, f"all {len(selected)} present")
            return
        self._dp_action_style(True, f"add {len(missing)} missing")

    def _dp_run_action(self):
        backend = deploy_backend()
        if self._dp_busy:
            return
        gid = self._dp_guild_id
        token = self._dp_account_token
        if not gid or not token:
            return

        selected = self._dp_selected_keys()
        missing = backend.missing_bots(
            self._dp_roster, self._dp_state.get("bots") or {}, gid, selected
        )
        if not missing:
            self._dp_log("[deploy] nothing missing on that server")
            return

        guild = self._dp_guild(gid)
        name = (guild or {}).get("name") or gid

        if self.dp_dry.get():
            self._dp_log(f"[deploy] dry run · {name}")
            for bot in missing:
                self._dp_log(f"  would grant {bot['name']}  app={bot['app_id'] or '?'}")
            self._dp_log(f"  {len(missing)} bot(s), no requests sent")
            return

        self._dp_busy = True
        self.dp_action.configure(
            text="granting…", state="disabled",
            fg_color=C["red_lo"], text_color=C["amber"],
        )
        self._dp_log(f"[deploy] {name} · granting {len(missing)} bot(s)")

        def on_event(record):
            self.after(0, lambda r=dict(record): self._dp_log(
                f"  {r['status']:<9} {r['name']}  {r['ms']}ms  {r['detail']}"[:150]
            ))

        def worker():
            try:
                result = asyncio.run(
                    backend.grant_missing(token, gid, missing, on_event)
                )
            except Exception as exc:
                result = {
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}"[:200],
                    "outcomes": [],
                    "present": {},
                }
            self.after(0, lambda: self._dp_grant_done(gid, missing, result))

        threading.Thread(target=worker, daemon=True).start()

    def _dp_grant_done(self, gid, granted, result):
        self._dp_busy = False
        if not result.get("ok"):
            self._dp_log(f"[deploy] FAILED: {result.get('error') or 'unknown'}")
        else:
            present = result.get("present") or {}
            bots_state = self._dp_state.setdefault("bots", {})
            for bot in granted:
                inside = bool(present.get(bot["name"]))
                record = bots_state.get(bot["key"])
                if record is not None:
                    ids = set(record.get("guild_ids") or set())
                    if inside:
                        ids.add(gid)
                    else:
                        ids.discard(gid)
                    record["guild_ids"] = ids
            landed = sum(1 for bot in granted if present.get(bot["name"]))
            self._dp_log(f"[deploy] {landed}/{len(granted)} confirmed in {self._dp_guild_name(gid)}")

        self._dp_version += 1
        self._dp_patch_rows()
        entry = self._dp_cache.get(self._dp_account_token)
        if entry:
            self._dp_counts_text(
                entry["guilds"], self._dp_state.get("bots") or {}, len(self._dp_roster)
            )
        self._dp_update_action()
        self._dp_save_panel()

    def _dp_guild(self, gid):
        accounts = self._dp_state.get("accounts") or {}
        account = accounts.get(self._dp_account_token) or {}
        for guild in account.get("manageable") or []:
            if str(guild.get("id")) == gid:
                return guild
        return None

    def _dp_guild_name(self, gid):
        guild = self._dp_guild(gid)
        return (guild or {}).get("name") or gid

    # -- nuke --------------------------------------------------------------
    def _dp_nuke(self):
        backend = deploy_backend()
        auto = bool(self.dp_auto.get())
        scope_all = bool(self.dp_nuke_all.get())
        gid = "" if scope_all else self._dp_guild_id
        if not scope_all and not gid:
            self._dp_log("[nuke] pick a server first, or flip NUKE ALL")
            return
        if self._dp_proc is not None and self._dp_proc.poll() is None:
            self._dp_log("[nuke] already running")
            return

        selected = [k for k in self._dp_selected_keys()]
        if not selected:
            self._dp_log("[nuke] tick at least one bot")
            return

        scope = "every server the fleet is in" if scope_all else self._dp_guild_name(gid)
        what = (
            "autopilot: nuke → verify → heal → repeat until stopped"
            if auto else
            "the full pipeline"
        )
        if not messagebox.askyesno(
            "NUKE",
            f"Run {what} on {scope}?\n\n"
            f"{len(selected)} bot(s): {', '.join(selected)}\n"
            "rebrand · purge · create · flood · webhooks · threads · ban · dm",
        ):
            return

        if auto:
            script = os.path.join(TOOLS_DIR, "autopilot.py")
            if not os.path.isfile(script):
                self._dp_log(f"[nuke] missing {script}")
                return
            try:
                cmd, env = self._dp_auto_cmd(selected, gid)
            except OSError as exc:
                self._dp_log(f"[nuke] autopilot config failed: {exc}")
                return
        else:
            script = os.path.join(TOOLS_DIR, "nuke_fleet.py")
            if not os.path.isfile(script):
                self._dp_log(f"[nuke] missing {script}")
                return
            cmd, env = self._dp_nuke_cmd(script, gid, selected)

        self._dp_log(
            f"[nuke] {'autopilot' if auto else 'run'} · {scope} · {len(selected)} bot(s)"
        )
        try:
            proc = subprocess.Popen(
                cmd, cwd=os.getcwd(),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                bufsize=0, encoding="utf-8", errors="replace", env=env,
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
            )
        except OSError as exc:
            self._dp_log(f"[nuke] launch failed: {exc}")
            return

        self._dp_proc = proc
        self._dp_auto_run = auto
        self.running_processes["DEPLOY-NUKE"] = proc
        # Fresh run, fresh totals: the chip is per-run, not lifetime.
        self._dp_totals = {}
        self._dp_rates = {}
        if getattr(self, "dp_rate", None) is not None:
            self.dp_rate.configure(text="starting…", text_color=C["mint"])
        # The button stays live so the same control that started the loop can
        # stop it — an autonomous run with no brake is a runaway.
        self.dp_nuke_btn.configure(
            text="STOP", state="normal", fg_color=C["red_lo"],
            command=self._dp_stop,
        )
        self._refresh_status_chips()
        threading.Thread(target=self._dp_reader, args=(proc,), daemon=True).start()

    def _dp_stop(self):
        proc = self._dp_proc
        if proc is None or proc.poll() is not None:
            return
        self._dp_log("[nuke] stop requested — killing the process tree")
        self._kill_tree(proc)

    def _dp_auto_cmd(self, selected, gid):
        """argv for tools/autopilot.py plus the filtered config it runs from.

        autopilot re-reads the config on every cycle and hands a copy to both
        the fleet and the verifier, so the bot selection has to be in the file
        it reads — argv only carries the loop's budget and its expectations.
        """
        env = os.environ.copy()
        env["CONFIG_PATH"] = self.active_config_path
        env["PYTHONIOENCODING"] = "utf-8"

        wanted = set(selected)
        cfg = json.loads(json.dumps(self.config))
        # Roster keys are positional (b1 = first entry), so the filter has to
        # use the index, not a "key" field the config does not store.
        cfg["bots"] = [
            bot for index, bot in enumerate(cfg.get("bots") or [])
            if f"b{index + 1}" in wanted
        ]
        path = os.path.join(tempfile.gettempdir(), "nukecord_autopilot_cfg.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle, indent=2)

        omega = cfg.get("omega") or {}
        channels = int(omega.get("channels") or 120)
        # Test hook: the smoke test bounds the loop to one cycle so a headless
        # run terminates; production leaves both at the autonomous defaults.
        cycles = os.environ.get("NUKECORD_AUTOPILOT_CYCLES", "0")
        interval = os.environ.get("NUKECORD_AUTOPILOT_INTERVAL", "120")
        cmd = [
            sys.executable, "-u", os.path.join(TOOLS_DIR, "autopilot.py"),
            "--config", path,
            "--cycles", cycles,
            "--interval", interval,
            "--channels", str(channels),
            "--messages", str(omega.get("messages_per_channel") or 6),
            "--flood-concurrency", str(omega.get("flood_concurrency") or 64),
            "--expect-channels", str(channels),
        ]
        if gid:
            cmd += ["--guilds", gid]
        if cfg.get("server_name"):
            cmd += ["--expect-name", str(cfg["server_name"])]
        if cfg.get("server_description"):
            cmd += ["--expect-description", str(cfg["server_description"])]
        if cfg.get("channel_topic"):
            cmd.append("--expect-topics")
        icon = cfg.get("server_icon_path") or ""
        if icon and os.path.isfile(str(icon)):
            cmd.append("--expect-icon")
        return cmd, env

    def _dp_nuke_cmd(self, script, gid, selected):
        """The exact argv for a fleet run. Split out so it can be asserted."""
        env = os.environ.copy()
        env["CONFIG_PATH"] = self.active_config_path
        env["PYTHONIOENCODING"] = "utf-8"
        cmd = [sys.executable, "-u", script, "--bots", ",".join(selected)]
        if gid:
            cmd += ["--guilds", gid]
        if self.active_config_path:
            cmd += ["--config", self.active_config_path]
        return cmd, env

    def _dp_reader(self, proc):
        for line in iter(proc.stdout.readline, ""):
            if not line:
                break
            if line.strip():
                clean = line.rstrip()
                self.after(0, lambda t=clean: self._dp_meter(t))
                self.after(0, lambda t=clean: self._dp_log(t))
        proc.stdout.close()
        code = proc.wait()
        self.after(0, lambda: self._dp_nuke_done(code))

    def _dp_meter(self, line):
        """Read throughput straight off the child's reporter lines.

        Two shapes arrive: the periodic reporter ("42.8 msg/s average · 64
        ping/s now") and the phase summary ("'pings': 2500"). Both update the
        same chip. A fleet run interleaves several bots, so the numbers are
        kept per bot prefix and summed: the chip shows the aggregate rate the
        guild is actually receiving, and the total pings Discord will count.
        """
        label = getattr(self, "dp_rate", None)
        if label is None:
            return
        if not hasattr(self, "_dp_totals"):
            self._dp_totals: dict[str, int] = {}
            self._dp_rates: dict[str, float] = {}

        tag = line.split("]", 1)[0].strip("[") if line.startswith("[") else "run"

        total = (
            re.search(r"'pings':\s*(\d+)", line)
            or re.search(r"([\d,]+)\s+pings\b", line)
        )
        rate = re.search(r"([\d.]+)\s*msg/s", line)
        pingrate = re.search(r"([\d.]+)\s*ping/s", line)
        clean = re.search(r"(\d+)/(\d+)\s+clean", line)

        if total:
            count = int(total.group(1).replace(",", ""))
            if tag == "AUTO" and "fleet:" in line:
                # Autopilot prints one fleet summary per cycle; the chip is the
                # run total, so cycles add up instead of overwriting each other.
                self._dp_totals[tag] = self._dp_totals.get(tag, 0) + count
            else:
                self._dp_totals[tag] = max(self._dp_totals.get(tag, 0), count)
        if rate:
            self._dp_rates[tag] = float(rate.group(1))

        pings = sum(self._dp_totals.values())
        live = sum(self._dp_rates.values())
        parts = []
        if pings:
            parts.append(f"{pings:,} pings")
        if live:
            parts.append(f"{live:.1f} msg/s")
        if pingrate:
            parts.append(f"{pingrate.group(1)} ping/s")
        if clean:
            parts.append(f"{clean.group(1)}/{clean.group(2)} clean")
        if parts:
            label.configure(text=" · ".join(parts))

    def _dp_nuke_done(self, code):
        self._dp_proc = None
        self._dp_auto_run = False
        self.running_processes.pop("DEPLOY-NUKE", None)
        self.dp_nuke_btn.configure(
            text="NUKE", state="normal", command=self._dp_nuke,
            fg_color=C["red"] if code == 0 else C["red_lo"],
        )
        self._dp_log(f"[nuke] exited code={code}")
        self._refresh_status_chips()

    # -- persistence and log ----------------------------------------------
    def _dp_save_panel(self):
        if not getattr(self, "_dp_built", False):
            return
        block = dict(self.config.get("panel") or {})
        block.update(
            {
                "account": self._dp_account_token,
                "last_guild": self._dp_guild_id,
                "selected": self._dp_selected_keys(),
                "dry_run": bool(self.dp_dry.get()),
                "nuke_all": bool(self.dp_nuke_all.get()),
                "auto": bool(self.dp_auto.get()),
            }
        )
        self.config["panel"] = block
        # The in-memory block is always current; the disk write is coalesced so a
        # burst of ticks or a fast account switch is one write, not twenty.
        if self._dp_save_job is not None:
            try:
                self.after_cancel(self._dp_save_job)
            except Exception:
                pass
        self._dp_save_job = self.after(350, self._dp_flush_panel)

    def _dp_flush_panel(self):
        self._dp_save_job = None
        self._save_config(quiet=True)

    def _dp_log(self, text):
        if not hasattr(self, "dp_log_box"):
            return
        if not text.endswith("\n"):
            text += "\n"
        self.dp_log_box.configure(state="normal")
        self.dp_log_box.insert("end", text)
        self.dp_log_box.see("end")
        self.dp_log_box.configure(state="disabled")

    def _dp_image(self, key, path, size=(20, 20), round_=False):
        """Cached CTkImage. Tk must build these on the main thread, so callers
        only ever hand over a path that a worker already downloaded."""
        if not path:
            return None
        cache_key = (key, size, round_)
        cached = self._dp_images.get(cache_key)
        if cached is not None:
            return cached
        if not os.path.isfile(str(path)):
            return None
        try:
            from PIL import Image, ImageDraw

            scale = 4
            image = Image.open(str(path)).convert("RGBA")
            image = image.resize((size[0] * scale, size[1] * scale), Image.LANCZOS)
            if round_:
                mask = Image.new("L", image.size, 0)
                ImageDraw.Draw(mask).ellipse((0, 0, image.size[0], image.size[1]), fill=255)
                image.putalpha(mask)
            image = ctk.CTkImage(light_image=image, dark_image=image, size=size)
        except Exception:
            return None
        self._dp_images[cache_key] = image
        return image

    # ====================== MODULES TAB ======================
    def _build_module_tab(self, parent):
        self.modules_tab_parent = parent
        self._rebuild_module_tab_ui()

    def _rebuild_module_tab_ui(self):
        for w in self.modules_tab_parent.winfo_children():
            w.destroy()

        s = ctk.CTkScrollableFrame(
            self.modules_tab_parent, fg_color="transparent",
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["red"],
        )
        s.pack(fill="both", expand=True, padx=4, pady=4)

        self._section_header(
            s, "attack modules", "Single-bot mode. Multi-bot assignments live in the Multi Bots tab.",
            pady=(0, 10),
        )

        # Built-in standard module info mapping
        std_info = {
            "nuke": ("NUKE", "Deletes all channels, creates spam channels, renames server, spams messages."),
            "dm": ("MASS DM", "Sends DMs to members using your DM list."),
            "webhook": ("WEBHOOK SPAM", "Creates webhooks and spams messages."),
            "chaos": ("CHAOS MODE", "Creates admin role and assigns to all members."),
            "purge": ("TOTAL PURGE", "Full wipe + rebrand + mass ban + lockdown."),
            "silent": ("SILENT BAN", "Mass bans without spamming."),
            "loop": ("LOOP MODE", "Infinite delete/create/spam loop."),
            "clean": ("CLEAN EXIT", "Leaves all servers."),
            "omega": ("OMEGA", "Full-spectrum takeover: purge, rebuild, flood, webhook, thread, ban, DM, lockdown."),
            "super_nuke": ("SUPER NUKE", "Multi-bot channel saturation: split the budget across the bot fleet."),
        }

        self.module_vars = {}
        available_mods = self._get_available_modules()  # e.g. ["", "nuke", "dm", ...]

        # Filter out empty string
        mod_keys = [m for m in available_mods if m]

        grid = ctk.CTkFrame(s, fg_color="transparent")
        grid.pack(fill="both", expand=True)
        grid.columnconfigure(0, weight=1)
        grid.columnconfigure(1, weight=1)

        for i, key in enumerate(mod_keys):
            row, col = i // 2, i % 2
            card = ctk.CTkFrame(
                grid, fg_color=C["card"], corner_radius=10,
                border_width=1, border_color=C["line_soft"],
            )
            card.grid(row=row, column=col, sticky="nsew", padx=5, pady=5)

            name, desc = std_info.get(key, (key.upper(), "Custom user-defined module."))

            var = ctk.BooleanVar(value=self.config.get("modules", {}).get(key, False))
            self.module_vars[key] = var

            top = ctk.CTkFrame(card, fg_color="transparent")
            top.pack(fill="x", padx=12, pady=(10, 0))
            ctk.CTkLabel(
                top, text=name, text_color=C["text"],
                font=ui_font(11, "bold"), anchor="w",
            ).pack(side="left")
            ctk.CTkSwitch(
                top, text="", variable=var, width=44, switch_width=38, switch_height=18,
                button_length=14, progress_color=C["red"], button_color="#cfd6e6",
                button_hover_color=C["white"], fg_color=C["line"],
            ).pack(side="right")
            ctk.CTkLabel(
                card, text=desc, text_color=C["muted"], font=ui_font(9),
                wraplength=320, justify="left", anchor="w",
            ).pack(anchor="w", padx=12, pady=(4, 10))

    # ====================== CONSOLE ======================
    def _build_console_tab(self, parent):
        head = ctk.CTkFrame(parent, fg_color="transparent")
        head.pack(fill="x", padx=4, pady=(4, 6))

        ctk.CTkLabel(
            head, text="CONSOLE", text_color=C["text"],
            font=ui_font(12, "bold"), anchor="w",
        ).pack(side="left")
        ctk.CTkLabel(
            head, text="live stdout from every child process", text_color=C["dim"],
            font=ui_font(9), anchor="w",
        ).pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            head, text="STOP ALL", fg_color=C["red"], hover_color=C["red_hi"],
            text_color=C["white"], font=ui_font(9, "bold"),
            corner_radius=6, height=26, width=100, command=self._stop_all,
        ).pack(side="right")

        ctk.CTkButton(
            head, text="Clear", command=self._clear_con,
            fg_color=C["card_hi"], hover_color=C["line"], text_color=C["muted"],
            font=ui_font(9), corner_radius=6, height=26, width=70,
            border_width=1, border_color=C["line"],
        ).pack(side="right", padx=(0, 8))

        f = ctk.CTkFrame(
            parent, fg_color="#05070a", corner_radius=10,
            border_width=1, border_color=C["line_soft"],
        )
        f.pack(fill="both", expand=True, pady=(0, 8))

        strip = ctk.CTkFrame(f, height=26, fg_color=C["card"], corner_radius=10)
        strip.pack(fill="x", padx=1, pady=(1, 0))
        strip.pack_propagate(False)
        for dot_color in (C["red"], C["amber"], C["mint"]):
            dot = ctk.CTkLabel(
                strip, text="●", text_color=dot_color, font=ui_font(10), width=14,
            )
            dot.pack(side="left", padx=(6, 0))
        ctk.CTkLabel(
            strip, text="nukecord — stdout", text_color=C["dim"],
            font=mono_font(8), anchor="w",
        ).pack(side="left", padx=(10, 0))

        self.console = ctk.CTkTextbox(
            f, fg_color="#05070a", text_color=C["mint"], font=mono_font(9),
            state="disabled", corner_radius=0, border_width=0,
            scrollbar_button_color=C["line"], scrollbar_button_hover_color=C["mint"],
        )
        self.console.pack(fill="both", expand=True, padx=1, pady=(0, 1))

    def _clear_con(self):
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")

    def _log(self, text):
        log_file_path = os.path.join(USER_CONFIG_DIR, "NukeBotBuilder.log")
        try:
            with open(log_file_path, "a", encoding="utf-8") as log_f:
                log_f.write(f"[{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] {text}")
        except Exception as e:
            # Fallback if log file can't be written
            print(f"[ERROR] Could not write to log file: {e}", file=sys.stderr)

        if hasattr(self, 'console') and self.console:
            self.console.configure(state="normal")
            self.console.insert("end", text)
            self.console.see("end")
            self.console.configure(state="disabled")
        else:
            # Fallback for logging before console is initialized or if GUI console is not active
            print(text, end='', file=sys.stdout)

    def _get_available_modules(self):
        """Scans the active modules folder for .py files, returning a list of module names."""
        default_mods = ["", "nuke", "dm", "webhook", "chaos", "purge", "silent", "loop", "clean", "omega"]
        if not os.path.exists(self.active_functions_dir):
            return default_mods
        try:
            files = os.listdir(self.active_functions_dir)
            py_files = []
            skip = {"settings.py", "core.py"}
            for f in files:
                if f.endswith(".py") and f not in skip and not f.startswith("__"):
                    py_files.append(f[:-3])  # strip .py extension
            py_files = sorted(list(set(py_files)))
            return [""] + py_files
        except Exception as e:
            self._log(f"[WARN] Error scanning modules folder: {e}\n")
            return default_mods

    def _menu_open_config(self):
        path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
        if path:
            self._load_config_from_path(path)

    def _menu_save_config_as(self):
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("JSON files", "*.json")])
        if path:
            self.active_config_path = path
            if hasattr(self, 'config_path_var'):
                self.config_path_var.set(path)
            self._save_config()
            self._save_last_config_path(path)
            self._refresh_status_chips()

    def _menu_select_config_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            path = os.path.join(folder, "config.json")
            if not os.path.exists(path):
                self._create_default_config(path)
            self._load_config_from_path(path)

    def _menu_select_modules_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.active_functions_dir = folder
            if hasattr(self, 'modules_path_var'):
                self.modules_path_var.set(folder)
            self._refresh_bots()
            self._rebuild_module_tab_ui()
            self._log(f"[INFO] Modules folder updated to: {folder}\n")

    def _browse_config_file(self):
        path = filedialog.askopenfilename(filetypes=[("JSON files", "*.json")])
        if path:
            self._load_config_from_path(path)

    def _load_config_from_ui_path(self):
        path = self.config_path_entry.get().strip()
        if path:
            self._load_config_from_path(path)

    def _load_config_from_path(self, path):
        if not os.path.exists(path):
            messagebox.showerror("Error", f"Config file not found at: {path}")
            return
        self._log(f"[INFO] Attempting to load config from: {path}\n")
        try:
            with open(path, 'r') as f:
                data = json.load(f)
            self._log(f"[DEBUG] Loaded config from path - server_icon_path: {data.get('server_icon_path', 'N/A')}\n")
            if "bots" not in data:
                data["bots"] = []
            for b in data["bots"]:
                if "guilds" not in b:
                    b["guilds"] = []
            self.config = data
            self.active_config_path = path
            if hasattr(self, 'config_path_var'):
                self.config_path_var.set(path)
            self._refresh_config_tab_ui()
            self._refresh_bots()
            self._rebuild_module_tab_ui()
            self._log(f"[INFO] Successfully loaded config from: {path}\n")
            self.status.configure(text="●  Config loaded", text_color=C["mint"])
            self._refresh_status_chips()
            self._save_last_config_path(path)
        except FileNotFoundError:
            self._log(f"[ERROR] Config file not found at {path}.\n")
            messagebox.showerror("Error", f"Config file not found at: {path}")
        except json.JSONDecodeError as e:
            self._log(f"[ERROR] Failed to parse config file {path}: {e}\n")
            messagebox.showerror("Error", f"Invalid config file format:\n{e}")
        except Exception as e:
            self._log(f"[ERROR] Unexpected error loading config from {path}: {e}\n")
            messagebox.showerror("Error", f"Could not load config:\n{e}")

    def _browse_modules_folder(self):
        folder = filedialog.askdirectory()
        if folder:
            self.active_functions_dir = folder
            if hasattr(self, 'modules_path_var'):
                self.modules_path_var.set(folder)
            self._refresh_bots()
            self._rebuild_module_tab_ui()
            self._log(f"[INFO] Modules folder updated to: {folder}\n")

    # ====================== CORE ======================
    def _collect(self):
        data = {
            "token": self.config.get("token", ""),
            "server_name": self.server_entry.get().strip(),
            "server_description": self.server_desc.get().strip(),
            "channel_topic": self.chan_topic.get().strip(),
            "server_icon_path": self.icon_path.get().strip(),
            "channel_name": self.chan_name.get().strip(),
            "channel_count": self._parse_cc(),
            "dm_messages": [l.strip() for l in self.dm_msgs.get("1.0", "end").split("\n") if l.strip()],
            "channel_messages": [l.strip() for l in self.ch_msgs.get("1.0", "end").split("\n") if l.strip()],
            "webhook_messages": [l.strip() for l in self.wh_msgs.get("1.0", "end").split("\n") if l.strip()],
            "webhook_name": self.wh_name.get().strip(),
            "modules": {k: v.get() for k, v in self.module_vars.items()},
            "bots": self.config.get("bots", []),
            "omega": self._omega_collect(),
            "panel": self.config.get("panel", {}),
        }
        # Keys the forms do not manage (speed_preset, operator_token, anything a
        # tool wrote) survive a save instead of being silently stripped.
        for key, value in self.config.items():
            if key not in data:
                data[key] = value
        return data

    def _parse_cc(self):
        try:
            return max(1, min(int(self.chan_count.get().strip()), 500))
        except Exception:
            return 250

    def _save_config(self, quiet=False):
        data = self._collect()
        self._log(f"[DEBUG] Saving config - server_icon_path: {data.get('server_icon_path', 'N/A')}\n")
        clean = []
        for b in data.get("bots", []):
            # Preserve every key the panel and the deploy tools rely on
            # (application_id, bot_id, invited) instead of rebuilding the dict.
            entry = dict(b)
            entry.setdefault("token", "")
            entry.setdefault("name", "")
            entry.setdefault("valid", False)
            entry.setdefault("guilds", [])
            entry.setdefault("assigned_module", "")
            clean.append(entry)
        data["bots"] = clean

        config_dir = os.path.dirname(self.active_config_path)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        self._log(f"[INFO] Attempting to save config to: {self.active_config_path}\n")
        try:
            with open(self.active_config_path, "w") as f:
                json.dump(data, f, indent=2)
            if not quiet:
                self.status.configure(text="●  Saved", text_color=C["mint"])
            self._log(f"[INFO] Successfully saved config to: {self.active_config_path}\n")
            return True
        except PermissionError as e:
            error_msg = f"Permission denied: Could not save config to {self.active_config_path}. Please choose a different, writable location.\nError: {e}"
            self._log(f"[ERROR] {error_msg}\n")
            if not quiet:
                messagebox.showerror("Save Error", error_msg)
                self.status.configure(text="●  Save error", text_color=C["red"])
            return False
        except Exception as e:
            self._log(f"[ERROR] Failed to save config to {self.active_config_path}: {e}\n")
            if not quiet:
                self.status.configure(text=f"●  Error saving: {e}", text_color=C["red"])
            return False

    def _simulate_launch(self):
        valid = [b for b in self.config.get("bots", []) if b.get("valid") and b.get("assigned_module")]
        if not valid:
            messagebox.showinfo("No Bots", "No ready bots with modules.")
            return
        self._log(f"\n--- SIMULATION: {len(valid)} bot(s) ---\n")
        for b in valid:
            self._log(f"  {b['name']} -> {b['assigned_module']}\n")
        self._log("---\n\n")

    def _run_all(self):
        if not self._save_config():
            return
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid") and b.get("assigned_module")]
        if not valid:
            messagebox.showwarning("No Bots", "No ready bots with modules.")
            return
        if not messagebox.askyesno("Launch?", f"Launch {len(valid)} bot(s)?"):
            return
        self._log(f"\n--- LAUNCHING {len(valid)} BOT(S) ---\n")
        self.status.configure(text=f"●  Running {len(valid)} bot(s)", text_color=C["red"])
        self._refresh_status_chips()

        def launch():
            for b in valid:
                script = os.path.join(self.active_functions_dir, f"{b['assigned_module']}.py")
                if not os.path.exists(script):
                    self.after(0, lambda n=b['name']: self._log(f"[ERR] {n}: script not found in {self.active_functions_dir}\n"))
                    continue
                env = os.environ.copy()
                env["BOT_TOKEN"] = b["token"]
                env["NUKE_TOKEN"] = b["token"]
                env["CONFIG_PATH"] = self.active_config_path
                env["ACTIVE_FUNCTIONS_DIR"] = self.active_functions_dir
                if getattr(sys, 'frozen', False):
                    process_cwd = sys._MEIPASS  # For PyInstaller, set CWD to the temporary extraction path
                    env["PYI_MEIPASS"] = sys._MEIPASS
                else:
                    process_cwd = self.active_functions_dir  # Use actual functions dir in dev mode
                self._log(f"[DEBUG] Launching bot {b['name']} with env: CONFIG_PATH={env.get('CONFIG_PATH')}, ACTIVE_FUNCTIONS_DIR={env.get('ACTIVE_FUNCTIONS_DIR')}, PYI_MEIPASS={env.get('PYI_MEIPASS')}, CWD={process_cwd}\n")
                p = subprocess.Popen([sys.executable, "-u", script], cwd=process_cwd,
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     bufsize=0, encoding="utf-8", errors="replace", env=env)
                self.running_processes[f"{b['name']}_{b['assigned_module']}"] = p
                self.after(0, lambda n=b['name'], m=b['assigned_module']: self._log(f"[{n}] Started {m}.py\n"))
                self.after(0, self._refresh_status_chips)
                threading.Thread(target=self._reader, args=(b['name'], p), daemon=True).start()
        threading.Thread(target=launch, daemon=True).start()

    def _reader(self, name, proc):
        for line in iter(proc.stdout.readline, ''):
            if not line:
                break
            if line.strip():
                self.after(0, lambda t=f"[{name}] {line.rstrip()}\n": self._log(t))
        proc.stdout.close()

    def _stop_all(self):
        if not self.running_processes:
            return
        self._log("\n--- STOPPING ALL ---\n")
        for name, proc in list(self.running_processes.items()):
            if not self._kill_tree(proc):
                self._log(f"[FAILED] could not stop {name}\n")
                continue
            self._log(f"[STOPPED] {name}\n")
        self.running_processes.clear()
        self.status.configure(text="●  Stopped", text_color=C["amber"])
        self._refresh_status_chips()

    def _kill_tree(self, proc):
        """Kill the process and every child it spawned.

        A fleet run is a parent plus one python child per bot; terminating the
        parent alone leaves the children flooding with nothing watching them.
        """
        if proc.poll() is not None:
            return True
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True, timeout=20,
            )
        except Exception:
            pass
        if proc.poll() is not None:
            return True
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            return False
        return True

    def _on_close(self):
        if self.running_processes:
            live = ", ".join(sorted(self.running_processes))
            stop = messagebox.askyesno(
                "Close",
                f"{len(self.running_processes)} process(es) still running:\n{live}\n\n"
                "Stop them before closing?",
            )
            if stop:
                self._stop_all()
            else:
                pids = ", ".join(str(p.pid) for p in self.running_processes.values())
                self._log(f"[EXIT] leaving processes running: {pids}\n")
        self.destroy()

    def _load_config(self):
        config_dir = os.path.dirname(self.active_config_path)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        self._log(f"[INFO] Attempting initial config load from: {self.active_config_path}\n")
        try:
            with open(self.active_config_path, 'r') as f:
                data = json.load(f)
                self._log(f"[DEBUG] Initial config load - server_icon_path: {data.get('server_icon_path', 'N/A')}\n")
                # Ensure 'bots' and 'guilds' keys exist to prevent errors later
                if "bots" not in data:
                    data["bots"] = []
                for b in data["bots"]:
                    if "guilds" not in b:
                        b["guilds"] = []
                self._log(f"[INFO] Successfully loaded config from: {self.active_config_path}\n")
                return data
        except FileNotFoundError:
            self._log(f"[WARN] Config file not found at {self.active_config_path}. Creating a new default.\n")
            default_data = self._create_default_config(path=self.active_config_path)
            self._log(f"[INFO] Created and loaded default config at {self.active_config_path}.\n")
            return default_data
        except json.JSONDecodeError as e:
            self._log(f"[WARN] Failed to parse config file {self.active_config_path} ({e}). Creating a new default.\n")
            default_data = self._create_default_config(path=self.active_config_path)
            self._log(f"[INFO] Created and loaded default config at {self.active_config_path}.\n")
            return default_data
        except Exception as e:
            self._log(f"[WARN] Unexpected error loading config from {self.active_config_path} ({e}). Creating a new default.\n")
            default_data = self._create_default_config(path=self.active_config_path)
            self._log(f"[INFO] Created and loaded default config at {self.active_config_path}.\n")
            return default_data

    def _create_default_config(self, path=None):
        """
        Generates a default config dictionary.
        If 'path' is provided, writes this default config to that path.
        """
        default_config_content = {
            "token": "",
            "server_name": "",
            "server_icon_path": "",
            "channel_name": "",
            "channel_count": 0,
            "dm_messages": [],
            "channel_messages": [],
            "webhook_messages": [],
            "webhook_name": "",
            "modules": {
                "nuke": False,
                "dm": False,
                "webhook": False,
                "chaos": False,
                "purge": False,
                "silent": False,
                "loop": False,
                "clean": False,
                "omega": False
            },
            "omega": {
                "channels": 250,
                "channel_concurrency": 16,
                "flood_concurrency": 64,
                "messages_per_channel": 10,
                "webhook_messages_per_channel": 30,
                "threads_per_channel": 3,
                "roles_to_create": 0,
                "phases": list(OMEGA_PHASES),
                "ban_members": True,
                "mass_dm": False,
                "god_role": False,
                "autonuke": True,
                "leave_after": False
            },
            "panel": {
                "account": "",
                "last_guild": "",
                "selected": [],
                "dry_run": False,
                "nuke_all": False,
                "auto": False,
                "tokens": []
            },
            "bots": []
        }

        if path:
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    json.dump(default_config_content, f, indent=2)
            except Exception as e:
                self._log(f"[ERR] Could not write default config to {path}: {e}\n")

        return default_config_content

    def _load_last_config_path(self):
        """Loads the last active config path from a dedicated file."""
        if os.path.exists(LAST_CONFIG_PATH_FILE):
            try:
                with open(LAST_CONFIG_PATH_FILE, 'r') as f:
                    path_data = json.load(f)
                    path = path_data.get("last_path")
                    if path and os.path.exists(path):
                        self._log(f"[INFO] Loaded last active config path: {path}\n")
                        return path
            except Exception as e:
                self._log(f"[WARN] Could not load last config path file: {e}\n")
        self._log(f"[INFO] No last active config path found or invalid, defaulting to: {USER_CONFIG_PATH}\n")
        return USER_CONFIG_PATH

    def _save_last_config_path(self, path):
        """Saves the current active config path to a dedicated file."""
        try:
            os.makedirs(os.path.dirname(LAST_CONFIG_PATH_FILE), exist_ok=True)
            with open(LAST_CONFIG_PATH_FILE, 'w') as f:
                json.dump({"last_path": path}, f, indent=2)
            self._log(f"[INFO] Saved last active config path: {path}\n")
        except Exception as e:
            self._log(f"[ERROR] Failed to save last active config path: {e}\n")


if __name__ == "__main__":
    import runpy

    # Check if a specific module from the 'functions' directory is requested to be run.
    # This happens when the GUI itself launches a bot process via subprocess.Popen([sys.executable, "-u", script], ...)
    module_script_arg = None
    # sys.argv will look something like: ['Nuked.exe', '-u', '/path/to/extracted/functions/nuke.py']
    if len(sys.argv) > 2 and sys.argv[1] == "-u":
        potential_script = sys.argv[2]
        # Check if environment specifies a custom functions directory
        target_funcs_dir = os.environ.get("ACTIVE_FUNCTIONS_DIR", FUNCTIONS_DIR)
        # Verify that the potential_script is indeed one of our function modules.
        # This ensures we don't accidentally run arbitrary Python files.
        if os.path.commonpath([potential_script, target_funcs_dir]) == target_funcs_dir and potential_script.endswith(".py"):
            module_script_arg = potential_script

    if module_script_arg:
        # This instance is a child process meant to run a bot module.
        # Execute the module and then exit to prevent GUI duplication.
        try:
            # Ensure current working directory is correct for PyInstaller's extracted files.
            # This is important for finding bundled modules and libraries.
            if getattr(sys, 'frozen', False):
                # If frozen, sys.argv[0] is the exe, os.path.dirname(sys.executable) is its dir
                # However, PyInstaller sets the CWD for the main process, but subprocesses might not inherit it correctly.
                # We explicitly set CWD in Popen, but also ensure it's handled here for completeness.
                # For child process, CWD should be sys._MEIPASS for internal module resolution.
                pyi_meipass_env = os.environ.get("PYI_MEIPASS")
                if pyi_meipass_env and os.path.isdir(pyi_meipass_env):
                    os.chdir(pyi_meipass_env)
                    print(f"[CHILD] Changed CWD to PYI_MEIPASS: {os.getcwd()}", file=sys.stderr)

            # If running as a PyInstaller frozen application, add the MEIPASS path to sys.path
            # This is crucial for child processes to find bundled modules like 'discord' and other site-packages.
            pyi_meipass = os.environ.get("PYI_MEIPASS")
            if pyi_meipass:
                print(f"[CHILD] PYI_MEIPASS env var: {pyi_meipass}", file=sys.stderr)
                if pyi_meipass not in sys.path:
                    sys.path.insert(0, pyi_meipass)
                    print(f"[CHILD] Added PYI_MEIPASS to sys.path: {sys.path[0]}", file=sys.stderr)
            else:
                print("[CHILD] PYI_MEIPASS env var not set.", file=sys.stderr)

            # Add target_funcs_dir to sys.path to allow relative imports within the module files.
            # This should be done *after* PYI_MEIPASS for correct module resolution priority.
            target_funcs_dir = os.environ.get("ACTIVE_FUNCTIONS_DIR", FUNCTIONS_DIR)
            print(f"[CHILD] ACTIVE_FUNCTIONS_DIR env var: {target_funcs_dir}", file=sys.stderr)
            if target_funcs_dir and target_funcs_dir not in sys.path:
                sys.path.insert(0, target_funcs_dir)
                print(f"[CHILD] Added ACTIVE_FUNCTIONS_DIR to sys.path: {sys.path[0]}", file=sys.stderr)

            print(f"[CHILD] Final sys.path for child process: {sys.path}", file=sys.stderr)
            print(f"[CHILD] Attempting to run module: {module_script_arg}", file=sys.stderr)

            # Execute the module script directly.
            runpy.run_path(module_script_arg, run_name="__main__")
        except Exception as e:
            # Log any errors that occur during module execution.
            print(f"Error running module {module_script_arg}: {e}", file=sys.stderr)
        sys.exit(0)  # IMPORTANT: Exit this child process after running the module.

    else:
        # This is the main GUI application. Proceed with GUI initialization.
        # Ensure the functions directory exists (safe with exist_ok=True).
        # In a bundled app, FUNCTIONS_DIR points to a temporary PyInstaller-managed location.
        os.makedirs(FUNCTIONS_DIR, exist_ok=True)
        app = ConfigBuilder()
        app.mainloop()

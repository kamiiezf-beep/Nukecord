"""
Klyde Config Builder v3.5 — Multi-Bot Edition (Full Fix)
"""

import customtkinter as ctk
import tkinter as tk
from tkinter import messagebox
from customtkinter import filedialog
import json
import os
import subprocess
import threading
import sys
from datetime import datetime

def resource_path(relative_path):
    """ Get absolute path to resource, works for dev and for PyInstaller """
    try:
        base_path = sys._MEIPASS
    except Exception:
        base_path = os.path.abspath(".") # Assumes script is run from project root
    return os.path.join(base_path, relative_path)

# Define paths using resource_path
BUNDLED_CONFIG_PATH = resource_path("config.json")
FUNCTIONS_DIR = resource_path("functions")

# User-specific writable config path
USER_CONFIG_DIR = os.path.join(os.getcwd(), "NukeBotConfig")
USER_CONFIG_PATH = os.path.join(USER_CONFIG_DIR, "config.json")
LAST_CONFIG_PATH_FILE = os.path.join(USER_CONFIG_DIR, "last_config_path.json")

class ConfigBuilder(ctk.CTk):
    def __init__(self):
        super().__init__()

        # Ensure the default config directory exists
        os.makedirs(USER_CONFIG_DIR, exist_ok=True)

        self.title("Nuke Bot Builder - Multi Bot")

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
        self.geometry(f"{min(sw-100, 1100)}x{min(sh-100, 750)}")
        self.minsize(900, 600)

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
        self.console = None # Initialize console to None for safe early logging

        self._build_menu_bar()
        self._build_ui()

    def _build_ui(self):
        hdr = ctk.CTkFrame(self, height=45, fg_color="#0d0f12", corner_radius=0)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        ctk.CTkLabel(hdr, text="NUKE BOT BUILDER - MULTI BOT", font=ctk.CTkFont(size=18, weight="bold"), text_color="#ff3333").pack(side="left", padx=12)

        nb = ctk.CTkTabview(self, anchor="nw")
        nb.pack(fill="both", expand=True, padx=5, pady=(3, 5))

        self._build_multibot_tab(nb.add("Multi Bots"))
        self._build_super_nuke_tab(nb.add("Super Nuke"))
        self._build_config_tab(nb.add("Config"))
        self._refresh_config_tab_ui() # Populate Config tab UI after it's built
        
        self.modules_tab_parent = nb.add("Modules")
        self._build_module_tab(self.modules_tab_parent)
        
        self._build_console_tab(nb.add("Console"))

        bar = ctk.CTkFrame(self, height=45, fg_color="#0d0f12", corner_radius=0)
        bar.pack(fill="x", side="bottom")
        bar.pack_propagate(False)

        inner = ctk.CTkFrame(bar, fg_color="transparent")
        inner.pack(fill="both", expand=True, padx=8, pady=6)

        ctk.CTkButton(inner, text="Save Config", command=self._save_config,
                      fg_color="#262c36", font=ctk.CTkFont(size=9)).pack(side="left", padx=3)
        ctk.CTkButton(inner, text="Simulate", command=self._simulate_launch,
                      fg_color="#5865F2", font=ctk.CTkFont(size=9)).pack(side="left", padx=3)

        self.status = ctk.CTkLabel(inner, text="Ready", text_color="#888", font=ctk.CTkFont(size=10))
        self.status.pack(side="right", padx=10)

        ctk.CTkButton(inner, text="LAUNCH ALL", fg_color="#ff3333",
                      font=ctk.CTkFont(size=11, weight="bold"),
                      command=self._run_all).pack(side="right")

    # ====================== MULTI BOTS TAB ======================
    def _build_multibot_tab(self, parent):
        scroll = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        scroll.pack(fill="both", expand=True, padx=8, pady=8)

        ctk.CTkLabel(scroll, text="Multi Bot Manager (Max 10)", font=ctk.CTkFont(size=16, weight="bold"),
                    text_color="#ff3333").pack(anchor="w")
        ctk.CTkLabel(scroll, text="Add tokens, validate, assign one module per bot.",
                    text_color="#888", font=ctk.CTkFont(size=9)).pack(anchor="w", pady=(0, 10))

        add = ctk.CTkFrame(scroll, fg_color="transparent")
        add.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(add, text="Token:", font=ctk.CTkFont(size=10)).pack(side="left", padx=(0, 5))
        self.token_input = ctk.CTkEntry(add, width=350, show="\u25cf", placeholder_text="Paste bot token...")
        self.token_input.pack(side="left", padx=(0, 5), ipady=3)
        ctk.CTkButton(add, text="+ Add", command=self._add_bot, fg_color="#ff3333", font=ctk.CTkFont(size=9)).pack(side="left")

        inv = ctk.CTkFrame(scroll, fg_color="#15171a", corner_radius=6, border_width=1, border_color="#282c34")
        inv.pack(fill="x", pady=(0, 8), ipady=2)
        inv_inner = ctk.CTkFrame(inv, fg_color="transparent")
        inv_inner.pack(fill="x", padx=10, pady=6)
        ctk.CTkLabel(inv_inner, text="Generate OAuth2 invite links for all validated bots.",
                    text_color="#888", font=ctk.CTkFont(size=9)).pack(side="left", fill="x", expand=True)
        self.invite_status = ctk.CTkLabel(inv_inner, text="", text_color="#00ff41", font=ctk.CTkFont(size=9))
        self.invite_status.pack(side="left", padx=(5, 0))
        ctk.CTkButton(inv_inner, text="Generate Links", command=self._gen_invites,
                      fg_color="#5865F2", font=ctk.CTkFont(size=8)).pack(side="right")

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
            self.invite_status.configure(text=f"{len(links)} copied!")
            self._log("Links copied to clipboard.\n")

    def _refresh_bots(self):
        for w in self.bot_container.winfo_children():
            w.destroy()
        bots = self.config.get("bots", [])
        if not bots:
            ctk.CTkLabel(self.bot_container, text="No bots added yet.", text_color="#666").pack(pady=40)
            return
        for idx, bot in enumerate(bots):
            self._build_bot_card(idx, bot)

    def _build_bot_card(self, idx, bot):
        valid = bot.get("valid", False)
        bc = "#1a4a1a" if valid else "#282c34"
        card = ctk.CTkFrame(self.bot_container, fg_color="#13161a", corner_radius=6, border_width=1, border_color=bc)
        card.pack(fill="x", pady=3)

        r1 = ctk.CTkFrame(card, fg_color="transparent")
        r1.pack(fill="x", padx=10, pady=(8, 2))

        token = bot.get("token", "")
        masked = token[:18] + "..." if len(token) > 20 else "****"
        ctk.CTkLabel(r1, text=f"Token: {masked}", font=ctk.CTkFont(family="Consolas", size=9)).pack(side="left", padx=(0, 10))

        if valid:
            ctk.CTkLabel(r1, text=f"[OK] {bot['name']}", text_color="#00ff41", font=ctk.CTkFont(size=10, weight="bold")).pack(side="left", padx=(0, 5))
            ctk.CTkLabel(r1, text=f"ID: {bot['bot_id']}", text_color="#888", font=ctk.CTkFont(size=8)).pack(side="left")
            ctk.CTkButton(r1, text="Re-check", width=60, fg_color="#5865F2", font=ctk.CTkFont(size=7), command=lambda i=idx: self._validate_bot(i)).pack(side="left", padx=(5, 0))
        else:
            status = bot.get("name", "Unvalidated")
            color = "#ffaa00" if status == "Validating..." else "#ff6666"
            ctk.CTkLabel(r1, text=f"[*] {status}", text_color=color, font=ctk.CTkFont(size=10)).pack(side="left", padx=(0, 5))
            ctk.CTkButton(r1, text="Validate", width=60, fg_color="#5865F2", font=ctk.CTkFont(size=7), command=lambda i=idx: self._validate_bot(i)).pack(side="left")

        ctk.CTkButton(r1, text="X", width=25, fg_color="#c42b1c", font=ctk.CTkFont(size=7), command=lambda i=idx: self._remove_bot(i)).pack(side="right")

        r2 = ctk.CTkFrame(card, fg_color="transparent")
        r2.pack(fill="x", padx=10, pady=(2, 2))
        guilds = bot.get("guilds", [])
        if valid and guilds:
            names = ", ".join([g["name"] for g in guilds[:2]])
            if len(guilds) > 2:
                names += f" +{len(guilds)-2}"
            ctk.CTkLabel(r2, text=f"Servers: {names}", text_color="#888", font=ctk.CTkFont(size=8)).pack(side="left")
        elif valid:
            ctk.CTkLabel(r2, text="Servers: None", text_color="#666", font=ctk.CTkFont(size=8)).pack(side="left")

        r3 = ctk.CTkFrame(card, fg_color="transparent")
        r3.pack(fill="x", padx=10, pady=(2, 8))

        ctk.CTkLabel(r3, text="Module:", text_color="#888", font=ctk.CTkFont(size=9)).pack(side="left", padx=(0, 5))
        mods = self._get_available_modules()
        cur = bot.get("assigned_module")
        if cur and cur not in mods:
            mods.append(cur)
        menu = ctk.CTkOptionMenu(r3, values=mods, fg_color="#1a1a2e", button_color="#ff3333", width=100, font=ctk.CTkFont(size=9))
        menu.set(cur if cur else "")
        menu.pack(side="left")

        def on_change(choice, i=idx):
            bots = self.config.get("bots", [])
            if i < len(bots):
                bots[i]["assigned_module"] = choice
                self.config["bots"] = bots
                self._save_config(quiet=True)
                self._log(f"[*] Bot {i+1} module: {choice or 'None'}\n")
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
        df = ctk.CTkFrame(parent, fg_color="#1a0a0a", corner_radius=10, border_width=2, border_color="#ff0000")
        df.pack(fill="both", expand=True, padx=8, pady=8)
        c = ctk.CTkScrollableFrame(df, fg_color="transparent")
        c.pack(fill="both", expand=True, padx=12, pady=12)

        ctk.CTkLabel(c, text="SUPER NUKE", font=ctk.CTkFont(size=22, weight="bold"), text_color="#ff2222").pack()
        ctk.CTkLabel(c, text="5+ Bots in same server required. USE AT OWN RISK.", font=ctk.CTkFont(size=9, weight="bold"), text_color="#ff6666").pack(pady=(0, 10))

        self.sn_status = ctk.CTkLabel(c, text="Click 'Check Status' to verify bots", text_color="#ff4444", font=ctk.CTkFont(size=10))
        self.sn_status.pack(anchor="w", pady=(0, 8))

        rc = ctk.CTkFrame(c, fg_color="transparent")
        rc.pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(rc, text="Bots:", font=ctk.CTkFont(size=10, weight="bold"), text_color="#ff4444").pack(side="left", padx=(0, 8))
        self.sn_count = ctk.CTkOptionMenu(rc, values=["5","6","7","8","9","10"], fg_color="#2a0505", button_color="#ff2222", width=60, font=ctk.CTkFont(size=9))
        self.sn_count.set("5")
        self.sn_count.pack(side="left")

        ctk.CTkLabel(c, text="Description:", font=ctk.CTkFont(size=10, weight="bold"), text_color="#ff4444").pack(anchor="w")
        self.sn_desc = ctk.CTkEntry(c, placeholder_text="e.g. 50k ping attack", font=ctk.CTkFont(size=9))
        self.sn_desc.pack(fill="x", pady=(3, 8), ipady=2)

        ctk.CTkLabel(c, text="Custom message per bot (each needs at least 1):", font=ctk.CTkFont(size=10, weight="bold"), text_color="#ff4444").pack(anchor="w", pady=(0, 5))
        self.sn_msgs = []
        mf = ctk.CTkFrame(c, fg_color="#0d0505", corner_radius=4)
        mf.pack(fill="x", pady=(0, 10))
        for i in range(10):
            r = ctk.CTkFrame(mf, fg_color="transparent")
            r.pack(fill="x", pady=1, padx=4)
            ctk.CTkLabel(r, text=f"B{i+1}:", width=25, font=ctk.CTkFont(size=8)).pack(side="left")
            e = ctk.CTkEntry(r, font=ctk.CTkFont(size=8), placeholder_text=f"@everyone @here bot {i+1}")
            e.pack(side="left", fill="x", expand=True, ipady=1)
            self.sn_msgs.append(e)

        # Status check button
        ctk.CTkButton(c, text="Check Bot Status", command=self._update_sn_status,
                      fg_color="#2a0505", font=ctk.CTkFont(size=9)).pack(pady=(0, 8))

        self.sn_btn = ctk.CTkButton(c, text="ACTIVATE SUPER NUKE",
                                    fg_color="#440000", state="disabled",
                                    font=ctk.CTkFont(size=16, weight="bold"), height=45,
                                    command=self._activate_sn)
        self.sn_btn.pack(fill="x", pady=(0, 3))
        ctk.CTkLabel(c, text="250 channels - Infinite spam - 50k+ pings",
                    text_color="#ff6666", font=ctk.CTkFont(size=8)).pack()

    def _update_sn_status(self):
        """Check if Super Nuke requirements are met."""
        bots = self.config.get("bots", [])
        valid = [b for b in bots if b.get("valid") and b.get("guilds")]

        self._log(f"\n[SN] Checking Super Nuke requirements...\n")
        self._log(f"[SN] {len(valid)} bots with guild data\n")

        if len(valid) < 5:
            self.sn_status.configure(text=f"NEED 5+ BOTS IN SAME SERVER (have {len(valid)} validated)", text_color="#ff4444")
            self.sn_btn.configure(state="disabled", fg_color="#440000")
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
            self.sn_status.configure(text=f"READY: {len(valid)} bots in '{gname}'", text_color="#00ff41")
            self.sn_btn.configure(state="normal", fg_color="#ff0000")
            self._log(f"[SN] All bots share server: {gname} ({gid}) - READY TO LAUNCH\n")
        else:
            self.sn_status.configure(text=f"{len(valid)} bots, but NO common server", text_color="#ff4444")
            self.sn_btn.configure(state="disabled", fg_color="#440000")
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
                messagebox.showerror(f"Bot {i+1}", f"Bot {i+1} needs a message")
                return

        desc = self.sn_desc.get().strip() or "Super Nuke"
        script = os.path.join(self.active_functions_dir, "super_nuke.py")

        if not os.path.exists(script):
            messagebox.showerror("Missing", f"super_nuke.py not found in {self.active_functions_dir}")
            return

        if not messagebox.askyesno("CONFIRM", f"Super Nuke with {count} bots?\nOnly on servers you own."):
            return

        self._log(f"\nSUPER NUKE - {count} bots\n")
        self.status.configure(text=f"SN: {count} bots")

        def launch():
            for i, b in enumerate(selected):
                env = os.environ.copy()
                env["BOT_TOKEN"] = b["token"]
                env["BOT_INDEX"] = str(i)
                env["BOT_COUNT"] = str(count)
                env["BOT_MESSAGES"] = self.sn_msgs[i].get().strip()
                env["CONFIG_PATH"] = self.active_config_path
                env["ACTIVE_FUNCTIONS_DIR"] = self.active_functions_dir
                env["SERVER_ICON_PATH"] = self.config.get("server_icon_path", "")
                if getattr(sys, 'frozen', False):
                    process_cwd = sys._MEIPASS # For PyInstaller, set CWD to the temporary extraction path
                    env["PYI_MEIPASS"] = sys._MEIPASS
                else:
                    process_cwd = self.active_functions_dir # Use actual functions dir in dev mode
                self._log(f"[DEBUG] Launching SN bot {b['name']} with env: CONFIG_PATH={env.get('CONFIG_PATH')}, ACTIVE_FUNCTIONS_DIR={env.get('ACTIVE_FUNCTIONS_DIR')}, PYI_MEIPASS={env.get('PYI_MEIPASS')}, CWD={process_cwd}\n")
                p = subprocess.Popen([sys.executable, "-u", script], cwd=process_cwd,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    bufsize=0, encoding="utf-8", errors="replace", env=env)
                self.running_processes[f"SN-{b['name']}"] = p
                self.after(0, lambda n=b['name'], i=i: self._log(f"[SN-Bot{i+1}] {n} launched\n"))
                threading.Thread(target=self._reader, args=(f"SN-Bot{i+1}", p), daemon=True).start()
                from time import sleep
                sleep(0.5)

        threading.Thread(target=launch, daemon=True).start()

    # ====================== CONFIG TAB ======================
    def _build_config_tab(self, parent):
        s = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        s.pack(fill="both", expand=True, padx=8, pady=8)

        # Path Configuration Section
        ctk.CTkLabel(s, text="Paths Configuration", font=ctk.CTkFont(size=14, weight="bold"), text_color="#ff3333").pack(anchor="w", pady=(0, 5))
        
        # Config File Path
        ctk.CTkLabel(s, text="Active Config File Path", font=ctk.CTkFont(size=10, weight="bold"), text_color="#aaa").pack(anchor="w")
        cp_frame = ctk.CTkFrame(s, fg_color="transparent")
        cp_frame.pack(fill="x", pady=(2, 8))
        self.config_path_var = ctk.StringVar(value=self.active_config_path)
        self.config_path_entry = ctk.CTkEntry(cp_frame, width=450, textvariable=self.config_path_var, font=ctk.CTkFont(family="Consolas", size=9))
        self.config_path_entry.pack(side="left", padx=(0, 5), ipady=2)
        ctk.CTkButton(cp_frame, text="Browse File", command=self._browse_config_file, fg_color="#262c36", font=ctk.CTkFont(size=8), width=80).pack(side="left", padx=2)
        ctk.CTkButton(cp_frame, text="Load", command=self._load_config_from_ui_path, fg_color="#5865F2", font=ctk.CTkFont(size=8), width=50).pack(side="left", padx=2)

        # Modules Folder Path
        ctk.CTkLabel(s, text="Modules Folder Path", font=ctk.CTkFont(size=10, weight="bold"), text_color="#aaa").pack(anchor="w")
        mp_frame = ctk.CTkFrame(s, fg_color="transparent")
        mp_frame.pack(fill="x", pady=(2, 12))
        self.modules_path_var = ctk.StringVar(value=self.active_functions_dir)
        self.modules_path_entry = ctk.CTkEntry(mp_frame, width=450, textvariable=self.modules_path_var, font=ctk.CTkFont(family="Consolas", size=9))
        self.modules_path_entry.pack(side="left", padx=(0, 5), ipady=2)
        ctk.CTkButton(mp_frame, text="Browse Folder", command=self._browse_modules_folder, fg_color="#262c36", font=ctk.CTkFont(size=8), width=85).pack(side="left", padx=2)
        
        # Add a separator line
        sep = ctk.CTkFrame(s, height=2, fg_color="#282c34")
        sep.pack(fill="x", pady=(5, 15))

        ctk.CTkLabel(s, text="Server Name", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.server_entry = ctk.CTkEntry(s, width=380, font=ctk.CTkFont(family="Consolas", size=10))
        self.server_entry.pack(anchor="w", pady=(3, 10), ipady=3)

        ctk.CTkLabel(s, text="Server Icon (optional)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        ir = ctk.CTkFrame(s, fg_color="transparent")
        ir.pack(fill="x", pady=(3, 10))
        self.icon_path = ctk.StringVar()
        self.icon_entry = ctk.CTkEntry(ir, width=320, textvariable=self.icon_path, font=ctk.CTkFont(family="Consolas", size=9))
        self.icon_entry.pack(side="left", padx=(0, 5), ipady=2)
        ctk.CTkButton(ir, text="Browse", command=self._browse_icon, fg_color="#262c36", font=ctk.CTkFont(size=8), width=60).pack(side="left", padx=2)
        ctk.CTkButton(ir, text="Clear", command=self._clear_icon, fg_color="#c42b1c", font=ctk.CTkFont(size=8), width=50).pack(side="left", padx=2)

        self.icon_path_label = ctk.CTkLabel(ir, text="", font=ctk.CTkFont(size=8), text_color="#888")
        self.icon_path_label.pack(side="left", padx=5)

        ctk.CTkLabel(s, text="Channel Name", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w", pady=(5, 0))
        self.chan_name = ctk.CTkEntry(s, width=380, font=ctk.CTkFont(family="Consolas", size=10))
        self.chan_name.pack(anchor="w", pady=(3, 5), ipady=3)

        ctk.CTkLabel(s, text="Channel Count (max 250)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.chan_count = ctk.CTkEntry(s, width=80, font=ctk.CTkFont(family="Consolas", size=10))
        self.chan_count.pack(anchor="w", pady=(3, 10), ipady=3)

        ctk.CTkLabel(s, text="DM Messages (one per line)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.dm_msgs = ctk.CTkTextbox(s, height=50, width=480, wrap="word", font=ctk.CTkFont(family="Consolas", size=9))
        self.dm_msgs.pack(anchor="w", pady=(3, 8), fill="x")

        ctk.CTkLabel(s, text="Channel Spam Messages (one per line)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.ch_msgs = ctk.CTkTextbox(s, height=50, width=480, wrap="word", font=ctk.CTkFont(family="Consolas", size=9))
        self.ch_msgs.pack(anchor="w", pady=(3, 8), fill="x")

        ctk.CTkLabel(s, text="Webhook Messages (one per line)", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.wh_msgs = ctk.CTkTextbox(s, height=50, width=480, wrap="word", font=ctk.CTkFont(family="Consolas", size=9))
        self.wh_msgs.pack(anchor="w", pady=(3, 8), fill="x")

        ctk.CTkLabel(s, text="Webhook Name", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w")
        self.wh_name = ctk.CTkEntry(s, width=380, font=ctk.CTkFont(family="Consolas", size=10))
        self.wh_name.pack(anchor="w", pady=(3, 10), ipady=3)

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
        self.icon_entry.insert(0, icon_path_val) # Insert the new path
        self.icon_path.set(icon_path_val)
        self.icon_path_label.configure(text=os.path.basename(icon_path_val))

        # Channel Name
        self.chan_name.delete(0, "end")
        self.chan_name.insert(0, self.config.get("channel_name", ""))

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

    # ====================== MODULES TAB ======================
    def _build_module_tab(self, parent):
        self.modules_tab_parent = parent
        self._rebuild_module_tab_ui()

    def _rebuild_module_tab_ui(self):
        for w in self.modules_tab_parent.winfo_children():
            w.destroy()

        s = ctk.CTkScrollableFrame(self.modules_tab_parent, fg_color="transparent")
        s.pack(fill="both", expand=True, padx=8, pady=8)

        ctk.CTkLabel(s, text="Attack Modules (Single Bot Mode)", font=ctk.CTkFont(size=14, weight="bold"),
                    text_color="#ff3333").pack(anchor="w")
        ctk.CTkLabel(s, text="Toggle which attacks to run. Multi-bot modules are assigned in the Multi Bots tab.",
                    text_color="#888", font=ctk.CTkFont(size=9)).pack(anchor="w", pady=(0, 10))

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
        }

        self.module_vars = {}
        available_mods = self._get_available_modules() # e.g. ["", "nuke", "dm", ...]
        
        # Filter out empty string
        mod_keys = [m for m in available_mods if m]

        grid = ctk.CTkFrame(s, fg_color="transparent")
        grid.pack(fill="both", expand=True)

        for i, key in enumerate(mod_keys):
            row, col = i // 2, i % 2
            card = ctk.CTkFrame(grid, fg_color="#13161a", corner_radius=6, border_width=1, border_color="#282c34")
            card.grid(row=row, column=col, sticky="ew", padx=4, pady=4)
            grid.columnconfigure(col, weight=1)

            name, desc = std_info.get(key, (key.upper(), "Custom user-defined module."))
            
            var = ctk.BooleanVar(value=self.config.get("modules", {}).get(key, False))
            self.module_vars[key] = var
            ctk.CTkCheckBox(card, text=name, variable=var, fg_color="#ff3333", hover_color="#ff5555",
                          font=ctk.CTkFont(size=11, weight="bold")).pack(anchor="w", padx=10, pady=(6, 2))
            ctk.CTkLabel(card, text=desc, text_color="#888", font=ctk.CTkFont(size=8), wraplength=300).pack(anchor="w", padx=10, pady=(0, 6))

    # ====================== CONSOLE ======================
    def _build_console_tab(self, parent):
        ctk.CTkLabel(parent, text="Console", font=ctk.CTkFont(size=12, weight="bold"), text_color="#ff3333").pack(anchor="w", pady=(5, 3))
        f = ctk.CTkFrame(parent, fg_color="#050505", corner_radius=4)
        f.pack(fill="both", expand=True, pady=(0, 5))
        self.console = ctk.CTkTextbox(f, bg_color="#050505", text_color="#00ff41", font=ctk.CTkFont(family="Consolas", size=9), state="disabled")
        self.console.pack(fill="both", expand=True, padx=2, pady=2)
        br = ctk.CTkFrame(parent, fg_color="transparent")
        br.pack(fill="x")
        ctk.CTkButton(br, text="Clear", command=self._clear_con, fg_color="#262c36", font=ctk.CTkFont(size=8)).pack(side="left", padx=2)
        ctk.CTkButton(br, text="STOP ALL", fg_color="#ff3333", font=ctk.CTkFont(size=10, weight="bold"), command=self._stop_all).pack(side="right")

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
        default_mods = ["", "nuke", "dm", "webhook", "chaos", "purge", "silent", "loop", "clean"]
        if not os.path.exists(self.active_functions_dir):
            return default_mods
        try:
            files = os.listdir(self.active_functions_dir)
            py_files = []
            for f in files:
                if f.endswith(".py") and f != "settings.py" and not f.startswith("__"):
                    py_files.append(f[:-3])  # strip .py extension
            py_files = sorted(list(set(py_files)))
            return [""] + py_files
        except Exception as e:
            self._log(f"[WARN] Error scanning modules folder: {e}\n")
            return default_mods

    def _build_menu_bar(self):
        menubar = tk.Menu(self)
        
        filemenu = tk.Menu(menubar, tearoff=0)
        filemenu.add_command(label="Open Config...", command=self._menu_open_config)
        filemenu.add_command(label="Save Config", command=self._save_config)
        filemenu.add_command(label="Save Config As...", command=self._menu_save_config_as)
        filemenu.add_separator()
        filemenu.add_command(label="Select Config Folder...", command=self._menu_select_config_folder)
        filemenu.add_command(label="Select Modules Folder...", command=self._menu_select_modules_folder)
        filemenu.add_separator()
        filemenu.add_command(label="Exit", command=self.destroy)
        
        menubar.add_cascade(label="File", menu=filemenu)
        self.configure(menu=menubar)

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
            self.status.configure(text="Config Loaded")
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
        return {
            "token": self.config.get("token", ""),
            "server_name": self.server_entry.get().strip(),
            "server_icon_path": self.icon_path.get().strip(),
            "channel_name": self.chan_name.get().strip(),
            "channel_count": self._parse_cc(),
            "dm_messages": [l.strip() for l in self.dm_msgs.get("1.0","end").split("\n") if l.strip()],
            "channel_messages": [l.strip() for l in self.ch_msgs.get("1.0","end").split("\n") if l.strip()],
            "webhook_messages": [l.strip() for l in self.wh_msgs.get("1.0","end").split("\n") if l.strip()],
            "webhook_name": self.wh_name.get().strip(),
            "modules": {k: v.get() for k, v in self.module_vars.items()},
            "bots": self.config.get("bots", [])
        }

    def _parse_cc(self):
        try:
            return max(1, min(int(self.chan_count.get().strip()), 250))
        except:
            return 250

    def _save_config(self, quiet=False):
        data = self._collect()
        self._log(f"[DEBUG] Saving config - server_icon_path: {data.get('server_icon_path', 'N/A')}\n")
        clean = []
        for b in data.get("bots", []):
            clean.append({"token": b.get("token",""), "name": b.get("name",""), "valid": b.get("valid",False),
                          "bot_id": b.get("bot_id"), "guilds": b.get("guilds",[]), "assigned_module": b.get("assigned_module","")})
        data["bots"] = clean

        config_dir = os.path.dirname(self.active_config_path)
        if config_dir:
            os.makedirs(config_dir, exist_ok=True)
        self._log(f"[INFO] Attempting to save config to: {self.active_config_path}\n")
        try:
            with open(self.active_config_path, "w") as f:
                json.dump(data, f, indent=2)
            if not quiet:
                self.status.configure(text="Saved!")
            self._log(f"[INFO] Successfully saved config to: {self.active_config_path}\n")
            return True
        except PermissionError as e:
            error_msg = f"Permission denied: Could not save config to {self.active_config_path}. Please choose a different, writable location.\nError: {e}"
            self._log(f"[ERROR] {error_msg}\n")
            if not quiet:
                messagebox.showerror("Save Error", error_msg)
                self.status.configure(text="Save Error!")
            return False
        except Exception as e:
            self._log(f"[ERROR] Failed to save config to {self.active_config_path}: {e}\n")
            if not quiet:
                self.status.configure(text=f"Error saving: {e}")
            return False

    def _simulate_launch(self):
        valid = [b for b in self.config.get("bots",[]) if b.get("valid") and b.get("assigned_module")]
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
        self.status.configure(text=f"Running {len(valid)} bot(s)")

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
                    process_cwd = sys._MEIPASS # For PyInstaller, set CWD to the temporary extraction path
                    env["PYI_MEIPASS"] = sys._MEIPASS
                else:
                    process_cwd = self.active_functions_dir # Use actual functions dir in dev mode
                self._log(f"[DEBUG] Launching bot {b['name']} with env: CONFIG_PATH={env.get('CONFIG_PATH')}, ACTIVE_FUNCTIONS_DIR={env.get('ACTIVE_FUNCTIONS_DIR')}, PYI_MEIPASS={env.get('PYI_MEIPASS')}, CWD={process_cwd}\n")
                p = subprocess.Popen([sys.executable, "-u", script], cwd=process_cwd,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    bufsize=0, encoding="utf-8", errors="replace", env=env)
                self.running_processes[f"{b['name']}_{b['assigned_module']}"] = p
                self.after(0, lambda n=b['name'], m=b['assigned_module']: self._log(f"[{n}] Started {m}.py\n"))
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
            try:
                proc.terminate()
                proc.kill()
                self._log(f"[STOPPED] {name}\n")
            except:
                pass
        self.running_processes.clear()
        self.status.configure(text="Stopped")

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
            "server_name": "", # Changed to blank
            "server_icon_path": "",
            "channel_name": "", # Changed to blank
            "channel_count": 0, # Changed to 0
            "dm_messages": [], # Changed to empty list
            "channel_messages": [], # Changed to empty list
            "webhook_messages": [], # Changed to empty list
            "webhook_name": "", # Changed to blank
            "modules": {
                "nuke": False,
                "dm": False,
                "webhook": False,
                "chaos": False,
                "purge": False,
                "silent": False,
                "loop": False,
                "clean": False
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
        sys.exit(0) # IMPORTANT: Exit this child process after running the module.

    else:
        # This is the main GUI application. Proceed with GUI initialization.
        # Ensure the functions directory exists (safe with exist_ok=True).
        # In a bundled app, FUNCTIONS_DIR points to a temporary PyInstaller-managed location.
        os.makedirs(FUNCTIONS_DIR, exist_ok=True)
        app = ConfigBuilder()
        app.mainloop()
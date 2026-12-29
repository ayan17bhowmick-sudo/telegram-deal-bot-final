from __future__ import annotations

import logging
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, scrolledtext, ttk

from src.bot import run_deal_bot
from src.config import AppConfig, FeedSource, load_settings, save_app_config, save_env_values
from src.feeds import fetch_feed
from src.telegram_client import TelegramClient

logger = logging.getLogger(__name__)

FEED_PRESETS: dict[str, tuple[str, str]] = {
    "Cuelinks Live India Deals (API)": (
        "https://developers.cuelinks.com/pub_api/v3/offers?offer_type=deal&per_page=100",
        "cuelinks_offers",
    ),
    "Cuelinks Live India Coupons (API)": (
        "https://developers.cuelinks.com/pub_api/v3/offers?offer_type=coupon&per_page=100",
        "cuelinks_offers",
    ),
    "Steam Hot Deals (No $0 freebies)": (
        "https://www.cheapshark.com/api/1.0/deals?onSale=1&storeID=1&lowerPrice=1&sortBy=Deal%20Rating&pageSize=20",
        "cheapshark",
    ),
    "Dealsmagnet India Deals (RSS - test only)": ("https://www.dealsmagnet.com/feed", "rss"),
    "Slickdeals Frontpage (RSS - test only)": ("https://feeds.feedburner.com/SlickdealsnetUP", "rss"),
}


def _app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


class DealBotGUI(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Telegram Deal Bot — Fast Setup & Control ($0)")
        self.geometry("920x720")
        self.minsize(780, 620)

        self.root_dir = _app_root()
        self.settings = load_settings(project_root=self.root_dir)
        self.feeds: list[FeedSource] = list(self.settings.app.feeds)
        self._stop_loop = threading.Event()
        self._loop_thread: threading.Thread | None = None

        self._build_ui()
        self._load_into_widgets()

    def _build_ui(self) -> None:
        notebook = ttk.Notebook(self)
        notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        # ---- Tab 1: Quick Setup ----
        tab_setup = ttk.Frame(notebook, padding=12)
        notebook.add(tab_setup, text="1. Setup (Telegram & Affiliate)")

        tg_box = ttk.LabelFrame(tab_setup, text="Telegram Bot (Free via @BotFather)", padding=10)
        tg_box.pack(fill=tk.X, pady=(0, 10))

        self.var_bot_token = tk.StringVar()
        self.var_chat_id = tk.StringVar()
        self.var_admin_chat_id = tk.StringVar()
        self.var_channel_title = tk.StringVar()
        self.var_show_token = tk.BooleanVar(value=False)

        ttk.Label(tg_box, text="Bot Token:").grid(row=0, column=0, sticky=tk.W, pady=4)
        self.entry_token = ttk.Entry(tg_box, textvariable=self.var_bot_token, width=54, show="*")
        self.entry_token.grid(row=0, column=1, sticky=tk.EW, padx=8, pady=4)
        ttk.Checkbutton(
            tg_box,
            text="Show",
            variable=self.var_show_token,
            command=lambda: self.entry_token.configure(show="" if self.var_show_token.get() else "*"),
        ).grid(row=0, column=2, sticky=tk.W)

        ttk.Label(tg_box, text="Channel (@name or -100...):").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(tg_box, textvariable=self.var_chat_id, width=54).grid(row=1, column=1, sticky=tk.EW, padx=8, pady=4)

        ttk.Label(tg_box, text="Channel Display Title:").grid(row=2, column=0, sticky=tk.W, pady=4)
        ttk.Entry(tg_box, textvariable=self.var_channel_title, width=54).grid(
            row=2, column=1, sticky=tk.EW, padx=8, pady=4
        )
        ttk.Button(tg_box, text="Test Bot & Send Hello", command=self.test_telegram).grid(
            row=2, column=2, padx=(4, 0)
        )

        ttk.Label(tg_box, text="Admin Chat ID (optional DM):").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Entry(tg_box, textvariable=self.var_admin_chat_id, width=54).grid(
            row=3, column=1, sticky=tk.EW, padx=8, pady=4
        )
        ttk.Label(tg_box, text="Alerts & weekly ₹ report").grid(row=3, column=2, sticky=tk.W, padx=(4, 0))
        tg_box.columnconfigure(1, weight=1)

        aff_box = ttk.LabelFrame(tab_setup, text="Affiliate Monetization (Free — pick one)", padding=10)
        aff_box.pack(fill=tk.X, pady=(0, 10))

        self.var_aff_mode = tk.StringVar(value="none")
        self.var_amz_tag = tk.StringVar()
        self.var_cuelinks_key = tk.StringVar()
        self.var_aff_template = tk.StringVar()

        ttk.Label(aff_box, text="Mode:").grid(row=0, column=0, sticky=tk.W, pady=4)
        combo_mode = ttk.Combobox(
            aff_box,
            textvariable=self.var_aff_mode,
            values=["none", "amazon_tag", "cuelinks", "template"],
            state="readonly",
            width=18,
        )
        combo_mode.grid(row=0, column=1, sticky=tk.W, padx=8, pady=4)
        ttk.Label(
            aff_box, text="Use 'none' for testing, 'cuelinks' for Flipkart/Myntra/Amazon, or 'amazon_tag' for Amazon.in."
        ).grid(row=0, column=2, sticky=tk.W)

        ttk.Label(aff_box, text="Amazon.in Tag:").grid(row=1, column=0, sticky=tk.W, pady=4)
        ttk.Entry(aff_box, textvariable=self.var_amz_tag, width=40).grid(
            row=1, column=1, columnspan=2, sticky=tk.EW, padx=8, pady=4
        )

        ttk.Label(aff_box, text="Cuelinks API Key (v3):").grid(row=2, column=0, sticky=tk.W, pady=4)
        ttk.Entry(aff_box, textvariable=self.var_cuelinks_key, width=40, show="*").grid(
            row=2, column=1, columnspan=2, sticky=tk.EW, padx=8, pady=4
        )

        ttk.Label(aff_box, text="Custom URL Template:").grid(row=3, column=0, sticky=tk.W, pady=4)
        ttk.Entry(aff_box, textvariable=self.var_aff_template, width=40).grid(
            row=3, column=1, columnspan=2, sticky=tk.EW, padx=8, pady=4
        )
        ttk.Label(aff_box, text="Example: https://your-redirect.example/?url={url}").grid(
            row=4, column=1, columnspan=2, sticky=tk.W, padx=8
        )
        aff_box.columnconfigure(2, weight=1)

        ai_box = ttk.LabelFrame(tab_setup, text="Optional: Free Gemini API Deal Summaries", padding=10)
        ai_box.pack(fill=tk.X, pady=(0, 10))

        self.var_gemini_key = tk.StringVar()
        self.var_enable_gemini = tk.BooleanVar(value=False)

        ttk.Label(ai_box, text="Gemini API Key:").grid(row=0, column=0, sticky=tk.W, pady=4)
        ttk.Entry(ai_box, textvariable=self.var_gemini_key, width=54, show="*").grid(
            row=0, column=1, sticky=tk.EW, padx=8, pady=4
        )
        ttk.Checkbutton(ai_box, text="Polish deal captions with Gemini Free", variable=self.var_enable_gemini).grid(
            row=1, column=1, sticky=tk.W, padx=8, pady=2
        )
        ai_box.columnconfigure(1, weight=1)

        ttk.Button(tab_setup, text="Save All Settings (.env & config.yaml)", command=self.save_all).pack(
            anchor=tk.E, pady=(4, 0)
        )

        # ---- Tab 2: Feeds & Filters ----
        tab_feeds = ttk.Frame(notebook, padding=12)
        notebook.add(tab_feeds, text="2. Feeds & Filters")

        preset_row = ttk.Frame(tab_feeds)
        preset_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(preset_row, text="Quick preset:").pack(side=tk.LEFT)
        self.var_preset = tk.StringVar(value=next(iter(FEED_PRESETS.keys())))
        ttk.Combobox(
            preset_row, textvariable=self.var_preset, values=list(FEED_PRESETS.keys()), state="readonly", width=36
        ).pack(side=tk.LEFT, padx=6)
        ttk.Button(preset_row, text="Add Preset Feed", command=self.add_preset_feed).pack(side=tk.LEFT)

        custom_row = ttk.Frame(tab_feeds)
        custom_row.pack(fill=tk.X, pady=(0, 6))
        self.var_feed_name = tk.StringVar()
        self.var_feed_url = tk.StringVar()
        self.var_feed_type = tk.StringVar(value="rss")
        ttk.Label(custom_row, text="Name:").pack(side=tk.LEFT)
        ttk.Entry(custom_row, textvariable=self.var_feed_name, width=20).pack(side=tk.LEFT, padx=4)
        ttk.Label(custom_row, text="URL:").pack(side=tk.LEFT)
        ttk.Entry(custom_row, textvariable=self.var_feed_url, width=40).pack(side=tk.LEFT, padx=4, fill=tk.X, expand=True)
        ttk.Combobox(
            custom_row,
            textvariable=self.var_feed_type,
            values=["cuelinks_offers", "rss", "cheapshark", "json"],
            state="readonly",
            width=15,
        ).pack(side=tk.LEFT, padx=4)
        ttk.Button(custom_row, text="Add", command=self.add_custom_feed).pack(side=tk.LEFT)

        self.listbox_feeds = tk.Listbox(tab_feeds, height=8, exportselection=False)
        self.listbox_feeds.pack(fill=tk.X, pady=(0, 6))

        fbtn = ttk.Frame(tab_feeds)
        fbtn.pack(fill=tk.X, pady=(0, 10))
        ttk.Button(fbtn, text="Toggle ON/OFF", command=self.toggle_selected_feed).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(fbtn, text="Test Selected Feed", command=self.test_selected_feed).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(fbtn, text="Remove Selected", command=self.remove_selected_feed).pack(side=tk.LEFT)

        flt_box = ttk.LabelFrame(tab_feeds, text="Filters & Card Formatting", padding=10)
        flt_box.pack(fill=tk.X)

        self.var_include = tk.StringVar()
        self.var_exclude = tk.StringVar()
        self.var_min_disc = tk.StringVar()
        self.var_max_posts = tk.StringVar()
        self.var_interval = tk.StringVar()
        self.var_btn_text = tk.StringVar()
        self.var_footer = tk.StringVar()
        self.var_include_images = tk.BooleanVar(value=True)
        self.var_share_btn = tk.BooleanVar(value=True)
        self.var_include_hashtags = tk.BooleanVar(value=True)
        self.var_skip_unaff = tk.BooleanVar(value=True)
        self.var_quiet_enabled = tk.BooleanVar(value=True)
        self.var_quiet_start = tk.StringVar(value="23:30")
        self.var_quiet_end = tk.StringVar(value="07:30")
        self.var_max_per_day = tk.StringVar(value="15")
        self.var_fuzzy_days = tk.StringVar(value="7")
        self.var_weekly_report = tk.BooleanVar(value=True)

        ttk.Label(flt_box, text="Include Keywords (optional, comma-sep):").grid(row=0, column=0, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_include).grid(row=0, column=1, columnspan=3, sticky=tk.EW, padx=8, pady=3)

        ttk.Label(flt_box, text="Exclude Keywords (comma-sep):").grid(row=1, column=0, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_exclude).grid(row=1, column=1, columnspan=3, sticky=tk.EW, padx=8, pady=3)

        ttk.Label(flt_box, text="Min Discount %:").grid(row=2, column=0, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_min_disc, width=8).grid(row=2, column=1, sticky=tk.W, padx=8, pady=3)
        ttk.Label(flt_box, text="Max Posts / Run:").grid(row=2, column=2, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_max_posts, width=8).grid(row=2, column=3, sticky=tk.W, padx=8, pady=3)

        ttk.Label(flt_box, text="Local Loop Interval (min):").grid(row=3, column=0, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_interval, width=8).grid(row=3, column=1, sticky=tk.W, padx=8, pady=3)
        ttk.Label(flt_box, text="Button Text:").grid(row=3, column=2, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_btn_text, width=18).grid(row=3, column=3, sticky=tk.W, padx=8, pady=3)

        ttk.Label(flt_box, text="Footer (HTML allowed):").grid(row=4, column=0, sticky=tk.W, pady=3)
        ttk.Entry(flt_box, textvariable=self.var_footer).grid(row=4, column=1, columnspan=3, sticky=tk.EW, padx=8, pady=3)

        ttk.Label(flt_box, text="Quiet Hours IST (start / end):").grid(row=5, column=0, sticky=tk.W, pady=3)
        qrow = ttk.Frame(flt_box)
        qrow.grid(row=5, column=1, sticky=tk.W, padx=8, pady=3)
        ttk.Entry(qrow, textvariable=self.var_quiet_start, width=6).pack(side=tk.LEFT)
        ttk.Label(qrow, text=" to ").pack(side=tk.LEFT)
        ttk.Entry(qrow, textvariable=self.var_quiet_end, width=6).pack(side=tk.LEFT)

        ttk.Label(flt_box, text="Max / Day  |  Fuzzy Days:").grid(row=5, column=2, sticky=tk.W, pady=3)
        caprow = ttk.Frame(flt_box)
        caprow.grid(row=5, column=3, sticky=tk.W, padx=8, pady=3)
        ttk.Entry(caprow, textvariable=self.var_max_per_day, width=5).pack(side=tk.LEFT)
        ttk.Label(caprow, text="  /  ").pack(side=tk.LEFT)
        ttk.Entry(caprow, textvariable=self.var_fuzzy_days, width=5).pack(side=tk.LEFT)

        chk_row1 = ttk.Frame(flt_box)
        chk_row1.grid(row=6, column=0, columnspan=4, sticky=tk.W, pady=(4, 0))
        ttk.Checkbutton(chk_row1, text="Include product/store images", variable=self.var_include_images).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Checkbutton(chk_row1, text="Add Share Deal button", variable=self.var_share_btn).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Checkbutton(chk_row1, text="Auto hashtags", variable=self.var_include_hashtags).pack(side=tk.LEFT)

        chk_row2 = ttk.Frame(flt_box)
        chk_row2.grid(row=7, column=0, columnspan=4, sticky=tk.W, pady=(2, 0))
        ttk.Checkbutton(chk_row2, text="IST Quiet Hours", variable=self.var_quiet_enabled).pack(
            side=tk.LEFT, padx=(0, 14)
        )
        ttk.Checkbutton(
            chk_row2, text="Skip non-paying links (affiliated=false)", variable=self.var_skip_unaff
        ).pack(side=tk.LEFT, padx=(0, 14))
        ttk.Checkbutton(chk_row2, text="Weekly ₹ report DM", variable=self.var_weekly_report).pack(side=tk.LEFT)

        flt_box.columnconfigure(1, weight=1)
        flt_box.columnconfigure(3, weight=1)

        ttk.Button(tab_feeds, text="Save Feeds & Filters", command=self.save_all).pack(anchor=tk.E, pady=(8, 0))

        # ---- Tab 3: Run & 24/7 Cloud ----
        tab_run = ttk.Frame(notebook, padding=12)
        notebook.add(tab_run, text="3. Preview, Run & 24/7 Cloud")

        ctrl = ttk.Frame(tab_run)
        ctrl.pack(fill=tk.X, pady=(0, 8))
        ttk.Button(ctrl, text="Preview Deals (Dry Run)", command=lambda: self.start_run(dry_run=True)).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        ttk.Button(ctrl, text="Post New Deals Now", command=lambda: self.start_run(dry_run=False)).pack(
            side=tk.LEFT, padx=(0, 8)
        )
        self.btn_loop = ttk.Button(ctrl, text="Start Local Auto-Loop", command=self.toggle_local_loop)
        self.btn_loop.pack(side=tk.LEFT, padx=(0, 8))
        ttk.Button(ctrl, text="Show GitHub 24/7 Secrets Guide", command=self.show_github_guide).pack(side=tk.LEFT)

        self.txt_log = scrolledtext.ScrolledText(tab_run, wrap=tk.WORD, state=tk.DISABLED)
        self.txt_log.pack(fill=tk.BOTH, expand=True)

        self.status_bar = ttk.Label(self, text="Ready — fill in Tab 1, save, and click Test Bot!", relief=tk.SUNKEN, anchor=tk.W)
        self.status_bar.pack(fill=tk.X, side=tk.BOTTOM)

    def _log(self, text: str) -> None:
        def _append() -> None:
            self.txt_log.configure(state=tk.NORMAL)
            self.txt_log.insert(tk.END, text + "\n")
            self.txt_log.see(tk.END)
            self.txt_log.configure(state=tk.DISABLED)

        self.after(0, _append)

    def _set_status(self, text: str) -> None:
        self.after(0, lambda: self.status_bar.configure(text=text))

    def _load_into_widgets(self) -> None:
        s = self.settings
        self.var_bot_token.set(s.telegram_bot_token)
        self.var_chat_id.set(s.telegram_chat_id)
        self.var_admin_chat_id.set(s.admin_chat_id)
        self.var_channel_title.set(s.app.bot.channel_title)

        self.var_aff_mode.set(s.affiliate_mode)
        self.var_amz_tag.set(s.amazon_in_tag)
        self.var_cuelinks_key.set(s.cuelinks_api_key)
        self.var_aff_template.set(s.affiliate_url_template)

        self.var_gemini_key.set(s.gemini_api_key)
        self.var_enable_gemini.set(s.enable_gemini_polish)

        self.var_include.set(", ".join(s.app.bot.include_keywords))
        self.var_exclude.set(", ".join(s.app.bot.exclude_keywords))
        self.var_min_disc.set(str(s.app.bot.min_discount_percent))
        self.var_max_posts.set(str(s.app.bot.max_posts_per_run))
        self.var_interval.set(str(s.app.bot.local_interval_minutes))
        self.var_btn_text.set(s.app.bot.button_text)
        self.var_footer.set(s.app.bot.footer)
        self.var_include_images.set(s.app.bot.include_images)
        self.var_share_btn.set(s.app.bot.share_button_enabled)
        self.var_include_hashtags.set(s.app.bot.include_hashtags)
        self.var_skip_unaff.set(s.app.bot.skip_unaffiliated)
        self.var_quiet_enabled.set(s.app.bot.quiet_hours_enabled)
        self.var_quiet_start.set(s.app.bot.quiet_hours_start)
        self.var_quiet_end.set(s.app.bot.quiet_hours_end)
        self.var_max_per_day.set(str(s.app.bot.max_posts_per_day))
        self.var_fuzzy_days.set(str(s.app.bot.fuzzy_dedupe_days))
        self.var_weekly_report.set(s.app.bot.weekly_report_enabled)
        self._refresh_feeds_list()

    def _refresh_feeds_list(self) -> None:
        self.listbox_feeds.delete(0, tk.END)
        for f in self.feeds:
            state = "ON " if f.enabled else "OFF"
            self.listbox_feeds.insert(tk.END, f"[{state}] ({f.type}) {f.name} — {f.url}")

    def _parse_csv(self, text: str) -> list[str]:
        return [x.strip() for x in text.split(",") if x.strip()]

    def save_all(self, *, silent: bool = False) -> bool:
        try:
            min_disc = int(self.var_min_disc.get().strip() or "0")
            max_posts = max(1, int(self.var_max_posts.get().strip() or "5"))
            interval = max(5, int(self.var_interval.get().strip() or "30"))
            max_per_day = max(0, int(self.var_max_per_day.get().strip() or "15"))
            fuzzy_days = max(0, int(self.var_fuzzy_days.get().strip() or "7"))
        except ValueError:
            messagebox.showerror(
                "Invalid Number",
                "Min Discount, Max Posts, Interval, Max / Day, and Fuzzy Days must be whole numbers.",
            )
            return False

        save_env_values(
            self.root_dir / ".env",
            {
                "TELEGRAM_BOT_TOKEN": self.var_bot_token.get().strip(),
                "TELEGRAM_CHAT_ID": self.var_chat_id.get().strip(),
                "ADMIN_CHAT_ID": self.var_admin_chat_id.get().strip(),
                "AFFILIATE_MODE": self.var_aff_mode.get().strip(),
                "AMAZON_IN_TAG": self.var_amz_tag.get().strip(),
                "CUELINKS_API_KEY": self.var_cuelinks_key.get().strip(),
                "AFFILIATE_URL_TEMPLATE": self.var_aff_template.get().strip(),
                "GEMINI_API_KEY": self.var_gemini_key.get().strip(),
                "ENABLE_GEMINI_POLISH": "true" if self.var_enable_gemini.get() else "false",
            },
        )

        new_cfg = AppConfig(
            bot={
                "channel_title": self.var_channel_title.get().strip() or "Daily Deals Alert",
                "min_discount_percent": max(0, min(99, min_disc)),
                "max_posts_per_run": max_posts,
                "local_interval_minutes": interval,
                "state_path": self.settings.app.bot.state_path,
                "max_state_items": self.settings.app.bot.max_state_items,
                "include_keywords": self._parse_csv(self.var_include.get()),
                "exclude_keywords": self._parse_csv(self.var_exclude.get()),
                "footer": self.var_footer.get().strip(),
                "button_text": self.var_btn_text.get().strip() or "Grab Deal Now",
                "include_images": self.var_include_images.get(),
                "share_button_enabled": self.var_share_btn.get(),
                "share_button_text": self.settings.app.bot.share_button_text or "📤 Share Deal",
                "include_hashtags": self.var_include_hashtags.get(),
                "quiet_hours_enabled": self.var_quiet_enabled.get(),
                "quiet_hours_start": self.var_quiet_start.get().strip() or "23:30",
                "quiet_hours_end": self.var_quiet_end.get().strip() or "07:30",
                "max_posts_per_day": max_per_day,
                "fuzzy_dedupe_days": fuzzy_days,
                "skip_unaffiliated": self.var_skip_unaff.get(),
                "alert_after_failures": self.settings.app.bot.alert_after_failures,
                "weekly_report_enabled": self.var_weekly_report.get(),
            },
            feeds=self.feeds,
        )
        save_app_config(self.root_dir / "config.yaml", new_cfg)
        self.settings = load_settings(project_root=self.root_dir)
        self._set_status("Saved .env and config.yaml!")
        if not silent:
            messagebox.showinfo("Saved", "Settings saved to .env and config.yaml.")
        return True

    def add_preset_feed(self) -> None:
        name = self.var_preset.get()
        url, ftype = FEED_PRESETS[name]
        self.feeds.append(FeedSource(name=name, url=url, type=ftype, enabled=True))  # type: ignore[arg-type]
        self._refresh_feeds_list()

    def add_custom_feed(self) -> None:
        name = self.var_feed_name.get().strip() or "Custom Feed"
        url = self.var_feed_url.get().strip()
        ftype = self.var_feed_type.get().strip() or "rss"
        if not url.startswith("http"):
            messagebox.showerror("Invalid URL", "Enter a full http(s):// feed URL.")
            return
        self.feeds.append(FeedSource(name=name, url=url, type=ftype, enabled=True))  # type: ignore[arg-type]
        self.var_feed_name.set("")
        self.var_feed_url.set("")
        self._refresh_feeds_list()

    def toggle_selected_feed(self) -> None:
        sel = self.listbox_feeds.curselection()
        if not sel:
            return
        idx = int(sel[0])
        self.feeds[idx].enabled = not self.feeds[idx].enabled
        self._refresh_feeds_list()
        self.listbox_feeds.selection_set(idx)

    def remove_selected_feed(self) -> None:
        sel = self.listbox_feeds.curselection()
        if not sel:
            return
        del self.feeds[int(sel[0])]
        self._refresh_feeds_list()

    def test_selected_feed(self) -> None:
        sel = self.listbox_feeds.curselection()
        if not sel:
            messagebox.showinfo("Select a feed", "Click a feed in the list first.")
            return
        self.save_all(silent=True)
        src = self.feeds[int(sel[0])]
        api_key = self.settings.cuelinks_api_key
        self._set_status(f"Testing feed: {src.name}...")

        def _worker() -> None:
            try:
                deals = fetch_feed(src, cuelinks_api_key=api_key)
                self._log(f"=== Feed Test: {src.name} ({len(deals)} items) ===")
                for d in deals[:5]:
                    disc = f" [{d.discount_percent}% OFF]" if d.discount_percent else ""
                    store = f" ({d.store})" if d.store else ""
                    self._log(f"  - {d.title}{store} {d.price_text}{disc}\n    {d.url}")
                self._set_status(f"Feed OK: {len(deals)} deals found.")
            except Exception as exc:
                self._log(f"FEED ERROR ({src.name}): {exc}")
                self._set_status("Feed test failed — see Log tab.")
                self.after(0, lambda: messagebox.showerror("Feed Error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()

    def test_telegram(self) -> None:
        if not self.save_all(silent=True):
            return
        token = self.settings.telegram_bot_token
        chat_id = self.settings.telegram_chat_id
        if not token:
            messagebox.showerror("Missing Token", "Paste your @BotFather Bot Token first.")
            return
        self._set_status("Testing Telegram bot...")

        def _worker() -> None:
            try:
                with TelegramClient(token) as tg:
                    me = tg.get_me()
                    msg = f"Connected bot: @{me.get('username')}"
                    if chat_id:
                        tg.send_message(
                            chat_id,
                            f"<b>✅ {self.settings.app.bot.channel_title} is live!</b>\n"
                            "Test message sent from your Deal Bot GUI.",
                        )
                        msg += f"\nSent test post to {chat_id}!"
                    self._log(msg)
                    self._set_status("Telegram test OK!")
                    self.after(0, lambda: messagebox.showinfo("Telegram Connected", msg))
            except Exception as exc:
                self._log(f"TELEGRAM ERROR: {exc}")
                self._set_status("Telegram test failed.")
                self.after(0, lambda: messagebox.showerror("Telegram Error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()

    def start_run(self, *, dry_run: bool) -> None:
        if not self.save_all(silent=True):
            return
        label = "Preview (Dry Run)" if dry_run else "Live Post"
        self._set_status(f"Running {label}...")
        self._log(f"=== {label} ===")

        def _worker() -> None:
            try:
                summary = run_deal_bot(self.settings, dry_run=dry_run)
                if summary.skipped_reason == "quiet_hours":
                    self._log("  Paused: inside IST Quiet Hours. No posts sent.")
                elif summary.skipped_reason == "daily_cap":
                    self._log("  Paused: daily post cap reached for today (IST). No posts sent.")
                else:
                    extras = []
                    if summary.fuzzy_skipped:
                        extras.append(f"Fuzzy dupes skipped: {summary.fuzzy_skipped}")
                    if summary.unaffiliated_skipped:
                        extras.append(f"Unaffiliated skipped: {summary.unaffiliated_skipped}")
                    extra_str = (" | " + " | ".join(extras)) if extras else ""
                    self._log(f"Matching deals: {summary.fetched_count} | New unseen: {summary.new_count}{extra_str}")
                if summary.weekly_report_sent:
                    self._log("  Sent weekly Cuelinks performance report DM to ADMIN_CHAT_ID.")
                if summary.admin_alerts_sent:
                    self._log(f"  Sent {summary.admin_alerts_sent} feed alert DM(s) to ADMIN_CHAT_ID.")
                for w in summary.warnings:
                    self._log(f"  WARN: {w}")
                for res in summary.posted:
                    disc = f" [{res.deal.discount_percent}% OFF]" if res.deal.discount_percent else ""
                    img_tag = " [IMG]" if res.image_url else ""
                    code_tag = f" [CODE:{res.deal.coupon_code}]" if res.deal.coupon_code else ""
                    self._log(f"  [{res.status.upper()}]{img_tag}{code_tag} {res.deal.title}{disc} -> {res.final_url}")
                    if res.image_url:
                        self._log(f"    IMG: {res.image_url}")
                    if res.error:
                        self._log(f"    ERROR: {res.error}")
                if getattr(summary, "expired_marked", 0):
                    self._log(f"  Marked {summary.expired_marked} expired post(s) with ❌ [EXPIRED].")
                if not summary.posted and not summary.skipped_reason:
                    self._log("  No new unseen deals matched your filters right now.")
                self._set_status(f"{label} finished ({len(summary.posted)} item(s)).")
            except Exception as exc:
                self._log(f"RUN ERROR: {exc}")
                self._set_status("Run failed — see log.")
                self.after(0, lambda: messagebox.showerror("Error", str(exc)))

        threading.Thread(target=_worker, daemon=True).start()

    def toggle_local_loop(self) -> None:
        if self._loop_thread and self._loop_thread.is_alive():
            self._stop_loop.set()
            self.btn_loop.configure(text="Start Local Auto-Loop")
            self._log("Stopping local auto-loop...")
            return

        if not self.save_all(silent=True):
            return
        self._stop_loop.clear()
        self.btn_loop.configure(text="Stop Local Auto-Loop")
        interval_s = self.settings.app.bot.local_interval_minutes * 60
        self._log(f"Started local auto-loop (every {self.settings.app.bot.local_interval_minutes} min).")

        def _loop() -> None:
            while not self._stop_loop.is_set():
                try:
                    summary = run_deal_bot(self.settings, dry_run=False)
                    if summary.skipped_reason:
                        self._log(f"[Auto-Loop] Paused ({summary.skipped_reason})")
                    else:
                        self._log(
                            f"[Auto-Loop] Matching={summary.fetched_count}, New={summary.new_count}, "
                            f"Posted={len([p for p in summary.posted if p.status == 'posted'])}"
                        )
                except Exception as exc:
                    self._log(f"[Auto-Loop ERROR] {exc}")
                if self._stop_loop.wait(interval_s):
                    break

        self._loop_thread = threading.Thread(target=_loop, daemon=True)
        self._loop_thread.start()

    def show_github_guide(self) -> None:
        guide = (
            "=== FREE 24/7 HOSTING ON GITHUB ACTIONS ($0) ===\n"
            "1. Create a PRIVATE GitHub repo and push this folder (including config.yaml & .github/workflows/deal_bot.yml).\n"
            "   (NEVER commit .env or .venv — secrets go in Step 2!)\n"
            "2. Open repo -> Settings -> Secrets and variables -> Actions -> New repository secret:\n"
            "     - TELEGRAM_BOT_TOKEN\n"
            "     - TELEGRAM_CHAT_ID\n"
            "     - ADMIN_CHAT_ID        (optional — error alerts & weekly ₹ report DM)\n"
            "     - AFFILIATE_MODE       (cuelinks)\n"
            "     - CUELINKS_API_KEY     (scopes: read:offers, read:campaigns, read:reports, write:links)\n"
            "3. Open repo -> Actions -> 'Telegram Deal Bot' -> Enable workflows -> Run workflow once.\n"
            "4. Done! The bot runs automatically every 30 minutes (24/7 free), updates state/, and marks expired offers ❌ [EXPIRED].\n"
        )
        self._log(guide)


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    app = DealBotGUI()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

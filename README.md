<!-- LIVE_HUB_BANNER -->
## Live Deals Hub & Free Telegram Alerts (India)

- **Telegram Channel:** [@dailyhotdeals_in](https://t.me/dailyhotdeals_in) — *Daily verified Indian skincare, fragrance, grooming & wellness deals* (official multi-use brand coupons & B1G1 offers, auto-expired when ended).
- **Live Deals Hub:** [Browse Active Offers](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/)
- **Tracked Brand Coupon Pages:** [Plum, Dot & Key, Nykaa, Beardo, HealthKart & more](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/brands/index.html)
- **Free Price/ml Calculator & Sale Calendar:** [Check Wait-or-Buy Before Checkout](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/tools.html)
- **Machine-Readable Feeds:** [RSS 2.0 (WebSub)](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/feed.xml) · [JSON Feed 1.1](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/feed.json) · [Public JSON API](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/deals.json) · [llms.txt](https://ayan17bhowmick-sudo.github.io/telegram-deal-bot-final/llms.txt)

---

# Telegram Affiliate Deal Bot (`$0` / Set-and-Leave)

Automated **`$0`** deal & price-drop channel bot with a **3-tab Setup & Control GUI** and **free 24/7 GitHub Actions hosting** (runs even when your laptop is off).

## Fast Setup (5 Minutes — Zero Command Typing!)

### 1. Double-click `run_deal_bot.bat`
- On first launch it automatically creates `.venv`, installs free packages, creates `.env`, and opens the **Setup GUI**.
- *(Optional)* Double-click `build_exe.bat` later if you want a standalone `TelegramDealBot.exe` icon.

### 2. Create your free Telegram Bot & Channel
1. Open Telegram → message **`@BotFather`** → send `/newbot` → copy the **Bot Token**.
2. Create a new **Telegram Channel** (public like `@mybestdealsindia` or private).
3. Open **Channel Settings → Administrators → Add Admin** → add your new bot with **Post Messages** enabled.

### 3. Fill in Tab 1 (`Setup`) inside the GUI
- Paste your **Bot Token** and **Channel `@name`** (or numeric `-100...` chat ID for private channels).
- Click **`Test Bot & Send Hello`** — you'll see a confirmation message appear in your channel right away!
- Pick an **Affiliate Mode** (free):
  - **`none`** — great for testing immediately while awaiting affiliate approval.
  - **`cuelinks`** — official free [Cuelinks API v3](https://developers.cuelinks.com/docs) (monetizes Amazon, Flipkart, Myntra, Ajio, etc. from one account!).
  - **`amazon_tag`** — appends `?tag=YOUR_TAG-21` to `amazon.in` links automatically.
  - **`template`** — wrap any URL using `{url}` (e.g., for EarnKaro/Impact/custom redirects).
- *(Optional)* Paste your free **Gemini API Key** to write crisp 1-line deal summaries.
- Click **`Save All Settings`**.

### 4. Pick feeds & filters in Tab 2 (`Feeds & Filters`)
- Built-in presets included: **CheapShark PC Game Deals (JSON)**, **Reddit IndianGaming**, **Reddit IndiaDeals**, **Reddit Deals**, **Slickdeals Frontpage**.
- Paste any custom **RSS / Atom / JSON** feed URL (e.g., Google Alerts RSS, RSS.app feeds for DesiDime, or niche deal pages).
- Click **`Test Selected Feed`** to inspect live items immediately.
- Set **Include/Exclude keywords** (e.g., `helmet, bike, dashcam, laptop`), **Min Discount %**, and **Max Posts / Run**, then click **`Save Feeds & Filters`**.

### 5. Preview, Test & Go 24/7 (Tab 3)
- Click **`Preview Deals (Dry Run)`** to inspect exact deal cards and converted affiliate URLs.
- Click **`Post New Deals Now`** to send your first real batch.
- Use **`Start Local Auto-Loop`** while testing on your PC, **OR** run **24/7 for `$0` with your laptop OFF** on GitHub Actions:
  1. Push this folder to a **private** GitHub repository.
  2. Go to **Settings → Secrets and variables → Actions** and add:
     - `TELEGRAM_BOT_TOKEN`
     - `TELEGRAM_CHAT_ID`
     - `AFFILIATE_MODE` (`none` / `amazon_tag` / `cuelinks` / `template`)
     - `AMAZON_IN_TAG`, `CUELINKS_API_KEY`, `AFFILIATE_URL_TEMPLATE`, `GEMINI_API_KEY`, `ENABLE_GEMINI_POLISH` (as needed)
  3. Open **Actions → Telegram Deal Bot → Run workflow** once to verify.
  4. GitHub automatically runs it **every 30 minutes**, posts fresh unseen deals, and saves `state/posted_deals.json` so nothing is ever posted twice!

## CLI Commands (optional)
```bash
python -m src.cli test-telegram --send
python -m src.cli dry-run
python -m src.cli run
python -m src.cli test-feed "https://www.cheapshark.com/api/1.0/deals?onSale=1&pageSize=5" --type cheapshark
```

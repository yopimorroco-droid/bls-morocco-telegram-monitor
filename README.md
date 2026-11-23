---
title: BLS Morocco Telegram Monitor
emoji: 🔔
colorFrom: blue
colorTo: green
sdk: docker
app_port: 8080
pinned: false
---

# BLS Morocco Telegram Appointment Alert Monitor

A standalone Python service that sends formatted BLS Spain Morocco visa appointment alerts to a Telegram channel or supergroup (such as `-1004293946837`), backed by:

- **All 6 BLS Morocco centers**: Casablanca, Rabat, Tangier, Tetouan, Nador, and Agadir
- **SQLite state tracking & smart deduplication**: alerts immediately when slots open or new dates appear, suppresses spam within a configurable cooldown window, and retries cleanly if Telegram delivery fails
- **Authenticated HTTP Webhook API (FastAPI)**: push availability observations or operational notices (e.g., session expired / CAPTCHA attention needed) from your own manual/browser-assisted workflow or authorized feed
- **Pluggable Checker Interface (`BaseChecker`)**: includes a `mock` checker for end-to-end testing and an authorized `http_json` checker that automatically backs off and notifies admins if it encounters HTTP 403/429 or a verification challenge
- **Rich Telegram Bot API messages**: HTML-formatted alerts with Morocco local time (`Africa/Casablanca`), inline button to the official BLS portal, rate-limit (`429`) retry handling, and `DRY_RUN` mode

> **Compliance note:** The official BLS Spain Morocco portal gates its login and booking calendar behind CAPTCHAs and anti-bot checks. This project intentionally does **not** include CAPTCHA solvers or anti-bot/WAF bypasses. Use the webhook endpoints with your own human-in-the-loop workflow or connect an authorized data feed via `BaseChecker`.

---

## 1. Set Up Your Telegram Bot & Channel

1. Open [@BotFather](https://t.me/BotFather) on Telegram, run `/newbot`, and copy your **Bot Token**.
2. Open your target Telegram channel or supergroup (for example, a channel URL like `https://web.telegram.org/a/#-1004293946837` corresponds to `TELEGRAM_CHAT_ID=-1004293946837`).
3. Add your bot to the channel/group as an **Administrator** with permission to **Post Messages**.
4. *(Tip for finding a chat ID if you don't have one yet)*: Post a message in the channel/group or forward one to `@RawDataBot` / `@userinfobot`, or inspect `https://api.telegram.org/bot<TOKEN>/getUpdates`. Channels and supergroups start with `-100`.

---

## 2. Install & Configure

```powershell
# Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# Install dependencies
pip install -r requirements.txt

# Copy example configuration
Copy-Item .env.example .env
```

Edit `.env` and fill in your credentials:

```env
TELEGRAM_BOT_TOKEN=123456789:your-real-bot-token
TELEGRAM_CHAT_ID=-1004293946837
DRY_RUN=false
WEBHOOK_SECRET=your-strong-random-secret
```

*(Leave `DRY_RUN=true` while testing locally so alerts print to your console instead of posting to Telegram.)*

---

## 3. Quick Verification Commands

```powershell
# Verify your bot token with Telegram getMe
python -m bls_monitor verify-bot

# Preview a sample alert locally (does not post to Telegram)
python -m bls_monitor test-alert --center Casablanca --dry-run

# Send a real sample alert to your configured TELEGRAM_CHAT_ID (when DRY_RUN=false)
python -m bls_monitor test-alert --center Casablanca

# Run one simulated check across all 6 Morocco centers
python -m bls_monitor check-once --mode mock --dry-run

# Push a slot observation directly from the CLI
python -m bls_monitor push-slot --center Rabat --dates 2026-12-08,2026-12-09 --slot-count 3
```

---

## 4. Run the Webhook Server

```powershell
python -m bls_monitor serve
```

By default, the server listens on `http://127.0.0.1:8080`.

### Endpoints

| Method | Path | Auth | Purpose |
| :--- | :--- | :--- | :--- |
| `GET` | `/health` | Public | Liveness check & enabled centers |
| `GET` | `/status` | Public | Last-known status per center/stream + recent alert history |
| `POST` | `/webhook/availability` | `X-Webhook-Secret` | Ingest a single slot observation or batch `{"items": [...]}` |
| `POST` | `/webhook/notice` | `X-Webhook-Secret` | Send an operational warning (e.g., manual CAPTCHA / re-login needed) |
| `POST` | `/webhook/test` | `X-Webhook-Secret` | Trigger a formatted test alert (`?center=Tangier`) |

### Example: Push an Available Slot (PowerShell)

```powershell
$headers = @{
    "Content-Type"     = "application/json"
    "X-Webhook-Secret" = "change-me-to-a-strong-secret"
}

$body = @{
    center          = "Casablanca"
    visa_type       = "Schengen"
    visa_subtype    = "Tourism"
    category        = "Normal"
    available       = $true
    available_dates = @("2026-12-05", "2026-12-06")
    slot_count      = 4
    note            = "Verified in open session"
} | ConvertTo-Json

Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8080/webhook/availability" -Headers $headers -Body $body
```

### Example: Push a Batch Across Multiple Centers

```json
{
  "items": [
    {
      "center": "Casablanca",
      "visa_type": "Schengen",
      "visa_subtype": "Tourism",
      "category": "Normal",
      "available": true,
      "available_dates": ["2026-12-05"]
    },
    {
      "center": "Rabat",
      "visa_type": "Schengen",
      "visa_subtype": "Tourism",
      "category": "Prime Time",
      "available": false
    }
  ]
}
```

### Example: Send an Operational Notice (Admin Chat)

Set `TELEGRAM_ADMIN_CHAT_ID` in `.env` so maintenance alerts go to your private chat instead of your public channel:

```json
{
  "title": "Manual Verification Required",
  "message": "Your BLS session timed out or prompted a CAPTCHA. Please re-authenticate in your browser.",
  "center": "Tangier",
  "severity": "warning",
  "source": "browser_helper"
}
```

---

## 5. Implementing a Custom Pluggable Checker

Create a subclass of `BaseChecker` in `bls_monitor/checkers/`:

```python
from bls_monitor.checkers.base import BaseChecker, CheckerResult
from bls_monitor.models import AvailabilitySnapshot, MoroccoCenter

class MyAuthorizedChecker(BaseChecker):
    name = "my_authorized_feed"

    async def check(self) -> CheckerResult:
        # Fetch from your authorized data source and return AvailabilitySnapshot objects
        snapshot = AvailabilitySnapshot(
            center=MoroccoCenter.TANGIER,
            visa_type="Schengen",
            visa_subtype="Tourism",
            category="Normal",
            available=True,
            available_dates=["2026-12-10"],
            source=self.name,
        )
        return CheckerResult(snapshots=[snapshot])
```

Register it in `bls_monitor/checkers/__init__.py` or pass it directly to `MonitorService(...)`.

---

## 6. Run 24/7 When Your PC Is Off (Free $0/month & Cloud Options)

To keep the bot working automatically while your PC is off, choose one of the **free ($0/month)** hosting options below.

### Free Options Comparison

| Platform | Cost | Credit Card? | Always-On? | Best For |
| :--- | :--- | :--- | :--- | :--- |
| **GitHub Actions** | $0/mo | **No** | Scheduled (every 10 min) | Polling an authorized feed via `check-once` |
| **Render Free** | $0/mo | **No** | Wakes on HTTP request (sleeps after 15m idle) | Receiving webhooks (`POST /webhook/availability`) |
| **Oracle Cloud Always Free** | $0/mo | Yes (verification only) | **Yes — 24/7 VPS** | Full 24/7 webhook + poller + persistent SQLite |
| **Old Android Phone (Termux)** | $0/mo | **No** | **Yes — 24/7 on Wi-Fi** | Zero-cloud local always-on bot |

---

### Free Option 1: GitHub Actions (No Credit Card — Scheduled Polling)

Already configured in `.github/workflows/scheduled-check.yml`.

1. Push this folder to a **private GitHub repository**.
2. Go to **Settings -> Secrets and variables -> Actions**:
   - Under **Secrets**, add:
     - `TELEGRAM_BOT_TOKEN`
     - `TELEGRAM_CHAT_ID` (e.g. `-1004293946837`)
     - `HTTP_JSON_URL` (your authorized availability JSON endpoint)
     - *(Optional)* `TELEGRAM_ADMIN_CHAT_ID`, `HTTP_JSON_AUTH_HEADER`
   - Under **Variables**, optionally set `CHECKER_MODE` (`http_json` or `mock` to test) and `ENABLED_CENTERS`.
3. Open the **Actions** tab -> **BLS Morocco Scheduled Check** -> click **Run workflow** to test immediately. After that, GitHub runs it automatically every 10 minutes while preserving `data/state.db` via cache.

### Free Option 2: Render Free Tier (No Credit Card — Webhook Server)

Already configured for the free tier in `render.yaml`.

1. Push this folder to GitHub.
2. In [Render](https://render.com/), choose **New -> Blueprint** and select your repo (`plan: free` is already set).
3. Enter your `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` when prompted (`WEBHOOK_SECRET` is auto-generated).
4. Note: Render Free sleeps after 15 minutes of inactivity (so it is best for `CHECKER_MODE=none` webhook triggers, where incoming requests wake it automatically; SQLite in `/tmp/state.db` resets on redeploy/sleep).

### Free Option 3: Oracle Cloud Always Free (True 24/7 Ubuntu VPS)

If you have a bank card for identity verification ($0/month forever), create an **Always Free Ubuntu VM** on Oracle Cloud, SSH into it, and run:

```bash
git clone <your-repo-url> bls-morocco-telegram-monitor
cd bls-morocco-telegram-monitor
cp .env.example .env
nano .env   # set TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, WEBHOOK_SECRET, DRY_RUN=false
docker compose up -d --build
docker compose logs -f
```

`restart: unless-stopped` ensures the bot auto-starts after crashes or VPS reboots, and `./data/state.db` persists permanently on disk.

**Without Docker (`systemd`):**

Follow the 6 steps at the top of `deploy/bls-monitor.service` to run it natively on any Ubuntu/Debian VPS (`systemctl enable --now bls-monitor`).

### Free Option 4: Old Android Phone with Termux (No Credit Card, True 24/7)

If you have a spare Android phone plugged in on Wi-Fi:
1. Install [Termux](https://f-droid.org/packages/com.termux/) (from F-Droid).
2. Run:
   ```bash
   pkg update && pkg install python git
   git clone <your-repo-url> bls-morocco-telegram-monitor
   cd bls-morocco-telegram-monitor
   pip install .
   cp .env.example .env && nano .env
   python -m bls_monitor serve
   ```

*(Paid/credit-based platforms like Fly.io via `fly.toml` and Railway via `Dockerfile` also work out of the box if you ever decide to upgrade.)*

> **Reminder on automatic slot detection:** Hosting in the cloud keeps your Telegram bot, deduplication database, webhook API, and `BaseChecker` poller running when your PC is off. Because BLS Morocco gates its interactive portal behind CAPTCHAs/anti-bot checks, connect either an authorized JSON feed (`CHECKER_MODE=http_json`) or push slot updates to `POST /webhook/availability`.

---

## 7. Running Tests

```powershell
pytest -v
```

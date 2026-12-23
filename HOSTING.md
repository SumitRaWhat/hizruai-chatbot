# Hosting Guide

HizruAi is a single Python file with no external dependencies. It only
needs Python 3.10 or newer and four environment variables:

| Variable | What it is |
| --- | --- |
| `BOT_TOKEN` | Telegram bot token from @BotFather |
| `OWNER_TELEGRAM_ID` | Your numeric Telegram user id |
| `AI_API_KEY` | API key for the chat model |
| `AI_MODEL` | Model name, for example `gemini-flash-lite-latest` |
| `AI_BASE_URL` | Optional. Defaults to the Gemini OpenAI-compatible endpoint |

Get your Telegram user id by messaging @userinfobot.

---

## Termux (Android)

Install Termux from F-Droid, then run:

```bash
pkg update && pkg upgrade
pkg install python git
git clone https://github.com/SumitRaWhat/hizruai-chatbot.git
cd hizruai-chatbot
```

Set the variables and start the bot:

```bash
export BOT_TOKEN="your-bot-token"
export OWNER_TELEGRAM_ID="your-user-id"
export AI_API_KEY="your-api-key"
export AI_MODEL="gemini-flash-lite-latest"
python bot.py
```

To keep it running after closing Termux, install Termux:Boot or run it
inside a wake lock:

```bash
termux-wake-lock
nohup python bot.py > bot.log 2>&1 &
```

Also turn off battery optimization for Termux in Android settings,
otherwise Android may kill the bot in the background.

---

## Linux

Works on any distro with Python 3.10+.

```bash
sudo apt update && sudo apt install python3 git   # Debian / Ubuntu
git clone https://github.com/SumitRaWhat/hizruai-chatbot.git
cd hizruai-chatbot
```

Create a `.env` style export file or set variables directly:

```bash
export BOT_TOKEN="your-bot-token"
export OWNER_TELEGRAM_ID="your-user-id"
export AI_API_KEY="your-api-key"
export AI_MODEL="gemini-flash-lite-latest"
python3 bot.py
```

### Run it as a service (systemd)

Create `/etc/systemd/system/hizruai.service`:

```ini
[Unit]
Description=HizruAi chatbot
After=network-online.target

[Service]
WorkingDirectory=/home/youruser/hizruai-chatbot
ExecStart=/usr/bin/python3 bot.py
Environment=BOT_TOKEN=your-bot-token
Environment=OWNER_TELEGRAM_ID=your-user-id
Environment=AI_API_KEY=your-api-key
Environment=AI_MODEL=gemini-flash-lite-latest
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Then:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now hizruai
sudo systemctl status hizruai
```

On a VPS this keeps the bot online 24/7 and restarts it after reboots
or crashes.

---

## Windows

1. Install Python 3.10+ from python.org and tick
   **Add python.exe to PATH** during setup.
2. Install Git from git-scm.com, or download the repo as a ZIP from
   GitHub and extract it.
3. Open PowerShell in the project folder:

```powershell
git clone https://github.com/SumitRaWhat/hizruai-chatbot.git
cd hizruai-chatbot
$env:BOT_TOKEN = "your-bot-token"
$env:OWNER_TELEGRAM_ID = "your-user-id"
$env:AI_API_KEY = "your-api-key"
$env:AI_MODEL = "gemini-flash-lite-latest"
python bot.py
```

The bot runs as long as the PowerShell window stays open. For a
permanent setup, create a `start.bat` file:

```bat
@echo off
set BOT_TOKEN=your-bot-token
set OWNER_TELEGRAM_ID=your-user-id
set AI_API_KEY=your-api-key
set AI_MODEL=gemini-flash-lite-latest
python bot.py
pause
```

Double-click `start.bat` to run it. To start it automatically with
Windows, put a shortcut to `start.bat` in the Startup folder
(`Win + R`, then type `shell:startup`).

---

## Notes

- Never share or commit your bot token or API key. `state.json` and
  `usage.json` are created locally and stay on your machine.
- Only one copy of the bot should run at a time with the same token,
  otherwise Telegram updates will conflict.
- If the bot stops replying, check the console output first. Most
  issues are a wrong token, a wrong owner id, or an expired API key.

## Credits

Created and owned by **Sumit Rawat** ([@SumitRaWhat](https://t.me/SumitRaWhat)).

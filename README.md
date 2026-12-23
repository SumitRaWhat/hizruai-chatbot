# HizruAi Chatbot

A private Telegram AI chatbot with an owner-approval system, redeem codes,
usage tracking, and a personality that talks like its owner.

## Features

- Approval-gated access: only the owner and approved users can chat
- Timed approvals: minutes, hours, days, weeks, months, or years
- Redeem codes: generate single-use codes and let users activate access
- `/mykey` for users to check their remaining access time
- `/ping` and `/usage` for bot health and AI usage tracking
- New-user notifications to the owner with name, username, and user ID
- Short, rough Hinglish replies in the owner's talking style
- English bot messages and command descriptions
- Command menu registered with Telegram, admin commands visible only to the owner

## Commands

### Users
- `/start` - Start HizruAi
- `/help` - Show help
- `/mykey` - Check key status and remaining time
- `/redeem <code>` - Redeem an access code
- `/new` - Start a fresh chat
- `/ping` - Bot ping and uptime
- `/usage` - AI usage today

### Admin
- `/approve <user_id> <duration>` - Approve a user (10m, 1h, 1d, 1w, 1mo, 1y)
- `/unapprove <user_id>` - Remove a user's approval
- `/gencode <duration> [count]` - Generate redeem codes
- `/codes` - List unused redeem codes
- `/users` - List approved and pending users

## Setup

1. Create a bot with @BotFather and keep the token secret.
2. Provide the bot token and AI API key through environment variables or a
   secure secret store. Never commit secrets to this repository.
3. Set `OWNER_TELEGRAM_ID` to the owner's Telegram user ID.
4. Run `python3 bot.py`.

## Hosting

Step-by-step guides for Termux, Linux and Windows are in [HOSTING.md](HOSTING.md).

Admins can revoke every unused code at once with `/revokecodes`.

## Credits

Created and owned by **Sumit Rawat** ([@SumitRaWhat](https://t.me/SumitRaWhat)).

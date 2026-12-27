# HizruAi Chatbot

A private Telegram AI chatbot with an owner-approval system, redeem codes,
usage tracking, and a personality that talks like its owner.

## Features

- Approval-gated access: only the owner and approved users can chat
- Group approval: the bot stays silent in a group until the owner approves that group; then every member can use it there
- Replies are tagged to the message being answered, so group chats stay readable
- Sticker/GIF replies: a sticker or GIF gets a mood-matched sticker back (mood is read once and cached, so repeat stickers cost no AI quota), tagged to the original message
- Learns sticker packs: new packs and GIFs sent by approved users or in approved groups are saved for future replies (capped pool, `/stickers` shows stats)
- Timed approvals: minutes, hours, days, weeks, months, or years
- Redeem codes: generate single-use codes and let users activate access
- `/mykey` for users to check their remaining access time
- `/ping` and `/usage` for bot health and AI usage tracking
- New-user notifications to the owner with name, username, and user ID
- Short, rough Hinglish replies in the owner's talking style
- English bot messages and command descriptions
- Command menu registered with Telegram, admin commands visible only to the owner
- Owner broadcast: the owner can message everyone who started the bot privately and/or every group the bot has joined (`/broadcast`, `/broadcastusers`, `/broadcastgroups`, `/sendto <chat_id>`), including copying a replied photo/sticker/message to all targets; blocked chats are skipped and counted
- Owner-managed API keys: the owner can add multiple keys for Gemini, Grok (xAI), OpenAI, Claude, DeepSeek, OpenRouter and Mistral from private chat; the bot rotates between keys and fails over to the next key/provider on rate-limit or auth errors, with the built-in Gemini access as the final fallback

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
- `/groups` - List approved and pending groups
- `/approvegroup [chat_id]` - Approve a group (no id = current group)
- `/unapprovegroup [chat_id]` - Remove a group's approval
- `/stickers` - Sticker pool stats
- `/addkey <provider> <api_key> [label] [test]` - Add an API key (owner, private chat only; `/addkey` alone starts a guided flow)
- `/keys` - List saved API keys (masked, last 4 characters only)
- `/removekey <provider> <last4-or-label>` - Remove a saved API key
- `/provider [name ...]` - Show or set the provider failover order
- `/model <provider> <model>` - Set a provider's model (`reset` for default)
- `/keyhelp` - API key help
- `/broadcast <message>` - Send to all private users + joined groups (owner, private chat only; reply to a message to copy it instead)
- `/broadcastusers <message>` - Broadcast to private users only
- `/broadcastgroups <message>` - Broadcast to joined groups only
- `/sendto <chat_id> <message>` - Send to one user/group by id
- `/broadcasthelp` - Broadcast help and current target counts

## Setup

1. Create a bot with @BotFather and keep the token secret.
2. Provide the bot token and AI API key through environment variables or a
   secure secret store. Never commit secrets to this repository.
3. Set `OWNER_TELEGRAM_ID` to the owner's Telegram user ID.
   Optionally set `STICKER_PACKS` to a comma-separated list of sticker
   pack names to reply from; packs people send are learned automatically.
4. Run `python3 bot.py`.

### API keys

The owner can add extra provider API keys at runtime with `/addkey` in
private chat (Gemini, Grok, OpenAI, Claude, DeepSeek, OpenRouter,
Mistral). Keys are stored only on the server in a private `api_keys.json`
file (0600 permissions), are never shown again except masked to the last
4 characters, and must never be committed to this repository. Telegram
bots cannot delete the owner's messages in private chat, so delete your
`/addkey` message yourself after adding a key.

## Hosting

Step-by-step guides for Termux, Linux and Windows are in [HOSTING.md](HOSTING.md).

Admins can revoke every unused code at once with `/revokecodes`.

## Credits

Created and owned by **Sumit Rawat** ([@SumitRaWhat](https://t.me/SumitRaWhat)).

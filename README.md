# Multi-user Telegram Hosting Bot — v7 (Admin features + coloured buttons)

Python 3.10+ recommended.

## Setup
1. Install: `pip install -r bot/requirements.txt`
2. Copy `bot/.env.example` to `bot/.env` and fill Telegram bot settings and B2 bucket-scoped credentials.
3. Run from project root: `python app.py` (root launcher, starts `bot/app.py`)

## Admin quota commands
- `/limits`
- `/setlimit free upload_mb 25`
- `/setlimit premium upload_mb 2048`
- `/setlimit free files 5`
- `/setlimit premium files 100`
- `/setlimit free running 2`
- `/setlimit premium running 10`

See `B2_SETUP_TAMIL.md` for setup instructions and `TEST_REPORT.md` for test scope.

## Security model (v6.3)
- Default (`SANDBOX_MODE=off`): scripts run on the host with BOT_TOKEN and all B2_/AWS_ variables removed from their environment. This does NOT stop a script from reading `bot/.env` from disk; use only with trusted users, or set `SANDBOX_MODE=docker`.
- Optional hardened mode (`SANDBOX_MODE=docker`):
- Every hosted script runs in its own Docker container (`bot/sandbox.py`): only that user's folder is mounted, nothing from the host environment is passed, all capabilities dropped, read-only root fs, memory/CPU/PID limits by plan, unique uid per user.
- Host `.env`, `app.py`, database, B2 keys and other users' files are never visible to hosted code.
- Install Docker on the host and run the bot as a user allowed to use it. Do not mount the Docker socket anywhere.
- Hosted scripts have internet (needed for Telegram bots). Block container access to the host/cloud-metadata with firewall rules (e.g. `iptables -I DOCKER-USER -d 169.254.169.254 -j DROP`), or set `SANDBOX_NETWORK=none`.
- B2 objects: `users/<telegram_id>/files/<file_id>/<filename>`.
- Remote B2 is backup/restore, not complete local disk offloading.


## v7 — Admin features (all from the 🛠 Admin Panel button; only admins ever see it)
The Admin Panel button sits on the normal keyboard. Tapping it replaces the keyboard with the admin menu:

| Button | What it does | Permission key |
|---|---|---|
| 👥 Users | Paginated list (ID, real name, @username). Tap a user → details, Ban/Unban, Add/Remove Premium | `users` |
| 🚫 Ban / Unban | Banned list with one-tap Unban, ban by ID or @username | `ban` |
| 💎 Manage Premium | Add Premium wizard (user → plan/days → files → upload MB → running → confirm), remove, edit plans & prices | `premium` |
| 📏 Limits | Free / Premium default limits (files, upload MB, running scripts) | `limits` |
| 🔗 Force Join | ON/OFF, add/remove channels, message text, image above text, Join/Verify button text and colour, preview | `forcejoin` |
| 🔒 Lock Bot / 🔓 Unlock Bot | Same button flips: 1st tap locks, 2nd unlocks. Users see an English "bot is locked" message | `lock` |
| 👑 Admins | Owner only: add/remove admins and choose which features each admin may use | (owner) |
| 📢 Broadcast | Send any message to all users | `broadcast` |
| 📝 Logs | Latest activity (new users, bans, premium, lock, limits…) | `logs` |

* **New user alert** – the first time anyone opens the bot (even if Force-Join blocks them) every admin gets: ID, name, @username, total users, status. Only real Telegram data is saved; unknown fields show `—`, nothing is invented.
* **Premium request** – user taps 💎 Premium → sees plans/prices → taps a plan → admin gets the request (with *Approve* button) and the user sees "admin will contact you shortly". When you add Premium the user gets a message with plan, days, expiry and all limits.
* Per-user premium limits override the global Premium limits for that user only.

## Button colours
Uses Telegram's official button `style` (Bot API 9.4): 🟢 green = go/positive (Upload, Run, Add, Join, Verify, Unlock, Premium) · 🔴 red = destructive (Delete, Stop, Ban, Remove, Lock) · 🔵 blue = navigation (My Files, Dashboard, Stats, Users, Settings) · 🔵 blue also for Back, Home, Help, Contact, links · 🔴 red also for Cancel/Close/Skip. Every button always has a colour; unknown labels get a stable colour from their text.
Rules live in one place: `bot/ui.py`. Set `BUTTON_COLORS=off` in `.env` to disable. Requires `aiogram>=3.25.0` and an up-to-date Telegram app.

## Reply mode
Every bot answer to a user's message (commands, menu buttons, uploaded files) is sent as a quoted Telegram reply.
Button presses (inline menus) stay normal so menus look clean. Logic lives in `bot/reply_mode.py`; set `REPLY_MODE=off` in `.env` to disable.

## Documentation + Support tickets (v10)
* Normal keyboard has a **📖 Documentation** button (also `/docs`). It opens a topic menu: Hosting Rules & Limits (shows the user's real limits), Environment Variables, Deployment Lifecycle, Support & Tickets. Each topic page edits the same message and has a Back button.
* **Support & Tickets** -> *Create Support Ticket*: bot asks for a subject, then the description, saves the ticket and notifies admins. *My Tickets* shows status (Open / Answered / Closed) and the full conversation; the user can add a message while the ticket is not closed (max 3 unresolved tickets per user).
* Admins: new tickets and user messages arrive with **Reply** and **Close Ticket** buttons. The Admin Panel has a **🎫 Tickets** button (permission key `tickets`, can be given to sub-admins in 👑 Admins; sub-admins created earlier must be given this feature once). Replies go straight to the user's chat.
* Code: `bot/docs_support.py`; tables `tickets` and `ticket_msgs` are created automatically in the same SQLite DB.

## v11 — Owner, links, keyboard
* **Owner** is fixed in `bot/app.py` (`OWNER_ID = 8546199829`, `ADMIN_ID = OWNER_ID`); `OWNER_ID` / `ADMIN_ID` in `.env` or Render are ignored. On first start every other old admin is removed once; add new admins later from 🛠 Admin Panel -> 👑 Admins.
* **No "new user joined" alert** for the owner or any admin (even on their first /start). Normal users trigger it once, on their very first start.
* **🔗 Links** (owner only, in the Admin Panel): edit link, button text, hide/show or reset for Contact Admin, Updates Channel, Community and YouTube. Contact Admin defaults to `https://t.me/<YOUR_USERNAME>`.
* **🛟 Support Hub** button (also `/support`): Active Ticket Inbox, FAQ, Channel, Support & Tickets, Community, YouTube, Contact Admin.
* Normal keyboard is now a tidy 2-column grid (Premium green, rest blue): Upload | My Files, Dashboard | Premium, Documentation | Support Hub, Help | Bot Speed (+ Admin Panel row for admins).

# Atom Downloder

Telegram bot for public, accessible media links from Instagram, YouTube, Twitter/X, Pinterest, TikTok and SoundCloud.

## Included
- Persian/English interface with reply-keyboard and inline platform menus.
- Public-link detection in private chats and groups. Group-wide detection requires disabling Telegram privacy mode in BotFather.
- Best available source quality; no intentional quality reduction.
- One active request per user, plus a 5-second cooldown after a successful file delivery. Requests received during an active request or cooldown are rejected, not queued.
- Temporary `درحال اتصال به سرور ...` status message, removed before the finished file is sent.
- File caption: `@AtomDownloder`.
- Private admin panel: recent-user block/unblock, broadcast, forced join, platform toggles, statistics and settings.
- Creator contact: `@AT_MG_CL`.

## Render environment variables
Set these in the Render service's **Environment** page. Never commit secrets.
- `BOT_TOKEN` — token from BotFather.
- `ADMIN_IDS` — comma-separated numeric Telegram user IDs allowed to open the admin panel.
- `WEBHOOK_SECRET` — a long random secret; the Blueprint can generate it.

Render provides `RENDER_EXTERNAL_URL` automatically. The app registers its Telegram webhook during startup.

## Deploy
1. Create a Render Blueprint from this repository and review the planned service.
2. Apply the Blueprint, then add `BOT_TOKEN` and `ADMIN_IDS` in Render Environment settings.
3. Redeploy after setting the variables.
4. Disable the bot's privacy mode in BotFather and add it to groups. If Telegram requires it for group visibility, grant the bot admin status.
5. For forced join, add the bot to the required channel with permission to verify membership.

## Limitations and responsible use
- Only use public/accessible links and content you own or have permission to download and share. The bot does not bypass DRM, private-account access controls or login restrictions.
- Source platforms can change or block automated access; a supported domain does not guarantee every post can be downloaded.
- Telegram bot uploads have size limits; oversized files may fail.
- Render's free service can sleep and has resource/time limits. Large downloads or uninterrupted operation may require a paid plan.

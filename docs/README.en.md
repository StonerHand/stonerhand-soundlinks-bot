[![StonerHand SoundLinks — music on Telegram](assets/soundlinks.svg)](https://t.me/StonerHandBot)

<p align="center"><strong>Send a music link. Get a Telegram post with artwork, tags and a listen button.</strong></p>
<p align="center">
  <a href="https://t.me/StonerHandBot"><strong>Open bot ↗</strong></a> ·
  <a href="https://t.me/stonerhand">Channel</a> ·
  <a href="SETUP.ru.md">Setup (RU)</a> ·
  <a href="../README.md">Русский</a>
</p>

## One release or a collection

| Album | Collection |
| :---: | :---: |
| <img src="assets/post.png" width="330" alt="Sleep — Dopesmoker with a personal note and a listen button"> | <img src="assets/collection.png" width="330" alt="A collage with two tracks, two videos and individual buttons"> |

1. Send [@StonerHandBot](https://t.me/StonerHandBot) a link or type `Sleep — Dopesmoker`. Put your note above the link to include it in the post.
2. Choose **Edit** to change the note, artwork or tags. For a collection, send **2–12 links** together or build it with `/crate`.
3. Choose **Share** to pick a chat. The owner can **Publish** immediately. Check the destination in `/settings` and permissions with `/channel` first.

Already chatting? Type `@StonerHandBot Sleep — Dopesmoker` in the message field and select a card. Inline sharing requires a complete collection. If some links could not be resolved, the bot prompts you to review the collection.

<details>
<summary><strong>More examples · editor and TV series</strong></summary>

| Owner draft | Series with trailer and soundtrack |
| :---: | :---: |
| <img src="assets/draft.png" width="330" alt="Draft with editing, sharing and publishing controls"> | <img src="assets/netflix.png" width="330" alt="Cyberpunk Edgerunners with Netflix, trailer and soundtrack links"> |

These mockups use the bot’s Russian text and buttons with sample artwork. Colors depend on your Telegram theme.

</details>

## What listeners get

- **Tracks and albums.** The button opens Song.link or Album.link. Services vary by region and release. A verified direct link may appear if the aggregator is unavailable.
- **Expandable tracklists** when song titles are known, subject to message length limits.
- **Collections** with a collage, numbered list and one button per item. Missing artwork may trigger a simpler preview.
- **Apple Podcasts.** Shows and episodes include the title, creator and artwork when available. Episodes link directly to Apple and can include the year and duration.
- **Text search.** If MusicBrainz is unavailable, the bot keeps the Apple Music result and adds Deezer for exact matches. Missing Spotify artist names no longer produce placeholder posts.

<details>
<summary><strong>Commands, settings and retries</strong></summary>

Use `/start` for the menu, `/crate` for collections, `/help` for instructions and `/privacy` to manage your data. Recent posts shows up to ten available drafts.

The owner controls the channel, signature, language, hashtags and tracklist in `/settings`. Changes apply to new posts. Reset restores Russian, enables tags and tracklists, and uses the configured signature and channel. Use `/channel` to check permissions.

Reopen the collection after editing. Redis keeps a delivery record per collection revision and channel for 90 days and short share codes for 180 days. **Check the channel before retrying an unconfirmed delivery.**

</details>

Yandex Music uses the track or album ID with a public page fallback. The bot keeps the original link and caches verified metadata in Redis for seven days. Apple Music and Deezer matches require the same artist, title, year and track duration (within three seconds) or album track count.

Provider canary checks real cards from Vercel after deployment and every six hours. GitHub runner results and regional refusals are reported separately. During a temporary Bandcamp outage, a warm instance can reuse verified metadata for up to seven days.

## Run your own

Python 3.11+ · [BotFather token](https://t.me/BotFather) · [Setup guide (RU)](SETUP.ru.md)

```bash
git clone https://github.com/StonerHand/stonerhand-soundlinks-bot.git
cd stonerhand-soundlinks-bot
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # set BOT_TOKEN and ADMIN_CHAT_ID
python -m music_links_bot
```

In production, Vercel receives Telegram updates and Upstash Redis stores drafts and settings.

<details>
<summary><strong>Upgrading from 2.x · check queued jobs before rolling back</strong></summary>

Personal styles and template-based auto-publishing are retired. The signature is preserved. Publication settings use `settings:publication:v3`.

Scheduled delivery has been removed. Disable the old QStash schedule for `/api/queue_worker`. Archived jobs in `queue:v1` may run immediately on rollback to 2.x.

</details>

[Architecture (RU)](ARCHITECTURE.ru.md) · [CI](https://github.com/StonerHand/stonerhand-soundlinks-bot/actions/workflows/ci.yml) · [Changelog](../CHANGELOG.md) · [MIT](../LICENSE)

<p align="center">
  <img src="../src/music_links_bot/assets/brandmark.png?v=132ca07bddeb" width="96" alt="StonerHand avatar: a clawed hand on white and turquoise">
</p>

<h1 align="center">StonerHand SoundLinks</h1>

<p align="center"><strong>One music link in — a publish-ready Telegram post out.</strong></p>

<p align="center">
  <a href="https://t.me/StonerHandBot"><strong>Open the bot ↗</strong></a> ·
  <a href="https://t.me/stonerhand">Channel</a> ·
  <a href="../README.md">Русский</a>
</p>

<p align="center">
  <img src="assets/hero.png" width="100%" alt="A link becomes a post with artwork, tags and platform buttons">
</p>

## 3.1.2

Repeated publish taps check the delivery status before preparing the collage. Inline uses the same collection snapshot to recover missing items and restore its title and comment.

Collection comments and undo state are saved with the collection. Old publish buttons refresh the menu if the destination or content changes. If Telegram does not confirm delivery, check the channel before confirming a retry.

Publishing the same collection revision from multiple menus is deduplicated per destination for 90 days in Redis. Reopen the collection after editing its title or comment. Resetting settings and the cover label is atomic in Redis.

Send a link or type an artist and title. Edit the comment, tags or cover, then share the card. Only the owner can publish directly. Publishing is immediate. Check the destination in `/settings` first.

The owner controls the channel, signature, language, hashtags and album tracklist. New posts use one design with a 3.75% signature. The listening button opens Song.link, Album.link or a verified source. Use `/crate` for 2–12 releases with a collage, numbered list and one button per release. Recent posts shows up to ten drafts.

Scheduled delivery has been retired. Disable old QStash schedules. Review archived jobs in `queue:v1` before rolling back to 2.x.

## 🛠 Run your own

Python 3.11+ and a bot token from [@BotFather](https://t.me/BotFather):

```bash
git clone https://github.com/StonerHand/stonerhand-soundlinks-bot.git
cd stonerhand-soundlinks-bot
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # set BOT_TOKEN
python -m music_links_bot
```

Production runs on Vercel (webhook) with Upstash Redis for state. The code is split into 11 packages that depend on each other top-down only; CI runs 1,200+ tests on Python 3.11–3.14 with types, lint, security, the layer order and a dependency audit. The screens above are drawn from the bot's real texts and buttons (`scripts/readme_previews.py`), and a test keeps them current. The full guide is in Russian: [SETUP.ru.md](SETUP.ru.md), [ARCHITECTURE.ru.md](ARCHITECTURE.ru.md).

[MIT](../LICENSE) © StonerHand

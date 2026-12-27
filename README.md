<p align="center">
  <img src="src/music_links_bot/assets/brandmark.png?v=132ca07bddeb" width="96" alt="Аватарка StonerHand: когтистая рука на белом и бирюзовом фоне">
</p>

<h1 align="center">StonerHand SoundLinks</h1>

<p align="center"><strong>Одна ссылка на музыку — готовый пост для Telegram.</strong></p>

<p align="center">
  <a href="https://t.me/StonerHandBot"><strong>Открыть бота ↗</strong></a> ·
  <a href="https://t.me/stonerhand">Канал</a> ·
  <a href="docs/SETUP.ru.md">Запуск</a> ·
  <a href="docs/README.en.md">English</a>
</p>

<p align="center">
  <a href="https://github.com/StonerHand/stonerhand-soundlinks-bot/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/StonerHand/stonerhand-soundlinks-bot/ci.yml?branch=main&amp;style=flat-square&amp;label=CI&amp;color=12E2B0" alt="Статус CI"></a>
  <a href="https://github.com/StonerHand/stonerhand-soundlinks-bot/releases"><img src="https://img.shields.io/github/v/release/StonerHand/stonerhand-soundlinks-bot?style=flat-square&amp;color=12E2B0&amp;label=release" alt="Последний релиз"></a>
  <a href="pyproject.toml"><img src="https://img.shields.io/badge/Python-3.11%E2%80%933.14-12E2B0?style=flat-square" alt="Python 3.11–3.14"></a>
  <a href="https://vercel.com"><img src="https://img.shields.io/badge/Deploy-Vercel-12E2B0?style=flat-square" alt="Работает на Vercel"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-12E2B0?style=flat-square" alt="Лицензия MIT"></a>
</p>

<p align="center">
  <img src="docs/assets/hero.png" width="100%" alt="Ссылка превращается в пост с обложкой, тегами и кнопками площадок">
</p>

## ✨ Что умеет

- 🔗 **Любая ссылка или запрос.** Spotify, Apple Music, YouTube, SoundCloud, Deezer, Tidal, Bandcamp, Яндекс Музыка, NTS, Netflix, Apple TV+, Disney+ — или просто `артист — трек`.
- 🖼 **Пост с обложкой.** Обложка с подписью канала, название, год, длительность, умные теги и одна кнопка «Слушать». Дополнительные кнопки можно выбрать в редакторе.
- **Выбор страницы.** Бот сравнивает доступные страницы Album Link и Song Link по числу ссылок на Apple Music, Яндекс Музыку, Spotify и YouTube Music, затем по общему числу распознанных сервисов. Набор у слушателя может отличаться из-за региона.
- 🎶 **Подборки.** До 12 треков, альбомов и клипов в одном посте: коллаж из 2–12 обложек, список «01 · Артист — Трек» и отдельная широкая кнопка для каждого релиза. В настройках можно выбрать компактный режим.
- 🍎 **Apple Music.** Поиск начинается с региона ссылки. Для отсутствующих релизов бот проверяет настроенную страну и каталоги GB, US, DE, KZ, TR в пределах времени поиска. Принимается только точное совпадение ID.
- 🎬 **Песня + клипы.** Трек и его клипы, лайвы и lyric-видео — одним постом с кадрами в коллаже.
- 🍿 **Фильмы и сериалы Netflix, Apple TV+ и Disney+.** Ссылка на тайтл — карточка с широким кадром и подписью канала, сезонами или годом, жанром и кнопками «Смотреть на …», «Трейлер» и «Саундтрек» — саундтрек открывается карточкой альбома прямо в боте.
- ✏️ **Редактор в чате.** Свой текст, теги, вид поста и набор кнопок — без команд и форм; у каждой подсказки ввода есть «✕ Отмена».
- 📝 **Свой текст без обрезки.** Цитата над карточкой до ~3900 символов с жирным, курсивом и ссылками — всегда целиком. Длинный пост уходит сообщением с обложкой крупно сверху.
- 📣 **Публикация в канал.** Сразу, по расписанию («завтра 18:30») или в одно касание; 2 минуты на отмену. Время каждый видит в своём часовом поясе.
- 👥 **Группы и каналы.** Добавьте бота администратором — присланная ссылка превратится в готовый пост; `/channel` проверит права. В группах `/help` и `/channel` отвечают только вам.
- ⏱ **Быстро.** Ссылка на трек или альбом становится постом без отдельного ожидания проверки площадок: площадки, жанр и обложка запрашиваются одновременно.
- 🎉 **Живой чат.** Реакция 👀 → 🔥 на вашу ссылку, строка поиска с музыкальными фразами, если ответ занимает больше секунды, 🎉 при публикации и весточка, когда отложенный пост вышел.
- ⚡ **Inline-режим.** `@StonerHandBot артист — трек` в любом чате.
- 🌍 **Русский и английский.** Язык берётся из Telegram или выбирается в настройках.

## Что изменилось в 2.21.0

- При тайм-ауте бот проверяет резервный источник для каждой ссылки отдельно. Уже найденные релизы остаются в подборке.
- Если отправить больше 12 ссылок, бот предложит разделить список. В inline-режиме подсказки различают отсутствие релиза, задержку ответа и региональное ограничение.
- Чтобы заменить текст ожидающего поста, повторно запланируй тот же черновик на то же время. Если отправка уже началась или её результат неизвестен, сначала проверь канал.
- Для коллажей со слишком длинными адресами бот сохраняет список обложек в Redis на 90 дней. Если запись не подтверждена, для музыкальной подборки используется первая доступная обложка.
- При отказе Telegram принять сохранённый идентификатор фото бот заново загружает обложку. При сетевой ошибке повторной отправки нет, чтобы избежать дублей.

## 📱 Как выглядит

| Пост в канале | Черновик в боте | Подборка с клипами | Сериал с Netflix |
| :---: | :---: | :---: | :---: |
| <img src="docs/assets/post.png" width="200" alt="Пост с обложкой и кнопками площадок"> | <img src="docs/assets/draft.png" width="200" alt="Черновик с кнопками редактора"> | <img src="docs/assets/collection.png" width="200" alt="Подборка с коллажем из обложек и кадров клипов"> | <img src="docs/assets/netflix.png" width="200" alt="Карточка сериала с кнопками Netflix, трейлера и саундтрека"> |

## 🚀 Как пользоваться

1. Отправьте боту ссылку или `артист — трек`. Текст над ссылкой станет текстом поста.
2. Нажмите **✏️ Изменить**, если хотите поправить текст, теги, вид или кнопки.
3. Нажмите **↗️ Поделиться** или **📣 Опубликовать** — пост уйдёт в чат или канал.

| Команда | Что делает |
| --- | --- |
| `/start` | Новый пост и меню |
| `/crate` | Моя подборка |
| `/settings` | Язык, вид и подпись |
| `/channel` | Проверить права бота в канале |
| `/help` | Как это работает |
| `/privacy` | Мои данные и их удаление |

## 🛠 Своя копия

Нужны Python 3.11+ и токен бота от [@BotFather](https://t.me/BotFather).

```bash
git clone https://github.com/StonerHand/stonerhand-soundlinks-bot.git
cd stonerhand-soundlinks-bot
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env   # впишите BOT_TOKEN
python -m music_links_bot
```

Для продакшена: Vercel (webhook), Upstash Redis (хранение) и Upstash QStash (очередь отложенных постов). Пошагово — в [руководстве по запуску](docs/SETUP.ru.md).

## 🧩 Как устроено

```
Telegram ──▶ Vercel /api/telegram ──▶ поиск (Songlink, iTunes, MusicBrainz, YouTube, кино)
                                   └─▶ черновик в Upstash Redis ──▶ пост в чат или канал
QStash каждые 5 мин ──▶ /api/queue_worker ──▶ отложенные публикации
```

Python, [python-telegram-bot](https://python-telegram-bot.org), serverless-функции Vercel, Telegram Bot API 10.3. Код разложен на 11 разделов, которые зависят друг от друга только сверху вниз. CI проверяет Python 3.11–3.14: 1300+ тестов с покрытием от 85%, типы, стиль, безопасность, порядок слоёв и аудит зависимостей; живые проверки провайдеров каждые 6 часов. Картинки выше собраны из настоящих текстов и кнопок бота (`scripts/readme_previews.py`), и тест не даёт им устареть. Подробности — в [архитектуре](docs/ARCHITECTURE.ru.md), изменения — в [CHANGELOG](CHANGELOG.md) и [релизах](https://github.com/StonerHand/stonerhand-soundlinks-bot/releases).

## 📄 Лицензия

[MIT](LICENSE) © StonerHand

<p align="center"><a href="https://t.me/StonerHandBot"><strong>Соберите свой первый пост ↗</strong></a></p>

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
  <img src="docs/assets/hero.png" width="100%" alt="Ссылка превращается в пост с обложкой, тегами и кнопкой прослушивания">
</p>

## StonerHand 3.1.2

При повторном нажатии бот показывает состояние отправки перед подготовкой коллажа. Inline использует один снимок подборки для восстановления позиций, названия и комментария.

Комментарий и отмена удаления сохраняются вместе с подборкой. При смене канала или редактировании карточки старая кнопка обновляет меню. Если Telegram не подтвердил отправку, сначала проверь канал, затем подтверди повтор в боте.

Бот защищает от повторной отправки той же версии подборки в тот же канал из разных сообщений. В Redis отметка хранится 90 дней. Если вы меняли название или комментарий, публикуйте из обновлённого меню. Сброс настроек включает подпись и выполняется одной операцией Redis.

Отправьте ссылку или запрос вида «исполнитель — название». В личном чате можно изменить комментарий, хештеги и обложку, затем переслать карточку. Владелец публикует в канал **одним нажатием**. Проверьте выбранный канал в `/settings` перед первой публикацией.

- В чате и через `@StonerHandBot` у музыкальных карточек общий дизайн. Высота шрифта подписи — 3,75% высоты изображения. Для готовых фотографий используется новый ключ кеша.
- Кнопка прослушивания ведёт на Song.link или Album.link. При недоступности агрегатора бот может показать проверенную прямую ссылку. Доступность сервисов зависит от релиза и региона.
- Если известны названия треков, альбом может содержать раскрывающийся список. Длинные списки ограничены размером сообщения.
- Отправьте от 2 до 12 ссылок или откройте `/crate`. В подборке есть коллаж, нумерованный список и отдельная строка кнопок для каждого релиза. При отсутствии части обложек доступно упрощённое превью. Для длинных ссылок обмена нужен Redis, срок действия короткого кода — 180 дней.
- «Последние посты» показывает до 10 недавних карточек из личных черновиков. Удалённые и истёкшие записи скрыты.
- Владелец (`ADMIN_CHAT_ID`) меняет подпись, хештеги, трек-лист, канал и язык. Сброс возвращает русский язык, включённые теги и трек-лист, подпись и канал из окружения. Старые сообщения не редактируются.

### Переход с 2.x

Персональные стили и автоматическая публикация по прошлому шаблону больше не применяются к новым постам. Сохранённая подпись остаётся. Настройки публикаций хранятся отдельно в `settings:publication:v3`.

Встроенной отложенной отправки больше нет. Старые задания в `queue:v1` не исполняются и не удаляются при обновлении. Отключите ранее созданное расписание QStash для `/api/queue_worker` и проверьте задания перед откатом на 2.x. В старой версии они могут быть отправлены сразу.

## 📱 Как выглядит

| Пост в канале | Черновик в боте | Подборка с клипами | Сериал с Netflix |
| :---: | :---: | :---: | :---: |
| <img src="docs/assets/post.png" width="200" alt="Пост с обложкой и кнопкой прослушивания"> | <img src="docs/assets/draft.png" width="200" alt="Черновик с кнопками редактора"> | <img src="docs/assets/collection.png" width="200" alt="Подборка с коллажем из обложек и кадров клипов"> | <img src="docs/assets/netflix.png" width="200" alt="Карточка сериала с кнопками Netflix, трейлера и саундтрека"> |

## 🚀 Как пользоваться

1. Отправьте боту ссылку или `артист — трек`. Текст над ссылкой станет текстом поста.
2. Нажмите **✏️ Изменить**, если хотите поправить комментарий, теги или обложку.
3. Нажмите **↗️ Поделиться** или **📣 Опубликовать** — пост уйдёт в чат или канал.

| Команда | Что делает |
| --- | --- |
| `/start` | Новый пост и меню |
| `/crate` | Моя подборка |
| `/settings` | Общие настройки владельца |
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

Для продакшена: Vercel (webhook) и Upstash Redis (хранение). Пошагово — в [руководстве по запуску](docs/SETUP.ru.md).

## 🧩 Как устроено

```
Telegram ──▶ Vercel /api/telegram ──▶ поиск (Songlink, iTunes, MusicBrainz, YouTube, кино)
                                   └─▶ черновик в Upstash Redis ──▶ пост в чат или канал
```

Python, [python-telegram-bot](https://python-telegram-bot.org), serverless-функции Vercel, Telegram Bot API 10.3. Код разложен на 11 разделов, которые зависят друг от друга только сверху вниз. CI проверяет Python 3.11–3.14: 1200+ тестов с покрытием от 85%, типы, стиль, безопасность, порядок слоёв и аудит зависимостей; живые проверки провайдеров каждые 6 часов. Картинки выше собраны из настоящих текстов и кнопок бота (`scripts/readme_previews.py`), и тест не даёт им устареть. Подробности — в [архитектуре](docs/ARCHITECTURE.ru.md), изменения — в [CHANGELOG](CHANGELOG.md) и [релизах](https://github.com/StonerHand/stonerhand-soundlinks-bot/releases).

## 📄 Лицензия

[MIT](LICENSE) © StonerHand

<p align="center"><a href="https://t.me/StonerHandBot"><strong>Соберите свой первый пост ↗</strong></a></p>

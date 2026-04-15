# Habit Tracker Telegram Bot

Минималистичный Telegram-бот для отслеживания привычек с:

- inline-меню
- системой уровней и XP
- статистикой
- наградами
- сбросом/удалением привычек с обязательной текстовой причиной

## Запуск

1. Установить зависимости:

```bash
pip install -r requirements.txt
```

2. Указать токен бота (PowerShell):

```bash
$env:TELEGRAM_BOT_TOKEN="YOUR_TOKEN"
```

Или создать файл `.env` рядом с `bot.py`:

```bash
TELEGRAM_BOT_TOKEN=YOUR_TOKEN
```

3. Запустить:

```bash
python bot.py
```

База данных SQLite (`habit_tracker.db`) создается автоматически.

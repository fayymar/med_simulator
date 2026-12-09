# AI Patient Simulator

Тренажёр для медицинского обучения с ИИ-пациентом.

## Структура репозитория

| Папка | Что внутри | Где работает |
|-------|-----------|--------------|
| `/` (корень) | Фронтенд: статические страницы `index.html`, `case2.html`, `exam.html`, `register.html`, `admin.html`, `images/` | GitHub Pages |
| `api/` | Бэкенд на FastAPI (`main.py`): регистрация и вход, чат с ИИ, Telegram, поиск; ключи хранит только сервер | Render |

Раньше бэкенд лежал в отдельном репозитории `medical-simulator-api`. История его коммитов сохранена в `api/`.

## Деплой бэкенда

В настройках сервиса на Render укажите:

- Repository: `medical-simulator`
- **Root Directory: `api`**
- Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT` (также записан в `api/Procfile`)

Переменные окружения (`GROQ_API_KEY`, `SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, `TELEGRAM_BOT_TOKEN`, `ADMIN_KEY`) задаются только в Render и не хранятся в репозитории.

`SUPABASE_SCHEMA` — схема Postgres с таблицами тренажёра (по умолчанию `public`). Если таблицы лежат в отдельной схеме общего проекта Supabase, укажите её, например `medsim`, и добавьте эту схему в Supabase → Project Settings → Data API → Exposed schemas.

## Локальный запуск бэкенда

```bash
cd api
pip install -r requirements.txt
GROQ_API_KEY=your_key uvicorn main:app --reload
```

Сервер запустится на http://localhost:8000

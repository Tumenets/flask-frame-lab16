# Лабораторная работа № 1. Вариант 16

Приложение Flask добавляет внешнюю рамку заданной толщины, строит гистограмму RGB исходного изображения, ведёт журнал загруженных файлов в SQLite (`/files`) и предоставляет эндпоинт верификации (`/verify`).

## Локальный запуск

Откройте PowerShell в каталоге приложения. Требуется Python 3.12.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
$env:SECRET_KEY = "dev-local-secret-key"
.\.venv\Scripts\python.exe app.py
```

Если переменная `SECRET_KEY` не задана локально, приложение создаёт и переиспользует общий локальный файл ключа `instance/.secret_key`, благодаря чему сессии и капча остаются совместимыми между процессами и воркерами. В production-режиме (`RENDER=true` или `REQUIRE_SECRET_KEY=1`) отсутствие `SECRET_KEY` вызывает явную ошибку запуска.

Перейдите на [127.0.0.1:5000](http://127.0.0.1:5000/). Загрузите `example.png`, задайте толщину 24 пикселя, введите код с картинки и нажмите «Добавить рамку». Для примера ожидаются размеры 600 × 360 и 648 × 408 пикселей, а также по 216 000 отсчётов в каждом канале. Таблица ранее загруженных файлов доступна по адресу `/files`, эндпоинт верификации — по адресу `/verify`.

## Автоматическая проверка

```powershell
.\.venv\Scripts\python.exe -m unittest -v
```

Конфигурация GitHub Actions в `.github/workflows/tests.yml` запускает те же проверки при push и pull request.

## Конфигурация для Render

В корне проекта расположен `render.yaml`. Он задаёт установку из `requirements-render.txt`, запуск через Waitress на порту `PORT`, автоматическую генерацию `SECRET_KEY` и защищённую cookie сессии для HTTPS.

Для локальной проверки WSGI-запуска в PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-render.txt
$env:SECRET_KEY = "local-waitress-secret-key"
.\.venv\Scripts\waitress-serve.exe --listen=127.0.0.1:8000 app:app
```

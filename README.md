# City News Network — парсер, рерайтер и публикатор для сетки городских каналов в MAX

Инструментарий для автоматического сбора новостей с городских сайтов (начиная с **Казани**), очистки и рерайта текста через **YandexGPT** или **GigaChat**, прикрепления главной картинки новости, предмодерации в Telegram и публикации в каналы мессенджера **MAX** (напрямую через Bot API или через промежуточный канал/экспорт, пока нет своего токена MAX).

## Возможности

- **Мультигородская архитектура:** в [config/cities.yaml](config/cities.yaml) задаётся список городов (`kazan` включён по умолчанию, добавлен шаблон для второго города). Для каждого города настраиваются свои источники, стоп-слова, промпт стиля, хештеги и ID канала.
- **Гибкий парсер:** поддержка RSS/Atom и HTML-списков; дозагрузка полной страницы статьи, поиск главной картинки (`og:image`, `twitter:image`, JSON-LD, крупные `<img>`), проверка минимального размера картинки и конвертация в JPEG через `Pillow`.
- **Умная дедупликация (3 уровня):**
  1. Нормализованный URL (без `utm_*`);
  2. Похожесть заголовков между разными СМИ города;
  3. **Смысловая LLM-дедупликация** (`SEMANTIC_DEDUP_LIMIT=15`): нейросеть перед публикацией сверяет новую статью с последними 15 постами канала, чтобы отсеять одинаковые события, описанные разными словами.
- **Рерайт и гео-фильтр:** готовые клиенты **YandexGPT** и **GigaChat** (с кэшированием OAuth-токена) + режим `mock` для сухого теста без API-ключей.
- **Предмодерация в Telegram:** бот присылает готовый пост с фото и кнопками **`✅ Опубликовать`**, **`🔄 Переписать`**, **`❌ Пропустить`**.
- **3 режима доставки одобренных постов (`PUBLISHERS`):**
  1. `local_export` — сохраняет готовые `post.txt`, `image.jpg` и `meta.json` в папку `ready_posts/` (работает сразу, без токена MAX).
  2. `telegram_bridge` — публикует одобренный пост в промежуточный Telegram-канал (удобно для автокросспостинга в MAX через SMMplanner / PlanerMAX / TG⇄MAX бота, если нет статуса самозанятого/ИП).
  3. `max_bot` — прямая публикация в MAX Bot API (`https://platform-api2.max.ru`: `POST /uploads` → `POST /messages?chat_id=...`). Одного бота можно добавить админом сразу во все каналы сетки.

---

## Быстрый старт (уже настроено «из коробки»)

Файл `.env` уже создан в режиме `LLM_PROVIDER=mock` и `PUBLISHERS=local_export`, чтобы вы могли сразу проверить работу парсера без ввода ключей:

1. **Пробный запуск в один клик:** запустите **`start_check.bat`** (или выполните в терминале):
   ```powershell
   python run_pipeline.py --once --city kazan --auto-publish
   ```
   Скрипт соберёт свежие новости Казани, скачает и проверит картинки, сохранит готовые посты в `ready_posts/kazan/` и автоматически откроет **`ready_posts/preview.html`** с карточками и кнопкой «Скопировать текст».
2. **Подключение рерайта (YandexGPT или GigaChat):** откройте `.env`, смените `LLM_PROVIDER=mock` на `yandex` (заполните `YANDEX_FOLDER_ID` и `YANDEX_API_KEY`) или `gigachat` (заполните `GIGACHAT_CREDENTIALS`).
3. **Запуск с предмодерацией в Telegram:** впишите `TG_MOD_BOT_TOKEN` (от `@BotFather`) и `TG_MOD_CHAT_ID` в `.env` и запустите **`start_moderator.bat`** (или `python run_moderator.py --with-pipeline`).
4. **Запуск полного автопилота (без предмодерации):** настройте `LLM_PROVIDER` (`gigachat` или `yandex`) и `PUBLISHERS` (`max_bot` или `telegram_bridge`) в `.env`, затем запустите **`start_autopilot.bat`**.

---

## Где взять ключи для GigaChat

1. Перейдите в студию разработчиков Сбера: [developers.sber.ru/studio](https://developers.sber.ru/studio) и войдите через **Сбер ID**.
2. Нажмите **«Создать проект»** и выберите продукт **GigaChat API**.
3. Откройте настройки созданного проекта и скопируйте **«Ключ авторизации»** (строка в Base64 — показывается один раз, сразу сохраните).
4. Вставьте его в `.env`:
   ```env
   LLM_PROVIDER=gigachat
   GIGACHAT_CREDENTIALS=ваш_ключ_авторизации
   GIGACHAT_SCOPE=GIGACHAT_API_PERS
   GIGACHAT_MODEL=GigaChat-2
   ```
   *(Для ИП/ООО используется `GIGACHAT_API_B2B` или `GIGACHAT_API_CORP`).*

---

## Деплой 24/7 на российский VPS (Docker или systemd)

### Вариант А: Docker Compose (рекомендуется)
`Dockerfile` уже сам скачивает и устанавливает корневые сертификаты Минцифры РФ (нужны для GigaChat и MAX Bot API):
```bash
docker compose up -d --build
```
Логи автопилота: `docker compose logs -f autopilot`.

### Вариант Б: `systemd` на Ubuntu / Debian
```bash
sudo cp -r . /opt/city_news_network
cd /opt/city_news_network
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt curl_cffi
sudo cp deploy/city-news.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now city-news
```

---

## Подключение прямой публикации в MAX (когда получите токен бота)

1. Выпустите бота в `@MasterBot` или через [business.max.ru](https://business.max.ru/self) (требуется верификация самозанятого, ИП или ООО) и добавьте его администратором в канал Казани (и остальные каналы сетки).
2. Пропишите `MAX_BOT_TOKEN` в `.env` и узнайте ID каналов:
   ```powershell
   python run_pipeline.py --list-max-chats
   ```
3. Впишите полученные `chat_id` в `config/cities.yaml` и добавьте `max_bot` в `PUBLISHERS` в `.env`:
   ```env
   PUBLISHERS=local_export,max_bot
   ```
4. На Linux/Docker-серверах установите корневые сертификаты Минцифры РФ (или укажите путь к файлу в `MAX_CA_BUNDLE`).

---

## Запуск тестов

```powershell
python -m unittest discover -s tests -v
```

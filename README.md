# tg-bot-mirror

Один бот, два направления.

**Наружу** — по HTTP приходит запрос (JSON или multipart), в Telegram уходят
сообщения во все перечисленные чаты.

**Внутрь** — те же люди пишут боту у себя в чатах, и `/save` кладёт их
сообщения в базу знаний, которую читают и бот, и HTTP-клиенты.

```text
POST /send ──▶ валидация ──▶ 202 + job_id ──▶ очередь ──▶ воркер
                                                           ├─ картинка грузится один раз → file_id
                                                           ├─ рассылка в N чатов по file_id
                                                           ├─ лимиты 25/с, 18/мин на чат
                                                           └─ ретрай на 429 с учётом retry_after

/save notes/deploy/checklist  ──▶  storage/kb/notes/deploy/checklist.md
   (чат)                             + storage/index.db  (метаданные, ревизии, FTS)
                                     + storage/files/…   (вложения)
                                 ◀──  /get · /ls · /find · GET /kb/note/…
```

## Запуск

```bash
python -m venv .venv && .venv/Scripts/pip install -r requirements.txt   # Windows
cp .env.example .env            # TG_BOT_TOKEN, API_TOKEN, TG_MODE
.venv/Scripts/python -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Интерактивная документация: <http://localhost:8000/docs> · проверка живости: `/healthz`

`TG_MODE=polling` не требует публичного адреса. `TG_MODE=webhook` требует
`WEBHOOK_BASE_URL` и `WEBHOOK_SECRET` от 16 символов, и регистрирует
`POST /tg/webhook`. `TG_MODE=off` полностью отключает входящую половину.

Все HTTP-эндпоинты, кроме вебхука Telegram, требуют
`Authorization: Bearer <API_TOKEN>`.

## Люди и чаты — один файл

`chats.yaml` описывает команду один раз, и его используют обе половины:

```yaml
users:            # он же allowlist базы знаний
  alice: 111111111
  bob: 222222222
targets:
  alerts: [-1001234567890, "@my_alerts_channel"]
  team: ["user:alice", "user:bob"]        # пишет в личку людям выше
  dev_topic: [{chat_id: -1001234567890, message_thread_id: 42}]
```

Свой id человек узнаёт командой `/whoami`. `POST /targets/reload` перечитывает
файл без рестарта; `ALLOWED_USER_IDS` в `.env` переопределяет allowlist, если
его нужно держать отдельно от списка для рассылки.

---

## Наружу: HTTP → Telegram

| Метод | Путь | Назначение |
| --- | --- | --- |
| POST | `/send` | текст и/или картинка как **URL** или **base64** (JSON) |
| POST | `/send/upload` | текст и/или картинка файлом (**multipart**) |
| GET | `/send/{job_id}` | статус задачи по каждому чату |
| GET | `/targets` · POST `/targets/reload` | именованные группы чатов |

### Три приёмника картинки

**1. По URL** — Telegram скачивает файл сам. Лимит 5 MB, нужен правильный MIME.

```bash
curl -X POST localhost:8000/send -H "Authorization: Bearer $API_TOKEN" \
  -H 'Content-Type: application/json' -d '{
    "target": "alerts",
    "text": "<b>Deploy finished</b>",
    "parse_mode": "HTML",
    "image_url": "https://example.com/chart.png"
  }'
```

**2. base64 в JSON** — грузится как multipart. 10 MB после декодирования,
префикс `data:image/png;base64,…` принимается и срезается.

```json
{ "chats": [-1001234567890], "text": "report", "image_base64": "iVBORw0KGgo...", "image_filename": "report.png" }
```

**3. multipart/form-data** — сам файл, для больших картинок или когда раздувание
base64 (+33 % к размеру тела) нежелательно.

```bash
curl -X POST localhost:8000/send/upload -H "Authorization: Bearer $API_TOKEN" \
  -F 'file=@chart.png' -F 'target=alerts' -F 'text=report'
# либо отдать всё тело JSON одним полем:
curl -X POST localhost:8000/send/upload -H "Authorization: Bearer $API_TOKEN" \
  -F 'file=@chart.png' -F 'payload={"target":"team","text":"report","parse_mode":"HTML"}'
```

### Выбор чатов

Работают оба способа, и они объединяются с дедупликацией:

```json
{ "target": "alerts" }                                 // именованная группа
{ "target": ["alerts", "team"] }                       // несколько групп
{ "target": "user:alice" }                             // один человек по алиасу
{ "chats": [-1001234567890, "@channel"] }              // сырые id
{ "chats": [{"chat_id": -1001234567890, "message_thread_id": 42}] }  // топик форума
```

### Ответ

`202 Accepted` сразу — один медленный чат не должен держать вызывающего:

```json
{ "job_id": "9f2c...", "status": "queued", "chats": 3 }
```

Дальше `GET /send/{job_id}`:

```json
{ "job_id": "9f2c...", "status": "done", "total": 3, "sent": 2, "failed": 1,
  "results": [
    { "chat_id": -1001234567890, "ok": true, "message_ids": [581] },
    { "chat_id": "@channel", "ok": false, "error": "TelegramForbiddenError: bot was kicked" }
  ] }
```

Задачи доступны для опроса в течение `JOB_TTL_SECONDS` (по умолчанию 1 ч).

---

## Внутрь: чат → база знаний

Неявно не сохраняется ничего. Сообщение становится заметкой только по команде,
как правка вики — на обычное сообщение бот отвечает подсказкой.

| Команда | Что делает |
| --- | --- |
| `/save <path> [text]` | записать заметку, заменив её тело |
| `/append <path> [text]` | дописать к существующей заметке |
| `/get <path>` | прочитать заметку вместе с вложением |
| `/ls [path]` | показать папки и заметки на этом уровне |
| `/find <query>` | полнотекстовый поиск (SQLite FTS5) |
| `/history <path>` | ревизии, свежие сверху |
| `/revert <path> <rev>` | восстановить старую ревизию как новую |
| `/rm <path>` | удалить заметку, её ревизии и файл |
| `/stats` · `/whoami` · `/help` | размер базы · свои id · список команд |

Три способа наполнить заметку, чтобы ничего не перепечатывать:

```text
/save notes/deploy/checklist restart the worker, then check the logs
```

```text
(ответом на чужое сообщение)  /save notes/quotes/bob
```

```text
(фото или файл с подписью)  /save notes/charts/october
```

Вложение скачивается в `storage/files/<path>/` и запоминается по `file_id`,
поэтому `/get` отдаёт его обратно без повторной загрузки.

### Куда это ложится

```text
storage/
  kb/notes/deploy/checklist.md    заметка с коротким frontmatter: читаемая, git-diff'абельная
  files/notes/charts/october.jpg  вложения
  index.db                        метаданные, ревизии, полнотекстовый индекс
```

SQLite — источник истины для метаданных и поиска; `.md` — рендер-копии, чтобы
база оставалась читаемой без запущенного сервиса.

Пути: через слеш, до 8 уровней, буквы (кириллица тоже), цифры, `.`, `_`, `-`.
`..`, пробелы и ведущая пунктуация отбиваются — эта проверка единственное, что
стоит между сообщением в чате и файловой системой, и она покрыта тестом.

### Та же база по HTTP

| Метод | Путь |
| --- | --- |
| GET | `/kb/list?prefix=notes` |
| GET | `/kb/search?q=words` |
| GET · PUT · DELETE | `/kb/note/{path}` |
| GET | `/kb/history/{path}` · POST `/kb/revert/{path}?revision=2` |
| GET | `/kb/file/{path}` (скачивает вложение) |
| GET | `/kb/stats` |

```bash
curl -X PUT localhost:8000/kb/note/notes/deploy/checklist \
  -H "Authorization: Bearer $API_TOKEN" -H 'Content-Type: application/json' \
  -d '{"text":"written by n8n","mode":"append","author_name":"n8n"}'
```

То есть workflow читает то, что команда написала в чате, а команда читает в чате
то, что написал workflow. В ревизиях видно, кто что сделал.

## n8n

Нода HTTP Request, POST, `Authorization: Bearer <API_TOKEN>`:

* картинка уже лежит в вебе → тело JSON с `image_url`
* нода **Convert to File / Extract from File** → `image_base64` из бинарного
  поля (`{{ $binary.data.data }}`), либо
* тип тела **Form-Data**, поле `file` = бинарное свойство, поле `payload` =
  `{{ JSON.stringify({target: "alerts", text: $json.message}) }}`
* записать прогон в базу: `PUT /kb/note/runs/{{ $execution.id }}`

## Деплой: Docker Compose на VPS

Сервис слушает только `127.0.0.1`, наружу его отдаёт reverse proxy. Это
основной сценарий: на сервере обычно уже есть веб-сервер, и два процесса за
порты 80/443 не дерутся.

### Вариант 1: на сервере уже работает Caddy

Так развёрнут текущий сервер: по `https://95-181-175-111.sslip.io/` отвечает
существующий сайт, сервис добавляется рядом отдельным поддоменом.

```bash
git clone <repo> && cd tg-bot-mirror
cp .env.example .env
openssl rand -hex 24      # для API_TOKEN
openssl rand -hex 24      # для WEBHOOK_SECRET
```

В `.env` обязательно:

```ini
APP_PORT=8081
TG_BOT_TOKEN=...
API_TOKEN=<сгенерированный>
TG_MODE=webhook
WEBHOOK_BASE_URL=https://tg.95-181-175-111.sslip.io
WEBHOOK_SECRET=<сгенерированный>
```

Поддомен резолвить не нужно настраивать: `sslip.io` отдаёт тот же адрес
(`tg.95-181-175-111.sslip.io` → `95.181.175.111`), сертификат Caddy выпустит
сам. Поднимаем сервис и подключаем его к существующему Caddy:

```bash
docker compose up -d --build
curl http://127.0.0.1:8081/healthz          # отвечает только с самого сервера

sudo cp deploy/tg-bot-mirror.caddy /etc/caddy/sites-enabled/
grep -q 'import sites-enabled' /etc/caddy/Caddyfile   || echo 'import sites-enabled/*' | sudo tee -a /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy

curl https://tg.95-181-175-111.sslip.io/healthz
docker compose logs -f app                   # ждём "bot @… ready" и "webhook set to …"
```

Если каталога `sites-enabled` нет — содержимое `deploy/tg-bot-mirror.caddy`
просто вставляется в `/etc/caddy/Caddyfile` как есть. Существующий сайт при
этом не трогается: у него свой блок, Caddy выбирает блок по имени хоста.

Порт в `deploy/tg-bot-mirror.caddy` (`reverse_proxy 127.0.0.1:8081`) должен
совпадать с `APP_PORT` в `.env`.

### Вариант 2: на сервере nginx

То же самое, только блок пишется руками:

```nginx
server {
    listen 443 ssl;
    server_name tg.95-181-175-111.sslip.io;

    # сертификат: sudo certbot --nginx -d tg.95-181-175-111.sslip.io
    ssl_certificate     /etc/letsencrypt/live/tg.95-181-175-111.sslip.io/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/tg.95-181-175-111.sslip.io/privkey.pem;

    client_max_body_size 32M;   # выше MAX_IMAGE_BYTES / MAX_ATTACHMENT_BYTES

    location / {
        proxy_pass http://127.0.0.1:8081;
        proxy_set_header Host              $host;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

### Вариант 3: пустой сервер, прокси нет

Тогда поднимается Caddy из комплекта — он займёт 80/443 и сам выпустит
сертификат для `DOMAIN` из `.env`:

```bash
docker compose -f docker-compose.yml -f docker-compose.standalone.yml up -d --build
```

### Эксплуатация

```bash
docker compose up -d --build          # обновление после git pull
docker compose logs -f app            # логи (ротация 10 MB × 3 настроена)
docker compose down                   # остановка, тома остаются

# бэкап базы знаний
docker run --rm -v tg-bot-mirror_storage:/data -v "$PWD":/backup alpine   tar czf /backup/kb-$(date +%F).tar.gz -C /data .
```

База знаний лежит в именованном томе `storage`, смонтированном в `/data`.
`chats.yaml` подключён с хоста только на чтение: правите файл, затем
`curl -X POST https://tg.95-181-175-111.sslip.io/targets/reload -H "Authorization: Bearer $API_TOKEN"` —
рестарт не нужен.

Без домена можно жить на polling: `TG_MODE=polling` в `.env`, прокси не нужен
вообще, HTTP API доступен по `127.0.0.1:8081` из внутренней сети.

**Один экземпляр.** В `CMD` намеренно нет `--workers`: очередь доставки,
лимитер и журнал задач живут в процессе, а два поллера на одном токене дерутся
за апдейты. Масштабирование — только через вынос очереди и индекса наружу, см.
«Перед продакшеном».

Контейнер работает под непривилегированным пользователем; `/data` создаётся в
образе уже с нужным владельцем, иначе пустой том смонтировался бы под `root` и
база знаний не записалась бы.

## Лимиты Telegram, которые сервис соблюдает

| Лимит | Значение | Как обрабатывается |
| --- | --- | --- |
| текст сообщения | 4096 символов | режется по переводам строк и пробелам |
| подпись к фото | 1024 символа | влезает → подпись; длиннее → сначала фото, потом текст |
| картинка по URL | 5 MB | уходит в Telegram как есть |
| загрузка картинки | 10 MB | свыше `MAX_IMAGE_BYTES` — `413` |
| вложение в базу | `MAX_ATTACHMENT_BYTES`, 20 MB | отказ сообщением в чат |
| пересылка по `file_id` | без лимита | грузится один раз, дальше переиспользуется |
| рассылка | ~30 сообщений/с | глобальный token bucket, по умолчанию 25/с |
| на один групповой чат | ~20 сообщений/мин | скользящее окно, по умолчанию 18/мин |
| `429 Too Many Requests` | — | спим `retry_after`, штрафуем чат, до 3 попыток |

`ALLOW_PAID_BROADCAST=true` проставляет `allow_paid_broadcast` в каждом вызове:
до 1000 сообщений/с, **0.1 Telegram Stars за сообщение списывается с баланса бота**.

Без ретрая, поштучно по чатам: `TelegramForbiddenError` (бота выгнали, чат не
найден), `TelegramBadRequest` (битая разметка) — чат попадает в `failed`,
остальные идут дальше.

## О безопасности

* Маршрут вебхука регистрируется **только** при `TG_MODE=webhook`, а
  `WEBHOOK_SECRET` от 16 символов обязателен. Эндпоинт не может нести bearer-токен
  (Telegram его не пошлёт), поэтому заголовок с секретом — единственное
  доказательство подлинности апдейта. А `user_id` приходит в теле запроса, то
  есть незащищённый эндпоинт позволил бы любому подделать сообщение от
  разрешённого пользователя и писать в базу.
* Упавший апдейт подтверждается `200`, а не `5xx`: на 5xx Telegram досылает его
  часами.
* Неизвестный пользователь получает отказ в личке и тишину в группе; ничего из
  присланного им не сохраняется.
* `API_TOKEN` сверяется через `secrets.compare_digest`.

## Тесты

```bash
.venv/Scripts/python -m pytest tests -q      # 31 тест, без токена и без сети
```

Объект Bot застабан, поэтому команды проходят через настоящий Dispatcher aiogram
и настоящее хранилище. Покрыто: авторизация с обеих сторон, разрешение таргетов и
пользовательских алиасов, переиспользование `file_id`, разбиение текста и подписи,
топики форума, все три приёмника картинки, проверка размеров, `/save` из текста,
из ответа и из подписи к фото, append/revert/history, `/rm` вместе с файлом,
обход каталога в путях, секрет вебхука и HTTP-эндпоинты базы знаний.

## Перед продакшеном

* Очередь и журнал задач живут в процессе (`asyncio.Queue` + словарь): рестарт
  теряет очередь, реплики не видят состояние друг друга. Замените
  [app/worker.py](app/worker.py) и [app/jobs.py](app/jobs.py) на Redis/RabbitMQ —
  маршруты используют только `submit` / `create` / `get`.
* Лимитер — на процесс. При N репликах делите лимиты на N или выносите корзины
  в Redis.
* `TG_MODE=polling` обязан работать ровно в одном процессе: два поллера на одном
  токене дерутся за апдейты. Webhook масштабируется, SQLite — нет: держите
  хранилище на одном томе либо переносите индекс в Postgres.
* Добавьте ключ идемпотентности, если продюсер может ретраить, иначе повторный
  прогон n8n отправит всё дважды.

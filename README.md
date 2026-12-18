# mail.pro

Скрипт для архивации корпоративной почты через IMAP с поддержкой нескольких аккаунтов, инкрементальной синхронизацией и логированием.

## Возможности

- Подключение к IMAP-серверу по SSL (порт 993)
- Обход всех папок ящика, кроме «Корзина» и «Спам»
- Группировка переписки по контактам (по `From` / `To` / `Cc` с учётом собственного адреса)
- Сохранение переписки в `.eml` с HTML-дайджестом и вложениями
- Поддержка нескольких аккаунтов через `accounts.json`
- Инкрементальная синхронизация: хранение `last_uid` и `UIDVALIDITY` по каждой папке — повторный запуск скачивает только новые письма
- Автоматическое переподключение при обрыве сессии
- Логирование в консоль и в файл с ротацией (10 МБ × 5 файлов)
- Обработка ошибок по аккаунтам: падение одного не останавливает остальные


## Требования

- Python 3.12+
- Docker (для запуска в контейнере)
- Доступ к IMAP-серверу по SSL (порт 993)

## Установка и запуск

### Локально (без Docker)

```bash
pip install -r requirements.txt
export ACCOUNTS_FILE=/path/to/accounts.json
python mail.pro.py

## Сборка образа

docker build -t mail.pro:latest .

## Запуск

docker run --rm \
  -v ${PWD}/accounts.json:/data/accounts.json:ro \
  -v ${PWD}/archive:/data/archive \
  mail.pro:latest

## Настройка аккаунтов

Создайте accounts.json в корне проекта (не коммитить в git):
[
  {
    "imap_server": "imap.example.ru",
    "username": "user1@example.ru",
    "password": "пароль1",
    "base_save_dir": "/data/archive/account1"
  },
  {
    "imap_server": "imap.example.ru",
    "username": "user2@example.ru",
    "password": "пароль2",
    "base_save_dir": "/data/archive/account2"
  }
]

## Инкрементальная синхронизация:

{
  "INBOX": {
    "last_uid": 1234,
    "uidvalidity": 1700000000
  }
}

-При повторном запуске скачиваются только письма с UID > last_uid. Если UIDVALIDITY изменился (сервер перенумеровал письма) — папка обрабатывается с нуля.

-Состояние сохраняется после каждого письма, поэтому при падении контейнера прогресс не теряется.

## Логирование

-Файл /data/archive/mail.pro.log — уровень DEBUG, ротация 10 МБ × 5 файлов

## CI/CD

-GitHub Actions (.github/workflows/docker.yml):

-Сборка образа — docker build

-Проверка синтаксиса — python -m py_compile mail.pro.py

-Сканирование безопасности — Trivy (ignore-unfixed: true, блокирует только исправимые уязвимости)

-Публикация — push в GitHub Container Registry (ghcr.io) при пуше в main


## Kubernetes (minikube)

### Компоненты
- ConfigMap `mail.pro-config` — неконфиденциальные параметры (IMAP-сервер, логины)
- Secret `mail.pro-passwords` — пароли (передаются через envFrom)
- PVC `mail.pro-archive` — архив и состояние синхронизации
- Job `mail.pro` — одноразовая задача архивации

### Запуск
kubectl apply -f k8s/pvc.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/job.yaml
kubectl logs -l job-name=mail.pro

### Безопасность
- Контейнер работает от non-root (uid 1000)
- `readOnlyRootFilesystem: true`
- `allowPrivilegeEscalation: false`
- Пароли не хранятся в манифестах и не монтируются как файлы

Инцидент
-Job показывал 0 писем, хотя письма были. Диагностика: зашла в debug Pod, увидела _sync_state.json с last_uid, который блокировал синхронизацию. Удалила state, перезапустила — письма скачались. Вывод: stateful-задачи в K8s требуют явного управления состоянием.

Автоматизация
-Скрипт архивации почты: от локального Python до Job в minikube с CI/CD и сканированием уязвимостей.

Неудача
-minikube delete снесла PVC вместе с данными. Пришлось пересобрать образ, пересоздать Secret/ConfigMap/PVC. Вывод: для продакшена нужен backup PVC или внешнее хранилище

## Итого

-Trivy блокирует только исправимые уязвимости (ignore-unfixed), потому что иначе пайплайн встаёт на CVE без патча

-Пароли в Secret, но Secret в etcd хранится в base64 — для продакшена нужен Vault или External Secrets Operator

-PVC ReadWriteOnce — Job нельзя масштабировать на несколько реплик; для параллельной архивации нужно ReadWriteMany или шардирование по аккаунтам
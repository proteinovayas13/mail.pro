# Обновляем системные пакеты Debian до последних версий безопасности.
# Это нужно, чтобы закрыть CVE в базовом образе (libc6, openssl, libzstd1 и др.),
# которые Trivy находит при сканировании.
#   apt-get update              — обновляет список пакетов из репозиториев Debian
#   apt-get upgrade -y          — обновляет все установленные пакеты
#   --no-install-recommends     — не ставит рекомендованные (лишние) пакеты
#   rm -rf /var/lib/apt/lists/* — очищает кэш apt, чтобы образ не разросся

FROM python:3.12-slim

RUN apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY mail.pro.py .

ENV IMAP_SERVER=""
ENV USERNAME=""
ENV PASSWORD=""
ENV BASE_SAVE_DIR="/data/archive"

CMD ["python", "mail.pro.py"]
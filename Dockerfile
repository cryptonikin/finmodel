# finmodel — образ сервиса (TASK_F0 §3). Точный тег базы; без лишних системных пакетов.
FROM python:3.12.16-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    FINMODEL_DATA_DIR=/data \
    FINMODEL_SECRETS_DIR=/run/secrets \
    FINMODEL_CONFIG_DIR=/app/config \
    TZ=Europe/Moscow

# Системная tzdata: время МСК для ОС (ротация логов в полночь по Москве), не только для Python.
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates tzdata \
    && ln -sf /usr/share/zoneinfo/Europe/Moscow /etc/localtime \
    && echo "Europe/Moscow" > /etc/timezone \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system --gid 10001 finmodel \
    && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin finmodel \
    && mkdir -p /data && chown 10001:10001 /data

# Добавляем только корень, после скачивания зависимостей. Несовпадение DER SHA-256 останавливает сборку.
COPY certs/Russian_Trusted_Root_CA.cer certs/prepare_root_ca.py /tmp/finmodel-ca/
RUN python /tmp/finmodel-ca/prepare_root_ca.py /tmp/finmodel-ca/Russian_Trusted_Root_CA.cer \
        /usr/local/share/ca-certificates/russian_trusted_root_ca.crt \
    && update-ca-certificates \
    && mkdir -p /etc/finmodel \
    && sha256sum /etc/ssl/certs/ca-certificates.crt > /etc/finmodel/ca-certificates.sha256 \
    && rm /tmp/finmodel-ca/Russian_Trusted_Root_CA.cer /tmp/finmodel-ca/prepare_root_ca.py

COPY app/ /app/app/
COPY config/ /app/config/

USER 10001:10001
ENTRYPOINT ["python", "-m", "app"]
CMD ["version"]

FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Europe/Istanbul \
    APP_ENV=production \
    DATA_DIR=/app/data

RUN apt-get update \
    # Yazı tipleri: CV ve ön yazı PDF'inde "Serifsiz" seçeneği sistemdeki Inter / Liberation Sans ile basılır.
    && apt-get install -y --no-install-recommends tzdata fonts-inter fonts-liberation \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 app \
    && useradd --uid 10001 --gid app --home-dir /app --shell /usr/sbin/nologin app

# İsteğe bağlı: sunucuda oturumu açık Claude Code ile yapay zekâ (bkz. README, "Sunucudaki Claude").
# Yalnız INSTALL_CLAUDE_CLI=1 ile derlenirse kurulur; resmî kurucu imaja bir kez indirilir ve araç
# kendini güncellemez (sürümü yenilemek için imajı yeniden derleyin).
ARG INSTALL_CLAUDE_CLI=0
ARG CLAUDE_CLI_VERSION=stable
RUN if [ "$INSTALL_CLAUDE_CLI" = "1" ]; then \
        apt-get update \
        && apt-get install -y --no-install-recommends curl ca-certificates \
        && mkdir -p /opt/claude \
        && curl -fsSL https://claude.ai/install.sh -o /tmp/claude-install.sh \
        && HOME=/opt/claude bash /tmp/claude-install.sh "$CLAUDE_CLI_VERSION" \
        && rm -f /tmp/claude-install.sh \
        && chmod -R a+rX /opt/claude \
        && ln -s /opt/claude/.local/bin/claude /usr/local/bin/claude \
        && apt-get purge -y curl \
        && apt-get autoremove -y \
        && rm -rf /var/lib/apt/lists/*; \
    fi

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY --chown=app:app wsgi.py pyproject.toml ./
COPY --chown=app:app app ./app
# Veritabanı göçleri: `init` servisi (`flask --app wsgi init-db`) şemayı buradan kurar ve yükseltir.
COPY --chown=app:app migrations ./migrations

RUN mkdir -p /app/data && chown app:app /app/data
USER app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).status == 200 else 1)"]

CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--threads", "4", "--timeout", "60", "wsgi:app"]

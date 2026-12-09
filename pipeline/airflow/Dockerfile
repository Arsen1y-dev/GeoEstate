FROM apache/airflow:2.10.4-python3.11

USER root

# Системные зависимости для Headless Chromium/Selenium (arm64/amd64) и LightGBM/CatBoost (libgomp1)
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium \
    chromium-driver \
    fonts-liberation \
    fonts-dejavu-core \
    libnss3 \
    libgbm1 \
    libasound2 \
    libgomp1 \
    libatk-bridge2.0-0 \
    libgtk-3-0 \
    libxkbcommon0 \
    libxcomposite1 \
    libxdamage1 \
    libxfixes3 \
    libxrandr2 \
    libpango-1.0-0 \
    libcairo2 \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/*

USER airflow

COPY parser/requirements.txt /tmp/parser_requirements.txt
COPY ml_service/requirements.txt /tmp/ml_requirements.txt

RUN pip install --no-cache-dir --default-timeout=20 \
    -r /tmp/parser_requirements.txt \
    -r /tmp/ml_requirements.txt \
    python-dotenv>=1.0.0 \
    || pip install --no-cache-dir \
    -i https://mirrors.aliyun.com/pypi/simple/ \
    --trusted-host mirrors.aliyun.com \
    -r /tmp/parser_requirements.txt \
    -r /tmp/ml_requirements.txt \
    python-dotenv>=1.0.0

ENV CHROME_BIN=/usr/bin/chromium \
    CHROMEDRIVER_PATH=/usr/bin/chromedriver \
    PYTHONPATH=/opt/airflow/project \
    GEOESTATE_PROJECT_ROOT=/opt/airflow/project

WORKDIR /opt/airflow/project

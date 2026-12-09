FROM python:3.11-slim

WORKDIR /app

# Установка системных утилит и OpenMP для LightGBM/CatBoost
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    curl \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Копирование и установка зависимостей
COPY ml_service/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

# Копирование исходного кода и данных всех трех городов (Москва, СПб, Саратов)
COPY ml_service /app/ml_service
COPY pipeline /app/pipeline
COPY parser /app/parser
COPY data/geo_osm /app/data/geo_osm
COPY data/processed /app/data/processed

# Запуск от непривилегированного пользователя (Best Practice безопасности)
RUN useradd -m appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

ENV PYTHONPATH=/app

CMD ["uvicorn", "ml_service.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

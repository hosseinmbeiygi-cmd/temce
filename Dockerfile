FROM python:3.11-slim@sha256:e88e9763f943ec1834f992a4b51e0f24500486803e8bc534e5767af9ea65f6ce

WORKDIR /app

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

COPY requirements.lock ./
RUN for attempt in 1 2 3; do \
      python -m pip install --no-cache-dir --retries 10 --timeout 120 --no-deps -r requirements.lock && exit 0; \
      echo "pip install attempt ${attempt} failed; retrying"; \
      sleep $((attempt * 5)); \
    done; \
    exit 1

RUN addgroup --system app && adduser --system --ingroup app --home /app --disabled-password app

COPY pyproject.toml alembic.ini ./
COPY json/*.json ./json/
COPY apps/ ./apps/
# apps/ and services/ import product_platform at module scope; it was missing from
# this image too.
COPY product_platform/ ./product_platform/
COPY backtesting/ ./backtesting/
COPY brsapi/ ./brsapi/
COPY config/ ./config/
COPY contracts/ ./contracts/
COPY core/ ./core/
COPY domain/ ./domain/
COPY ingestion/ ./ingestion/
COPY integrations/ ./integrations/
COPY jobs/ ./jobs/
COPY migrations/ ./migrations/
COPY ml/ ./ml/
COPY models/ ./models/
COPY monitoring/ ./monitoring/
COPY orchestration/ ./orchestration/
COPY providers/ ./providers/
COPY repositories/ ./repositories/
COPY schemas/ ./schemas/
COPY services/ ./services/
COPY src/ ./src/
COPY *.py ./

RUN chown -R app:app /app
USER app

CMD ["python", "-m", "ingestion.main"]

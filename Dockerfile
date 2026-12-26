FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY pyproject.toml ./
COPY src ./src
COPY data ./data
COPY policies ./policies
RUN python -m pip install --no-cache-dir . \
    && useradd --system --uid 10001 --create-home appuser

USER 10001
EXPOSE 8000
CMD ["uvicorn", "autonomous_ops.asgi:app", "--host", "0.0.0.0", "--port", "8000"]

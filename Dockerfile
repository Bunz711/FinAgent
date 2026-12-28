FROM python:3.12-slim AS dependencies
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN pip install --no-cache-dir uv==0.13.17
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project --link-mode=copy --python /usr/local/bin/python

FROM python:3.12-slim
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN useradd --create-home --uid 10001 finagent && \
    mkdir data analysis_logs && chown finagent:finagent data analysis_logs
COPY --from=dependencies /app/.venv .venv
COPY src src
COPY web web
COPY migrations migrations
COPY alembic.ini .
USER finagent
RUN python -c "import src.graph, web.server, src.worker, akshare; assert callable(akshare.stock_financial_abstract_ths)"
CMD ["python", "-m", "uvicorn", "web.server:app", "--host", "0.0.0.0", "--port", "8899"]

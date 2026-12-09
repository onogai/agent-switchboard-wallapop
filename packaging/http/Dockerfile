FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/tmp \
    WALLAPOP_CONFIG_DIR=/data \
    WALLAPOP_RATE_PACE=2
WORKDIR /app
COPY pyproject.toml README.md LICENSE /src/
COPY wallapop_mcp /src/wallapop_mcp
RUN chmod -R a+rX /src && pip install --no-cache-dir 'mcp==2.3.0' /src
EXPOSE 8768
CMD ["python", "-m", "wallapop_mcp.http_entrypoint"]

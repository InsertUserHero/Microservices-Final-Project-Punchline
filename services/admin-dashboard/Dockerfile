# Build from the repo root:
#   docker build -f services/admin-dashboard/Dockerfile -t punchline/admin-dashboard .
FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY services/admin-dashboard/requirements.txt .
RUN pip install -r requirements.txt
COPY services/admin-dashboard/app.py .
RUN useradd --create-home --uid 10001 appuser
USER appuser
EXPOSE 8050
# One worker keeps one in-memory history for the Pods page; threads serve concurrent callbacks.
CMD ["gunicorn", "app:server", "--workers", "1", "--threads", "4", "--bind", "0.0.0.0:8050", "--access-logfile", "-"]

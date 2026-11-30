FROM python:3.12-slim

# Don't litter the bind-mounted source with .pyc files; flush logs immediately.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Copy requirement files first so the dependency layer is cached across code edits.
COPY requirements.txt requirements-dev.txt ./
# Dev dependencies (pytest, ruff) are included so the same image can run the test
# suite locally and in CI. A production image would set INSTALL_DEV=false.
ARG INSTALL_DEV=true
RUN pip install -r requirements.txt \
    && if [ "$INSTALL_DEV" = "true" ]; then pip install -r requirements-dev.txt; fi

COPY . .

EXPOSE 8000
# Hosting platforms inject PORT; default to 8000 locally.
CMD ["sh", "-c", "alembic upgrade head && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]

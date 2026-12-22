# OpsPilot – Backend API Dockerfile
# ====================================
# Multi-stage build: builder installs dependencies into a virtual environment;
# runtime copies only the venv and application code (no build tools in prod).
#
# Security hardening:
#   - Runs as non-root user 'opspilot' (UID 1001)
#   - Only production runtime libraries in the final image
#   - No secrets baked into the image; all config via environment variables

# ── Stage 1: Dependency Builder ───────────────────────────────────────────────
FROM python:3.11-slim AS builder

WORKDIR /build

# Install OS-level build dependencies (gcc needed for some C extensions)
RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Create and activate a virtual environment
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Install Python dependencies into the venv
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt


# ── Stage 2: Runtime Image ────────────────────────────────────────────────────
FROM python:3.11-slim AS runtime

WORKDIR /app

# Install only runtime system libraries (libpq for asyncpg, curl for healthcheck)
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 curl \
    && rm -rf /var/lib/apt/lists/*

# Copy the virtual environment from the builder stage
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Create a non-root user and group for the application process
RUN groupadd -r -g 1001 opspilot \
    && useradd -r -u 1001 -g opspilot -s /sbin/nologin opspilot

# Copy application source code & Alembic migrations (owned by opspilot)
COPY --chown=opspilot:opspilot app/ ./app/
COPY --chown=opspilot:opspilot alembic/ ./alembic/
COPY --chown=opspilot:opspilot alembic.ini ./alembic.ini

# Switch to non-root user
USER opspilot

# Expose the application port
EXPOSE 8000

# Docker healthcheck – hits the liveness endpoint
HEALTHCHECK \
    --interval=30s \
    --timeout=10s \
    --start-period=15s \
    --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Production entrypoint: uvicorn with 2 workers
# Override CMD or use UVICORN_* env vars for custom tuning.
CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "2", \
     "--log-level", "warning"]

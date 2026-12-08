FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app/src:/app/contracts
WORKDIR /app
COPY ta-admin/requirements.lock /tmp/admin-requirements.lock
RUN python -m pip install --no-cache-dir -r /tmp/admin-requirements.lock
COPY ta-admin/src/ /app/src/
COPY ta-admin/migrations/ /app/migrations/
COPY ta-contracts/src/safarhub_contracts/ /app/contracts/safarhub_contracts/
CMD ["python", "-m", "safarhub_admin"]

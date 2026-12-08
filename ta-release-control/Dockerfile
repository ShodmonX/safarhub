FROM docker:28-cli@sha256:625d9431a9f54c5a2bc90f24f0e1c3d55b1349fd857dd85035f98c2c9acbdd4d AS docker-cli
FROM python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
COPY ta-infrastructure/requirements.lock /tmp/safarhub-requirements.lock
RUN python -m pip install --no-cache-dir -r /tmp/safarhub-requirements.lock
COPY --from=docker-cli /usr/local/bin/docker /usr/local/bin/docker
COPY --from=docker-cli /usr/local/libexec/docker/cli-plugins/docker-compose /usr/local/libexec/docker/cli-plugins/docker-compose
COPY ta-release-control/src /opt/safarhub/src
COPY ta-contracts/src/safarhub_contracts /opt/safarhub/src/safarhub_contracts
COPY ta-infrastructure/observability/safarhub_observability.py /opt/safarhub/src/
COPY ta-infrastructure/scripts/release /opt/safarhub/hooks
RUN for stage in preflight migrate switch readiness smoke stop test-deploy; do ln -s runtime.py "/opt/safarhub/hooks/$stage"; done
ENV PYTHONPATH=/opt/safarhub/src
ENTRYPOINT ["python", "-m", "ta_release_control"]

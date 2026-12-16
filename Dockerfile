ARG AUDIT_NODE_IMAGE=node:26-bookworm-slim
ARG AUDIT_PYTHON_IMAGE=python:3.13-slim-bookworm

FROM ${AUDIT_NODE_IMAGE} AS ocr
WORKDIR /ocr
COPY tools/ocr/package.json tools/ocr/package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund --fetch-retries=1 --fetch-timeout=45000

FROM ${AUDIT_PYTHON_IMAGE} AS base
ARG AUDIT_UID=1000
ARG AUDIT_GID=1000
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1 \
    HOME=/home/auditor
WORKDIR /app
RUN install -d -o "$AUDIT_UID" -g "$AUDIT_GID" \
    /home/auditor /app/models /app/.audit-cache /app/data/uploads /app/reports/runs

FROM base AS model-tools
RUN python -m pip install --no-cache-dir 'huggingface-hub>=1,<3'
COPY auditor/__init__.py auditor/paths.py auditor/prepare_models.py ./auditor/
USER ${AUDIT_UID}:${AUDIT_GID}
ENTRYPOINT ["python", "-m", "auditor.prepare_models"]

FROM base AS runtime
COPY requirements-core.txt ./
RUN python -m pip install --no-cache-dir -r requirements-core.txt
COPY --from=ocr /usr/local/bin/node /usr/local/bin/node
COPY --from=ocr /usr/lib/*-linux-gnu/libatomic.so.1.* /usr/local/lib/
COPY --from=ocr /ocr/node_modules ./tools/ocr/node_modules
RUN ldconfig && node --version
COPY auditor ./auditor
COPY audit.py ./
COPY tools/ocr/ocr.cjs ./tools/ocr/
COPY tests ./tests
COPY data/contracts ./data/contracts
COPY data/annotations/gold.tsv ./data/annotations/
COPY --chown=${AUDIT_UID}:${AUDIT_GID} reports/examples ./reports/examples
COPY --chown=${AUDIT_UID}:${AUDIT_GID} reports/evaluation ./reports/evaluation
EXPOSE 8765
CMD ["python", "-m", "uvicorn", "auditor.web:app", "--host", "0.0.0.0", "--port", "8765", "--workers", "1"]

FROM runtime AS ml
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir --index-url https://download.pytorch.org/whl/cpu 'torch>=2.6,<3' \
    && python -m pip install --no-cache-dir -r requirements.txt
USER ${AUDIT_UID}:${AUDIT_GID}

FROM runtime AS core
ENV AUDIT_ENABLE_ML=0
USER ${AUDIT_UID}:${AUDIT_GID}

# The cage of the Laboratorio: runs strategy code written by the Sperimentatore.
# No network (compose: network_mode none), read-only root, unprivileged user, no secrets.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv
WORKDIR /cage
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
COPY smt_lab ./smt_lab
RUN uv sync --frozen --no-dev \
    && useradd -u 10001 -m smt && mkdir -p /lab_jobs && chown smt /lab_jobs
ENV PATH=/cage/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
USER smt
CMD ["python", "-m", "smt_lab.server"]

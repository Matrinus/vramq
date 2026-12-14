# vramq without GPU access.
#
# The official image has no NVML and no nvidia-smi, so the only provider that
# can answer inside it is `fake` (VRAMQ_FAKE_GPU). It is meant for demos and for
# keeping one state file on a volume; it cannot queue work on a real card.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    VRAMQ_HOME=/state

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN python -m pip install --no-cache-dir .

VOLUME /state
ENTRYPOINT ["vramq"]

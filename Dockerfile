# Reference packaging for the Phase 9 hosting design.
FROM node:22-bookworm-slim AS node
FROM python:3.13-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
WORKDIR /opt/d2dv
COPY README.md pyproject.toml ./
COPY d2dv/ d2dv/
COPY config/ config/
COPY prompts/ prompts/
COPY reference/front/validator_page_v5.html reference/front/validator_page_v5.html
RUN python -m pip install --no-cache-dir . \
    && useradd --create-home validator \
    && mkdir /workspace \
    && chown validator /workspace
USER validator
WORKDIR /workspace
ENTRYPOINT ["d2dv"]
CMD ["--help"]

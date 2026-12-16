FROM node:22-bookworm-slim AS node
FROM python:3.13-slim-bookworm
RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu libreoffice-writer util-linux \
    && rm -rf /var/lib/apt/lists/*
COPY --from=node /usr/local/bin/node /usr/local/bin/node
WORKDIR /opt/d2dv
COPY README.md pyproject.toml ./
COPY d2dv/ d2dv/
COPY config/ config/
COPY prompts/ prompts/
COPY reference/front/validator_page_v5.html reference/front/validator_page_v5.html
RUN python -m pip install --no-cache-dir . \
    && useradd --create-home --user-group validator \
    && mkdir -p /workspace /var/data \
    && chown validator /workspace
COPY docker-entrypoint.sh /usr/local/bin/d2dv-entrypoint
RUN chmod 755 /usr/local/bin/d2dv-entrypoint
ENV HOME=/home/validator
WORKDIR /workspace
ENTRYPOINT ["/usr/local/bin/d2dv-entrypoint"]
CMD ["serve-hosted"]

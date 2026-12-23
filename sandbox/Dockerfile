FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir pytest ruff \
    && useradd -m -s /bin/bash sandbox \
    && mkdir -p /work \
    && chown sandbox:sandbox /work

COPY verify.sh /usr/local/bin/verify.sh
RUN chmod +x /usr/local/bin/verify.sh

WORKDIR /work
USER sandbox

ENTRYPOINT ["/usr/local/bin/verify.sh"]

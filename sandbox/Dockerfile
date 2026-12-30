ARG BASE_IMAGE=deepagent-sandbox:v5
FROM ${BASE_IMAGE}
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/ms-playwright
COPY requirements.txt /tmp/sandbox-requirements.txt
RUN python3 -m pip install --no-cache-dir -r /tmp/sandbox-requirements.txt && \
    python3 -m playwright install --with-deps --only-shell chromium && \
    chmod -R a+rX /opt/ms-playwright && rm -rf /var/lib/apt/lists/*
COPY tv-fonts/ /opt/tv-fonts/
RUN chmod -R a+rX /opt/tv-fonts
LABEL org.opencontainers.image.version="v6"

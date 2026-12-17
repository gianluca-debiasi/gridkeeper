# GridKeeper container image.
#   docker build -t gridkeeper .
#   docker run -d -p 8080:8080 -v gridkeeper-data:/data -e GRIDKEEPER_ADMIN_EMAIL=you@example.org \
#     -e GRIDKEEPER_ADMIN_INITIALS=AB -e GRIDKEEPER_ADMIN_PASSWORD=... --name gridkeeper gridkeeper
# or use docker-compose.yml.
FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    GRIDKEEPER_HOME=/data GRIDKEEPER_HOST=0.0.0.0 GRIDKEEPER_PORT=8080

WORKDIR /src
COPY pyproject.toml requirements.txt README.md LICENSE ./
COPY gridkeeper ./gridkeeper
RUN pip install -c requirements.txt . \
 && useradd --system --uid 10001 --home-dir /data gridkeeper \
 && mkdir -p /data && chown gridkeeper:gridkeeper /data \
 && rm -rf /src

USER gridkeeper
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/login')" || exit 1
CMD ["gridkeeper", "serve"]

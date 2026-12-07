# syntax=docker/dockerfile:1

# ElainaBot v2 - Docker image assembled from a main source checkout.
FROM python:3.11-slim

# 设置工作目录
WORKDIR /app

# GitHub Actions 默认使用官方 PyPI；需要国内镜像时可通过
# --build-arg PIP_INDEX_URL=... 覆盖，避免构建依赖某个镜像站的同步状态。
ARG PIP_INDEX_URL=https://pypi.org/simple

# 先复制依赖文件，利用 Docker 缓存层
COPY requirements.* ./
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && set -- -r requirements.txt \
    && if [ -f requirements.lock ]; then set -- "$@" -c requirements.lock; fi \
    && python -m pip install --no-cache-dir --index-url "$PIP_INDEX_URL" "$@" \
    && apt-get purge -y --auto-remove build-essential \
    && rm -rf /var/lib/apt/lists/*

# 复制源码
COPY . .

# 备份默认配置、插件、模块（用于首次启动时复制到挂载卷）
RUN cp -r /app/config /app/config.defaults && \
    cp -r /app/plugins /app/plugins.defaults && \
    cp -r /app/modules /app/modules.defaults

# The reusable workflow stages this file under .ci before starting the build.
RUN install -m 0755 /app/.ci/entrypoint.sh /usr/local/bin/elainabot-entrypoint \
    && rm -rf /app/.ci

# 暴露 Web 面板端口（与 settings.yaml 中 server.port 一致）
EXPOSE 5200

# 入口脚本：首次启动自动复制默认配置
ENTRYPOINT ["/usr/local/bin/elainabot-entrypoint"]

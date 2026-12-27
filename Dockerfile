# EchoCoach 英语口语教练 · 本地容器化镜像
# 构建：docker build -t echocoach-agent:local .
# 运行：见 docker-compose.yml（推荐）或 README 的 docker run 命令
FROM python:3.12-slim

# 不要在容器里生成 .pyc，日志实时输出
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，利用镜像层缓存：requirements.txt 没变时不会重复下载
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# 只拷运行需要的代码与初始数据；models/、.venv/、data/ 下的运行产物由 .dockerignore 排除
COPY backend ./backend
COPY frontend ./frontend
COPY data/expressions.json data/seed_items.json ./data/

# 容器里的 localhost 是容器自己；Ollama 跑在宿主机上，默认指向 host.docker.internal
# 运行时可用 -e OLLAMA_BASE_URL=... 覆盖
ENV OLLAMA_BASE_URL=http://host.docker.internal:11434/v1 \
    COACH_MODEL=qwen2.5-3b-coach

EXPOSE 8000

# 容器健康检查：/health 200 才算健康
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# 必须 --host 0.0.0.0，否则只监听容器内 127.0.0.1，端口映射进不来
CMD ["uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]
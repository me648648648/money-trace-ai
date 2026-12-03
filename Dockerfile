FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 先装依赖，代码改动时这一层可以复用缓存
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    -i https://pypi.tuna.tsinghua.edu.cn/simple

# 只拷运行需要的东西；contract.py 不放进去也能跑，放进去便于现场核对契约
COPY backend ./backend
COPY frontend ./frontend
COPY contract.py ./

# 示例账单与导入脚本随镜像分发：评审可以直接在容器里灌演示数据
#   docker run --rm -v "$(pwd)/data:/app/data" money-trace-ai python tools/seed_demo.py
# 注意放在 /app/sample 而不是 /app/data/sample：/app/data 会被宿主机卷覆盖，
# 放进卷里的文件在容器启动后是看不见的。
COPY tools ./tools
COPY data/sample ./sample

# SQLite 数据放在挂载卷里，容器删了数据还在
RUN mkdir -p /app/data/backup
VOLUME ["/app/data"]

EXPOSE 8000

# 必须单 worker：AI 模式切换是进程内全局态（B2.7），多 worker 会出现状态不一致
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]

# 不依赖 curl，slim 镜像用 Python 标准库打 /api/health
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD python -c "import sys,urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=3).status == 200 else 1)"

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

# SQLite 数据放在挂载卷里，容器删了数据还在
RUN mkdir -p /app/data/backup
VOLUME ["/app/data"]

EXPOSE 8000

# 监听 0.0.0.0，容器外才能访问；本机跑时 main.py 的静态页面挂载逻辑不变
CMD ["python", "-m", "uvicorn", "backend.main:app", "--host", "0.0.0.0", "--port", "8000"]

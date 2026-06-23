FROM python:3.12-slim

# UTF-8 locale，保证中文目录名（工具/书/剧本/共通线…）正确处理
ENV PYTHONUTF8=1 \
    PYTHONIOENCODING=utf-8 \
    LANG=C.UTF-8 \
    LC_ALL=C.UTF-8 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# NV_PROJECT/VN_HOST 在 server.py 里设默认值；端口由 Railway 注入 $PORT
EXPOSE 8771
CMD ["python", "server.py"]

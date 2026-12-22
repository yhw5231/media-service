# 腾讯视频接口复刻服务（容器镜像）
# 只转发真实腾讯上游（mock provider 与演示数据已移除）
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    TZ=Asia/Shanghai \
    TVK_HOST=0.0.0.0 \
    TVK_PORT=18710 \
    TVK_DB=/data/replica.db \
    TVK_RELAY_RELEASES=/relay-releases \
    TVK_TRUSTED_PROXIES="" \
    TVK_PROXY_HEADER="x-forwarded-for"

WORKDIR /app

# 时区与中文字体（二维码/日志里的中文不需要渲染字体，但时区必须对）
RUN apt-get update \
 && apt-get install -y --no-install-recommends tzdata ca-certificates \
 && ln -snf /usr/share/zoneinfo/$TZ /etc/localtime && echo $TZ > /etc/timezone \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# 数据卷：SQLite 与账号池落在这里，容器重建不丢账号
VOLUME ["/data"]

EXPOSE 18710 18711

# 健康检查跟随 TVK_PORT（端口可被 .env 覆盖，写死会误报 unhealthy）
HEALTHCHECK --interval=20s --timeout=4s --start-period=8s --retries=3 \
  CMD python -c "import os,urllib.request,sys; p=os.getenv('TVK_PORT','18710'); sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:'+p+'/api/health',timeout=3).status==200 else 1)"

# 说明：真实客户端 IP 由 server/clientip.py 处理（run.py 里 uvicorn proxy_headers=False）。
# 容器前挂了反向代理时，务必设置 TVK_TRUSTED_PROXIES 为该代理的网段，
# 否则日志里的 IP 会是代理地址（默认行为 = 不信任任何代理头，防伪造）。
CMD ["python", "run.py", "--no-browser"]

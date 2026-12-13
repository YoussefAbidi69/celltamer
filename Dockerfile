FROM python:3.12-slim

# ping = real ICMP, iproute2 = router (default gateway) detection, tzdata = local times in logs/report
RUN apt-get update \
 && apt-get install -y --no-install-recommends iputils-ping iproute2 tzdata \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .

ENV CELLTAMER_DATA=/data PYTHONUNBUFFERED=1
VOLUME /data
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=6s --start-period=20s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('CELLTAMER_PORT','8765')+'/api/state',timeout=5)" || exit 1

CMD ["python", "app.py"]

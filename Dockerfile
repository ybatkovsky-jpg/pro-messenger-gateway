ARG PYTHON_BASE
FROM ${PYTHON_BASE}
ARG PYTHON_BASE
RUN python -c 'import os,re; assert re.fullmatch(r".+@sha256:[0-9a-f]{64}",os.environ["PYTHON_BASE"]), "digest required"'
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend ./backend
COPY migrations ./migrations
USER 10001:10001
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD ["python","-c","import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=2).close()"]
CMD ["uvicorn","backend.main:app","--host","0.0.0.0","--port","8000","--no-proxy-headers","--no-access-log"]

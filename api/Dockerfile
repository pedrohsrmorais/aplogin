# Receita Sessions API — FastAPI + Playwright (Chromium headless)
# A imagem do Playwright já traz o Chromium e as libs do sistema que ele precisa.
FROM mcr.microsoft.com/playwright/python:v1.48.0-jammy

# Commit/branch que estão rodando (vão no heartbeat da aplogs). O compose passa no build:
#   GIT_COMMIT=$(git rev-parse HEAD) GIT_BRANCH=$(git branch --show-current) docker compose up -d --build
ARG GIT_COMMIT=""
ARG GIT_BRANCH=""
ENV GIT_COMMIT=$GIT_COMMIT GIT_BRANCH=$GIT_BRANCH

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Sao_Paulo \
    DATA_DIR=/data

WORKDIR /app

# RPA Proc: OCR dos PDFs de procurações que vêm como imagem (Tesseract + português)
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-por \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY certificados.json .

# pwuser já existe na imagem do Playwright: não roda como root
RUN mkdir -p /data && chown -R pwuser:pwuser /data /app
USER pwuser

EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

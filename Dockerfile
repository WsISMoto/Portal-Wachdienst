FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 TZ=Europe/Berlin UNTERLAGEN_ORDNER=/srv/unterlagen
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY tests ./tests
COPY werkzeuge/start.sh /start.sh

RUN useradd --system --uid 1000 portal && sed -i 's/\r$//' /start.sh
EXPOSE 8085
HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8085/gesund', timeout=4)"
# start.sh legt /srv/unterlagen an (gehört dann „portal“) und startet uvicorn als „portal“, nicht als root.
# --proxy-headers: Nginx Proxy Manager übernimmt HTTPS. TRUSTED_PROXY (.env) = IP des NPM-Rechners;
# nur dessen X-Forwarded-For wird geglaubt (Besucher-IP in den Anmelde-Protokollen).
CMD ["sh", "/start.sh"]

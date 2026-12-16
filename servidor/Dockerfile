# Servidor do Cael. Python 3.12: o Kitten (voz) ainda não instala no 3.13.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=America/Recife \
    HF_HOME=/app/dados/modelos \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
 && apt-get install -y --no-install-recommends libgomp1 \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
# PyTorch só para processador (o Kitten pede o pacote; a versão com placa de vídeo teria vários GB a mais)
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch torchaudio
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY cael ./cael
COPY config.toml personalidade.md ./

# Não roda como root; os modelos baixados ficam no volume (não baixa de novo a cada atualização)
RUN useradd --system --uid 10001 --create-home cael && mkdir -p /app/dados && chown cael /app/dados
USER cael

EXPOSE 8766
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8766/saude', timeout=4)" || exit 1

CMD ["uvicorn", "cael.app:app", "--host", "0.0.0.0", "--port", "8766", "--no-access-log"]

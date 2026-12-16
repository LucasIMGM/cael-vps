"""Servidor do Cael.

  GET  /saude     sem token; diz se está no ar e o que já carregou
  WS   /ws        o app do PC (cabeçalho Authorization: Bearer TOKEN_APP)

Rodar:  uvicorn cael.app:app --host 0.0.0.0 --port 8766
"""

import hmac
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket

from .cerebro import Cerebro
from .config import carregar_config
from .ferramentas import Ferramentas
from .ouvido import Ouvido
from .sessao import Sessao
from .transcricao import Transcritor
from .voz import Voz


class Nucleo:
    """O que é carregado uma vez só e compartilhado: modelos, cérebro (com a memória) e ferramentas."""

    def __init__(self, cfg: dict, ouvido=None, voz=None, transcritor=None, cliente_openai=None):
        self.cfg = cfg
        self.ouvido = ouvido or Ouvido(cfg)
        self.voz = voz or Voz(cfg)
        self.transcritor = transcritor or Transcritor(cfg, cliente=cliente_openai, ouvido=self.ouvido)
        self.ferramentas = Ferramentas(cfg)
        self.cerebro = Cerebro(cfg, self.ferramentas, cliente=cliente_openai)
        # Cada coisa pesada na sua fila, para uma não travar a outra
        self.exec_whisper = ThreadPoolExecutor(1, thread_name_prefix="whisper")
        self.exec_voz = ThreadPoolExecutor(1, thread_name_prefix="voz")
        self.exec_cerebro = ThreadPoolExecutor(2, thread_name_prefix="cerebro")
        self.exec_geral = ThreadPoolExecutor(2, thread_name_prefix="geral")
        self.sessao: Sessao | None = None
        self.carregado = {"whisper": False, "voz": False}

    def aquecer(self):
        """Carrega os modelos em segundo plano, para a primeira chamada não demorar."""
        def carregar():
            for nome, funcao in (("whisper", self.ouvido.carregar), ("voz", self.voz.carregar)):
                try:
                    funcao()
                    self.carregado[nome] = True
                except Exception as erro:
                    print(f"   (não consegui carregar {nome}: {erro})", flush=True)
        threading.Thread(target=carregar, daemon=True, name="aquecer").start()

    def conectou(self, sessao: Sessao):
        self.sessao = sessao                      # o app mais recente é quem executa as ações no PC
        self.ferramentas.no_pc = sessao.executar_no_pc

    def desconectou(self, sessao: Sessao):
        if self.sessao is sessao:
            self.sessao = None
            self.ferramentas.no_pc = None


class Estado:
    nucleo: Nucleo | None = None


estado = Estado()


def iniciar(cfg: dict | None = None, **kwargs) -> Nucleo:
    cfg = cfg or carregar_config()
    if len(cfg["segredos"]["token_app"]) < 24:
        raise SystemExit("TOKEN_APP vazio ou curto demais (mínimo 24 caracteres): preencha nas variáveis do stack")
    if not cfg["segredos"]["openai"]:
        print("AVISO: OPENAI_API_KEY vazia: o Cael não vai conseguir pensar nem transcrever pela OpenAI", flush=True)
    estado.nucleo = Nucleo(cfg, **kwargs)
    return estado.nucleo


@asynccontextmanager
async def ciclo_de_vida(_app):
    if estado.nucleo is None:
        iniciar().aquecer()
    yield


app = FastAPI(title="Cael", lifespan=ciclo_de_vida, docs_url=None, redoc_url=None, openapi_url=None)


@app.get("/saude")
def saude():
    n = estado.nucleo
    return {"ok": True, "app_conectado": bool(n and n.sessao), "carregado": n.carregado if n else {},
            "openai": bool(n and n.cfg["segredos"]["openai"]), "financas": bool(n and n.ferramentas.financas_ligado)}


@app.websocket("/ws")
async def conexao(ws: WebSocket):
    n = estado.nucleo
    enviado = (ws.headers.get("authorization") or "").removeprefix("Bearer ").strip()
    if not enviado or not hmac.compare_digest(enviado, n.cfg["segredos"]["token_app"]):
        await ws.close(code=4401)
        return
    await ws.accept()
    await Sessao(n, ws).rodar()

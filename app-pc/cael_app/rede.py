"""Conversa com o servidor do Cael (WebSocket, pelo Tailscale). Reconecta sozinha se cair."""

import asyncio
import collections
import json
import socket
import struct
import threading

import numpy as np


class Painel:
    """Estado compartilhado que a janela lê para desenhar a onda e os textos."""

    def __init__(self):
        self.estado = "desconectado"     # ocioso, ouvindo, pensando, falando, conversa, desconectado
        self.conectado = False
        self.nivel_mic = 0.0
        self.aviso = "Conectando ao servidor..."
        self.linhas: collections.deque = collections.deque(maxlen=3)

    def dizer(self, quem: str, texto: str):
        if self.linhas and self.linhas[-1][0] == quem == "Cael":
            self.linhas[-1] = (quem, (self.linhas[-1][1] + " " + texto)[-220:])   # junta as frases dele
        else:
            self.linhas.append((quem, texto[-220:]))


class Conexao:
    def __init__(self, cfg: dict, painel: Painel, tocador, acoes):
        s = cfg["servidor"]
        self.url = s.get("url", "")
        self.token = s.get("token", "")
        self.painel, self.tocador, self.acoes = painel, tocador, acoes
        self.loop: asyncio.AbstractEventLoop | None = None
        self._fila: asyncio.Queue | None = None
        self._esperando_fim = None
        self._parar = False

    # ---------------------------------------------------------------- chamado de outras threads
    def _por(self, item):
        if self.loop is not None and self.painel.conectado:
            self.loop.call_soon_threadsafe(self._colocar, item)

    def _colocar(self, item):
        try:
            self._fila.put_nowait(item)
        except asyncio.QueueFull:
            pass

    def fala_inicio(self):
        self._por(("json", {"tipo": "fala_inicio"}))

    def audio(self, bloco: np.ndarray):
        self._por(("bytes", bloco.astype(np.int16).tobytes()))

    def fala_fim(self):
        self._por(("json", {"tipo": "fala_fim"}))

    def falar(self, texto: str):
        self._por(("json", {"tipo": "falar", "texto": texto}))

    # ---------------------------------------------------------------- laço
    def iniciar(self):
        threading.Thread(target=lambda: asyncio.run(self._principal()), daemon=True, name="rede").start()

    def parar(self):
        self._parar = True

    async def _principal(self):
        from websockets.asyncio.client import connect
        self.loop = asyncio.get_running_loop()
        self._fila = asyncio.Queue(maxsize=4000)
        espera = 1
        while not self._parar:
            try:
                async with connect(self.url, additional_headers={"Authorization": f"Bearer {self.token}"},
                                   open_timeout=10, ping_interval=20, ping_timeout=20, max_size=None) as ws:
                    while not self._fila.empty():           # nada velho de antes da conexão
                        self._fila.get_nowait()
                    await ws.send(json.dumps({"tipo": "ola", "nome_pc": socket.gethostname(),
                                              "programas": list(self.acoes.programas)}))
                    self.painel.conectado = True
                    self.painel.aviso = ""
                    espera = 1
                    print("(conectado ao servidor)", flush=True)
                    tarefas = [asyncio.create_task(c) for c in (self._receber(ws), self._enviar(ws), self._vigiar_fim())]
                    feitas, pendentes = await asyncio.wait(tarefas, return_when=asyncio.FIRST_COMPLETED)
                    for t in pendentes:
                        t.cancel()
                    for t in feitas:
                        if t.exception():
                            raise t.exception()
                    raise ConnectionError("o servidor fechou a conexão")
            except Exception as erro:
                self.painel.conectado = False
                self.painel.estado = "desconectado"
                self.tocador.limpar()
                self._esperando_fim = None
                texto = str(erro)
                if "403" in texto or "4401" in texto:
                    self.painel.aviso = "O servidor recusou o token (veja [servidor] token no config.toml)."
                else:
                    self.painel.aviso = f"Sem conexão com o servidor. Tentando de novo... ({texto[:80]})"
                print(f"(sem conexão: {texto[:200]})", flush=True)
            await asyncio.sleep(espera)
            espera = min(espera * 2, 15)

    async def _enviar(self, ws):
        while True:
            tipo, dado = await self._fila.get()
            await ws.send(json.dumps(dado) if tipo == "json" else dado)

    async def _receber(self, ws):
        async for msg in ws:
            if isinstance(msg, bytes):
                taxa = struct.unpack("<I", msg[:4])[0]
                self.tocador.adicionar(np.frombuffer(msg[4:], dtype=np.int16).copy(), taxa)
                continue
            m = json.loads(msg)
            tipo = m.get("tipo")
            if tipo == "estado":
                self.painel.estado = m.get("valor", "ocioso")
            elif tipo == "texto":
                self.painel.dizer("Você" if m.get("quem") == "voce" else "Cael", m.get("texto", ""))
            elif tipo == "parar":
                self.tocador.limpar()
                self._esperando_fim = None
            elif tipo == "fim_da_fala":
                self._esperando_fim = m.get("resposta")
            elif tipo == "acao":
                asyncio.create_task(self._acao(m))

    async def _acao(self, m: dict):
        print(f"   [ação] {m.get('ferramenta')} {m.get('argumentos')}", flush=True)
        texto = await asyncio.get_running_loop().run_in_executor(
            None, self.acoes.executar, m.get("ferramenta", ""), m.get("argumentos") or {})
        self._colocar(("json", {"tipo": "resultado", "id": m.get("id"), "texto": texto}))

    async def _vigiar_fim(self):
        """Quando acaba de tocar a resposta, avisa o servidor (é aí que abre a janela de conversa)."""
        while True:
            await asyncio.sleep(0.05)
            if self._esperando_fim is not None and self.tocador.vazio:
                n, self._esperando_fim = self._esperando_fim, None
                self._colocar(("json", {"tipo": "terminou_de_falar", "resposta": n}))

"""App do PC + servidor juntos: segmentador -> conexão -> servidor -> voz -> app tocando.
Sem placa de som: o microfone e a caixa de som são simulados."""

import os
import sys
import threading
import time
from pathlib import Path

import numpy as np

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "servidor"))
sys.path.insert(0, str(RAIZ / "app-pc"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402

from falsos import OpenAIFalsa, OuvidoFalso, TranscricaoAoVivoFalsa, VozFalsa  # noqa: E402

falhas = []


def confere(nome, obtido, esperado):
    ok = obtido == esperado
    print(("OK   " if ok else "ERRO ") + nome + ("" if ok else f"\n     obtido:   {obtido!r}\n     esperado: {esperado!r}"))
    if not ok:
        falhas.append(nome)


TOKEN = "app-0123456789abcdefghijklmnop"
ao_vivo = TranscricaoAoVivoFalsa()
os.environ["OPENAI_REALTIME_URL"] = ao_vivo.iniciar()
os.environ.update(OPENAI_API_KEY="sk-teste", TOKEN_APP=TOKEN)
from cael import app as servidor  # noqa: E402
from cael.config import carregar_config  # noqa: E402

cfg_srv = carregar_config(RAIZ / "servidor" / "config.toml")
cfg_srv["escuta"]["janela_conversa"] = 1.0
nucleo = servidor.iniciar(cfg_srv, ouvido=OuvidoFalso(cfg_srv), voz=VozFalsa(), cliente_openai=OpenAIFalsa())
uv = uvicorn.Server(uvicorn.Config(servidor.app, host="127.0.0.1", port=8796, log_level="warning"))
threading.Thread(target=uv.run, daemon=True).start()
while not uv.started:
    time.sleep(0.05)

# ---------------------------------------------------------------- o app
from cael_app.acoes import Acoes  # noqa: E402
from cael_app.audio import BLOCO, Segmentador  # noqa: E402
from cael_app.rede import Conexao, Painel  # noqa: E402


class TocadorFalso:
    """Finge tocar: cada pedaço 'toca' no tempo que dura."""

    def __init__(self):
        self.recebidos, self.limpezas, self.nivel = [], 0, 0.0
        self._fim = 0.0

    def adicionar(self, audio, taxa):
        self.recebidos.append((len(audio), taxa))
        self._fim = max(self._fim, time.monotonic()) + len(audio) / taxa

    def limpar(self):
        self.limpezas += 1
        self._fim = 0.0

    @property
    def vazio(self):
        return time.monotonic() >= self._fim


cfg_app = {"servidor": {"url": "ws://127.0.0.1:8796/ws", "token": TOKEN},
           "programas": {"spotify": "spotify:", "navegador": "chrome"}}
painel, tocador = Painel(), TocadorFalso()
acoes = Acoes(cfg_app)
abertos = []
acoes._abrir_programa = lambda programa: (abertos.append(programa), f"{programa} aberto.")[1]
conexao = Conexao(cfg_app, painel, tocador, acoes)
acoes.ao_lembrete = conexao.falar
eventos = []
seg = Segmentador(lambda: (eventos.append("inicio"), conexao.fala_inicio()),
                  conexao.audio, lambda: (eventos.append("fim"), conexao.fala_fim()), silencio_fim=0.5)
conexao.iniciar()


def esperar(condicao, tempo=6.0):
    fim = time.monotonic() + tempo
    while time.monotonic() < fim:
        if condicao():
            return True
        time.sleep(0.02)
    return False


def falar(valor: int, segundos: float):
    """Microfone simulado: silêncio, fala (valor constante), silêncio. O 'detector' vê voz onde valor != 0."""
    blocos = [np.zeros(BLOCO, np.int16)] * 5 + [np.full(BLOCO, valor, np.int16)] * int(segundos * 16000 / BLOCO) \
        + [np.zeros(BLOCO, np.int16)] * 25
    for b in blocos:
        seg.processar(b, 0.9 if b[0] else 0.02)
        time.sleep(0.002)


confere("conectou", esperar(lambda: painel.conectado and painel.estado == "ocioso"), True)
confere("servidor recebeu os programas do PC", esperar(lambda: nucleo.ferramentas.programas == ["spotify", "navegador"]),
        True)

# 1) frase sem o nome
falar(6000, 1.8)
time.sleep(0.5)
confere("segmentador marcou início e fim", eventos[-2:], ["inicio", "fim"])
confere("sem o nome: continua parado", painel.estado, "ocioso")

# 2) "Cael, que horas são?"
falar(1000, 2.4)
confere("respondeu e abriu a janela de conversa", esperar(lambda: painel.estado == "conversa"), True)
confere("tocou a voz", len(tocador.recebidos) >= 1 and tocador.recebidos[0][1] == 24000, True)
confere("mostrou a conversa na janela", [q for q, _ in painel.linhas][-2:], ["Você", "Cael"])
confere("frases do Cael juntas numa linha", painel.linhas[-1][1],
        "São dez horas da noite, senhor. Algo mais em que eu possa ajudar?")
confere("janela fecha sozinha", esperar(lambda: painel.estado == "ocioso", 3), True)

# 3) ação no PC pelo app
falar(3000, 2.2)
confere("pediu e o app abriu o Spotify", esperar(lambda: abertos == ["spotify"]), True)
confere("resposta depois da ação", esperar(lambda: painel.estado == "conversa"), True)
esperar(lambda: painel.estado == "ocioso", 3)

# 4) lembrete que vence no PC vira fala do Cael
print(acoes.executar("criar_lembrete", {"minutos": 0.01, "mensagem": "Hora de beber água."}))
confere("lembrete falado", esperar(lambda: any("beber água" in t for _, t in painel.linhas), 10), True)

# 5) servidor cai e volta: o app reconecta sozinho
uv.should_exit = True
confere("percebe que caiu", esperar(lambda: not painel.conectado, 5), True)
confere("onda vermelha (desconectado)", painel.estado, "desconectado")
uv2 = uvicorn.Server(uvicorn.Config(servidor.app, host="127.0.0.1", port=8796, log_level="warning"))
threading.Thread(target=uv2.run, daemon=True).start()
confere("reconectou sozinho", esperar(lambda: painel.conectado and painel.estado == "ocioso", 20), True)
conexao.parar()
uv2.should_exit = True

print(f"\n{'TUDO CERTO' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
os._exit(1 if falhas else 0)

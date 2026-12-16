"""Teste do servidor do Cael pela rede (WebSocket de verdade), com OpenAI, Whisper e voz de mentira."""

import asyncio
import json
import os
import struct
import sys
import threading
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "servidor"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import uvicorn  # noqa: E402
from websockets.asyncio.client import connect  # noqa: E402

from falsos import OpenAIFalsa, OuvidoFalso, TranscricaoAoVivoFalsa, VozFalsa, fala  # noqa: E402

falhas = []


def confere(nome, obtido, esperado):
    ok = obtido == esperado
    print(("OK   " if ok else "ERRO ") + nome + ("" if ok else f"\n     obtido:   {obtido!r}\n     esperado: {esperado!r}"))
    if not ok:
        falhas.append(nome)


# ---------------------------------------------------------------- sobe o servidor
TOKEN = "app-0123456789abcdefghijklmnop"
ao_vivo = TranscricaoAoVivoFalsa()
os.environ["OPENAI_REALTIME_URL"] = ao_vivo.iniciar()
os.environ.update(OPENAI_API_KEY="sk-teste", TOKEN_APP=TOKEN)

from cael import app as servidor  # noqa: E402
from cael.config import carregar_config  # noqa: E402

cfg = carregar_config(RAIZ / "servidor" / "config.toml")
cfg["escuta"]["janela_conversa"] = 1.5
cfg["escuta"]["esperar_pedido"] = 1.5
openai_falsa, voz_falsa = OpenAIFalsa(), VozFalsa()
nucleo = servidor.iniciar(cfg, ouvido=OuvidoFalso(cfg), voz=voz_falsa, cliente_openai=openai_falsa)
uv = uvicorn.Server(uvicorn.Config(servidor.app, host="127.0.0.1", port=8797, log_level="warning"))
threading.Thread(target=uv.run, daemon=True).start()
while not uv.started:
    time.sleep(0.05)
URL = "ws://127.0.0.1:8797/ws"


class AppFalso:
    """Imita o app do PC: manda fala, toca (finge) a voz, executa ações."""

    def __init__(self):
        self.log = []
        self.audios = 0
        self.acoes = []
        self.novo = asyncio.Event()

    async def conectar(self, token=TOKEN):
        self.ws = await connect(URL, additional_headers={"Authorization": f"Bearer {token}"})
        await self.ws.send(json.dumps({"tipo": "ola", "nome_pc": "teste", "programas": ["spotify", "navegador"]}))
        self.leitor = asyncio.create_task(self._ler())

    async def _ler(self):
        async for msg in self.ws:
            if isinstance(msg, bytes):
                taxa = struct.unpack("<I", msg[:4])[0]
                self.audios += 1
                self.log.append(("audio", taxa))
            else:
                m = json.loads(msg)
                self.log.append((m["tipo"], m.get("valor") or m.get("texto") or m.get("ferramenta") or m.get("resposta")))
                if m["tipo"] == "acao":
                    self.acoes.append((m["ferramenta"], m["argumentos"]))
                    await self.ws.send(json.dumps({"tipo": "resultado", "id": m["id"], "texto": "Spotify aberto"}))
                elif m["tipo"] == "fim_da_fala":
                    await asyncio.sleep(0.05)       # "terminou de tocar"
                    await self.ws.send(json.dumps({"tipo": "terminou_de_falar", "resposta": m["resposta"]}))
            self.novo.set()

    async def falar(self, valor, segundos):
        await self.ws.send(json.dumps({"tipo": "fala_inicio"}))
        audio = fala(valor, segundos)
        for i in range(0, len(audio), 1280):            # blocos de 80 ms, como o app
            await self.ws.send(audio[i:i + 1280].tobytes())
            await asyncio.sleep(0.004)
        await self.ws.send(json.dumps({"tipo": "fala_fim"}))

    async def esperar(self, condicao, tempo=5.0):
        fim = time.monotonic() + tempo
        while time.monotonic() < fim:
            if condicao(self.log):
                return True
            self.novo.clear()
            try:
                await asyncio.wait_for(self.novo.wait(), timeout=0.2)
            except asyncio.TimeoutError:
                pass
        return False

    def estados(self, desde=0):
        return [v for t, v in self.log[desde:] if t == "estado"]

    def textos(self, quem_prefixo="", desde=0):
        return [v for t, v in self.log[desde:] if t == "texto"]


def tem_estado(valor, desde=0):
    return lambda log: ("estado", valor) in log[desde:]


async def principal():
    # Token errado: conexão recusada
    try:
        ws = await connect(URL, additional_headers={"Authorization": "Bearer errado"})
        await ws.recv()
        confere("token errado é recusado", False, True)
    except Exception as erro:
        confere("token errado é recusado", "403" in str(erro) or "4401" in str(erro), True)

    app = AppFalso()
    await app.conectar()
    await app.esperar(tem_estado("ocioso"))
    for _ in range(50):
        if nucleo.ferramentas.programas:
            break
        await asyncio.sleep(0.02)
    confere("app conectado aparece no /saude", nucleo.sessao is not None, True)
    confere("programas do PC viram opções da IA", nucleo.ferramentas.programas, ["spotify", "navegador"])

    # 1) Conversa sem o nome: nada acontece (e nada vai para a OpenAI)
    n = len(app.log)
    await app.falar(6000, 2.0)
    await asyncio.sleep(0.6)
    confere("frase sem o nome é ignorada", app.estados(n), [])
    confere("nenhuma transcrição ao vivo aberta", len(ao_vivo.sessoes), 0)
    await app.falar(9000, 2.0)                           # "toca ela de novo"
    await asyncio.sleep(0.6)
    confere("'toca ela' não chama", app.estados(n), [])

    # 2) "Cael, que horas são?" de uma vez: verde cedo, transcrição ao vivo, resposta em voz
    n = len(app.log)
    await app.falar(1000, 2.6)
    ok = await app.esperar(tem_estado("conversa", n))
    confere("pergunta com o nome é respondida", ok, True)
    confere("estados da onda", app.estados(n), ["ouvindo", "pensando", "falando", "conversa"])
    confere("transcrição ao vivo foi usada", len(ao_vivo.sessoes), 1)
    autorizacao, sessao = ao_vivo.sessoes[0]
    transc = sessao["session"]["audio"]["input"]["transcription"]
    confere("sessão ao vivo configurada", (autorizacao, sessao["session"]["type"], transc["model"],
                                           transc["languages"], transc["keywords"],
                                           sessao["session"]["audio"]["input"]["format"]["rate"]),
            ("Bearer sk-teste", "transcription", "gpt-live-transcribe", ["pt"], ["Cael"], 24000))
    confere("o que você disse aparece", ("texto", "Cael, que horas são?") in app.log[n:], True)
    confere("voz chegou em 24 kHz", ("audio", 24000) in app.log[n:], True)
    confere("frases faladas", voz_falsa.frases[-2:],
            ["São dez horas da noite, senhor.", "Algo mais em que eu possa ajudar?"])

    # 3) Na janela de conversa, sem dizer o nome
    n = len(app.log)
    await app.falar(2000, 1.5)
    ok = await app.esperar(tem_estado("conversa", n))
    confere("continua sem o nome na janela", ok, True)
    confere("estados na janela", app.estados(n), ["ouvindo", "pensando", "falando", "conversa"])
    confere("pergunta chegou ao cérebro", openai_falsa.pedidos[-1]["input"][-1]["content"], "E amanhã, vai chover?")
    confere("memória da conversa", len(nucleo.cerebro.turnos), 2)

    # 4) A janela fecha sozinha
    n = len(app.log)
    await app.esperar(tem_estado("ocioso", n), tempo=3)
    confere("janela fecha e volta a ficar parado", app.estados(n), ["ocioso"])

    # 5) Ação no PC: abrir o Spotify
    n = len(app.log)
    await app.falar(3000, 2.2)
    ok = await app.esperar(tem_estado("conversa", n))
    confere("pedido de ação respondido", ok, True)
    confere("app recebeu a ação certa", app.acoes, [("abrir_programa", {"programa": "spotify"})])
    confere("resultado da ação voltou para a IA",
            any("Spotify aberto" in t for t in app.textos(desde=n)), True)

    # 6) Só "Cael." -> fica verde esperando; o pedido vem depois, sem o nome
    await app.esperar(tem_estado("ocioso", n), tempo=3)
    n = len(app.log)
    await app.falar(4000, 1.0)
    await app.esperar(tem_estado("ouvindo", n))
    await asyncio.sleep(0.3)
    confere("só o nome: fica ouvindo", app.estados(n), ["pensando", "ouvindo"])
    n2 = len(app.log)
    await app.falar(5000, 1.4)
    ok = await app.esperar(tem_estado("conversa", n2))
    confere("pedido depois do nome é respondido", ok, True)
    confere("pedido certo", openai_falsa.pedidos[-1]["input"][-1]["content"], "abre o navegador")

    # 7) Interromper chamando o nome enquanto ele fala
    await app.esperar(tem_estado("ocioso", n2), tempo=3)
    n = len(app.log)
    resposta_longa = OpenAIFalsa._fluxo
    voz_lenta = voz_falsa.sintetizar

    def sintetizar_devagar(texto):
        time.sleep(0.4)                                 # cada frase demora: dá tempo de interromper
        return voz_lenta(texto)

    voz_falsa.sintetizar = sintetizar_devagar
    await app.falar(1000, 2.0)
    await app.esperar(tem_estado("falando", n))
    await app.falar(7000, 2.2)
    ok = await app.esperar(lambda log: ("parar", None) in log[n:])
    confere("interrompeu: app mandado parar", ok, True)
    ok = await app.esperar(tem_estado("conversa", n), tempo=6)
    voz_falsa.sintetizar = voz_lenta
    confere("depois de interromper, responde o novo pedido", ok, True)
    confere("aviso de interrupção foi para a IA",
            openai_falsa.pedidos[-1]["input"][-1]["content"].startswith("(Interrompi sua resposta"), True)
    del resposta_longa

    # 8) Transcrição ao vivo falha -> usa o arquivo (gpt-transcribe)
    await app.esperar(tem_estado("ocioso", n), tempo=3)
    n = len(app.log)
    antes = openai_falsa.arquivos
    await app.falar(8000, 2.2)
    ok = await app.esperar(tem_estado("conversa", n))
    confere("ao vivo falhou e o arquivo salvou", (ok, openai_falsa.arquivos - antes), (True, 1))
    confere("texto certo pelo arquivo", ("texto", "Cael, que dia é hoje?") in app.log[n:], True)

    # 9) Lembrete que venceu no PC: o app pede e o Cael fala
    await app.esperar(tem_estado("ocioso", n), tempo=3)
    n = len(app.log)
    await app.ws.send(json.dumps({"tipo": "falar", "texto": "Hora de tomar água, senhor."}))
    ok = await app.esperar(tem_estado("conversa", n))
    confere("lembrete falado", (ok, voz_falsa.frases[-1]), (True, "Hora de tomar água, senhor."))

    # 10) Pedido digitado (para testes)
    n = len(app.log)
    await app.ws.send(json.dumps({"tipo": "texto", "texto": "que horas são"}))
    ok = await app.esperar(tem_estado("conversa", n))
    confere("pedido digitado", ok, True)

    await app.ws.close()
    await asyncio.sleep(0.3)
    confere("ao desconectar, ações no PC ficam indisponíveis", nucleo.ferramentas.no_pc, None)


asyncio.run(principal())
uv.should_exit = True
print(f"\n{'TUDO CERTO' if not falhas else f'{len(falhas)} FALHA(S): {falhas}'}")
sys.exit(1 if falhas else 0)

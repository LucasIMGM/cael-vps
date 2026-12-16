"""Peças de mentira para testar o servidor sem OpenAI, sem Whisper e sem Kitten de verdade.

Cada "fala" de teste é um áudio constante com um número (ex.: 1000, 2000...). O Whisper falso
e a OpenAI falsa olham esse número e devolvem o texto combinado na tabela FALAS.
"""

import asyncio
import base64
import json
import threading
from types import SimpleNamespace

import numpy as np

FALAS = {
    1000: "Cael, que horas são?",
    2000: "E amanhã, vai chover?",
    3000: "Cael, abre o Spotify.",
    4000: "Cael.",
    5000: "abre o navegador",
    6000: "a gente vai jogar agora",          # sem o nome
    7000: "Cael, para, quero saber outra coisa",
    8000: "Cael, que dia é hoje?",            # transcrição ao vivo falha -> arquivo
    9000: "toca ela de novo",                 # parecido, mas não é o nome
}


def fala(valor: int, segundos: float) -> np.ndarray:
    return np.full(int(16000 * segundos), valor, dtype=np.int16)


def id_da_fala(audio: np.ndarray) -> int:
    meio = audio[len(audio) // 2] if len(audio) else 0
    return int(round(float(meio) / 1000.0)) * 1000


class OuvidoFalso:
    """Usa a lógica de nome de verdade, só troca o Whisper."""

    def __init__(self, cfg):
        from cael.ouvido import Nome
        self.nome = Nome(cfg["ativacao"]["nomes"])
        self.dica = "O assistente se chama Cael. Conversa em português."
        self.chamadas = 0

    def carregar(self):
        pass

    def transcrever(self, audio):
        self.chamadas += 1
        return FALAS.get(id_da_fala(np.asarray(audio)), "")

    def ouviu_nome(self, audio):
        texto = self.transcrever(audio)
        return self.nome.contem(texto), texto


class VozFalsa:
    def __init__(self):
        self.frases = []

    def carregar(self):
        pass

    def sintetizar(self, texto):
        self.frases.append(texto)
        return np.full(2400, 7, dtype=np.int16), 24000      # 0,1 s


# ---------------------------------------------------------------- cérebro (Responses API) falso
class _Item(SimpleNamespace):
    pass


def _resposta_texto(texto):
    return _Item(output=[_Item(type="message")], output_text=texto)


class OpenAIFalsa:
    """responses.create(stream=True) + audio.transcriptions.create."""

    def __init__(self):
        self.pedidos = []
        self.arquivos = 0
        self.responses = SimpleNamespace(create=self._criar)
        self.audio = SimpleNamespace(transcriptions=SimpleNamespace(create=self._transcrever))

    def _transcrever(self, model, file, language=None, extra_body=None, **kw):
        self.arquivos += 1
        _, wav, _ = file
        audio = np.frombuffer(wav[44:], dtype=np.int16)
        return SimpleNamespace(text=FALAS.get(id_da_fala(audio), ""))

    def _criar(self, stream=False, **pedido):
        self.pedidos.append(pedido)
        entrada = pedido["input"]
        ultimo = entrada[-1]
        texto_usuario = next((m["content"] for m in reversed(entrada)
                              if isinstance(m, dict) and m.get("role") == "user"), "")
        if isinstance(ultimo, dict) and ultimo.get("type") == "function_call_output":
            return self._fluxo(f"Pronto, {ultimo['output']}. Mais alguma coisa?")
        if "spotify" in texto_usuario.lower():
            chamada = _Item(type="function_call", name="abrir_programa", arguments='{"programa": "spotify"}',
                            call_id="c1")
            return iter([_Item(type="response.completed", response=_Item(output=[chamada], output_text=""))])
        if "outra coisa" in texto_usuario:
            return self._fluxo("Claro, pode perguntar o que quiser agora.")
        if "amanhã" in texto_usuario:
            return self._fluxo("Amanhã deve fazer sol em Recife, senhor. Sem chuva prevista.")
        if "dia é hoje" in texto_usuario:
            return self._fluxo("Hoje é quarta-feira, dezesseis de dezembro.")
        if "navegador" in texto_usuario:
            return self._fluxo("Abrindo o navegador agora mesmo, senhor.")
        return self._fluxo("São dez horas da noite, senhor. Algo mais em que eu possa ajudar?")

    @staticmethod
    def _fluxo(texto):
        eventos = [_Item(type="response.output_text.delta", delta=p) for p in texto.split(" ")]
        for e in eventos[:-1]:
            e.delta += " "
        eventos.append(_Item(type="response.completed", response=_resposta_texto(texto)))
        return iter(eventos)


# ---------------------------------------------------------------- transcrição ao vivo falsa
class TranscricaoAoVivoFalsa:
    """Servidor WebSocket que imita wss://api.openai.com/v1/realtime?intent=transcription."""

    def __init__(self):
        self.sessoes = []        # session.update recebidos
        self.porta = None
        self._pronto = threading.Event()

    def iniciar(self):
        threading.Thread(target=lambda: asyncio.run(self._rodar()), daemon=True).start()
        self._pronto.wait(5)
        return f"ws://127.0.0.1:{self.porta}"

    async def _rodar(self):
        from websockets.asyncio.server import serve

        async def atender(ws):
            autorizacao = ws.request.headers.get("Authorization", "")
            audio, item = [], 0
            async for msg in ws:
                e = json.loads(msg)
                if e["type"] == "session.update":
                    self.sessoes.append((autorizacao, e))
                elif e["type"] == "input_audio_buffer.append":
                    audio.append(np.frombuffer(base64.b64decode(e["audio"]), dtype=np.int16))
                elif e["type"] == "input_audio_buffer.commit":
                    item += 1
                    tudo = np.concatenate(audio) if audio else np.zeros(0, np.int16)
                    texto = FALAS.get(id_da_fala(tudo), "")
                    item_id = f"item_{item}"
                    await ws.send(json.dumps({"type": "input_audio_buffer.committed", "item_id": item_id}))
                    if id_da_fala(tudo) == 8000:
                        await ws.send(json.dumps({"type": "error", "error": {"message": "falha de teste"}}))
                        continue
                    for palavra in texto.split(" "):
                        await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.delta",
                                                  "item_id": item_id, "delta": palavra + " "}))
                    await ws.send(json.dumps({"type": "conversation.item.input_audio_transcription.completed",
                                              "item_id": item_id, "transcript": texto}))

        async with serve(atender, "127.0.0.1", 0) as servidor:
            self.porta = servidor.sockets[0].getsockname()[1]
            self._pronto.set()
            await asyncio.Future()

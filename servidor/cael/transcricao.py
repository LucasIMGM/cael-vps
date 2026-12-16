"""Transcrição do comando (depois que o nome foi reconhecido).

1. Ao vivo (gpt-live-transcribe): o áudio vai para a OpenAI ENQUANTO você fala; quando você
   para, o texto já está quase pronto. É o que deixa a resposta rápida.
2. Arquivo (gpt-transcribe): para áudio já completo, ou se o ao vivo falhar.
3. Local (Whisper na VPS): última reserva, se a OpenAI estiver fora.

Só o que vem DEPOIS de você chamar o nome vai para a OpenAI; o resto não sai da VPS.
"""

import asyncio
import base64
import io
import json
import os
import threading
import wave

import numpy as np

URL_AO_VIVO = "wss://api.openai.com/v1/realtime?intent=transcription"
TAXA_APP = 16000       # o app manda 16 kHz
TAXA_OPENAI = 24000    # a transcrição ao vivo da OpenAI quer 24 kHz


def para_24k(pcm16_16k: bytes) -> bytes:
    """16 kHz -> 24 kHz (interpolação linear; para voz é mais que suficiente)."""
    x = np.frombuffer(pcm16_16k, dtype=np.int16).astype(np.float32)
    if x.size == 0:
        return b""
    n = int(round(x.size * TAXA_OPENAI / TAXA_APP))
    y = np.interp(np.linspace(0, x.size - 1, n), np.arange(x.size), x)
    return np.clip(y, -32768, 32767).astype(np.int16).tobytes()


def para_wav(pcm16: bytes, taxa: int = TAXA_APP) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(taxa)
        w.writeframes(pcm16)
    return buf.getvalue()


class TranscricaoAoVivo:
    """Uma sessão de transcrição ao vivo (um comando)."""

    def __init__(self, chave: str, modelo: str, palavras_chave: list[str], url: str | None = None):
        self.chave, self.modelo, self.palavras_chave = chave, modelo, palavras_chave
        self.url = url or os.environ.get("OPENAI_REALTIME_URL", URL_AO_VIVO)
        self.ws = None
        self._pendente: list[bytes] = []          # áudio que chegou antes de a conexão abrir
        self._conectando: asyncio.Task | None = None
        self._leitor: asyncio.Task | None = None
        self._item = None
        self._textos: dict[str, str] = {}
        self._parcial = ""
        self._pronto = asyncio.Event()
        self.erro: str | None = None

    def comecar(self):
        """Abre a conexão em segundo plano (o áudio que chegar enquanto isso fica guardado)."""
        self._conectando = asyncio.create_task(self._abrir())

    async def _abrir(self):
        from websockets.asyncio.client import connect
        ws = await connect(self.url, additional_headers={"Authorization": f"Bearer {self.chave}"},
                           open_timeout=5, max_size=None)
        transcricao = {"model": self.modelo, "languages": ["pt"]}
        if self.palavras_chave:
            transcricao["keywords"] = list(self.palavras_chave)
        await ws.send(json.dumps({"type": "session.update", "session": {
            "type": "transcription",
            "audio": {"input": {"format": {"type": "audio/pcm", "rate": TAXA_OPENAI},
                                "transcription": transcricao, "turn_detection": None}}}}))
        self._leitor = asyncio.create_task(self._ler(ws))
        # Manda o que chegou enquanto conectava, na ordem; só depois libera o envio direto.
        while self._pendente:
            await self._mandar(ws, self._pendente.pop(0))
        self.ws = ws

    async def _ler(self, ws):
        try:
            async for msg in ws:
                e = json.loads(msg)
                tipo = e.get("type", "")
                if tipo == "input_audio_buffer.committed":
                    self._item = e.get("item_id")
                elif tipo == "conversation.item.input_audio_transcription.delta":
                    self._parcial += e.get("delta", "")
                elif tipo == "conversation.item.input_audio_transcription.completed":
                    self._textos[e.get("item_id")] = e.get("transcript", "")
                    self._pronto.set()
                elif tipo in ("conversation.item.input_audio_transcription.failed", "error"):
                    self.erro = json.dumps(e.get("error", e), ensure_ascii=False)[:300]
                    self._pronto.set()
        except Exception as erro:
            self.erro = self.erro or f"conexão caiu: {erro}"
            self._pronto.set()

    @staticmethod
    async def _mandar(ws, pcm16_16k: bytes):
        if pcm16_16k:
            audio = base64.b64encode(para_24k(pcm16_16k)).decode()
            await ws.send(json.dumps({"type": "input_audio_buffer.append", "audio": audio}))

    async def enviar(self, pcm16_16k: bytes):
        if self.ws is None:            # ainda conectando: guarda (o _abrir manda na ordem)
            self._pendente.append(pcm16_16k)
            return
        await self._mandar(self.ws, pcm16_16k)

    async def concluir(self, tempo: float = 8.0) -> str:
        """Você parou de falar: pede o texto final."""
        await asyncio.wait_for(asyncio.shield(self._conectando), timeout=tempo)
        await self.ws.send(json.dumps({"type": "input_audio_buffer.commit"}))
        prazo = asyncio.get_running_loop().time() + tempo
        while True:
            restante = prazo - asyncio.get_running_loop().time()
            if restante <= 0:
                raise TimeoutError("a transcrição ao vivo demorou demais")
            self._pronto.clear()
            if self.erro:
                raise RuntimeError(self.erro)
            if self._item is not None and self._item in self._textos:
                return self._textos[self._item].strip()
            if self._item is None and len(self._textos) == 1:
                return next(iter(self._textos.values())).strip()
            try:
                await asyncio.wait_for(self._pronto.wait(), timeout=restante)
            except asyncio.TimeoutError:
                pass

    async def fechar(self):
        for tarefa in (self._leitor, self._conectando):
            if tarefa and not tarefa.done():
                tarefa.cancel()
        if self.ws is not None:
            try:
                await self.ws.close()
            except Exception:
                pass


class Transcritor:
    def __init__(self, cfg: dict, cliente=None, ouvido=None):
        t = cfg.get("transcricao", {})
        self.chave = cfg["segredos"]["openai"]
        self.modelo_ao_vivo = t.get("modelo_ao_vivo", "gpt-live-transcribe")
        self.modelo_arquivo = t.get("modelo_arquivo", "gpt-transcribe")
        self.palavras_chave = list(t.get("palavras_chave", []))
        self.modelo_local = t.get("modelo_local", "small")
        self._cliente = cliente
        self._local = None
        self._trava_local = threading.Lock()
        self.ouvido = ouvido

    @property
    def cliente(self):
        if self._cliente is None:
            import openai
            self._cliente = openai.OpenAI(api_key=self.chave or None)
        return self._cliente

    def ao_vivo(self) -> TranscricaoAoVivo | None:
        if not self.chave:
            return None
        return TranscricaoAoVivo(self.chave, self.modelo_ao_vivo, self.palavras_chave)

    def arquivo(self, pcm16: bytes) -> str:
        """Áudio completo -> texto. Tenta a OpenAI (gpt-transcribe) e, se falhar, o Whisper local."""
        if self.chave:
            try:
                return self._openai_arquivo(pcm16)
            except Exception as erro:
                print(f"   (transcrição na OpenAI falhou: {str(erro)[:150]}; usando o Whisper local)", flush=True)
        return self.local(pcm16)

    def _openai_arquivo(self, pcm16: bytes) -> str:
        wav = ("fala.wav", para_wav(pcm16), "audio/wav")
        try:
            r = self.cliente.audio.transcriptions.create(
                model=self.modelo_arquivo, file=wav, language="pt",
                extra_body={"keywords": self.palavras_chave} if self.palavras_chave else None)
        except Exception as erro:
            if "keyword" not in str(erro).lower():
                raise
            r = self.cliente.audio.transcriptions.create(model=self.modelo_arquivo, file=wav, language="pt")
        return (getattr(r, "text", None) or str(r)).strip()

    def local(self, pcm16: bytes) -> str:
        with self._trava_local:
            if self._local is None:
                from faster_whisper import WhisperModel
                print(f"   (carregando o Whisper '{self.modelo_local}' da VPS como reserva...)", flush=True)
                self._local = WhisperModel(self.modelo_local, device="cpu", compute_type="int8", cpu_threads=2)
            audio = np.frombuffer(pcm16, dtype=np.int16).astype(np.float32) / 32768.0
            dica = self.ouvido.dica if self.ouvido else None
            segmentos, _ = self._local.transcribe(audio, language="pt", beam_size=5, vad_filter=True,
                                                  condition_on_previous_text=False, initial_prompt=dica)
            return " ".join(s.text.strip() for s in segmentos if s.no_speech_prob < 0.6).strip()

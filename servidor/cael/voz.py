"""Texto → fala, no servidor.

- "kitten": Kitten TTS 2 Mini (código aberto, Apache 2.0), roda no processador da VPS.
  Vozes em português do Brasil: Rafael, Thiago (masculinas), Beatriz, Camila (femininas).
- "edge": vozes da Microsoft pela internet (reserva, se o Kitten falhar).

Sai sempre áudio int16 mono (o formato que o app toca direto).
"""

import asyncio
import threading

import numpy as np


class Voz:
    def __init__(self, cfg: dict):
        v = cfg.get("voz", {})
        self.motor = v.get("motor", "kitten")
        self.motor_reserva = v.get("motor_reserva", "edge")
        self.voz_kitten = v.get("voz_kitten", "Rafael")
        self.velocidade_kitten = float(v.get("velocidade_kitten", 1.0))
        self.nucleos = int(v.get("nucleos", 2))
        self.voz_edge = v.get("voz_edge", "pt-BR-AntonioNeural")
        self._kitten = None
        self._trava = threading.Lock()

    def carregar(self):
        """Carrega o modelo antes da primeira fala (na 1ª vez baixa uns 100 MB)."""
        if self.motor == "kitten":
            self._carregar_kitten()

    def sintetizar(self, texto: str) -> tuple[np.ndarray, int]:
        tentativas = [self.motor] + ([self.motor_reserva] if self.motor_reserva not in ("", self.motor) else [])
        erro = None
        for motor in tentativas:
            try:
                audio, taxa = self._kitten_falar(texto) if motor == "kitten" else self._edge(texto)
                return _para_int16(audio), taxa
            except Exception as e:
                erro = e
                print(f"   (voz \"{motor}\" falhou: {str(e)[:150]})", flush=True)
        raise RuntimeError(f"nenhuma voz funcionou: {erro}")

    # ------------------------------------------------------------------ Kitten (local)
    def _carregar_kitten(self):
        with self._trava:
            if self._kitten is None:
                from kittenml import KittenTTS2Tiny
                print("   (carregando a voz Kitten; na 1ª vez baixa uns 100 MB...)", flush=True)
                self._kitten = KittenTTS2Tiny("KittenML/kitten-tts-2-mini", threads=self.nucleos)
        return self._kitten

    def _kitten_falar(self, texto: str):
        modelo = self._carregar_kitten()
        audio = modelo.generate(texto, voice=self.voz_kitten, language="pt", speed=self.velocidade_kitten)
        return np.asarray(audio, dtype=np.float32).reshape(-1), int(modelo.sample_rate)

    # ------------------------------------------------------------------ Edge (online)
    def _edge(self, texto: str):
        import edge_tts
        import miniaudio

        async def baixar() -> bytes:
            comunicacao = edge_tts.Communicate(texto, self.voz_edge, connect_timeout=5, receive_timeout=8)
            partes = []
            async for pedaco in comunicacao.stream():
                if pedaco["type"] == "audio":
                    partes.append(pedaco["data"])
            return b"".join(partes)

        mp3 = asyncio.run(baixar())     # roda numa thread própria, então pode ter o seu loop
        if not mp3:
            raise RuntimeError("o Edge não devolveu áudio")
        som = miniaudio.decode(mp3, output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1, sample_rate=24000)
        return np.frombuffer(som.samples, dtype=np.int16), 24000


def _para_int16(audio: np.ndarray) -> np.ndarray:
    if audio.dtype == np.int16:
        return audio
    return (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)

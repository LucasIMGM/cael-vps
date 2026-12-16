"""Microfone, detector de fala e caixa de som.

O app NÃO transcreve nada: ele só percebe quando tem alguém falando (detector Silero, bem leve)
e manda esse trecho para o servidor. Silêncio e barulho sem voz não saem do PC.
"""

import collections
import queue
import threading

import numpy as np

TAXA_MIC = 16000
BLOCO = 512                      # 32 ms (tamanho que o detector Silero exige)
SEG_BLOCO = BLOCO / TAXA_MIC


def nivel(audio: np.ndarray) -> float:
    """Volume de 0 a 1 (para a onda)."""
    if audio.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(audio.astype(np.float32) ** 2))) / 32768.0
    return min(1.0, rms * 8)


class Detector:
    """Probabilidade de ter voz num bloco de 32 ms."""

    def __init__(self):
        from pysilero_vad import SileroVoiceActivityDetector
        self._vad = SileroVoiceActivityDetector()

    def __call__(self, bloco: np.ndarray) -> float:
        return float(self._vad.process_chunk(bloco.astype(np.int16).tobytes()))

    def reiniciar(self):
        self._vad.reset()


class Segmentador:
    """Decide onde começa e termina cada fala.

    Começa: 3 blocos seguidos com voz (~0,1 s). Leva junto ~0,5 s de antes, para não cortar a
    primeira sílaba ("Cael"). Termina: `silencio_fim` segundos sem voz, ou `maximo` segundos.
    """

    def __init__(self, ao_comecar, ao_audio, ao_terminar, sensibilidade: float = 0.5,
                 silencio_fim: float = 1.2, maximo: float = 60.0):
        self.ao_comecar, self.ao_audio, self.ao_terminar = ao_comecar, ao_audio, ao_terminar
        self.limiar = sensibilidade
        self.limiar_fim = max(0.15, sensibilidade - 0.15)
        self.blocos_silencio_fim = max(1, int(round(silencio_fim / SEG_BLOCO)))
        self.blocos_maximos = int(maximo / SEG_BLOCO)
        self.antes = collections.deque(maxlen=int(0.5 / SEG_BLOCO))
        self.falando = False
        self._seguidos = 0
        self._silencio = 0
        self._total = 0

    def processar(self, bloco: np.ndarray, prob: float):
        if not self.falando:
            self.antes.append(bloco)
            self._seguidos = self._seguidos + 1 if prob >= self.limiar else 0
            if self._seguidos >= 3:
                self.falando = True
                self._silencio, self._total = 0, len(self.antes)
                self.ao_comecar()
                for b in self.antes:
                    self.ao_audio(b)
                self.antes.clear()
            return
        self.ao_audio(bloco)
        self._total += 1
        self._silencio = self._silencio + 1 if prob < self.limiar_fim else 0
        if self._silencio >= self.blocos_silencio_fim or self._total >= self.blocos_maximos:
            self.falando = False
            self._seguidos = 0
            self.ao_terminar()


class Microfone:
    """Lê o microfone em blocos de 32 ms numa thread própria e passa para o segmentador."""

    def __init__(self, segmentador: Segmentador, detector, dispositivo=None, ao_nivel=None):
        self.segmentador, self.detector = segmentador, detector
        self.dispositivo, self.ao_nivel = dispositivo, ao_nivel
        self._fila: queue.Queue = queue.Queue(maxsize=200)
        self._parar = threading.Event()

    def iniciar(self):
        import sounddevice as sd

        def callback(indata, frames, tempo, status):
            try:
                self._fila.put_nowait(indata[:, 0].copy())
            except queue.Full:
                pass                                  # PC muito ocupado: descarta um bloco

        self._stream = sd.InputStream(samplerate=TAXA_MIC, channels=1, dtype="int16", blocksize=BLOCO,
                                      device=self.dispositivo, callback=callback)
        self._stream.start()
        threading.Thread(target=self._trabalhar, daemon=True, name="microfone").start()

    def _trabalhar(self):
        while not self._parar.is_set():
            try:
                bloco = self._fila.get(timeout=0.5)
            except queue.Empty:
                continue
            if self.ao_nivel:
                self.ao_nivel(nivel(bloco))
            self.segmentador.processar(bloco, self.detector(bloco))

    def parar(self):
        self._parar.set()
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass


class Tocador:
    """Toca a voz do Cael. Os pedaços chegam frase por frase e entram numa fila."""

    def __init__(self, dispositivo=None, taxa: int = 24000):
        self.taxa = taxa
        self.dispositivo = dispositivo
        self._fila: collections.deque = collections.deque()
        self._atual: np.ndarray | None = None
        self._pos = 0
        self._trava = threading.Lock()
        self.nivel = 0.0

    def iniciar(self):
        import sounddevice as sd
        self._stream = sd.OutputStream(samplerate=self.taxa, channels=1, dtype="int16", blocksize=480,
                                       device=self.dispositivo, callback=self._preencher)
        self._stream.start()

    def _preencher(self, outdata, frames, tempo, status):
        saida = np.zeros(frames, dtype=np.int16)
        feito = 0
        with self._trava:
            while feito < frames:
                if self._atual is None or self._pos >= len(self._atual):
                    if not self._fila:
                        self._atual = None
                        break
                    self._atual, self._pos = self._fila.popleft(), 0
                n = min(frames - feito, len(self._atual) - self._pos)
                saida[feito:feito + n] = self._atual[self._pos:self._pos + n]
                self._pos += n
                feito += n
        outdata[:, 0] = saida
        self.nivel = nivel(saida[:feito]) if feito else 0.0

    def adicionar(self, audio: np.ndarray, taxa: int):
        if taxa != self.taxa and audio.size:
            n = int(round(audio.size * self.taxa / taxa))
            audio = np.interp(np.linspace(0, audio.size - 1, n), np.arange(audio.size), audio).astype(np.int16)
        with self._trava:
            self._fila.append(audio)

    def limpar(self):
        with self._trava:
            self._fila.clear()
            self._atual, self._pos = None, 0
        self.nivel = 0.0

    @property
    def vazio(self) -> bool:
        with self._trava:
            return not self._fila and (self._atual is None or self._pos >= len(self._atual))

    def parar(self):
        try:
            self._stream.stop()
            self._stream.close()
        except Exception:
            pass

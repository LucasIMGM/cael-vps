"""Ouve se você chamou o nome. Roda na VPS, com o Whisper "base" (rápido e de graça):
nenhum áudio vai para fora só para checar o nome."""

import difflib
import re
import threading
import unicodedata

import numpy as np

TAXA = 16000

# O Whisper foi treinado com muito vídeo legendado e às vezes "inventa" essas frases com ruído.
ALUCINACOES = ("amara.org", "legendas pela comunidade", "legenda adriana zanotto",
               "inscreva-se no canal", "obrigado por assistir", "♪")


def compactar(texto: str) -> str:
    """Só letras minúsculas, sem acento e sem espaço: "Agá Menon" -> "agamenon"."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", sem_acento.lower())


def repete_a_dica(texto: str, dica: str) -> bool:
    """Com áudio curto, o Whisper às vezes "devolve" a própria dica que recebeu. Isso não é você."""
    def palavras(t: str) -> set[str]:
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode().lower()
        return set(re.findall(r"[a-z]{4,}", t))

    chave = {"conversa", "portugues", "assistente"} & palavras(dica)
    return len(palavras(texto) & chave) >= 2


class Nome:
    """Decide se um texto contém o nome. Nome curto (até 7 letras) só vale como palavra inteira:
    juntando palavras, "toca ela" vira "tocaela", que contém "cael", e chamaria sem querer."""

    def __init__(self, nomes: list[str], semelhanca: float = 0.85):
        self.nomes = sorted({c for c in (compactar(n) for n in nomes) if len(c) >= 4}, key=len, reverse=True)
        if not self.nomes:
            raise ValueError("Coloque pelo menos um nome com 4 letras ou mais em [ativacao] nomes.")
        self.semelhanca = semelhanca

    def contem(self, texto: str) -> bool:
        compacto = compactar(texto)
        lista = [compactar(p) for p in re.split(r"[\s,.;:!?]+", texto) if compactar(p)]
        palavras = set(lista) | {a + b for a, b in zip(lista, lista[1:])}   # "Ca el" também vale
        for nome in self.nomes:
            if len(nome) < 8:
                if nome in palavras:
                    return True
                continue
            if nome in compacto:
                return True
            for tamanho in (len(nome) - 1, len(nome), len(nome) + 1):    # nome longo: aceita parecido
                for i in range(0, len(compacto) - tamanho + 1):
                    if difflib.SequenceMatcher(None, nome, compacto[i:i + tamanho]).ratio() >= self.semelhanca:
                        return True
        return False

    def tem_pedido(self, texto: str) -> bool:
        """"Cael." (só chamou) x "Cael, abre o Spotify" (já pediu algo)."""
        return len(compactar(texto)) > len(self.nomes[0]) + 3


def parece_eco(texto: str, palavras_da_fala: set[str], nome: Nome) -> bool:
    """Durante a fala dele, a caixa de som pode "vazar" para o seu microfone. Se o que foi ouvido
    é quase só palavras que ele mesmo está falando, é eco, não você."""
    ouvidas = {compactar(p) for p in texto.split() if len(compactar(p)) >= 3}
    ouvidas = {p for p in ouvidas if not nome.contem(p)}
    if len(ouvidas) < 3:
        return False
    return len(ouvidas & palavras_da_fala) / len(ouvidas) >= 0.6


def palavras_de(frase: str) -> set[str]:
    return {compactar(p) for p in frase.split() if len(compactar(p)) >= 3}


class Ouvido:
    """Whisper local, usado para checar o nome (e como última reserva para transcrever)."""

    def __init__(self, cfg: dict, modelo=None):
        a = cfg["ativacao"]
        self.nome = Nome(a.get("nomes", ["Cael"]))
        nome_assistente = cfg["geral"].get("nome_assistente", "Cael")
        # A dica NÃO termina com o nome: se terminasse, quando a fala começa com o nome o
        # Whisper acha que a palavra já foi dita e pula ("Cael, abre..." vira "Abre...").
        self.dica = f"O assistente se chama {nome_assistente}. Conversa em português."
        self._modelo = modelo
        self._nome_modelo = a.get("modelo", "base")
        self._nucleos = int(a.get("nucleos", 2))
        self._trava = threading.Lock()

    def carregar(self):
        with self._trava:
            if self._modelo is None:
                from faster_whisper import WhisperModel
                print(f"   (carregando o Whisper '{self._nome_modelo}' para ouvir o nome...)", flush=True)
                self._modelo = WhisperModel(self._nome_modelo, device="cpu", compute_type="int8",
                                            cpu_threads=self._nucleos)
        return self._modelo

    def transcrever(self, audio_int16: np.ndarray) -> str:
        """Trecho já recortado pelo detector de fala do app: sem o 2º filtro de silêncio do Whisper
        (ele às vezes come o começo da 1ª palavra) e com 0,2 s de folga na frente."""
        modelo = self.carregar()
        folga = np.zeros(int(0.2 * TAXA), dtype=np.int16)
        audio = np.concatenate([folga, audio_int16]).astype(np.float32) / 32768.0
        with self._trava:   # um Whisper por vez, para não disputar o processador
            segmentos, _ = modelo.transcribe(audio, language="pt", beam_size=1, vad_filter=False,
                                             condition_on_previous_text=False, initial_prompt=self.dica)
            texto = " ".join(s.text.strip() for s in segmentos if s.no_speech_prob < 0.6).strip()
        if any(a in texto.lower() for a in ALUCINACOES) or repete_a_dica(texto, self.dica):
            return ""
        return texto

    def ouviu_nome(self, audio_int16: np.ndarray) -> tuple[bool, str]:
        texto = self.transcrever(audio_int16)
        return self.nome.contem(texto), texto

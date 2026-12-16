"""A janelinha do Cael: uma onda que mostra o que ele está fazendo.

  parado (linha reta, cinza)        esperando você dizer "Cael"
  verde, mexendo com a sua voz      ele reconheceu que é com ele e está gravando
  roxo, pulsando devagar            pensando
  azul, mexendo com a voz dele      falando
  verde clarinho, quase parado      pode continuar sem dizer o nome
  vermelho                          sem conexão com o servidor
"""

import math
import time
import tkinter as tk

CORES = {
    "ocioso": "#475569",
    "ouvindo": "#22c55e",
    "pensando": "#a78bfa",
    "falando": "#38bdf8",
    "conversa": "#4ade80",
    "desconectado": "#ef4444",
}
TEXTOS = {
    "ocioso": 'Diga "Cael" para chamar',
    "ouvindo": "Ouvindo...",
    "pensando": "Pensando...",
    "falando": "Falando...",
    "conversa": "Pode continuar sem dizer o nome",
    "desconectado": "Sem conexão com o servidor",
}
FUNDO = "#0b1017"


class Janela:
    def __init__(self, painel, tocador, cfg: dict, ao_fechar=None):
        self.painel, self.tocador, self.ao_fechar = painel, tocador, ao_fechar
        j = cfg.get("janela", {})
        self.largura = int(j.get("largura", 460))
        self.altura_onda = 120
        self.root = tk.Tk()
        self.root.title("Cael")
        self.root.configure(bg=FUNDO)
        self.root.geometry(f"{self.largura}x220")
        self.root.minsize(320, 200)
        if j.get("sempre_por_cima", True):
            self.root.attributes("-topmost", True)
        self.root.protocol("WM_DELETE_WINDOW", self._fechar)

        self.canvas = tk.Canvas(self.root, height=self.altura_onda, bg=FUNDO, highlightthickness=0)
        self.canvas.pack(fill="x", padx=10, pady=(10, 0))
        self.status = tk.Label(self.root, text="", fg="#e2e8f0", bg=FUNDO, font=("Segoe UI", 11, "bold"))
        self.status.pack(pady=(2, 0))
        self.conversa = tk.Label(self.root, text="", fg="#94a3b8", bg=FUNDO, font=("Segoe UI", 9),
                                 justify="left", anchor="w", wraplength=self.largura - 30)
        self.conversa.pack(fill="x", padx=14, pady=(4, 8))

        self.linhas = [self.canvas.create_line(0, 0, 0, 0, width=w, smooth=True, capstyle="round")
                       for w in (4, 2, 1)]
        self.amplitude = 0.0
        self.fase = 0.0
        self.inicio = time.monotonic()

    # ---------------------------------------------------------------- desenho
    def _alvo(self, estado: str, t: float) -> float:
        if estado == "ouvindo":
            return 8 + 90 * self.painel.nivel_mic
        if estado == "falando":
            return 8 + 100 * self.tocador.nivel
        if estado == "pensando":
            return 10 + 6 * math.sin(t * 3)
        if estado == "conversa":
            return 3
        return 0.0

    def _quadro(self):
        estado = self.painel.estado if self.painel.conectado else "desconectado"
        t = time.monotonic() - self.inicio
        alvo = self._alvo(estado, t)
        self.amplitude += (alvo - self.amplitude) * (0.35 if alvo > self.amplitude else 0.12)
        velocidade = {"ouvindo": 0.25, "falando": 0.3, "pensando": 0.1}.get(estado, 0.05)
        self.fase += velocidade
        w = max(10, self.canvas.winfo_width())
        meio = self.altura_onda / 2
        amplitude = min(self.amplitude, meio - 6)     # não encosta na borda com a voz alta
        cor = CORES.get(estado, CORES["ocioso"])
        for i, linha in enumerate(self.linhas):
            freq = (2.0, 3.1, 4.3)[i]
            escala = (1.0, 0.6, 0.35)[i]
            pontos = []
            for k in range(0, 61):
                x = w * k / 60
                envelope = math.sin(math.pi * k / 60) ** 2          # some nas pontas
                y = meio + amplitude * escala * envelope * math.sin(2 * math.pi * freq * k / 60 + self.fase * (1 + i * 0.4))
                pontos += [x, y]
            self.canvas.coords(linha, *pontos)
            self.canvas.itemconfigure(linha, fill=cor)
        aviso = self.painel.aviso if not self.painel.conectado else ""
        self.status.configure(text=aviso or TEXTOS.get(estado, ""), fg=cor if estado != "ocioso" else "#e2e8f0")
        self.conversa.configure(text="\n".join(f"{quem}: {texto}" for quem, texto in self.painel.linhas))
        self.root.after(33, self._quadro)              # ~30 quadros por segundo

    def _fechar(self):
        if self.ao_fechar:
            self.ao_fechar()
        self.root.destroy()

    def rodar(self):
        self.root.after(50, self._quadro)
        self.root.mainloop()

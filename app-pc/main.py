"""App do Cael no PC: janela com a onda + microfone + caixa de som + ações no computador.

Rodar:  python main.py            (ou abrir o Cael.exe)
        python main.py --dispositivos   lista microfones e caixas de som
"""

import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from cael_app.config import carregar_config, dispositivo, pasta_do_app  # noqa: E402


def preparar_log():
    """No Cael.exe não tem console: tudo que seria impresso vai para cael-app.log."""
    if getattr(sys, "frozen", False):
        log = open(pasta_do_app() / "cael-app.log", "a", encoding="utf-8", buffering=1)
        sys.stdout = sys.stderr = log


def uma_instancia():
    """Só um Cael aberto por vez (dois ao mesmo tempo = vozes uma por cima da outra)."""
    trava = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        trava.bind(("127.0.0.1", 47832))
        return trava
    except OSError:
        return None


def mostrar_erro(texto: str):
    import tkinter as tk
    from tkinter import messagebox
    raiz = tk.Tk()
    raiz.withdraw()
    messagebox.showerror("Cael", texto)
    raiz.destroy()


def main():
    preparar_log()
    import sounddevice as sd
    if "--dispositivos" in sys.argv:
        print(sd.query_devices())
        return
    trava = uma_instancia()
    if trava is None:
        mostrar_erro("O Cael já está aberto.")
        return
    try:
        cfg = carregar_config()
    except Exception as erro:
        mostrar_erro(str(erro))
        return
    if not cfg["servidor"].get("token"):
        mostrar_erro("Falta o token no config.toml ([servidor] token = o TOKEN_APP do stack no Portainer).")
        return
    print("Dispositivos de áudio:\n" + str(sd.query_devices()), flush=True)

    from cael_app.acoes import Acoes
    from cael_app.audio import Detector, Microfone, Segmentador, Tocador
    from cael_app.janela import Janela
    from cael_app.rede import Conexao, Painel

    a = cfg["audio"]
    painel = Painel()
    tocador = Tocador(dispositivo(a.get("caixa_de_som")))
    acoes = Acoes(cfg)
    conexao = Conexao(cfg, painel, tocador, acoes)
    acoes.ao_lembrete = conexao.falar
    segmentador = Segmentador(conexao.fala_inicio, conexao.audio, conexao.fala_fim,
                              sensibilidade=float(a.get("sensibilidade", 0.5)),
                              silencio_fim=float(a.get("silencio_para_encerrar", 1.2)))
    microfone = Microfone(segmentador, Detector(), dispositivo(a.get("microfone")),
                          ao_nivel=lambda n: setattr(painel, "nivel_mic", n))

    tocador.iniciar()
    microfone.iniciar()
    conexao.iniciar()

    def fechar():
        conexao.parar()
        microfone.parar()
        tocador.parar()

    Janela(painel, tocador, cfg, ao_fechar=fechar).rodar()
    trava.close()


if __name__ == "__main__":
    main()

"""Ações no seu PC, pedidas pelo servidor (a IA escolhe; o app executa e devolve o resultado).

Segurança: só existem estas ações, e "abrir_programa" só abre o que está na lista [programas]
do config.toml (escrita por você). Nada de terminal livre.
"""

import datetime as dt
import shlex
import subprocess
import sys
import threading
import urllib.parse
import webbrowser

from .config import pasta_do_app

WINDOWS = sys.platform.startswith("win")
TECLAS_WINDOWS = {"tocar_pausar": 0xB3, "proxima": 0xB0, "anterior": 0xB1,
                  "volume_mais": 0xAF, "volume_menos": 0xAE, "mudo": 0xAD}
COMANDOS_LINUX = {"tocar_pausar": "playerctl play-pause", "proxima": "playerctl next",
                  "anterior": "playerctl previous", "volume_mais": "pactl set-sink-volume @DEFAULT_SINK@ +10%",
                  "volume_menos": "pactl set-sink-volume @DEFAULT_SINK@ -10%",
                  "mudo": "pactl set-sink-mute @DEFAULT_SINK@ toggle"}


class Acoes:
    def __init__(self, cfg: dict, ao_lembrete=None):
        self.programas: dict = dict(cfg.get("programas", {}))
        self.ao_lembrete = ao_lembrete           # quando um lembrete vence, o app pede para o Cael falar
        self.arquivo_notas = pasta_do_app() / "notas.md"

    def executar(self, nome: str, argumentos: dict | None) -> str:
        funcao = getattr(self, f"_{nome}", None)
        if funcao is None or nome.startswith("_"):
            return f"O app não conhece a ação {nome}."
        try:
            return str(funcao(**(argumentos or {})))
        except Exception as erro:
            return f"Não consegui fazer {nome}: {erro}"

    def _abrir_programa(self, programa: str) -> str:
        comando = self.programas.get(programa)
        if not comando:
            return f"'{programa}' não está na lista de programas do app. Disponíveis: {', '.join(self.programas)}."
        if WINDOWS:
            # "start" acha o programa pelo nome, como o Executar (Win+R). O comando vem do config.toml.
            subprocess.Popen(f'start "" {comando}', shell=True)
        else:
            subprocess.Popen(shlex.split(comando), start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"{programa} aberto."

    def _abrir_site(self, url: str) -> str:
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        webbrowser.open(url)
        return f"Abri {url}."

    def _pesquisar(self, termo: str, onde: str = "google") -> str:
        q = urllib.parse.quote_plus(termo)
        url = (f"https://www.youtube.com/results?search_query={q}" if onde == "youtube"
               else f"https://www.google.com/search?q={q}")
        webbrowser.open(url)
        return f"Pesquisa por '{termo}' aberta no {onde}."

    def _controlar_midia(self, acao: str, vezes: int = 1) -> str:
        if acao not in TECLAS_WINDOWS:
            return f"Ação inválida: {acao}."
        vezes = max(1, min(int(vezes or 1), 25))
        if acao.startswith("volume") and WINDOWS:
            vezes *= 5                            # no Windows cada toque muda só 2%; 5 toques ≈ 10%
        for _ in range(vezes):
            if WINDOWS:
                import ctypes
                tecla = TECLAS_WINDOWS[acao]
                ctypes.windll.user32.keybd_event(tecla, 0, 0, 0)
                ctypes.windll.user32.keybd_event(tecla, 0, 2, 0)
            else:
                subprocess.run(shlex.split(COMANDOS_LINUX[acao]), check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return f"Feito: {acao}."

    def _status_do_pc(self) -> str:
        import psutil
        cpu = psutil.cpu_percent(interval=0.5)
        ram = psutil.virtual_memory()
        disco = psutil.disk_usage("C:\\" if WINDOWS else "/")
        ligado = dt.datetime.now() - dt.datetime.fromtimestamp(psutil.boot_time())
        horas, resto = divmod(int(ligado.total_seconds()), 3600)
        partes = [f"Processador em {cpu:.0f}%",
                  f"memória em {ram.percent:.0f}% ({ram.used / 2**30:.1f} de {ram.total / 2**30:.1f} GB)",
                  f"disco principal com {disco.free / 2**30:.0f} GB livres de {disco.total / 2**30:.0f} GB",
                  f"ligado há {horas} horas e {resto // 60} minutos"]
        bateria = psutil.sensors_battery()
        if bateria:
            partes.append(f"bateria em {bateria.percent:.0f}%" + (" carregando" if bateria.power_plugged else ""))
        return "; ".join(partes) + "."

    def _criar_lembrete(self, minutos: float, mensagem: str) -> str:
        segundos = max(5.0, float(minutos) * 60)
        timer = threading.Timer(segundos, lambda: self.ao_lembrete and self.ao_lembrete(mensagem))
        timer.daemon = True
        timer.start()
        hora = (dt.datetime.now() + dt.timedelta(seconds=segundos)).strftime("%H:%M")
        return f"Lembrete marcado para as {hora} (o app precisa estar aberto)."

    def _anotar(self, texto: str) -> str:
        agora = dt.datetime.now().strftime("%d/%m/%Y %H:%M")
        with open(self.arquivo_notas, "a", encoding="utf-8") as f:
            f.write(f"- [{agora}] {texto}\n")
        return "Anotado."

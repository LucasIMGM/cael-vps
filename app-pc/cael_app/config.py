"""Configuração do app: config.toml na mesma pasta do Cael.exe (ou do cael.py)."""

import sys
import tomllib
from pathlib import Path


def pasta_do_app() -> Path:
    if getattr(sys, "frozen", False):            # rodando como Cael.exe (PyInstaller)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def carregar_config(arquivo: Path | None = None) -> dict:
    arquivo = arquivo or pasta_do_app() / "config.toml"
    if not arquivo.exists():
        raise FileNotFoundError(f"Não achei o {arquivo}. Ele precisa ficar na mesma pasta do Cael.")
    with open(arquivo, "rb") as f:
        cfg = tomllib.load(f)
    cfg.setdefault("servidor", {})
    cfg.setdefault("audio", {})
    cfg.setdefault("janela", {})
    cfg.setdefault("programas", {})
    return cfg


def dispositivo(valor):
    """"" = padrão do Windows; número = índice; texto = parte do nome."""
    if valor in (None, ""):
        return None
    if isinstance(valor, int):
        return valor
    return int(valor) if str(valor).isdigit() else str(valor)

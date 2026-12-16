"""Configuração: config.toml (comportamento) + variáveis de ambiente (segredos)."""

import os
import tomllib
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent


def carregar_config(arquivo: Path | None = None) -> dict:
    with open(arquivo or os.environ.get("CAEL_CONFIG") or RAIZ / "config.toml", "rb") as f:
        cfg = tomllib.load(f)
    personalidade = RAIZ / "personalidade.md"
    cfg["personalidade"] = personalidade.read_text(encoding="utf-8") if personalidade.exists() else ""
    # Segredos e endereços que mudam de instalação para instalação
    cfg["segredos"] = {
        "openai": os.environ.get("OPENAI_API_KEY", ""),
        "token_app": os.environ.get("TOKEN_APP", ""),
        "financas_token": os.environ.get("FINANCAS_TOKEN", ""),
    }
    if os.environ.get("FINANCAS_URL"):
        cfg.setdefault("financas", {})["url"] = os.environ["FINANCAS_URL"]
    return cfg

"""Política de acesso aplicada pela esteira da Nimbus."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, TypedDict

Sistema = Literal["email", "github", "chat", "nuvem"]
SISTEMAS: tuple[Sistema, ...] = ("email", "github", "chat", "nuvem")


class Camada(TypedDict, total=False):
    email: bool
    times_github: list[str]
    canais: list[str]
    papeis_nuvem: list[str]


class DadosPolitica(TypedDict):
    todos: Camada
    por_time: dict[str, Camada]
    por_nivel: dict[str, Camada]
    sensiveis: Camada


@dataclass(frozen=True)
class Acesso:
    sistema: Sistema
    recurso: str


def _acessos(camada: Camada) -> list[Acesso]:
    acessos = [Acesso("email", "conta")] if camada.get("email") else []
    acessos.extend(Acesso("github", item) for item in camada.get("times_github", []))
    acessos.extend(Acesso("chat", item) for item in camada.get("canais", []))
    acessos.extend(Acesso("nuvem", item) for item in camada.get("papeis_nuvem", []))
    return acessos


def _uniao(*camadas: Camada) -> list[Acesso]:
    return list(dict.fromkeys(acesso for camada in camadas for acesso in _acessos(camada)))


class Politica:
    def __init__(self, dados: DadosPolitica) -> None:
        self._dados = dados

    @classmethod
    def carregar(cls, caminho: Path | str) -> "Politica":
        with Path(caminho).open(encoding="utf-8") as arquivo:
            return cls(json.load(arquivo))

    def admissao(self, time: str, nivel: str) -> tuple[list[Acesso], list[Acesso]]:
        acessos = _uniao(
            self._dados["todos"],
            self._dados["por_time"][time],
            self._dados["por_nivel"][nivel],
        )
        sensiveis = set(_acessos(self._dados["sensiveis"]))
        return (
            [acesso for acesso in acessos if acesso not in sensiveis],
            [acesso for acesso in acessos if acesso in sensiveis],
        )

    def universo(self) -> list[Acesso]:
        """Recursos que podem existir, inclusive concessões aprovadas anteriormente."""
        return _uniao(
            self._dados["todos"],
            *self._dados["por_time"].values(),
            *self._dados["por_nivel"].values(),
            self._dados["sensiveis"],
        )

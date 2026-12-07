"""Consultas e validação do pedido pelo diretório MCP da Nimbus."""

import json
import os
import unicodedata
from urllib.parse import urlsplit

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


def _chave(valor: str) -> str:
    separado = unicodedata.normalize("NFKD", valor.strip().casefold())
    limpo = "".join(letra for letra in separado if not unicodedata.combining(letra))
    return " ".join(limpo.replace("-", " ").replace("_", " ").split())


def _chave_cargo(valor: str) -> str:
    return _chave(valor).replace("engenheira de ", "engenheiro de ")


async def _consultar(sessao: ClientSession, nome: str, **argumentos: str) -> dict:
    resposta = await sessao.call_tool(nome, arguments=argumentos)
    if resposta.isError:
        raise RuntimeError(f"O diretório MCP recusou a consulta {nome}")
    conteudo = resposta.structuredContent
    if conteudo is None and len(resposta.content) == 1:
        texto = getattr(resposta.content[0], "text", None)
        conteudo = json.loads(texto) if texto is not None else None
    if not isinstance(conteudo, dict):
        raise RuntimeError(f"O diretório MCP devolveu dados inválidos em {nome}")
    return conteudo


class Diretorio:
    def __init__(self, url: str | None = None) -> None:
        self.url = url or os.getenv("NIMBUS_DIRETORIO_URL", "http://127.0.0.1:8765/mcp")
        destino = urlsplit(self.url)
        if (
            destino.scheme != "http"
            or destino.hostname not in {"127.0.0.1", "localhost", "::1"}
            or destino.path != "/mcp"
            or destino.username is not None
        ):
            raise ValueError("O diretório Nimbus deve apontar para um servidor MCP local")

    async def validar(self, pedido: dict) -> tuple[dict, list[str], dict | None]:
        normalizado = {
            campo: (pedido.get(campo) or "").strip() or None
            for campo in ("tipo", "pessoa", "time", "cargo", "nivel")
        }
        tipo = normalizado["tipo"]
        if tipo not in {"admissao", "desligamento"}:
            return normalizado, ["tipo"], None

        pessoa = normalizado["pessoa"]
        if tipo == "desligamento" and not pessoa:
            return normalizado, ["pessoa"], None

        async with streamable_http_client(self.url) as (leitura, escrita, _):
            async with ClientSession(leitura, escrita) as sessao:
                await sessao.initialize()
                if tipo == "desligamento":
                    colaborador = await _consultar(
                        sessao, "consultar_colaborador", nome_ou_email=pessoa,
                    )
                    if not colaborador.get("encontrado") or colaborador["situacao"] != "ativo":
                        return normalizado, ["pessoa"], None
                    return {
                        "tipo": tipo, "pessoa": colaborador["nome"], "email": colaborador["email"],
                    }, [], None

                time = (
                    await _consultar(sessao, "consultar_time", nome_ou_id=normalizado["time"])
                    if normalizado["time"] else {}
                )
                cargos = await _consultar(sessao, "listar_cargos")

        gestor = time.get("gestor") if time.get("encontrado") else None
        normalizado["time"] = time.get("id") if gestor else None
        nome_cargo = _chave_cargo(normalizado["cargo"] or "")
        normalizado["cargo"] = next((
            cargo["id"] for cargo in cargos["cargos"]
            if nome_cargo in {_chave_cargo(cargo["nome"]), _chave_cargo(cargo["id"])}
        ), None)
        nome_nivel = _chave(normalizado["nivel"] or "").replace("plena", "pleno")
        normalizado["nivel"] = next((
            nivel for nivel in cargos["niveis"] if nome_nivel == _chave(nivel)
        ), None)
        if not pessoa or len(pessoa.split()) < 2:
            normalizado["pessoa"] = None
        faltantes = [campo for campo, valor in normalizado.items() if valor is None]
        return normalizado, faltantes, gestor

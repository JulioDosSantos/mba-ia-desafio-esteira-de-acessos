"""Cliente HTTP dos quatro sistemas simulados da Nimbus."""

import asyncio
from collections.abc import Awaitable, Callable, Collection
from hashlib import sha256
from itertools import count
from time import monotonic
from typing import Any
from urllib.parse import quote

import httpx

from .politica import Acesso, Politica, Sistema

Auditar = Callable[[str, dict[str, Any]], None]
_REPETIVEIS = {408, 429, 500, 502, 503, 504}


def _segmento(valor: str) -> str:
    return quote(valor, safe="")


def _rota_membros(sistema: Sistema, recurso: str) -> str:
    if sistema == "github":
        return f"/github/times/{_segmento(recurso)}/membros"
    return f"/chat/canais/{_segmento(recurso)}/membros"


def _registro(acesso: Acesso) -> dict[str, str]:
    return {"sistema": acesso.sistema, "recurso": acesso.recurso}


class Sistemas:
    def __init__(self, cliente: httpx.AsyncClient) -> None:
        destino = cliente.base_url
        if (
            (destino.scheme, destino.host, destino.port, destino.raw_path)
            != ("http", "127.0.0.1", 8100, b"/")
            or destino.userinfo
            or destino.fragment
        ):
            raise ValueError("O cliente precisa apontar para o simulador Nimbus em loopback")
        self._cliente = cliente

    async def _requisitar(
        self,
        sistema: Sistema,
        metodo: str,
        rota: str,
        aceitos: Collection[int],
        auditar: Auditar,
        *,
        confirma_efeito: Callable[[], Awaitable[bool]] | None = None,
        **opcoes: Any,
    ) -> httpx.Response | None:
        for tentativa in count(1):
            inicio = monotonic()
            resposta = None
            erro = None
            try:
                resposta = await self._cliente.request(
                    metodo, rota, follow_redirects=False, **opcoes
                )
            except httpx.TransportError as falha:
                erro = falha

            status = resposta.status_code if resposta is not None else None
            detalhe: dict[str, Any] = {
                "sistema": sistema,
                "metodo": metodo,
                "rota": rota,
                "tentativa": tentativa,
                "status": status,
                "duracao_ms": round((monotonic() - inicio) * 1000, 1),
            }
            alvo = opcoes.get("json") or opcoes.get("params")
            if alvo:
                detalhe["alvo"] = {campo: alvo[campo] for campo in ("email", "papel") if campo in alvo}
            if erro is not None:
                detalhe["resultado"] = type(erro).__name__
            elif status in aceitos:
                detalhe["resultado"] = "já existia" if status == 409 else (
                    "não encontrado" if status == 404 else "sucesso"
                )
            else:
                detalhe["resultado"] = "resposta não aceita"
            auditar("chamada_sistema", detalhe)

            if status in aceitos:
                return resposta
            if resposta is not None and status not in _REPETIVEIS:
                raise RuntimeError(f"{sistema}: {metodo} {rota} devolveu HTTP {status}")
            if confirma_efeito is not None and await confirma_efeito():
                auditar("reconciliacao", {**detalhe, "resultado": "efeito confirmado por leitura"})
                return None
            await asyncio.sleep(min(0.1 * 2 ** min(tentativa - 1, 4), 1.0))

    async def _ler(
        self, sistema: Sistema, rota: str, auditar: Auditar, **opcoes: Any
    ) -> dict[str, Any]:
        resposta = await self._requisitar(sistema, "GET", rota, {200}, auditar, **opcoes)
        assert resposta is not None
        return resposta.json()

    async def _tem_conta(self, email: str, auditar: Auditar) -> bool:
        dados = await self._ler("email", "/email/contas", auditar)
        return email in dados["contas"]

    async def _tem_membro(
        self, sistema: Sistema, recurso: str, email: str, auditar: Auditar
    ) -> bool:
        dados = await self._ler(sistema, _rota_membros(sistema, recurso), auditar)
        if sistema == "github":
            return email in dados["membros"]
        return any(registro["email"] == email for registro in dados["registros"])

    async def _atribuicoes(self, email: str, auditar: Auditar) -> list[dict[str, str]]:
        dados = await self._ler("nuvem", "/nuvem/papeis", auditar, params={"email": email})
        return [atribuicao for atribuicao in dados["atribuicoes"] if atribuicao["email"] == email]

    async def _atribuir(self, papel: str, email: str, auditar: Auditar) -> None:
        async def tem_papel() -> bool:
            return any(item["papel"] == papel for item in await self._atribuicoes(email, auditar))

        if await tem_papel():
            return
        await self._requisitar(
            "nuvem", "POST", "/nuvem/papeis", {201}, auditar,
            json={"email": email, "papel": papel},
            confirma_efeito=tem_papel,
        )

    async def aplicar_sistema(
        self,
        sistema: Sistema,
        email: str,
        acessos: Collection[Acesso],
        auditar: Auditar,
        pedido_id: str,
    ) -> list[dict[str, str]]:
        criados = []
        for acesso in acessos:
            if sistema != acesso.sistema:
                continue
            recurso = acesso.recurso
            if sistema == "email":
                await self._requisitar(
                    "email", "POST", "/email/contas", {201, 409}, auditar, json={"email": email}
                )
            elif sistema == "github":
                rota = f"{_rota_membros('github', recurso)}/{_segmento(email)}"
                await self._requisitar("github", "PUT", rota, {200}, auditar)
            elif sistema == "chat":
                if not await self._tem_membro("chat", recurso, email, auditar):
                    chave = sha256(f"{pedido_id}:{recurso}:{email}".encode()).hexdigest()
                    await self._requisitar(
                        "chat", "POST", _rota_membros("chat", recurso), {200, 201}, auditar,
                        json={"email": email}, headers={"Idempotency-Key": chave},
                    )
            else:
                await self._atribuir(recurso, email, auditar)
            criados.append(_registro(acesso))
        return criados

    async def revogar_sistema(
        self,
        sistema: Sistema,
        email: str,
        politica: Politica,
        auditar: Auditar,
        pedido_id: str,
    ) -> list[dict[str, str]]:
        revogados = []
        if sistema == "email":
            if await self._tem_conta(email, auditar):
                await self._requisitar(
                    "email", "DELETE", f"/email/contas/{_segmento(email)}", {204, 404}, auditar
                )
                revogados.append(_registro(Acesso("email", "conta")))
        elif sistema == "nuvem":
            for item in await self._atribuicoes(email, auditar):
                await self._requisitar(
                    "nuvem", "DELETE", f"/nuvem/papeis/{_segmento(item['id'])}", {204, 404}, auditar
                )
                acesso = _registro(Acesso("nuvem", item["papel"]))
                if acesso not in revogados:
                    revogados.append(acesso)
        else:
            for acesso in politica.universo():
                if acesso.sistema != sistema:
                    continue
                if await self._tem_membro(sistema, acesso.recurso, email, auditar):
                    rota = f"{_rota_membros(sistema, acesso.recurso)}/{_segmento(email)}"
                    await self._requisitar(sistema, "DELETE", rota, {204}, auditar)
                    revogados.append(_registro(acesso))
        return revogados

"""Interface HTTP local da esteira de acessos."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal, Protocol

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StringConstraints

from .estado import PedidoAusente, PendenciaInvalida, RespostaInvalida, ServicoIndisponivel


Texto = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class AbrirPedido(BaseModel):
    texto: Texto


class ResponderPendencia(BaseModel):
    pendencia_id: Texto
    resposta: dict[str, Any]


class Acessos(BaseModel):
    criados: list[Any]
    revogados: list[Any]


class Pedido(BaseModel):
    pedido_id: str
    situacao: Literal["aguardando_resposta", "concluido", "falhou"]
    pendencia: dict[str, Any] | None
    pedido: dict[str, Any] | None
    acessos: Acessos


class EventoTrilha(BaseModel):
    horario: str
    etapa: str
    detalhe: Any


class ServicoPedidos(Protocol):
    async def abrir(self, texto: str) -> dict: ...
    async def responder(self, pedido_id: str, pendencia_id: str, resposta: dict) -> dict: ...
    async def consultar(self, pedido_id: str) -> dict: ...
    async def trilha(self, pedido_id: str) -> list[dict]: ...
    async def aclose(self) -> None: ...


def _runtime() -> ServicoPedidos:
    from .runtime import Runtime

    return Runtime()


def criar_app(fabrica: Callable[[], ServicoPedidos] = _runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        runtime = fabrica()
        app.state.runtime = runtime
        try:
            yield
        finally:
            await runtime.aclose()

    app = FastAPI(title="Esteira de acessos da Nimbus", lifespan=lifespan)

    @app.exception_handler(PedidoAusente)
    async def pedido_ausente(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Pedido não encontrado."}, status_code=404)

    @app.exception_handler(PendenciaInvalida)
    async def pendencia_invalida(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Pendência não ativa neste pedido."}, status_code=409)

    @app.exception_handler(RespostaInvalida)
    async def resposta_invalida(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Resposta incompatível com a pendência."}, status_code=422)

    @app.exception_handler(ServicoIndisponivel)
    async def servico_indisponivel(_request: Request, _exc: Exception) -> JSONResponse:
        return JSONResponse({"detail": "Serviço temporariamente indisponível."}, status_code=503)

    @app.post("/pedidos", response_model=Pedido, status_code=status.HTTP_201_CREATED)
    async def abrir(payload: AbrirPedido, request: Request) -> dict:
        return await request.app.state.runtime.abrir(payload.texto)

    @app.post("/pedidos/{pedido_id}/respostas", response_model=Pedido)
    async def responder(pedido_id: str, payload: ResponderPendencia, request: Request) -> dict:
        return await request.app.state.runtime.responder(pedido_id, payload.pendencia_id, payload.resposta)

    @app.get("/pedidos/{pedido_id}", response_model=Pedido)
    async def consultar(pedido_id: str, request: Request) -> dict:
        return await request.app.state.runtime.consultar(pedido_id)

    @app.get("/pedidos/{pedido_id}/trilha", response_model=list[EventoTrilha])
    async def trilha(pedido_id: str, request: Request) -> list[dict]:
        return await request.app.state.runtime.trilha(pedido_id)

    return app


app = criar_app()

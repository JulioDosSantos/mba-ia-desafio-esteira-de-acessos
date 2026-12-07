"""Projeção HTTP dos pedidos e trilha durável da esteira."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any
from uuid import uuid4


class PedidoAusente(Exception):
    """O pedido informado não existe."""


class PendenciaInvalida(Exception):
    """A pendência não está ativa no pedido informado."""


class RespostaInvalida(Exception):
    """A resposta tem formato incompatível com a pendência."""


class ServicoIndisponivel(Exception):
    """Uma dependência da esteira não pode atender ao pedido."""


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


class Store:
    """Armazena snapshots e eventos públicos sem depender das sessões do ADK."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._conexao() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS pedidos (
                    id TEXT PRIMARY KEY,
                    snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS trilha (
                    seq INTEGER PRIMARY KEY,
                    pedido_id TEXT NOT NULL REFERENCES pedidos (id),
                    horario TEXT NOT NULL,
                    etapa TEXT NOT NULL,
                    detalhe TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS trilha_pedido_idx ON trilha (pedido_id, seq);
            """)

    @contextmanager
    def _conexao(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @staticmethod
    def _snapshot(conn: sqlite3.Connection, pedido_id: str) -> dict:
        row = conn.execute(
            "SELECT snapshot FROM pedidos WHERE id = ?", (pedido_id,)
        ).fetchone()
        if row is None:
            raise PedidoAusente
        return json.loads(row["snapshot"])

    def criar(self) -> str:
        pedido_id = str(uuid4())
        snapshot = {
            "pedido_id": pedido_id,
            "situacao": "aguardando_resposta",
            "pendencia": None,
            "pedido": None,
            "acessos": {"criados": [], "revogados": []},
        }
        with self._conexao() as conn:
            conn.execute(
                "INSERT INTO pedidos (id, snapshot) VALUES (?, ?)",
                (pedido_id, _json(snapshot)),
            )
        return pedido_id

    def consultar(self, pedido_id: str) -> dict:
        with self._conexao() as conn:
            return self._snapshot(conn, pedido_id)

    def atualizar(self, pedido_id: str, **campos: Any) -> dict:
        permitidos = {"situacao", "pendencia", "pedido", "acessos"}
        if campos.keys() - permitidos:
            raise ValueError("Campo de snapshot desconhecido.")
        with self._conexao() as conn:
            conn.execute("BEGIN IMMEDIATE")
            snapshot = self._snapshot(conn, pedido_id)
            snapshot.update(campos)
            conn.execute(
                "UPDATE pedidos SET snapshot = ? WHERE id = ?",
                (_json(snapshot), pedido_id),
            )
        return snapshot

    def auditar(self, pedido_id: str, etapa: str, detalhe: Any) -> None:
        horario = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        with self._conexao() as conn:
            self._snapshot(conn, pedido_id)
            conn.execute(
                "INSERT INTO trilha (pedido_id, horario, etapa, detalhe) VALUES (?, ?, ?, ?)",
                (pedido_id, horario, etapa, _json(detalhe)),
            )

    def trilha(self, pedido_id: str) -> list[dict]:
        with self._conexao() as conn:
            self._snapshot(conn, pedido_id)
            rows = conn.execute(
                "SELECT horario, etapa, detalhe FROM trilha WHERE pedido_id = ? ORDER BY seq",
                (pedido_id,),
            ).fetchall()
        return [
            {"horario": row["horario"], "etapa": row["etapa"], "detalhe": json.loads(row["detalhe"])}
            for row in rows
        ]

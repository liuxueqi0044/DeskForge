"""Small, single-owner task graph and durable external-effect journal."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from dataclasses import dataclass
from pathlib import Path

import networkx as nx


class Halt(Exception):
    """A failed precondition. The caller must not replay a write blindly."""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Ticket:
    node: str
    revision: int
    epoch: int


class Plan:
    """Facts and derived results share a DAG. Only the affected subtree expires."""

    def __init__(self):
        self.graph = nx.DiGraph()
        self.values = {}
        self.versions = {}
        self.epoch = 0
        self.paused = False

    def _expire(self, node):
        affected = {node} | nx.descendants(self.graph, node)
        for key in affected:
            self.versions[key] = self.versions.get(key, 0) + 1
            self.values.pop(key, None)
        return affected

    def require(self, node: str, *dependencies: str):
        if node in self.graph and set(self.graph.predecessors(node)) == set(dependencies):
            return
        candidate = self.graph.copy()
        candidate.add_node(node)
        candidate.remove_edges_from(list(candidate.in_edges(node)))
        candidate.add_edges_from((source, node) for source in dependencies)
        if not nx.is_directed_acyclic_graph(candidate):
            raise Halt("CYCLE", node)
        self.graph = candidate
        self._expire(node)

    def drop(self, node: str):
        if node in self.graph:
            if self.graph.out_degree(node):
                raise Halt("STILL_REQUIRED", node)
            self._expire(node)
            self.graph.remove_node(node)

    def observe(self, node, value):
        self.graph.add_node(node)
        if self.graph.in_degree(node):
            raise Halt("NOT_A_FACT", node)
        if node in self.values and self.values[node] == value:
            return set()
        affected = self._expire(node)
        # None means the property is unknown, never a usable precondition.
        if value is not None:
            self.values[node] = value
        return affected

    def begin(self, node: str) -> Ticket:
        if self.paused:
            raise Halt("PAUSED")
        if node not in self.graph or any(k not in self.values for k in self.graph.predecessors(node)):
            raise Halt("MISSING_FACT", node)
        return Ticket(node, self.versions.get(node, 0), self.epoch)

    def finish(self, ticket: Ticket, value) -> bool:
        if (
            self.paused
            or ticket.epoch != self.epoch
            or ticket.node not in self.graph
            or self.versions.get(ticket.node, 0) != ticket.revision
        ):
            return False
        self._expire(ticket.node)
        if value is not None:
            self.values[ticket.node] = value
        return True

    def pause(self):
        self.paused = True
        self.epoch += 1

    def resume(self):
        # Retain dependencies but require fresh observations after takeover.
        self.values.clear()
        self.epoch += 1
        self.paused = False


def digest(*items: str) -> str:
    return hashlib.sha256(json.dumps(items, ensure_ascii=False).encode()).hexdigest()


class Journal:
    """One row per intended effect. A crash after reservation always requires reconciliation."""

    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=3)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS actions(
            intent TEXT NOT NULL, receipt TEXT PRIMARY KEY,
            state TEXT NOT NULL CHECK(state IN ('OUTCOME_UNKNOWN','CONFIRMED_SUCCESS')),
            updated TEXT DEFAULT CURRENT_TIMESTAMP)""")
        self.db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS unresolved ON actions(intent)
                        WHERE state='OUTCOME_UNKNOWN'""")

    def get(self, intent):
        return self.db.execute(
            "SELECT receipt,state FROM actions WHERE intent=? ORDER BY rowid DESC LIMIT 1", (intent,)
        ).fetchone()

    def reserve(self, intent: str, token: str, *, approved_again=False) -> bool:
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if not approved_again and self.get(intent):
                    return False
                self.db.execute(
                    "INSERT INTO actions(intent,receipt,state) VALUES(?,?,'OUTCOME_UNKNOWN')",
                    (intent, token),
                )
            return True
        except sqlite3.IntegrityError:
            return False

    def confirm(self, intent, observed):
        with self.db:
            cur = self.db.execute(
                """UPDATE actions SET state='CONFIRMED_SUCCESS', updated=CURRENT_TIMESTAMP
                                WHERE intent=? AND receipt=?""",
                (intent, observed),
            )
        return cur.rowcount == 1

    def entries(self):
        return [
            {"intent": i, "receipt": r, "state": s, "updated": t}
            for i, r, s, t in self.db.execute(
                "SELECT intent,receipt,state,updated FROM actions ORDER BY rowid DESC LIMIT 100"
            )
        ]

    def close(self):
        self.db.close()

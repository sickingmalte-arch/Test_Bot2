from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional


class TradingStore:
    def __init__(self, path: str = "trades.sqlite3") -> None:
        self.path = str(Path(path))
        self.initialize()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        with self._connection() as connection:
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA foreign_keys=ON")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS signals (
                    signal_key TEXT PRIMARY KEY,
                    observed_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    side TEXT NOT NULL,
                    reference_price REAL NOT NULL,
                    reason TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS orders (
                    client_order_id TEXT PRIMARY KEY,
                    signal_key TEXT NOT NULL UNIQUE REFERENCES signals(signal_key),
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    order_type TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    exchange_order_id TEXT,
                    status TEXT NOT NULL,
                    executed_quantity REAL NOT NULL DEFAULT 0,
                    quote_quantity REAL NOT NULL DEFAULT 0,
                    response_json TEXT,
                    error TEXT
                );
                CREATE TABLE IF NOT EXISTS fills (
                    fill_key TEXT PRIMARY KEY,
                    client_order_id TEXT NOT NULL REFERENCES orders(client_order_id),
                    timestamp TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    side TEXT NOT NULL,
                    quantity REAL NOT NULL,
                    price REAL NOT NULL,
                    quote_quantity REAL NOT NULL,
                    commission REAL NOT NULL DEFAULT 0,
                    commission_asset TEXT NOT NULL DEFAULT '',
                    realized_pnl REAL
                );
                CREATE TABLE IF NOT EXISTS learning_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at TEXT NOT NULL,
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    parameters_json TEXT NOT NULL,
                    trade_count INTEGER NOT NULL,
                    win_rate REAL NOT NULL,
                    net_pnl REAL NOT NULL,
                    max_drawdown REAL NOT NULL,
                    score REAL NOT NULL,
                    sample_start TEXT NOT NULL,
                    sample_end TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS checkpoints (
                    symbol TEXT NOT NULL,
                    interval TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    candle_time TEXT NOT NULL,
                    PRIMARY KEY (symbol, interval, strategy)
                );
                CREATE TABLE IF NOT EXISTS positions (
                    symbol TEXT PRIMARY KEY,
                    quantity REAL NOT NULL,
                    average_entry REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    take_profit REAL NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_orders_created_at ON orders(created_at);
                CREATE INDEX IF NOT EXISTS idx_fills_timestamp ON fills(timestamp);
                CREATE INDEX IF NOT EXISTS idx_learning_created_at ON learning_runs(created_at);
                """
            )

    def record_signal(
        self,
        signal_key: str,
        observed_at: str,
        symbol: str,
        interval: str,
        strategy: str,
        side: str,
        reference_price: float,
        reason: str,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO signals
                   (signal_key, observed_at, symbol, interval, strategy, side, reference_price, reason)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                (signal_key, observed_at, symbol, interval, strategy, side, reference_price, reason),
            )
            return cursor.rowcount == 1

    def create_order_intent(
        self,
        client_order_id: str,
        signal_key: str,
        created_at: str,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
    ) -> bool:
        with self._connection() as connection:
            cursor = connection.execute(
                """INSERT OR IGNORE INTO orders
                   (client_order_id, signal_key, created_at, symbol, side, order_type, quantity, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING')""",
                (client_order_id, signal_key, created_at, symbol, side, order_type, quantity),
            )
            return cursor.rowcount == 1

    def update_order(
        self,
        client_order_id: str,
        status: str,
        response: Optional[dict[str, Any]] = None,
        error: Optional[str] = None,
    ) -> None:
        response = response or {}
        with self._connection() as connection:
            connection.execute(
                """UPDATE orders SET status = ?, exchange_order_id = ?, executed_quantity = ?,
                   quote_quantity = ?, response_json = ?, error = ? WHERE client_order_id = ?""",
                (
                    status,
                    str(response.get("orderId")) if response.get("orderId") is not None else None,
                    float(response.get("executedQty", 0) or 0),
                    float(response.get("cummulativeQuoteQty", 0) or 0),
                    json.dumps(response, ensure_ascii=False, sort_keys=True) if response else None,
                    error,
                    client_order_id,
                ),
            )

    def record_fills(
        self,
        client_order_id: str,
        symbol: str,
        side: str,
        timestamp: str,
        fills: list[dict[str, Any]],
        order_id: Optional[str],
    ) -> None:
        if not fills:
            return
        with self._connection() as connection:
            position = connection.execute(
                "SELECT average_entry FROM positions WHERE symbol = ?", (symbol,)
            ).fetchone() if side == "SELL" else None
            for index, fill in enumerate(fills):
                trade_id = fill.get("tradeId", fill.get("id", index))
                fill_key = f"{order_id or client_order_id}:{trade_id}"
                quantity = float(fill.get("qty", 0) or 0)
                price = float(fill.get("price", 0) or 0)
                fill_time = fill.get("time")
                fill_timestamp = (
                    datetime.fromtimestamp(float(fill_time) / 1000, timezone.utc).isoformat()
                    if fill_time
                    else timestamp
                )
                commission = float(fill.get("commission", 0) or 0)
                commission_asset = str(fill.get("commissionAsset", ""))
                base_asset = symbol.removesuffix("USDT")
                if side == "SELL" and position:
                    if commission == 0 or commission_asset == "USDT":
                        realized_pnl = (price - float(position["average_entry"])) * quantity - commission
                    elif commission_asset == base_asset:
                        realized_pnl = (price - float(position["average_entry"])) * quantity - commission * price
                    else:
                        realized_pnl = None
                else:
                    realized_pnl = None
                connection.execute(
                    """INSERT OR IGNORE INTO fills
                       (fill_key, client_order_id, timestamp, symbol, side, quantity, price,
                        quote_quantity, commission, commission_asset, realized_pnl)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        fill_key,
                        client_order_id,
                        fill_timestamp,
                        symbol,
                        side,
                        quantity,
                        price,
                        float(fill.get("quoteQty", quantity * price) or quantity * price),
                        commission,
                        commission_asset,
                        realized_pnl,
                    ),
                )

    def save_learning_run(
        self,
        created_at: str,
        symbol: str,
        interval: str,
        strategy: str,
        parameters: dict[str, Any],
        trade_count: int,
        win_rate: float,
        net_pnl: float,
        max_drawdown: float,
        score: float,
        sample_start: str,
        sample_end: str,
    ) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO learning_runs
                   (created_at, symbol, interval, strategy, parameters_json, trade_count,
                    win_rate, net_pnl, max_drawdown, score, sample_start, sample_end)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    created_at,
                    symbol,
                    interval,
                    strategy,
                    json.dumps(parameters, ensure_ascii=False, sort_keys=True),
                    trade_count,
                    win_rate,
                    net_pnl,
                    max_drawdown,
                    score,
                    sample_start,
                    sample_end,
                ),
            )

    def recent_rows(self, table: str, limit: int = 50) -> list[dict[str, Any]]:
        allowed = {"signals", "orders", "fills", "learning_runs"}
        if table not in allowed:
            raise ValueError("Unbekannte Datenbanktabelle.")
        with self._connection() as connection:
            rows = connection.execute(
                f"SELECT * FROM {table} ORDER BY rowid DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def order_exists_for_signal(self, signal_key: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT 1 FROM orders WHERE signal_key = ? LIMIT 1", (signal_key,)
            ).fetchone()
            return row is not None

    def unresolved_orders(self, symbol: Optional[str] = None) -> list[dict[str, Any]]:
        query = """SELECT * FROM orders
                   WHERE status IN ('PENDING', 'UNKNOWN', 'NEW', 'PARTIALLY_FILLED')"""
        parameters: tuple[Any, ...] = ()
        if symbol:
            query += " AND symbol = ?"
            parameters = (symbol,)
        query += " ORDER BY created_at DESC"
        with self._connection() as connection:
            return [dict(row) for row in connection.execute(query, parameters).fetchall()]

    def get_order(self, client_order_id: str) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE client_order_id = ?", (client_order_id,)
            ).fetchone()
            return dict(row) if row else None

    def has_unresolved_order(self, symbol: str) -> bool:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT 1 FROM orders WHERE symbol = ?
                   AND status IN ('PENDING', 'UNKNOWN', 'NEW', 'PARTIALLY_FILLED') LIMIT 1""",
                (symbol,),
            ).fetchone()
            return row is not None

    def bot_position_quantity(self, symbol: str) -> float:
        position = self.get_position(symbol)
        return position["quantity"] if position else 0.0

    def get_position(self, symbol: str) -> Optional[dict[str, Any]]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM positions WHERE symbol = ?",
                (symbol,),
            ).fetchone()
            return dict(row) if row else None

    def update_position_from_order(
        self,
        symbol: str,
        side: str,
        executed_quantity: float,
        quote_quantity: float,
        stop_loss_fraction: float,
        take_profit_fraction: float,
        updated_at: str,
    ) -> None:
        if executed_quantity <= 0:
            return
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM positions WHERE symbol = ?", (symbol,)).fetchone()
            old_quantity = float(row["quantity"]) if row else 0.0
            old_entry = float(row["average_entry"]) if row else 0.0
            if side == "BUY":
                quantity = old_quantity + executed_quantity
                average_entry = (old_quantity * old_entry + quote_quantity) / quantity
                connection.execute(
                    """INSERT INTO positions (symbol, quantity, average_entry, stop_loss, take_profit, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(symbol) DO UPDATE SET quantity=excluded.quantity,
                       average_entry=excluded.average_entry, stop_loss=excluded.stop_loss,
                       take_profit=excluded.take_profit, updated_at=excluded.updated_at""",
                    (
                        symbol,
                        quantity,
                        average_entry,
                        average_entry * (1 - stop_loss_fraction),
                        average_entry * (1 + take_profit_fraction),
                        updated_at,
                    ),
                )
            elif side == "SELL" and row:
                quantity = max(0.0, old_quantity - executed_quantity)
                if quantity <= 1e-12:
                    connection.execute("DELETE FROM positions WHERE symbol = ?", (symbol,))
                else:
                    connection.execute(
                        "UPDATE positions SET quantity = ?, updated_at = ? WHERE symbol = ?",
                        (quantity, updated_at, symbol),
                    )

    def get_checkpoint(self, symbol: str, interval: str, strategy: str) -> Optional[str]:
        with self._connection() as connection:
            row = connection.execute(
                """SELECT candle_time FROM checkpoints
                   WHERE symbol = ? AND interval = ? AND strategy = ?""",
                (symbol, interval, strategy),
            ).fetchone()
            return str(row["candle_time"]) if row else None

    def set_checkpoint(self, symbol: str, interval: str, strategy: str, candle_time: str) -> None:
        with self._connection() as connection:
            connection.execute(
                """INSERT INTO checkpoints (symbol, interval, strategy, candle_time)
                   VALUES (?, ?, ?, ?)
                   ON CONFLICT(symbol, interval, strategy)
                   DO UPDATE SET candle_time = excluded.candle_time""",
                (symbol, interval, strategy, candle_time),
            )

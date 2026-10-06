from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from Automatisches_trading_system import Candle, Signal
from strategies import create_strategy, parameter_grid
from trading_store import TradingStore


INITIAL_CAPITAL = 10_000.0
FEE_RATE = 0.001
POSITION_FRACTION = 0.10


def backtest(
    candles: list[Candle],
    strategy_name: str,
    parameters: dict[str, Any],
    start_index: int,
    end_index: int,
) -> dict[str, float]:
    if end_index <= start_index:
        raise ValueError("Der Backtest-Zeitraum ist zu kurz.")
    strategy = create_strategy(strategy_name, parameters)
    cash = INITIAL_CAPITAL
    quantity = 0.0
    entry_cost = 0.0
    trades: list[float] = []
    equity_peak = INITIAL_CAPITAL
    max_drawdown = 0.0
    equity = INITIAL_CAPITAL

    for index, candle in enumerate(candles[:end_index]):
        signal = strategy.on_candle(candle)
        if index >= start_index:
            if quantity > 0 and signal is Signal.SELL:
                proceeds = quantity * candle.close
                exit_fee = proceeds * FEE_RATE
                cash += proceeds - exit_fee
                trades.append(proceeds - exit_fee - entry_cost)
                quantity = 0.0
                entry_cost = 0.0
            elif quantity == 0 and signal is Signal.BUY:
                notional = cash * POSITION_FRACTION
                quantity = notional / candle.close
                entry_fee = notional * FEE_RATE
                cash -= notional + entry_fee
                entry_cost = notional + entry_fee

        equity = cash + quantity * candle.close
        equity_peak = max(equity_peak, equity)
        if equity_peak > 0:
            max_drawdown = max(max_drawdown, (equity_peak - equity) / equity_peak)

    if quantity > 0:
        exit_price = candles[end_index - 1].close
        proceeds = quantity * exit_price
        exit_fee = proceeds * FEE_RATE
        cash += proceeds - exit_fee
        trades.append(proceeds - exit_fee - entry_cost)
        quantity = 0.0
        equity = cash

    net_pnl = cash - INITIAL_CAPITAL
    wins = sum(trade > 0 for trade in trades)
    score = net_pnl - max_drawdown * INITIAL_CAPITAL
    return {
        "trade_count": float(len(trades)),
        "win_rate": wins / len(trades) if trades else 0.0,
        "net_pnl": net_pnl,
        "max_drawdown": max_drawdown,
        "score": score,
    }


def optimize_strategy(
    candles: list[Candle],
    symbol: str,
    interval: str,
    strategy_name: str,
    store: TradingStore,
) -> dict[str, Any]:
    if len(candles) < 100:
        raise ValueError("Mindestens 100 abgeschlossene Kerzen für Training und Prüfzeitraum laden.")

    split = int(len(candles) * 0.70)
    best: tuple[float, dict[str, Any], dict[str, float]] | None = None
    for parameters in parameter_grid(strategy_name):
        warmup = max(int(parameters.get("slow_period", parameters.get("period", 20))) + 2, 25)
        training = backtest(candles, strategy_name, parameters, warmup, split)
        if training["trade_count"] < 2:
            continue
        if best is None or training["score"] > best[0]:
            best = (training["score"], parameters, training)

    if best is None:
        raise ValueError("Keine getestete Einstellung erzeugte mindestens zwei Trades im Trainingszeitraum.")

    training_score, parameters, training = best
    validation = backtest(candles, strategy_name, parameters, split, len(candles))
    saved_parameters = dict(parameters)
    saved_parameters["training_score"] = training_score
    saved_parameters["training_trades"] = int(training["trade_count"])
    store.save_learning_run(
        created_at=datetime.now(timezone.utc).isoformat(),
        symbol=symbol,
        interval=interval,
        strategy=strategy_name,
        parameters=saved_parameters,
        trade_count=int(validation["trade_count"]),
        win_rate=validation["win_rate"],
        net_pnl=validation["net_pnl"],
        max_drawdown=validation["max_drawdown"],
        score=validation["score"],
        sample_start=candles[split].timestamp.isoformat(),
        sample_end=candles[-1].timestamp.isoformat(),
    )
    return {
        "strategy": strategy_name,
        "parameters": parameters,
        "training": training,
        "validation": validation,
        "validation_start": candles[split].timestamp.isoformat(),
        "validation_end": candles[-1].timestamp.isoformat(),
    }

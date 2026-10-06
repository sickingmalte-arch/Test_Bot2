from __future__ import annotations

from math import sqrt
from typing import Any, Optional

from Automatisches_trading_system import Candle, Signal, SmaCrossoverStrategy


STRATEGY_NAMES = ("SMA-Crossover", "RSI-Reversion", "Bollinger-Reversion")


class RsiReversionStrategy:
    def __init__(self, period: int = 14, oversold: float = 30, overbought: float = 70) -> None:
        if period < 2 or not 0 < oversold < overbought < 100:
            raise ValueError("RSI-Periode oder Schwellen sind ungültig.")
        self.period = period
        self.oversold = oversold
        self.overbought = overbought
        self._closes: list[float] = []

    def _rsi(self, closes: list[float]) -> float:
        changes = [closes[index] - closes[index - 1] for index in range(1, len(closes))]
        gains = sum(max(change, 0.0) for change in changes) / self.period
        losses = sum(max(-change, 0.0) for change in changes) / self.period
        if losses == 0:
            return 100.0 if gains > 0 else 50.0
        return 100.0 - 100.0 / (1.0 + gains / losses)

    def on_candle(self, candle: Candle) -> Optional[Signal]:
        self._closes.append(candle.close)
        if len(self._closes) > self.period + 2:
            del self._closes[0]
        if len(self._closes) < self.period + 2:
            return None

        previous_rsi = self._rsi(self._closes[:-1])
        current_rsi = self._rsi(self._closes[1:])
        if previous_rsi < self.oversold <= current_rsi:
            return Signal.BUY
        if previous_rsi > self.overbought >= current_rsi:
            return Signal.SELL
        return None


class BollingerReversionStrategy:
    def __init__(self, period: int = 20, deviations: float = 2.0) -> None:
        if period < 2 or deviations <= 0:
            raise ValueError("Bollinger-Periode und Standardabweichung müssen positiv sein.")
        self.period = period
        self.deviations = deviations
        self._closes: list[float] = []

    def _bands(self, closes: list[float]) -> tuple[float, float]:
        mean = sum(closes) / self.period
        deviation = sqrt(sum((close - mean) ** 2 for close in closes) / self.period)
        return mean - self.deviations * deviation, mean + self.deviations * deviation

    def on_candle(self, candle: Candle) -> Optional[Signal]:
        self._closes.append(candle.close)
        if len(self._closes) > self.period + 1:
            del self._closes[0]
        if len(self._closes) < self.period + 1:
            return None

        previous_lower, previous_upper = self._bands(self._closes[:-1])
        current_lower, current_upper = self._bands(self._closes[1:])
        previous_close = self._closes[-2]
        current_close = self._closes[-1]
        if previous_close <= previous_lower and current_close > current_lower:
            return Signal.BUY
        if previous_close >= previous_upper and current_close < current_upper:
            return Signal.SELL
        return None


def create_strategy(name: str, parameters: Optional[dict[str, Any]] = None) -> Any:
    parameters = parameters or {}
    if name == "SMA-Crossover":
        return SmaCrossoverStrategy(
            fast_period=int(parameters.get("fast_period", 5)),
            slow_period=int(parameters.get("slow_period", 20)),
        )
    if name == "RSI-Reversion":
        return RsiReversionStrategy(
            period=int(parameters.get("period", 14)),
            oversold=float(parameters.get("oversold", 30)),
            overbought=float(parameters.get("overbought", 70)),
        )
    if name == "Bollinger-Reversion":
        return BollingerReversionStrategy(
            period=int(parameters.get("period", 20)),
            deviations=float(parameters.get("deviations", 2.0)),
        )
    raise ValueError(f"Unbekannte Strategie: {name}")


def parameter_grid(name: str) -> list[dict[str, Any]]:
    if name == "SMA-Crossover":
        return [
            {"fast_period": fast, "slow_period": slow}
            for fast in (5, 8, 10)
            for slow in (20, 30, 50)
            if fast < slow
        ]
    if name == "RSI-Reversion":
        return [
            {"period": period, "oversold": oversold, "overbought": overbought}
            for period in (7, 14, 21)
            for oversold, overbought in ((25, 65), (30, 70), (35, 75))
        ]
    if name == "Bollinger-Reversion":
        return [
            {"period": period, "deviations": deviations}
            for period in (14, 20, 30)
            for deviations in (1.5, 2.0, 2.5)
        ]
    raise ValueError(f"Unbekannte Strategie: {name}")

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path

from Automatisches_trading_system import Candle, Signal, SmaCrossoverStrategy, generate_demo_candles
from binance_testnet import BinanceTestnetClient, TestnetOrderService
from learning import optimize_strategy
from strategies import BollingerReversionStrategy, RsiReversionStrategy, create_strategy
from trading_store import TradingStore


class StrategyTests(unittest.TestCase):
    def candle(self, index: int, close: float) -> Candle:
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc) + timedelta(minutes=index)
        return Candle(timestamp, close, close, close, close)

    def test_sma_crossover_emits_buy_on_cross(self) -> None:
        strategy = SmaCrossoverStrategy(2, 3)
        signals = [strategy.on_candle(self.candle(index, close)) for index, close in enumerate((5, 4, 3, 2, 3, 4))]
        self.assertIn(Signal.BUY, signals)

    def test_rsi_reversion_emits_buy_after_recovery(self) -> None:
        strategy = RsiReversionStrategy(period=2, oversold=30, overbought=70)
        signals = [strategy.on_candle(self.candle(index, close)) for index, close in enumerate((4, 3, 2, 3))]
        self.assertEqual(signals[-1], Signal.BUY)

    def test_bollinger_reversion_emits_buy_after_reentry(self) -> None:
        strategy = BollingerReversionStrategy(period=3, deviations=1)
        signals = [strategy.on_candle(self.candle(index, close)) for index, close in enumerate((10, 10, 10, 5, 10))]
        self.assertEqual(signals[-1], Signal.BUY)

    def test_strategy_factory_creates_all_strategies(self) -> None:
        self.assertIsNotNone(create_strategy("SMA-Crossover"))
        self.assertIsNotNone(create_strategy("RSI-Reversion"))
        self.assertIsNotNone(create_strategy("Bollinger-Reversion"))


class PersistenceAndSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.store = TradingStore(str(Path(self.temp_dir.name) / "test.sqlite3"))
        self.candle = Candle(datetime(2026, 1, 1, tzinfo=timezone.utc), 100, 101, 99, 100)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_duplicate_signals_are_ignored(self) -> None:
        args = ("signal-1", self.candle.timestamp.isoformat(), "BTCUSDT", "5m", "SMA", "BUY", 100.0, "test")
        self.assertTrue(self.store.record_signal(*args))
        self.assertFalse(self.store.record_signal(*args))

    def test_order_and_fill_are_persisted_with_position(self) -> None:
        self.store.record_signal("signal-1", self.candle.timestamp.isoformat(), "BTCUSDT", "5m", "SMA", "BUY", 100.0, "test")
        self.assertTrue(self.store.create_order_intent("bot-order-1", "signal-1", self.candle.timestamp.isoformat(), "BTCUSDT", "BUY", "MARKET", 20.0))
        response = {"orderId": 123, "executedQty": "0.2", "cummulativeQuoteQty": "20", "status": "FILLED"}
        self.store.update_order("bot-order-1", "FILLED", response=response)
        self.store.record_fills("bot-order-1", "BTCUSDT", "BUY", self.candle.timestamp.isoformat(), [{"tradeId": 8, "price": "100", "qty": "0.2", "commission": "0.0002", "commissionAsset": "BTC"}], 123)
        self.store.update_position_from_order("BTCUSDT", "BUY", 0.2, 20.0, 0.02, 0.04, self.candle.timestamp.isoformat())
        self.assertEqual(len(self.store.recent_rows("orders")), 1)
        self.assertEqual(len(self.store.recent_rows("fills")), 1)
        self.assertAlmostEqual(self.store.bot_position_quantity("BTCUSDT"), 0.2)

        self.store.record_signal("signal-2", self.candle.timestamp.isoformat(), "BTCUSDT", "5m", "SMA", "SELL", 110.0, "test close")
        self.store.create_order_intent("bot-order-2", "signal-2", self.candle.timestamp.isoformat(), "BTCUSDT", "SELL", "MARKET", 0.2)
        self.store.update_order("bot-order-2", "FILLED", response={"orderId": 124, "executedQty": "0.2", "cummulativeQuoteQty": "22", "status": "FILLED"})
        self.store.record_fills("bot-order-2", "BTCUSDT", "SELL", self.candle.timestamp.isoformat(), [{"tradeId": 9, "price": "110", "qty": "0.2", "commission": "0.02", "commissionAsset": "USDT"}], 124)
        self.assertAlmostEqual(self.store.recent_rows("fills")[0]["realized_pnl"], 1.98)
        self.store.update_position_from_order("BTCUSDT", "SELL", 0.2, 22.0, 0.02, 0.04, self.candle.timestamp.isoformat())
        self.assertAlmostEqual(self.store.bot_position_quantity("BTCUSDT"), 0.0)

    def test_orders_are_blocked_without_testnet_credentials(self) -> None:
        client = BinanceTestnetClient(api_key="", api_secret="")
        service = TestnetOrderService(client, self.store)
        status = service.process_signal("BTCUSDT", "5m", "SMA-Crossover", self.candle, Signal.BUY, enabled=True)
        self.assertEqual(status, "BLOCKED_NO_TESTNET_KEYS")
        self.assertEqual(self.store.recent_rows("orders"), [])
        self.assertEqual(len(self.store.recent_rows("signals")), 1)

    def test_unknown_order_blocks_new_orders_until_reconciled(self) -> None:
        self.store.record_signal("signal-unknown", self.candle.timestamp.isoformat(), "BTCUSDT", "5m", "SMA", "BUY", 100.0, "test")
        self.store.create_order_intent("bot-unknown", "signal-unknown", self.candle.timestamp.isoformat(), "BTCUSDT", "BUY", "MARKET", 20.0)
        self.store.update_order("bot-unknown", "UNKNOWN", error="timeout")
        self.assertTrue(self.store.has_unresolved_order("BTCUSDT"))
        self.assertEqual(len(self.store.unresolved_orders("BTCUSDT")), 1)

        class FakeClient:
            def query_order(self, symbol: str, client_order_id: str) -> dict[str, object]:
                return {"orderId": 99, "status": "FILLED", "executedQty": "0.2", "cummulativeQuoteQty": "20"}

            def query_my_trades(self, symbol: str, order_id: int) -> list[dict[str, object]]:
                return [{"id": 7, "price": "100", "qty": "0.2", "quoteQty": "20", "commission": "0", "commissionAsset": "USDT", "time": 1767225600000}]

        service = TestnetOrderService(FakeClient(), self.store)
        self.assertEqual(service.reconcile_unresolved(), ["bot-unknown: FILLED"])
        self.assertFalse(self.store.has_unresolved_order("BTCUSDT"))
        self.assertAlmostEqual(self.store.bot_position_quantity("BTCUSDT"), 0.2)
        self.assertEqual(len(self.store.recent_rows("fills")), 1)

    def test_client_is_hardwired_to_spot_testnet(self) -> None:
        self.assertEqual(BinanceTestnetClient.BASE_URL, "https://testnet.binance.vision")
        self.assertNotIn("api.binance.com", BinanceTestnetClient.BASE_URL)

    def test_optimizer_saves_finite_validation_metrics(self) -> None:
        result = optimize_strategy(
            generate_demo_candles(500),
            "BTCUSDT",
            "5m",
            "SMA-Crossover",
            self.store,
        )
        self.assertGreaterEqual(result["training"]["trade_count"], 2)
        self.assertTrue(isfinite(result["validation"]["score"]))
        self.assertEqual(len(self.store.recent_rows("learning_runs")), 1)


if __name__ == "__main__":
    unittest.main()

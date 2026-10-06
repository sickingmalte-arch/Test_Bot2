from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from Automatisches_trading_system import Candle, Signal
from trading_store import TradingStore


class TestnetApiError(RuntimeError):
    def __init__(self, status_code: int, message: str, api_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.api_code = api_code


class TestnetTransportError(RuntimeError):
    pass


class BinanceTestnetClient:
    BASE_URL = "https://testnet.binance.vision"
    SYMBOLS = {"BTCUSDT", "ETHUSDT"}
    INTERVALS = {"1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "1d"}

    def __init__(self, api_key: Optional[str] = None, api_secret: Optional[str] = None) -> None:
        self.api_key = api_key if api_key is not None else os.getenv("BINANCE_TESTNET_API_KEY", "")
        self.api_secret = api_secret if api_secret is not None else os.getenv("BINANCE_TESTNET_API_SECRET", "")
        self._symbol_rules: dict[str, dict[str, Any]] = {}

    @property
    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _request(self, method: str, path: str, params: Optional[dict[str, Any]] = None, signed: bool = False) -> Any:
        values = dict(params or {})
        headers = {"User-Agent": "PaperTrading-Testnet/1.0"}
        if signed:
            if not self.has_credentials:
                raise RuntimeError("Binance-Testnet-Schlüssel fehlen in den Umgebungsvariablen.")
            values["recvWindow"] = 5000
            values["timestamp"] = int(time.time() * 1000)
            query = urlencode(values)
            signature = hmac.new(self.api_secret.encode("utf-8"), query.encode("utf-8"), hashlib.sha256).hexdigest()
            encoded = f"{query}&signature={signature}"
            headers["X-MBX-APIKEY"] = self.api_key
        else:
            encoded = urlencode(values)

        url = f"{self.BASE_URL}{path}"
        data = None
        if method == "GET":
            if encoded:
                url = f"{url}?{encoded}"
        else:
            data = encoded.encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"

        request = Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(request, timeout=10) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as error:
            body = error.read().decode("utf-8", errors="replace")
            body_data: dict[str, Any] = {}
            try:
                body_data = json.loads(body)
                message = str(body_data.get("msg", body_data))
            except json.JSONDecodeError:
                message = body[:300]
            api_code = int(body_data["code"]) if isinstance(body_data, dict) and "code" in body_data else None
            raise TestnetApiError(error.code, message, api_code) from error
        except (URLError, TimeoutError, json.JSONDecodeError) as error:
            raise TestnetTransportError(f"Binance-Testnet-Verbindung fehlgeschlagen: {error}") from error

        if isinstance(payload, dict) and payload.get("code", 0) not in (0, None):
            raise TestnetApiError(200, str(payload.get("msg", "Unbekannter Binance-API-Fehler")), int(payload["code"]))
        return payload

    def fetch_closed_candles(self, symbol: str, interval: str, limit: int = 200) -> list[Candle]:
        if symbol not in self.SYMBOLS or interval not in self.INTERVALS or not 1 <= limit <= 1000:
            raise ValueError("Symbol, Intervall oder Kerzenlimit ist nicht unterstützt.")
        rows = self._request(
            "GET",
            "/api/v3/klines",
            {"symbol": symbol, "interval": interval, "limit": limit},
        )
        if not isinstance(rows, list):
            raise RuntimeError("Unerwartete Kline-Antwort des Binance-Testnets.")
        now_ms = int(time.time() * 1000)
        candles = []
        for row in rows:
            if not isinstance(row, list) or len(row) < 7 or int(row[6]) >= now_ms:
                continue
            candles.append(
                Candle(
                    timestamp=datetime.fromtimestamp(int(row[0]) / 1000, timezone.utc),
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                )
            )
        if not candles:
            raise RuntimeError("Das Binance-Testnet lieferte keine abgeschlossenen Kerzen.")
        return candles

    def account_balances(self) -> dict[str, float]:
        account = self._request("GET", "/api/v3/account", signed=True)
        return {item["asset"]: float(item["free"]) for item in account.get("balances", [])}

    def query_order(self, symbol: str, client_order_id: str) -> dict[str, Any]:
        return self._request(
            "GET",
            "/api/v3/order",
            {"symbol": symbol, "origClientOrderId": client_order_id},
            signed=True,
        )

    def query_my_trades(self, symbol: str, order_id: int) -> list[dict[str, Any]]:
        return self._request(
            "GET",
            "/api/v3/myTrades",
            {"symbol": symbol, "orderId": order_id, "limit": 1000},
            signed=True,
        )

    def symbol_rules(self, symbol: str) -> dict[str, Any]:
        if symbol not in self._symbol_rules:
            info = self._request("GET", "/api/v3/exchangeInfo", {"symbol": symbol})
            symbols = info.get("symbols", [])
            if not symbols or symbols[0].get("status") != "TRADING":
                raise RuntimeError(f"{symbol} ist im Binance-Testnet nicht handelbar.")
            filters = {item["filterType"]: item for item in symbols[0].get("filters", [])}
            lot_filter = filters.get("LOT_SIZE", {})
            notional_filter = filters.get("NOTIONAL", filters.get("MIN_NOTIONAL", {}))
            self._symbol_rules[symbol] = {
                "step_size": Decimal(lot_filter.get("stepSize", "0.00000001")),
                "min_quantity": Decimal(lot_filter.get("minQty", "0")),
                "min_notional": Decimal(notional_filter.get("minNotional", "0")),
                "quote_precision": int(symbols[0].get("quotePrecision", 8)),
            }
        return self._symbol_rules[symbol]

    def submit_market_order(
        self,
        symbol: str,
        side: str,
        client_order_id: str,
        quantity: Optional[Decimal] = None,
        quote_order_quantity: Optional[Decimal] = None,
    ) -> dict[str, Any]:
        if side not in {"BUY", "SELL"}:
            raise ValueError("Orderseite muss BUY oder SELL sein.")
        params: dict[str, Any] = {
            "symbol": symbol,
            "side": side,
            "type": "MARKET",
            "newClientOrderId": client_order_id,
            "newOrderRespType": "FULL",
        }
        if side == "BUY" and quote_order_quantity is not None:
            params["quoteOrderQty"] = format(quote_order_quantity, "f")
        elif side == "SELL" and quantity is not None:
            params["quantity"] = format(quantity, "f")
        else:
            raise ValueError("Ordermenge fehlt oder passt nicht zur Orderseite.")
        return self._request("POST", "/api/v3/order", params, signed=True)


class TestnetOrderService:
    def __init__(self, client: BinanceTestnetClient, store: TradingStore) -> None:
        self.client = client
        self.store = store

    def process_signal(
        self,
        symbol: str,
        interval: str,
        strategy: str,
        candle: Candle,
        signal: Signal,
        enabled: bool,
        max_quote_order: float = 20.0,
        risk_per_trade: float = 0.01,
        stop_loss_fraction: float = 0.02,
        take_profit_fraction: float = 0.04,
        max_position_fraction: float = 0.10,
        reason: Optional[str] = None,
    ) -> str:
        side = "BUY" if signal is Signal.BUY else "SELL"
        candle_time = candle.timestamp.isoformat()
        signal_key = hashlib.sha256(
            f"{symbol}|{interval}|{strategy}|{candle_time}|{side}".encode("utf-8")
        ).hexdigest()
        inserted = self.store.record_signal(
            signal_key,
            candle_time,
            symbol,
            interval,
            strategy,
            side,
            candle.close,
            reason or f"{strategy} {signal.value}",
        )
        if not inserted:
            return "DUPLICATE_SIGNAL"
        if not enabled:
            return "SIGNAL_ONLY"
        if not self.client.has_credentials:
            return "BLOCKED_NO_TESTNET_KEYS"
        if self.store.has_unresolved_order(symbol):
            return "BLOCKED_UNRESOLVED_ORDER"

        try:
            balances = self.client.account_balances()
            rules = self.client.symbol_rules(symbol)
            quote_quantity: Optional[Decimal] = None
            quantity: Optional[Decimal] = None
            if side == "BUY":
                if self.store.bot_position_quantity(symbol) > 0:
                    return "BLOCKED_POSITION_ALREADY_OPEN"
                quote_free = Decimal(str(balances.get("USDT", 0)))
                balance_risk_cap = quote_free * Decimal(str(risk_per_trade / stop_loss_fraction))
                balance_exposure_cap = quote_free * Decimal(str(max_position_fraction))
                amount = min(Decimal(str(max_quote_order)), balance_risk_cap, balance_exposure_cap)
                quantum = Decimal(1).scaleb(-rules["quote_precision"])
                quote_quantity = amount.quantize(quantum, rounding=ROUND_DOWN)
                if quote_quantity < rules["min_notional"]:
                    return "BLOCKED_INSUFFICIENT_USDT"
            else:
                base_asset = symbol.removesuffix("USDT")
                bot_quantity = Decimal(str(self.store.bot_position_quantity(symbol)))
                free_quantity = Decimal(str(balances.get(base_asset, 0)))
                quantity = min(bot_quantity, free_quantity)
                quantity = (quantity / rules["step_size"]).to_integral_value(rounding=ROUND_DOWN) * rules["step_size"]
                if quantity < rules["min_quantity"] or quantity * Decimal(str(candle.close)) < rules["min_notional"]:
                    return "BLOCKED_NO_BOT_POSITION"

            client_order_id = "bot_" + signal_key[:28]
            if not self.store.create_order_intent(
                client_order_id,
                signal_key,
                datetime.now(timezone.utc).isoformat(),
                symbol,
                side,
                "MARKET",
                float(quote_quantity if quote_quantity is not None else quantity),
            ):
                return "DUPLICATE_ORDER"

            try:
                response = self.client.submit_market_order(
                    symbol,
                    side,
                    client_order_id,
                    quantity=quantity,
                    quote_order_quantity=quote_quantity,
                )
            except TestnetTransportError as error:
                self.store.update_order(client_order_id, "UNKNOWN", error=str(error))
                return "UNKNOWN_CHECK_BEFORE_RETRY"
            except TestnetApiError as error:
                status = "UNKNOWN" if error.status_code >= 500 else "REJECTED"
                self.store.update_order(client_order_id, status, error=str(error))
                return f"{status}: {error}"

            status = str(response.get("status", "UNKNOWN"))
            self.store.update_order(client_order_id, status, response=response)
            self.store.record_fills(
                client_order_id,
                symbol,
                side,
                datetime.now(timezone.utc).isoformat(),
                response.get("fills", []),
                response.get("orderId"),
            )
            executed_quantity = float(response.get("executedQty", 0) or 0)
            quote_quantity = float(response.get("cummulativeQuoteQty", 0) or 0)
            base_asset = symbol.removesuffix("USDT")
            for fill in response.get("fills", []):
                commission = float(fill.get("commission", 0) or 0)
                commission_asset = fill.get("commissionAsset")
                if side == "BUY" and commission_asset == base_asset:
                    executed_quantity -= commission
                elif side == "BUY" and commission_asset == "USDT":
                    quote_quantity += commission
                elif side == "SELL" and commission_asset == base_asset:
                    executed_quantity += commission
            self.store.update_position_from_order(
                symbol=symbol,
                side=side,
                executed_quantity=max(0.0, executed_quantity),
                quote_quantity=quote_quantity,
                stop_loss_fraction=stop_loss_fraction,
                take_profit_fraction=take_profit_fraction,
                updated_at=datetime.now(timezone.utc).isoformat(),
            )
            return status
        except (RuntimeError, ValueError, KeyError) as error:
            return f"BLOCKED: {error}"

    def reconcile_unresolved(
        self,
        symbol: Optional[str] = None,
        stop_loss_fraction: float = 0.02,
        take_profit_fraction: float = 0.04,
    ) -> list[str]:
        results = []
        for old_order in self.store.unresolved_orders(symbol):
            client_order_id = old_order["client_order_id"]
            try:
                response = self.client.query_order(old_order["symbol"], client_order_id)
            except TestnetApiError as error:
                if error.api_code == -2013:
                    self.store.update_order(client_order_id, "NOT_FOUND", error=str(error))
                    results.append(f"{client_order_id}: NOT_FOUND")
                else:
                    results.append(f"{client_order_id}: ABGLEICH FEHLER: {error}")
                continue
            except RuntimeError as error:
                results.append(f"{client_order_id}: ABGLEICH FEHLER: {error}")
                continue

            previous_quantity = float(old_order["executed_quantity"])
            previous_quote = float(old_order["quote_quantity"])
            executed_quantity = float(response.get("executedQty", 0) or 0)
            quote_quantity = float(response.get("cummulativeQuoteQty", 0) or 0)
            self.store.update_order(client_order_id, str(response.get("status", "UNKNOWN")), response=response)

            delta_quantity = max(0.0, executed_quantity - previous_quantity)
            delta_quote = max(0.0, quote_quantity - previous_quote)
            if delta_quantity > 0:
                order_id = response.get("orderId")
                if order_id is not None:
                    try:
                        fills = self.client.query_my_trades(old_order["symbol"], int(order_id))
                        normalized_fills = [{**fill, "tradeId": fill.get("id")} for fill in fills]
                        self.store.record_fills(
                            client_order_id,
                            old_order["symbol"],
                            old_order["side"],
                            datetime.now(timezone.utc).isoformat(),
                            normalized_fills,
                            order_id,
                        )
                    except RuntimeError as error:
                        results.append(f"{client_order_id}: Ausführungen noch nicht abgeglichen: {error}")
                self.store.update_position_from_order(
                    symbol=old_order["symbol"],
                    side=old_order["side"],
                    executed_quantity=delta_quantity,
                    quote_quantity=delta_quote,
                    stop_loss_fraction=stop_loss_fraction,
                    take_profit_fraction=take_profit_fraction,
                    updated_at=datetime.now(timezone.utc).isoformat(),
                )
            results.append(f"{client_order_id}: {response.get('status', 'UNKNOWN')}")
        return results

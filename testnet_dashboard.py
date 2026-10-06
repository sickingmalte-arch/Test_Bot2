from __future__ import annotations

import os
from datetime import datetime, timezone

import streamlit as st

from Automatisches_trading_system import Signal
from binance_testnet import BinanceTestnetClient, TestnetOrderService
from learning import optimize_strategy
from strategies import STRATEGY_NAMES, create_strategy
from trading_store import TradingStore


def main() -> None:
    st.set_page_config(page_title="Binance Testnet Trading", layout="wide")
    st.title("Binance Spot Testnet")
    st.warning(
        "Ausschließlich Binance-Testnet mit virtuellem Guthaben. Der Client ist fest auf "
        "testnet.binance.vision begrenzt und sendet keine Echtgeld-Orders."
    )

    with st.sidebar:
        st.header("Markt und Strategie")
        symbol = st.selectbox("Testnet-Handelspaar", ["BTCUSDT", "ETHUSDT"])
        interval = st.selectbox("Kerzenintervall", ["1m", "5m", "15m", "1h", "4h", "1d"], index=1)
        strategy_name = st.selectbox("Strategie", STRATEGY_NAMES)
        risk_percent = st.number_input("Max. Risiko pro Testtrade (%)", min_value=0.1, max_value=1.0, value=0.5, step=0.1)
        max_quote_order = st.number_input("Max. Kaufwert (USDT)", min_value=5.0, max_value=100.0, value=20.0, step=5.0)
        stop_loss_percent = st.number_input("Stop-Loss (%)", min_value=0.5, max_value=10.0, value=2.0, step=0.5)
        take_profit_percent = st.number_input("Take-Profit (%)", min_value=0.5, max_value=20.0, value=4.0, step=0.5)
        refresh_seconds = st.selectbox("Aktualisierung (Sekunden)", [5, 10, 30], index=1)
        execute_testnet_orders = st.toggle("Testnet-Orders aktivieren", value=False)
        st.caption("Erfordert lokale BINANCE_TESTNET_API_KEY- und BINANCE_TESTNET_API_SECRET-Variablen.")

        if strategy_name == "SMA-Crossover":
            active_parameters = {
                "fast_period": st.number_input("SMA kurz", min_value=2, max_value=30, value=5),
                "slow_period": st.number_input("SMA lang", min_value=5, max_value=100, value=20),
            }
            if active_parameters["fast_period"] >= active_parameters["slow_period"]:
                st.error("Der lange SMA muss größer als der kurze SMA sein.")
                st.stop()
        elif strategy_name == "RSI-Reversion":
            active_parameters = {
                "period": st.number_input("RSI-Periode", min_value=2, max_value=50, value=14),
                "oversold": st.number_input("RSI überverkauft", min_value=5, max_value=45, value=30),
                "overbought": st.number_input("RSI überkauft", min_value=55, max_value=95, value=70),
            }
            if active_parameters["oversold"] >= active_parameters["overbought"]:
                st.error("Die RSI-Überverkauft-Schwelle muss unter der Überkauft-Schwelle liegen.")
                st.stop()
        else:
            active_parameters = {
                "period": st.number_input("Bollinger-Periode", min_value=2, max_value=50, value=20),
                "deviations": st.number_input("Band-Abweichungen", min_value=0.5, max_value=4.0, value=2.0, step=0.1),
            }

    client = BinanceTestnetClient()
    store = TradingStore(os.getenv("TRADING_DB_PATH", "trades.sqlite3"))
    order_service = TestnetOrderService(client, store)
    strategy_key = (symbol, interval, strategy_name, tuple(sorted(active_parameters.items())))
    strategy_id = f"{strategy_name}:{active_parameters}"

    if st.session_state.get("strategy_key") != strategy_key:
        st.session_state.strategy_key = strategy_key
        st.session_state.strategy = create_strategy(strategy_name, active_parameters)
        st.session_state.warmed_key = None
        st.session_state.market_candles = []
        st.session_state.last_event = "Noch kein Signal verarbeitet"

    if execute_testnet_orders and not client.has_credentials:
        st.error("Testnet-Orders gesperrt: API-Schlüssel fehlen. Echte Schlüssel nicht in GitHub eintragen.")
    elif client.has_credentials:
        st.sidebar.success("Testnet-Schlüssel erkannt; Schlüsselwerte werden nicht angezeigt.")
    else:
        st.sidebar.info("Ohne Schlüssel läuft das Dashboard nur lesend; Signale werden trotzdem protokolliert.")

    @st.fragment(run_every=f"{refresh_seconds}s")
    def live_panel() -> None:
        try:
            candles = client.fetch_closed_candles(symbol, interval, limit=200)
        except (RuntimeError, ValueError) as error:
            st.error(f"Binance-Testnet-Marktdaten konnten nicht geladen werden: {error}")
            return

        strategy = st.session_state.strategy
        checkpoint = store.get_checkpoint(symbol, interval, strategy_id)
        checkpoint_time = datetime.fromisoformat(checkpoint) if checkpoint else None
        warmed_key = st.session_state.warmed_key
        reinitialized = warmed_key != strategy_key

        if reinitialized:
            st.session_state.strategy = create_strategy(strategy_name, active_parameters)
            strategy = st.session_state.strategy
            if checkpoint_time is None or checkpoint_time < candles[0].timestamp:
                for candle in candles:
                    strategy.on_candle(candle)
                store.set_checkpoint(symbol, interval, strategy_id, candles[-1].timestamp.isoformat())
                checkpoint_time = candles[-1].timestamp
                st.session_state.last_event = "Historie aufgewärmt; warte auf die nächste abgeschlossene Kerze."
            else:
                for candle in candles:
                    if candle.timestamp <= checkpoint_time:
                        strategy.on_candle(candle)
            st.session_state.warmed_key = strategy_key

        fresh_candles = [candle for candle in candles if checkpoint_time is not None and candle.timestamp > checkpoint_time]
        for candle in fresh_candles:
            strategy_signal = strategy.on_candle(candle)
            position = store.get_position(symbol)
            exit_reason = None
            if position and candle.low <= position["stop_loss"]:
                signal = Signal.SELL
                exit_reason = "Stop-Loss ausgelöst"
            elif position and candle.high >= position["take_profit"]:
                signal = Signal.SELL
                exit_reason = "Take-Profit ausgelöst"
            else:
                signal = strategy_signal
            if signal is not None:
                allow_order = execute_testnet_orders and (
                    exit_reason is not None or candle.timestamp == candles[-1].timestamp
                )
                status = order_service.process_signal(
                    symbol=symbol,
                    interval=interval,
                    strategy="RISK_EXIT" if exit_reason else strategy_id,
                    candle=candle,
                    signal=signal,
                    enabled=allow_order,
                    max_quote_order=float(max_quote_order),
                    risk_per_trade=float(risk_percent) / 100,
                    stop_loss_fraction=float(stop_loss_percent) / 100,
                    take_profit_fraction=float(take_profit_percent) / 100,
                    reason=exit_reason,
                )
                st.session_state.last_event = f"{candle.timestamp.isoformat()} | {signal.value} | {status}"
            store.set_checkpoint(symbol, interval, strategy_id, candle.timestamp.isoformat())

        st.session_state.market_candles = candles[-200:]
        latest = candles[-1]
        st.caption(
            f"Quelle: Binance Spot Testnet | Letzte abgeschlossene Kerze: "
            f"{latest.timestamp.strftime('%Y-%m-%d %H:%M:%S UTC')} | "
            f"Abruf: {datetime.now(timezone.utc).strftime('%H:%M:%S UTC')}"
        )

        metrics = st.columns(4)
        metrics[0].metric(f"{symbol} letzter Kurs", f"{latest.close:,.4f} USDT")
        metrics[1].metric("Datenstatus", "Verbunden")
        metrics[2].metric("Testnet-Ordermodus", "AKTIV" if execute_testnet_orders and client.has_credentials else "AUS")
        metrics[3].metric("Letztes Ereignis", st.session_state.last_event)

        recorded_fills = store.recent_rows("fills", 1000)
        sell_fills = [fill for fill in recorded_fills if fill["side"] == "SELL" and fill["realized_pnl"] is not None]
        realized_pnl = sum(fill["realized_pnl"] for fill in sell_fills)
        results = st.columns(3)
        results[0].metric("Realisierter Testnet-P/L", f"{realized_pnl:+,.4f} USDT")
        results[1].metric("Ausgewertete Verkaufs-Fills", len(sell_fills))
        results[2].metric("Positive Verkaufs-Fills", sum(fill["realized_pnl"] > 0 for fill in sell_fills))

        st.subheader("Abgeschlossene Kerzen")
        st.line_chart({"Close (USDT)": [candle.close for candle in st.session_state.market_candles]})

        if client.has_credentials:
            try:
                balances = client.account_balances()
                st.metric("Testnet-USDT verfügbar", f"{balances.get('USDT', 0.0):,.2f} USDT")
            except RuntimeError as error:
                st.warning(f"Testnet-Kontoabfrage fehlgeschlagen: {error}")

        position = store.get_position(symbol)
        if position:
            st.info(
                f"Bot-Testnet-Position: {position['quantity']:.8f} {symbol.removesuffix('USDT')} | "
                f"Einstieg {position['average_entry']:.4f} | Stop {position['stop_loss']:.4f} | "
                f"Ziel {position['take_profit']:.4f} USDT"
            )
            st.caption("Stop-Loss/Take-Profit werden nach abgeschlossenen Kerzen geprüft, nicht als Börsen-Stop-Order hinterlegt.")

        left, right = st.columns(2)
        with left:
            st.subheader("Letzte Testnet-Orders")
            orders = store.recent_rows("orders", 20)
            if orders:
                st.dataframe(orders, hide_index=True, use_container_width=True)
            else:
                st.write("Noch keine Testnet-Orders.")
        with right:
            st.subheader("Ausführungen (Fills)")
            fills = store.recent_rows("fills", 20)
            if fills:
                st.dataframe(fills, hide_index=True, use_container_width=True)
            else:
                st.write("Noch keine Ausführungen gespeichert.")

        unresolved = store.unresolved_orders(symbol)
        if unresolved:
            st.warning("Mindestens eine Order hat einen unklaren oder offenen Status; weitere Orders für dieses Paar sind gesperrt.")
            st.dataframe(unresolved, hide_index=True, use_container_width=True)
            if client.has_credentials and st.button("Ausstehende Testnet-Orders abgleichen"):
                results = order_service.reconcile_unresolved(
                    symbol,
                    stop_loss_fraction=float(stop_loss_percent) / 100,
                    take_profit_fraction=float(take_profit_percent) / 100,
                )
                for result in results:
                    st.write(result)

        with st.expander("Signale und Audit-Protokoll"):
            signals = store.recent_rows("signals", 50)
            if signals:
                st.dataframe(signals, hide_index=True, use_container_width=True)
            else:
                st.write("Noch keine Signale.")

    live_panel()

    st.divider()
    st.subheader("Strategie-Auswertung / Lernlauf")
    st.caption(
        "Parameter werden auf historischen Testnet-Kerzen verglichen. Die Auswertung ändert "
        "niemals automatisch die aktive Strategie oder Orderparameter."
    )
    if st.button("Parameter im Backtest vergleichen"):
        try:
            candles = client.fetch_closed_candles(symbol, interval, limit=200)
            result = optimize_strategy(candles, symbol, interval, strategy_name, store)
            st.session_state.recommendation = result
        except (RuntimeError, ValueError) as error:
            st.error(f"Optimierung fehlgeschlagen: {error}")

    recommendation = st.session_state.get("recommendation")
    if recommendation and recommendation["strategy"] == strategy_name:
        validation = recommendation["validation"]
        st.write(f"Vorschlag (manuell übernehmen): `{recommendation['parameters']}`")
        stats = st.columns(4)
        stats[0].metric("Prüfzeitraum-Trades", int(validation["trade_count"]))
        stats[1].metric("Trefferquote", f"{validation['win_rate']:.1%}")
        stats[2].metric("Backtest-P/L", f"{validation['net_pnl']:+,.2f} USDT")
        stats[3].metric("Max. Drawdown", f"{validation['max_drawdown']:.1%}")
        st.info("Das ist eine historische Simulation, keine Gewinnprognose. Einstellungen werden nicht automatisch aktiviert.")

    learning_runs = store.recent_rows("learning_runs", 20)
    if learning_runs:
        with st.expander("Gespeicherte Lernläufe"):
            st.dataframe(learning_runs, hide_index=True, use_container_width=True)

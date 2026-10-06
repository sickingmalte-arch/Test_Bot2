# Automatisches Trading-System

## Binance Spot Testnet starten

Die Anwendung ist ausschließlich für das Binance-Spot-Testnet programmiert. Sie kann keine Produktionsorders an `api.binance.com` senden. Das Testnet verwendet virtuelles Guthaben; Orders sind trotzdem echte API-Aufrufe an die isolierte Testumgebung.

1. Erstelle API-Schlüssel ausschließlich im Binance Spot Testnet unter `https://testnet.binance.vision/`.
2. Öffne PowerShell im Projektordner und installiere die Abhängigkeiten:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

3. Setze die Testnet-Schlüssel nur für das aktuelle PowerShell-Fenster und starte das Dashboard:

```powershell
$env:BINANCE_TESTNET_API_KEY = "DEIN_TESTNET_API_KEY"
$env:BINANCE_TESTNET_API_SECRET = "DEIN_TESTNET_API_SECRET"
python -m streamlit run dashboard.py
```

Das Dashboard öffnet sich üblicherweise unter `http://localhost:8501`. Es unterstützt BTC/USDT und ETH/USDT. Testnet-Orders sind standardmäßig ausgeschaltet und müssen im Dashboard ausdrücklich aktiviert werden. Ohne Schlüssel können öffentliche Testnet-Kerzen gelesen und Strategien ausgewertet werden.

## Strategien und Protokoll

Verfügbar sind SMA-Crossover, RSI-Reversion und Bollinger-Reversion. Pro Markt ist jeweils eine Strategie ausgewählt. Stop-Loss und Take-Profit werden in der Anwendung anhand abgeschlossener Kerzen überwacht; das sind keine an der Börse liegenden garantierten Stop-Orders.

Signale, Order-Anfragen, Binance-Antworten, Fills, Positionen und Parameter-Lernläufe werden lokal in `trades.sqlite3` gespeichert. Die Datenbank enthält keine API-Schlüssel und ist in `.gitignore` ausgeschlossen. Der Optimierer vergleicht Parameter auf historischen Kerzen mit getrenntem Prüfzeitraum. Ergebnisse sind Empfehlungen und werden nie automatisch aktiviert.

API-Schlüssel dürfen nicht in GitHub, den Quellcode oder Screenshots hochgeladen werden. Das Dashboard mit Testnet-Zugangsdaten nur lokal betreiben, nicht öffentlich bereitstellen. Testnet-Ausführungen simulieren weder echte Liquidität noch reale Orderausführung.

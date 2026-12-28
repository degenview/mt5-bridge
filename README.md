# DegenView MT5 bridge

Sends the candles of a MetaTrader 5 terminal to [DegenView](https://github.com/degenview/degenview),
where they are charted like any market: as `CUSTOM:EURUSD`, `CUSTOM:XAUUSD` and so on, on charts, in
watchlists, in Pine scripts, alerts and replay.

**macOS and Linux: [download the Expert Advisor](mql5/DegenViewBridge.mq5)**, then
[set it up](#expert-advisor). Releases after v0.2.0 also carry it, with its SHA-256.\
**Windows: [download the app](https://github.com/degenview/mt5-bridge/releases/latest)**.

[User guide](https://docs.degenview.app/markets/metatrader) ·
[DegenView](https://degenview.app)

![The bridge's window while it is sending: Live, three symbols, with Stop](docs/images/live.png)

MetaTrader 5 has no public market-data API, so the data has to leave the terminal itself. Three ways
do it, all using DegenView's push API (Settings ▸ Data Sources ▸ Add a push source):

| | Expert Advisor | Windows app | Python script |
| --- | --- | --- | --- |
| File | `DegenViewBridge.mq5` | `DegenViewMT5Bridge.exe` | `python/degenview_mt5.py` |
| System | macOS, Linux, Windows | Windows | Windows |
| Needs | Nothing but the terminal | Nothing to install | Python 3.10+ and `pip install MetaTrader5` |
| Runs | Inside the terminal, on one chart | In its own small window | Beside it, in a console |
| Good for | macOS and Linux; staying in the terminal | Most Windows users | Several terminals, headless, scripting |

All do the same: register each symbol in DegenView, send the history the first time, then keep the
forming bar current. Send M1 and DegenView builds every longer timeframe from it.

## Expert Advisor

The way to do it on macOS and Linux; it works on Windows too. Download `DegenViewBridge.mq5` from
this repository ([`mql5/`](mql5/DegenViewBridge.mq5)) or from a
[release](https://github.com/degenview/mt5-bridge/releases) after v0.2.0. It comes as source, which
MetaEditor compiles on your computer.

1. In DegenView, open Settings ▸ Data Sources ▸ Add a source ▸ Add MetaTrader 5… and copy the token.
2. In MetaTrader: **File ▸ Open Data Folder**, copy `DegenViewBridge.mq5` into `MQL5\Experts`.
3. Open it in MetaEditor (F4) and compile (F7).
4. **Tools ▸ Options ▸ Expert Advisors ▸ Allow WebRequest for listed URL**: add
   `http://127.0.0.1:8766` (the push source's address).
5. Drag **DegenViewBridge** onto any chart. In its inputs paste the token and set the server clock
   (`InpStandardHours` and `InpDaylight`: `ny-close` is 2 and US, `eu` is 2 and EU, `utc` is 0 and None).
6. The chart shows how many symbols are being sent. Leave the chart open.

By default it sends every symbol in **Market Watch**; `InpSymbols` names some instead.

## Windows app

The easiest way. No Python, no files to copy into MetaTrader, no URL to allow in its options.

1. In DegenView, open Settings ▸ Data Sources ▸ Add a source ▸ Add MetaTrader 5… and copy the token.
2. Start MetaTrader 5 and log in to your account (a demo account works).
3. Run `DegenViewMT5Bridge.exe` (from the
   [latest release](https://github.com/degenview/mt5-bridge/releases/latest)), paste the token on
   its Settings page and press Start.

![The Settings page: push token, broker clock, the chosen symbols, History bars and the advanced fields](docs/images/settings.png)

Under **Symbols**, **Browse…** lists every symbol the terminal knows, grouped (Forex, Commodities,
Crypto, Indices, Stocks and so on) and searchable by name or description: tick the ones to send, or
a whole group of what the search shows. With none ticked, everything in MetaTrader's Market Watch is
sent. It works while the bridge runs, which then starts again with the new choice. Names with spaces
in them (`US 30`, `Volatility 75 Index`) are kept whole; a name MetaTrader does not list can be typed
into the search and added.

![The symbol picker, searching for eur, with three forex pairs ticked](docs/images/symbols.png)

The window shows what the bridge is doing (connecting, sending history, live, waiting for DegenView,
or why it stopped) and what you need to do, such as raising MetaTrader's Max bars in chart; its
Activity page keeps the log. It reads the clock from a live price when the market is open ("Detect
automatically"). Settings save as you type and a log (`bridge.log`) is written, both in
`%APPDATA%\DegenViewMT5Bridge`; with a token saved, it starts sending when you open it. Windows may
warn that the app is from an unknown publisher: it is not code-signed.

Leave the *MetaTrader* field (Settings ▸ Advanced) empty unless you run several terminals: naming the
path of a terminal that is already running made MetaTrader's API time out in testing.

## Status

The Windows app and the Expert Advisor were run in MetaTrader 5 (Windows) against a MetaQuotes demo
account and a stand-in for DegenView's push API. Not yet tried: a real broker account, live ticks
while the market is open, and the current builds against DegenView itself. On macOS the Expert
Advisor compiled and ran, but DegenView needs the fix for
[degenview#1867](https://github.com/degenview/degenview/issues/1867) to accept its requests. Linux
has not been tried. `python -m unittest
discover -s python/tests` covers the bridge with a scripted terminal.

Releases: pushing a `v*` tag builds the exe and drafts a GitHub release with it and the Expert
Advisor's source, each with its SHA-256.

## Requirements

- **DegenView and MetaTrader 5 on the same computer.** The push API listens on `127.0.0.1` only, and
  only while DegenView is open. The Python package for MetaTrader 5 exists for Windows only, so
  macOS and Linux use the Expert Advisor.
- A push source in DegenView with **"add and describe symbols"** switched on, and its token (shown once).
- A terminal that is logged in to an account.

## Tell it what your broker's clock is

MetaTrader stamps every bar with the **broker's server time, as if it were UTC**. Nothing in the
terminal says what that clock is, so you say it, and a wrong answer shifts every bar by hours. Most
forex brokers keep GMT+2 in winter and GMT+3 in summer, switching on the **US** dates (so a New York
close is midnight): that is `ny-close`.

| Rule | Server clock |
| --- | --- |
| `ny-close` | GMT+2, GMT+3 while the US is on daylight saving time |
| `eu` | GMT+2, GMT+3 while Europe is (EET/EEST) |
| `utc` | UTC |
| `us:+N`, `eu:+N` | GMT+N, one hour more on US or European daylight saving |
| `+N`, `-N` | GMT+N all year (`+5.5` works) |

To find yours: with the market open, compare a chart's newest bar with a clock set to UTC. The bridge
also compares the newest tick with your computer's clock when it starts and warns when they disagree
(a closed market looks like a different clock, so it only warns). Ask your broker if unsure.

## Python script

```
pip install MetaTrader5
set DEGENVIEW_TOKEN=dvpush_...
python python\degenview_mt5.py --server-time ny-close --symbols EURUSD,XAUUSD
```

`--server-time auto` reads the clock from a live price while the market is open (it fits ny-close and eu together for most of the year and takes ny-close). `--server-time` has no default on purpose. Without `--symbols` it sends the Market Watch. `--once` sends
what is missing and stops; `--token-file` reads the token from a file; `--help` lists the rest.

## What you get

- **Names.** A broker name becomes a DegenView code: letters, digits and `_`, upper case, up to 32.
  `EURUSD.r` is `EURUSD_R`, `#AAPL` is `AAPL`. A code is identity (saved charts and alerts keep it), so
  give your own where you want to (`--map XAUUSD.r=GOLD`, or `InpMap`), and `--prefix MT5_` keeps the
  terminal's symbols apart from other `CUSTOM:` ones.
- **History.** Every bar the terminal has, newest first; a later run sends what is new and any older
  bars the terminal has gained. **Set Max bars in chart to Unlimited** (Tools ▸ Options ▸ Charts),
  then restart MetaTrader and the bridge: the default, 100,000, is about 70 days of M1 on forex. All
  of a broker's M1 history can be millions of bars and hundreds of megabytes a symbol; to send less,
  pick a number under **History bars** in the window (`--history-bars`, `InpHistoryBars`), or choose fewer symbols.
- **Volume.** Tick volume (the number of price changes), which is all forex has. Stocks and futures
  can send real volume (`--volume real`, `InpVolume`).
- **Calendar.** Symbols under `Forex` in the terminal's tree use DegenView's forex week; the rest are
  around the clock, so a daily candle is cut at the series' time zone.
- **Never traded.** DegenView never trades on these series, and neither program uses a trading function.
- **DegenView closed.** Both keep trying and send what was missed when it opens: repeats change nothing.
- **Prices are the broker's** (CFD prices, their spread), not an exchange's.

## Development

```
python -m unittest discover -s python/tests -v
```

The tests run the bridge against a stand-in for the push API and a scripted terminal, so they need
neither MetaTrader nor DegenView. The server-time rules in `mql5/DegenViewBridge.mq5` and
`python/degenview_mt5.py` are written twice and must agree.

## License

GPL-3.0-only, as DegenView.

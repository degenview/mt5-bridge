//+------------------------------------------------------------------+
//| DegenViewBridge.mq5                                              |
//| Sends this terminal's candles to DegenView's push API.           |
//| GPL-3.0-only. https://github.com/degenview/mt5-bridge            |
//+------------------------------------------------------------------+
#property copyright "DegenView"
#property link      "https://github.com/degenview/mt5-bridge"
#property version   "1.00"
#property description "Sends candles to a DegenView push source on this computer, where they are"
#property description "charted as CUSTOM:<NAME> symbols. Uses no trading functions."
#property description "Allow the URL under Tools > Options > Expert Advisors > Allow WebRequest."

//--- how the broker's server clock relates to UTC
enum ENUM_DAYLIGHT
  {
   DAYLIGHT_US   = 0,  // US daylight saving (a "New York close" server)
   DAYLIGHT_EU   = 1,  // European daylight saving (EET/EEST)
   DAYLIGHT_NONE = 2   // None (a fixed offset)
  };

enum ENUM_VOLUME_KIND
  {
   BRIDGE_VOLUME_TICK = 0,    // Tick volume (forex has no other)
   BRIDGE_VOLUME_REAL = 1     // Real volume (stocks, futures)
  };

input string          InpUrl           = "http://127.0.0.1:8766"; // DegenView push source address
input string          InpToken         = "";                      // Push token (dvpush_...)
input double          InpStandardHours = 2.0;   // Server clock: hours ahead of UTC outside daylight saving
input ENUM_DAYLIGHT   InpDaylight      = DAYLIGHT_US; // Server clock: which daylight saving it follows
input string          InpSymbols       = "";    // Symbols, comma separated (empty: Market Watch)
input ENUM_TIMEFRAMES InpTimeframe     = PERIOD_M1; // Candle length to send
input int             InpHistoryBars   = 0;     // Most bars of history a symbol (0: all there is)
input ENUM_VOLUME_KIND InpVolume       = BRIDGE_VOLUME_TICK; // Volume to send
input string          InpPrefix        = "";    // Put in front of every code, e.g. MT5_
input string          InpMap           = "";    // Own names: XAUUSD.r=GOLD,US30.cash=DOW
input int             InpPollMs        = 1000;  // Milliseconds between polls

//--- limits and constants
#define BATCH_BARS    1000   // bars a request: the API takes 10,000, and a long text is slow to build
#define TICK_BUDGET_MS 400   // the most one timer event spends sending history
#define HISTORY_PAGE  50000  // bars read from the terminal at a time
#define OLDER_WAIT_MS 2000   // given to the terminal to fetch older bars before there are none
#define UNLIMITED_BARS 100000000   // what "Max bars in chart: Unlimited" reads as
#define OVERLAP_BARS  3      // bars re-sent behind DegenView's newest, to finish a half-finished one
#define REQUEST_MS    15000
#define MAX_RETRY_MS  30000

//--- one series
struct Series
  {
   string   broker;      // the broker's symbol name
   string   code;        // the DegenView code
   bool     synced;
   bool     failed;      // DegenView refused it: not tried again until the EA is attached again
   bool     have_sent;
   MqlRates last_sent;   // the newest bar DegenView holds, as sent
  };

Series g_series[];
MqlRates g_pending[];      // the bars being sent, oldest first
int    g_pending_at   = 0; // how many of g_pending are sent
int    g_pending_for  = -1; // the series g_pending belongs to, or -1
bool   g_newest_first = false; // older pages go newest first, so what DegenView holds has no hole
datetime g_before     = 0; // the next older page opens before this (0: the newest bars)
long   g_room         = 0; // bars of history still wanted
int    g_history      = 0; // bars of this series loaded so far
uint   g_empty_at     = 0; // GetTickCount() when the terminal first had no older bars, or 0
long   g_step_ms     = 60000;   // candle length in milliseconds, for the overlap
bool   g_stopped     = false;   // the token was refused: nothing more to try
bool   g_down        = false;   // DegenView was not reachable
uint   g_retry_at    = 0;       // GetTickCount() before which nothing is tried
uint   g_retry_ms    = 1000;
bool   g_told_allow  = false;

//+------------------------------------------------------------------+
//| Server time                                                      |
//+------------------------------------------------------------------+
// MetaTrader stamps bars with the broker's server clock as if it were UTC. These turn that
// into real UTC and back, with the same rules as the Python bridge.

int DaysInMonth(const int year, const int month)
  {
   int days[12] = {31,28,31,30,31,30,31,31,30,31,30,31};
   if(month == 2 && ((year % 4 == 0 && year % 100 != 0) || year % 400 == 0))
      return 29;
   return days[month - 1];
  }

// The date (a UTC midnight) of the which-th Sunday of a month; which = -1 is the last one.
datetime SundayOf(const int year, const int month, const int which)
  {
   MqlDateTime first;
   ZeroMemory(first);
   first.year = year;
   first.mon  = month;
   first.day  = 1;
   datetime start = StructToTime(first);
   TimeToStruct(start, first);
   int to_sunday = (7 - first.day_of_week) % 7;      // day_of_week: 0 is Sunday
   int day = 1 + to_sunday;                           // the first Sunday
   if(which < 0)
     {
      int last = DaysInMonth(year, month);
      while(day + 7 <= last)
         day += 7;
     }
   else
      day += 7 * (which - 1);
   return start + (datetime)((day - 1) * 86400);
  }

bool InDaylight(const datetime utc)
  {
   if(InpDaylight == DAYLIGHT_NONE)
      return false;
   MqlDateTime parts;
   TimeToStruct(utc, parts);
   datetime begin, end;
   if(InpDaylight == DAYLIGHT_US)
     {
      // 02:00 New York: 07:00 UTC going in, 06:00 UTC coming out.
      begin = SundayOf(parts.year, 3, 2) + 7 * 3600;
      end   = SundayOf(parts.year, 11, 1) + 6 * 3600;
     }
   else
     {
      begin = SundayOf(parts.year, 3, -1) + 3600;
      end   = SundayOf(parts.year, 10, -1) + 3600;
     }
   return utc >= begin && utc < end;
  }

long StandardSeconds()
  {
   return (long)MathRound(InpStandardHours * 3600.0);
  }

long OffsetAtUtc(const datetime utc)
  {
   return StandardSeconds() + (InDaylight(utc) ? 3600 : 0);
  }

datetime ToUtc(const datetime server)
  {
   long standard = StandardSeconds();
   datetime utc = (datetime)((long)server - standard);
   if(OffsetAtUtc(utc) == standard)
      return utc;
   if(InpDaylight != DAYLIGHT_NONE)
     {
      utc = (datetime)((long)server - standard - 3600);
      if(OffsetAtUtc(utc) == standard + 3600)
         return utc;
     }
   return (datetime)((long)server - standard);
  }

datetime ToServer(const datetime utc)
  {
   return (datetime)((long)utc + OffsetAtUtc(utc));
  }

//+------------------------------------------------------------------+
//| Text helpers                                                     |
//+------------------------------------------------------------------+
string JsonText(const string text)
  {
   string out = "\"";
   int n = StringLen(text);
   for(int i = 0; i < n; i++)
     {
      ushort c = StringGetCharacter(text, i);
      if(c == '"')       out += "\\\"";
      else if(c == '\\') out += "\\\\";
      else if(c < 32)    out += " ";
      else               out += ShortToString(c);
     }
   return out + "\"";
  }

// The integer after "key": in a flat JSON answer; fallback when it is not there.
long JsonInt(const string body, const string key, const long fallback)
  {
   int at = StringFind(body, "\"" + key + "\":");
   if(at < 0)
      return fallback;
   at += StringLen(key) + 3;
   while(at < StringLen(body) && StringGetCharacter(body, at) == ' ')
      at++;
   string digits = "";
   if(at < StringLen(body) && StringGetCharacter(body, at) == '-')
     {
      digits = "-";
      at++;
     }
   while(at < StringLen(body))
     {
      ushort c = StringGetCharacter(body, at);
      if(c < '0' || c > '9')
         break;
      digits += ShortToString(c);
      at++;
     }
   if(digits == "" || digits == "-")
      return fallback;
   return StringToInteger(digits);
  }

string Trimmed(string text)
  {
   StringTrimLeft(text);
   StringTrimRight(text);
   return text;
  }

bool IsCode(const string code)
  {
   for(int i = 0; i < StringLen(code); i++)
     {
      ushort c = StringGetCharacter(code, i);
      if(!((c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || c == '_'))
         return false;
     }
   return true;
  }

// A DegenView code: letters, digits and underscores, upper case, at most 32.
string CodeFor(const string broker, bool &ok)
  {
   string name = Trimmed(broker);
   // An own name from InpMap wins.
   string pairs[];
   int count = StringSplit(InpMap, ',', pairs);
   for(int i = 0; i < count; i++)
     {
      int eq = StringFind(pairs[i], "=");
      if(eq > 0 && Trimmed(StringSubstr(pairs[i], 0, eq)) == name)
        {
         string own = Trimmed(StringSubstr(pairs[i], eq + 1));
         StringToUpper(own);
         ok = StringLen(own) > 0 && StringLen(own) <= 32 && IsCode(own);
         return own;
        }
     }
   string code = "";
   bool gap = false;
   for(int i = 0; i < StringLen(name); i++)
     {
      ushort c = StringGetCharacter(name, i);
      bool keep = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z');
      if(keep)
        {
         if(gap && code != "")
            code += "_";
         gap = false;
         code += ShortToString(c);
        }
      else
         gap = true;
     }
   code = InpPrefix + code;
   StringToUpper(code);
   ok = StringLen(code) > 0 && StringLen(code) <= 32 && IsCode(code);
   return code;
  }

// "1m", "1h", "1D": the candle length in DegenView's words.
string Resolution(const ENUM_TIMEFRAMES tf)
  {
   switch(tf)
     {
      case PERIOD_M1:  return "1m";
      case PERIOD_M2:  return "2m";
      case PERIOD_M3:  return "3m";
      case PERIOD_M4:  return "4m";
      case PERIOD_M5:  return "5m";
      case PERIOD_M6:  return "6m";
      case PERIOD_M10: return "10m";
      case PERIOD_M12: return "12m";
      case PERIOD_M15: return "15m";
      case PERIOD_M20: return "20m";
      case PERIOD_M30: return "30m";
      case PERIOD_H1:  return "1h";
      case PERIOD_H2:  return "2h";
      case PERIOD_H3:  return "3h";
      case PERIOD_H4:  return "4h";
      case PERIOD_H6:  return "6h";
      case PERIOD_H8:  return "8h";
      case PERIOD_H12: return "12h";
      case PERIOD_D1:  return "1D";
      case PERIOD_W1:  return "1W";
      case PERIOD_MN1: return "1M";
     }
   return "";
  }

//+------------------------------------------------------------------+
//| HTTP                                                             |
//+------------------------------------------------------------------+
// True when DegenView answered, with its HTTP status and body; false when it is not reachable.
bool Call(const string method, const string path, const string request, int &status, string &body)
  {
   char data[], result[];
   string result_headers;
   if(request != "")
     {
      int size = StringToCharArray(request, data, 0, WHOLE_ARRAY, CP_UTF8);
      if(size > 0)
         ArrayResize(data, size - 1);   // without the terminating zero
     }
   string headers = "Authorization: Bearer " + InpToken + "\r\nContent-Type: application/json\r\n";
   ResetLastError();
   status = WebRequest(method, InpUrl + path, headers, REQUEST_MS, data, result, result_headers);
   if(status == -1)
     {
      int error = GetLastError();
      if(error == 4014 && !g_told_allow)
        {
         g_told_allow = true;
         Print("DegenViewBridge: MetaTrader does not allow ", InpUrl, ". Add it under Tools > Options > ",
               "Expert Advisors > Allow WebRequest for listed URL, then attach the EA again.");
        }
      else if(error != 4014)
         Print("DegenViewBridge: ", InpUrl, " is not reachable (error ", error, ")");
      return false;
     }
   body = CharArrayToString(result, 0, WHOLE_ARRAY, CP_UTF8);
   return true;
  }

//+------------------------------------------------------------------+
//| Sending                                                          |
//+------------------------------------------------------------------+
string Observation(const string broker, const MqlRates &bar)
  {
   int digits = (int)SymbolInfoInteger(broker, SYMBOL_DIGITS);
   datetime utc = ToUtc(bar.time);
   double volume = (InpVolume == BRIDGE_VOLUME_REAL) ? (double)bar.real_volume : (double)bar.tick_volume;
   return "{\"time\":" + IntegerToString((long)utc * 1000) +
          ",\"open\":" + DoubleToString(bar.open, digits) +
          ",\"high\":" + DoubleToString(bar.high, digits) +
          ",\"low\":" + DoubleToString(bar.low, digits) +
          ",\"close\":" + DoubleToString(bar.close, digits) +
          ",\"volume\":" + DoubleToString(volume, 0) + "}";
  }

enum Outcome { SENT, UNREACHABLE, REFUSED, WAITING };

// Sends bars[from..to) in one request.
Outcome SendBatch(const Series &series, const MqlRates &bars[], const int from, const int to)
  {
   string body = "{\"symbol\":\"" + series.code + "\",\"observations\":[";
   for(int i = from; i < to; i++)
     {
      if(i > from)
         body += ",";
      body += Observation(series.broker, bars[i]);
     }
   body += "]}";
   int status;
   string answer;
   if(!Call("POST", "/v1/observations", body, status, answer))
      return UNREACHABLE;
   if(status == 401)
     {
      g_stopped = true;
      Alert("DegenViewBridge: DegenView refused the token. Check it in the EA's inputs.");
      return REFUSED;
     }
   if(status == 429)
      return UNREACHABLE;   // wait and ask again
   if(status != 200)
     {
      Print("DegenViewBridge: ", series.broker, " refused: ", status, " ", answer);
      return REFUSED;
     }
   return SENT;
  }

// Sends all of bars[], batch by batch, and notes the newest as sent. For a few bars only.
Outcome SendBars(Series &series, const MqlRates &bars[], const int total)
  {
   for(int start = 0; start < total; start += BATCH_BARS)
     {
      Outcome outcome = SendBatch(series, bars, start, MathMin(start + BATCH_BARS, total));
      if(outcome != SENT)
         return outcome;
     }
   if(total > 0)
     {
      series.last_sent = bars[total - 1];
      series.have_sent = true;
     }
   return SENT;
  }

string Definition(const Series &series)
  {
   string description = SymbolInfoString(series.broker, SYMBOL_DESCRIPTION);
   string path = SymbolInfoString(series.broker, SYMBOL_PATH);
   StringToLower(path);
   int digits = (int)SymbolInfoInteger(series.broker, SYMBOL_DIGITS);
   double tick = SymbolInfoDouble(series.broker, SYMBOL_TRADE_TICK_SIZE);
   string currency = SymbolInfoString(series.broker, SYMBOL_CURRENCY_PROFIT);
   string name = (description == "") ? series.broker : description;
   string json = "{\"kind\":\"candles\",\"resolution\":\"" + Resolution(InpTimeframe) + "\"" +
                 ",\"name\":" + JsonText(StringSubstr(name, 0, 80)) +
                 ",\"description\":" + JsonText(series.broker + " from MetaTrader 5") +
                 ",\"class\":\"price\"" +
                 ",\"calendar\":\"" + (StringFind(path, "forex") == 0 ? "forex" : "continuous") + "\"" +
                 ",\"decimals\":" + IntegerToString(digits) +
                 ",\"has_volume\":true";
   if(tick > 0)
      json += ",\"min_tick\":" + DoubleToString(tick, digits);
   if(currency != "")
      json += ",\"currency\":" + JsonText(currency);
   return json + "}";
  }

// Loads into g_pending the next older page of the series being sent. False: the terminal has no
// older bars (or not yet), or as many as were asked for are loaded.
bool LoadPage()
  {
   ArrayFree(g_pending);
   g_pending_at = 0;
   g_newest_first = true;
   if(g_room <= 0)
      return false;
   int size = (int)MathMin((long)HISTORY_PAGE, g_room);
   string symbol = g_series[g_pending_for].broker;
   int got = (g_before == 0) ? CopyRates(symbol, InpTimeframe, 0, size, g_pending)
             : CopyRates(symbol, InpTimeframe, g_before - 1, size, g_pending);
   while(got > 0 && g_before > 0 && g_pending[got - 1].time >= g_before)
      got--;
   if(got <= 0)
     {
      ArrayFree(g_pending);
      return false;
     }
   ArrayResize(g_pending, got);
   g_before = g_pending[0].time;
   g_room -= got;
   g_history += got;
   return true;
  }

// Registers the series and starts loading what DegenView is missing, to be sent a few batches at a
// time: what is new since its newest bar, then whatever the terminal has before its oldest one.
// WAITING: the terminal has not loaded this symbol's history yet.
Outcome Sync(const int index)
  {
   Series series = g_series[index];
   int status;
   string answer;
   if(!Call("PUT", "/v1/symbols/" + series.code, Definition(series), status, answer))
      return UNREACHABLE;
   if(status == 401)
     {
      g_stopped = true;
      Alert("DegenViewBridge: DegenView refused the token. Check it in the EA's inputs.");
      return REFUSED;
     }
   if(status != 200 && status != 201)   // 201: the series is new
     {
      Print("DegenViewBridge: ", series.broker, " was not registered: ", status, " ", answer);
      return REFUSED;
     }
   if(!Call("GET", "/v1/symbols/" + series.code + "/availability", "", status, answer))
      return UNREACHABLE;
   if(status != 200)
     {
      Print("DegenViewBridge: ", series.broker, " availability: ", status, " ", answer);
      return REFUSED;
     }

   ArraySetAsSeries(g_pending, false);   // oldest first
   long count = JsonInt(answer, "count", 0);
   long first_ms = JsonInt(answer, "first", -1);
   long last_ms = JsonInt(answer, "last", -1);
   g_pending_for = index;
   g_before = 0;
   g_history = 0;
   g_empty_at = 0;
   g_room = InpHistoryBars > 0 ? InpHistoryBars : LONG_MAX;
   if(count > 0 && first_ms >= 0 && last_ms >= 0)
     {
      datetime from = ToServer((datetime)(last_ms / 1000)) - (datetime)(OVERLAP_BARS * (g_step_ms / 1000));
      ArrayFree(g_pending);
      g_pending_at = 0;
      g_newest_first = false;
      if(CopyRates(series.broker, InpTimeframe, from, TimeTradeServer() + 2 * 86400, g_pending) <= 0)
        {
         g_pending_for = -1;
         return WAITING;
        }
      g_before = ToServer((datetime)(first_ms / 1000));
      g_room -= count;
     }
   else
      if(!LoadPage())
        {
         g_pending_for = -1;
         return WAITING;   // the terminal downloads history for a symbol it has not opened
        }
   PrintFormat("DegenViewBridge: %s -> CUSTOM:%s, sending %d bars and any older ones",
               series.broker, series.code, ArraySize(g_pending));
   return SENT;
  }

// Sends the next batches of the history being loaded, for at most TICK_BUDGET_MS.
Outcome Drain()
  {
   int index = g_pending_for;
   int total = ArraySize(g_pending);
   uint started = GetTickCount();
   while(g_pending_at < total)
     {
      int size = MathMin(BATCH_BARS, total - g_pending_at);
      int from = g_newest_first ? total - g_pending_at - size : g_pending_at;
      Outcome outcome = SendBatch(g_series[index], g_pending, from, from + size);
      if(outcome != SENT)
         return outcome;
      g_pending_at += size;
      if(GetTickCount() - started > TICK_BUDGET_MS)
         break;
     }
   if(g_pending_at < total)
      return SENT;
   if(total > 0 && (!g_series[index].have_sent || g_pending[total - 1].time >= g_series[index].last_sent.time))
     {
      g_series[index].last_sent = g_pending[total - 1];
      g_series[index].have_sent = true;
     }
   if(LoadPage())
     {
      g_empty_at = 0;
      return SENT;
     }
   if(g_room > 0)   // the terminal may still be fetching older bars from the broker
     {
      if(g_empty_at == 0)
         g_empty_at = GetTickCount();
      if(GetTickCount() - g_empty_at < OLDER_WAIT_MS)
         return SENT;
     }
   g_series[index].synced = true;
   PrintFormat("DegenViewBridge: %s sent, %d bars of history", g_series[index].broker, g_history);
   g_pending_for = -1;
   return SENT;
  }

// Sends the forming bar when it moved, and any new one.
Outcome Poll(Series &series)
  {
   MqlRates bars[];
   ArraySetAsSeries(bars, false);
   int got;
   if(series.have_sent)
      got = CopyRates(series.broker, InpTimeframe, series.last_sent.time, TimeTradeServer() + 2 * 86400, bars);
   else
      got = CopyRates(series.broker, InpTimeframe, 0, OVERLAP_BARS, bars);
   if(got <= 0)
      return SENT;
   if(got == 1 && series.have_sent)
     {
      MqlRates a = bars[0];
      MqlRates b = series.last_sent;
      if(a.time == b.time && a.open == b.open && a.high == b.high && a.low == b.low &&
         a.close == b.close && a.tick_volume == b.tick_volume && a.real_volume == b.real_volume)
         return SENT;
     }
   return SendBars(series, bars, got);
  }

void Status(const string text)
  {
   Comment("DegenViewBridge\n", text);
  }

//+------------------------------------------------------------------+
//| Events                                                           |
//+------------------------------------------------------------------+
int OnInit()
  {
   if(InpToken == "")
     {
      Alert("DegenViewBridge: enter the push token in the EA's inputs.");
      return INIT_PARAMETERS_INCORRECT;
     }
   if(Resolution(InpTimeframe) == "")
     {
      Alert("DegenViewBridge: this timeframe has no equivalent in DegenView.");
      return INIT_PARAMETERS_INCORRECT;
     }
   g_step_ms = (long)PeriodSeconds(InpTimeframe) * 1000;

   string names[];
   int count = 0;
   if(Trimmed(InpSymbols) != "")
     {
      count = StringSplit(InpSymbols, ',', names);
      for(int i = 0; i < count; i++)
         names[i] = Trimmed(names[i]);
     }
   else
     {
      int total = SymbolsTotal(true);   // Market Watch
      ArrayResize(names, total);
      for(int i = 0; i < total; i++)
         names[i] = SymbolName(i, true);
      count = total;
     }

   ArrayResize(g_series, 0);
   for(int i = 0; i < count; i++)
     {
      if(names[i] == "")
         continue;
      if(!SymbolSelect(names[i], true))
        {
         Print("DegenViewBridge: skipped ", names[i], ": this terminal does not have it");
         continue;
        }
      bool ok;
      string code = CodeFor(names[i], ok);
      if(!ok)
        {
         Print("DegenViewBridge: skipped ", names[i], ": it cannot be named ", code, ", name it in InpMap");
         continue;
        }
      bool taken = false;
      for(int j = 0; j < ArraySize(g_series); j++)
         if(g_series[j].code == code)
            taken = true;
      if(taken)
        {
         Print("DegenViewBridge: skipped ", names[i], ": ", code, " is taken, name it in InpMap");
         continue;
        }
      int n = ArraySize(g_series);
      ArrayResize(g_series, n + 1);
      g_series[n].broker = names[i];
      g_series[n].code = code;
      g_series[n].synced = false;
      g_series[n].failed = false;
      g_series[n].have_sent = false;
     }
   if(ArraySize(g_series) == 0)
     {
      Alert("DegenViewBridge: no symbols to send.");
      return INIT_FAILED;
     }

   // A live tick that disagrees with the rule means every bar would be shifted.
   datetime tick = (datetime)SymbolInfoInteger(g_series[0].broker, SYMBOL_TIME);
   long measured = (long)tick - (long)TimeGMT();
   if(MathAbs(measured) <= 14 * 3600 && MathAbs(measured - OffsetAtUtc(TimeGMT())) >= 1800)
      Print("DegenViewBridge: WARNING ", g_series[0].broker, "'s newest tick is ", DoubleToString(measured / 3600.0, 1),
            " h from UTC but the inputs say ", DoubleToString(OffsetAtUtc(TimeGMT()) / 3600.0, 1),
            " h. If the market is open, every bar is shifted: check the server clock inputs.");

   long limit = TerminalInfoInteger(TERMINAL_MAXBARS);
   if(limit > 0 && limit < UNLIMITED_BARS)
      PrintFormat("DegenViewBridge: MetaTrader keeps %d bars a chart, so no more than that is sent. For all the history: Tools > Options > Charts > Max bars in chart > Unlimited, then restart MetaTrader.", (int)limit);

   EventSetMillisecondTimer(MathMax(250, InpPollMs));
   Status(IntegerToString(ArraySize(g_series)) + " symbols, starting");
   return INIT_SUCCEEDED;
  }

void OnDeinit(const int reason)
  {
   EventKillTimer();
   Comment("");
  }

void OnTimer()
  {
   if(g_stopped)
      return;
   if(GetTickCount() < g_retry_at)
      return;

   bool unreachable = false;
   Outcome outcome = SENT;

   if(g_pending_for >= 0)
      outcome = Drain();
   else
     {
      // Registering and loading history is slow: one series at a time.
      for(int i = 0; i < ArraySize(g_series); i++)
        {
         if(g_series[i].synced || g_series[i].failed)
            continue;
         outcome = Sync(i);
         if(outcome == REFUSED)
            g_series[i].failed = true;
         break;
        }
     }
   if(outcome == UNREACHABLE)
      unreachable = true;

   int synced = 0;
   if(!unreachable)
     {
      for(int i = 0; i < ArraySize(g_series) && !g_stopped; i++)
        {
         if(!g_series[i].synced || g_series[i].failed)
            continue;
         Outcome polled = Poll(g_series[i]);
         if(polled == REFUSED)
            g_series[i].failed = true;
         if(polled == UNREACHABLE)
           {
            unreachable = true;
            break;
           }
         synced++;
        }
     }

   if(unreachable)
     {
      if(!g_down)
         Print("DegenViewBridge: DegenView is not answering; trying again");
      g_down = true;
      // Everything is checked against DegenView again when it is back: repeats change nothing.
      for(int i = 0; i < ArraySize(g_series); i++)
         g_series[i].synced = false;
      ArrayFree(g_pending);
      g_pending_at = 0;
      g_pending_for = -1;
      g_retry_at = GetTickCount() + g_retry_ms;
      g_retry_ms = MathMin(g_retry_ms * 2, MAX_RETRY_MS);
      Status("DegenView is not answering");
      return;
     }
   if(g_down)
      Print("DegenViewBridge: DegenView is back");
   g_down = false;
   g_retry_ms = 1000;
   Status(IntegerToString(synced) + " of " + IntegerToString(ArraySize(g_series)) + " symbols sent to " + InpUrl);
  }
//+------------------------------------------------------------------+

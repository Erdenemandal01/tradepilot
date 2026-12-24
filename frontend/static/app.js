/*
 * TradePilot AI: the dashboard page.
 *
 * Shows what the API returns (docs/WEB.md): the snapshot of GET /api/state,
 * the candles of GET /api/candles, the "tick" events of GET /api/stream and the
 * chart's own "candles" events of GET /api/candles/stream (the chart only:
 * signals never depend on it).
 * Signals only: nothing here places, changes or closes an order.
 *
 * Rules kept here:
 * - Server strings reach the page through textContent, never through innerHTML.
 * - Times arrive as UTC Unix seconds and are shown in the display zone
 *   (snapshot.utc_offset_hours) by shifting the timestamp and reading it with
 *   UTC getters. The browser's own time zone is never used.
 * - A price is shown as current only while ticks keep arriving and the feed
 *   is not down. Otherwise it is marked in words.
 */
(function () {
  'use strict';

  // ---------------------------------------------------------------- constants

  const MINUS = '\u2212';
  const DASH = '\u2014';
  const EN_DASH = '\u2013';
  const NBSP = '\u00A0';
  const LOST_AFTER_MS = 10000; // no tick for this long: the page lost the server (see lostAfterMs)
  const REQUEST_TIMEOUT_MS = 15000; // a request without an answer for this long is given up
  const LEAVE_AFTER_MS = 1500; // between saying that the session ended and leaving for the login page
  const NOTIFY_LOST_AFTER_MS = 60000;
  const SILENT_STREAM_MS = 120000; // an "open" stream that stays silent this long is opened again
  const CANDLE_LIMIT = 1500;
  const CANDLE_PAUSE_MS = 3000;
  const SNAPSHOT_PAUSE_MS = 5000; // after a failed /api/state: asked again this much later
  const SNAPSHOT_FAILS_SHOWN = 3; // this many failed in a row: the page says so
  const ALERT_FLAG_MS = 60000; // how long "the feed is back" stays in the tab title
  const LATE_AFTER_S = 60; // announced or shown later than this after the candle's close: said so (notify.LATE_SECONDS)
  const TAIL_BARS = 3; // newest candles asked for while the chart's own stream is silent (not on M15)
  const TAIL_EVERY_MS = 1500;
  const TAIL_FAILS_SHOWN = 3;
  // The chart's own candle stream (GET /api/candles/stream, docs/WEB.md). It sends an event at
  // least every 5 s; silent for longer than LIVE_SILENT_MS it no longer draws, and the tick (M15)
  // or the tail requests (other timeframes) draw instead, as without it.
  const NARROW_CHART_PX = 480; // a chart narrower than this (a phone) keeps its price axis narrow
  const HIDDEN_CLOSE_MS = 10000; // a page hidden this long gives its chart stream back (awayLong)
  const LIVE_SILENT_MS = 8000;
  const LIVE_RESTART_MS = 20000; // an open chart stream that stays silent this long is opened again
  const LIVE_PAUSES_MS = [2000, 5000, 10000, 30000]; // before the chart stream is opened again after an error
  const LIVE_LATE_S = 10; // the newest confirmation of the candles is older than this: "late"
  const LIVE_DOWN_S = 60; // ... older than this: "down"
  const FALLBACK_FRESH_MS = 10000; // the tick or a tail answer drew within this: the chart is "by polling"
  const FIGURE_SPACE = ' '; // as wide as a digit: keeps the price label one width while it counts down
  // Chart timeframes: seconds of the fixed ones, months of the calendar ones.
  const STEP = {
    M1: 60, M2: 120, M3: 180, M5: 300, M10: 600, M15: 900, M30: 1800, M45: 2700,
    H1: 3600, H2: 7200, H3: 10800, H4: 14400, D1: 86400, W1: 604800,
  };
  const MONTHS = { MN1: 1, MN3: 3, MN6: 6, MN12: 12 };
  const WEEK_OFFSET = 4 * 86400; // weeks open on Monday 00:00 UTC; second 0 was a Thursday
  const TF_GROUPS = [
    {
      title: 'Минут',
      items: [
        ['M1', '1 минут'], ['M2', '2 минут'], ['M3', '3 минут'], ['M5', '5 минут'],
        ['M10', '10 минут'], ['M15', '15 минут'], ['M30', '30 минут'], ['M45', '45 минут'],
      ],
    },
    { title: 'Цаг', items: [['H1', '1 цаг'], ['H2', '2 цаг'], ['H3', '3 цаг'], ['H4', '4 цаг']] },
    { title: 'Өдөр, долоо хоног', items: [['D1', '1 өдөр'], ['W1', '1 долоо хоног']] },
    { title: 'Сар', items: [['MN1', '1 сар'], ['MN3', '3 сар'], ['MN6', '6 сар'], ['MN12', '12 сар']] },
  ];
  const TF_ORDER = [];
  const TF_NAMES = {};
  for (const group of TF_GROUPS) {
    for (const item of group.items) {
      TF_ORDER.push(item[0]);
      TF_NAMES[item[0]] = item[1];
    }
  }
  const DEFAULT_FAVORITES = ['M1', 'M15', 'M30', 'H1', 'H4'];
  const STORE = {
    notify: 'tradepilot.notify',
    sound: 'tradepilot.sound',
    signal: 'tradepilot.lastSignal',
    broken: 'tradepilot.notifyBroken', // '1': this browser granted notifications and could not show one
    tf: 'tradepilot.chart.timeframe',
    favorites: 'tradepilot.chart.favorites',
    range: 'tradepilot.chart.range', // «Харах хүрээ»: '6h' | '1d' | '2d' | '5d' | 'all'; none: the default zoom
    forecast: 'tradepilot.chart.forecast', // '1': «Туршилтын таамаг» is drawn (off by default)
    rangeCone: 'tradepilot.chart.rangeCone', // '1': the range cone is drawn (off by default since 2026-12-16)
    zigzag: 'tradepilot.chart.zigzag',
    week: 'tradepilot.chart.week',
    ema: 'tradepilot.chart.ema', // '1': «EMA 50 / 100» is drawn over the candles (off by default)
    turns: 'tradepilot.chart.turns', // '1': «Эргэлт» arrows are drawn (off by default since 2026-12-16)
    positions: 'tradepilot.chart.positions', // '1': «5/5 ба симуляц» is drawn (off by default since 2026-12-16)
    // + a chart layer's name (LAYERS: 'zones', 'ob', 'fvg', 'structure', 'liquidity', 'killzones'): '1' drawn, '0'
    // hidden; none kept: the layer's default (all off)
    layer: 'tradepilot.chart.layer.',
    reasons: 'tradepilot.side.reasons', // '1': «Үндэслэл» under the signal card is open (closed by default)
    bgNet: 'tradepilot.page.bgNet', // '0': «Хөдөлгөөнт дэвсгэр» switched off (on by default)
    layersFold: 'tradepilot.chart.layersFold', // '1': «Давхарга» above the chart is open (closed by default)
    tab: 'tradepilot.side.tab', // 'swing' | 'signal': the right panel's open tab
    swingLines: 'tradepilot.swing.lines', // '1': the swing levels are drawn on the chart
    analysisWindow: 'tradepilot.analysis.window', // «Зах зээлийн шинжилгээ»: the targets' window, '30m' | '1h' | '4h'
    ledgerHorizon: 'tradepilot.ledger.horizon', // «Таамгийн бүртгэл»: '15m' | '1h' | '4h' | '24h'
    outPeriod: 'tradepilot.outcomes.periodChosen', // a period the reader pressed (since 2026-12-24)
    outPeriodOld: 'tradepilot.outcomes.period', // the page before wrote its default here too: read only (storedPeriod)
    outSide: 'tradepilot.outcomes.side',
    outOrigin: 'tradepilot.outcomes.origin', // 'announced' | 'all'
    newsAll: 'tradepilot.news.all', // '1': the calendar card lists every currency, not USD only
    digest: 'tradepilot.news.digest', // '1': the «AI мэдээний нэгтгэл» fold on «Календарь» is open (closed by default)
  };
  // The chart's words and numbers: sans letters like the page's, as on the design board of 2026-12-17 (a monospace face
  // before). A canvas cannot ask for even-width figures, so only faces whose figures are even by default are named
  // (not the Apple system font, whose figures are not): the price label's width stays put as its countdown runs.
  const MONO = '"Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif';
  // The chart's colours (the canvas cannot read the stylesheet's variables): the gold glass palette of 2026-12-17
  // («Алтан шил», styles.css :root). The gold is the page's accent; an old signal's focus lines stay blue, apart from
  // the gold and from the swing lines' amber; purple is the experimental forecast only, so none can be taken for another.
  const COLOR = {
    card: '#1c140b',
    raised: '#2a1f13',
    border: '#3a2d1e',
    grid: '#261c11',
    dim: '#ae9e85',
    muted: '#b9aa92', // the newest close's price line: quieter than the signal's own levels; a step darker than the
    // page's --muted, so it stays apart from the liquidity lines' sand (test_page_smc)
    accent: '#f0d4a4',
    zone: '#f7f0e4', // the current signal's entry zone (warm white: blue is taken by the focus lines)
    up: '#32c8ac',
    down: '#f47787',
    upSoft: 'rgba(50, 200, 172, 0.16)', // the body of a candle that is still forming
    downSoft: 'rgba(244, 119, 135, 0.16)',
    page: '#100b06',
    warn: '#FBBF24',
    // An old signal's levels (a history or outcomes row clicked): blue, never purple (the forecast), never the gold.
    history: '#8fb0ff',
    historyTp: 'rgba(50, 200, 172, 0.75)',
    historySl: 'rgba(244, 119, 135, 0.75)',
    invalidate: '#FB923C',
    // Volume bars: the candle's colour, dimmer than the candles; dimmer still while it forms.
    upVolume: 'rgba(50, 200, 172, 0.30)',
    downVolume: 'rgba(244, 119, 135, 0.30)',
    upVolumeSoft: 'rgba(50, 200, 172, 0.16)',
    downVolumeSoft: 'rgba(244, 119, 135, 0.16)',
  };
  // Why a menu timeframe cannot be shown (snapshot.chart.missing), in words for its row.
  const MISSING_WORDS = {
    no_shorter_candles: function (shortest) {
      return 'Энэ эх үүсвэрт ' + shortest + ablative(shortest) + ' богино лаа байхгүй';
    },
    cannot_build: function () {
      return 'Энэ эх үүсвэрийн лаагаар бүтээх боломжгүй';
    },
  };
  // The chart's own candle stream, as its state chip says it. Not the feed's status (header).
  const LIVE_WORDS = {
    wait: 'холбогдож байна',
    live: 'шууд урсгал',
    poll: 'асуулгаар шинэчилж байна',
    late: 'хоцорч байна',
    down: 'тасарсан',
    closed: 'зах зээл хаалттай',
  };
  const LIVE_HINTS = {
    wait: 'Графикийн лааны урсгалд холбогдож байна.',
    live: 'Лаа эх үүсвэрийн шууд урсгалаас (WebSocket) шинэчлэгдэж байна.',
    poll: 'Лаа сервер эх үүсвэрээс давтан асууж шинэчилж байна (шууд урсгалгүй эсвэл түр тасарсан).',
    late: 'Сүүлийн шинэчлэлээс хойш удаж байна. Сүүлийн лаа одоогийн ханш биш байж магадгүй.',
    down: 'Графикийн лаа шинэчлэгдэхгүй байна. Сүүлийн лаа одоогийн ханш биш.',
    closed: 'Зах зээл хаалттай тул график зогссон. Нээгдэхэд өөрөө үргэлжилнэ.',
  };
  // Why gold's market is closed (tick.market.kind), as the chart's note says it.
  const CLOSURE_WORDS = { weekend: 'амралтын өдөр', break: 'өдөр тутмын завсарлага', holiday: 'баяр' };
  // The forecast, the cone and the week panel while the market is closed: nothing drawn, nothing asked for.
  const CLOSED_FORECAST = 'Зах зээл хаалттай. Нээгдсэний дараах эхний лаа хаагдахад шинэчилнэ.';
  const FORECAST_COLOR = {
    line: '#ffa0dd',
  };
  // Only the separate one-hour study in Research uses snapshot.prediction.
  const FORECAST_POINTS = 4; // the contract (docs/WEB.md): one point for each of the next four candles
  const FORECAST_SCOPE = 'open_market'; // the one kind of record this page has words for
  const MAX_TIME = 4102444800; // 2100-01-01: no real time lies beyond it (the server's own limit)
  // The server's rule for "better than the baseline" (core/forecast.judge), as far as a record shows it.
  const FORECAST_MIN_CALLS = 300;
  const FORECAST_Z95 = 1.96;

  const CONDITIONS = {
    trend_ema200: { long: 'Урт хугацааны чиг (EMA200)', short: 'EMA200' },
    trend_ema20_50: { long: 'Богино хугацааны чиг (EMA20 / EMA50)', short: 'EMA20 / EMA50' },
    macd_vs_signal: { long: 'MACD ба signal шугам', short: 'MACD ба signal' },
    macd_vs_zero: { long: 'MACD ба тэг шугам', short: 'MACD ба тэг' },
    rsi_zone: { long: 'RSI(14) бүс', short: 'RSI(14)' },
  };
  // The holidays the server's calendar knows (core.sessions.holidays), by code: CME's schedule for gold.
  const HOLIDAY_WORDS = {
    christmas: 'Христийн мэндэлсний баяр',
    christmas_eve: 'Христийн мэндэлсний баярын өмнөх өдөр',
    new_year: 'Шинэ жил',
    good_friday: 'Амилалтын баярын өмнөх Баасан (Good Friday)',
    mlk_day: 'Мартин Лютер Кингийн өдөр (АНУ)',
    presidents_day: 'Ерөнхийлөгчдийн өдөр (АНУ)',
    memorial_day: 'Дурсгалын өдөр (АНУ)',
    juneteenth: 'Боолчлолоос чөлөөлсөн өдөр (Juneteenth, АНУ)',
    independence_day: 'Тусгаар тогтнолын өдөр (АНУ)',
    labor_day: 'Хөдөлмөрийн өдөр (АНУ)',
    thanksgiving: 'Талархлын өдөр (АНУ)',
    thanksgiving_friday: 'Талархлын өдрийн дараах Баасан (АНУ)',
  };
  const BLOCK_TITLES = {
    SELECTIVE_ONLY: 'Шалгарсан дохиог хүлээж байна',
    HTF_CONFLICT: 'H1 чиг зөрсөн',
    MARKET_CLOSED: 'Зах зээл хаалттай',
    INSUFFICIENT_BARS: 'Лаа хүрэлцэхгүй',
    STALE_FEED: 'Ханш тасарсан',
    DUPLICATE: 'Ижил чиглэлийн дохио хүчинтэй байгаа',
    NEWS_WINDOW: 'Мэдээний цонх',
    NEWS_UNAVAILABLE: 'Мэдээний календарь бэлэн биш (түр саатуулсан)',
  };
  const LEVEL_WORDS = { ok: 'Хэвийн', warn: 'Анхаарах', down: 'Зогссон' };
  const SOURCE_NAMES = { binance: 'Binance', twelvedata: 'Twelve Data', csv: 'CSV' };
  const FEED_SHORT = {
    starting: 'Ачаалж байна',
    ok: 'Ханш хэвийн',
    late: 'Ханш хоцорч байна',
    wait: 'Дахин холбогдож байна',
    down: 'Ханш тасарсан',
    lost: 'Сервертэй холбоо тасарсан',
    closed: 'Зах зээл хаалттай',
  };
  const STATUS_WORDS = {
    ok: 'Төлөв: хэвийн.',
    closed: 'Зах зээл хаалттай.',
    late: 'Төлөв: анхаарах. Ханш хоцорч байна.',
    down: 'Төлөв: зогссон. Ханш тасарсан.',
    lost: 'Сервертэй холбоо тасарсан.',
  };

  // -------------------------------------------------------------------- state

  const state = {
    snap: null, // the last answer of /api/state
    snapV: null, // its version
    tick: null, // the newest tick: from the stream, or the tick part of a newer snapshot
    tickWall: 0, // Date.now() when it arrived
    tickMono: 0, // performance.now() at the same moment
    bootWall: Date.now(),
    bootMono: performance.now(),
    offset: 8, // display zone, hours ahead of UTC
    symbol: 'XAUUSD',
    timeframe: 'M15',
    source: { name: '', symbol: '' },
    lost: false, // no tick for LOST_AFTER_MS
    lostSince: 0,
    reconnecting: false, // the stream reported an error and has not delivered since
    leaving: false,
    leaveTimer: null, // the pause before the page leaves for the login page (goLogin)
    statusKind: null,
  };

  const view = {
    cardKey: null,
    cardChip: null,
    cardChipShown: null,
    cardUpdate: null,
    cardSaid: null,
    repeatSaid: null, // what assistive technology was told of a signal's repeat: {time, count, failure} (repeatToTell)
    notesKey: null,
    reasonsKey: null,
    logKey: null,
    alertsKey: null,
    flagKey: null,
    chartNoteKey: null,
    marketOpen: true, // what the page last drew the market as (noteMarketTurn)
    forecastEvalKey: null, // «Таамгийн үнэлгээ» on «Судалгаа»
    dataStatusKey: null, // «Өгөгдлийн төлөв» on «Тохиргоо»
  };

  const chart = {
    api: null,
    cleanView: false,
    coneSteps: 0,
    series: null,
    markers: null,
    turnsOn: readStore(STORE.turns) === '1', // off unless the reader turned it on (2026-12-16)
    turns: null,
    turnLabelsEvery: 0,
    visibleTurns: new Map(),
    volume: null, // the volume bars under the candles (their own price scale at the bottom)
    label: null, // the price-axis label of the newest candle: its close and the time left (initPriceLabel)
    tf: storedTimeframe(), // the timeframe the user picked: a way of looking, signals do not depend on it
    loadedTf: null, // the timeframe whose candles are in the series
    bars: [], // those candles, times in UTC seconds; closed: false marks the forming one
    index: new Map(), // time -> position in bars
    last: {}, // last bar time per timeframe
    favorites: storedFavorites(), // the starred timeframes: quick buttons above the chart
    supported: null, // the timeframes the server can show; null until a snapshot says
    missing: {}, // timeframe -> reason code, for those the server cannot show (snapshot.chart.missing)
    shortest: '', // the source's shortest candle (snapshot.chart.shortest)
    supportKey: '',
    rev: null, // the history counter that came with the candles on screen (/api/candles rev)
    retryAt: 0, // Date.now() before which the candles are not asked for again (a 503's Retry-After)
    unavailable: null, // {until}: the source gives nothing right now (a 503, or the stream's error)
    info: null, // what the last full load said about the history: {history, partialFirst, gaps}
    tailAt: 0,
    tailBusy: false,
    tailFails: 0,
    menuOpen: false,
    shift: 8 * 3600, // seconds added to every time handed to the chart
    request: 0,
    loading: false,
    resetPending: false, // a load that starts the view afresh is on its way (a newer load of the same view inherits it)
    startedAt: 0,
    stale: false, // a candle on screen missed its close: load again until one load succeeds
    okAt: null, // the server's time of the last candle answer that was drawn (a load, a tail, the stream, a tick)
    loadError: null, // why the latest full load failed ({kind, status, code}, panelFailure); null after a success
    lines: [],
    linesKey: '',
    levels: null, // {min, max} of the price lines, kept inside the visible price range
    hover: null,
    ema: null, // {fast, slow, drawn: {fast, slow}}: the «EMA 50 / 100» series and the points they hold (initEmaSeries)
    anchored: null, // whether a zoom keeps the right edge (the newest candle in view); see updateFollowButton
    narrow: false, // the chart is narrow (a phone): the axis label shows the close only, the time left is in the legend
    openGroups: new Set(), // grouped signal markers the user opened (updateMarkers)
    fontScale: 1, // the chart's font against its normal 11 px (larger in full screen)
  };

  const stream = { source: null, broken: false, timer: null, delay: 2000, restartedAt: 0 };

  /*
   * The chart's own candle stream: one EventSource for the timeframe on screen. While it delivers
   * it is the chart's only writer; while it is silent or broken the tick (M15) and the tail
   * requests (other timeframes) draw, as they did without it.
   */
  const live = {
    started: false, // boot has opened the streams: before that nothing opens this one
    source: null,
    tf: null, // the timeframe of that source
    timer: null, // the pause before it is opened again after an error
    pause: 0, // index into LIVE_PAUSES_MS
    openedAt: 0,
    restartedAt: 0,
    lastWall: 0, // Date.now() when its last event arrived
    data: null, // that event: {mode, at, age, error, retryAfter, bars}
    gaps: null, // its gap count, to compare with the next event's
    fallbackWall: 0, // Date.now() when the tick or a tail answer last drew while the stream was silent
    fallbackAt: null, // the server's time of that
    stateKey: '',
    hiddenSince: document.hidden ? Date.now() : null, // Date.now() when the page was last hidden; null while shown
  };

  // fails: /api/state requests failed in a row; timer: the retry after a failed one; okServer: when the last one
  // succeeded (the server's time where known), for «Хуучирсан · сүүлд амжилттай HH:MM»
  const snapshotJob = { busy: false, queued: false, retryAt: 0, fails: 0, timer: null, okServer: null };

  const notif = {
    enabled: readStore(STORE.notify) !== '0',
    sound: readStore(STORE.sound) !== '0',
    interacted: false,
    baseline: false,
    lastSignal: 0,
    lastAlert: 0,
    audio: null,
    titleBase: document.title,
    signalFlag: null, // {text, time, until}: a new signal's word for the tab title, until it expires
    alertFlag: null, // {text, down, wall, mono}: a feed alert's word for the tab title
    // The browser allowed notifications and then refused to show one. Kept across visits:
    // otherwise the button would say "on" again until the next signal was missed.
    broken: readStore(STORE.broken) === '1',
    lostSaid: false,
  };

  // ------------------------------------------------------------ small helpers

  function $(id) {
    return document.getElementById(id);
  }

  function isNum(value) {
    return typeof value === 'number' && Number.isFinite(value);
  }

  function pad2(value) {
    return String(value).padStart(2, '0');
  }

  /* The ablative ending ("-аас" = than / from) after a timeframe code, by how its last number is read. */
  function ablative(code) {
    const endings = ['аас', 'ээс', 'оос', 'аас', 'өөс', 'аас', 'аас', 'оос', 'аас', 'өөс'];
    const digit = /(\d)$/.exec(String(code));
    return '-' + (digit ? endings[Number(digit[1])] : 'аас');
  }

  /* A value of a lookup table by a key that may come from the server: own keys only. */
  function pick(table, key) {
    return Object.prototype.hasOwnProperty.call(table, key) ? table[key] : undefined;
  }

  function safe(fn) {
    try {
      fn();
    } catch (error) {
      if (window.console && console.error) {
        console.error(error);
      }
    }
  }

  /* addEventListener on a page node by its id: a node the page lacks costs this one handler only. */
  function on(id, type, handler) {
    const node = $(id);
    if (!node) {
      if (window.console && console.warn) {
        console.warn('TradePilot: #' + id + ' is missing from the page');
      }
      return null;
    }
    node.addEventListener(type, handler);
    return node;
  }

  function readStore(key) {
    try {
      return window.localStorage.getItem(key);
    } catch (error) {
      return null; // the page works without storage
    }
  }

  function writeStore(key, value) {
    try {
      window.localStorage.setItem(key, String(value));
    } catch (error) {
      /* the page works without storage */
    }
  }

  // Chart timeframes. The boundaries are the server's (core/candles.py): UTC, weeks
  // from Monday, month timeframes by the calendar.

  function knownTf(tf) {
    return typeof tf === 'string' && (pick(STEP, tf) !== undefined || pick(MONTHS, tf) !== undefined);
  }

  /* Open time of the tf candle a moment falls in. */
  function candleOpen(time, tf) {
    const months = pick(MONTHS, tf);
    if (months !== undefined) {
      const d = new Date(time * 1000);
      const index = d.getUTCFullYear() * 12 + d.getUTCMonth();
      const start = Math.floor(index / months) * months;
      return Date.UTC(Math.floor(start / 12), start % 12, 1) / 1000;
    }
    const step = STEP[tf];
    const offset = tf === 'W1' ? WEEK_OFFSET : 0;
    return Math.floor((time - offset) / step) * step + offset;
  }

  /* Open time of the candle after the one that opens at `open`. */
  function nextOpen(open, tf) {
    const months = pick(MONTHS, tf);
    if (months !== undefined) {
      const d = new Date(open * 1000);
      const index = d.getUTCFullYear() * 12 + d.getUTCMonth() + months;
      return Date.UTC(Math.floor(index / 12), index % 12, 1) / 1000;
    }
    return open + STEP[tf];
  }

  function storedTimeframe() {
    const kept = readStore(STORE.tf);
    return knownTf(kept) ? kept : 'M15';
  }

  function storedFavorites() {
    let kept = null;
    try {
      kept = JSON.parse(readStore(STORE.favorites));
    } catch (error) {
      kept = null;
    }
    if (!Array.isArray(kept)) {
      return DEFAULT_FAVORITES.slice();
    }
    return TF_ORDER.filter(function (tf) {
      return kept.indexOf(tf) !== -1;
    });
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) {
      node.className = className;
    }
    if (text !== undefined && text !== null) {
      node.textContent = String(text);
    }
    return node;
  }

  function setText(node, text) {
    if (node && node.textContent !== text) {
      node.textContent = text;
    }
  }

  function show(node, on) {
    if (node && node.hidden === on) {
      node.hidden = !on;
    }
  }

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const CIRCLE = 'M12 3a9 9 0 1 0 0 18a9 9 0 1 0 0-18z';
  const ICONS = {
    up: ['M12 19V5', 'M5 12l7-7 7 7'],
    down: ['M12 5v14', 'M19 12l-7 7-7-7'],
    clock: [CIRCLE, 'M12 7v5l3 2'],
    check: ['M5 12l5 5 9-10'],
    pause: ['M9 6v12', 'M15 6v12'],
    warn: ['M12 4l9 16H3l9-16z', 'M12 10v4', 'M12 17h.01'],
    stop: [CIRCLE, 'M5.6 5.6l12.8 12.8'],
    bell: ['M6 16v-5a6 6 0 0 1 12 0v5l2 2H4l2-2z', 'M10 21h4'],
    bellOff: ['M6 16v-5a6 6 0 0 1 12 0v5l2 2H4l2-2z', 'M10 21h4', 'M3 3l18 18'],
    sound: ['M4 9v6h4l5 4V5L8 9H4z', 'M16.5 8.5a5 5 0 0 1 0 7', 'M19 6a8.5 8.5 0 0 1 0 12'],
    mute: ['M4 9v6h4l5 4V5L8 9H4z', 'M17 9.5l4 5', 'M21 9.5l-4 5'],
    star: ['M12 3.5l2.6 5.4 5.9.8-4.3 4.1 1 5.8L12 16.9l-5.2 2.7 1-5.8-4.3-4.1 5.9-.8z'],
  };

  function icon(name, size, weight) {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('width', String(size));
    svg.setAttribute('height', String(size));
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', String(weight || 2));
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    for (const d of pick(ICONS, name) || []) {
      const path = document.createElementNS(SVG_NS, 'path');
      path.setAttribute('d', d);
      svg.appendChild(path);
    }
    return svg;
  }

  function announce(text) {
    const live = $('sr-live');
    if (!live) {
      return;
    }
    live.textContent = '';
    window.setTimeout(function () {
      live.textContent = text;
    }, 50);
  }

  // ---------------------------------------------------------- time and numbers

  function shifted(seconds) {
    return new Date((seconds + state.offset * 3600) * 1000);
  }

  function fmtClock(seconds) {
    if (!isNum(seconds)) {
      return DASH;
    }
    const d = shifted(seconds);
    return pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
  }

  function fmtDay(seconds) {
    const d = shifted(seconds);
    return pad2(d.getUTCMonth() + 1) + '.' + pad2(d.getUTCDate());
  }

  /* "16:30:05", with the date in front when the moment is not on the same day as ``now``. */
  function fmtStampSec(seconds, now) {
    if (!isNum(seconds)) {
      return DASH;
    }
    const d = shifted(seconds);
    const clock = pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ':' + pad2(d.getUTCSeconds());
    return isNum(now) && dayIndex(seconds) !== dayIndex(now) ? fmtDay(seconds) + ' ' + clock : clock;
  }

  function fmtDateTime(seconds) {
    const d = shifted(seconds);
    return d.getUTCFullYear() + '.' + fmtDay(seconds) + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
  }

  function dayIndex(seconds) {
    return Math.floor((seconds + state.offset * 3600) / 86400);
  }

  /* "16:30", with the date in front when the moment is not on the same day as ``now``. */
  function fmtStamp(seconds, now) {
    if (!isNum(seconds)) {
      return DASH;
    }
    if (isNum(now) && dayIndex(seconds) !== dayIndex(now)) {
      return fmtDay(seconds) + ' ' + fmtClock(seconds);
    }
    return fmtClock(seconds);
  }

  function fmtPrice(value) {
    return isNum(value) ? value.toFixed(2) : DASH;
  }

  /* A candle's volume as the source gave it (base units); a dash when it gave none. */
  function fmtVolume(value) {
    if (!isNum(value)) {
      return DASH;
    }
    if (value >= 10000) {
      return String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
    }
    return value.toFixed(value >= 100 ? 1 : 2);
  }

  /*
   * The time left until a candle of ``tf`` closes, in one width per timeframe (so the price
   * label does not change width while it counts): mm:ss up to H1, h:mm:ss up to D1, days for
   * weeks and months (h:mm:ss in their last day). Zero when the time is up.
   */
  function fmtLeft(left, tf) {
    const total = Math.max(0, Math.ceil(left));
    const months = pick(MONTHS, tf);
    const step = months === undefined ? STEP[tf] : null;
    if (step === null || tf === 'W1') {
      if (total >= 86400) {
        const width = { W1: 1, MN1: 2, MN3: 2, MN6: 3, MN12: 3 }[tf] || 1;
        return String(Math.floor(total / 86400)).padStart(width, FIGURE_SPACE) + ' хоног';
      }
    }
    const minutes = Math.floor(total / 60);
    const seconds = total % 60;
    if (step !== null && step <= 3600) {
      return pad2(minutes) + ':' + pad2(seconds);
    }
    const hourDigits = step !== null && step < 86400 ? String(Math.floor(step / 3600)).length : 2;
    return String(Math.floor(total / 3600)).padStart(hourDigits, '0') + ':' + pad2(minutes % 60) + ':' + pad2(seconds);
  }

  function fmtSigned(value, digits) {
    if (!isNum(value)) {
      return DASH;
    }
    const body = Math.abs(value).toFixed(digits === undefined ? 2 : digits);
    return (value < 0 && Number(body) !== 0 ? MINUS : '+') + body;
  }

  function fmtScore(value) {
    if (!isNum(value)) {
      return DASH;
    }
    if (value === 0) {
      return '0';
    }
    return (value < 0 ? MINUS : '+') + Math.abs(value);
  }

  function toneOf(value) {
    if (!isNum(value) || value === 0) {
      return 'zero';
    }
    return value > 0 ? 'up' : 'down';
  }

  function countdownText(left) {
    if (!(left > 0)) {
      return 'Хугацаа дууссан';
    }
    if (left < 60) {
      return Math.max(1, Math.floor(left)) + ' сек үлдсэн';
    }
    return Math.floor(left / 60) + ' мин үлдсэн';
  }

  function agoText(seconds) {
    const value = Math.max(0, Math.round(seconds));
    return value < 120 ? value + ' сек өмнө' : Math.floor(value / 60) + ' мин өмнө';
  }

  function sourceName() {
    const name = state.source.name;
    if (!name) {
      return 'Эх үүсвэр';
    }
    return pick(SOURCE_NAMES, name) || name.charAt(0).toUpperCase() + name.slice(1);
  }

  function sourceFull() {
    if (!state.source.name) {
      return DASH;
    }
    return state.source.symbol ? sourceName() + ' ' + state.source.symbol : sourceName();
  }

  function experimental() {
    const rules = state.snap && state.snap.rules;
    return !rules || rules.status === 'experimental';
  }

  function candleLine(closeTime, now) {
    const head = state.symbol + ' · ' + state.timeframe;
    if (!isNum(closeTime) || closeTime <= 0) {
      return head;
    }
    return head + ' · ' + fmtStamp(closeTime, now) + '-д хаагдсан лаа';
  }

  /* How long ago a signal's candle closed, in whole minutes rounded down. */
  function ageWords(seconds) {
    return seconds >= 60 ? Math.floor(seconds / 60) + ' минутын өмнө' : 'саяхан';
  }

  function nextCheckText(nextCheck, now) {
    if (isNum(nextCheck) && isNum(now) && nextCheck > now) {
      return fmtStamp(nextCheck, now) + '-д дараагийн лаа хаагдахад дахин шалгана.';
    }
    return 'Дараагийн лаа хаагдахад дахин шалгана.';
  }

  function idleMs() {
    if (state.tick) {
      return Math.max(Date.now() - state.tickWall, performance.now() - state.tickMono);
    }
    return Math.max(Date.now() - state.bootWall, performance.now() - state.bootMono);
  }

  /* The server's clock, carried forward from the last tick by the time that passed here. */
  function estimatedNow() {
    if (!state.tick || !isNum(state.tick.now)) {
      return null;
    }
    return state.tick.now + Math.max(0, Date.now() - state.tickWall) / 1000;
  }

  // -------------------------------------------- gold's market hours (docs/WEB.md, the tick's `market`)

  /*
   * While gold's market is closed the chart stands still: the server leaves the candles of those hours out and marks
   * the first candle after them `joined` (it follows the one before it at once). The source trades on, so whatever the
   * page says, places or asks for by the clock goes through these helpers. A tick without the block (another server),
   * or with a broken one, is an open market: the page then behaves as it did without it.
   */
  function closureOf(block) {
    return block && typeof block === 'object' && isNum(block.closes_at) && isNum(block.reopens_at) &&
      block.closes_at < block.reopens_at ? block : null;
  }

  /* The closures the page knows of, from the tick: the present or the next one, and the one before it. */
  function knownClosures() {
    const block = closureOf(state.tick && state.tick.market);
    return block ? [block.previous, block].filter(closureOf) : [];
  }

  /*
   * The market now, by the page's own running clock: it closes at closes_at and opens at reopens_at without waiting for
   * a tick. {open: true}, or {open: false, closesAt, reopensAt, kind, lastPrice, lastTime} (the last two: the close and
   * the end of the feed's newest candle in market hours, null when not known).
   */
  function marketState() {
    const block = closureOf(state.tick && state.tick.market);
    const now = block ? estimatedNow() : null;
    if (now === null || now < block.closes_at || now >= block.reopens_at) {
      return { open: true };
    }
    return {
      open: false,
      closesAt: block.closes_at,
      reopensAt: block.reopens_at,
      kind: block.kind,
      lastPrice: isNum(block.last_price) ? block.last_price : null,
      lastTime: isNum(block.last_time) ? block.last_time : null,
    };
  }

  /* «12.28 07:00-д нээгдэнэ» (the date only when it is another day); '' while the market is open. */
  function reopenWords() {
    const market = marketState();
    return market.open ? '' : fmtStamp(market.reopensAt, estimatedNow()) + '-д нээгдэнэ';
  }

  /* Seconds from one moment to a later one, without the closures the page knows of. */
  function marketSeconds(from, to) {
    let left = to - from;
    for (const c of knownClosures()) {
      left -= Math.max(0, Math.min(to, c.reopens_at) - Math.max(from, c.closes_at));
    }
    return left;
  }

  /* When the candle that opens at `open` ends: by the clock, or at the market's close when the closure takes the rest of it. */
  function candleEnd(open, tf) {
    const end = nextOpen(open, tf);
    for (const c of knownClosures()) {
      if (c.closes_at > open && c.closes_at < end && c.reopens_at >= end) {
        return c.closes_at;
      }
    }
    return end;
  }

  /*
   * How far a moment from the newest candle's open on lies from that candle's left edge, in candles. Closed hours take
   * no room: a moment in them stays on the candle's right edge (1), however long the closure is.
   */
  function slotsTo(time, tf) {
    const open = chart.bars[chart.bars.length - 1].time;
    const end = nextOpen(open, tf);
    if (time < end) {
      return time < candleEnd(open, tf) ? (time - open) / (end - open) : 1;
    }
    return 1 + marketSeconds(end, time) / (end - open);
  }

  /* How many of the loaded candles open at or before a moment. */
  function barsUpTo(time) {
    let lo = 0;
    let hi = chart.bars.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (chart.bars[mid].time <= time) { lo = mid + 1; } else { hi = mid; }
    }
    return lo;
  }

  /* Whether the market was closed at a moment: a closure the page knows of, or a place where the chart joins two candles. */
  function closedAt(time) {
    if (knownClosures().some(function (c) { return c.closes_at <= time && time < c.reopens_at; })) {
      return true;
    }
    const at = barsUpTo(time);
    const next = chart.bars[at];
    return at > 0 && Boolean(next) && next.joined === true && time >= nextOpen(chart.bars[at - 1].time, chart.loadedTf);
  }

  /*
   * The candle a moment is marked on: its own; when that one is not on the chart because the market was closed then, the
   * last candle before it. null when the chart does not hold the moment (before its first candle, or missing data).
   */
  function candlePlace(time, tf) {
    const own = candleOpen(time, tf);
    if (chart.index.has(own)) {
      return own;
    }
    const at = barsUpTo(time);
    return at > 0 && closedAt(time) ? chart.bars[at - 1].time : null;
  }

  /*
   * The market closed or reopened by the page's own clock (the watchdog looks every second): what says so or depends on
   * it is drawn again without waiting for the next tick.
   */
  function noteMarketTurn() {
    const open = marketState().open;
    if (open === view.marketOpen) {
      return;
    }
    view.marketOpen = open;
    renderLive(); // the price, the card and the chart's note; the chip and the price label follow in the watchdog
    if (chart.loadedTf === chart.tf && !chart.bars.length) {
      chartMessage(emptyChartWords(chart.tf));
    }
    safe(updateMarkers);
    safe(requestPositionRedraw); // the boxes and the layers: the canvas is painted again
    safe(syncForecast); // the forecast, the cone and the week panel go, or come back with their next answers
  }

  // ------------------------------------------------------------------ network

  class AuthError extends Error {}

  function goLogin() {
    if (state.leaving) {
      return;
    }
    state.leaving = true;
    closeStream();
    closeChartStream();
    if (state.snap === null) {
      window.location.assign('/login'); // never got in: nothing was running that could stop
      return;
    }
    // The session ran out under an open dashboard. From here on this page announces
    // nothing, so it says so first: a notification, the alert sound, and the login
    // page's own title and message.
    safe(function () {
      pushNotice(
        'TradePilot · Нэвтрэх хугацаа дууссан',
        'Мэдэгдэл зогслоо. Дахин нэвтэртэл шинэ дохио энэ хөтчид мэдэгдэхгүй.',
        'tradepilot-session'
      );
      beep('alert');
    });
    state.leaveTimer = window.setTimeout(function () {
      state.leaveTimer = null;
      window.location.assign('/login?expired=1');
    }, LEAVE_AFTER_MS);
  }

  async function request(path, options) {
    const settings = Object.assign(
      { credentials: 'same-origin', cache: 'no-store', headers: { Accept: 'application/json' } },
      options || {}
    );
    const response = await fetch(path, settings);
    if (response.status === 401) {
      goLogin();
      throw new AuthError('login required');
    }
    return response;
  }

  /*
   * GET and parse. A request or a body that stalls is given up after REQUEST_TIMEOUT_MS and
   * fails like any other, so nothing that waits for it (the next snapshot, the next candle
   * load) is blocked for good. The time limit does not depend on the browser honouring the abort.
   */
  async function getJSON(path) {
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    let timer = null;
    const limit = new Promise(function (resolve, reject) {
      timer = window.setTimeout(function () {
        if (controller) {
          controller.abort();
        }
        reject(new Error('timeout'));
      }, REQUEST_TIMEOUT_MS);
    });
    const answer = (async function () {
      const response = await request(path, controller ? { signal: controller.signal } : undefined);
      if (!response.ok) {
        const failure = new Error('HTTP ' + response.status);
        failure.status = response.status;
        const wait = Number(response.headers && response.headers.get ? response.headers.get('Retry-After') : NaN);
        failure.retryAfter = isNum(wait) && wait >= 0 ? wait : null; // a 503 says when to ask again
        try {
          // {"detail": {"code": "journal_unavailable"}}: the reason, as a code the page has words for.
          const data = await response.json();
          const detail = data && data.detail;
          if (detail && typeof detail === 'object' && typeof detail.code === 'string' && detail.code.length <= 40) {
            failure.code = detail.code;
          }
        } catch (error) {
          /* no JSON body */
        }
        throw failure;
      }
      return response.json();
    })();
    answer.catch(function () {
      /* a failure that comes after the time limit was already reported as a timeout */
    });
    try {
      return await Promise.race([answer, limit]);
    } finally {
      window.clearTimeout(timer);
    }
  }

  /*
   * Fetch /api/state. Never two at once: a change that arrives while one is
   * on its way is answered by one more fetch afterwards, and only if the
   * snapshot that came back is still not the version the stream reports.
   */
  async function refreshSnapshot() {
    if (state.leaving) {
      return;
    }
    if (snapshotJob.busy) {
      snapshotJob.queued = true;
      return;
    }
    snapshotJob.busy = true;
    if (snapshotJob.timer !== null) {
      window.clearTimeout(snapshotJob.timer);
      snapshotJob.timer = null;
    }
    try {
      for (let round = 0; round < 2; round += 1) {
        snapshotJob.queued = false;
        const snap = await getJSON('/api/state');
        if (!snapshotShape(snap)) {
          // Not a snapshot: a failure (the sections on screen stay, marked «Хуучирсан»), never «no signals».
          throw new Error('snapshot: not the expected answer');
        }
        snapshotJob.retryAt = 0;
        snapshotJob.fails = 0;
        applySnapshot(snap);
        snapshotJob.okServer = nowSeconds();
        if (!snapshotJob.queued || !state.tick || state.tick.v === state.snapV) {
          break;
        }
      }
    } catch (error) {
      snapshotJob.retryAt = Date.now() + SNAPSHOT_PAUSE_MS; // the ticks ask again, but not every two seconds
      if (!(error instanceof AuthError)) {
        snapshotJob.fails += 1;
        if (window.console && console.warn) {
          console.warn('snapshot:', error);
        }
      }
    } finally {
      snapshotJob.busy = false;
      snapshotJob.queued = false;
    }
    if (snapshotJob.fails > 0 && !state.leaving) {
      // Asked again by a timer, not by the next tick: with a slow poll that tick is far away,
      // and without a stream it never comes.
      snapshotJob.timer = window.setTimeout(function () {
        snapshotJob.timer = null;
        refreshSnapshot();
      }, SNAPSHOT_PAUSE_MS);
      safe(checkTickSignal); // no snapshot to be had: a new signal is announced from the tick's own card
    }
    safe(renderCardNotes); // says so after a few failures in a row, and stops saying so after a success
    safe(renderSnapStatus); // the log, the alerts, the reasons, the tiles and the status cards say so too
  }

  /* A /api/state answer the page can draw from: its version, the log and the alerts (lists, maybe empty). */
  function snapshotShape(snap) {
    return Boolean(snap) && typeof snap === 'object' && isNum(snap.v) && Array.isArray(snap.log) && Array.isArray(snap.alerts);
  }

  /*
   * Whether the snapshot's sections say that /api/state fails: before any snapshot from the first failure on (there
   * is nothing to show but «Ачаалж байна» otherwise, and that would be wrong), with one on screen after
   * SNAPSHOT_FAILS_SHOWN failures in a row.
   */
  function snapshotFailing() {
    return snapshotJob.fails >= (state.snap ? SNAPSHOT_FAILS_SHOWN : 1);
  }

  /* The line of a snapshot section while /api/state fails ('' while it does not): «Хуучирсан · сүүлд амжилттай
     HH:MM» over an earlier snapshot, else what failed; the section adds «Дахин оролдох» (refreshSnapshot). */
  function snapshotStatusText(short) {
    if (!snapshotFailing()) {
      return '';
    }
    const when = 'Хуучирсан · сүүлд амжилттай ' + (isNum(snapshotJob.okServer) ? fmtStamp(snapshotJob.okServer, estimatedNow()) : DASH);
    if (short) {
      return state.snap ? when : 'Серверээс авч чадсангүй.'; // a tile: the words that fit
    }
    const times = snapshotJob.fails > 1 ? ' ' + snapshotJob.fails + ' удаа дараалан' : '';
    if (state.snap) {
      return when + '. Серверийн төлөвийг (/api/state)' + times + ' авч чадсангүй; доорх нь өмнөх хариу. Автоматаар дахин оролдоно.';
    }
    return 'Серверийн төлөвийг (/api/state)' + times + ' авч чадсангүй. Автоматаар дахин оролдоно.';
  }

  /* One snapshot section's status box (static markup: text span + «Дахин оролдох»), shown while /api/state fails. */
  function renderSnapBox(boxId, textId, hostId, short) {
    const text = snapshotStatusText(short);
    setText($(textId), text);
    show($(boxId), text !== '');
    const host = hostId ? $(hostId) : null;
    if (host) {
      host.classList.toggle('is-stale', text !== '' && Boolean(state.snap));
    }
  }

  /* Every part drawn from /api/state, after each attempt: what failed (and since when), or nothing. */
  function renderSnapStatus() {
    safe(renderLogStatus);
    safe(renderUptimeLine);
    safe(renderAlerts);
    safe(renderReasons);
    safe(renderRules);
    safe(renderEmail);
    safe(renderForecastEval);
    safe(renderDataStatus);
  }

  function applySnapshot(snap) {
    if (!snap || typeof snap !== 'object') {
      return;
    }
    state.snap = snap;
    state.snapV = snap.v;
    const offsetBefore = state.offset;
    if (isNum(snap.utc_offset_hours)) {
      state.offset = snap.utc_offset_hours;
    }
    if (typeof snap.symbol === 'string' && snap.symbol) {
      state.symbol = snap.symbol;
    }
    if (typeof snap.timeframe === 'string' && snap.timeframe) {
      state.timeframe = snap.timeframe;
    }
    if (snap.source && typeof snap.source === 'object') {
      if (state.source.name && (snap.source.name !== state.source.name || snap.source.symbol !== state.source.symbol)) {
        resetPositionFeed(true);
        resetRangeConeRequest();
        safe(syncRangeCone);
        safe(clearFocus);
        state.tick = null;
        safe(requestCandles);
      }
      state.source = { name: String(snap.source.name || ''), symbol: String(snap.source.symbol || '') };
      if (focus.row && feedMismatch(focus.feed)) safe(clearFocus);
    }

    // The snapshot starts with a tick of its own. Use it unless the stream already brought a newer one.
    if (!state.tick || !isNum(state.tick.now) || (isNum(snap.now) && snap.now >= state.tick.now)) {
      takeTick(snap, false);
    } else {
      renderLive();
    }
    renderSnapshotParts();
    safe(renderChartSignalStatus);
    safe(requestPositionRedraw);

    if (chart.series && chart.loadedTf && chart.shift !== state.offset * 3600) {
      // The display zone changed: the chart's times must move with it. A load that was to start the view afresh
      // (a new interval, the first load) and is still on its way is replaced by this one, which starts afresh too
      // (loadCandles keeps chart.resetPending); otherwise the view stays (the same candles at the same zoom).
      loadCandles(chart.loadedTf !== chart.tf || chart.resetPending);
    }
    if (offsetBefore !== state.offset) {
      safe(renderZoneParts); // the panels' times are in the display zone: drawn again now, not with their next answer
    }
    safe(function () {
      checkNotifications(snap);
    });
  }

  function takeTick(tick, fromStream) {
    state.tick = tick;
    state.tickWall = Date.now();
    state.tickMono = performance.now();
    if (fromStream) {
      state.reconnecting = false;
    }
    if (state.lost) {
      state.lost = false;
      state.lostSince = 0;
      if (notif.lostSaid) {
        notif.lostSaid = false;
        pushNotice('TradePilot · Холбоо сэргэлээ', 'Хуудас сервертэй дахин холбогдлоо.', 'tradepilot-link');
      }
    }
    renderLive();
    safe(renderSelectiveBanner); // here too: the ticks alone must say it while the snapshot fails (audit K4)
    safe(function () {
      applyBars(tick.bars);
    });
    safe(syncPriceLines);
    safe(requestPositionRedraw);
    safe(syncForecast); // a candle may have closed: the forecast made before it must go
  }

  function onTick(tick) {
    if (!tick || typeof tick !== 'object') {
      return;
    }
    takeTick(tick, true);
    if (tick.v !== state.snapV && Date.now() >= snapshotJob.retryAt) {
      refreshSnapshot(); // the snapshot changed: reasons, log, tiles, alerts, markers
    }
    safe(checkTickSignal);
  }

  // The stream. EventSource reconnects by itself; a new one is made only when the old one is closed.

  function openStream() {
    if (state.leaving || typeof window.EventSource !== 'function') {
      return;
    }
    if (stream.source && stream.source.readyState !== window.EventSource.CLOSED) {
      return;
    }
    let source;
    try {
      source = new window.EventSource('/api/stream');
    } catch (error) {
      scheduleReopen();
      return;
    }
    stream.source = source;

    source.addEventListener('open', function () {
      if (stream.source !== source) {
        return;
      }
      stream.delay = 2000;
      if (stream.broken) {
        stream.broken = false;
        requestCandles(); // ticks were missed: load the candles again
        refreshSnapshot();
      }
    });

    source.addEventListener('tick', function (event) {
      if (stream.source !== source) {
        return;
      }
      let tick;
      try {
        tick = JSON.parse(event.data);
      } catch (error) {
        return;
      }
      onTick(tick);
    });

    source.addEventListener('error', function () {
      if (stream.source !== source) {
        return;
      }
      stream.broken = true;
      state.reconnecting = true;
      safe(renderStatus);
      if (source.readyState === window.EventSource.CLOSED) {
        scheduleReopen(); // the browser gave up (a 401 or another error answer)
      }
    });
  }

  function closeStream() {
    if (stream.timer !== null) {
      window.clearTimeout(stream.timer);
      stream.timer = null;
    }
    if (stream.source) {
      stream.source.close();
      stream.source = null;
    }
  }

  function scheduleReopen() {
    if (stream.timer !== null || state.leaving) {
      return;
    }
    stream.timer = window.setTimeout(async function () {
      stream.timer = null;
      await refreshSnapshot(); // goes to /login when the session has ended
      openStream();
    }, stream.delay);
    stream.delay = Math.min(stream.delay * 2, 15000);
  }

  /* Close a stream that looks open but delivers nothing, then open one again. */
  function restartStream() {
    if (state.leaving) {
      return;
    }
    stream.restartedAt = Date.now();
    closeStream();
    stream.broken = true;
    state.reconnecting = true;
    openStream();
  }

  function checkStream() {
    if (state.leaving) {
      return;
    }
    const source = stream.source;
    if (!source || source.readyState === window.EventSource.CLOSED) {
      if (stream.timer === null) {
        stream.broken = true;
        openStream();
      }
    } else if (state.lost && source.readyState === window.EventSource.OPEN && Date.now() - stream.restartedAt > 15000) {
      restartStream();
    }
  }

  /* Ticks come once per poll interval, so "no tick" means lost only after a few of those. */
  function lostAfterMs() {
    // The interval comes with every tick, so the limit is right even when no snapshot could be had.
    let poll = 0;
    if (state.tick && isNum(state.tick.poll_seconds)) {
      poll = state.tick.poll_seconds;
    } else if (state.snap && isNum(state.snap.poll_seconds)) {
      poll = state.snap.poll_seconds;
    }
    return Math.max(LOST_AFTER_MS, 3 * poll * 1000);
  }

  function watchdog() {
    const idle = idleMs();
    if (idle > lostAfterMs()) {
      if (!state.lost) {
        state.lost = true;
        state.lostSince = Date.now();
        renderLive();
      } else {
        safe(renderStatus); // the seconds in the pill keep counting
      }
      safe(syncForecast); // no forecast is shown over candles that no longer move
      if (state.tick && !notif.lostSaid && Date.now() - state.lostSince > NOTIFY_LOST_AFTER_MS) {
        notif.lostSaid = true;
        pushNotice(
          'TradePilot · Холбоо тасарсан',
          'Хуудас сервертэй холбогдож чадахгүй байна. Шинэ дохио энд харагдахгүй.',
          'tradepilot-link'
        );
        beep('alert');
      }
      const source = stream.source;
      if (!source || source.readyState === window.EventSource.CLOSED) {
        checkStream();
      } else if (
        source.readyState === window.EventSource.OPEN &&
        idle > SILENT_STREAM_MS &&
        Date.now() - stream.restartedAt > SILENT_STREAM_MS
      ) {
        restartStream();
      }
    }
    if (chart.series && chart.loadedTf !== chart.tf) {
      requestCandles(); // a load of the candles failed: keep trying
    }
    safe(checkChartStream);
    safe(noteMarketTurn); // the market closed or reopened by the clock
    safe(finishLastCandle);
    safe(renderLiveState); // live / by polling / late / down / closed, judged by the clock as well
    safe(updatePriceLabel); // the time left until the newest candle closes
    safe(renderClock);
    safe(paintTitle); // a flag in the tab title ends by the clock, with or without ticks
    safe(panelTick); // outcomes, swing, backtest: asked again when due (no timer of their own)
    safe(renderSwing); // «Хуучирсан» follows the feed and the clock (drawn again only when it changes)
    safe(renderDirectionSelection); // the backend only admits a selection in its first live minute
    safe(renderNewsClock); // the news countdowns and the window banner follow the clock
    safe(renderDataStatus); // «Өгөгдлийн төлөв» while «Тохиргоо» shows (the feed's age moves each second)
  }

  // ------------------------------------------------------- live parts (ticks)

  function renderLive() {
    safe(renderStatus);
    safe(renderClock);
    safe(renderPrice);
    safe(renderCard);
    safe(renderChartNote);
    safe(paintTitle);
  }

  function renderStatus() {
    const pill = $('status-pill');
    const text = $('status-text');
    const tick = state.tick;
    let kind = 'starting';
    let label = 'Ачаалж байна';

    if (state.lost) {
      kind = 'lost';
      label = tick
        ? 'Сервертэй холбоо тасарсан · ' + agoText(idleMs() / 1000)
        : 'Сервертэй холбоо тасарсан';
    } else if (!tick) {
      kind = 'starting';
    } else if (state.reconnecting) {
      kind = 'wait';
      label = 'Дахин холбогдож байна';
    } else if (!marketState().open && (tick.feed === 'ok' || tick.feed === 'late')) {
      kind = 'closed'; // the feed's price is the source's own, which trades on: not the one beside this
      label = 'Зах зээл хаалттай';
    } else if (tick.feed === 'ok') {
      kind = 'ok';
      label = 'Хэвийн · ханш ' + Math.max(0, Math.round(tick.age || 0)) + ' сек өмнө';
    } else if (tick.feed === 'late') {
      kind = 'late';
      label = 'Анхаарах · ханш ' + Math.max(0, Math.round(tick.age || 0)) + ' сек өмнө';
    } else if (tick.feed === 'down') {
      kind = 'down';
      label = 'Зогссон · ханш ' + Math.max(1, Math.floor((tick.age || 0) / 60)) + ' мин өмнө';
    }

    const className = 'status-pill is-' + kind;
    if (pill.className !== className) {
      pill.className = className;
    }
    setText(text, label);
    // The same state, shorter, in the chart's header (it stays in view in full screen).
    const chip = $('chart-feed');
    if (chip) {
      const chipClass = 'feed-chip is-' + kind;
      if (chip.className !== chipClass) {
        chip.className = chipClass;
      }
      setText($('chart-feed-text'), pick(FEED_SHORT, kind) || label);
      if (chip.title !== label) {
        chip.title = label;
      }
    }

    if (kind !== state.statusKind) {
      const before = state.statusKind;
      state.statusKind = kind;
      if (before !== null && pick(STATUS_WORDS, kind) && before !== 'starting') {
        announce(pick(STATUS_WORDS, kind));
      }
    }
  }

  function renderClock() {
    const now = estimatedNow();
    const node = $('clock');
    if (now === null) {
      setText(node, DASH);
      return;
    }
    const text = fmtDateTime(now);
    if (node.textContent !== text) {
      node.textContent = text;
      node.setAttribute('datetime', new Date(Math.floor(now / 60) * 60000).toISOString());
    }
    setText($('clock-zone'), state.offset === 8 ? 'Улаанбаатар' : 'UTC' + fmtSigned(state.offset, 0));
  }

  /*
   * The price the page shows, and never an old one without saying so: {price, kind, words, held, at}. kind: '' (now), 'down'
   * (not now), 'warn' (some seconds old), 'closed' (gold's market is closed). held: it is the last price of the market's
   * open hours, not the source's own, which trades on; at: that price's time, else null. A lost server and a feed that is down keep their words while it
   * is closed; their «сүүлд» then names the time of the price shown.
   */
  function shownPrice(tick) {
    // The server sends last_price while the tick's own price is from before the last opening: the market is closed, or
    // the source is away since. It stays when the page's clock passes the opening too (the server is lost, or the next
    // tick is not here yet).
    const block = closureOf(tick.market);
    const held = block !== null && isNum(block.last_price);
    const at = held && isNum(block.last_time) ? block.last_time : null; // the time that belongs to the held price
    const now = estimatedNow();
    const shown = { price: held ? block.last_price : tick.price, kind: '', words: '', held: held, at: at };
    if (!isNum(shown.price)) {
      return shown;
    }
    if (state.lost) {
      shown.kind = 'down';
      shown.words = 'Одоогийн ханш биш · сүүлд ' + fmtStamp(at === null ? tick.now : at, now);
    } else if (tick.feed === 'down') {
      const card = tick.card || {};
      const since = at !== null ? at : isNum(card.last_time) ? card.last_time : tick.now - (tick.age || 0);
      shown.kind = 'down';
      shown.words = 'Одоогийн ханш биш · сүүлд ' + fmtStamp(since, tick.now);
    } else if (!marketState().open) {
      shown.kind = 'closed';
      shown.words = 'Зах зээл хаалттай' + (at === null ? '' : ' · сүүлийн ханш ' + fmtStamp(at, now));
    } else if (held) {
      shown.kind = 'warn';
      shown.words = 'сүүлийн ханш' + (at === null ? '' : ' ' + fmtStamp(at, now));
    } else if (tick.feed === 'late') {
      shown.kind = 'warn';
      shown.words = Math.round(tick.age || 0) + ' сек өмнөх ханш';
    }
    return shown;
  }

  function renderPrice() {
    const tick = state.tick;
    const tile = $('price-tile');
    const flag = $('price-flag');
    if (!tick) {
      return;
    }
    const { price, kind, words, held } = shownPrice(tick);
    setText($('price-value'), fmtPrice(price));

    const quote = $('price-quote');
    if (marketState().open && !held && isNum(tick.bid) && isNum(tick.ask)) {
      setText($('price-bid'), 'Bid ' + fmtPrice(tick.bid));
      setText($('price-ask'), 'Ask ' + fmtPrice(tick.ask));
      show(quote, true);
    } else {
      show(quote, false);
    }

    tile.classList.toggle('is-stale', kind === 'down' || kind === 'closed');
    const head = $('chart-price');
    if (head) {
      setText(head, fmtPrice(price));
      head.classList.toggle('is-stale', kind !== '');
      const title = kind ? words : 'Эх үүсвэрийн сүүлийн ханш (брокерын Bid / Ask биш)';
      if (head.title !== title) {
        head.title = title;
      }
    }
    const key = kind + '|' + words;
    if (key !== view.flagKey) {
      view.flagKey = key;
      if (!kind) {
        flag.replaceChildren();
        flag.hidden = true;
      } else {
        flag.className = 'flag flag-' + kind;
        flag.replaceChildren(icon(kind === 'closed' ? 'clock' : 'warn', 13, 2.2), el('span', null, words));
        flag.hidden = false;
      }
    }
  }

  /* The server's clock now, or this browser's while no tick has come (UTC seconds either way). */
  function nowSeconds() {
    const now = estimatedNow();
    return now === null ? Date.now() / 1000 : now;
  }

  /*
   * «Хуучирсан · сүүлд амжилттай 16:30:05.»: the candles on screen are kept after a failure, and the
   * words say from when they are (chart.okAt, the last candle answer drawn). '' without candles.
   */
  function chartStaleWords() {
    if (!chart.bars.length || chart.loadedTf !== chart.tf) {
      return '';
    }
    return isNum(chart.okAt)
      ? ' Хуучирсан · сүүлд амжилттай ' + fmtStampSec(chart.okAt, estimatedNow()) + '.'
      : ' Хуучирсан.';
  }

  /* «Дахин оролдох» under the chart: the candles are loaded again now (the automatic retries go on as well). */
  function retryChart() {
    if (!chart.series || chart.loading || state.leaving || Date.now() - chart.startedAt < 1000) {
      return; // a load is on its way (or just was): one click is one request, never a burst
    }
    chart.retryAt = 0; // the reader asked: the wait after a 503 (at most 60 s) is not waited out
    loadCandles(chart.loadedTf !== chart.tf);
    safe(renderChartNote);
  }

  /*
   * What the reader must know about the candles on screen: one note per fact, the worst first. A failure
   * never empties the chart: the candles stay, marked «Хуучирсан» with the time of the last good answer,
   * and a note about a failed request carries «Дахин оролдох».
   */
  function renderChartNote() {
    const host = $('chart-notes');
    const tick = state.tick;
    const market = marketState();
    const notes = []; // [kind, icon, words, action]: action 'retry' adds «Дахин оролдох» (retryChart)
    const own = liveState().kind; // the chart's own candles: another timeframe can move while the feed is down
    const kept = chartStaleWords();
    const shown = chart.bars.length > 0 && chart.loadedTf === chart.tf;
    if (state.lost && tick) {
      // The page reconnects by itself (the stream, the snapshot). A history load that failed can be asked again.
      notes.push([
        'down',
        'warn',
        'Сервертэй холбоо тасарсан. График шинэчлэгдэхгүй байна.' + kept + ' Хуудас өөрөө дахин холбогдож байна.',
        chart.loadError ? 'retry' : null,
      ]);
    } else if (tick && tick.feed === 'down' && market.open && (chart.tf === state.timeframe || own === 'late' || own === 'down')) {
      // The server's own feed is down: a new request here cannot bring a newer candle. A history load that
      // failed as well is said too, with «Дахин оролдох» (that request can be made again). While the market is
      // closed the chart misses nothing by it: the status and the price say it.
      notes.push([
        'down',
        'warn',
        'Ханш тасарсан. Сүүлийн лаа шинэчлэгдэхгүй байна.' + kept +
          (chart.loadError ? ' Графикийн түүхийг шинэчилж чадсангүй: ' + panelErrorText(chart.loadError) : ''),
        chart.loadError ? 'retry' : null,
      ]);
    } else if (chart.unavailable) {
      // A 503 or the stream's "unavailable": the source gives nothing right now. Not "too short a history".
      notes.push([
        'down',
        'warn',
        'Эх үүсвэр ' + chart.tf + ' лааг одоогоор өгөхгүй байна (түр саатал).' +
          (shown ? ' Дэлгэц дээрх сүүлийн лаа шинэчлэгдэхгүй байна.' + kept : '') +
          ' Дахин оролдож байна.',
        'retry',
      ]);
    } else if (chart.tailFails >= TAIL_FAILS_SHOWN) {
      notes.push([
        'down',
        'warn',
        chart.tf + ' лааг эх үүсвэрээс авч чадахгүй байна. Сүүлийн лаа шинэчлэгдэхгүй байна.' + kept,
        'retry',
      ]);
    } else if (chart.loadError) {
      // A full load failed (no answer in time, no connection, an error code, an answer of the wrong shape).
      notes.push([
        'down',
        'warn',
        shown
          ? 'Графикийн түүхийг шинэчилж чадсангүй: ' + panelErrorText(chart.loadError) + kept + ' Дахин оролдож байна.'
          : chart.tf + ' лааны түүхийг татаж чадсангүй: ' + panelErrorText(chart.loadError) + ' Дахин оролдож байна.',
        'retry',
      ]);
    }
    const broken = notes.length > 0;
    const info = chart.loadedTf === chart.tf ? chart.info : null;
    if (info && info.gaps > 0) {
      notes.push([
        'warn',
        'warn',
        'Энэ хугацааны өгөгдөл ' + info.gaps + ' газарт тасарсан. Тасарсан хэсэгт лаа зураагүй.',
      ]);
    }
    if (info && info.history === 'short') {
      notes.push([
        'warn',
        'clock',
        'Түүх богино: эх үүсвэрт ' + chart.tf + ' хугацааны ердөө ' + chart.bars.length + ' лаа байна.' +
          (info.partialFirst ? ' Эхний лаа бүтэн биш: түүх тэр хугацааны дундаас эхэлсэн.' : ''),
      ]);
    }
    if (info && info.mixed > 0) {
      notes.push(['warn', 'warn', info.mixed + ' лаанд хаалттай цагийн арилжаа орсон байж болно: түүх дутуу.']);
    }
    if (!market.open && state.source.name) {
      // The chart stands still: since when, until when, and that the source's own trading of these hours is left out.
      const now = estimatedNow();
      const why = pick(CLOSURE_WORDS, market.kind);
      notes.push([
        'warn',
        'clock',
        'Зах зээл хаалттай' + (why ? ' (' + why + ')' : '') + '. График ' + fmtStamp(market.closesAt, now) +
          '-д зогссон, ' + fmtStamp(market.reopensAt, now) + '-д нээгдэхэд үргэлжилнэ. Хаалттай үеийн ' + sourceFull() +
          '-ийн арилжааг графикт зурахгүй. Цагийн хуваарь брокерынхоос өөр байж болно.',
      ]);
    } else if (!broken && tick && tick.market_closed === true && !closureOf(tick.market) && state.source.name) {
      // A closed market without the block: the server left nothing out, so these are the source's trades of now.
      notes.push([
        'warn',
        'clock',
        'Брокерын зах зээл хаалттай байж магадгүй. Энэ үеийн лаа нь ' +
          sourceFull() +
          '-ийн бодит арилжааны ханш (амралтын өдөр ч арилжаалагддаг), брокерын ханш биш.',
      ]);
    }
    const key = notes
      .map(function (note) {
        return note[0] + note[2] + (note[3] || '');
      })
      .join('|');
    if (key === view.chartNoteKey) {
      return;
    }
    view.chartNoteKey = key;
    host.replaceChildren.apply(
      host,
      notes.map(function (note) {
        return noteNode(note[0], note[1], note[2], note[3] === 'retry' ? retryChart : null);
      })
    );
    host.hidden = notes.length === 0;
  }

  // -------------------------------------------------------------- signal card

  /* Why an email did not go out, from the kind of failure the server kept (never an address). */
  function emailReasonText(reason) {
    if (typeof reason !== 'string' || reason === '') {
      return 'шалтгаан тодорхойгүй';
    }
    if (/timeout/i.test(reason)) {
      return 'мэйл сервер хугацаандаа хариу өгсөнгүй';
    }
    if (reason === 'SMTPAuthenticationError') {
      return 'мэйл сервер нэвтрэлтийг хүлээж авсангүй (хэрэглэгч, нууц үгийг шалгана уу)';
    }
    if (/^SMTP/.test(reason)) {
      return 'мэйл сервер татгалзсан (' + reason + ')';
    }
    return 'алдаа: ' + reason;
  }

  /* The signal card's email chip: sent only after the mail server took it (docs/WEB.md). */
  function emailChip(email) {
    if (!email || typeof email !== 'object') {
      return null;
    }
    switch (email.status) {
      case 'sent':
        return chipNode('И-мэйл илгээгдсэн', '', 'check', 'Мэйл сервер хүлээн авсан.');
      case 'pending':
        return chipNode('И-мэйл илгээж байна', '', 'clock', 'Мэйл сервер хариу өгөхийг хүлээж байна.');
      case 'failed':
        return chipNode('И-мэйл илгээгдсэнгүй', 'warn', 'warn', emailReasonText(email.reason));
      case 'not_configured':
        return chipNode('И-мэйл тохируулаагүй', '', null, 'Дохио зөвхөн энэ хуудсанд, хөтчийн мэдэгдлээр гарна.');
      default:
        return null;
    }
  }

  function chipNode(text, variant, iconName, title) {
    const chip = el('div', variant ? 'chip chip-' + variant : 'chip');
    if (iconName) {
      chip.appendChild(icon(iconName, 14, 2));
    }
    const label = el('span', null, text);
    chip.appendChild(label);
    if (title) {
      chip.title = title;
    }
    chip.label = label;
    return chip;
  }

  function sideRow(iconName, tone, title, isSide, subNode) {
    const row = el('div', 'side-row');
    const box = el('div', 'side-icon tone-' + tone);
    box.setAttribute('aria-hidden', 'true');
    box.appendChild(icon(iconName, 28, isSide || iconName === 'pause' ? 2.4 : 2));
    const text = el('div', 'side-text');
    text.appendChild(el('div', 'side-title tone-' + tone + (isSide ? ' is-side' : ''), title));
    if (subNode) {
      text.appendChild(subNode);
    }
    row.append(box, text);
    return row;
  }

  function boxNode(children, extraClass) {
    const box = el('div', extraClass ? 'box ' + extraClass : 'box');
    box.append.apply(box, children);
    return box;
  }

  function footNode(lines) {
    const foot = el('div', 'card-foot');
    for (const line of lines) {
      foot.appendChild(typeof line === 'string' ? el('div', null, line) : line);
    }
    return foot;
  }

  function condNode(condition, short) {
    const names = pick(CONDITIONS, condition.id);
    const node = el('span', short ? 'cond is-short' : 'cond');
    node.appendChild(el('span', null, names ? (short ? names.short : names.long) : String(condition.id)));
    node.appendChild(el('span', 'cond-value val-' + toneOf(condition.value), fmtScore(condition.value)));
    return node;
  }

  function metaText(reasons) {
    return (
      'H1 оноо ' + fmtScore(reasons.h1_score) +
      ' · RSI ' + (isNum(reasons.rsi) ? reasons.rsi.toFixed(1) : DASH) +
      ' · ATR ' + fmtPrice(reasons.atr)
    );
  }

  /* The reasons of the snapshot, when they belong to the candle this card is about. */
  function reasonsFor(card) {
    const reasons = state.snap && state.snap.reasons;
    if (reasons && reasons.candle_close === card.candle_close && Array.isArray(reasons.conditions)) {
      return reasons;
    }
    return null;
  }

  /*
   * The sentence on earlier signals that are still open in the simulation ('' when there is nothing to say): a repeat
   * with its count, or, for a signal the server counts as one of a run, that the count could not be had. A failed or
   * missing answer is never «none open».
   */
  function repeatSentence(row, about) {
    if (!about.open) {
      return row.run > 1
        ? 'Өмнөх ' + row.side + ' симуляцаар нээлттэй эсэхийг ' + (about.failed ? 'шалгаж чадсангүй.' : 'шалгаж байна.')
        : '';
    }
    return about.open.same === 0 ? '' : 'Ижил чиглэлийн давталт: өмнөх ' + about.open.same + ' ' + row.side +
      ' симуляцаар нээлттэй хэвээр' + (about.fresh ? '' : ' (сүүлийн тооцоогоор)') + '.';
  }

  /*
   * What assistive technology is still to be told of a repeat ('' for nothing): the count once per signal, as soon as
   * the rows show one, also when they come after the card; that the count could not be had once as well, which does not
   * keep the count from being told later. «шалгаж байна» is not told: the answer follows.
   */
  function repeatToTell(card) {
    const about = signalJournal(card);
    const words = about.open || about.failed ? repeatSentence(card, about) : '';
    const last = view.repeatSaid;
    const told = last && last.time === card.time ? last : { time: card.time, count: false, failure: false };
    if (!words || told.count || (!about.open && told.failure)) {
      return '';
    }
    told[about.open ? 'count' : 'failure'] = true;
    view.repeatSaid = told;
    return words;
  }

  /*
   * What the card says of its announcement, by the signal's own journal row: that this run of the server did not announce
   * it (`email` null, docs/WEB.md), and that it was announced late. An older server sends no `email`: nothing is said.
   * A replayed row does not prove that nobody was told (an earlier run that could not write its journal leaves the same
   * row), nor that the server was down (one in selective mode does too): only that no announcement is on record.
   */
  function announcedLines(card, own, now) {
    const origin = own ? own.origin : null;
    const lines = [];
    if (card.email === null) {
      lines.push(
        origin === 'live' ? 'Энэ дохиог ' + (isNum(own.decided_at) ? fmtStamp(own.decided_at, now) + '-д ' : '') +
            'зарласан. Сервер дараа нь дахин ассан.' :
          origin === 'replay' ? 'Энэ дохиог зарласан тухай бүртгэл алга: түүхээс дахин тооцсон.' :
            origin === 'late' ? 'Энэ дохиог зарлаагүй: шийдэх үед хугацаа нь дууссан байсан.' :
              'Сервер дахин ассаны дараа түүхээс тооцсон дохио. Өмнө зарласан эсэх нь тодорхойгүй.'
      );
    }
    if (origin === 'live' && own.decided_at - own.signal_time > LATE_AFTER_S) {
      lines.push('Хоцорч зарласан: лаа хаагдсанаас ' + Math.floor((own.decided_at - own.signal_time) / 60) + ' минутын дараа.');
    }
    return lines;
  }

  /* «Дараалсан 3 дахь SELL»: the server's own count of a run; null for the first of one. */
  function runChip(card) {
    return isNum(card.run) && card.run > 1
      ? chipNode(
        'Дараалсан ' + card.run + ' дахь ' + card.side,
        '',
        null,
        'Ижил чиглэлийн дохио дараалан ' + card.run + ' дахь удаагаа гарч байна.'
      )
      : null;
  }

  function buildSignal(card) {
    const buy = card.side === 'BUY';
    const dir = buy ? 1 : -1;
    const outside = card.state === 'outside_zone';
    const src = sourceName();
    const until = fmtClock(card.expires_at);
    const slText = fmtSigned(-dir * card.sl_distance);
    const tpText = fmtSigned(dir * card.tp_distance);
    const zoneText = fmtPrice(card.zone_low) + ' ' + EN_DASH + ' ' + fmtPrice(card.zone_high);
    const sideName = String(card.side);

    const sub = el('div', 'side-sub');
    // First what is happening (the side), then why in one line, then until when (the validity bar).
    const nodes = [sideRow(buy ? 'up' : 'down', outside ? 'muted' : buy ? 'up' : 'down', sideName, true, sub)];
    if (isNum(card.score)) {
      nodes.push(el('div', 'card-why', signalWhy(card)));
    }
    const told = [el('div', 'card-told'), el('div', 'card-told')]; // announcedLines, filled in by update()
    nodes.push.apply(nodes, told);

    const fill = el('div', outside ? 'bar-fill is-warn' : 'bar-fill');
    const bar = el('div', 'bar');
    bar.setAttribute('role', 'progressbar');
    bar.setAttribute('aria-label', 'Хүчинтэй хугацаа');
    bar.setAttribute('aria-valuemin', '0');
    bar.setAttribute('aria-valuemax', '100');
    bar.appendChild(fill);
    const untilNode = el('span', 'mono', until + ' хүртэл');
    const validityHead = el('div', 'validity-head');
    validityHead.append(el('span', null, 'Хүчинтэй хугацаа'), untilNode);
    const validity = el('div', 'validity');
    validity.append(validityHead, bar);
    // A repeat of an open position, under the bar in both zone states; its words follow the newest rows (update()).
    const repeatLines = [el('div', 'box-strong'), el('div', 'box-text'), el('div', 'box-text')];
    const repeat = boxNode(repeatLines, 'repeat-box');
    const run = runChip(card);

    let chip;
    const priceNode = el('span');
    const ageNode = el('span', 'zone-age');

    if (outside) {
      chip = chipNode('Бүсээс гарсан', 'soft-warn');
      const where = el('div', 'meta-line');
      where.append(priceNode);
      const chips = el('div', 'chips');
      chips.appendChild(gradeChip(card)); // the stored grade, outside the zone as well
      if (run) {
        chips.appendChild(run);
      }
      nodes.push(
        validity, repeat,
        chips,
        boxNode([
          el('div', 'box-strong', 'Ханш орох бүсээс гарсан. Хөөж орохгүй.'),
          el('div', 'box-text', 'Ханш бүсэд буцаж орвол ' + until + ' хүртэл хүчинтэй.'),
          where,
        ]),
        footNode(['Хугацаа дуусвал энэ дохио хүчингүй болно.', 'Санхүүгийн зөвлөгөө биш. Шийдвэрээ өөрөө гаргана.'])
      );
    } else {
      chip = chipNode('', 'up', 'clock');
      nodes.push(validity, repeat);

      const chips = el('div', 'chips');
      chips.appendChild(gradeChip(card));
      if (experimental()) {
        chips.appendChild(chipNode('Туршилтын дохио', 'warn'));
      }
      const mail = emailChip(card.email);
      if (mail) {
        chips.appendChild(mail);
      }
      if (run) {
        chips.appendChild(run);
      }
      nodes.push(chips);

      const zoneState = el('div', 'zone-state is-in');
      zoneState.append(icon('check', 14, 2.6), priceNode, ageNode);
      nodes.push(
        boxNode([
          el('div', 'box-label', 'Орох бүс · ' + src + ' ханшаар'),
          el('div', 'big-value', zoneText),
          zoneState,
        ])
      );

      const levels = el('div', 'levels');
      levels.append(
        levelBox('SL', 'Алдагдал зогсоох', 'down', slText, src, card.sl),
        levelBox('TP', 'Ашиг авах', 'up', tpText, src, card.tp)
      );
      nodes.push(levels);

      const howto = el('div', 'howto');
      const steps = el('ol', 'steps');
      steps.append(
        el(
          'li',
          null,
          'Ханш бүс дотор эсэхийг эндээс харна. Эндэх түвшнүүд ' + src + '-ийн ханшаар тул MT5-ийн ханштай шууд тулгахгүй.'
        ),
        el('li', null, 'SL, TP-г өөрийн орсон үнээс зайгаар нь тавина: SL' + NBSP + slText + ', TP' + NBSP + tpText + '.'),
        el('li', null, 'Ханш бүсээс гарсан эсвэл хугацаа дууссан бол хөөж орохгүй.')
      );
      howto.append(el('h3', 'label', 'Орох бол'), steps);
      nodes.push(howto, footNode(['Санхүүгийн зөвлөгөө биш. Шийдвэрээ өөрөө гаргана.']));
    }

    return {
      nodes: nodes,
      chip: chip,
      said: outside
        ? sideName + ' дохио. Ханш орох бүсээс гарсан.'
        : sideName + ' дохио. ' + until + ' хүртэл хүчинтэй.',
      update: function (tick) {
        const left = card.expires_at - tick.now;
        const words = countdownText(left);
        const share = card.valid_seconds > 0 ? Math.min(100, Math.max(0, (left / card.valid_seconds) * 100)) : 0;
        fill.style.width = share.toFixed(1) + '%';
        bar.setAttribute('aria-valuenow', String(Math.round(share)));
        bar.setAttribute('aria-valuetext', words);
        setText(sub, candleLine(card.time, tick.now) + (state.lost ? '' : ' · ' + ageWords(tick.now - card.time)));
        const about = signalJournal(card);
        announcedLines(card, about.own, tick.now).concat('', '').slice(0, 2).forEach(function (line, i) {
          setText(told[i], line);
          show(told[i], line !== '');
        });
        const same = about.open ? about.open.same : 0;
        const opposite = about.open ? about.open.opposite : 0; // should not happen: a plain sentence of its own
        [
          repeatSentence(card, about),
          same > 0 ? 'Ижил хэмжээгээр бүгдийг авбал нийт эрсдэл нэг арилжааныхаас ойролцоогоор ' + (same + 1) +
            ' дахин их болно.' : '',
          opposite > 0 ? 'Эсрэг чиглэлийн өмнөх ' + opposite + ' ' + (buy ? 'SELL' : 'BUY') + ' симуляцаар нээлттэй хэвээр' +
            (about.fresh ? '' : ' (сүүлийн тооцоогоор)') + '.' : '',
        ].forEach(function (line, i) {
          setText(repeatLines[i], line);
          show(repeatLines[i], line !== '');
        });
        show(repeat, repeatLines.some(function (line) { return !line.hidden; }));
        const shown = shownPrice(tick);
        const shut = !marketState().open;
        const last = shut || shown.held;
        if (outside) {
          setText(untilNode, until + ' хүртэл · ' + words);
          setText(priceNode, 'Орох бүс ' + zoneText + ' · ' + (last ? 'сүүлийн ханш ' : 'ханш ') + fmtPrice(shown.price) +
            (shut ? ' (зах зээл хаалттай)' : ''));
        } else {
          setText(chip.label, words);
          // «Дотор» is the server's word for the source's own price: not said of the last price before the close.
          setText(priceNode, !isNum(shown.price) ? 'Ханш ирээгүй байна' :
            (last ? 'Сүүлийн ханш: ' : 'Ханш бүс дотор: ') + fmtPrice(shown.price));
          setText(ageNode, shut ? '· зах зээл хаалттай' :
            tick.feed === 'late' ? '· ' + Math.round(tick.age || 0) + ' сек өмнөх ханш' : '');
        }
      },
    };
  }

  function levelBox(name, title, tone, distance, src, level) {
    const head = el('div', 'level-head');
    const label = el('span', 'level-name tone-' + tone, name);
    label.title = title;
    head.append(label, el('span', 'level-from', 'орсон үнээс'));
    const ref = el('div', 'level-ref');
    ref.append(src + ' ', el('span', 'mono', fmtPrice(level)));
    return boxNode([head, el('div', 'level-value', distance), ref], 'level');
  }

  /*
   * The card's first lines (the owner's UI map, 2026-12-04): what is happening (the title), why in one
   * line (the score against the ±3 threshold, or the filter that stopped it), and when it is checked
   * again. The score, the five conditions, the H1 score, RSI / ATR and the filter follow only in the
   * closed «Үндэслэл» under the card (renderReasons), never twice.
   */
  function signalWhy(card) {
    const buy = card.side === 'BUY';
    return (
      'Оноо ' + fmtScore(card.score) + ' / 5: ' + (buy ? 'BUY босго +3' : 'SELL босго ' + MINUS + '3') + ' хүрсэн' +
      (isNum(card.h1_score) ? ' · H1 оноо ' + fmtScore(card.h1_score) : '')
    );
  }

  function holdWhy(card) {
    if (!isNum(card.score)) {
      return 'Дүрмийн оноо хараахан тооцоологдоогүй.';
    }
    return 'Оноо ' + fmtScore(card.score) + ' / 5: BUY-д +3, SELL-д ' + MINUS + '3 хэрэгтэй, босгонд хүрээгүй.';
  }

  /* «Дараагийн шалгалт»: the line that says when the rule looks again (nextCheckText). */
  function nextCheckNode() {
    const line = el('div', 'card-next');
    line.appendChild(icon('clock', 14, 2.2));
    const words = el('span');
    line.appendChild(words);
    return { node: line, words: words };
  }

  function buildHold(card) {
    const sub = el('div', 'side-sub');
    const next = nextCheckNode();
    return {
      nodes: [sideRow('pause', 'muted', 'Дохио алга', false, sub), el('div', 'card-why', holdWhy(card)), next.node],
      chip: null,
      said: 'Дохио алга.',
      update: function (tick) {
        setText(sub, candleLine(card.candle_close, tick.now));
        setText(next.words, nextCheckText(card.next_check, tick.now));
      },
    };
  }

  function buildBlocked(card) {
    const code = String(card.code);
    const title = pick(BLOCK_TITLES, code) || code;
    const proposed = card.side === 'BUY' || card.side === 'SELL';
    const sub = el('div', 'side-sub');
    const next = nextCheckNode();

    let strong = proposed
      ? state.timeframe + ' дүрэм ' + card.side + ' санал болгосон ч дохио илгээгээгүй.'
      : 'Дохио илгээгээгүй.';
    let detail = '';
    if (code === 'SELECTIVE_ONLY') {
      detail = 'Шинэ симуляцын оролт, мэдэгдэлд 70%-ийн шалгуур хангасан дохио хэрэгтэй.';
    } else if (code === 'HTF_CONFLICT') {
      detail =
        'H1 оноо ' + fmtScore(card.h1_score) + ' байна. BUY-д H1 оноо +1 ба түүнээс дээш, SELL-д ' +
        MINUS + '1 ба түүнээс доош байх шаардлагатай.';
    } else if (code === 'MARKET_CLOSED') {
      detail = 'Брокерын зах зээл хаалттай цаг байна (ойролцоо цагийн хуваарь).';
    } else if (code === 'INSUFFICIENT_BARS') {
      if (proposed) {
        detail = 'H1 чигийг батлах лаа хүрэлцэхгүй байна.';
      } else {
        strong = 'Дүрмийг тооцоолох лаа хүрэлцэхгүй байна. Дохио илгээгээгүй.';
        detail = 'Лааны түүх хангалттай болмогц дүрэм ажиллана.';
      }
    } else if (code === 'STALE_FEED') {
      detail = 'Лаа хаагдах үед ханш хуучирсан байсан. Систем хуучин үнээр дохио гаргадаггүй.';
    } else {
      detail = 'Шүүлтүүр энэ саналыг зогсоосон.';
    }

    // What (the filter's name and what it did), why (its reason), when (the next check).
    return {
      nodes: [
        sideRow('stop', 'warn', title, false, sub),
        el('div', 'box-strong', strong),
        el('div', 'card-why', detail),
        next.node,
      ],
      chip: chipNode('Дохио илгээгээгүй', 'soft-warn'),
      said: title + '. Дохио илгээгээгүй.',
      update: function (tick) {
        setText(sub, candleLine(card.candle_close, tick.now));
        setText(next.words, nextCheckText(card.next_check, tick.now));
      },
    };
  }

  function buildExpired(card) {
    const sub = el('div', 'side-sub');
    const next = nextCheckNode();
    const side = card.side === 'BUY' || card.side === 'SELL' ? card.side + ' дохионы' : 'Дохионы';
    return {
      nodes: [
        sideRow('clock', 'muted', 'Дохионы хугацаа дууссан', false, sub),
        el('div', 'card-why', side + ' орох хугацаа дууссан. Хөөж орохгүй.'),
        next.node,
        el('div', 'box-text', 'Үр дүнг «Дохионы түүх»-ээс харна.'),
      ],
      chip: chipNode('Хугацаа дууссан', 'neutral'),
      said: 'Дохионы хугацаа дууссан.',
      update: function (tick) {
        setText(sub, candleLine(card.candle_close, tick.now));
        setText(next.words, nextCheckText(card.next_check, tick.now));
      },
    };
  }

  function buildFeedDown() {
    const sub = el('div', 'side-sub');
    const last = el('span', 'kv-value');
    const row = el('div', 'kv');
    row.append(el('span', null, 'Сүүлийн ханш'), last);
    const nodes = [
      sideRow('warn', 'down', 'Ханш тасарсан', false, sub),
      boxNode([
        el('div', 'box-strong', 'Ханш дахин ирэх хүртэл дохио гарахгүй.'),
        el('div', 'box-text', 'Систем хуучин үнээр дохио гаргадаггүй.'),
      ]),
      row,
    ];
    if (state.snap && state.snap.email === true) {
      const seconds = Number(state.snap.alert_after_seconds);
      const minutes = Number.isFinite(seconds) && seconds > 0 ? Math.max(1, Math.round(seconds / 60)) : 5;
      nodes.push(footNode([minutes + ' минут ханш ирэхгүй бол и-мэйлээр мэдэгдэнэ.']));
    }
    return {
      nodes: nodes,
      chip: chipNode('Зогссон', 'down', 'warn'),
      said: 'Ханш тасарсан. Дохио гарахгүй.',
      update: function (tick) {
        const card = tick.card || {};
        const age = isNum(card.age) ? card.age : tick.age || 0;
        const minutes = Math.floor(age / 60);
        // The source's own last price can be one of closed hours: the row then names the market's, as the tile does.
        const shown = shownPrice(tick);
        const price = shown.held ? shown.price : card.last_price;
        const at = shown.held ? shown.at : card.last_time;
        setText(sub, shown.held ? 'Эх үүсвэрээс ' + (minutes >= 1 ? minutes + ' минут' : Math.round(age) + ' секунд') + ' ханш ирээгүй' :
          'Сүүлийн ханш ' + (minutes >= 1 ? minutes + ' минутын өмнө' : Math.round(age) + ' секундын өмнө') + ' ирсэн');
        setText(last, isNum(price) ? fmtPrice(price) + (isNum(at) ? ' · ' + fmtStamp(at, tick.now) : '') : DASH);
      },
    };
  }

  function buildStarting() {
    return {
      nodes: [
        sideRow('clock', 'muted', 'Ханш ачаалж байна', false, el('div', 'side-sub', 'Лааны түүхийг эх үүсвэрээс татаж байна.')),
        boxNode([
          el('div', 'box-strong', 'Түүх ачаалж дуустал дохио гарахгүй.'),
          el('div', 'box-text', 'Ихэвчлэн хэдхэн секунд болно.'),
        ]),
      ],
      chip: chipNode('Ачаалж байна', 'neutral'),
      said: 'Ханш ачаалж байна.',
      update: null,
    };
  }

  function buildNoData(failed) {
    return {
      nodes: [
        sideRow(
          failed ? 'warn' : 'clock',
          failed ? 'down' : 'muted',
          failed ? 'Сервертэй холбогдож чадсангүй' : 'Ачаалж байна',
          false,
          el('div', 'side-sub', failed ? 'Хуудас өөрөө дахин оролдож байна.' : 'Серверээс мэдээлэл авч байна.')
        ),
      ],
      chip: null,
      said: null,
      update: null,
    };
  }

  function buildUnknown(card) {
    return {
      nodes: [
        sideRow('pause', 'muted', 'Тодорхойгүй төлөв', false, el('div', 'side-sub', String(card.kind))),
        boxNode([el('div', 'box-text', 'Энэ төлөвийг хуудас танихгүй байна. Дохио гэж үзэхгүй.')]),
      ],
      chip: null,
      said: null,
      update: null,
    };
  }

  function cardKey(card) {
    const common = [card.kind, state.offset, state.symbol, state.timeframe, sourceName()];
    if (card.kind === 'signal') {
      return common
        .concat([
          card.state, card.side, card.time, card.zone_low, card.zone_high, card.sl, card.tp,
          card.sl_distance, card.tp_distance, card.expires_at, card.valid_seconds, card.grade, card.run,
          experimental() ? 1 : 0, card.email && typeof card.email === 'object' ? card.email.status + ':' + card.email.reason : '',
        ])
        .join('|');
    }
    if (card.kind === 'hold' || card.kind === 'expired' || card.kind === 'blocked') {
      return common
        .concat([
          card.code, card.candle_close, card.next_check, card.score, card.side, card.h1_score,
          reasonsFor(card) ? 1 : 0,
        ])
        .join('|');
    }
    if (card.kind === 'feed_down') {
      return common.concat([state.snap && state.snap.email === true ? 1 : 0]).join('|');
    }
    return common.join('|');
  }

  function buildCard(card) {
    switch (card.kind) {
      case 'signal':
        return buildSignal(card);
      case 'hold':
        return buildHold(card);
      case 'blocked':
        return buildBlocked(card);
      case 'expired':
        return buildExpired(card);
      case 'feed_down':
        return buildFeedDown();
      case 'starting':
        return buildStarting();
      default:
        return buildUnknown(card);
    }
  }

  function renderCard() {
    const section = $('signal');
    const body = $('signal-body');
    const chipHost = $('signal-chip');
    const tick = state.tick;

    let key;
    let card = null;
    if (!tick) {
      key = state.lost ? 'none|failed' : 'none|loading';
    } else {
      card = tick.card && typeof tick.card === 'object' ? tick.card : { kind: 'starting' };
      key = cardKey(card);
    }

    if (key !== view.cardKey) {
      const built = card ? buildCard(card) : buildNoData(state.lost);
      body.replaceChildren.apply(body, built.nodes);
      view.cardKey = key;
      view.cardChip = built.chip;
      view.cardChipShown = null;
      view.cardUpdate = built.update;

      // Told to assistive technology only when the kind, the state or the side changes, or another signal comes; that
      // it repeats an open position once per signal (not again when the price leaves the zone).
      if (card) {
        const signal = card.kind === 'signal';
        const said = [card.kind, card.state, card.side, signal ? card.time : ''].join('|');
        if (view.cardSaid === null && signal) {
          view.repeatSaid = { time: card.time, count: true, failure: true }; // on screen as the page loaded: read there
        } else if (view.cardSaid !== null && view.cardSaid !== said && built.said) {
          const repeat = signal ? repeatToTell(card) : '';
          announce('Одоогийн дохио: ' + built.said + (repeat ? ' ' + repeat : ''));
        }
        view.cardSaid = said;
      }
    }

    const stale = state.lost && tick !== null;
    const wanted = stale ? 'lost' : 'own';
    if (wanted !== view.cardChipShown) {
      view.cardChipShown = wanted;
      if (stale) {
        chipHost.replaceChildren(chipNode('Холбоо тасарсан', 'down', 'warn'));
      } else if (view.cardChip) {
        chipHost.replaceChildren(view.cardChip);
      } else {
        chipHost.replaceChildren();
      }
    }
    section.classList.toggle('is-stale', stale);
    safe(renderTabDot); // a valid signal while the swing tab is open: a dot on «Одоогийн дохио»

    if (tick && view.cardUpdate) {
      view.cardUpdate(tick);
    }
    const repeat = card && card.kind === 'signal' ? repeatToTell(card) : ''; // the rows came after the card
    if (repeat) {
      announce(repeat);
    }
    renderCardNotes();
  }

  /* A note; with `retry`, a «Дахин оролдох» button after the words that calls it. */
  function noteNode(kind, iconName, text, retry) {
    const note = el('div', 'note note-' + kind);
    note.append(icon(iconName, 14, 2.2), el('span', 'note-text', text));
    if (typeof retry === 'function') {
      const button = el('button', 'btn btn-small note-action retry-btn', 'Дахин оролдох');
      button.type = 'button';
      button.addEventListener('click', function () {
        retry();
      });
      note.appendChild(button);
    }
    return note;
  }

  // A holiday closure in words (tick.market_holiday from the server's calendar), '' when there is none or it is not
  // one this page knows. The broker's own calendar is not confirmed: «байж магадгүй».
  function holidayWords(holiday) {
    if (!holiday || typeof holiday !== 'object' || !Object.prototype.hasOwnProperty.call(HOLIDAY_WORDS, holiday.code)) {
      return '';
    }
    const name = HOLIDAY_WORDS[holiday.code];
    const early = holiday.kind === 'early_close';
    const reopens = isNum(holiday.reopens_at) ? fmtStamp(holiday.reopens_at, estimatedNow()) : '';
    return (
      'Баяр: ' + name + '. Алтны зах ' + (early ? 'эрт хаагдсан' : 'өдөржин хаалттай') +
      ' байж магадгүй (CME-ийн хуваариар; брокерын хуваарь өөр байж болно)' +
      (reopens ? ', ' + reopens + '-д нээгдэх төлөвтэй' : '') + '. Энэ үед дохио гарахгүй.'
    );
  }

  function renderCardNotes() {
    const host = $('signal-notes');
    const tick = state.tick;
    const stale = state.lost && tick !== null;
    const closed = tick !== null && tick.market_closed === true;
    const holiday = closed ? holidayWords(tick.market_holiday) : '';
    const since = stale ? fmtStamp(tick.now, estimatedNow()) : '';
    // Ticks arrive but /api/state keeps failing: the card and the price are current, the rest is not.
    const behind = !stale && tick !== null && snapshotJob.fails >= SNAPSHOT_FAILS_SHOWN;
    const key = [stale ? 1 : 0, closed ? 1 : 0, since, behind ? 1 : 0, holiday].join('|');
    if (key === view.notesKey) {
      return;
    }
    view.notesKey = key;
    const nodes = [];
    if (behind) {
      const words =
        'Серверээс бүрэн мэдээлэл авч чадахгүй байна. Дохионы бүртгэл, үндэслэл, мэдэгдлийн жагсаалт ' +
        'шинэчлэгдээгүй байж магадгүй. Хуудас өөрөө дахин оролдож байна.';
      nodes.push(noteNode('down', 'warn', words));
      announce(words);
    }
    if (stale) {
      nodes.push(
        noteNode(
          'down',
          'warn',
          'Сервертэй холбоо тасарсан. Доорх мэдээлэл одоогийнх биш (сүүлд шинэчлэгдсэн: ' + since + ').'
        )
      );
    }
    if (closed) {
      nodes.push(
        noteNode(
          'warn',
          'clock',
          holiday ||
            'Брокерын зах зээл хаалттай байж магадгүй (ойролцоо цагийн хуваарь). Энэ үед дохио гарахгүй.'
        )
      );
    }
    host.replaceChildren.apply(host, nodes);
    host.hidden = nodes.length === 0;
  }

  // ----------------------------------------------------------- snapshot parts

  function renderSnapshotParts() {
    safe(renderSource);
    safe(syncSupported);
    safe(syncForecast);
    safe(renderForecastEval);
    safe(renderDataStatus);
    safe(renderRules);
    safe(renderReasons);
    safe(renderLog);
    safe(renderAlerts);
    safe(renderEmail);
    safe(updateMarkers);
    safe(renderBuild);
    safe(renderSelectiveBanner);
  }

  function renderSource() {
    const full = sourceFull();
    const name = state.source.name ? sourceName() : DASH;
    setText($('price-source'), full);
    for (const node of document.querySelectorAll('[data-source]')) {
      setText(node, node.getAttribute('data-source') === 'full' ? full : name);
    }
    updateTitle();
  }

  function renderRules() {
    renderSnapBox('rules-stale', 'rules-stale-text', 'rules-tile', true);
    const rules = state.snap && state.snap.rules;
    if (!rules || typeof rules !== 'object') {
      setText($('rules-status'), DASH);
      setText($('rules-note'), state.snap || snapshotFailing() ? DASH : 'Ачаалж байна'); // a failure: the line under it says so
      return;
    }
    if (rules.status === 'experimental') {
      setText($('rules-status'), 'Туршилтын');
      setText($('rules-note'), backtestNote());
    } else {
      setText($('rules-status'), String(rules.status === undefined ? DASH : rules.status));
      setText($('rules-note'), '');
    }
  }

  function renderReasons() {
    renderSnapBox('reasons-status', 'reasons-status-text', 'reasons-body');
    const host = $('reasons-body');
    const snap = state.snap;
    if (!snap) {
      // No snapshot yet: «Ачаалж байна» while the first is on its way; after a failure, that it failed (the box
      // above has «Дахин оролдох»), never a loading word that stays for good.
      const words = snapshotFailing() ? 'Серверээс үндэслэлийг авч чадсангүй.' : 'Ачаалж байна';
      if (view.reasonsKey !== words) {
        view.reasonsKey = words;
        host.replaceChildren(el('span', 'meta-line', words));
      }
      return;
    }
    const reasons = snap && snap.reasons;
    const now = snap && isNum(snap.now) ? snap.now : null;
    const key = JSON.stringify(reasons || null) + '|' + state.offset + '|' + (now === null ? '' : dayIndex(now));
    if (key === view.reasonsKey) {
      return;
    }
    view.reasonsKey = key;

    if (!reasons || typeof reasons !== 'object') {
      host.replaceChildren(el('span', 'meta-line', 'Дүрэм хараахан тооцоологдоогүй. Лаа хаагдахад энд гарна.'));
      return;
    }
    const nodes = [];
    const score = el('div', 'reason-score');
    score.append('Оноо ', el('span', 'tone-' + (toneOf(reasons.score) === 'zero' ? 'muted' : toneOf(reasons.score)), fmtScore(reasons.score)), ' / 5');
    nodes.push(score);
    for (const condition of Array.isArray(reasons.conditions) ? reasons.conditions : []) {
      if (condition && typeof condition === 'object') {
        nodes.push(condNode(condition, false));
      }
    }
    if (reasons.blocked) {
      const code = String(reasons.blocked);
      nodes.push(el('span', 'tag tag-warn', 'Шүүлтүүр: ' + (pick(BLOCK_TITLES, code) || code)));
    }
    const candle = isNum(reasons.candle_close) ? ' · ' + fmtStamp(reasons.candle_close, now) + '-д хаагдсан лаа' : '';
    nodes.push(el('div', 'meta-line', metaText(reasons) + candle));
    host.replaceChildren.apply(host, nodes);
  }

  function sideWord(side) {
    const buy = side === 'BUY';
    const sell = side === 'SELL';
    const node = el('span', 'side-word' + (buy ? ' tone-up' : sell ? ' tone-down' : ''));
    if (buy || sell) {
      node.appendChild(icon(buy ? 'up' : 'down', 12, 3));
    }
    node.appendChild(el('span', null, String(side === undefined || side === null ? DASH : side)));
    return node;
  }

  function outcomeNode(row, now) {
    const outcome = row.outcome && typeof row.outcome === 'object' ? row.outcome : {};
    if (outcome.kind === 'valid') {
      return el('span', 'tag tag-up', 'Хүчинтэй · ' + fmtStamp(row.expires_at, now) + ' хүртэл');
    }
    // Neutral on purpose (as referenceNode): a reference touch is no result of the simulation, never a win or a loss.
    if (outcome.kind === 'tp') {
      return el('span', 'tag tag-neutral', 'TP-д хүрсэн · ' + fmtStamp(outcome.time, now));
    }
    if (outcome.kind === 'sl') {
      return el('span', 'tag tag-neutral', 'SL-д хүрсэн · ' + fmtStamp(outcome.time, now));
    }
    if (outcome.kind === 'none') {
      return el('span', 'tag tag-neutral', 'Үр дүн гараагүй');
    }
    return el('span', 'tag tag-neutral', DASH);
  }

  function cell(className, child) {
    const td = el('td', className);
    if (typeof child === 'string') {
      td.textContent = child;
    } else if (child) {
      td.appendChild(child);
    }
    return td;
  }

  /* The time of a row that moves the chart (the reference log, «Сүүлийн дохио»): a real button, so a keyboard and a
     screen reader know the row can be acted on (as the history's .row-open); the row itself takes clicks too. */
  function rowChartButton(time, side, now) {
    const button = el('button', 'row-open', fmtStamp(time, now));
    button.type = 'button';
    button.setAttribute(
      'aria-label',
      fmtDateTime(time) + ' ' + (side === 'BUY' || side === 'SELL' ? side + ' ' : '') + 'дохиог график дээр харах'
    );
    return button;
  }

  function renderLog() {
    const snap = state.snap;
    if (!snap) {
      return;
    }
    const rows = Array.isArray(snap.log) ? snap.log.filter(function (row) { return row && typeof row === 'object'; }) : [];
    const now = isNum(snap.now) ? snap.now : null;
    const newsOff = snap.rules && Array.isArray(snap.rules.filters_off) && snap.rules.filters_off.indexOf('NEWS_WINDOW') !== -1;
    const key = JSON.stringify(rows) + '|' + state.offset + '|' + (now === null ? '' : dayIndex(now)) + '|' + (newsOff ? 1 : 0);
    if (key === view.logKey) {
      return;
    }
    view.logKey = key;

    const body = $('log-body');
    const list = rows.map(function (row, i) {
      const tr = el('tr');
      // A click on the row (or its time button: Enter, Space) moves the chart to this signal and draws its levels.
      tr.setAttribute('data-i', String(i));
      tr.title = 'Графикт энэ дохиог харуулах';
      tr.append(
        cell('time', rowChartButton(row.time, row.side, now)),
        cell('', sideWord(row.side)),
        cell('', outcomeNode(row, now)),
        cell('num', fmtPrice(row.entry)),
        cell('num', fmtPrice(row.sl)),
        cell('num', fmtPrice(row.tp)),
        gradeCell(row)
      );
      return tr;
    });
    body.replaceChildren.apply(body, list);
    show($('log-wrap'), rows.length > 0);
    const empty = $('log-empty');
    setText(empty, 'Одоогоор дохио алга. Шинэ дохио гарахад энд нэмэгдэнэ.');
    show(empty, rows.length === 0);

    const parts = [];
    if (rows.length > 0) {
      parts.push('Сүүлийн ' + rows.length + ' дохио');
    }
    if (newsOff) {
      parts.push('мэдээний шүүлтүүргүй');
    }
    setText($('log-count'), parts.join(' · '));
    safe(markFocusedRows);
    safe(renderLogStatus);
  }

  /*
   * The reference log («Жишиг түвшний бүртгэл») comes with /api/state. While it fails (snapshotFailing: from the first
   * failure before any snapshot, after SNAPSHOT_FAILS_SHOWN in a row with one) it says so: with a log on screen
   * «Хуучирсан · сүүлд амжилттай HH:MM», without one an error line (never «no signals»), both with «Дахин оролдох»
   * (one more /api/state now).
   */
  function renderLogStatus() {
    const box = $('log-status');
    if (!box) {
      return;
    }
    const failing = snapshotFailing();
    const kept = Boolean(state.snap);
    const panel = $('log');
    if (panel) {
      panel.classList.toggle('is-stale', failing && kept);
    }
    if (failing && !kept) {
      show($('log-wrap'), false);
      setText($('log-empty'), 'Серверээс бүртгэлийг авч чадсангүй.');
      show($('log-empty'), true);
    }
    setText($('log-status-text'), snapshotStatusText(false));
    show(box, failing);
  }

  function renderAlerts() {
    renderSnapBox('alerts-status', 'alerts-status-text', 'alerts');
    const snap = state.snap;
    if (!snap) {
      // No snapshot yet: after a failure the list says it could not be had (the box above has «Дахин оролдох»).
      setText($('alerts-empty'), snapshotFailing() ? 'Серверээс мэдэгдлийг авч чадсангүй.' : 'Ачаалж байна');
      show($('alerts-empty'), true);
      return;
    }
    const alerts = Array.isArray(snap.alerts) ? snap.alerts.filter(function (a) { return a && typeof a === 'object'; }) : [];
    const now = isNum(snap.now) ? snap.now : null;
    const key = JSON.stringify(alerts) + '|' + state.offset + '|' + (now === null ? '' : dayIndex(now));
    if (key === view.alertsKey) {
      return;
    }
    view.alertsKey = key;

    const list = $('alerts-list');
    const items = alerts.map(function (alert) {
      const level = String(alert.level);
      const item = el('li', 'alert');
      const shape = el('span', 'shape' + (pick(LEVEL_WORDS, level) ? ' shape-' + level : ''));
      shape.setAttribute('aria-hidden', 'true');
      const body = el('div', 'alert-body');
      body.append(
        el('div', 'alert-text', String(alert.text === undefined || alert.text === null ? '' : alert.text)),
        el('div', 'alert-meta', fmtStamp(alert.time, now) + ' · ' + (pick(LEVEL_WORDS, level) || level))
      );
      item.append(shape, body);
      return item;
    });
    list.replaceChildren.apply(list, items);
    show(list, alerts.length > 0);
    const empty = $('alerts-empty');
    setText(empty, 'Мэдэгдэл алга.');
    show(empty, alerts.length === 0);
  }

  function renderEmail() {
    const snap = state.snap;
    if (!snap) {
      setText($('email-note'), snapshotFailing() ? 'И-мэйлийн тохиргоог серверээс авч чадсангүй.' : '');
      return;
    }
    const on = snap.email === true;
    setText(
      $('email-note'),
      on
        ? 'Шинэ дохио бүр, мөн ханш удаан тасарсан үед и-мэйл давхар очно.'
        : 'И-мэйл тохируулаагүй. Мэдэгдэл зөвхөн энэ хуудсанд гарна.'
    );
    show($('email-test'), on);
    show($('email-test-note'), on); // the line about the button only while the button is there
    if (!on) {
      setResult('', '');
    }
  }

  const CALENDAR_STATUS_WORDS = {
    disabled: 'унтраалттай',
    loading: 'анх удаа татаж байна',
    ready: 'бэлэн',
    stale: 'хуучирсан',
    error: 'татаж чадаагүй',
  };

  /*
   * When the server ran (GET /api/state "uptime", backend/app/runlog.py; 2026-12-16): null while the live feed does not
   * run on this server. A span: {from, seconds, ran_seconds, share}; gaps newest first: {start, end, kind}.
   */
  function uptimeShare(span) {
    return span && typeof span === 'object' && isNum(span.share) && span.share >= 0 && span.share <= 1 ? span.share : null;
  }

  function fmtHours(seconds) {
    const hours = seconds / 3600;
    return hours >= 10 ? Math.round(hours) + ' цаг' : hours >= 1 ? hours.toFixed(1) + ' цаг' : Math.max(1, Math.round(seconds / 60)) + ' мин';
  }

  /* A share in whole percent, rounded down (a day with a gap never reads 100), «<1» for a little above none. */
  function uptimePercent(share) {
    return share > 0 && share < 0.01 ? '<1' : String(Math.floor(share * 100 + 1e-9)); // 0.29 reads 29, not 28
  }

  /*
   * «Өнөөдрийн дохио»: how much of today the server ran, so that a low count is not read as a quiet market. Nothing
   * while /api/state fails (the tile's own box says its answers fail) or the record is not kept; «тасралтгүй» only
   * for a whole recorded day without a gap.
   */
  function uptimeTodayWords(snap) {
    if (snapshotFailing()) {
      return '';
    }
    const up = snap && snap.uptime && typeof snap.uptime === 'object' && !uptimeFailed(snap.uptime) ? snap.uptime : null;
    const today = up ? up.today : null;
    const share = uptimeShare(today);
    if (share === null || !isNum(today.seconds) || today.seconds < 60 || !isNum(today.from)) {
      return '';
    }
    if (today.partial === true) {
      return 'Сервер ' + fmtClock(today.from) + '-аас хойш ' + uptimePercent(share) + '%-д ажилласан (өмнөх нь бүртгэлгүй)';
    }
    const gapToday = Array.isArray(up.gaps) && up.gaps.some(function (gap) {
      return gap && isNum(gap.end) && gap.end > today.from;
    });
    if (!gapToday && share >= 0.999) {
      return 'Сервер өнөөдөр тасралтгүй ажилласан';
    }
    return 'Сервер өнөөдрийн ' + uptimePercent(share) + '%-д ажилласан: бусад үеийн дохио зарлагдаагүй';
  }

  /* The record could not be kept this run (backend/app/runlog.py fail()): {error}. */
  function uptimeFailed(up) {
    return typeof up.error === 'string' && up.error !== '';
  }

  function renderUptimeLine() {
    const node = $('today-uptime');
    const words = uptimeTodayWords(state.snap);
    setText(node, words);
    show(node, Boolean(words));
  }

  /* «Тохиргоо» → «Өгөгдлийн төлөв» → «Ажилласан хугацаа». */
  function uptimeWords(snap) {
    if (!snap) {
      return snapshotFailing() ? 'Серверээс авч чадсангүй' : 'Ачаалж байна';
    }
    const up = snap.uptime;
    if (up === null) {
      return 'Бүртгэлгүй: энэ серверт ханшийн урсгал ажиллахгүй байна';
    }
    if (up && typeof up === 'object' && uptimeFailed(up)) {
      return 'Бүртгэл хөтлөгдсөнгүй: бүртгэлийн файлыг нээж чадсангүй (ханшийн урсгал ажиллаж байна)';
    }
    if (!up || typeof up !== 'object' || uptimeShare(up.week) === null) {
      return DASH; // a server older than the record
    }
    const week = up.week;
    const parts = [
      (week.partial === true ? fmtDateTime(week.from) + '-аас хойш ' : 'Сүүлийн 7 хоногт ') +
        uptimePercent(uptimeShare(week)) + '% (' + fmtHours(week.ran_seconds) + ')',
    ];
    const gaps = Array.isArray(up.gaps) ? up.gaps.filter(function (g) {
      return g && isNum(g.start) && isNum(g.end) && (g.kind === 'down' || g.kind === 'asleep');
    }) : [];
    if (gaps.length) {
      const gap = gaps[0];
      parts.push('сүүлд ' + (gap.kind === 'down' ? 'унтарсан' : 'компьютер унтсан') + ' ' + fmtDateTime(gap.start) + '–' +
        fmtDateTime(gap.end) + ' (' + fmtHours(gap.end - gap.start) + ')');
    }
    return parts.join(' · ');
  }

  /* Why the last data backup failed (GET /api/state "backup.error", backend/app/backup.py REASONS). */
  const BACKUP_ERRORS = {
    disk_full: 'дискэнд зай хүрэлцэхгүй',
    folder: 'хадгалах хавтас руу бичиж чадсангүй',
    copy_failed: 'файлыг хуулж чадсангүй',
    check_failed: 'хуулбарын шалгалт тэнцсэнгүй',
    invalid_json: 'JSON файл бүтэн биш байсан',
    unexpected: 'гэнэтийн алдаа',
  };

  /* The data backups in words, for «Өгөгдлийн төлөв» (2026-12-16): only what the server reports. */
  function backupWords(snap) {
    if (!snap) {
      return snapshotFailing() ? 'Серверээс авч чадсангүй' : 'Ачаалж байна';
    }
    const b = snap.backup;
    if (!b || typeof b !== 'object' || typeof b.enabled !== 'boolean') {
      return DASH; // a server older than the backups
    }
    if (!b.enabled) {
      return 'Унтраалттай: хадгалах хавтас (TRADEPILOT_BACKUP_DIR) тохируулаагүй';
    }
    const parts = [];
    if (typeof b.error === 'string' && b.error) {
      parts.push('Сүүлийн оролдлого амжилтгүй: ' + (pick(BACKUP_ERRORS, b.error) || b.error.slice(0, 40)));
    }
    if (isNum(b.last_ok)) {
      parts.push((parts.length ? 'сүүлийн бүтэн хуулбар ' : 'Сүүлийн хуулбар ') + fmtDateTime(b.last_ok));
    } else if (!parts.length) {
      parts.push('Эхний хуулбарыг хүлээж байна');
    } else {
      parts.push('бүтэн хуулбар хараахан алга');
    }
    if (isNum(b.kept)) {
      parts.push(b.kept + ' хуулбар хадгалсан');
    }
    if (typeof b.folder === 'string' && b.folder) {
      parts.push(b.folder.length > 120 ? '…' + b.folder.slice(-119) : b.folder); // the folder's own name stays
    }
    return parts.join(' · ');
  }

  /* The feed's state in words, as the status pill says it (renderStatus), for «Өгөгдлийн төлөв». */
  function feedStatusWords() {
    const tick = state.tick;
    if (state.lost) {
      return 'Сервертэй холбоо тасарсан' + (tick ? ' · ' + agoText(idleMs() / 1000) : '');
    }
    if (!tick) {
      return snapshotFailing() ? 'Серверээс авч чадсангүй' : 'Ачаалж байна';
    }
    if (state.reconnecting) {
      return 'Дахин холбогдож байна';
    }
    const price = marketState().open ? 'ханш ' + Math.max(0, Math.round(tick.age || 0)) + ' сек өмнө' : 'зах зээл хаалттай';
    if (tick.feed === 'ok') {
      return 'Хэвийн · ' + price;
    }
    if (tick.feed === 'late') {
      return 'Хоцорч байна · ' + price;
    }
    if (tick.feed === 'down') {
      return 'Тасарсан · ханш ' + Math.max(1, Math.floor((tick.age || 0) / 60)) + ' мин өмнө';
    }
    return tick.feed === 'starting' ? 'Эхэлж байна' : 'Тодорхойгүй';
  }

  /*
   * «Өгөгдлийн төлөв» on «Тохиргоо», from the server's own answers only (nothing assumed): the source and symbol, the
   * feed, the chart's candle stream, whether e-mail is configured, the calendar's provider, state and sources, the
   * news filter's mode, the AI digest's provider and model, and the build of the page and of the server. A part
   * whose answer failed or has not come says so. Drawn while «Тохиргоо» shows (the watchdog, each second).
   */
  function dataStatusRows() {
    const snap = state.snap;
    const rows = [];
    rows.push([
      'Эх үүсвэр',
      state.source.name
        ? sourceFull() + ' · ' + state.symbol + ' (дохио ' + state.timeframe + ' дүрмээр, шүүлтүүр H1)'
        : snapshotFailing() ? 'Серверээс авч чадсангүй' : 'Ачаалж байна',
    ]);
    rows.push(['Ханшийн урсгал', feedStatusWords()]);
    const stream = snap && snap.chart && snap.chart.stream && typeof snap.chart.stream === 'object' ? snap.chart.stream : null;
    const seen = liveState();
    rows.push([
      'Графикийн урсгал',
      (stream ? (stream.available === true ? 'Шууд урсгалтай эх үүсвэр' : 'Шууд урсгалгүй: асуулгаар') + ' · ' : '') +
        chart.tf + ': ' + LIVE_WORDS[seen.kind],
    ]);
    rows.push([
      'И-мэйл',
      !snap
        ? snapshotFailing() ? 'Серверээс авч чадсангүй' : 'Ачаалж байна'
        : snap.email === true
          ? 'Тохируулсан: шинэ дохио бүр, ханш удаан тасарвал и-мэйл давхар очно'
          : 'Тохируулаагүй: мэдэгдэл зөвхөн энэ хуудсанд',
    ]);
    const news = panels.news;
    const cal = news.data && news.data.calendar ? news.data.calendar : null;
    const summary = snap && snap.news && typeof snap.news === 'object' ? snap.news : null;
    const provider = cal ? cal.provider : summary ? summary.provider : null;
    const calStatus = cal ? cal.status : summary ? summary.calendar : null;
    let calendar = provider === 'off' ? 'Унтраалттай' : pick(NEWS_PROVIDERS, provider) || (provider ? String(provider).slice(0, 40) : null);
    if (calendar && pick(CALENDAR_STATUS_WORDS, calStatus) && provider !== 'off') {
      calendar += ' · ' + CALENDAR_STATUS_WORDS[calStatus];
    }
    const sources = newsSourcesLine(cal);
    if (calendar && sources) {
      calendar += ' · ' + sources.text;
    }
    if (news.error) {
      calendar = (calendar ? staleWords(news) + ' · ' + calendar : 'Календарийн төлөвийг авч чадсангүй: ' + panelErrorText(news.error));
    }
    rows.push(['Календарь', calendar || 'Ачаалж байна']);
    const mode = cal ? cal.filter_mode : summary ? summary.mode : null;
    rows.push(['Мэдээний шүүлтүүр', pick(NEWS_MODE_BADGES, mode) ? NEWS_MODE_BADGES[mode][0] : DASH]);
    const digest = news.data && news.data.digest && typeof news.data.digest === 'object' ? news.data.digest : snap && snap.digest;
    let digestText = DASH;
    if (digest && typeof digest === 'object' && pick(DIGEST_STATUS_WORDS, digest.status)) {
      digestText = 'AI нэгтгэл ' + DIGEST_STATUS_WORDS[digest.status];
      if (digest.status !== 'disabled') {
        if (pick(DIGEST_PROVIDERS, digest.provider)) {
          digestText += ' · ' + DIGEST_PROVIDERS[digest.provider];
        }
        if (typeof digest.model === 'string' && digest.model) {
          digestText += ' · загвар ' + digest.model.slice(0, 60);
        }
      }
    }
    rows.push(['AI нэгтгэл', digestText]);
    rows.push(['Ажилласан хугацаа', uptimeWords(snap)]);
    rows.push(['Нөөц хуулбар', backupWords(snap)]);
    const server = snap && typeof snap.build === 'string' && snap.build ? snap.build : null;
    rows.push([
      'Хувилбар',
      'хуудас ' + (PAGE_BUILD || DASH) + ' · сервер ' + (server || DASH) +
        (buildDiffers(PAGE_BUILD, server) ? ' · өөр: хуудсыг дахин ачаална уу' : ''),
    ]);
    return rows;
  }

  function renderDataStatus() {
    const host = $('data-status-list');
    if (!host || !screenShown('settings')) {
      return; // drawn while «Тохиргоо» shows (showScreen draws it at once)
    }
    renderSnapBox('data-status-snap', 'data-status-snap-text', 'data-status-list');
    const rows = dataStatusRows();
    const key = JSON.stringify(rows);
    if (key === view.dataStatusKey) {
      return;
    }
    view.dataStatusKey = key;
    const nodes = [];
    for (const row of rows) {
      nodes.push(el('dt', null, row[0]), el('dd', null, row[1]));
    }
    host.replaceChildren.apply(host, nodes);
  }

  function setResult(text, kind) {
    const node = $('email-result');
    node.className = kind ? 'result is-' + kind : 'result';
    setText(node, text);
  }

  // -------------------------------------------------------------------- chart

  /*
   * Times go to the chart shifted into the display zone (UTC seconds plus the
   * offset), so the library's own day and hour boundaries fall on that zone's
   * midnight. The two formatters below therefore read the time they are given
   * with UTC getters and add nothing. Everything kept on this side (chart.bars,
   * chart.last) stays in real UTC seconds.
   */
  function toChartTime(seconds) {
    return seconds + chart.shift;
  }

  function chartBar(bar) {
    const out = { time: toChartTime(bar.time), open: bar.open, high: bar.high, low: bar.low, close: bar.close };
    if (bar.closed === false) {
      // Still forming: drawn hollow, so that it is not read as a finished candle.
      const rising = bar.close >= bar.open;
      out.color = rising ? COLOR.upSoft : COLOR.downSoft;
      out.borderColor = rising ? COLOR.up : COLOR.down;
      out.wickColor = out.borderColor;
    }
    return out;
  }

  /*
   * A bar as the page keeps it. Only the server's own `closed: false` makes a candle a forming one.
   * Volume: a number, or null when the source gave none (the tick's bars carry none). joined (only then a key): the
   * first candle after closed market hours, right beside the one before it.
   */
  function barOf(row) {
    const bar = {
      time: row.time,
      open: row.open,
      high: row.high,
      low: row.low,
      close: row.close,
      volume: isNum(row.volume) && row.volume >= 0 ? row.volume : null,
      closed: row.closed !== false,
    };
    if (row.joined === true) {
      bar.joined = true;
    }
    return bar;
  }

  /* The volume bar of a candle; a candle without volume data gets none (a gap, not a zero). */
  function volumeBar(bar) {
    if (bar.volume === null) {
      return { time: toChartTime(bar.time) };
    }
    const rising = bar.close >= bar.open;
    let color = rising ? COLOR.upVolume : COLOR.downVolume;
    if (bar.closed === false) {
      color = rising ? COLOR.upVolumeSoft : COLOR.downVolumeSoft;
    }
    return { time: toChartTime(bar.time), value: bar.volume, color: color };
  }

  /*
   * A row of an update as a bar. A row without a volume field (a tick from a server older than this
   * page) keeps the volume the page holds for that candle: no field means "not said", not "none". The same for
   * `joined`, which a tick's rows never carry.
   */
  function updateBar(row) {
    const bar = barOf(row);
    const kept = chart.bars[chart.index.get(row.time)];
    if (kept) {
      if (!Object.prototype.hasOwnProperty.call(row, 'volume')) {
        bar.volume = kept.volume;
      }
      if (kept.joined === true) {
        bar.joined = true;
      }
    }
    return bar;
  }

  /* Whether a kept bar and a bar of an update differ in anything that is drawn. */
  function barDiffers(kept, bar) {
    return (
      kept.open !== bar.open ||
      kept.high !== bar.high ||
      kept.low !== bar.low ||
      kept.close !== bar.close ||
      kept.volume !== bar.volume ||
      kept.closed !== bar.closed
    );
  }

  /*
   * The volume bars: a histogram on a scale of its own in the lowest fifth of the chart, so it
   * never changes the candles' price range. No label and no line on the price axis.
   */
  function initVolume(LWC) {
    chart.volume = chart.api.addSeries(LWC.HistogramSeries, {
      priceScaleId: 'volume',
      priceFormat: { type: 'volume' },
      priceLineVisible: false,
      lastValueVisible: false,
      base: 0,
    });
    chart.api.priceScale('volume').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  }

  /*
   * The newest candle's label on the right price axis: its close and the time left until it
   * closes ("3626.03 · 00:22"), in place of the library's own last-value label. A series
   * primitive's axis view: the library places it, moves it clear of the TP / SL labels and makes
   * the axis wide enough for it. Coloured like the candle while the chart's candles are current,
   * grey while they are late or down, and while the market is closed («3626.03 · хаалттай»).
   */
  function initPriceLabel() {
    const label = { series: null, redraw: null, price: null, text: '', back: COLOR.raised, color: COLOR.dim, key: '' };
    const view = {
      coordinate: function () {
        const y = label.series && label.price !== null ? label.series.priceToCoordinate(label.price) : null;
        return isNum(y) ? y : -1000;
      },
      text: function () {
        return label.text;
      },
      textColor: function () {
        return label.color;
      },
      backColor: function () {
        return label.back;
      },
      visible: function () {
        return label.text !== '' && label.price !== null;
      },
      tickVisible: function () {
        return true;
      },
    };
    const views = [view]; // the same array every time: the library caches by it
    label.primitive = {
      attached: function (param) {
        label.series = param.series;
        label.redraw = param.requestUpdate;
      },
      detached: function () {
        label.series = null;
        label.redraw = null;
      },
      updateAllViews: function () {},
      priceAxisViews: function () {
        return views;
      },
    };
    chart.series.attachPrimitive(label.primitive);
    chart.series.applyOptions({ lastValueVisible: false }); // this label takes the place of the library's
    chart.label = label;
  }

  /* The label's text and colour now; asked again every second for the countdown. */
  function updatePriceLabel() {
    const label = chart.label;
    if (!label) {
      return;
    }
    const last = chart.loadedTf === chart.tf && chart.bars.length ? chart.bars[chart.bars.length - 1] : null;
    let text = '';
    let back = COLOR.raised;
    let color = COLOR.dim;
    // On a narrow chart (a phone) the label with the time left would take a third of the width:
    // the axis then shows the close only, and the time left goes into the O H L C row.
    const host = $('chart-el');
    const narrow = Boolean(host) && host.clientWidth > 0 && host.clientWidth < NARROW_CHART_PX;
    let leftText = '';
    const reopens = reopenWords(); // while the market is closed: when it opens, in place of the time left
    if (last) {
      const now = estimatedNow();
      // A closed newest candle has no time left: zeros, in the same width, until the next one comes. The market's
      // close ends a candle early (candleEnd).
      const left = now === null ? null : last.closed === false ? candleEnd(last.time, chart.tf) - now : 0;
      leftText = left === null ? '' : fmtLeft(left, chart.tf);
      text = fmtPrice(last.close) + (leftText === '' || narrow ? '' : ' · ' + (reopens ? 'хаалттай' : leftText));
      const kind = liveState().kind;
      if (kind === 'live' || kind === 'poll') {
        back = last.close >= last.open ? COLOR.up : COLOR.down;
        color = COLOR.page;
      }
    }
    label.price = last ? last.close : null;
    chart.narrow = narrow;
    const hint = reopens
      ? 'Зах зээл нээгдэх цаг (брокерынхоос өөр байж болно)'
      : 'Сүүлийн лаа хаагдах хүртэл үлдсэн хугацаа';
    // Full screen hides the header, the O H L C row and the notes: a line over the chart says there that the market is
    // closed, and until when.
    const closedNode = $('chart-closed');
    if (closedNode) {
      const alone = reopens !== '' && chart.cleanView === true;
      setText(closedNode, alone ? 'Зах зээл хаалттай · ' + reopens : '');
      show(closedNode, alone);
    }
    const leftNode = $('ohlc-left');
    if (leftNode) {
      const inRow = leftText !== '' && narrow;
      setText(leftNode, !inRow ? '' : reopens || 'хаагдах хүртэл ' + leftText);
      leftNode.title = hint;
      show(leftNode, inRow);
    }
    // In the header too, beside the price (on a narrow chart it is in the O H L C row instead).
    const headLeft = $('chart-left');
    if (headLeft) {
      setText(headLeft, !narrow && leftText !== '' ? reopens || chart.tf + ' хаагдах хүртэл ' + leftText : '');
      headLeft.title = hint;
      show(headLeft, !narrow && leftText !== '');
    }
    const key = text + '|' + back + '|' + label.price;
    if (key === label.key) {
      return;
    }
    label.key = key;
    label.text = text;
    label.back = back;
    label.color = color;
    if (label.redraw) {
      label.redraw();
    }
  }

  function validBar(bar) {
    return (
      bar && typeof bar === 'object' && isNum(bar.time) && isNum(bar.open) && isNum(bar.high) && isNum(bar.low) && isNum(bar.close)
    );
  }

  function tickMark(time, type) {
    if (typeof time !== 'number') {
      return null;
    }
    const d = new Date(time * 1000);
    if (type === 0) {
      return String(d.getUTCFullYear());
    }
    if (type === 1) {
      return d.getUTCMonth() + 1 + '-р сар';
    }
    if (type === 2) {
      return pad2(d.getUTCMonth() + 1) + '.' + pad2(d.getUTCDate());
    }
    return pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
  }

  function crosshairTime(time) {
    if (typeof time !== 'number') {
      return '';
    }
    const d = new Date(time * 1000);
    const day = d.getUTCFullYear() + '.' + pad2(d.getUTCMonth() + 1) + '.' + pad2(d.getUTCDate());
    if (pick(MONTHS, chart.tf) !== undefined) {
      return day.slice(0, 7); // a month candle: the month is the whole answer
    }
    if (chart.tf === 'D1' || chart.tf === 'W1') {
      return day;
    }
    return day + ' ' + pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes());
  }

  function chartMessage(text) {
    const node = $('chart-msg');
    setText(node, text);
    show(node, text !== '');
  }

  /* Why the chart holds no candle after a load. */
  function emptyChartWords(tf) {
    const reopens = reopenWords();
    if (reopens) {
      return 'Зах зээл хаалттай, харуулах лаа алга. ' + reopens + '.';
    }
    return tf === state.timeframe
      ? 'Лаа хараахан алга. Ханш ирэхэд график гарна.'
      : tf + ' хугацааны бүтэн лаа хараахан алга: түүх хүрэлцэхгүй байна.';
  }

  function initChart() {
    const LWC = window.LightweightCharts;
    const host = $('chart-el');
    if (!LWC || !host) {
      chartMessage('График ачаалагдсангүй. Хуудсыг дахин ачаална уу.');
      return;
    }
    try {
      chart.api = LWC.createChart(host, {
        autoSize: true, // follows the size of its container
        layout: {
          // No fill of its own: the plot shows .chart-box, a dark well in the glass card (styles.css). In full
          // screen that well lies on the solid card colour.
          background: { type: LWC.ColorType.Solid, color: 'transparent' },
          textColor: COLOR.dim,
          fontFamily: MONO,
          fontSize: 11,
          // The licence asks for the attribution: the page draws its own link under the chart
          // (index.html .chart-attr, plain https, rel noopener noreferrer). The library's logo
          // would put this page's host name into its link's query string.
          attributionLogo: false,
        },
        grid: { vertLines: { color: COLOR.grid }, horzLines: { color: COLOR.grid } },
        // The candles keep the lower fifth for the volume bars, which have a scale of their own.
        rightPriceScale: { borderColor: COLOR.border, scaleMargins: { top: 0.1, bottom: 0.22 } },
        timeScale: {
          borderColor: COLOR.border,
          lockVisibleTimeRangeOnResize: true,
          timeVisible: true,
          secondsVisible: false,
          rightOffset: 4,
          minBarSpacing: 0.25, // fit 240 future minutes and real history even on a phone
          tickMarkFormatter: tickMark,
        },
        crosshair: {
          mode: LWC.CrosshairMode.Normal,
          vertLine: { color: COLOR.dim, labelBackgroundColor: COLOR.raised },
          horzLine: { color: COLOR.dim, labelBackgroundColor: COLOR.raised },
        },
        localization: { timeFormatter: crosshairTime, priceFormatter: fmtPrice },
        // As on TradingView (the owner asked for it): the plain mouse wheel over the chart zooms it,
        // a sideways wheel or a drag moves it, a pinch zooms on a phone. A vertical swipe on a
        // phone still scrolls the page; the chart takes horizontal ones.
        handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
        handleScale: { mouseWheel: true, pinch: true, axisPressedMouseMove: true, axisDoubleClickReset: true },
      });
      chart.series = chart.api.addSeries(LWC.CandlestickSeries, {
        upColor: COLOR.up,
        downColor: COLOR.down,
        wickUpColor: COLOR.up,
        wickDownColor: COLOR.down,
        borderVisible: true, // closed candles: border and body alike; the forming one is hollow
        borderUpColor: COLOR.up,
        borderDownColor: COLOR.down,
        priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
        priceLineVisible: true,
        priceLineColor: COLOR.muted,
        priceLineStyle: LWC.LineStyle.SparseDotted, // thinner and sparser than the entry zone's lines
        priceLineWidth: 1,
        lastValueVisible: true,
        // Keep SL and TP of the current signal inside the visible price range, and the levels
        // the user asked to see: an old signal's (focusSignal) and the swing levels (when on).
        autoscaleInfoProvider: function (original) {
          const info = original();
          const levels = allLevels();
          if (info !== null && info.priceRange && levels) {
            info.priceRange.minValue = Math.min(info.priceRange.minValue, levels.min);
            info.priceRange.maxValue = Math.max(info.priceRange.maxValue, levels.max);
          }
          return info;
        },
      });
      chart.markers = LWC.createSeriesMarkers(chart.series, []);
      chart.api.subscribeCrosshairMove(onCrosshair);
      // Initialize the chart overlays independently, above the volume series.
      safe(function () {
        initVolume(LWC);
      });
      safe(function () {
        initEmaSeries(LWC);
      });
      safe(initRangeCone);
      safe(initPriceLabel);
      safe(initAnalysisZones); // «Зах зээлийн шинжилгээ»: the interval's zones under the candles (a series primitive)
      safe(initSmcLayers); // the chart layers «Захиалгын блок (OB)» .. «Идэвхтэй цаг (Kill zone)», off until turned on
      safe(initPositionOverlay);
      safe(function () {
        // Whether the newest candle is in view decides the «Шууд ханш руу» button.
        chart.api.timeScale().subscribeVisibleLogicalRangeChange(function () {
          safe(updateFollowButton);
        });
      });
      safe(function () {
        // Full screen in or out: the chart's new size keeps the candles that were in view.
        chart.api.timeScale().subscribeSizeChange(function () {
          safe(applyHeldView);
          safe(updateFollowButton);
        });
      });
      safe(function () {
        // «Харах хүрээ»: a zoom by hand shows «Гараар»; a resize keeps the chosen span; a choice made
        // while the chart had no size goes in when it has one.
        chart.api.timeScale().subscribeVisibleLogicalRangeChange(function () {
          safe(onViewRangeChange);
          safe(renderHistoryWindow);
          safe(syncTurnSpacing);
        });
        chart.api.timeScale().subscribeSizeChange(function () {
          safe(onChartSize);
          safe(syncTurnSpacing);
        });
      });
      safe(function () {
        // A click on a grouped signal marker opens or closes its group (updateMarkers).
        if (typeof chart.api.subscribeClick === 'function') {
          chart.api.subscribeClick(onChartClick);
        }
      });
    } catch (error) {
      chart.api = null;
      chart.series = null;
      chart.markers = null;
      chart.volume = null;
      chart.label = null;
      chart.ema = null;
      chartMessage('График ачаалагдсангүй. Хуудсыг дахин ачаална уу.');
      if (window.console && console.error) {
        console.error(error);
      }
    }
  }

  /* Fetch the picked timeframe's candles and replace the series. The newest request wins. */
  async function loadCandles(resetView) {
    if (!chart.series || state.leaving) {
      return;
    }
    const tf = chart.tf;
    const token = ++chart.request;
    if (resetView) {
      chart.resetPending = true; // kept until a load is drawn: a load that replaces this one starts afresh too
    }
    chart.loading = true;
    chart.startedAt = Date.now();
    // chart.stale stays as it is until this load has succeeded (setBars). Cleared here, a load
    // that is slow or fails would pass for a chart in order until its answer came.
    try {
      const body = await getJSON('/api/candles?timeframe=' + encodeURIComponent(tf) + '&limit=' + CANDLE_LIMIT);
      if (token !== chart.request) {
        return; // a newer choice was made meanwhile: only its answer goes into the chart
      }
      if (!body || typeof body !== 'object' || !Array.isArray(body.bars)) {
        // Not a candle answer: a failure (the candles on screen stay), never an empty chart.
        throw new Error('candles: not the expected answer');
      }
      const bars = [];
      let before = -Infinity;
      for (const row of body.bars) {
        if (validBar(row) && row.time > before) {
          bars.push(barOf(row));
          before = row.time;
        }
      }
      chart.info = {
        source: body.source, symbol: body.symbol,
        history: body && body.history === 'short' ? 'short' : 'full',
        partialFirst: Boolean(body && body.partial_first === true),
        gaps: body && isNum(body.gaps) ? body.gaps : 0,
        mixed: body && isNum(body.mixed) ? body.mixed : 0, // candles that may still hold trades of closed hours
      };
      chart.rev = body && isNum(body.rev) ? body.rev : null; // the chart stream's `rev` is compared with it
      chart.tailFails = 0;
      chart.unavailable = null;
      setBars(tf, bars, Boolean(resetView) || chart.resetPending);
      safe(renderChartNote);
    } catch (error) {
      if (token === chart.request) {
        if (error && error.status === 503) {
          // Nothing right now: asked again after the server's Retry-After, and said in words.
          const wait = isNum(error.retryAfter) ? Math.min(Math.max(error.retryAfter, 1), 60) : 5;
          chart.retryAt = Date.now() + wait * 1000;
          chart.unavailable = { until: chart.retryAt };
        }
        if (error && error.message === 'HTTP 422' && tf !== state.timeframe) {
          // The server cannot show this timeframe (another source than when it was picked):
          // back to the signal timeframe, which every source has.
          chart.loading = false;
          chart.supported = (chart.supported || TF_ORDER).filter(function (id) {
            return id !== tf;
          });
          pickTimeframe(state.timeframe);
          return;
        }
        // Not answered after all. Without this the ticks that follow would move the last
        // known time on, and the candle that missed its close would stay wrong for good.
        chart.stale = true;
        if (!(error instanceof AuthError)) {
          chart.loadError = panelFailure(error); // the note says so, with «Дахин оролдох» (renderChartNote)
        }
        if (!(error instanceof AuthError) && chart.bars.length === 0) {
          const reopens = reopenWords();
          chartMessage(
            (error && error.status === 503
              ? 'Эх үүсвэр ' + tf + ' лааг одоогоор өгөхгүй байна (түр саатал). Дахин оролдож байна.'
              : 'Лааны түүхийг татаж чадсангүй. Дахин оролдож байна.') +
              (reopens ? ' Зах зээл хаалттай: ' + reopens + '.' : '')
          );
        }
        safe(renderChartNote);
      }
    } finally {
      if (token === chart.request) {
        chart.loading = false;
      }
    }
  }

  /* The guarded form: used by the gap check, a stream reconnect and a page that became visible. */
  function requestCandles() {
    if (!chart.series || chart.loading || Date.now() - chart.startedAt < CANDLE_PAUSE_MS || Date.now() < chart.retryAt) {
      return;
    }
    loadCandles(chart.loadedTf !== chart.tf); // nothing on screen yet: start at the newest candle
  }

  function setBars(tf, bars, resetView) {
    // A reload of the same timeframe (a gap, a moved history counter, a new display zone) keeps
    // what the user looks at: the same candles in view at the same zoom.
    let keep = null;
    if (!resetView && chart.loadedTf === tf) {
      safe(function () {
        keep = captureView();
      });
    }
    chart.stale = false; // a fresh load answers every gap seen so far
    chart.resetPending = false;
    chart.loadError = null;
    chart.okAt = nowSeconds();
    chart.shift = state.offset * 3600;
    chart.bars = bars;
    chart.turns = null;
    chart.index = new Map();
    for (let i = 0; i < bars.length; i += 1) {
      chart.index.set(bars[i].time, i);
    }
    chart.loadedTf = tf;
    chart.last[tf] = bars.length ? bars[bars.length - 1].time : null;
    chart.hover = null;
    chart.series.setData(bars.map(chartBar));
    safe(function () {
      if (chart.volume) {
        chart.volume.setData(bars.map(volumeBar));
      }
    });
    if (resetView && bars.length) {
      startView(); // the chosen «Харах хүрээ» over these candles, or the newest at the default zoom
    } else if (keep) {
      safe(function () {
        restoreView(keep);
      });
    }
    safe(updatePriceLabel);
    safe(updateFollowButton);
    safe(renderViewRange); // which «Харах хүрээ» options these candles can hold
    chartMessage(bars.length ? '' : emptyChartWords(tf));
    updateMarkers();
    renderLegend();
    safe(syncForecast);
    safe(syncEma); // «EMA 50 / 100» over these candles (a new interval, a reload, another display zone)
    safe(syncAnalysisZones); // the zones of this interval («Зах зээлийн шинжилгээ»), now that its candles are here
    safe(focusAfterLoad); // an old signal asked for on another timeframe: move to it now
    safe(syncRangeCone);
  }

  function rememberBar(bar) {
    const copy = barOf(bar);
    const at = chart.index.get(bar.time);
    if (at === undefined) {
      chart.index.set(bar.time, chart.bars.length);
      chart.bars.push(copy);
    } else {
      chart.bars[at] = copy;
    }
  }

  /*
   * The newest bars of a tick, used only while the chart's own stream is silent or broken (one
   * writer). One origin per timeframe: the tick's M15 bars are the feed's own candles, as is the
   * M15 history, so they may be drawn on M15. Its H1 bars are the filter's view, built from the
   * feed's M15 candles, while the H1 history comes from the source's own 1h candles: they are
   * never drawn. Any timeframe but M15 asks for its newest candles instead (requestTail).
   */
  function applyBars(tickBars) {
    if (!chart.series || !tickBars || typeof tickBars !== 'object' || liveDrawing()) {
      return;
    }
    const tf = chart.tf;
    if (tf === state.timeframe) {
      if (Array.isArray(tickBars[tf])) {
        applyList(tf, tickBars[tf], 'tick');
      }
      // ({} while the feed is down: nothing moves then.)
    } else if (Object.keys(tickBars).length > 0) {
      // ({} while the feed is down: nothing moves then.)
      if (chart.loadedTf !== tf) {
        requestCandles(); // still on their way, or an earlier load failed: then ask again
      } else {
        requestTail();
      }
    }
  }

  /* The newest candles of a timeframe while its chart stream is silent. One request at a time, never a queue. */
  async function requestTail() {
    const tf = chart.tf;
    // Not while the page has been hidden for a while: nobody looks, and the history is loaded again when it shows.
    if (chart.tailBusy || chart.loading || state.leaving || chart.loadedTf !== tf || awayLong()) {
      return;
    }
    if (chart.stale) {
      requestCandles(); // a candle on screen missed its close: the whole history, not a tail
      return;
    }
    if (Date.now() - chart.tailAt < TAIL_EVERY_MS || Date.now() < chart.retryAt) {
      return;
    }
    chart.tailBusy = true;
    chart.tailAt = Date.now();
    const token = chart.request; // a new choice or a reload makes this answer an old one
    try {
      const body = await getJSON('/api/candles?timeframe=' + encodeURIComponent(tf) + '&limit=' + TAIL_BARS);
      if (token === chart.request && !chart.loading && chart.loadedTf === tf && !liveDrawing()) {
        chart.tailFails = 0;
        chart.unavailable = null;
        if (isNum(body && body.rev) && isNum(chart.rev) && body.rev !== chart.rev) {
          chart.stale = true; // older candles changed on the server: the whole history again
        }
        applyList(tf, body && Array.isArray(body.bars) ? body.bars : [], 'tail');
      }
    } catch (error) {
      if (token === chart.request) {
        chart.tailFails += 1;
        if (error && error.status === 503) {
          const wait = isNum(error.retryAfter) ? Math.min(Math.max(error.retryAfter, 1), 60) : 5;
          chart.retryAt = Date.now() + wait * 1000;
          chart.unavailable = { until: chart.retryAt };
        }
      }
    } finally {
      chart.tailBusy = false;
      safe(renderChartNote);
    }
  }

  /*
   * The market closed while the chart's own stream was silent: a tick carries no candles then, so the last candle
   * would stay a forming one until the reopening. Its final values are asked for, every 15 s until they are here.
   */
  function finishLastCandle() {
    const last = chart.bars[chart.bars.length - 1];
    if (!last || last.closed !== false || state.lost || marketState().open || liveDrawing() ||
        estimatedNow() < candleEnd(last.time, chart.loadedTf) + 5 || Date.now() - chart.tailAt < 15000) {
      return;
    }
    requestTail();
  }

  /*
   * Bars of the chart stream, a tick or a tail request (``via``: 'stream', 'tick', 'tail'), oldest
   * first. The candle on screen and the next one are drawn with update(): the forming candle moves
   * in place, a candle that closes keeps its final values and the next one is added once. An
   * older candle of the list may only get its final values (a closed one whose values were
   * confirmed after the close); it never becomes a forming one again. A list that starts after
   * the candle on screen, or jumps over a candle, is a missed close: the whole history is loaded
   * again. A `joined` row jumps over closed market hours only: it is the next candle.
   */
  function applyList(tf, list, via) {
    if (!chart.series || tf !== chart.tf || !Array.isArray(list) || list.length === 0) {
      return;
    }
    if (chart.loadedTf !== tf) {
      requestCandles(); // still on their way, or an earlier load failed: then ask again
      return;
    }
    let last = chart.last[tf];
    if (last === null || last === undefined) {
      requestCandles();
      return;
    }
    // When the list no longer carries the candle we hold, that candle never got its close: load again.
    let reload = validBar(list[0]) && list[0].time > last;
    let added = false;
    let closedChanged = false;
    for (const row of list) {
      if (!validBar(row)) {
        continue;
      }
      if (row.time < last) {
        const at = chart.index.get(row.time);
        const bar = updateBar(row);
        if (at !== undefined && row.closed !== false && barDiffers(chart.bars[at], bar)) {
          try {
            chart.series.update(chartBar(bar), true); // an existing candle that is not the newest
            if (chart.volume) {
              chart.volume.update(volumeBar(bar), true);
            }
          } catch (error) {
            reload = true;
            break;
          }
          chart.bars[at] = bar;
          closedChanged = true;
        }
        continue;
      }
      if (row.time > nextOpen(last, tf) && row.joined !== true) {
        reload = true; // a gap: more than one candle ahead
        break;
      }
      const bar = updateBar(row);
      const isNew = !chart.index.has(bar.time);
      if (!isNew) {
        const kept = chart.bars[chart.index.get(bar.time)];
        if (kept.closed && !bar.closed) continue; // a late tick cannot undo a final close
        if (bar.closed && barDiffers(kept, bar)) closedChanged = true;
      }
      try {
        chart.series.update(chartBar(bar));
        if (chart.volume) {
          chart.volume.update(volumeBar(bar));
        }
      } catch (error) {
        reload = true;
        break;
      }
      rememberBar(bar);
      last = bar.time;
      chart.last[tf] = last;
      added = added || isNew;
    }
    if (via !== 'stream') {
      live.fallbackWall = Date.now(); // the chart moves by the tick or by tail requests now
      live.fallbackAt = via === 'tick' && state.tick && isNum(state.tick.now) ? state.tick.now : estimatedNow();
    }
    // The newest candle answer drawn: the time «Хуучирсан · сүүлд амжилттай» names after a failure.
    chart.okAt = via === 'stream' && live.data && isNum(live.data.at) ? live.data.at : via === 'tick' && isNum(live.fallbackAt) ? live.fallbackAt : nowSeconds();
    if (reload) {
      chart.stale = true;
    }
    if (chart.stale) {
      requestCandles(); // asked again on every update until a load succeeds
    }
    if (added || closedChanged) {
      chart.turns = null;
      safe(updateMarkers);
    }
    if (added) {
      safe(updateFollowButton);
      safe(renderViewRange); // the loaded span grew: an option that was too long may fit now (its reason with it)
    }
    if (chart.hover === null) {
      renderLegend();
    }
    safe(updatePriceLabel);
    safe(syncEma); // the forming candle moved, or one closed: the lines' newest point follows it
    safe(syncRangeCone);
  }

  // ------------------------------------------------- the chart's own candle stream

  /* Whether the chart stream delivers now for the timeframe on screen: then it alone draws. */
  function liveDrawing() {
    const source = live.source;
    return (
      Boolean(source) &&
      typeof window.EventSource === 'function' &&
      source.readyState === window.EventSource.OPEN &&
      live.tf === chart.tf &&
      live.data !== null &&
      live.data.error === null &&
      live.data.bars.length > 0 &&
      Date.now() - live.lastWall < LIVE_SILENT_MS
    );
  }

  /*
   * The state of the chart's own candles, apart from the feed's status in the header:
   * {kind: 'wait' | 'live' | 'poll' | 'late' | 'down' | 'closed', at: the source's time of the newest update or null}.
   */
  function liveState() {
    const data = live.data;
    const now = Date.now();
    const at = data && data.tf === chart.tf ? data.at : null;
    if (state.lost) {
      return { kind: 'down', at: newestAt(at) };
    }
    const market = marketState();
    if (!market.open) {
      return { kind: 'closed', at: market.closesAt }; // nothing is to come: neither late nor down
    }
    if (data && data.tf === chart.tf && now - live.lastWall < LIVE_SILENT_MS && live.source && live.tf === chart.tf) {
      if (data.error !== null) {
        return { kind: 'down', at: at };
      }
      if (data.age === null) {
        return { kind: 'wait', at: at };
      }
      const age = data.age + (now - live.lastWall) / 1000;
      if (age > LIVE_DOWN_S) {
        return { kind: 'down', at: at };
      }
      if (age > LIVE_LATE_S) {
        return { kind: 'late', at: at };
      }
      return { kind: data.mode === 'stream' ? 'live' : 'poll', at: at };
    }
    // The chart stream is silent or broken: the tick (M15) or tail requests keep the chart.
    const fallback = live.fallbackWall > 0 && chart.loadedTf === chart.tf;
    if (fallback && now - live.fallbackWall < FALLBACK_FRESH_MS && !chart.unavailable) {
      return { kind: 'poll', at: newestAt(at) };
    }
    if (!fallback && !(data && data.tf === chart.tf)) {
      return { kind: chart.unavailable ? 'down' : 'wait', at: null };
    }
    const quiet = now - Math.max(live.lastWall, live.fallbackWall);
    const down = chart.unavailable || chart.tailFails >= TAIL_FAILS_SHOWN || quiet > LIVE_DOWN_S * 1000;
    return { kind: down ? 'down' : 'late', at: newestAt(at) };
  }

  function newestAt(at) {
    const fallback = chart.loadedTf === chart.tf ? live.fallbackAt : null;
    if (isNum(at) && isNum(fallback)) {
      return Math.max(at, fallback);
    }
    return isNum(at) ? at : isNum(fallback) ? fallback : null;
  }

  /* The chip beside the chart's title: the real source and symbol, and the state of its candles. */
  function renderLiveState() {
    const chip = $('chart-live');
    if (!chip) {
      return;
    }
    const now = estimatedNow();
    const seen = liveState();
    let words = LIVE_WORDS[seen.kind];
    if (seen.kind !== 'live' && seen.kind !== 'wait' && seen.kind !== 'closed' && isNum(seen.at)) {
      words += ' · сүүлд ' + fmtStampSec(seen.at, now);
    }
    const text = sourceFull() + ' · ' + words;
    const key = seen.kind + '|' + text;
    if (key === live.stateKey) {
      return;
    }
    live.stateKey = key;
    const className = 'live-chip is-' + seen.kind;
    if (chip.className !== className) {
      chip.className = className;
    }
    setText($('chart-live-text'), text);
    chip.title = LIVE_HINTS[seen.kind];
    safe(updatePriceLabel); // its colour follows the state
    safe(renderChartNote);
  }

  /* One chart stream event (docs/WEB.md "The chart's live stream"). Only the newest choice's are used. */
  function onChartEvent(source, raw) {
    if (source !== live.source) {
      return;
    }
    let data;
    try {
      data = JSON.parse(raw);
    } catch (error) {
      return;
    }
    if (!data || typeof data !== 'object' || data.timeframe !== live.tf || live.tf !== chart.tf) {
      return;
    }
    const bars = Array.isArray(data.bars) ? data.bars.filter(validBar) : [];
    if (bars.some(function (bar) { return candleOpen(bar.time, live.tf) !== bar.time; })) {
      return; // not candles of this timeframe: nothing of another origin is drawn under its title
    }
    const error = data.error === null || data.error === undefined ? null : String(data.error);
    live.pause = 0;
    live.lastWall = Date.now();
    live.data = {
      tf: live.tf,
      mode: data.mode === 'stream' ? 'stream' : 'poll',
      at: isNum(data.at) ? data.at : null,
      age: isNum(data.age) ? data.age : null,
      error: error,
      retryAfter: isNum(data.retry_after) ? data.retry_after : null,
      bars: bars,
    };
    if (error !== null) {
      // The source gives nothing right now: nothing is drawn as current, and it is said in words.
      const wait = live.data.retryAfter !== null ? Math.min(Math.max(live.data.retryAfter, 1), 60) : 5;
      chart.unavailable = { until: Date.now() + wait * 1000 };
    } else {
      chart.unavailable = null;
      chart.tailFails = 0;
      // Candles older than the newest three changed on the server (a refill after a reconnect, a
      // reload, a hole that healed), or the number of holes did: the history is loaded again, with
      // the view kept. Until a load succeeds every event asks again (chart.stale).
      if (chart.loadedTf === live.tf) {
        if (isNum(data.rev) && isNum(chart.rev) && data.rev !== chart.rev) {
          chart.stale = true;
        }
        if (isNum(data.gaps) && live.gaps !== null && data.gaps !== live.gaps) {
          chart.stale = true;
        }
      }
      if (isNum(data.gaps)) {
        live.gaps = data.gaps;
      }
      if (bars.length) {
        applyList(live.tf, bars, 'stream');
      } else if (chart.stale) {
        requestCandles();
      }
    }
    safe(renderLiveState);
    safe(renderChartNote);
  }

  /*
   * Whether the page has been hidden for longer than HIDDEN_CLOSE_MS. A browser allows about six
   * connections to one server over HTTP/1.1, and every tab keeps its tick stream open (signals are
   * announced from hidden tabs too): a tab hidden that long gives its chart stream back, makes no
   * tail requests, and opens the stream again when it shows. A short hide (switching tabs for a
   * moment, a page shown for an instant) changes nothing.
   */
  function awayLong() {
    return document.hidden && live.hiddenSince !== null && Date.now() - live.hiddenSince > HIDDEN_CLOSE_MS;
  }

  /* Open the chart stream for the timeframe on screen (one at a time; the old one is closed). */
  function openChartStream() {
    if (!live.started || state.leaving || !chart.series || typeof window.EventSource !== 'function' || awayLong()) {
      return;
    }
    const tf = chart.tf;
    if (live.source && live.tf === tf && live.source.readyState !== window.EventSource.CLOSED) {
      return;
    }
    closeChartStream();
    let source;
    try {
      source = new window.EventSource('/api/candles/stream?timeframe=' + encodeURIComponent(tf));
    } catch (error) {
      scheduleChartReopen();
      return;
    }
    live.source = source;
    live.tf = tf;
    live.openedAt = Date.now();
    source.addEventListener('candles', function (event) {
      safe(function () {
        onChartEvent(source, event.data);
      });
    });
    source.addEventListener('error', function () {
      if (live.source !== source) {
        return;
      }
      // Reconnecting by itself (the browser does after a drop) or given up (an error answer:
      // 401, 422, 503): the tick or tail requests draw meanwhile.
      safe(renderLiveState);
      if (source.readyState === window.EventSource.CLOSED) {
        scheduleChartReopen();
      }
    });
  }

  function closeChartStream() {
    if (live.timer !== null) {
      window.clearTimeout(live.timer);
      live.timer = null;
    }
    if (live.source) {
      live.source.close();
      live.source = null;
    }
  }

  /* After an error answer: a pause that grows (2, 5, 10, 30 s), then a snapshot (it finds a session that ended) and a new stream. */
  function scheduleChartReopen() {
    if (live.timer !== null || state.leaving) {
      return;
    }
    const pause = LIVE_PAUSES_MS[Math.min(live.pause, LIVE_PAUSES_MS.length - 1)];
    live.pause += 1;
    live.timer = window.setTimeout(async function () {
      live.timer = null;
      await refreshSnapshot(); // goes to /login when the session has ended
      openChartStream();
    }, pause);
  }

  /* Every second: a chart stream that is missing, given up or silent for long is opened again. */
  function checkChartStream() {
    if (!live.started || state.leaving || !chart.series || typeof window.EventSource !== 'function') {
      return;
    }
    if (awayLong()) {
      if (live.source) {
        closeChartStream(); // a tab hidden for a while holds no chart stream (see awayLong)
      }
      return;
    }
    const source = live.source;
    if (!source || source.readyState === window.EventSource.CLOSED || live.tf !== chart.tf) {
      if (live.timer === null) {
        openChartStream();
      }
      return;
    }
    const quiet = Date.now() - Math.max(live.lastWall, live.openedAt);
    if (source.readyState === window.EventSource.OPEN && quiet > LIVE_RESTART_MS && Date.now() - live.restartedAt > LIVE_RESTART_MS) {
      live.restartedAt = Date.now();
      closeChartStream();
      openChartStream();
    }
  }

  // ------------------------------------------------- the view: zoom, scrolling, «Шууд ханш руу»

  /*
   * What the user looks at, to keep it across a reload of the candles: following the newest
   * candle (its distance from the right edge), or a place in the history (the candle at the
   * left edge, by its time, and the width in candles).
   */
  function captureView() {
    if (!chart.api || !chart.bars.length) {
      return null;
    }
    const scale = chart.api.timeScale();
    if (!(scale.width() > 0)) {
      return null; // not laid out (a hidden page): there is no view to keep
    }
    const range = scale.getVisibleLogicalRange();
    const first = scale.timeToIndex(toChartTime(chart.bars[0].time), false);
    const last = scale.timeToIndex(toChartTime(chart.bars[chart.bars.length - 1].time), false);
    if (!range || !isNum(range.from) || !isNum(range.to) || !(range.to > range.from) || !isNum(first) || !isNum(last)) {
      return null;
    }
    if (range.to >= last) {
      return { following: true, position: scale.scrollPosition() };
    }
    const at = Math.max(0, Math.min(chart.bars.length - 1, Math.round(range.from) - first));
    return { following: false, time: chart.bars[at].time, offset: range.from - (first + at), width: range.to - range.from };
  }

  function restoreView(view) {
    const scale = chart.api.timeScale();
    if (view.following) {
      scale.scrollToPosition(view.position, false);
      return;
    }
    const index = scale.timeToIndex(toChartTime(view.time), true);
    if (isNum(index)) {
      scale.setVisibleLogicalRange({ from: index + view.offset, to: index + view.offset + view.width });
    }
  }

  // Hidden series reserve future timestamps. Never zoom or drag into a pane of only those slots.
  function keepConeAnchor(scale, range, last) {
    if (!rangeCone.drawn || !range || !isNum(last) || rangeCone.adjusting) return;
    // Short history presets intentionally show as few as three actual candles.
    if (range.from <= last - 2) return;
    const width = range.to - range.from;
    const left = last - Math.min(20, width / 4);
    if (!(width > 0) || range.from <= left + 0.01) return;
    rangeCone.adjusting = true;
    try {
      scale.setVisibleLogicalRange({from: left, to: left + width});
    } finally {
      rangeCone.adjusting = false;
    }
  }

  /* «Шууд ханш руу» is shown while the newest candle is out of view. */
  function updateFollowButton() {
    const button = $('chart-follow');
    if (!button) {
      return;
    }
    let away = false;
    if (chart.api && chart.bars.length && chart.loadedTf === chart.tf) {
      const scale = chart.api.timeScale();
      const range = scale.getVisibleLogicalRange();
      const index = scale.timeToIndex(toChartTime(chart.bars[chart.bars.length - 1].time), false);
      keepConeAnchor(scale, range, index);
      away = Boolean(range) && isNum(index) && (index > range.to || index < range.from);
      const axis = chart.api.priceScale('right').width();
      if (isNum(axis) && axis > 0) {
        // Both the follow button and the forecast guide share this plot.
        button.parentElement.style.setProperty('--axis-width', Math.round(axis) + 'px');
      }
      // While the newest candle is in view, a zoom (wheel, pinch) keeps the right edge where it is,
      // as on TradingView: zooming in never pushes the newest candle out and stops the following.
      // Scrolled into the history, a zoom centres on the pointer.
      if (chart.anchored !== !away) {
        chart.anchored = !away;
        scale.applyOptions({ rightBarStaysOnScroll: !away });
      }
    }
    show(button, away);
  }

  /* Whether the reader asked the system for less motion (the stylesheet honours it too). */
  function reducedMotion() {
    try {
      return typeof window.matchMedia === 'function' && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    } catch (error) {
      return false;
    }
  }

  /* The newest candle at the right edge, at the same zoom. The chart's scrollToRealTime always animates (400 ms):
     with reduced motion the same position (the time scale's right offset) is taken at once. */
  function toRealTime(scale) {
    if (!reducedMotion()) {
      scale.scrollToRealTime();
      return;
    }
    const options = typeof scale.options === 'function' ? scale.options() : null;
    scale.scrollToPosition(options && isNum(options.rightOffset) ? options.rightOffset : 0, false);
  }

  /* Back to the newest candle at the same zoom; from there the chart follows new candles again. */
  function onFollowClick() {
    if (chart.api) {
      if (rangeCone.drawn) {
        rangeCone.focusNext = true;
        plotRangeCone(rangeCone.drawn);
      } else {
        toRealTime(chart.api.timeScale());
      }
    }
    safe(updateFollowButton);
  }

  // ----- «Харах хүрээ»: how much of the loaded candles is in view, apart from the interval

  /*
   * History presets only set the visible range over the candles
   * already loaded: it never asks the server for anything and never changes the interval (chart.tf).
   * The choice is kept in this browser and put back after an interval change and after a fresh load
   * (startView). An option the loaded candles cannot hold is off, with the reason in words. A zoom by
   * hand (wheel, pinch, the price axis) shows «Гараар»; a scroll keeps the width and the choice, and
   * «Шууд ханш руу» keeps the width too.
   */
  const RANGES = [
    ['30m', '30 мин', 1800],
    ['1h', '1 цаг', 3600],
    ['6h', '6 цаг', 6 * 3600],
    ['1d', '1 өдөр', 86400],
    ['2d', '2 өдөр', 2 * 86400],
    ['5d', '5 өдөр', 5 * 86400],
    ['all', 'Бүгд', null],
  ];
  const RANGE_MIN_CANDLES = 3; // a span shorter than this many candles of the interval is no view of it
  const RANGE_RIGHT_GAP = 4; // empty candles right of the newest one, as the chart's own rightOffset
  // The chart applies a range the page sets in a later frame (read back at once, it is still the old one), and
  // says so then: its change events until this long after the page set it are the page's own, never a zoom.
  const RANGE_SETTLE_MS = 600;
  const viewRange = {
    choice: storedRange(), // the option picked last ('6h' ... 'all'), or null: the chart's default zoom
    width: null, // candles in view just after the last choice or reset; another width by hand is «Гараар»
    px: 0, // the chart's width then, in pixels: a new width is a resize (the window, full screen), not a zoom
    manual: false, // zoomed by hand since: «Гараар»
    pending: false, // the chart had no size (its screen hidden): the choice goes in once it has one
    applying: false, // the page itself is setting the range: its change events are not the reader's
    settleUntil: 0, // Date.now() until which a change event sets the width above instead of being a zoom
  };

  function storedRange() {
    const kept = readStore(STORE.range);
    return rangeRow(kept) ? kept : null;
  }

  function rangeRow(id) {
    for (const row of RANGES) {
      if (row[0] === id) {
        return row;
      }
    }
    return null;
  }

  /* Seconds of one candle of tf; a month counts 30 days (only for comparing spans). */
  function tfSeconds(tf) {
    const months = pick(MONTHS, tf);
    return months === undefined ? STEP[tf] : months * 30 * 86400;
  }

  /*
   * What the loaded candles of the interval on screen cover, in seconds: {span}; null while none. Candles times the
   * interval's length, not clock time: «1 өдөр» on a Monday morning is a day of trading, the closed hours not counted.
   */
  function rangeReach() {
    if (!chart.bars.length || chart.loadedTf !== chart.tf || !tfSeconds(chart.tf)) {
      return null;
    }
    return { span: chart.bars.length * tfSeconds(chart.tf) };
  }

  /* '25 цаг', '5.2 өдөр': a span in words, rounded down (never more than the candles hold). */
  function spanWords(seconds) {
    if (seconds < 3600) return Math.max(1, Math.floor(seconds / 60)) + ' мин';
    if (seconds < 2 * 86400) {
      return Math.max(1, Math.floor(seconds / 3600)) + ' цаг';
    }
    return String(Math.floor((seconds / 86400) * 10) / 10) + ' өдөр';
  }

  /* Why option `id` is off on the interval on screen: 'long' (past the loaded candles), 'short' (under
     RANGE_MIN_CANDLES candles) or '' (it can be shown; 'all' always can). */
  function rangeLimit(id, reach) {
    const row = rangeRow(id);
    if (!row || row[2] === null || !reach) {
      return '';
    }
    if (row[2] > reach.span) {
      return 'long';
    }
    if (row[2] < RANGE_MIN_CANDLES * tfSeconds(chart.tf)) {
      return 'short';
    }
    return '';
  }

  /* What the view shows for option `id`: itself; 'all' when it is longer than the loaded candles (as much
     as there is); null (the default zoom) without a choice or for one shorter than a few candles. */
  function rangeShown(id, reach) {
    if (!rangeRow(id) || !reach) {
      return null;
    }
    const limit = rangeLimit(id, reach);
    return limit === 'long' ? 'all' : limit === 'short' ? null : id;
  }

  /* The logical range of option `id`: as many of the newest candles as fill it, plus the right gap. */
  function rangeLogical(id, scale) {
    const bars = chart.bars;
    const last = bars.length - 1;
    const row = rangeRow(id);
    let at = 0;
    if (row && row[2] !== null) {
      at = Math.max(0, bars.length - Math.max(1, Math.floor(row[2] / tfSeconds(chart.tf))));
    }
    const from = scale.timeToIndex(toChartTime(bars[at].time), false);
    const to = scale.timeToIndex(toChartTime(bars[last].time), false);
    if (!isNum(from) || !isNum(to)) {
      return null;
    }
    // Projected closes have their own slots. Preserve the requested number of real candles.
    const steps = chart.coneSteps || 0;
    const extra = steps ? steps + (bars[last].closed === false ? 0 : 1) + 2 : RANGE_RIGHT_GAP;
    return { from: from - 0.5, to: to + extra };
  }

  /*
   * The width the page just set becomes the one a zoom by hand is measured against: `wanted` (the logical range
   * it asked for), else (the default zoom) the width now in view. Either way the chart's own change events of the
   * next RANGE_SETTLE_MS set it again (onViewRangeChange): the chart applies a range in a later frame, so the
   * width read back at once is still the old one, and taking that for the choice made every pick look like a zoom.
   */
  function noteViewWidth(scale, wanted) {
    const range = scale.getVisibleLogicalRange();
    const px = scale.width();
    viewRange.px = isNum(px) ? px : 0;
    const inView = px > 0 && range && isNum(range.from) && isNum(range.to) && range.to > range.from ? range.to - range.from : null;
    viewRange.width = px > 0 && isNum(wanted) && wanted > 0 ? wanted : inView;
    viewRange.settleUntil = Date.now() + RANGE_SETTLE_MS;
  }

  /*
   * The chosen range over the loaded candles, or the newest candles at the default zoom without a choice.
   * False when there is nothing to put it on (no candles of this interval yet). A chart without a size
   * (its screen hidden) gets the default zoom now and the choice once it has a size (onChartSize).
   */
  function applyViewRange() {
    if (!chart.api || !chart.bars.length || chart.loadedTf !== chart.tf) {
      return false;
    }
    const scale = chart.api.timeScale();
    const shown = rangeShown(viewRange.choice, rangeReach());
    let logical = null;
    viewRange.applying = true;
    try {
      logical = shown && scale.width() > 0 ? rangeLogical(shown, scale) : null;
      if (logical) {
        scale.setVisibleLogicalRange(logical);
      } else {
        scale.resetTimeScale();
      }
    } finally {
      viewRange.applying = false;
    }
    viewRange.pending = !(scale.width() > 0) && shown !== null;
    viewRange.manual = false;
    noteViewWidth(scale, logical ? logical.to - logical.from : null);
    safe(renderViewRange);
    return true;
  }

  /* The view a fresh load starts with (setBars on a new interval, «Шууд самбар» shown again with nothing kept). */
  function startView() {
    if (!applyViewRange() && chart.api) {
      chart.api.timeScale().resetTimeScale();
    }
  }

  /* A click on an option: only the visible range changes (no request, no other interval). */
  function pickViewRange(id, button) {
    if (!rangeRow(id)) {
      return;
    }
    if (button && button.getAttribute('aria-disabled') === 'true') {
      announce(button.title); // off on this interval: the reason, and nothing changes
      return;
    }
    fs.held = null;
    viewRange.choice = id;
    writeStore(STORE.range, id);
    if (!applyViewRange()) {
      safe(renderViewRange); // no candles yet: the choice waits for them (setBars)
    }
  }

  /* A change of the visible range: a new chart width keeps the span in view (a resize, not a zoom); another
     span at the same width is a zoom by hand: «Гараар». */
  function onViewRangeChange() {
    if (!chart.api || viewRange.applying || viewRange.manual) {
      return;
    }
    if (!screenShown('live') || screens.restoring) {
      return; // hidden (0 px wide), or its view is being put back (enterLive)
    }
    const scale = chart.api.timeScale();
    const px = scale.width();
    const range = scale.getVisibleLogicalRange();
    if (!(px > 0) || !range || !isNum(range.from) || !isNum(range.to) || !(range.to > range.from)) {
      return;
    }
    const width = range.to - range.from;
    if (viewRange.width === null || Date.now() <= viewRange.settleUntil) {
      // The range the page itself just set, as the chart applied it (or the first one seen): the width to keep.
      viewRange.width = width;
      viewRange.px = px;
      return;
    }
    const holding = Boolean(fs.held) && Date.now() <= fs.heldUntil; // full screen in or out: applyHeldView puts it back
    if (px !== viewRange.px || holding) {
      viewRange.px = px;
      if (!holding && Math.abs(width - viewRange.width) > 0.01) {
        const kept = viewRange.width;
        viewRange.applying = true;
        try {
          scale.setVisibleLogicalRange({ from: range.to - kept, to: range.to });
        } finally {
          viewRange.applying = false;
        }
        viewRange.settleUntil = Date.now() + RANGE_SETTLE_MS; // its change event comes in a later frame
        viewRange.width = kept;
      }
      return;
    }
    if (Math.abs(width - viewRange.width) > Math.max(0.5, viewRange.width * 0.02)) {
      viewRange.manual = true;
      safe(renderViewRange);
    }
  }

  /* The chart got a size: a choice that waited for one goes in now. */
  function onChartSize() {
    if (viewRange.pending && chart.api && screenShown('live') && !screens.restoring && chart.api.timeScale().width() > 0) {
      applyViewRange();
    }
  }

  // Show candle times only. Future slots and empty space added by panning are excluded.
  function renderHistoryWindow() {
    const node = $('range-window');
    const bars = chart.bars;
    const visible = chart.api && chart.loadedTf === chart.tf && bars.length && chart.api.timeScale().getVisibleRange();
    if (!visible || !isNum(visible.from) || !isNum(visible.to)) {
      setText(node, '');
      return;
    }
    const last = bars[bars.length - 1];
    const from = Math.max(visible.from - chart.shift, bars[0].time);
    const to = Math.min(visible.to - chart.shift, last.time);
    if (from > to) {
      setText(node, '');
      return;
    }
    const end = Math.min(candleEnd(to, chart.tf), nowSeconds());
    const sameDay = dayIndex(from) === dayIndex(end);
    const format = sameDay ? fmtClock : tfSeconds(chart.tf) >= 86400 ? fmtDate : fmtDateTime;
    setText(node, format(from) + '–' + format(end) + ' ' + tzText());
    node.title = 'Харагдаж буй лаанууд · ' + fmtDateTime(from) + ' – ' + fmtDateTime(end) + ' ' + tzText();
  }

  function renderViewRange() {
    const group = $('range-pick');
    if (!group) {
      return;
    }
    const reach = rangeReach();
    const long = [];
    const short = [];
    for (const button of group.querySelectorAll('[data-range]')) {
      const id = button.getAttribute('data-range');
      const row = rangeRow(id);
      if (!row) {
        continue;
      }
      const limit = rangeLimit(id, reach);
      let title = id === 'all' ? 'Ачаалсан бүх лааг харах' : 'Өмнөх лаанууд · ' + row[1];
      if (limit === 'long') {
        long.push(row[1]);
        title = 'Ачаалсан ' + chart.tf + ' түүх ' + spanWords(reach.span) + ': ' + row[1] + ' багтахгүй';
      } else if (limit === 'short') {
        short.push(row[1]);
        title = row[1] + ' нь ' + chart.tf + ' интервалд ' + RANGE_MIN_CANDLES + ' лаа ч хүрэхгүй';
      }
      button.setAttribute('aria-pressed', String(!viewRange.manual && id === rangeShown(viewRange.choice, reach)));
      button.setAttribute('aria-disabled', limit ? 'true' : 'false');
      button.hidden = Boolean(limit);
      button.title = title;
    }
    const compact = $('range-compact');
    if (compact) {
      for (const [id, label] of RANGES) {
        let option = compact.querySelector('[value="' + id + '"]');
        if (!option) {
          option = new Option(label, id);
          compact.add(option);
        }
        option.disabled = option.hidden = Boolean(rangeLimit(id, reach));
      }
      compact.value = viewRange.manual ? '' : rangeShown(viewRange.choice, reach) || '';
    }
    show($('range-state'), viewRange.manual);
    const parts = [];
    const chosen = rangeRow(viewRange.choice);
    if (chosen && rangeLimit(viewRange.choice, reach)) {
      parts.push(
        '«' + chosen[1] + '» энэ интервалд багтахгүй: ' +
          (rangeShown(viewRange.choice, reach) === 'all' ? 'ачаалсан бүх лааг' : 'анхдагч томруулгаар') + ' харуулж байна.'
      );
    }
    if (long.length) {
      parts.push('Ачаалсан ' + chart.tf + ' түүх ' + spanWords(reach.span) + ' тул ' + long.join(', ') + ' багтахгүй.');
    }
    if (short.length) {
      parts.push(short.join(', ') + ' нь ' + chart.tf + ' интервалд ' + RANGE_MIN_CANDLES + ' лаа ч хүрэхгүй.');
    }
    const note = $('range-note');
    setText(note, parts.join(' '));
    show(note, parts.length > 0);
    renderHistoryWindow();
  }

  /* Chart study only. Arm a local extreme after two neighbours, then allow a
   * short pause before a breakout. Never backdate the arrow to the pivot. */
  function chartTurns(bars, tf) {
    const turns = [];
    const lookback = 12, period = 14, maxWait = 4;
    let run = 0, marked = null, pending = null;
    for (let i = 0; i < bars.length; i += 1) {
      const bar = bars[i];
      const valid = validBar(bar) && bar.closed === true && bar.low <= Math.min(bar.open, bar.close) &&
        bar.high >= Math.max(bar.open, bar.close);
      // A candle joined over closed market hours goes on with the run; any other jump is missing data.
      if (!valid || (run && bar.joined !== true && nextOpen(bars[i - 1].time, tf) !== bar.time)) {
        run = 0;
        marked = null;
        pending = null;
        if (!valid) continue;
      }
      // A reference close, 14 true ranges, the extreme and two complete candles.
      run += 1;
      if (run < period + 4) continue;
      const at = i - 2, pivot = bars[at], first = bars[i - 1];
      let high = -Infinity, low = Infinity;
      for (let j = at - lookback; j < at; j += 1) {
        high = Math.max(high, bars[j].high);
        low = Math.min(low, bars[j].low);
      }
      const bottom = pivot.low < low && pivot.low <= Math.min(first.low, bar.low);
      const top = pivot.high > high && pivot.high >= Math.max(first.high, bar.high);
      if (bottom || top) {
        pending = null; // a new extreme replaces any older setup
        if (bottom && top) continue;
        const side = bottom ? 'BUY' : 'SELL';
        if (side !== marked?.side) marked = null; // an opposite pivot has formed
        let total = 0;
        for (let j = at - period; j < at; j += 1) {
          const previous = bars[j - 1].close;
          total += Math.max(bars[j].high, previous) - Math.min(bars[j].low, previous);
        }
        const atr = total / period;
        const approach = bottom ? high - pivot.low : pivot.high - low;
        if (atr <= 0 || approach < 3 * atr) continue;
        const price = bottom ? pivot.low : pivot.high;
        // A sustained move can invalidate a marked pivot without an opposing swing.
        // Require an independent window and a materially deeper low or higher high.
        if (marked) {
          const extension = bottom ? marked.price - price : price - marked.price;
          if (at - marked.index <= lookback || extension < 3 * atr) continue;
        }
        pending = {at, side, atr, price, trigger: bottom ? first.high : first.low};
      }
      if (!pending) continue;
      const {side, price, trigger, atr} = pending, buy = side === 'BUY';
      if (i - pending.at > maxWait || (buy ? bar.low < price : bar.high > price)) {
        pending = null;
        continue;
      }
      // Require a close through all intervening highs/lows, not just a wick.
      const breakout = buy ? bar.close > Math.max(trigger, bar.open) : bar.close < Math.min(trigger, bar.open);
      const rebound = buy ? bar.close - price : price - bar.close;
      if (breakout && rebound >= atr) {
        turns.push({time: bar.time, side, pivotTime: bars[pending.at].time, price});
        marked = {index: i, side, price};
        pending = null;
      } else {
        pending.trigger = buy ? Math.max(trigger, bar.high) : Math.min(trigger, bar.low);
      }
    }
    return turns;
  }

  // When zoomed out keep every arrow, but give the newest labels on each side room.
  function syncTurnSpacing() {
    const scale = chart.api.timeScale(), range = scale.getVisibleLogicalRange();
    if (!range || !scale.width()) return;
    const every = Math.ceil(58 * (chart.fontScale || 1) * (range.to - range.from) / scale.width());
    if (every !== chart.turnLabelsEvery) {
      chart.turnLabelsEvery = every;
      if (chart.turnsOn && chart.turns?.length) safe(updateMarkers);
    }
  }

  function addTurnMarkers(out) {
    const tf = chart.loadedTf;
    chart.visibleTurns.clear();
    if (!chart.turnsOn || !tf || chart.tf !== tf || !chart.info ||
        chart.info.source !== state.source.name || chart.info.symbol !== state.source.symbol) return;
    if (!chart.turns) {
      const bars = chart.info.partialFirst ? chart.bars.slice(1) : chart.bars;
      chart.turns = chartTurns(bars, tf);
    }
    // Existing trade, journal and fill/exit markers take priority at the same time.
    const taken = new Set(out.map(marker => marker.time));
    const nextLabel = { BUY: Infinity, SELL: Infinity };
    for (let i = chart.turns.length - 1; i >= 0; i -= 1) {
      const turn = chart.turns[i], {side, time} = turn;
      if (taken.has(toChartTime(time))) continue;
      const index = chart.index.get(time);
      const label = nextLabel[side] - index >= chart.turnLabelsEvery ? '◇ ' + side : '';
      if (label) nextLabel[side] = index;
      chart.visibleTurns.set(time, turn);
      out.push(markerOf(time, side, label, 'turn:' + tf + ':' + time, 0.85));
    }
  }

  function renderTurnDetail() {
    const node = $('turn-detail');
    const turn = chart.hover && chart.visibleTurns.get(chart.hover.time);
    show(node, Boolean(turn));
    if (!turn) return;
    node.dataset.side = turn.side;
    const kind = turn.side === 'BUY' ? 'Ёроол' : 'Орой';
    const closed = nextOpen(turn.time, chart.loadedTf);
    setText(node, turn.side + ' · ' + kind + ' ' + fmtPrice(turn.price) + ' (' + fmtDateTime(turn.pivotTime) +
      ') · Батлагдсан ' + fmtDateTime(closed) + ' ' + tzText() + ' · Зөвхөн шинжилгээ');
  }

  function toggleTurns() {
    chart.turnsOn = !chart.turnsOn;
    writeStore(STORE.turns, chart.turnsOn ? '1' : '0');
    $('turns-toggle').setAttribute('aria-pressed', String(chart.turnsOn));
    safe(updateMarkers);
  }

  /* Signals belong to their confirming candle. In the announced journal view, group
   * other signals from the same swing and retain the selected trade's fill and exit. */
  function updateMarkers() {
    if (!chart.markers) {
      return;
    }
    const tf = chart.loadedTf;
    const out = [];
    chart.groupSpots = new Map();
    const signalTf = SIGNAL_INTERVALS.includes(tf);
    const data = signalTf ? chartPositionData() : null;
    // Five matching indicators describe the market. The selective chart marks only
    // plans that also passed the filter and actually obtained the shared paper slot.
    const strict = data?.selectiveOnly || state.tick?.selective_only || state.snap?.selective_only;
    const admitted = new Set();
    if (strict && data) {
      for (const entry of data.entries) {
        if (entry.qualified) admitted.add(entry.picked.side + '|' + entry.picked.time);
      }
    }
    // The announced signals (the journal's log, M15 only) are drawn whatever the layers say (2026-12-16, the
    // owner's choice after the system audit): an e-mailed BUY / SELL is always on its chart.
    const ownFeed = !chart.info || (chart.info.source === state.source.name && chart.info.symbol === state.source.symbol);
    const journal = !strict && ownFeed && tf === state.timeframe && chart.bars.length > 0;
    let log = journal && state.snap && Array.isArray(state.snap.log) ? state.snap.log : [];
    // The log's signals by decision time and by the candle their arrow sits on (candlePlace of the decision time).
    const announcedTimes = new Set(), announcedCandles = new Set();
    for (const row of log) {
      if (row && isNum(row.time) && (row.side === 'BUY' || row.side === 'SELL')) {
        announcedTimes.add(row.side + '|' + row.time);
        announcedCandles.add(candlePlace(row.time, tf)); // either side: no study arrow shares a log signal's candle
      }
    }
    const confirmed = [];
    const marked = new Set();
    let again = false; // a log signal not announced by this run is drawn («BUY (дахин)»): the legend says what it is
    for (const signal of data ? data.signals : []) {
      // Selective mode: the admitted plans are the announced ones. Otherwise a 5/5 study confirmation, never
      // announced: drawn only with «5/5 ба симуляц» on, worded as a study, and never on a log signal's candle
      // (the same decision, or a later study episode whose confirming candle is that candle).
      if (strict ? !admitted.has(signal.side + '|' + signal.signal_time) : !positionsOn) continue;
      if (!strict && (announcedTimes.has(signal.side + '|' + signal.signal_time) ||
          announcedCandles.has(signal.candle_time))) continue;
      const bar = chart.bars[chart.index.get(signal.candle_time)];
      if (!bar || bar.closed === false) continue;
      const label = (strict ? '' : '5/5 ') + signal.side +
        (signal.origin === 'trend' ? ' чиглэл' : signal.origin === 'legacy_m15' ? ' · M15/H1' : '');
      out.push(markerOf(signal.candle_time, signal.side, label, 'signal:' + tf + ':' + signal.signal_time, 1));
      marked.add(signal.side + '|' + signal.candle_time);
      confirmed.push({side: signal.side, time: signal.signal_time});
    }
    if (journal) {
      const groups = new Map();
      let newest = true; // the log is newest first
      for (const row of log) {
        if (!row || !isNum(row.time) || (row.side !== 'BUY' && row.side !== 'SELL')) {
          continue;
        }
        // The arrow's direction and place tell the side. The word is written on the newest
        // signal and on the first one of a run, so back-to-back signals do not pile their
        // labels on top of each other.
        const worded = newest || row.run === 1;
        newest = false;
        // The marker sits on the candle the signal falls in, whatever the chart's timeframe; decided while the
        // market was closed, on the last candle before: an announced signal is never left out.
        const at = candlePlace(row.time, tf);
        if (at === null) {
          continue; // not among the loaded candles
        }
        // email null: not announced by this run of the server (decided again from history at start-up, or late after
        // a pause). Drawn apart, «BUY (дахин)», smaller: it may never have been e-mailed (2026-12-16).
        const live = Boolean(row.email) && typeof row.email === 'object';
        const leg = legOf(row.side, row.time);
        const key = (live ? '' : 'again|') + (leg ? 'leg|' + row.side + '|' + leg : 'one|' + row.side + '|' + at);
        let group = groups.get(key);
        if (!group) {
          group = { key: key, side: row.side, leg: leg, live: live, items: [] };
          groups.set(key, group);
        }
        group.items.push({ at: at, worded: worded });
      }
      const singles = new Map();
      for (const group of groups.values()) {
        const many = group.leg !== null && group.items.length > 1;
        let oldest = Infinity;
        for (const item of group.items) {
          oldest = Math.min(oldest, item.at);
        }
        if (many) {
          for (const item of group.items) {
            const spots = chart.groupSpots.get(item.at) || [];
            spots.push({ key: group.key, side: group.side });
            chart.groupSpots.set(item.at, spots);
          }
        }
        const word = group.side + (group.live ? '' : ' (дахин)');
        const size = group.live ? 1 : 0.85;
        again = again || !group.live;
        if (many && !chart.openGroups.has(group.key)) {
          out.push(againMarker(markerOf(oldest, group.side, word + ' ×' + group.items.length + ' ▸', 'grp:' + group.key,
            group.live ? 1.4 : 1.1), group.live));
          continue;
        }
        // Opened: each signal of the swing numbered from the oldest ("BUY 1/3 ▾", "2/3", "3/3").
        const order = group.items
          .map(function (item) {
            return item.at;
          })
          .sort(function (a, b) {
            return a - b;
          });
        for (const item of group.items) {
          const id = many ? 'grp:' + group.key + '#' + item.at : 'one:' + item.at + group.side;
          let text = item.worded ? word : '';
          if (many) {
            const n = order.indexOf(item.at) + 1;
            text = n === 1 ? word + ' 1/' + order.length + ' ▾' : n + '/' + order.length;
          }
          const known = singles.get(id);
          if (known) {
            known.text = known.text || text;
          } else {
            singles.set(id, { at: item.at, side: group.side, text: text, id: id, size: size, live: group.live });
          }
        }
      }
      for (const item of singles.values()) {
        out.push(againMarker(markerOf(item.at, item.side, item.text, item.id, item.size), item.live));
      }
    }
    if (!positionsOn && (journal || data) && focus.original && !chart.cleanView) {
      log = log.concat(confirmed);
      for (const marker of focusMarkers(log)) {
        if (marker.id === 'focus:signal' && (strict || marked.has(focus.row.side + '|' + (marker.time - chart.shift)))) continue;
        out.push(marker);
      }
    }
    addTurnMarkers(out);
    renderTurnDetail();
    out.sort(function (a, b) { return a.time - b.time; });
    show($('journal-group-legend'), chart.groupSpots.size > 0);
    chart.againMarkers = again;
    show($('journal-again-legend'), again || chart.againLines === true);
    chart.markers.setMarkers(out);
  }

  /* A log signal this run did not announce: grey, so that even a wordless arrow is never taken for an e-mailed one. */
  function againMarker(marker, live) {
    if (!live) marker.color = COLOR.muted;
    return marker;
  }

  function markerOf(at, side, text, id, size) {
    const buy = side === 'BUY';
    return {
      time: toChartTime(at),
      position: buy ? 'belowBar' : 'aboveBar',
      shape: buy ? 'arrowUp' : 'arrowDown',
      color: buy ? COLOR.up : COLOR.down,
      text: text,
      id: id,
      size: size,
    };
  }

  /* The leg id (swing) of a sent signal, from the outcomes answers; null when not known. */
  function legOf(side, time) {
    const leg = panels.legs.map.get(side + '|' + time);
    return typeof leg === 'string' && leg !== '' ? leg : null;
  }

  /*
   * A click on the chart: on a grouped marker it opens or closes that group. The library names
   * the marker under the pointer (hoveredObjectId) only on its arrow; a click in the band where
   * the arrow and its words stand (below a BUY candle, above a SELL candle) counts too, so the
   * small arrow need not be hit exactly (a finger on a phone).
   */
  function onChartClick(param) {
    const id = param && param.hoveredObjectId;
    let key = null;
    if (typeof id === 'string' && id.indexOf('grp:') === 0) {
      key = id.slice(4).split('#')[0];
    } else if (param && isNum(param.time) && param.point && isNum(param.point.y) && chart.groupSpots) {
      const time = param.time - chart.shift;
      const at = chart.index.get(time);
      const bar = at === undefined ? null : chart.bars[at];
      for (const spot of bar ? chart.groupSpots.get(time) || [] : []) {
        const y = chart.series.priceToCoordinate(spot.side === 'BUY' ? bar.low : bar.high);
        const reach = 44 * (chart.fontScale || 1); // the arrow and one line of words
        if (isNum(y) && (spot.side === 'BUY' ? param.point.y >= y && param.point.y <= y + reach : param.point.y <= y && param.point.y >= y - reach)) {
          key = spot.key;
          break;
        }
      }
    }
    if (key === null) {
      return;
    }
    if (chart.openGroups.has(key)) {
      chart.openGroups.delete(key);
    } else {
      chart.openGroups.add(key);
    }
    safe(updateMarkers);
  }

  // The entry band starts at dispatch. Once filled, it follows the position to its last known time.
  let positionUpdate = null;

  function requestPositionRedraw() {
    if (positionUpdate) {
      positionUpdate();
    }
  }

  function initPositionOverlay() {
    const labels = [];
    const boxes = { draw: function (target) { drawPositionOverlay(target, labels); } };
    const words = { draw: function (target) {
      target.useMediaCoordinateSpace(function (scope) {
        const ctx = scope.context;
        ctx.save();
        for (const label of labels) {
          const colors = label.kind === 'sl' ? ['#461f2a', '#ff9dae'] :
            label.kind === 'tp' ? ['#123d35', '#82e1c6'] : ['#392b15', '#ffe2a1'];
          ctx.fillStyle = colors[0];
          ctx.fillRect(label.x, label.y - label.size / 2 - 2, label.width + 6, label.size + 4);
          ctx.fillStyle = colors[1];
          ctx.font = label.font;
          ctx.textBaseline = 'middle';
          ctx.textAlign = 'left';
          ctx.fillText(label.text, label.x + 3, label.y);
        }
        ctx.restore();
      });
    } };
    const views = [
      { zOrder: function () { return 'bottom'; }, renderer: function () { return boxes; } },
      { zOrder: function () { return 'top'; }, renderer: function () { return words; } },
    ];
    chart.series.attachPrimitive({
      attached: function (params) { positionUpdate = params.requestUpdate; },
      autoscaleInfo: function (from, to) {
        if (chart.cleanView || !chart.bars.length) return null;
        const row = drawnPositionRows().find(item => item.detail);
        if (!row || row.end < chart.bars[0].time) return null;
        const scale = chart.api.timeScale();
        const left = positionEdge(row.zoneStart, scale);
        const right = positionEdge(row.end, scale);
        if (!isNum(left) || !isNum(right) || right < from - 0.5 || left > to + 0.5) return null;
        return { priceRange: {
          minValue: Math.min(row.zoneLow, row.sl, row.tp),
          maxValue: Math.max(row.zoneHigh, row.sl, row.tp),
        } };
      },
      detached: function () { positionUpdate = null; },
      updateAllViews: function () {},
      paneViews: function () { return views; },
    });
  }

  // A UTC instant as a chart slot edge. A missing historical candle takes no space, nor do closed market hours.
  // Only an end beyond the newest candle (e.g. a live entry's expiry) needs projection (slotsTo).
  function positionEdge(time, scale) {
    const bars = chart.bars;
    const tf = chart.loadedTf;
    const indexOf = function (t) { return scale.timeToIndex(toChartTime(t), false); };
    const last = bars[bars.length - 1].time;
    if (time >= last) {
      const at = indexOf(last);
      return isNum(at) ? at - 0.5 + slotsTo(time, tf) : null;
    }
    const open = candleOpen(time, tf);
    if (chart.index.has(open)) {
      const at = indexOf(open);
      return isNum(at) ? at - 0.5 + (time - open) / (nextOpen(open, tf) - open) : null;
    }
    let lo = 0;
    let hi = bars.length - 1;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (bars[mid].time < open) { lo = mid + 1; } else { hi = mid; }
    }
    const at = indexOf(bars[lo].time);
    return isNum(at) ? at - 0.5 : null;
  }

  function positionSpan(start, end, scale, width) {
    const bars = chart.bars;
    if (!isNum(start) || !isNum(end) || end < start || !bars.length || end < bars[0].time ||
        (start > bars[bars.length - 1].time && slotsTo(start, chart.loadedTf) > 1)) {
      return null;
    }
    const left = logicalX(scale, positionEdge(Math.max(start, bars[0].time), scale));
    const right = logicalX(scale, positionEdge(end, scale));
    if (!isNum(left) || !isNum(right) || right < 0 || left >= width ||
        (right <= left && (end !== start || !chart.index.has(candleOpen(start, chart.loadedTf))))) {
      return null;
    }
    // At wide zoom a complete trade can be narrower than one pixel. Keep its actual
    // right edge so adjacent intervals do not paint over one another.
    return { left: Math.max(0, left), right: Math.min(width, end === start ? left + 1 : right) };
  }

  /* The box's own words: an admitted plan in selective mode was announced (plain BUY / SELL); any other is a simulation. */
  function positionSideWords(row, short) {
    if (row.qualified && selectiveMode()) return row.side === 'BUY' ? 'BUY' : 'SELL';
    return (short ? 'Сим. ' : 'Симуляц ') + (row.side === 'BUY' ? 'BUY' : 'SELL');
  }

  function positionZoneLabel(row) {
    const side = positionSideWords(row, false);
    const name = row.filled ? 'Орсон бүс' : 'Орох бүс';
    return side + ' · ' + name + ' ' +
      fmtPrice(row.zoneLow) + '–' + fmtPrice(row.zoneHigh);
  }

  function paintPosition(ctx, row, scale, width, height) {
    if (!row || !isNum(row.start) || (row.side !== 'BUY' && row.side !== 'SELL')) return [];
    const long = row.side === 'BUY';
    const y = function (price) { return isNum(price) ? chart.series.priceToCoordinate(price) : null; };
    const fill = function (span, a, b, color) {
      ctx.fillStyle = color;
      ctx.fillRect(span.left, Math.min(a, b), span.right - span.left, Math.max(1, Math.abs(b - a)));
    };
    const span = positionSpan(row.start, row.end, scale, width);
    const entry = y(row.entry);
    const tp = y(row.tp);
    const sl = y(row.sl);
    const ordered = long ? row.sl < row.entry && row.entry < row.tp : row.tp < row.entry && row.entry < row.sl;
    const hasPosition = span && ordered && [entry, tp, sl].every(isNum);
    if (hasPosition) {
      const alpha = row.filled ? (row.focused ? 0.33 : 0.25) : (row.focused ? 0.18 : 0.12);
      fill(span, entry, tp, 'rgba(38,188,155,' + alpha + ')');
      fill(span, entry, sl, 'rgba(238,93,116,' + alpha + ')');
    }
    const zone = positionSpan(row.zoneStart, row.zoneEnd, scale, width);
    const high = y(row.zoneHigh);
    const low = y(row.zoneLow);
    const hasZone = zone && row.zoneLow <= row.zoneHigh && isNum(high) && isNum(low);
    if (hasZone) {
      fill(zone, high, low, row.active || row.focused ? 'rgba(255,194,60,0.42)' : 'rgba(255,194,60,0.30)');
      ctx.fillStyle = '#ffd16a';
      const rail = row.active || row.focused ? 2 : 1;
      ctx.fillRect(zone.left, high - rail / 2, zone.right - zone.left, rail);
      ctx.fillRect(zone.left, low - rail / 2, zone.right - zone.left, rail);
    }
    if (hasPosition) {
      ctx.strokeStyle = 'rgba(230,242,239,0.78)';
      ctx.lineWidth = 1;
      ctx.setLineDash(row.filled ? [] : [4, 3]);
      ctx.beginPath();
      ctx.moveTo(span.left, entry);
      ctx.lineTo(span.right, entry);
      ctx.stroke();
    }
    // Price tags belong to one position at a time. Historical boxes keep their actual time spans.
    const labels = [];
    if (!(row.detail ?? (row.active || row.focused))) return labels;
    const size = Math.round(11 * (chart.fontScale || 1));
    const chipHeight = size + 4;
    ctx.font = '600 ' + size + 'px ' + MONO;
    function addTag(kind, text, edge, timeSpan) {
      if (!isNum(edge) || edge < 0 || edge > height || height < chipHeight) return false;
      const textWidth = ctx.measureText(text).width;
      const chipWidth = textWidth + 6;
      if (chipWidth > width) return false;
      const center = Math.max(chipHeight / 2, Math.min(height - chipHeight / 2, edge));
      // Keep the price ordinate when levels are close. Try either side of the box before
      // dropping a lower-priority tag, without stretching the box or shifting the stop.
      const anchors = [Math.max(timeSpan.left, timeSpan.right - chipWidth), timeSpan.right + 3, timeSpan.left - chipWidth - 3];
      for (const tag of labels) anchors.push(tag.x + tag.width + 9, tag.x - chipWidth - 3);
      for (const anchor of anchors) {
        const left = Math.max(0, Math.min(width - chipWidth, anchor));
        if (labels.some(tag => Math.abs(tag.y - center) < chipHeight + 2 &&
            left < tag.x + tag.width + 8 && left + chipWidth + 2 > tag.x)) continue;
        labels.push({ kind, text, x: left, y: center, width: textWidth, size, font: ctx.font });
        return true;
      }
      return false;
    }
    if (hasPosition) {
      ctx.fillStyle = '#f48b9b';
      ctx.fillRect(span.left, sl - 0.75, span.right - span.left, 1.5);
      addTag('sl', 'SL ' + fmtPrice(row.sl), sl, span);
    }
    if (hasZone && Math.max(high, low) >= 0 && Math.min(high, low) <= height) {
      const bandY = Math.max(0, Math.min(height, (high + low) / 2));
      if (!addTag('entry', positionZoneLabel(row), bandY, zone)) {
        addTag('entry', positionSideWords(row, true), bandY, zone);
      }
    }
    if (hasPosition) addTag('tp', 'TP ' + fmtPrice(row.tp), tp, span);
    return labels;
  }

  function drawPositionOverlay(target, labels) {
    labels.length = 0;
    if (chart.cleanView) return;
    if (!ENTRY_INTERVALS.includes(chart.tf) || !chart.series || !chart.api || !chart.bars.length || chart.loadedTf !== chart.tf) {
      return;
    }
    const rows = drawnPositionRows();
    if (!rows.length) {
      return;
    }
    const scale = chart.api.timeScale();
    target.useMediaCoordinateSpace(function (scope) {
      const ctx = scope.context;
      ctx.save();
      try {
        // Rows arrive newest first. Draw later trades above older ones at a shared pixel.
        for (let i = rows.length - 1; i >= 0; i--) {
          labels.push(...paintPosition(ctx, rows[i], scale, scope.mediaSize.width, scope.mediaSize.height));
        }
      } finally {
        ctx.restore();
      }
    });
  }

  /*
   * TP and SL (dashed) and the entry zone (dotted) while the card is a signal; nothing otherwise. Drawn whatever the
   * layers say (2026-12-16): with «5/5 ба симуляц» on, the axis labels say «Дохио TP» / «Дохио SL», apart from the
   * simulation's own TP / SL tags.
   */
  function syncPriceLines() {
    if (!chart.series) {
      return;
    }
    const card = state.tick && state.tick.card;
    // On every interval (the owner's request, 2026-12-16: the levels are prices, the same on M1 as on M15), as long as
    // the chart shows the feed's own instrument.
    const ownFeed = !chart.info || (chart.info.source === state.source.name && chart.info.symbol === state.source.symbol);
    const on =
      !chart.cleanView && ownFeed && card && card.kind === 'signal' && isNum(card.tp) && isNum(card.sl) && isNum(card.zone_low) && isNum(card.zone_high);
    // Beside boxes with their own TP / SL tags (the study layer, or selective mode's admitted plans) the card's say so.
    const named = positionsOn || selectiveMode() ? 'Дохио ' : '';
    // A card this run did not announce (email null: the newest signal decided again from history at start-up) is
    // grey and says «(дахин)», like its arrow.
    const live = Boolean(card && card.email) && typeof card.email === 'object';
    const again = live ? '' : ' (дахин)';
    const key = on ? [card.time, card.side, card.tp, card.sl, card.zone_low, card.zone_high, named, live].join('|') : '';
    chart.againLines = Boolean(on) && !live; // the legend's «(дахин)» line explains grey lines too
    show($('journal-again-legend'), chart.againLines || chart.againMarkers === true);
    if (key === chart.linesKey) {
      return;
    }
    for (const line of chart.lines) {
      try {
        chart.series.removePriceLine(line);
      } catch (error) {
        /* already gone */
      }
    }
    chart.lines = [];
    chart.linesKey = key;
    chart.levels = null;
    if (!on) {
      return;
    }
    const style = window.LightweightCharts.LineStyle;
    const add = function (price, color, lineStyle, lineWidth, labelled, title) {
      chart.lines.push(
        chart.series.createPriceLine({
          price: price,
          color: color,
          lineStyle: lineStyle,
          lineWidth: lineWidth,
          axisLabelVisible: labelled,
          title: title,
        })
      );
    };
    add(card.tp, live ? COLOR.up : COLOR.muted, style.Dashed, 2, true, named + 'TP' + again);
    add(card.sl, live ? COLOR.down : COLOR.muted, style.Dashed, 2, true, named + 'SL' + again);
    add(card.zone_high, live ? COLOR.zone : COLOR.muted, style.Dotted, 2, false, '');
    add(card.zone_low, live ? COLOR.zone : COLOR.muted, style.Dotted, 2, false, '');
    chart.levels = { min: Math.min(card.tp, card.sl), max: Math.max(card.tp, card.sl) };
  }

  function onCrosshair(param) {
    let bar = null;
    if (param && param.time !== undefined && param.point && param.seriesData && chart.series) {
      const data = param.seriesData.get(chart.series);
      if (data && isNum(data.time) && isNum(data.open) && isNum(data.close)) {
        const time = data.time - chart.shift;
        const kept = chart.bars[chart.index.get(time)];
        bar = {
          time: time,
          open: data.open,
          high: data.high,
          low: data.low,
          close: data.close,
          volume: kept ? kept.volume : null,
          closed: !kept || kept.closed !== false,
        };
      }
    }
    chart.hover = bar;
    renderTurnDetail();
    renderLegend();
  }

  /* O H L C V and the change from the previous close: the bar under the crosshair, otherwise the last bar. */
  function renderLegend() {
    const bars = chart.bars;
    let bar = chart.hover;
    let previous = null;
    if (bar) {
      const at = chart.index.get(bar.time);
      if (at !== undefined && at > 0) {
        previous = bars[at - 1];
      }
    } else if (bars.length) {
      bar = bars[bars.length - 1];
      previous = bars.length > 1 ? bars[bars.length - 2] : null;
    }
    const change = $('ohlc-chg');
    show($('ohlc-forming'), Boolean(bar) && bar.closed === false);
    if (!bar) {
      setText($('ohlc-o'), 'O ' + DASH);
      setText($('ohlc-h'), 'H ' + DASH);
      setText($('ohlc-l'), 'L ' + DASH);
      setText($('ohlc-c'), 'C ' + DASH);
      setText($('ohlc-v'), 'V ' + DASH);
      setText(change, '');
      return;
    }
    setText($('ohlc-o'), 'O ' + fmtPrice(bar.open));
    setText($('ohlc-h'), 'H ' + fmtPrice(bar.high));
    setText($('ohlc-l'), 'L ' + fmtPrice(bar.low));
    setText($('ohlc-c'), 'C ' + fmtPrice(bar.close));
    setText($('ohlc-v'), 'V ' + fmtVolume(bar.volume));
    const delta = bar.close - (previous ? previous.close : bar.open);
    setText(change, fmtSigned(delta));
    const className = 'ohlc-change ' + (delta < 0 ? 'tone-down' : 'tone-up');
    if (change.className !== className) {
      change.className = className;
    }
  }

  function tfSupported(tf) {
    return knownTf(tf) && (chart.supported === null || chart.supported.indexOf(tf) !== -1);
  }

  /* The chart's title names what is drawn: source, its symbol, timeframe. */
  function updateTitle() {
    const subject = state.source.name ? sourceFull() : state.symbol;
    setText($('chart-title'), subject + ' · ' + chart.tf);
    const host = $('chart-el');
    if (host) {
      host.setAttribute('aria-label', subject + ' ' + chart.tf + ' лааны график');
    }
    safe(renderTfNote);
    safe(renderLiveState); // the chip names the source too
  }

  function renderTfNote() {
    const note = $('tf-note');
    if (!note) {
      return;
    }
    // The announced signals are drawn on their own intervals only (updateMarkers): M15, or in selective mode the
    // entry intervals of the admitted plans. Every other interval says so.
    const signalTf = state.timeframe;
    const home = selectiveMode() ? ENTRY_INTERVALS : signalTf ? [signalTf] : [];
    const other = home.length > 0 && !home.includes(chart.tf);
    setText(note, other ? 'Дохионы интервал ' + home.join(', ') : '');
    show(note, Boolean(other));
  }

  /* Day, week and month candles carry a date on the time axis, shorter ones a time of day. */
  function applyTimeScale() {
    if (chart.api) {
      const long = chart.tf === 'D1' || chart.tf === 'W1' || pick(MONTHS, chart.tf) !== undefined;
      chart.api.applyOptions({ timeScale: { timeVisible: !long } });
    }
  }

  function buildTfMenu() {
    const menu = $('tf-menu');
    const parts = [];
    for (const group of TF_GROUPS) {
      const section = el('div', 'tf-group');
      section.setAttribute('role', 'group');
      section.setAttribute('aria-label', group.title);
      section.appendChild(el('div', 'tf-group-title', group.title));
      for (const item of group.items) {
        const row = el('div', 'tf-row');
        row.setAttribute('data-row', item[0]);
        const choose = el('button', 'tf-choose');
        choose.type = 'button';
        choose.setAttribute('data-pick', item[0]);
        const main = el('span', 'tf-main');
        const why = el('span', 'tf-why'); // why this source cannot show it, in words (renderTimeframes)
        why.hidden = true;
        main.append(el('span', 'tf-words', item[1]), why);
        choose.append(main, el('span', 'tf-code', item[0]));
        const star = el('button', 'tf-star');
        star.type = 'button';
        star.setAttribute('data-star', item[0]);
        star.appendChild(icon('star', 17, 1.8));
        row.append(choose, star);
        section.appendChild(row);
      }
      parts.push(section);
    }
    parts.push(
      el(
        'p',
        'tf-foot',
        '1м, 5м, 15м, 30м дээр симуляцын оролт нээнэ. 30м-ийн оролтыг 1ц, 4ц-ийн чиглэлээр шалгана.'
      )
    );
    menu.replaceChildren.apply(menu, parts);
  }

  /* The quick buttons (starred timeframes), the menu button and the menu rows, from chart.tf and chart.favorites. */
  function renderTimeframes() {
    setText($('tf-current'), chart.tf);
    $('tf-button').title = 'Интервал (лааны хэмжээ): ' + (pick(TF_NAMES, chart.tf) || chart.tf);
    const quick = $('tf-quick');
    const wanted = chart.favorites.filter(tfSupported);
    const key = wanted.join(',');
    if (quick.getAttribute('data-key') !== key) {
      quick.setAttribute('data-key', key);
      quick.replaceChildren.apply(
        quick,
        wanted.map(function (tf) {
          const button = el('button', null, tf);
          button.type = 'button';
          button.setAttribute('data-tf', tf);
          button.title = pick(TF_NAMES, tf) || tf;
          return button;
        })
      );
      quick.hidden = wanted.length === 0;
    }
    for (const button of quick.querySelectorAll('[data-tf]')) {
      button.setAttribute('aria-pressed', button.getAttribute('data-tf') === chart.tf ? 'true' : 'false');
    }
    for (const row of $('tf-menu').querySelectorAll('[data-row]')) {
      const tf = row.getAttribute('data-row');
      const choose = row.querySelector('[data-pick]');
      const star = row.querySelector('[data-star]');
      const starred = chart.favorites.indexOf(tf) !== -1;
      const able = tfSupported(tf);
      const name = pick(TF_NAMES, tf) || tf;
      row.classList.toggle('is-current', tf === chart.tf);
      if (tf === chart.tf) {
        choose.setAttribute('aria-current', 'true');
      } else {
        choose.removeAttribute('aria-current');
      }
      choose.disabled = !able;
      const reason = able ? '' : missingWords(tf);
      choose.title = reason;
      const why = row.querySelector('.tf-why');
      if (why) {
        setText(why, reason);
        why.hidden = able;
      }
      star.setAttribute('aria-pressed', starred ? 'true' : 'false');
      star.setAttribute('aria-label', name + (starred ? ': дуртайгаас хасах' : ': дуртайд нэмэх'));
      star.title = starred ? 'Дуртайгаас хасах' : 'Дуртайд нэмэх';
    }
  }

  /* Why this source cannot show ``tf``: the server's reason code (snapshot.chart.missing) in words. */
  function missingWords(tf) {
    const words = pick(MISSING_WORDS, pick(chart.missing, tf));
    if (words) {
      return words(chart.shortest || state.timeframe);
    }
    return 'Энэ эх үүсвэр уг хугацааг өгдөггүй';
  }

  /* A star only changes the list of quick buttons. The chart and the picked timeframe stay as they are. */
  function toggleFavorite(tf) {
    if (!knownTf(tf)) {
      return;
    }
    const at = chart.favorites.indexOf(tf);
    if (at === -1) {
      chart.favorites.push(tf);
    } else {
      chart.favorites.splice(at, 1);
    }
    const kept = chart.favorites;
    chart.favorites = TF_ORDER.filter(function (id) {
      return kept.indexOf(id) !== -1;
    });
    writeStore(STORE.favorites, JSON.stringify(chart.favorites));
    renderTimeframes();
  }

  function setTfMenu(open) {
    const menu = $('tf-menu');
    chart.menuOpen = open;
    menu.hidden = !open;
    $('tf-button').setAttribute('aria-expanded', open ? 'true' : 'false');
    if (!open) {
      return;
    }
    // Keep the menu inside the window: open it towards the side with more room, then move
    // it sideways and limit its height where it would still stick out.
    menu.style.transform = '';
    menu.style.maxHeight = '';
    const anchor = $('tf-button').getBoundingClientRect();
    menu.classList.toggle('opens-right', anchor.left + anchor.width / 2 < document.documentElement.clientWidth / 2);
    const box = menu.getBoundingClientRect();
    const width = document.documentElement.clientWidth;
    let shift = 0;
    if (box.right > width - 8) {
      shift = width - 8 - box.right;
    }
    if (box.left + shift < 8) {
      shift = 8 - box.left;
    }
    if (shift) {
      menu.style.transform = 'translateX(' + Math.round(shift) + 'px)';
    }
    const room = window.innerHeight - box.top - 8;
    if (box.height > room) {
      menu.style.maxHeight = Math.max(180, Math.floor(room)) + 'px';
    }
    const current = menu.querySelector('.is-current [data-pick]');
    if (current) {
      current.focus();
    }
  }

  function wireTimeframes() {
    on('tf-quick', 'click', function (event) {
      const button = event.target.closest('[data-tf]');
      if (button) {
        pickTimeframe(button.getAttribute('data-tf'));
      }
    });
    on('tf-button', 'click', function () {
      setTfMenu(!chart.menuOpen);
    });
    on('tf-menu', 'click', function (event) {
      const star = event.target.closest('[data-star]');
      if (star) {
        toggleFavorite(star.getAttribute('data-star'));
        return;
      }
      const choose = event.target.closest('[data-pick]');
      if (choose && !choose.disabled) {
        pickTimeframe(choose.getAttribute('data-pick'));
        setTfMenu(false);
        $('tf-button').focus();
      }
    });
    document.addEventListener('click', function (event) {
      if (chart.menuOpen && !event.target.closest('.tf-pick')) {
        setTfMenu(false);
      }
    });
    document.addEventListener('keydown', function (event) {
      if (event.key === 'Escape' && chart.menuOpen) {
        setTfMenu(false);
        $('tf-button').focus();
      }
    });
  }

  function initTimeframes() {
    buildTfMenu();
    renderTimeframes();
    updateTitle();
    applyTimeScale();
    safe(renderViewRange);
  }

  /* What the server says it can show. A timeframe picked earlier that this source lacks falls back. */
  function syncSupported() {
    const info = state.snap && state.snap.chart;
    const list = info && info.timeframes;
    if (!Array.isArray(list)) {
      return;
    }
    const next = list.filter(knownTf);
    const missing = {};
    if (info.missing && typeof info.missing === 'object') {
      for (const tf of TF_ORDER) {
        if (typeof pick(info.missing, tf) === 'string') {
          missing[tf] = info.missing[tf];
        }
      }
    }
    const shortest = knownTf(info.shortest) ? info.shortest : '';
    const key = JSON.stringify([next, missing, shortest]);
    if (chart.supported !== null && key === chart.supportKey && chart.supported.join(',') === next.join(',')) {
      return;
    }
    chart.supportKey = key;
    chart.supported = next;
    chart.missing = missing;
    chart.shortest = shortest;
    renderTimeframes();
    if (!tfSupported(chart.tf) && next.length) {
      pickTimeframe(tfSupported(state.timeframe) ? state.timeframe : next[0]);
    }
  }

  // ----------------------------------------------------------------- forecast

  // The range cone uses the selected chart's candles. Its projected time slots
  // belong to a hidden line series, so they cannot enter OHLC, volume or signal data.
  const rangeCone = {
    on: false, slots: null, drawn: null, slotKey: '', update: null, focusNext: false,
    forecastOn: false, guideKey: '', adjusting: false,
    priorRange: null, coneRange: null,
    job: { data: null, seq: 0, busy: false, at: 0, error: null, retryAt: 0 },
  };
  const CONE_BANDS = [
    ['p025', 'p975', 'rgba(87,143,193,0.18)', '#739dbe'],
    ['p10', 'p90', 'rgba(55,161,201,0.23)', '#6ab5d3'],
    ['p25', 'p75', 'rgba(43,185,153,0.35)', '#79d9c1'],
  ];
  const CONE_STEPS = {
    M1: 240, M2: 120, M3: 80, M5: 48, M10: 24, M15: 16, M30: 8, M45: 6,
    H1: 24, H2: 12, H3: 8, H4: 6, D1: 7, W1: 4, MN1: 3, MN3: 2, MN6: 2, MN12: 1,
  };

  function coneDuration(tf) {
    const steps = CONE_STEPS[tf];
    if (MONTHS[tf]) return (MONTHS[tf] * steps) + ' сарын';
    if (tf === 'W1') return steps + ' долоо хоногийн';
    if (tf === 'D1') return steps + ' өдрийн';
    const minutes = STEP[tf] * steps / 60;
    if (minutes % 60 === 0) return (minutes / 60) + ' цагийн';
    return Math.floor(minutes / 60) + ' цаг ' + (minutes % 60) + ' минутын';
  }

  function readRangeCone(body, tf) {
    if (!body || !body.feed || body.feed.source !== state.source.name || body.feed.symbol !== state.source.symbol ||
        body.feed.timeframe !== tf || body.timeframe !== tf || typeof body.available !== 'boolean' ||
        body.horizon_steps !== CONE_STEPS[tf] || !Number.isInteger(body.samples) || body.samples < 0) {
      throw new Error('range cone: incompatible response');
    }
    if (!body.available) return body;
    if (!Number.isSafeInteger(body.as_of) || body.as_of !== candleOpen(body.as_of, tf) ||
        !isNum(body.anchor) || body.anchor <= 0 || body.samples < 30 || !Array.isArray(body.points) ||
        body.points.length !== body.horizon_steps + 1 || !Array.isArray(body.targets)) {
      throw new Error('range cone: incomplete forecast');
    }
    let time = body.as_of;
    for (const [step, p] of body.points.entries()) {
      if (!p || p.step !== step || p.time !== time) throw new Error('range cone: invalid time');
      const q = [p.p025, p.p10, p.p25, p.p50, p.p75, p.p90, p.p975];
      if (q.some((v, i) => !isNum(v) || v <= 0 || (i && v < q[i - 1]) || (!step && v !== body.anchor))) {
        throw new Error('range cone: invalid quantiles');
      }
      if ((p.estimate !== undefined) !== (body.points[0].estimate !== undefined) ||
          (p.estimate !== undefined && (!isNum(p.estimate) ||
            !Number.isInteger(p.up) || !Number.isInteger(p.down) || p.up < 0 || p.down < 0 ||
            p.up + p.down > (step ? body.samples : 0) ||
            p.estimate < Math.min(body.anchor, p.p50) || p.estimate > Math.max(body.anchor, p.p50)))) {
        throw new Error('range cone: invalid estimate');
      }
      time = nextOpen(time, tf);
    }
    const end = body.points[body.horizon_steps], sides = new Set();
    if (body.horizon_seconds !== end.time - body.as_of) {
      throw new Error('range cone: invalid horizon');
    }
    if (body.projection != null) {
      const {points, samples, fast_steps, fast_change, recent_range, recent_change} = body.projection;
      if (!Number.isInteger(samples) || samples < 20 || samples >= body.samples ||
          !Number.isInteger(fast_steps) || fast_steps < 1 || fast_steps > body.horizon_steps ||
          !isNum(recent_change) || !isNum(fast_change) || !isNum(recent_range) || recent_range < 0 ||
          !Array.isArray(points) || points.length < 2 || points.length > 7 ||
          points[0]?.step !== 0 || points[0].price !== body.anchor ||
          points[points.length - 1]?.step !== body.horizon_steps ||
          points.some((p, i) => !p || !Number.isInteger(p.step) || p.step < 0 || p.step > body.horizon_steps ||
            (i && points[i - 1].step >= p.step) || p.time !== body.points[p.step].time ||
            !isNum(p.price) || p.price <= 0)) {
        throw new Error('range cone: invalid projection');
      }
    }
    for (const t of body.targets) {
      if (!t || sides.has(t.side) || !['lower', 'upper'].includes(t.side) ||
          t.price !== (t.side === 'upper' ? end.p90 : end.p10) ||
          (t.side === 'upper' ? t.price <= body.anchor : t.price >= body.anchor) ||
          t.total !== body.samples || !Number.isInteger(t.hits) || t.hits < 0 || t.hits > t.total ||
          !isNum(t.probability) || Math.abs(t.probability - t.hits / t.total) > 0.000001) {
        throw new Error('range cone: invalid touch count');
      }
      sides.add(t.side);
    }
    return body;
  }

  // The weekly view follows the feed's D1 clock independently of the main chart.
  // Its seven daily points never become chart time slots or intraday candles.
  const week = {
    open: readStore(STORE.week) === '1', line: true, bands: true, key: '',
    job: { data: null, seq: 0, busy: false, at: 0, error: null, retryAt: 0 },
  };

  function weekOnly() {
    // On W1 and coarser charts the next full candle can already exceed seven days.
    return chart.tf === 'W1' || Boolean(MONTHS[chart.tf]);
  }

  function syncWeek() {
    $('week-toggle').setAttribute('aria-expanded', String(week.open));
    show($('week-panel'), week.open);
    if (weekOnly()) {
      $('forecast-toggle').setAttribute('aria-pressed', String(week.open && week.line));
      $('range-cone-toggle').setAttribute('aria-pressed', String(week.open && week.bands));
    }
    if (!week.open) return;
    const {data, error} = week.job;
    const source = state.source;
    let status = '', ready = false;
    if (!state.lost && !marketState().open) {
      status = CLOSED_FORECAST;
    } else if (state.lost || (state.tick && ['late', 'down'].includes(state.tick.feed))) {
      status = 'Ханшийн мэдээлэл хоцорсон.';
    } else if (!tfSupported('D1')) {
      status = 'Энэ эх үүсвэрт өдрийн лаа алга.';
    } else if (error) {
      status = panelErrorText(error);
    } else if (!data || data.feed.source !== source.name || data.feed.symbol !== source.symbol) {
      status = 'Өдрийн хаалтаар тооцоолж байна…';
    } else if (!data.available) {
      status = CONE_REASONS[data.reason] || '7 өдрийн хүрээ бэлэн болоогүй байна.';
      if (data.reason === 'insufficient_history') status += ' (' + data.samples + '/30).';
    } else if (data.as_of !== candleOpen(nowSeconds(), 'D1') || chart.stale ||
        closedAt(data.as_of) || // just reopened: that day's close is a price of closed hours
        !chart.info || chart.info.source !== source.name || chart.info.symbol !== source.symbol) {
      status = 'Хамгийн сүүлийн өдрийн хаалтыг хүлээж байна.';
    } else {
      ready = true;
      status = fmtDay(data.as_of) + ' → ' + fmtDateTime(data.points[7].time).slice(5) + ' ' +
        tzText();
      if (week.line && !data.projection) status += ' · Таамаг гаргахад өгөгдөл дутуу байна.';
    }
    const key = JSON.stringify([status, week.line, week.bands, state.offset,
      ready && data.points, ready && data.projection]);
    if (key === week.key) return;
    week.key = key;
    setText($('week-status'), status);
    show($('week-keys'), ready);
    const plot = $('week-plot');
    const line = ready && week.line && Boolean(data.projection);
    show(plot, ready && (line || week.bands));
    if (!ready) {
      plot.replaceChildren();
      return;
    }
    const end = data.points[7];
    const pivots = data.projection?.points;
    setText($('week-target'), pivots ? fmtPrice(pivots[pivots.length - 1].price) : '—');
    setText($('week-range'), fmtPrice(end.p10) + '–' + fmtPrice(end.p90));
    $('week-line').setAttribute('aria-pressed', String(week.line));
    $('week-bands').setAttribute('aria-pressed', String(week.bands));
    renderWeekPlot(plot, data, line, week.bands);
  }

  function pollWeek() {
    if (!week.open) return;
    syncWeek();
    const job = week.job;
    if (!state.source.name || !tfSupported('D1') || state.lost || !marketState().open) return;
    const current = job.data && job.data.available && job.data.as_of === candleOpen(nowSeconds(), 'D1') &&
      job.data.feed.source === state.source.name && job.data.feed.symbol === state.source.symbol;
    if (!panelDue(job, current ? 300000 : 15000)) return;
    return runPanelJob(job, '/api/range-cone?tf=D1', body => {
      job.data = readRangeCone(body, 'D1');
    }).then(syncWeek);
  }

  function toggleWeekLayer(key) {
    if (!week.open) {
      week.line = key === 'line';
      week.bands = key === 'bands';
      toggleWeek();
      if (weekOnly()) syncForecast();
      return;
    }
    week[key] = !week[key];
    syncWeek();
    if (weekOnly()) syncForecast();
  }

  function toggleWeek() {
    week.open = !week.open;
    writeStore(STORE.week, week.open ? '1' : '0');
    if (week.open) {
      if (!week.line && !week.bands) week.line = week.bands = true;
      pollWeek();
    } else {
      week.job.seq++;
      week.job.busy = false;
      week.job.at = 0;
      syncWeek();
    }
  }

  // Seven daily closes have their own axis even on a minute or monthly chart.
  function renderWeekPlot(host, data, showLine, showBands) {
    const pivots = data.projection?.points || [];
    const line = showLine && pivots.length > 1;
    if (!line && !showBands) {
      host.replaceChildren();
      return;
    }
    const rows = data.points, end = rows[7];
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 540 132');
    svg.setAttribute('width', '100%');
    svg.setAttribute('role', 'img');
    svg.setAttribute('font-size', '16');
    svg.setAttribute('fill', COLOR.muted);
    const description = ['Өдрийн хаалт ' + fmtDateTime(rows[0].time) + ' → ' + fmtDateTime(end.time) + ' ' + tzText()];
    if (line) description.push('7 дахь өдрийн таамаг ' + fmtPrice(pivots[pivots.length - 1].price));
    if (showBands) description.push('80%-ийн хүрээ ' + fmtPrice(end.p10) + '–' + fmtPrice(end.p90));
    svg.setAttribute('aria-label', description.join(' · '));
    function add(tag, attrs, text) {
      const node = document.createElementNS(SVG_NS, tag);
      for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
      if (text !== undefined) node.textContent = text;
      svg.appendChild(node);
    }

    // Fit only the selected layers, so a narrow path is legible with the bands off.
    const prices = line ? pivots.map(p => p.price) : [];
    if (showBands) for (const row of rows) prices.push(row.p025, row.p975);
    const low = Math.min(...prices), high = Math.max(...prices);
    const span = Math.max(0.02, high - low);
    const base = Math.max(0, low - (span - (high - low)) / 2);
    const x = i => 80 + i * 54;
    const y = price => 98 - (price - base) / span * 86;
    const path = key => rows.map((p, i) => x(i) + ',' + y(p[key]));
    for (const fraction of [0, 0.5, 1]) {
      const price = base + fraction * span, at = y(price);
      add('line', {x1: x(0), x2: x(7), y1: at, y2: at, stroke: COLOR.border});
      add('text', {x: 72, y: at + 5, 'text-anchor': 'end'}, fmtPrice(price));
    }
    rows.forEach((p, i) => {
      add('line', {x1: x(i), x2: x(i), y1: 12, y2: 98, stroke: COLOR.border, opacity: 0.55});
      add('text', {x: x(i), y: 124, 'text-anchor': 'middle'}, fmtDay(p.time));
    });
    if (showBands) {
      for (const [lower, upper, fill, stroke] of CONE_BANDS) {
        add('polygon', {points: path(upper).concat(path(lower).reverse()).join(' '), fill, stroke});
      }
      if (!line && y(end.p10) - y(end.p90) > 18) {
        for (const price of [end.p90, end.p10]) {
          add('text', {x: x(7) + 9, y: y(price) + 5, fill: CONE_BANDS[1][3]}, fmtPrice(price));
        }
      }
    }
    if (line) {
      const coords = pivots.map(p => [x(p.step), y(p.price)]);
      const [ex, ey] = coords[coords.length - 1], [px, py] = coords[coords.length - 2];
      const heading = Math.atan2(ey - py, ex - px) * 180 / Math.PI;
      const style = {stroke: '#ffa0dd', 'stroke-width': 2.5, fill: 'none', 'stroke-linejoin': 'round'};
      add('polyline', {...style, points: coords.join(' ')});
      for (const [cx, cy] of coords.slice(1, -1)) add('circle', {...style, cx, cy, r: 3, fill: '#291429'});
      add('path', {...style, d:'M-9 -5 0 0 -9 5', transform:'translate(' + ex + ' ' + ey + ') rotate(' + heading + ')'});
      add('text', {x: ex + 9, y: ey + 5, fill: '#ffbbe8', 'font-weight': 700}, fmtPrice(pivots[pivots.length - 1].price));
    }
    add('circle', {cx: x(0), cy: y(rows[0].p50), r: 4, fill: COLOR.zone});
    host.replaceChildren(svg);
  }

  // Read the same polyline at each requested time. The empirical bands are independent.
  function coneCheckpoints(data) {
    const path = data.projection?.points;
    if (!path) return [];
    const n = data.horizon_steps;
    const steps = [...new Set([0, Math.max(1, Math.round(n / 8)), Math.round(n / 4), Math.round(n / 2), n])];
    return steps.map(step => {
      const point = data.points[step];
      const i = path.findIndex(p => p.step >= step);
      const b = path[i], a = path[i - 1];
      const price = b.step === step ? b.price : a.price + (b.price - a.price) * (step - a.step) / (b.step - a.step);
      return {step, time: point.time, price, low: point.p10, high: point.p90, up: point.up, down: point.down};
    });
  }

  function outlookDuration(seconds) {
    if (seconds % 86400 === 0) return '+' + seconds / 86400 + ' өдөр';
    const hours = Math.floor(seconds / 3600), minutes = seconds % 3600 / 60;
    if (!hours) return '+' + minutes + ' мин';
    return '+' + hours + (minutes ? 'ц ' + minutes + 'м' : ' цаг');
  }

  const outlook = {key: '', data: null, tf: '', selected: 4};

  function selectOutlook(index) {
    const data = outlook.data;
    if (!data || !data.rows[index] || index < 1) return;
    outlook.selected = index;
    const p = data.rows[index], base = data.rows[0], delta = p.price - base.price;
    for (const [i, button] of Array.from($('outlook-steps').children).entries()) {
      button.setAttribute('aria-pressed', String(i + 1 === index));
    }
    setText($('outlook-at'), fmtStamp(p.time, base.time) + ' · Сууриас');
    const pct = 100 * delta / base.price;
    const change = Math.abs(delta) < 0.005 ? '0.00' : fmtSigned(delta);
    const relative = Math.abs(pct) < 0.00005 ? '' : ' (' + fmtSigned(pct, Math.abs(pct) < 0.005 ? 4 : 2) + '%)';
    setText($('outlook-change'), change + relative);
    setText($('outlook-range'), fmtPrice(p.low) + '–' + fmtPrice(p.high));
    show($('outlook-counts'), data.adjusted === true);
    let evidence = '';
    if (data.adjusted) {
      setText($('outlook-sample'), 'Өмнөх ' + data.samples + ' үе');
      setText($('outlook-up'), '↑ ' + p.up);
      setText($('outlook-down'), '↓ ' + p.down);
      const flat = data.samples - p.up - p.down;
      evidence = outlookDuration(p.time - base.time) + ' хугацаанд өмнөх ' + data.samples + ' үеэс ' +
        p.up + ' удаа өсөж, ' + p.down + ' удаа буурсан.' + (flat ? ' ' + flat + ' удаа үнэ хэвээр байв.' : '');
      $('outlook-counts').title = evidence;
    }
    setText($('outlook-evidence'), evidence);
    if (rangeCone.update) rangeCone.update();
  }

  function renderOutlook(data) {
    const host = $('chart-outlook');
    if (!host) return;
    show(host, Boolean(data));
    if (!data) {
      outlook.key = '';
      outlook.data = null;
      return;
    }
    const key = JSON.stringify([data, state.offset]);
    if (outlook.key === key) return;
    const {rows, tf, pairs} = data;
    if (outlook.tf !== tf) outlook.selected = rows.length - 1;
    outlook.tf = tf;
    outlook.data = data;
    const base = rows[0], buttons = [];
    for (let i = 1; i < rows.length; i++) {
      const point = rows[i];
      const button = el('button', '');
      button.type = 'button';
      const duration = outlookDuration(point.time - base.time);
      button.append(el('span', '', duration), el('strong', '', fmtPrice(point.price)));
      button.title = fmtDateTime(point.time) + ' ' + tzText() + ' · Хаалтын таамаг ' + fmtPrice(point.price) +
        ' · Зөрүү ' + fmtSigned(point.price - base.price) + ' · 80% ' + fmtPrice(point.low) + '–' + fmtPrice(point.high);
      button.setAttribute('aria-label', duration + ' · ' + button.title);
      button.addEventListener('click', () => selectOutlook(i));
      buttons.push(button);
    }
    $('outlook-steps').replaceChildren(...buttons);
    setText($('outlook-base-time'), 'Суурь · ' + fmtClock(base.time));
    setText($('outlook-base-price'), fmtPrice(base.price));
    setText($('outlook-band-label'), 'Түүхэн 80% хүрээ');
    setText($('outlook-method'), tf + ' · Суурь ' + fmtPrice(base.price) + ' · ' + fmtDateTime(base.time) + ' ' +
      tzText() + '. Сүүлийн лаануудын хурд, чиглэл, хэлбэлзэл, хаалтын байрлалаар дараагийн хөдөлгөөнийг тооцов. ' +
      'Загварыг дараалсан ' + pairs + ' хос үе дээр тохируулсан. Сонгосон үнэ ягаан шугам дээр байна. ' +
      '80% хүрээ нь өмнөх хаалтуудын голын 80%-ийг хамарна. Таамаг зөрж болно.');
    selectOutlook(outlook.selected);
    outlook.key = key;
  }

  // Include the part of a connector inside the visible window even if both
  // neighbouring dots are off screen. Never let a hidden raw median set the scale.
  function coneScale(data, from, to, bands, forecastOn) {
    const prices = [];
    if (bands) {
      for (const p of data.points) {
        if (p.step >= Math.floor(from) && p.step <= Math.ceil(to)) prices.push(p.p025, p.p975);
      }
    }
    const include = points => {
      for (let i = 1; i < points.length; i++) {
        const a = points[i - 1], b = points[i];
        if (b.step < from || a.step > to) continue;
        const at = step => a.price + (b.price - a.price) * (step - a.step) / (b.step - a.step);
        prices.push(at(Math.max(from, a.step)), at(Math.min(to, b.step)));
      }
    };
    if (forecastOn && data.projection) include(data.projection.points);
    return prices.length ? {priceRange: {minValue: Math.min(...prices), maxValue: Math.max(...prices)}} : null;
  }

  // Highlight only the selected time. At the horizon the arrow is the marker.
  function drawZigzag(ctx, size, points, xs) {
    const path = points.map(p => ({x: xs[p.step], y: chart.series.priceToCoordinate(p.price)}));
    if (path.some(p => !isNum(p.x) || !isNum(p.y))) return;
    const ink = FORECAST_COLOR.line, edge = '#291429';
    ctx.save();
    ctx.setLineDash([]);
    ctx.lineJoin = ctx.lineCap = 'round';
    ctx.beginPath();
    ctx.moveTo(path[0].x, path[0].y);
    for (const p of path.slice(1)) ctx.lineTo(p.x, p.y);
    // Point the open arrow along the actual last leg, even after vertical zoom.
    const last = path[path.length - 1], prev = path[path.length - 2];
    const angle = Math.atan2(last.y - prev.y, last.x - prev.x);
    const length = Math.min(11, Math.hypot(last.x - prev.x, last.y - prev.y) * 0.6);
    for (const offset of [-0.48, 0.48]) {
      ctx.moveTo(last.x, last.y);
      ctx.lineTo(last.x - length * Math.cos(angle + offset), last.y - length * Math.sin(angle + offset));
    }
    ctx.strokeStyle = 'rgba(36, 12, 36, .72)';
    ctx.lineWidth = 5;
    ctx.stroke();
    ctx.strokeStyle = ink;
    ctx.lineWidth = 2.4;
    ctx.stroke();
    ctx.font = 'bold 12px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    let labelRight = -Infinity;
    for (let i = 1; i < path.length - 1; i++) {
      const {x, y} = path[i];
      if (x < 0 || x > size.width) continue;
      const room = Math.min(x - path[i - 1].x, path[i + 1].x - x);
      if (room < 6) continue;
      ctx.beginPath();
      ctx.arc(x, y, 3.2, 0, 2 * Math.PI);
      ctx.fillStyle = edge;
      ctx.fill();
      ctx.lineWidth = 1.8;
      ctx.stroke();
      const top = y < path[i - 1].y;
      const ty = y + (top ? -15 : 15);
      if (ty < 9 || ty > size.height - 9) continue;
      const letter = String.fromCharCode(64 + i);
      const label = room >= 88 ? letter + '  ' + fmtPrice(points[i].price) : letter;
      const half = ctx.measureText(label).width / 2 + 4;
      if (x - half < Math.max(0, labelRight, path[0].x) || x + half > size.width) continue;
      ctx.lineWidth = 3;
      ctx.strokeStyle = edge;
      ctx.strokeText(label, x, ty);
      ctx.fillStyle = '#ffbde9';
      ctx.fillText(label, x, ty);
      ctx.strokeStyle = ink;
      labelRight = x + half;
    }
    const focus = outlook.data?.rows[outlook.selected];
    if (focus && focus.step > 0 && focus.step < points[points.length - 1].step) {
      const y = chart.series.priceToCoordinate(focus.price);
      if (isNum(y)) {
        ctx.beginPath();
        ctx.arc(xs[focus.step], y, 5, 0, 2 * Math.PI);
        ctx.fillStyle = '#fff5fb';
        ctx.fill();
        ctx.lineWidth = 2;
        ctx.strokeStyle = '#a74080';
        ctx.stroke();
      }
    }
    ctx.restore();
  }

  function drawRangeCone(target, foreground = false) {
    const data = rangeCone.drawn;
    if (!data) return;
    if (foreground ? !(rangeCone.forecastOn && data.projection) : !rangeCone.on) return;
    const scale = chart.api.timeScale();
    const xs = data.points.map(p => scale.timeToCoordinate(toChartTime(p.time)));
    if (!xs.every(isNum)) return;
    target.useMediaCoordinateSpace(({context: ctx, mediaSize}) => {
      if (foreground) {
        drawZigzag(ctx, mediaSize, data.projection.points, xs);
        return;
      }
      const trace = (values, reverse, begin) => {
        for (let i = 0; i < values.length; i++) {
          const j = reverse ? values.length - 1 - i : i;
          if (!i && begin) ctx.moveTo(xs[j], values[j]); else ctx.lineTo(xs[j], values[j]);
        }
      };
      const ys = key => data.points.map(p => chart.series.priceToCoordinate(p[key]));
      ctx.save();
      for (const [low, high, fill, border] of CONE_BANDS) {
        const bottom = ys(low), top = ys(high);
        if (!top.every(isNum) || !bottom.every(isNum)) continue;
        ctx.beginPath();
        trace(top, false, true);
        trace(bottom, true, false);
        ctx.closePath();
        ctx.fillStyle = fill;
        ctx.fill();
        ctx.strokeStyle = border;
        ctx.lineWidth = 1;
        ctx.stroke();
      }
      if (!rangeCone.forecastOn) {
        const median = ys('p50');
        if (median.every(isNum)) {
          ctx.beginPath();
          trace(median, false, true);
          ctx.setLineDash([4, 3]);
          ctx.strokeStyle = '#c2e8e0';
          ctx.lineWidth = 1.5;
          ctx.stroke();
        }
      }
      ctx.restore();
    });
  }

  function initRangeCone() {
    const LWC = window.LightweightCharts;
    rangeCone.slots = chart.api.addSeries(LWC.LineSeries, {
      visible: false, lastValueVisible: false, priceLineVisible: false, autoscaleInfoProvider: () => null,
    });
    // Keep the bands under candles and the forecast labels above shaded zones.
    const bands = {draw: target => drawRangeCone(target)};
    const path = {draw: target => drawRangeCone(target, true)};
    const views = [
      {zOrder: () => 'bottom', renderer: () => bands},
      {zOrder: () => 'top', renderer: () => path},
    ];
    chart.series.attachPrimitive({
      attached: p => { rangeCone.update = p.requestUpdate; },
      detached: () => { rangeCone.update = null; },
      paneViews: () => views,
      autoscaleInfo: (from, to) => {
        const data = rangeCone.drawn;
        if (!data) return null;
        const start = chart.api.timeScale().timeToIndex(toChartTime(data.as_of), false);
        if (!isNum(start)) return null;
        return coneScale(data, from - start, to - start, rangeCone.on, rangeCone.forecastOn);
      },
    });
  }

  function plotRangeCone(data) {
    chart.coneSteps = data ? data.horizon_steps : 0;
    if (!rangeCone.slots) {
      if (!data || !chart.api || !chart.series) return;
      initRangeCone();
    }
    const key = data ? data.timeframe + '|' + data.as_of + '|' + chart.shift : '';
    const scale = chart.api.timeScale();
    const changed = rangeCone.drawn !== data || rangeCone.slotKey !== key;
    if (!changed && !rangeCone.focusNext) return;
    const previous = scale.getVisibleLogicalRange();
    const prior = rangeCone.drawn;
    const oldEnd = prior && !data ? scale.timeToIndex(toChartTime(prior.points[prior.horizon_steps].time), false) : null;
    if (changed) {
      rangeCone.drawn = data;
      if (key !== rangeCone.slotKey) {
        rangeCone.slotKey = key;
        rangeCone.slots.setData(data ? data.points.map(p => ({time: toChartTime(p.time), value: p.p50})) : []);
        if (!data && previous && rangeCone.coneRange) {
          // A preset chosen while the cone was open included its future slots.
          // Refit that preset over real candles, but respect a manual pan into history.
          const unchanged = Math.abs(previous.from - rangeCone.coneRange.from) < 1 &&
            Math.abs(previous.to - rangeCone.coneRange.to) < 1;
          const atEdge = isNum(oldEnd) && Math.abs(previous.to - oldEnd) <= 3;
          const choice = atEdge && chart.tf === chart.loadedTf && viewRange.choice && !viewRange.manual &&
            rangeShown(viewRange.choice, rangeReach());
          const preset = choice && rangeLogical(choice, scale);
          let restored = preset || (unchanged ? rangeCone.priorRange : previous);
          if (!preset && !unchanged && isNum(oldEnd)) {
            const right = oldEnd - prior.horizon_steps + RANGE_RIGHT_GAP;
            if (restored.to > right) restored = {from: right - (previous.to - previous.from), to: right};
          }
          noteViewWidth(scale, restored.to - restored.from);
          scale.setVisibleLogicalRange(restored);
          rangeCone.priorRange = rangeCone.coneRange = null;
          rangeCone.focusNext = (rangeCone.on || rangeCone.forecastOn) && (unchanged || Boolean(preset));
        }
      }
      if (rangeCone.update) rangeCone.update();
    }
    if (data && rangeCone.focusNext && previous && scale.width() > 0) {
      const steps = data.horizon_steps;
      const end = scale.timeToIndex(toChartTime(data.points[steps].time), false);
      if (isNum(end)) {
        // A long projection must leave real candles visible to the left of its anchor.
        const minWidth = scale.width() < 460 ? 9 : 18;
        const history = Math.max(6, Math.ceil(steps * 0.8));
        const width = Math.max(steps + history, Math.min(Math.max(minWidth, steps * 4), previous.to - previous.from));
        const right = end + (steps < 4 ? 1 : 2);
        const choice = viewRange.choice && !viewRange.manual && rangeShown(viewRange.choice, rangeReach());
        const preset = choice && rangeLogical(choice, scale);
        rangeCone.priorRange = previous;
        rangeCone.coneRange = preset || {from: right - width, to: right};
        noteViewWidth(scale, rangeCone.coneRange.to - rangeCone.coneRange.from);
        scale.setVisibleLogicalRange(rangeCone.coneRange);
        rangeCone.focusNext = false;
      }
    }
  }

  const CONE_REASONS = {
    insufficient_history: 'Тооцоонд 30 бүтэн түүхэн цонх хэрэгтэй',
    invalid_history: 'Лааны өгөгдөл бүрэн бус байна.',
    unavailable: 'Эх үүсвэрийн лаа түр авах боломжгүй байна.',
    warming_up: 'Лааны түүх ачаалж байна.',
    stale: 'Лааны мэдээлэл хоцорсон.',
  };

  function renderZigzagGuide(drawn, status) {
    const model = drawn?.projection;
    const checked = Boolean(model && drawn.timeframe === 'M1' && drawn.horizon_seconds === 14400 &&
      drawn.feed?.source === 'binance' && drawn.feed.symbol === 'XAUUSDT');
    const key = JSON.stringify([model, state.offset, drawn?.timeframe, checked, model ? '' : status]);
    if (rangeCone.guideKey === key) return;
    $('zigzag-check').hidden = !checked;
    const last = model?.points[model.points.length - 1];
    const delta = model ? last.price - drawn.anchor : 0;
    const title = model ? 'Таамаг · ' + outlookDuration(drawn.horizon_seconds) + ' · ' +
      (Math.abs(delta) < .005 ? '≈ ' : delta > 0 ? '↗ ' : '↘ ') + fmtPrice(last.price) : 'Таамаг хүлээж байна';
    setText($('zigzag-caption'), title);
    setText($('zigzag-source'), model ? drawn.timeframe + ' · ' + fmtDateTime(drawn.as_of) +
      ' ' + tzText() + ' · Суурь ' + fmtPrice(drawn.anchor) : status);
    setText($('zigzag-inputs'), model ? 'Сүүлийн ' + coneDuration(drawn.timeframe) + ' өөрчлөлт ' +
      fmtSigned(model.recent_change) + ', дээд ба доод үнийн зөрүү ' + fmtPrice(model.recent_range) +
      '. Сүүлийн ' + model.fast_steps + ' лааны өөрчлөлт ' + fmtSigned(model.fast_change) + '.' : '');
    const rows = model ? model.points.slice(1).map((p, i, points) => {
      const row = el('li');
      const label = i === points.length - 1 ? 'Төгсгөл' : String.fromCharCode(65 + i);
      row.append(el('b', '', label), el('span', '', fmtStamp(p.time, drawn.as_of)), el('strong', '', fmtPrice(p.price)));
      return row;
    }) : [];
    $('zigzag-prices').replaceChildren(...rows);
    rangeCone.guideKey = key;
  }

  function syncRangeCone() {
    const daily = weekOnly();
    const on = !daily && rangeCone.on;
    const tf = chart.tf, label = coneDuration(daily ? 'D1' : tf) + ' хүрээ';
    const button = $('range-cone-toggle');
    if (button) {
      button.disabled = !on && !tfSupported(tf);
      button.setAttribute('aria-pressed', String(daily ? week.open && week.bands : on));
      // Experimental and not a signal (2026-12-16). No coverage figure is typed here: the measured record is the
      // server's, on the «Хэлбэлзлийн хүрээ» panel (GET /api/vol-cone).
      button.title = 'Туршилт, дохио биш: ' + tf + ' график дээр ' + label + ' харах.' +
        ' Binance XAUUSDT дээрх өмнөх шалгалтад (M1–H4, 103 удаа) эдгээр бүс нэрлэсэн хувиасаа цөөн хаалтыг багтаасан;' +
        ' бусад интервалд хэмжээгүй. Хэмжсэн бүртгэлтэй хүрээг «Хэлбэлзлийн хүрээ» самбараас харна уу.';
    }
    setText($('range-cone-label'), label);
    show($('range-cone-summary'), on);
    const job = rangeCone.job, data = job.data;
    let status = '', drawn = null;
    const forecast = !daily && rangeCone.forecastOn;
    if (on || forecast) {
      const bars = chart.bars;
      const last = bars[bars.length - 1];
      const closed = last && last.closed === false ? bars[bars.length - 2] : last;
      if (!state.lost && !marketState().open) status = CLOSED_FORECAST;
      else if (job.error) status = panelErrorText(job.error);
      else if (state.lost || (state.tick && ['late', 'down'].includes(state.tick.feed))) status = 'Ханшийн мэдээлэл хоцорсон.';
      else if (!data) status = 'Хүрээг тооцоолж байна…';
      else if (!data.available) {
        status = CONE_REASONS[data.reason] || 'Хүрээ бэлэн болоогүй байна.';
        if (data.reason === 'insufficient_history') status += ' (' + data.samples + '/30).';
      } else if (data.timeframe !== tf || chart.loadedTf !== tf || !chart.info || !closed || closed.closed === false ||
          chart.info.source !== data.feed.source || chart.info.symbol !== data.feed.symbol ||
          state.source.name !== data.feed.source || state.source.symbol !== data.feed.symbol || chart.stale ||
          data.as_of !== nextOpen(closed.time, tf) || closed.close !== data.anchor ||
          (last.closed === false && last.time !== data.as_of) ||
          nowSeconds() < data.as_of || nowSeconds() >= nextOpen(data.as_of, tf)) {
        status = 'Хамгийн сүүлд хаагдсан лааны хүрээг хүлээж байна.';
      } else {
        drawn = data;
        status = fmtDateTime(data.as_of) + ' → ' + fmtDateTime(data.points[data.horizon_steps].time) + ' ' + tzText() +
          ' · ' + data.samples + ' үеийн хөдөлгөөнөөр тооцов';
      }
    }
    const guide = $('zigzag-guide');
    const reason = drawn && !drawn.projection ?
      'Таамагт сүүлийн бүтэн үе болон 20-оос доошгүй дараалсан хос үе хэрэгтэй.' : status;
    show(guide, forecast && marketState().open); // closed: no forecast to explain, and #chart-closed needs the corner
    if (forecast) renderZigzagGuide(drawn, reason);
    else guide.open = false;
    const ready = Boolean(forecast && drawn?.projection);
    renderOutlook(ready ? {
      tf, samples: drawn.samples, pairs: drawn.projection.samples, rows: coneCheckpoints(drawn),
      adjusted: drawn.points[0].up !== undefined,
    } : null);
    plotRangeCone(on || ready ? drawn : null);
    const message = ready || (daily && week.open && week.line) ?
      'Туршилтын таамаг · Ягаан шугам боломжит хөдөлгөөнийг харуулна. Эргэлтийн цаг, үнэ өөрчлөгдөж болно.' :
      (forecast ? reason : 'Туршилтын таамаг нуугдсан');
    setText($('forecast-note'), message);
    const until = $('cone-until');
    show(until, Boolean(on && drawn));
    if (drawn) {
      const endTime = drawn.points[drawn.horizon_steps].time;
      const word = drawn.horizon_seconds >= 86400 ? fmtDateTime(endTime).slice(5) : fmtDateTime(endTime).slice(-5);
      setText(until, '→ ' + word);
    }
    setText($('range-cone-status'), on ? tf + ' · ' + label + ' · ' + status : '');
    show($('range-cone-ranges'), Boolean(drawn));
    show($('range-cone-targets'), Boolean(drawn && drawn.targets.length));
    show($('range-cone-touch-guide'), Boolean(drawn && drawn.targets.length));
    if (drawn) {
      const end = drawn.points[drawn.horizon_steps];
      for (const [coverage, lo, hi] of [[50,'p25','p75'], [80,'p10','p90'], [95,'p025','p975']]) {
        setText($('cone-range-' + coverage), fmtPrice(end[lo]) + '–' + fmtPrice(end[hi]));
      }
      setText($('cone-median'), fmtPrice(end.p50));
      setText($('range-cone-targets'), '80%-ийн бүсийн захад хугацааны дотор хүрсэн давтамж · ' + drawn.targets.map(t =>
        (t.side === 'upper' ? 'Дээд ' : 'Доод ') + fmtPrice(t.price) + ' — ' +
        fmtPct(t.probability) + ' (' + t.hits + '/' + t.total + ')').join(' · '));
    }
  }

  function resetRangeConeRequest() {
    const job = rangeCone.job;
    Object.assign(job, {seq: job.seq + 1, at: 0, busy: false, data: null, retryAt: 0, error: null});
  }

  function pollRangeCone() {
    if (weekOnly() || (!rangeCone.on && !rangeCone.forecastOn)) return;
    syncRangeCone();
    if (!marketState().open) return; // nothing is drawn, so nothing is asked for
    const job = rangeCone.job;
    const tf = chart.tf;
    const waiting = job.data && (job.data.reason === 'warming_up' ||
      (job.data.available && job.data.as_of !== candleOpen(nowSeconds(), tf)));
    if (!state.source.name || !tfSupported(tf) || !panelDue(job, waiting ? 3000 : 15000)) return;
    const horizon = /^M\d+$/.test(tf) ? '&horizon=4h' : '';
    return runPanelJob(job, '/api/range-cone?tf=' + encodeURIComponent(tf) + horizon, body => {
      job.data = readRangeCone(body, tf);
    }).then(syncRangeCone);
  }

  function toggleRangeCone() {
    if (weekOnly()) return toggleWeekLayer('bands');
    if (!rangeCone.on && !tfSupported(chart.tf)) return;
    rangeCone.on = !rangeCone.on;
    writeStore(STORE.rangeCone, rangeCone.on ? '1' : '0');
    refreshProjection();
  }

  function refreshProjection() {
    const active = rangeCone.on || rangeCone.forecastOn;
    if (!active) resetRangeConeRequest();
    rangeCone.focusNext = active && !rangeCone.drawn;
    syncRangeCone();
    if (rangeCone.update) rangeCone.update();
    if (active) pollRangeCone();
  }
  // Keep the previously enabled layer visible after merging the two controls.
  const forecastPref = {
    on: readStore(STORE.forecast) === '1' || readStore(STORE.zigzag) === '1',
  };

  function toggleForecast() {
    if (weekOnly()) return toggleWeekLayer('line');
    forecastPref.on = !forecastPref.on;
    writeStore(STORE.forecast, forecastPref.on ? '1' : '0');
    writeStore(STORE.zigzag, '0'); // retire the old standalone preference
    syncForecast();
    refreshProjection();
  }

  // Validate the archived M15 research record independently from the live chart.
  function forecastSkill(skill) {
    if (!skill || typeof skill !== 'object' || typeof skill.better_than_baseline !== 'boolean') {
      return null;
    }
    for (const name of ['samples', 'calls', 'calls_up', 'calls_down', 'train_rows']) {
      if (!Number.isInteger(skill[name]) || skill[name] < 0) {
        return null;
      }
    }
    for (const name of ['hit_rate', 'coverage', 'hit_rate_baseline']) {
      if (!isNum(skill[name]) || skill[name] < 0 || skill[name] > 1) {
        return null;
      }
    }
    for (const name of ['mae', 'baseline_mae']) {
      if (!isNum(skill[name]) || skill[name] < 0) {
        return null;
      }
    }
    if (skill.samples === 0 || skill.train_rows === 0 || skill.calls > skill.samples || skill.calls_up + skill.calls_down !== skill.calls) {
      return null;
    }
    if (!isNum(skill.from) || !isNum(skill.to) || !(skill.from > 0 && skill.from <= skill.to && skill.to < MAX_TIME)) {
      return null;
    }
    if (skill.scope !== FORECAST_SCOPE || (skill.hit_rate_baseline_call !== 'up' && skill.hit_rate_baseline_call !== 'down')) {
      return null;
    }
    if (
      skill.better_than_baseline &&
      !(
        skill.mae < skill.baseline_mae &&
        skill.calls >= FORECAST_MIN_CALLS &&
        skill.hit_rate > 0.5 &&
        hitRateFloor(Math.round(skill.hit_rate * skill.calls), skill.calls) > 0.5
      )
    ) {
      return null; // it claims an edge that its own numbers do not show
    }
    return skill;
  }

  /*
   * Lower 95% bound (Wilson) of a hit rate, the same sum as core/forecast.hit_rate_floor: calls one
   * candle apart overlap, so they count as calls / FORECAST_POINTS tries.
   */
  function hitRateFloor(hits, calls) {
    const tries = calls / FORECAST_POINTS;
    if (!(tries > 0)) {
      return 0;
    }
    const rate = hits / calls;
    const z = FORECAST_Z95;
    const centre = rate + (z * z) / (2 * tries);
    const spread = z * Math.sqrt((rate * (1 - rate)) / tries + (z * z) / (4 * tries * tries));
    return (centre - spread) / (1 + (z * z) / tries);
  }

  function fmtDate(seconds) {
    return shifted(seconds).getUTCFullYear() + '.' + fmtDay(seconds);
  }

  function fmtPercent(share) {
    return (share * 100).toFixed(1) + '%';
  }

  function fmtCount(value) {
    return String(Math.round(value)).replace(/\B(?=(\d{3})+(?!\d))/g, ',');
  }

  /*
   * The measured record in words: the numbers of the walk-forward test, as the server sent
   * them. It says which hours were measured (the broker's open hours, by the rule of thumb),
   * and sets the hit rate beside what one constant call would have scored on the same calls.
   */
  function forecastRecordText(skill) {
    let calls = 'чиглэл хэлсэн таамаг нэг ч байгаагүй тул чиглэлийн үг хэр оновчтойг хэмжиж чадаагүй';
    if (skill.calls > 0) {
      const constant = skill.hit_rate_baseline_call === 'up' ? 'өсөх' : 'буурах';
      calls =
        'чиглэл хэлсэн ' + fmtCount(skill.calls) + ' таамгаас (өсөх ' + fmtCount(skill.calls_up) +
        ', буурах ' + fmtCount(skill.calls_down) + ') ' + fmtPercent(skill.hit_rate) +
        ' нь зөв байсан; тэр бүгдэд «' + constant + '» гэж хэлсэн бол ' + fmtPercent(skill.hit_rate_baseline) +
        ' нь зөв байх байсан';
    }
    // Two decimals as for prices; one or two more when the two errors would otherwise read the same.
    let digits = 2;
    while (digits < 4 && skill.mae !== skill.baseline_mae && skill.mae.toFixed(digits) === skill.baseline_mae.toFixed(digits)) {
      digits += 1;
    }
    return (
      'Туршилтын бүртгэл (' + fmtDate(skill.from) + ' ' + EN_DASH + ' ' + fmtDate(skill.to) +
      '). Модель урьд нь хараагүй ' + fmtCount(skill.samples) +
      ' лаан дээр, зөвхөн брокерын зах зээл нээлттэй гэж тооцсон цагт (ойролцоо цагийн хуваарь) хэмжсэн: ' + calls +
      '. 60 минутын дараах хаалтын дундаж алдаа ' + skill.mae.toFixed(digits) +
      '; «ханш байрандаа үлдэнэ» гэж үзэхэд ' + skill.baseline_mae.toFixed(digits) +
      '. Зурваст бодит хаалтын ' + fmtPercent(skill.coverage) + ' багтсан.'
    );
  }

  /* The line of a part drawn from /api/state while it fails: «Хуучирсан · сүүлд амжилттай HH:MM» over an earlier
     snapshot, else what failed; «Дахин оролдох» asks /api/state again now. */
  function snapStatusNode() {
    const box = el('div', 'panel-error' + (state.snap ? ' is-stale' : ''));
    box.setAttribute('role', 'status');
    box.appendChild(icon('warn', 16, 2.4));
    box.appendChild(el('span', 'panel-error-text', snapshotStatusText(false)));
    const button = el('button', 'btn btn-small retry-btn', 'Дахин оролдох');
    button.type = 'button';
    button.addEventListener('click', function () {
      refreshSnapshot();
    });
    box.appendChild(button);
    return box;
  }

  // The M15 benchmark has its own horizon, metrics and evidence.
  function renderForecastEval() {
    const host = $('forecast-eval');
    if (!host) {
      return;
    }
    const snap = state.snap;
    const p = snap && snap.prediction && typeof snap.prediction === 'object' ? snap.prediction : null;
    const skill = p ? forecastSkill(p.skill) : null;
    const status = snapshotStatusText(false);
    const key = JSON.stringify([Boolean(snap), p ? p.reason : null, p ? p.skill || null : null, status, state.offset]);
    if (key === view.forecastEvalKey) {
      return;
    }
    view.forecastEvalKey = key;
    host.classList.toggle('is-stale', status !== '' && Boolean(snap));
    if (!snap) {
      host.replaceChildren(status ? snapStatusNode() : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    const nodes = [];
    if (status) {
      nodes.push(snapStatusNode());
    }
    const head = el('div', 'shadow-head');
    head.appendChild(el('span', null, 'Таамаг · дараагийн 60 минут (M15, 4 лаа) · дохио биш'));
    if (skill) {
      head.appendChild(
        skill.better_than_baseline
          ? el('span', 'tag tag-neutral', 'туршилтын · баталгаа биш')
          : el('span', 'tag tag-warn', 'давуу тал батлагдаагүй')
      );
    }
    nodes.push(head);
    if (!skill) {
      let why = 'Хэмжсэн бүртгэл серверийн хариунд алга.';
      if (p && p.reason === 'no_model') {
        why = 'Таамгийн загварын файл алга (эсвэл хүчингүй): хэмжсэн бүртгэл алга.';
      } else if (p && p.skill) {
        why = 'Серверийн хэмжсэн бүртгэл бүтэн биш эсвэл өөртэйгөө зөрчилдсөн тул харуулахгүй.';
      }
      nodes.push(el('div', 'empty', why));
    } else {
      const constant = skill.hit_rate_baseline_call === 'up' ? 'өсөх' : 'буурах';
      const digits = skill.mae !== skill.baseline_mae && skill.mae.toFixed(2) === skill.baseline_mae.toFixed(2) ? 4 : 2;
      const list = el('dl', 'detail-list');
      detailItem(list, 'Хэмжсэн хугацаа', fmtDate(skill.from) + ' ' + EN_DASH + ' ' + fmtDate(skill.to));
      detailItem(list, 'Хэмжсэн таамаг', 'n = ' + fmtCount(skill.samples) + ' (модель урьд нь хараагүй лаа, брокерын зах зээл нээлттэй гэж тооцсон цагт)');
      detailItem(
        list,
        'Чиглэл хэлсэн',
        skill.calls > 0
          ? 'n = ' + fmtCount(skill.calls) + ' (өсөх ' + fmtCount(skill.calls_up) + ', буурах ' + fmtCount(skill.calls_down) + ')'
          : 'n = 0: чиглэлийн үгийг хэмжиж чадаагүй'
      );
      detailItem(
        list,
        'Зөв чиглэл',
        skill.calls > 0
          ? fmtPercent(skill.hit_rate) + ' · үргэлж «' + constant + '» гэвэл ' + fmtPercent(skill.hit_rate_baseline)
          : DASH
      );
      detailItem(
        list,
        '60 минутын дараах дундаж алдаа',
        skill.mae.toFixed(digits) + ' · «ханш байрандаа үлдэнэ» гэвэл ' + skill.baseline_mae.toFixed(digits)
      );
      detailItem(list, 'Зурваст багтсан', fmtPercent(skill.coverage) + ' (ойролцоогоор 80% байхаар тооцсон)');
      detailItem(list, 'Интервал', 'интервал тооцоогүй · n = ' + fmtCount(skill.samples));
      nodes.push(list);
      nodes.push(
        el(
          'p',
          'shadow-note',
          skill.better_than_baseline
            ? 'Туршилтаар энэ таамаг «ханш байрандаа үлдэнэ» гэж үзсэнээс бага алдаатай байсан. Цаашид ч тийм байх баталгаа биш.'
            : 'Туршилтаар энэ таамаг «ханш байрандаа үлдэнэ» гэж үзсэнээс илүү байгаагүй: давуу тал батлагдаагүй. Үүнд тулгуурлаж шийдвэр гаргах хэрэггүй.'
        )
      );
      const more = el('details', 'help-details');
      more.appendChild(el('summary', null, 'Тооцооллын арга ба хязгаарлалт'));
      more.appendChild(el('p', 'shadow-note', forecastRecordText(skill)));
      nodes.push(more);
    }
    nodes.push(
      el(
        'div',
        'shadow-note',
        'Энд зөвхөн M15-ийн 60 минутын загварыг үнэлсэн. График дээрх зигзаг таамгийн үр дүнг тусад нь шалгана.'
      )
    );
    host.replaceChildren.apply(host, nodes);
  }

  function syncForecast() {
    const daily = weekOnly();
    rangeCone.forecastOn = !daily && forecastPref.on;
    const tf = daily ? 'D1' : chart.tf;
    setText($('forecast-tf'), tf);
    safe(syncWeek);
    const toggle = $('forecast-toggle');
    toggle.setAttribute('aria-pressed', String(daily ? week.open && week.line : forecastPref.on));
    toggle.setAttribute('aria-controls', daily ? 'week-panel' : 'zigzag-guide chart-outlook');
    toggle.title = tf + ' · ' + coneDuration(tf) + ' таамаг. Нэг шугам дээр эргэлт, төгсгөлийн үнийг харуулна.';
    safe(syncRangeCone);
  }

  // ------------------------------------------------- «EMA 50 / 100» (a view only)

  /*
   * «EMA 50 / 100» (the owner's idea of 2026-12-07, from his MT5 chart): two exponential moving averages of the
   * close over the candles of whatever interval is on screen, EMA 50 in red and EMA 100 in blue. EMA 50 above
   * EMA 100 reads as an up-trend, below as a down-trend; a crossing comes only after the price has turned.
   *
   * Rules kept here:
   * - A way of looking and nothing else. Nothing here touches the signal card, the rule, a notification, the
   *   sound or the tab title; the live rule (M15 with the H1 filter, backend/app/core/signal.py) is unchanged.
   *   Whether the idea helps is measured apart, and only the owner decides about the rule.
   * - Computed in the page from the candles already loaded (chart.bars): no request, nothing sent anywhere.
   * - The engine's formula (backend/app/core/indicators.ema, pandas ewm span = period, adjust = False,
   *   min_periods = period): alpha = 2 / (period + 1), seeded with the FIRST close (not an SMA of the first N),
   *   no value for the first period - 1 candles. The seed is the oldest loaded candle, so the oldest part of a
   *   line depends on where the loaded history starts; that fades (after 300 candles EMA 100 keeps under 0.3%
   *   of the seed's difference).
   * - The newest point includes the forming candle (as MT5 draws it) and moves with it until it closes.
   * - Fewer than EMA_MIN_BARS candles loaded (chart.bars, not the candles in view): no line at all, and the
   *   note beside the toggle says so. EMA_MIN_BARS is EMA_SLOW + 1, so EMA 100 has at least two points (one
   *   point alone draws nothing).
   * - Off by default, remembered in this browser like «Туршилтын таамаг».
   * - No price label, no price line, no crosshair dot and no part in the price scale: the candles alone decide
   *   the range in view, so turning the lines on or off never moves the candles. In a strong trend or on a short
   *   «Харах хүрээ» part of a line can sit outside the range in view; zooming out shows it. The lines draw over
   *   the volume bars (initVolume runs first).
   */
  const EMA_FAST = 50;
  const EMA_SLOW = 100;
  const EMA_MIN_BARS = EMA_SLOW + 1;
  const EMA_COLOR = {
    fast: '#e53935', // EMA 50: a deep red, darker and more saturated than the rose of the down candles (#f47787)
    slow: '#4d7cff', // EMA 100: a clear blue, apart from the purple forecast (#a68aff) and the teal up candles
  };
  // «EMA 50 / 100»: off until the reader turns it on ('1' kept in this browser).
  const emaPref = { on: readStore(STORE.ema) === '1' };
  const ENTRY_INTERVALS = ['M1', 'M5', 'M15', 'M30'];
  const SIGNAL_INTERVALS = [...ENTRY_INTERVALS, 'H1', 'H4'];
  // «5/5 ба симуляц» (the 5/5 study arrows and the paper account's boxes): off unless the reader turned it on
  // (2026-12-16). The announced signals are drawn either way.
  let positionsOn = readStore(STORE.positions) === '1';

  /* TRADEPILOT_SELECTIVE_ONLY on the server: the admitted paper plans are the announced signals (with their boxes). */
  function selectiveMode() {
    return Boolean(state.tick?.selective_only || state.snap?.selective_only);
  }

  /* While selective mode is on, the M15 signals are not announced: the banner says why (audit K4). Its words are fixed. */
  function renderSelectiveBanner() {
    show($('selective-banner'), selectiveMode());
  }

  function syncPositionToggle() {
    const button = $('positions-toggle');
    if (button) {
      button.setAttribute('aria-pressed', String(positionsOn));
    }
    show($('signal-overlay-legend'), true); // the announced signals are drawn either way
    show($('positions-legend'), positionsOn);
    safe(renderTfNote);
    safe(renderPositionStatus);
    safe(renderChartSignalStatus);
  }

  function togglePositions() {
    positionsOn = !positionsOn;
    writeStore(STORE.positions, positionsOn ? '1' : '0');
    syncPositionToggle();
    safe(syncPriceLines);
    safe(refreshFocusedPosition);
    safe(updateMarkers);
    requestPositionRedraw();
    if (positionsOn) safe(panelTick);
  }

  function toggleEma() {
    emaPref.on = !emaPref.on;
    writeStore(STORE.ema, emaPref.on ? '1' : '0');
    safe(syncEma);
  }

  /* The two lines: solid, no label or line on the price axis, no crosshair dot, off the price scale. */
  function initEmaSeries(LWC) {
    const base = {
      priceFormat: { type: 'price', precision: 2, minMove: 0.01 },
      lineWidth: 2,
      lineStyle: LWC.LineStyle.Solid,
      priceLineVisible: false, // no line across the chart that could be read as a level
      lastValueVisible: false, // no label on the price axis that could be read as the live price
      crosshairMarkerVisible: false,
      pointMarkersVisible: false,
      autoscaleInfoProvider: function () {
        return null;
      },
    };
    // EMA 100 first, so the faster EMA 50 draws over it where the two meet.
    const slow = chart.api.addSeries(LWC.LineSeries, Object.assign({}, base, { color: EMA_COLOR.slow }));
    const fast = chart.api.addSeries(LWC.LineSeries, Object.assign({}, base, { color: EMA_COLOR.fast }));
    chart.ema = { fast: fast, slow: slow, drawn: { fast: [], slow: [] } };
  }

  /*
   * The EMA of a list of closes, one value per close: null for the first period - 1 closes, then
   * ema = (1 - alpha) * previous + alpha * close, seeded with the first close (indicators.ema).
   */
  function emaValues(closes, period) {
    const alpha = 2 / (period + 1);
    const out = [];
    let value = 0;
    for (let i = 0; i < closes.length; i += 1) {
      value = i === 0 ? closes[0] : (1 - alpha) * value + alpha * closes[i];
      out.push(i >= period - 1 ? value : null);
    }
    return out;
  }

  /* A line's points over the loaded candles, at the chart's times: from the period-th candle on. */
  function emaPoints(bars, period) {
    const values = emaValues(
      bars.map(function (bar) {
        return bar.close;
      }),
      period
    );
    const out = [];
    for (let i = period - 1; i < bars.length; i += 1) {
      out.push({ time: toChartTime(bars[i].time), value: values[i] });
    }
    return out;
  }

  /*
   * Hand a line its points; returns what it holds now. An EMA looks only back: while the forming candle moves,
   * or the next one opens, every older point stays as it was, so only the newest one or two go through update()
   * (no redraw of 1500 points on every tick). Anything else (a reload, an older candle's final values, another
   * display zone) redraws the line with setData.
   */
  function putEmaLine(series, drawn, points) {
    const n = drawn.length;
    let same = n > 0 && (points.length === n || points.length === n + 1);
    for (let i = 0; same && i < n; i += 1) {
      same = drawn[i].time === points[i].time && (i === n - 1 || drawn[i].value === points[i].value);
    }
    if (same) {
      try {
        for (let i = n - 1; i < points.length; i += 1) {
          if (i >= n || drawn[i].value !== points[i].value) {
            series.update(points[i]);
          }
        }
        return points;
      } catch (error) {
        /* the library refused the update: the whole line again below */
      }
    }
    series.setData(points);
    return points;
  }

  /* Whether the lines are drawn now: {kind: 'hidden'} | {kind: 'drawn'} | {kind: 'off', why, count}. */
  function emaView() {
    if (!emaPref.on) {
      return { kind: 'hidden' };
    }
    if (!chart.series || !chart.ema) {
      return { kind: 'off', why: 'no_chart' };
    }
    if (chart.loadedTf !== chart.tf) {
      return { kind: 'off', why: 'loading' };
    }
    if (chart.bars.length < EMA_MIN_BARS) {
      return { kind: 'off', why: 'few', count: chart.bars.length };
    }
    return { kind: 'drawn' };
  }

  /* The note beside the toggle: hidden, drawn on which interval, or why there is no line. */
  function emaWords(shown) {
    if (shown.kind === 'hidden') {
      return 'EMA 50 / 100 нуугдсан';
    }
    if (shown.kind === 'drawn') {
      return 'EMA 50 / 100 · ' + chart.tf + ' лааны хаалтаар';
    }
    if (shown.why === 'few') {
      return 'EMA 50 / 100 зурагдаагүй: ' + chart.tf + ' дээр ' + shown.count + ' лаа байна, дор хаяж ' + EMA_MIN_BARS + ' хэрэгтэй';
    }
    if (shown.why === 'loading') {
      return 'EMA 50 / 100: лаа ачаалж байна';
    }
    return 'EMA 50 / 100: график ачаалагдсангүй';
  }

  function drawEmaSeries() {
    const ema = chart.ema;
    ema.drawn.slow = putEmaLine(ema.slow, ema.drawn.slow, emaPoints(chart.bars, EMA_SLOW));
    ema.drawn.fast = putEmaLine(ema.fast, ema.drawn.fast, emaPoints(chart.bars, EMA_FAST));
  }

  function clearEmaSeries() {
    const ema = chart.ema;
    if (!ema) {
      return;
    }
    if (ema.drawn.slow.length > 0) {
      ema.drawn.slow = [];
      ema.slow.setData([]);
    }
    if (ema.drawn.fast.length > 0) {
      ema.drawn.fast = [];
      ema.fast.setData([]);
    }
  }

  /* The two lines, the toggle, its note and the legend line, all from one decision. */
  function syncEma() {
    const shown = emaView();
    safe(function () {
      if (shown.kind === 'drawn') {
        drawEmaSeries();
      } else {
        clearEmaSeries();
      }
    });
    const toggle = $('ema-toggle');
    if (toggle) {
      toggle.setAttribute('aria-pressed', emaPref.on ? 'true' : 'false');
    }
    setText($('ema-note'), emaWords(shown));
    show($('ema-note'), emaPref.on); // in view while it is on, also with «Давхарга» closed
    show($('ema-legend'), shown.kind === 'drawn'); // what red and blue mean, while they are on the chart
  }

  function pickTimeframe(tf) {
    if (!tfSupported(tf) || (tf === chart.tf && (chart.loadedTf === tf || chart.loading))) {
      return;
    }
    if (tf !== chart.tf) {
      fs.held = null;
      resetRangeConeRequest();
    }
    chart.tf = tf;
    rangeCone.forecastOn = forecastPref.on && !weekOnly();
    safe(syncRangeCone);
    rangeCone.focusNext = rangeCone.on || rangeCone.forecastOn;
    resetPositionFeed();
    writeStore(STORE.tf, tf);
    chart.info = null;
    chart.tailFails = 0;
    chart.rev = null;
    chart.retryAt = 0;
    chart.unavailable = null;
    chart.loadError = null; // another interval: an earlier interval's failure is not this one's
    live.gaps = null;
    live.fallbackWall = 0;
    live.fallbackAt = null;
    renderTimeframes();
    updateTitle();
    applyTimeScale();
    safe(renderChartNote);
    if (chart.series) {
      // Empty the series first: the other timeframe's candles must not sit under the new title.
      chart.loadedTf = null;
      chart.bars = [];
      chart.turns = null;
      chart.visibleTurns.clear();
      renderTurnDetail();
      chart.index = new Map();
      chart.hover = null;
      chart.series.setData([]);
      safe(function () {
        if (chart.volume) {
          chart.volume.setData([]);
        }
      });
      if (chart.markers) {
        chart.markers.setMarkers([]);
      }
      renderLegend();
      safe(updatePriceLabel);
      safe(updateFollowButton);
      safe(renderViewRange); // nothing loaded on the new interval yet; the choice is put back by its load
      chartMessage('График ачаалж байна');
      loadCandles(true);
      // The chart stream of the new timeframe; the old one's events are no longer drawn.
      live.pause = 0;
      openChartStream();
    }
    safe(renderLiveState);
    safe(syncForecast);
    safe(syncEma); // the old interval's lines go; the new interval's candles bring their own (setBars)
    safe(syncPriceLines);
    safe(refreshFocusedPosition);
    safe(renderPositionStatus);
    safe(renderChartSignalStatus);
    safe(panelTick);
    safe(function () {
      analysisIntervalChanged(tf); // a highlight of another interval goes, with its message
    });
    safe(syncAnalysisZones); // the old interval's zones go at once; the new one's come with its candles
    safe(renderAnalysis); // the table marks the chart's interval
  }

  // ---------------------------------------- panels: outcomes, swing, backtest (docs/WEB.md)

  /*
   * Three answers of the server shown beside the chart. None of them takes part in a signal:
   *  - GET /api/outcomes: the signal journal's simulated outcomes («Симуляц»), with the old
   *    reference touch kept apart («Жишиг түвшний хүрэлт», never in the P&L numbers);
   *  - GET /api/swing: the next-swing view of the last closed M15 candle (experimental);
   *  - GET /api/backtest: the Phase 4 backtest summary.
   * They are asked for by the watchdog when due (panelTick): after an M15 candle closed (the
   * journal works on its own thread, so a few seconds later), and otherwise now and then.
   * Nothing is asked for while the page is hidden. Server strings go through textContent only.
   */
  const PANEL_EVERY_MS = {
    outcomes: 60000, legs: 120000, swing: 120000, backtest: 1800000, grades: 120000, recent: 60000, today: 60000,
    e1: 120000, quality: 120000, positions: 10000, paper: 15000,
    ledgerNow: 60000, ledger: 120000, levelrec: 300000,
    outRecord: 60000,
  };
  // «Шууд самбар»: the newest announced signals («Сүүлийн дохио», /api/outcomes limit) and today's count from
  // the journal (the same rows as «Дохионы түүх» with «Өнөөдөр» and «Зөвхөн зарласан»).
  const RECENT_ROWS = 3;
  const TODAY_LIMIT = 200; // today's rows read for the BUY / SELL split; the total is the server's (stats.total)
  const PANEL_AFTER_CLOSE_MS = 5000; // after a candle closed: the journal and the swing view have moved on
  const PANEL_FAIL_PAUSE_MS = 30000; // a failed answer is asked again this much later (or the server's Retry-After)
  const PANEL_RETRY_MIN_MS = 5000; // a Retry-After shorter than this is not obeyed more often
  const PANEL_RETRY_MAX_MS = 300000;
  // «Дохионы түүх»: the rows come 50 at a time (GET /api/outcomes limit, «Цааш» with before=); the counts are the
  // server's over every row of the filter, whatever page is shown.
  const OUT_PAGE = 50;
  const CURSOR_RE = /^[0-9]{1,12}:[A-Za-z0-9_.-]{1,64}$/; // the server's next_before (journal.parse_cursor)
  const STAT_ORIGINS = ['live', 'late', 'replay']; // stats_by_origin: each origin counted apart, never blended
  const PERIODS = ['today', '7d', '30d', 'all'];
  const SIDES = ['BUY', 'SELL', 'all'];
  const ORIGINS = ['announced', 'all']; // «Зөвхөн зарласан» (the signals this server announced) or «Бүгд»
  const BACKTEST_REPORT = 'docs/reports/2026-11-24-phase4-backtest.md'; // backend/scripts/backtest.py REPORT

  function storedChoice(key, allowed, fallback) {
    const kept = readStore(key);
    return allowed.indexOf(kept) !== -1 ? kept : fallback;
  }

  /*
   * The period of «Дохионы түүх»: the one the reader pressed, else all time (2026-12-23: an interval needs 10 days with a
   * closed trade, which 7 days never have). The page before stored all three filters at any press, its own default
   * «7 хоног» with them: under its key a '7d' may be nobody's choice and does not count; any other period was pressed.
   */
  function storedPeriod() {
    const before = storedChoice(STORE.outPeriodOld, PERIODS, 'all');
    return storedChoice(STORE.outPeriod, PERIODS, before === '7d' ? 'all' : before);
  }

  const panels = {
    candle: null, // open time of the newest closed M15 candle the ticks showed
    candleWall: 0, // Date.now() when it changed
    // Each job: seq = the number of its latest request (an older answer is dropped); error = why the
    // latest one failed ({kind, status, code}), shown with «Дахин оролдох»; retryAt = when it is due again.
    // «Дохионы түүх»: data = the newest page-1 answer (its counts, its feed); rows = the rows drawn, newest first
    // (page 1, then those loaded with «Цааш»: joinPages); cursor = before= for «Цааш» (null: no older rows);
    // extra = rows past page 1 are drawn; listTotal = rows_total those rows were joined against; loadedAt = the
    // server's time when the first of them came; note = why the list started again from page 1.
    out: {
      data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, want: false, key: '', viewKey: '',
      okServer: null, rows: null, cursor: null, extra: false, listTotal: null, loadedAt: null, note: '',
    },
    // «Цааш»: one older page under the rows drawn (asked for by the reader only).
    outMore: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null },
    // «Нэмэлт хэмжүүр» under the cards: GET /api/outcomes/record for the period and side on show (key: that pair;
    // every origin in one answer, so an origin-only change redraws without asking).
    outRecord: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '', key: '' },
    // Qualified real-time simulation fills, with a separate cursor trail from the M15 journal.
    paper: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, cursors: [] },
    // «Ажиглалт: E1» on «Судалгаа»: its own request (period=all, origin=announced, limit=1: "shadow" covers every row).
    e1: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    // «Дохионы чанар» on «Судалгаа»: GET /api/quality (all time, both sides; S1 is observed only, never announced).
    quality: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    // «Таамаг» on «Шууд самбар»: GET /api/ledger/latest (each model's newest rows beside its measured record).
    ledgerNow: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    // «Таамгийн бүртгэл» on «Судалгаа»: GET /api/ledger (the scored records per horizon and model).
    ledger: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    // The level-hit record beside it: GET /api/analysis?window=1h "live_record" (all three windows in every answer).
    levelrec: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    legs: { map: new Map(), recent: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0 },
    positions: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null },
    swing: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, signalKey: null, viewKey: '', detailsOpen: false },
    bt: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, viewKey: '', helpOpen: false },
    // GET /api/stats "by_grade" (Phase 8): the announced signals' outcomes per stored grade, all time.
    grades: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, viewKey: '' },
    // GET /api/outcomes?period=all&side=all&origin=announced&limit=3: «Сүүлийн дохио» on «Шууд самбар».
    recent: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '', rows: null },
    // GET /api/outcomes?period=today&side=all&origin=announced&limit=200: the «Өнөөдрийн дохио» tile.
    today: { data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null, viewKey: '' },
    // GET /api/news: one answer for the tile, the calendar card, the banner and the digest card. serverAt:
    // the server's time when it answered (gotWall: Date.now() then); snapKey: the snapshot's news summary.
    news: {
      data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, want: false, version: 0,
      serverAt: null, gotWall: 0, snapKey: null, viewKey: '', bannerKey: '', digestKey: '', okServer: null,
      rows: null, // the calendar rows drawn, in table order (a row's data-i)
      tileEvent: null, // the event the «Дараагийн мэдээ» tile shows (its «Дэлгэрэнгүй» opens its dialog)
      all: readStore(STORE.newsAll) === '1',
    },
    period: storedPeriod(),
    side: storedChoice(STORE.outSide, SIDES, 'all'),
    origin: storedChoice(STORE.outOrigin, ORIGINS, 'announced'),
    tab: storedChoice(STORE.tab, ['swing', 'signal'], 'signal'),
  };

  function fmtPct(share, digits) {
    return isNum(share) ? (share * 100).toFixed(digits === undefined ? 1 : digits) + '%' : DASH;
  }

  function fmtR(value) {
    return isNum(value) ? fmtSigned(value, 2) + ' R' : DASH;
  }

  function fmtInterval(pair, format) {
    if (!Array.isArray(pair) || pair.length !== 2 || !isNum(pair[0]) || !isNum(pair[1])) {
      return '';
    }
    return '[' + format(pair[0]) + ' … ' + format(pair[1]) + ']';
  }

  function zoneName() {
    return state.offset === 8 ? 'Улаанбаатар' : 'UTC' + fmtSigned(state.offset, 0);
  }

  /* "08:30:05 UTC" */
  function fmtUtcClock(seconds) {
    if (!isNum(seconds)) {
      return DASH;
    }
    const d = new Date(seconds * 1000);
    return pad2(d.getUTCHours()) + ':' + pad2(d.getUTCMinutes()) + ':' + pad2(d.getUTCSeconds()) + ' UTC';
  }

  function countOf(value) {
    return Number.isInteger(value) && value >= 0 ? fmtCount(value) : DASH;
  }

  /* What went wrong with a panel's request: {kind: 'timeout' | 'network' | 'http' | 'shape', status, code}. */
  function panelFailure(error) {
    if (error && isNum(error.status)) {
      return { kind: 'http', status: error.status, code: typeof error.code === 'string' ? error.code : null };
    }
    if (error && error.message === 'timeout') {
      return { kind: 'timeout', status: null, code: null };
    }
    if (error instanceof TypeError) {
      return { kind: 'network', status: null, code: null }; // fetch itself failed: no connection
    }
    return { kind: 'shape', status: null, code: null }; // an answer the page cannot read
  }

  /*
   * One GET for a panel. Each request gets the next sequence number; only the answer to the latest
   * one is taken, so a late answer to an older request (an earlier filter) never overwrites the
   * newest choice. A failure is kept as job.error (the panel shows it with «Дахин оролдох») and the
   * job is due again after PANEL_FAIL_PAUSE_MS or the server's Retry-After. A 401 leaves the page.
   * Resolves to true when the answer was taken.
   */
  async function runPanelJob(job, url, take) {
    const seq = job.seq + 1;
    job.seq = seq;
    job.busy = true;
    job.at = Date.now();
    try {
      const body = await getJSON(url);
      if (seq !== job.seq) {
        return false; // a newer request was sent meanwhile: this answer is old
      }
      take(body);
      job.fail = 0;
      job.error = null;
      job.retryAt = 0;
      job.okServer = nowSeconds(); // the last successful answer (staleWords): by the server's clock where known
      return true;
    } catch (error) {
      if (seq === job.seq && !(error instanceof AuthError)) {
        const now = Date.now();
        const asked = error && isNum(error.retryAfter) ? error.retryAfter * 1000 : PANEL_FAIL_PAUSE_MS;
        job.fail = now;
        job.error = panelFailure(error);
        job.retryAt = now + Math.min(PANEL_RETRY_MAX_MS, Math.max(PANEL_RETRY_MIN_MS, asked));
      }
      return false;
    } finally {
      if (seq === job.seq) {
        job.busy = false;
      }
    }
  }

  /* «Дахин оролдох»: the job is due at once. */
  function retryPanel(job) {
    job.retryAt = 0;
    job.fail = 0;
    job.at = 0;
    if (job === panels.out || job === panels.news) {
      job.want = true;
    }
    safe(panelTick);
  }

  function panelErrorText(error) {
    if (!error) {
      return '';
    }
    if (error.kind === 'timeout') {
      return 'Сервер ' + Math.round(REQUEST_TIMEOUT_MS / 1000) + ' секундэд хариу өгсөнгүй.';
    }
    if (error.kind === 'network') {
      return 'Сервертэй холбогдож чадсангүй.';
    }
    if (error.kind === 'shape') {
      return 'Серверийн хариуг уншиж чадсангүй.';
    }
    if (error.code === 'journal_unavailable') {
      return 'Дохионы журналын файлыг (data/signals.db) уншиж чадсангүй: өөр программ түгжсэн байж магадгүй.';
    }
    if (error.code === 'readings_unavailable') {
      return 'Уншилтын файлыг (data/price_compare.csv) нээж чадсангүй: өөр программ (жишээ нь Excel) түгжсэн байж магадгүй.';
    }
    if (error.code === 'analysis_unavailable') {
      return 'Сервер шинжилгээг хараахан гаргаж амжаагүй байна (503).';
    }
    if (error.code === 'ledger_unavailable') {
      return 'Сервер таамгийн бүртгэлийг одоогоор уншиж чадахгүй байна (503).';
    }
    if (error.status === 503) {
      return 'Сервер энэ хэсгийг одоогоор өгч чадахгүй байна (503).';
    }
    if (error.status >= 500) {
      return 'Серверийн алдаа (код ' + error.status + ').';
    }
    return 'Хариу авч чадсангүй (код ' + error.status + ').';
  }

  /* The error line of a panel: what failed, when it is asked again, and «Дахин оролдох». `later`: the
     words for when it is asked again by itself (default: on the panel's own schedule). `retry`: what the
     button does (default: the panel job is due at once, retryPanel). */
  function panelErrorNode(job, lead, later, retry) {
    const box = el('div', 'panel-error');
    box.setAttribute('role', 'status');
    box.appendChild(icon('warn', 16, 2.4));
    box.appendChild(
      el('span', 'panel-error-text', lead + ' ' + panelErrorText(job.error) + ' ' + (later || 'Автоматаар дахин оролдоно.'))
    );
    const button = el('button', 'btn btn-small retry-btn', 'Дахин оролдох');
    button.type = 'button';
    button.addEventListener('click', function () {
      if (typeof retry === 'function') {
        retry();
      } else {
        retryPanel(job);
      }
    });
    box.appendChild(button);
    return box;
  }

  /* «Хуучирсан · сүүлд амжилттай 16:30»: the data shown is an earlier answer, and from when (runPanelJob okServer). */
  function staleWords(job) {
    return 'Хуучирсан · сүүлд амжилттай ' + (isNum(job.okServer) ? fmtStamp(job.okServer, estimatedNow()) : DASH);
  }

  /*
   * The line over a panel whose latest request failed while its earlier answer stays on screen: the word
   * «Хуучирсан» with the time of the last successful answer, what failed, and «Дахин оролдох». A failure
   * is never shown as empty or 0 (the old data stays); without earlier data use panelErrorNode.
   */
  function staleNode(job, lead, retry, later) {
    const box = el('div', 'panel-error is-stale');
    box.setAttribute('role', 'status');
    box.appendChild(icon('warn', 16, 2.4));
    const text = el('span', 'panel-error-text');
    text.append(
      el('strong', 'stale-word', staleWords(job)),
      '. ' + lead + ' ' + panelErrorText(job.error) + ' ' + (later || 'Автоматаар дахин оролдоно.')
    );
    box.appendChild(text);
    const button = el('button', 'btn btn-small retry-btn', 'Дахин оролдох');
    button.type = 'button';
    button.addEventListener('click', function () {
      if (typeof retry === 'function') {
        retry();
      } else {
        retryPanel(job);
      }
    });
    box.appendChild(button);
    return box;
  }

  function panelDue(job, every) {
    if (job.busy || state.leaving) {
      return false;
    }
    const now = Date.now();
    if (job.retryAt && now < job.retryAt) {
      return false;
    }
    if (job.error) {
      return true; // the pause after a failure is over: asked again now, not a whole interval later
    }
    if (job.at === 0) {
      return true;
    }
    if (panels.candleWall > job.at && now - panels.candleWall >= PANEL_AFTER_CLOSE_MS) {
      return true; // an M15 candle closed after the last answer
    }
    return now - job.at >= every;
  }

  /* The newest closed M15 candle of the tick: when it changes, the panels are due again. */
  function noteCandle() {
    const list = state.tick && state.tick.bars && Array.isArray(state.tick.bars.M15) ? state.tick.bars.M15 : [];
    let newest = null;
    for (const bar of list) {
      if (bar && isNum(bar.time) && bar.closed !== false && (newest === null || bar.time > newest)) {
        newest = bar.time;
      }
    }
    if (newest !== null && newest !== panels.candle) {
      if (panels.candle !== null) {
        panels.candleWall = Date.now();
      }
      panels.candle = newest;
    }
  }

  function outcomesUrl(period, side, origin) {
    return (
      '/api/outcomes?period=' + encodeURIComponent(period) + '&side=' + encodeURIComponent(side) +
      '&origin=' + encodeURIComponent(origin)
    );
  }

  // For the jobs that never show the extra measures (the legs, «Сүүлийн дохио», «Өнөөдөр», «Ажиглалт: E1»): the
  // answer leaves out the "realistic" block and each row's own (about 0.85 KB a row). An older server ignores it.
  const NO_REALISTIC = '&realistic=false';

  // The extra measures of «Дохионы түүх» (docs/WEB.md "The extra measures"): the same period and side filter as
  // /api/outcomes, every origin apart in one answer.
  const RECORD_URL = '/api/outcomes/record';

  function recordUrl(period, side) {
    return RECORD_URL + '?period=' + encodeURIComponent(period) + '&side=' + encodeURIComponent(side);
  }

  /*
   * An /api/outcomes answer checked before anything is drawn from it: an object with its stats and its
   * rows (an array). Anything else throws, so runPanelJob keeps it as a failure (shown as one, with
   * «Дахин оролдох»), never as «no signals» or 0.
   */
  function outcomesAnswer(body, what) {
    if (!body || typeof body !== 'object' || !body.stats || typeof body.stats !== 'object' || !Array.isArray(body.rows)) {
      throw new Error(what + ': not the expected answer');
    }
    return body;
  }

  /* A stats block of /api/outcomes: its counts are whole numbers (0 or more), its rates numbers or null. */
  function statsShape(stats) {
    if (!stats || typeof stats !== 'object') {
      return false;
    }
    for (const name of ['total', 'n_closed', 'pending_entry', 'no_entry', 'open', 'win', 'loss', 'breakeven', 'uncertain']) {
      if (!Number.isInteger(stats[name]) || stats[name] < 0) {
        return false;
      }
    }
    for (const name of ['win_rate', 'avg_net_r', 'no_entry_share']) {
      if (stats[name] !== null && !isNum(stats[name])) {
        return false;
      }
    }
    return true;
  }

  /*
   * A page of «Дохионы түүх» (GET /api/outcomes with limit) checked before anything is drawn from it: the counts
   * over every row of the filter (stats) and per origin (stats_by_origin), rows_total, the cursor for «Цааш» and at
   * most `limit` rows, each with its id and signal time; page 1 (`first`) holds min(limit, rows_total) rows.
   * Anything else throws, so runPanelJob keeps it as a failure (shown as one, with «Дахин оролдох»), never as
   * «no signals» or 0.
   */
  function outcomesPage(body, limit, first) {
    const page = outcomesAnswer(body, 'outcomes');
    const by = page.stats_by_origin;
    const ok =
      statsShape(page.stats) &&
      Boolean(by) && typeof by === 'object' &&
      STAT_ORIGINS.every(function (origin) { return statsShape(by[origin]); }) &&
      Number.isInteger(page.rows_total) && page.rows_total === page.stats.total &&
      (page.next_before === null || (typeof page.next_before === 'string' && CURSOR_RE.test(page.next_before))) &&
      page.rows.length <= limit &&
      (!first || page.rows.length === Math.min(limit, page.rows_total)) &&
      page.rows.every(function (row) {
        return row && typeof row === 'object' && typeof row.id === 'string' && row.id !== '' && isNum(row.signal_time);
      });
    if (!ok) {
      throw new Error('outcomes: not the expected answer');
    }
    return page;
  }

  /* Whether row a comes after row b in the server's order: newest first, signal_time then id, descending. */
  function olderRow(a, b) {
    return a.signal_time < b.signal_time || (a.signal_time === b.signal_time && a.id < b.id);
  }

  /*
   * How a refresh keeps the pages already loaded consistent. A refresh asks for page 1 only. The rows loaded
   * before with «Цааш» (`before`, the list drawn; null when only page 1 was) stay under the new page 1, joined at
   * the keyset (signal time, id): a row on both is drawn once, as the new page 1 has it; a row that has left the
   * period (the 7 / 30 day window moved on, or a new day for «Өнөөдөр») goes; «Цааш» goes on from where the loaded
   * rows end (`cursor`). Rows are never deleted, so the server's total can only grow by rows written since; if it
   * grew by more than the new rows page 1 shows (a row written into an older stretch, as a replay after a restart
   * does), or the end had been reached and rows are now missing, the loaded rows can no longer be trusted to be
   * complete: the list starts again from page 1 (restarted). `total` is the rows_total `before` was joined against.
   * Returns {rows, cursor, extra, restarted}; extra: rows past page 1 are kept.
   */
  function joinPages(before, cursor, total, page) {
    const fresh = { rows: page.rows.slice(), cursor: page.next_before, extra: false, restarted: false };
    if (!before || !before.length || page.next_before === null || !page.rows.length) {
      return fresh; // nothing past page 1 was loaded, or page 1 now holds every row
    }
    const known = new Set(before.map(function (row) { return row.id; }));
    const onPage = new Set(page.rows.map(function (row) { return row.id; }));
    const last = page.rows[page.rows.length - 1];
    const start = page.period && typeof page.period === 'object' && isNum(page.period.start) ? page.period.start : null;
    let added = 0; // rows of the new page 1 that were not drawn before: written since
    for (const row of page.rows) {
      if (!known.has(row.id)) {
        added += 1;
      }
    }
    let gone = 0; // rows drawn before that have left the period
    const tail = [];
    for (const row of before) {
      if (start !== null && row.signal_time < start) {
        gone += 1;
      } else if (!onPage.has(row.id) && olderRow(row, last)) {
        tail.push(row);
      }
    }
    if (!tail.length) {
      return fresh; // every loaded row is on the new page 1 now, or has left the period
    }
    const rows = page.rows.concat(tail);
    const unexplained = !Number.isInteger(total) || page.rows_total > total + added - gone;
    const missing = cursor === null && rows.length !== page.rows_total;
    if (unexplained || missing) {
      fresh.restarted = true;
      return fresh;
    }
    // Every row of the filter is drawn (the window moved past the older ones): nothing left for «Цааш».
    return { rows: rows, cursor: rows.length >= page.rows_total ? null : cursor, extra: true, restarted: false };
  }

  /* «Цааш»: the next page goes under the rows drawn: only rows older than the last one, each once. */
  function appendPage(list, page) {
    const last = list.length ? list[list.length - 1] : null;
    const ids = new Set(list.map(function (row) { return row.id; }));
    return list.concat(page.rows.filter(function (row) { return !ids.has(row.id) && (last === null || olderRow(row, last)); }));
  }

  function feedKey(feed) {
    return feed && typeof feed === 'object' ? [feed.source, feed.symbol, feed.timeframe].map(String).join('|') : '';
  }

  function outKey() {
    return panels.period + '|' + panels.side + '|' + panels.origin;
  }

  const OUT_RESTARTED =
    'Жагсаалт сервер дээр өөрчлөгдсөн тул эхний ' + OUT_PAGE + ' мөрөөс дахин эхлүүллээ. «Цааш» дарж үргэлжлүүлнэ.';
  const OUT_FEED_CHANGED =
    'Сервер өөр эх үүсвэрээр ажиллаж эхэлсэн тул жагсаалтыг эхний ' + OUT_PAGE + ' мөрөөс дахин эхлүүллээ.';

  /*
   * A page-1 answer of the filter on show: its counts, and the rows joined with those loaded before (joinPages).
   * The rows loaded with «Цааш» belong to the feed page 1 had then: when the server answers for another feed (it was
   * started again with another source or symbol), they would mix two instruments' rows under one count and «Цааш»
   * would go on from the old feed's cursor, so they go and the list starts again from the new page 1.
   */
  function takeOutPage(page) {
    const out = panels.out;
    const otherFeed = Boolean(out.data) && feedKey(page.feed) !== feedKey(out.data.feed);
    const joined = joinPages(out.extra && !otherFeed ? out.rows : null, out.cursor, out.listTotal, page);
    if (otherFeed) {
      out.note = OUT_FEED_CHANGED;
      panels.outMore.error = null;
    }
    if (!joined.extra) {
      out.loadedAt = null;
      if (out.extra) {
        panels.outMore.error = null; // a failed «Цааш» of the rows that went
      }
    }
    if (joined.restarted) {
      out.note = OUT_RESTARTED;
    }
    out.data = page;
    out.rows = joined.rows;
    out.cursor = joined.cursor;
    out.extra = joined.extra;
    out.listTotal = page.rows_total;
  }

  /*
   * «Цааш»: the 50 rows older than the last one drawn (before=<that row's cursor>). The answer is taken only while
   * the filter and the cursor are still the ones it was asked for (a refresh or another filter meanwhile drops it).
   * When its total differs from the one page 1 had, rows changed meanwhile: page 1 is asked for again at once (the
   * counts, and the join check).
   */
  function loadMore() {
    const out = panels.out;
    const more = panels.outMore;
    if (more.busy || !out.data || !out.rows || typeof out.cursor !== 'string' || !CURSOR_RE.test(out.cursor)) {
      return;
    }
    const key = outKey();
    const cursor = out.cursor;
    const parts = key.split('|');
    more.error = null;
    let firstNew = -1; // the index of the first row this page added (-1: none, or the answer was dropped)
    runPanelJob(
      more,
      outcomesUrl(parts[0], parts[1], parts[2]) + '&limit=' + OUT_PAGE + '&before=' + encodeURIComponent(cursor),
      function (body) {
        const page = outcomesPage(body, OUT_PAGE, false);
        if (key !== outKey() || cursor !== out.cursor || !out.rows || !out.data) {
          return; // the list moved on meanwhile: this page belongs to another one
        }
        if (feedKey(page.feed) !== feedKey(out.data.feed)) {
          throw new Error('outcomes: another feed than page 1');
        }
        const drawn = out.rows.length;
        out.rows = appendPage(out.rows, page);
        firstNew = out.rows.length > drawn ? drawn : -1;
        out.cursor = page.next_before;
        if (!out.extra) {
          out.extra = true;
          out.loadedAt = nowSeconds();
        }
        out.note = '';
        if (page.rows_total !== out.listTotal) {
          out.want = true; // rows changed since page 1: page 1 again now
        }
      }
    ).then(function () {
      // The reader asked for these rows: when the keyboard was on «Цааш» (or lost), it goes to the first new row,
      // and «1–N / нийт M» is said (the button may be gone: the last page).
      const active = document.activeElement;
      const button = $('out-more');
      const followed = !active || active === document.body || active === button;
      safe(renderOutcomes);
      if (firstNew >= 0 && followed) {
        const row = $('out-rows').querySelector('tr[data-i="' + firstNew + '"] .row-open');
        if (row) {
          focusNode(row);
        }
        announce($('out-count').textContent);
      }
      safe(panelTick);
    });
    safe(renderOutcomes); // «Цааш» says it is loading
  }

  /* Leg ids of the rows of an outcomes answer, for grouping the markers. */
  function takeLegs(body) {
    if (!body || typeof body !== 'object' || !Array.isArray(body.rows)) {
      throw new Error('legs: not the expected answer'); // a failure (asked again later), never "no legs"
    }
    const map = panels.legs.map;
    panels.legs.recent = { feed: body.feed, rows: body.rows };
    if (!positionsOn) safe(refreshFocusedPosition);
    if (map.size > 5000) {
      map.clear();
    }
    let changed = false;
    for (const row of body.rows) {
      if (!row || (row.side !== 'BUY' && row.side !== 'SELL') || !isNum(row.signal_time)) {
        continue;
      }
      const key = row.side + '|' + row.signal_time;
      const leg = typeof row.leg_id === 'string' && row.leg_id !== '' && row.leg_id.length <= 64 ? row.leg_id : null;
      if (map.get(key) !== leg) {
        map.set(key, leg);
        changed = true;
      }
    }
    panels.legs.at = Date.now();
    panels.legs.fail = 0;
    if (changed) {
      safe(updateMarkers);
    }
  }

  /*
   * What the journal's rows (panels.legs.recent) say about one signal, by its side and time: its own row (`own`), and how
   * many earlier announced signals are still open in the simulation, of its side (`same`) and of the other (`opposite`).
   * Only rows of this page's feed; one still waiting to enter, an uncertain one, a late and a replayed one are no open
   * position. null: no rows of this feed. The card and the browser notice both count here.
   */
  function journalAbout(recent, side, time) {
    if (!recent || rowFeedProblem({}, recent.feed)) {
      return null;
    }
    const found = { own: null, same: 0, opposite: 0 };
    for (const row of recent.rows) {
      if (!row || (row.side !== 'BUY' && row.side !== 'SELL') || rowFeedProblem(row, recent.feed)) {
        continue;
      }
      if (row.side === side && row.signal_time === time) {
        found.own = row;
      } else if (row.origin === 'live' && row.signal_time < time && row.outcome && row.outcome.state === 'open') {
        found[row.side === side ? 'same' : 'opposite'] += 1;
      }
    }
    return found;
  }

  /*
   * The same for a signal the page shows, with what those rows are worth now. open: the counts, or null when there are no
   * rows, or only ones from before the signal's candle closed and the newest request failed. fresh: they are from after
   * that close; the journal writes the signal's own row and works the open outcomes out again in one step, so without
   * that row the outcomes are still the ones from before. at: when the rows came (the server's clock).
   */
  function signalJournal(row) {
    const job = panels.legs;
    const found = journalAbout(job.recent, row.side, row.time);
    const after = isNum(job.okServer) && job.okServer >= row.time;
    return {
      own: found ? found.own : null,
      open: found && (after || !job.error) ? found : null,
      failed: Boolean(job.error),
      fresh: Boolean(found && found.own) && after && !job.error && !state.lost,
      at: job.okServer,
    };
  }

  /*
   * Which panels are asked for follows the screen on show (the router, screens.current): the history's
   * outcomes while «Дохионы түүх» shows, the grades while «Судалгаа» shows. The swing view, the news,
   * the marker legs, the backtest (the rules tile on «Шууд самбар») and both streams run on every screen.
   */
  function wantsOutcomes() {
    return screenShown('history');
  }

  function wantsGrades() {
    return screenShown('research');
  }

  function panelTick() {
    if (state.leaving || document.visibilityState === 'hidden') {
      return; // nobody looks: asked again when the page shows
    }
    if (!state.snap && snapshotJob.fails === 0) {
      return; // the first /api/state is on its way (it brings the display zone); after a failure the panels go on alone
    }
    noteCandle();
    const out = panels.out;
    const key = outKey();
    const outShown = wantsOutcomes();
    if (outShown && panelDue(panels.paper, PANEL_EVERY_MS.paper)) {
      loadPaperHistory();
    }
    // A new choice is asked for at once, also while an older request is on its way (its answer is
    // then dropped: runPanelJob's sequence number). A refresh asks for page 1 only (takeOutPage joins it
    // with the rows loaded with «Цааш»).
    if (outShown && (out.key !== key || (!out.busy && (out.want || panelDue(out, PANEL_EVERY_MS.outcomes))))) {
      out.want = false;
      out.key = key;
      const period = panels.period;
      const side = panels.side;
      const origin = panels.origin;
      runPanelJob(out, outcomesUrl(period, side, origin) + '&limit=' + OUT_PAGE, function (body) {
        const page = outcomesPage(body, OUT_PAGE, true);
        if (period === panels.period && side === panels.side && origin === panels.origin) {
          takeOutPage(page);
        }
      }).then(function () {
        safe(renderOutcomes); // the answer, or the error line
      });
    }
    // «Нэмэлт хэмжүүр»: the record of the same period and side (every origin apart), refused when it is another feed's,
    // so it is asked for once the feed is known.
    const rec = panels.outRecord;
    const recKey = panels.period + '|' + panels.side;
    if (outShown && state.source.name && (rec.key !== recKey || (!rec.busy && panelDue(rec, PANEL_EVERY_MS.outRecord)))) {
      rec.key = recKey;
      const period = panels.period;
      const side = panels.side;
      runPanelJob(rec, recordUrl(period, side), function (body) {
        const answer = recordAnswer(body, period, side);
        if (period === panels.period && side === panels.side) {
          rec.data = answer;
        }
      }).then(function () {
        safe(renderOutRecord);
      });
    }
    // The markers' leg ids: every sent signal of 7 days in one answer (the history's pages hold 50 rows only).
    // This job and the three below never show the extra measures, so they ask without them (realistic=false): only
    // «Дохионы түүх» gets the block and each row's own.
    const legs = panels.legs;
    if (panelDue(legs, PANEL_EVERY_MS.legs)) {
      runPanelJob(legs, outcomesUrl('7d', 'all', 'all') + NO_REALISTIC, takeLegs).then(function () {
        safe(renderCard); // what the rows say about its signal, or that they could not be had
      });
    }
    pollPositionStudy();
    pollRangeCone();
    pollWeek();
    pollVolCone();
    pollDayCone();
    pollNowCone();
    // «Шууд самбар»: the three newest announced signals and today's count, asked for on every screen
    // (small answers: limit) so the screen is current the moment it shows.
    const recent = panels.recent;
    if (panelDue(recent, PANEL_EVERY_MS.recent)) {
      runPanelJob(recent, outcomesUrl('all', 'all', 'announced') + '&limit=' + RECENT_ROWS + NO_REALISTIC, function (body) {
        recent.data = outcomesAnswer(body, 'recent');
      }).then(function () {
        safe(renderRecent); // the answer, or the error line
      });
    }
    const today = panels.today;
    if (panelDue(today, PANEL_EVERY_MS.today)) {
      runPanelJob(today, outcomesUrl('today', 'all', 'announced') + '&limit=' + TODAY_LIMIT + NO_REALISTIC, function (body) {
        today.data = outcomesAnswer(body, 'today');
      }).then(function () {
        safe(renderToday);
      });
    }
    const swing = panels.swing;
    const card = state.tick && state.tick.card;
    const signalKey = card && card.kind === 'signal' ? card.side + '|' + card.time : '';
    if (!swing.busy && (swing.signalKey !== signalKey || panelDue(swing, PANEL_EVERY_MS.swing))) {
      swing.signalKey = signalKey; // the agreement belongs to the signal on the card
      runPanelJob(swing, '/api/swing', function (body) {
        if (!body || typeof body !== 'object' || typeof body.available !== 'boolean') {
          throw new Error('swing: not the expected answer');
        }
        swing.data = body;
        safe(syncSwingLines);
      }).then(function () {
        safe(renderSwing); // the answer, or the error line
      });
    }
    const news = panels.news;
    const snapKey = newsSnapKey();
    if (news.snapKey !== null && snapKey !== news.snapKey) {
      news.want = true; // a window began or ended, the next event or the calendar state changed
    }
    news.snapKey = snapKey;
    if (!news.busy && (news.want || panelDue(news, NEWS_EVERY_MS))) {
      news.want = false;
      runPanelJob(news, '/api/news', takeNews).then(function () {
        renderNewsAll(); // the answer, or the error line
      });
    }
    // «Ажиглалт: E1» on «Судалгаа»: all time, announced signals only (its "shadow" covers every row; one row is
    // the smallest page).
    const e1 = panels.e1;
    if (wantsGrades() && panelDue(e1, PANEL_EVERY_MS.e1)) {
      runPanelJob(e1, outcomesUrl('all', 'all', 'announced') + '&limit=1' + NO_REALISTIC, function (body) {
        const answer = outcomesAnswer(body, 'e1');
        const shadow = answer.shadow && typeof answer.shadow === 'object' ? answer.shadow : null;
        if (!shadow || !shadow.e1 || typeof shadow.e1 !== 'object') {
          throw new Error('e1: not the expected answer');
        }
        e1.data = shadow.e1;
      }).then(function () {
        safe(renderShadow); // the answer, or the error line
      });
    }
    // «Дохионы чанар» on «Судалгаа»: S1 beside C0, as the server computed it (shape-checked in takeQuality).
    const quality = panels.quality;
    if (wantsGrades() && panelDue(quality, PANEL_EVERY_MS.quality)) {
      runPanelJob(quality, QUALITY_URL, takeQuality).then(function () {
        safe(renderQuality); // the answer, or the error line
      });
    }
    const grades = panels.grades;
    if (wantsGrades() && panelDue(grades, PANEL_EVERY_MS.grades)) {
      runPanelJob(grades, '/api/stats', takeGrades).then(function () {
        safe(renderGrades); // the answer, or the error line
      });
    }
    const bt = panels.bt;
    if (panelDue(bt, PANEL_EVERY_MS.backtest) && (bt.at === 0 || Date.now() - bt.at >= PANEL_EVERY_MS.backtest || bt.data === null || bt.error)) {
      runPanelJob(bt, '/api/backtest', function (body) {
        if (!body || typeof body !== 'object' || typeof body.available !== 'boolean') {
          throw new Error('backtest: not the expected answer');
        }
        bt.data = body;
      }).then(function () {
        safe(renderBacktest);
        safe(renderRules);
      });
    }
    // «Таамаг» while «Шууд самбар» shows; «Таамгийн бүртгэл» and the level-hit record beside it while «Судалгаа» shows.
    // Each answer is refused when it is another feed's, so they are asked for once the feed is known.
    const ledgerNow = panels.ledgerNow;
    if (screenShown('live') && state.source.name && panelDue(ledgerNow, PANEL_EVERY_MS.ledgerNow)) {
      runPanelJob(ledgerNow, LEDGER_LATEST_URL, takeLedgerLatest).then(function () {
        safe(renderPredict); // the answer, or the error line
      });
    }
    const ledger = panels.ledger;
    if (wantsGrades() && state.source.name && panelDue(ledger, PANEL_EVERY_MS.ledger)) {
      runPanelJob(ledger, LEDGER_URL, takeLedger).then(function () {
        safe(renderLedger);
      });
    }
    const levelrec = panels.levelrec;
    if (wantsGrades() && state.source.name && panelDue(levelrec, PANEL_EVERY_MS.levelrec)) {
      runPanelJob(levelrec, LEVELREC_URL, takeLevelRecord).then(function () {
        safe(renderLedgerLevel);
      });
    }
    // «Зах зээлийн шинжилгээ» while «Шууд самбар» shows: every 60 s, after each M15 close, at once for another window.
    safe(tickAnalysis);
  }

  // ----- «Ботын симуляц» (read-only, every page carries the same feed-wide counts)

  const PAPER_RESULTS = {
    tp: ['TP-д хүрсэн', 'tag-up'],
    sl: ['SL-д хүрсэн', 'tag-down'],
    open: ['Нээлттэй', 'tag-info'],
    uncertain: ['Тодорхойгүй', 'tag-warn'],
    other: ['Бусад', 'tag-neutral'],
  };

  function paperAnswer(body) {
    const s = body && body.stats;
    const valid = s && ['total', 'tp', 'sl', 'scored', 'open', 'other', 'uncertain'].every(function (key) {
      return Number.isSafeInteger(s[key]) && s[key] >= 0;
    }) && s.scored === s.tp + s.sl && s.total === s.scored + s.open + s.other + s.uncertain &&
      s.accuracy === (s.scored ? s.tp / s.scored : null) &&
      typeof body.source === 'string' && typeof body.symbol === 'string' &&
      (body.next_before === null || (typeof body.next_before === 'string' && CURSOR_RE.test(body.next_before))) &&
      Array.isArray(body.rows) && body.rows.length <= s.total && body.rows.every(function (r) {
        return r && pick(PAPER_RESULTS, r.result) && (r.side === 'BUY' || r.side === 'SELL') &&
          ENTRY_INTERVALS.includes(r.timeframe) && isNum(r.fill_time) && isNum(r.fill_price) &&
          isNum(r.stop_loss) && isNum(r.take_profit) &&
          (!(r.result === 'tp' || r.result === 'sl') || (isNum(r.exit_price) && isNum(r.exit_time) && r.exit_time >= r.fill_time));
      });
    if (!valid) throw new Error('paper-history: invalid page');
    return body;
  }

  async function loadPaperHistory(direction = 0) {
    const job = panels.paper;
    if (job.busy || state.leaving) return;
    const trail = job.cursors.slice();
    if (direction > 0 && job.data && job.data.next_before) trail.push(job.data.next_before);
    if (direction < 0) trail.pop();
    const before = trail[trail.length - 1];
    const url = '/api/paper-history?limit=20' + (before ? '&before=' + encodeURIComponent(before) : '');
    const ok = await runPanelJob(job, url, function (body) {
      job.data = paperAnswer(body);
      job.cursors = trail;
    });
    safe(renderPaperHistory);
    if (ok && direction && $('paper-wrap')) $('paper-wrap').scrollTop = 0;
  }

  function paperRow(row) {
    const tr = el('tr');
    const result = pick(PAPER_RESULTS, row.result);
    tr.append(
      cell('time', fmtDateTime(row.fill_time)), cell('', row.timeframe), cell('', sideWord(row.side)),
      cell('', el('span', 'tag ' + result[1], result[0])),
      cell('num', fmtPrice(row.fill_price)), cell('num', fmtPrice(row.take_profit)), cell('num', fmtPrice(row.stop_loss)),
      cell('num', fmtPrice(row.exit_price)), cell('time', isNum(row.exit_time) ? fmtDateTime(row.exit_time) : DASH)
    );
    return tr;
  }

  function renderPaperHistory() {
    const job = panels.paper;
    const data = job.data;
    const status = $('paper-status');
    if (!data && !job.error) return;
    show(status, !!job.error);
    if (job.error) {
      const errorLine = data ? staleNode : panelErrorNode;
      status.replaceChildren(errorLine(job, 'Ботын оролтуудыг ачаалж чадсангүй.'));
    }
    if (!data) return;
    const s = data.stats;
    setText($('paper-feed'), feedWords({}, data) + ' · Бүх хугацаа · ' + tzText());
    setText($('paper-rate'), fmtPct(s.accuracy));
    setText($('paper-sample'), s.scored ? 'TP ' + fmtCount(s.tp) + ' / ' + fmtCount(s.scored) : 'Үр дүн хүлээж байна');
    for (const key of ['total', 'tp', 'sl', 'open']) setText($('paper-' + key), fmtCount(s[key]));
    setText($('paper-unscored'), fmtCount(s.other + s.uncertain));
    show($('paper-skipped'), s.other + s.uncertain > 0);
    show($('paper-body'), true);
    show($('paper-empty'), s.total === 0);
    show($('paper-wrap'), data.rows.length > 0);
    $('paper-rows').replaceChildren(...data.rows.map(paperRow));
    const older = !!data.next_before;
    const depth = job.cursors.length;
    show($('paper-pager'), depth > 0 || older);
    setText($('paper-page'), 'Хуудас ' + (depth + 1));
    $('paper-newer').disabled = depth === 0;
    $('paper-older').disabled = !older;
  }

  // ----- «Дохионы үр дүн»

  const OUT_COUNTS = [
    ['total', 'Нийт'],
    ['pending_entry', 'Орохыг хүлээж буй'],
    ['no_entry', 'Оролтгүй дууссан'],
    ['open', 'Нээлттэй'],
    ['win', 'Ашигтай'],
    ['loss', 'Алдагдалтай'],
    ['breakeven', 'Тэнцсэн'],
    ['uncertain', 'Тодорхойгүй'],
  ];
  const OUT_COUNTS_WORDS = Object.fromEntries(OUT_COUNTS); // {key: word}
  const OUT_STATE = {
    pending_entry: ['Орохыг хүлээж буй', 'tag-neutral'],
    no_entry: ['Оролтгүй дууссан', 'tag-neutral'],
    open: ['Нээлттэй', 'tag-warn'],
    win: ['Ашигтай', 'tag-up'],
    loss: ['Алдагдалтай', 'tag-down'],
    breakeven: ['Тэнцсэн', 'tag-neutral'],
    uncertain: ['Тодорхойгүй', 'tag-warn'],
  };
  const EXIT_WORDS = { tp: 'TP', sl: 'SL', time: '24 цаг өнгөрсөн' };
  // The row's origin as a small badge: [word, tag class, explanation].
  const ORIGIN_BADGES = {
    live: ['Зарласан', 'tag-info', 'Сервер ажиллаж байхад шийдэж, хүчинтэй хугацаанд нь зарласан (хуудас, хөтчийн мэдэгдэл, и-мэйл).'],
    late: ['Хоцорсон', 'tag-warn', 'Сервер шийдэх үед хүчинтэй хугацаа нь аль хэдийн дууссан: зарлаагүй.'],
    replay: ['Дахин тооцсон', 'tag-neutral', 'Сервер асах үед түүхээс дахин тооцсон: энэ удаа зарлаагүй, өмнөх ажиллалтад зарлагдсан байж магадгүй.'],
  };
  const ORIGIN_NAMES = { live: 'зарласан', late: 'хоцорсон', replay: 'дахин тооцсон' };

  function originNode(origin) {
    const badge = pick(ORIGIN_BADGES, origin);
    if (!badge) {
      return el('span', 'dim', DASH);
    }
    const tag = el('span', 'tag ' + badge[1], badge[0]);
    tag.title = badge[2];
    return tag;
  }

  /* Which origins the counts include, in words. */
  function originsText(data) {
    const list = Array.isArray(data.origins) ? data.origins.filter(function (o) { return pick(ORIGIN_NAMES, o); }) : [];
    if (!list.length) {
      return 'гарал тодорхойгүй';
    }
    if (data.origin === 'announced' && list.length === 1 && list[0] === 'live') {
      return 'зөвхөн зарласан дохио';
    }
    return 'гарал: ' + list.map(function (o) { return ORIGIN_NAMES[o]; }).join(', ');
  }
  const PERIOD_WORDS = { today: 'Өнөөдөр', '7d': 'Сүүлийн 7 хоног', '30d': 'Сүүлийн 30 хоног', all: 'Бүх хугацаа' };

  // Why an outcome is uncertain (core/simulate.py); only no_fine_data, fine_incomplete and
  // missing_candles are tried again (journal.RETRY_REASONS), the other two stay as they are.
  const UNCERTAIN_WHY = {
    no_fine_data: 'Нэг M15 лаанд хоёр үйл явдал давхцсан, M1 лаа хараахан алга. Дараа дахин шалгана.',
    fine_incomplete: 'Нэг M15 лаанд хоёр үйл явдал давхцсан, M1 лаа 15 минутыг бүрэн хамраагүй. Дараа дахин шалгана.',
    missing_candles: '15 минутын лаа дутсан (арилжаа нээлттэй үед, эсвэл орох хугацаанд). Дараа дахин шалгана.',
    fine_tie: 'Нэг M1 лаанд ч хоёр үйл явдал давхцсан тул аль нь түрүүлснийг мэдэх боломжгүй. Тодорхойгүй хэвээр үлдэнэ.',
    fine_mismatch: 'M1 лаа M15 лаатай таарахгүй байна. Тодорхойгүй хэвээр үлдэнэ.',
  };

  function outStateNode(outcome) {
    const word = pick(OUT_STATE, outcome.state);
    const tag = el('span', 'tag ' + (word ? word[1] : 'tag-neutral'), word ? word[0] : DASH);
    if (outcome.resolved_by === 'M1') {
      tag.title = 'Нэг M15 лаанд хоёр үйл явдал давхцсаныг M1 лаагаар шийдсэн';
      tag.textContent = tag.textContent + ' · M1';
    } else if (outcome.state === 'uncertain') {
      tag.title = pick(UNCERTAIN_WHY, outcome.uncertain_reason) || 'Лаагаар үр дүнг шийдэж чадаагүй.';
    }
    return tag;
  }

  function exitText(outcome, now) {
    const reason = pick(EXIT_WORDS, outcome.exit_reason);
    if (!reason || !isNum(outcome.exit_price)) {
      return DASH;
    }
    return reason + ' ' + fmtPrice(outcome.exit_price) + (isNum(outcome.exit_time) ? ' · ' + fmtStamp(outcome.exit_time, now) : '');
  }

  function referenceNode(reference, now) {
    if (!reference || (reference.kind !== 'tp' && reference.kind !== 'sl')) {
      return el('span', 'dim', DASH);
    }
    // Neutral on purpose: a reference touch is not a result of the simulation.
    return el(
      'span',
      'tag tag-neutral',
      (reference.kind === 'tp' ? 'TP-д хүрсэн' : 'SL-д хүрсэн') + (isNum(reference.time) ? ' · ' + fmtStamp(reference.time, now) : '')
    );
  }

  function swingFlagsText(swing) {
    if (!swing || typeof swing !== 'object') {
      return DASH;
    }
    const word = function (value) {
      return value === true ? 'тийм' : value === false ? 'үгүй' : DASH;
    };
    return 'F1 ' + word(swing.f1) + ' · F2 ' + word(swing.f2);
  }

  const SIDE_KEYS = ['total', 'n_closed', 'pending_entry', 'no_entry', 'open', 'win', 'loss', 'breakeven', 'uncertain'];
  // The states a side line names as «бусад» (not won, lost or even), in the words of OUT_COUNTS.
  const SIDE_REST = ['open', 'pending_entry', 'no_entry', 'uncertain'];

  /*
   * stats_by_origin_side (2026-12-16): {origin: {BUY: stats, SELL: stats}}. Returns {by} when it is whole and adds up
   * (BUY + SELL = the origin's counts; the side a filter leaves out counts 0), {bad: true} when it is there but not
   * (the cards say so), or null from a server older than the field (the cards as before).
   */
  function sideStats(data) {
    const by = data && data.stats_by_origin_side;
    if (by === undefined || by === null) {
      return null;
    }
    const whole = data.stats_by_origin;
    const ok = typeof by === 'object' && STAT_ORIGINS.every(function (origin) {
      const pair = by[origin];
      return pair && typeof pair === 'object' && statsShape(pair.BUY) && statsShape(pair.SELL) && whole && whole[origin] &&
        SIDE_KEYS.every(function (key) { return pair.BUY[key] + pair.SELL[key] === whole[origin][key]; }) &&
        (data.side !== 'BUY' || pair.SELL.total === 0) && (data.side !== 'SELL' || pair.BUY.total === 0);
    });
    return ok ? { by: by } : { bad: true };
  }

  /* «label number» kept on one line: a side line breaks only between its parts. */
  function sidePair(label, value, cls) {
    const pair = el('span', 'side-pair');
    pair.append(label + ' ', el('strong', cls, value));
    return pair;
  }

  /*
   * «BUY 55 дохио: ашигтай 20 · алдагдалтай 32 · бусад 3 (нээлттэй 2, орохыг хүлээж буй 1) · win rate 38.5% (n = 52)»
   * (the owner's request, 2026-12-16): the parts add up to the total, and the rate carries its n.
   */
  function sideLine(side, stats) {
    const line = el('div', 'origin-card-side');
    line.setAttribute('data-side', side);
    const label = el('strong', side === 'BUY' ? 'tone-up' : 'tone-down', side);
    if (stats.total === 0) {
      line.append(label, ': дохио алга');
      return line;
    }
    line.append(label, ' ' + countOf(stats.total) + ' дохио: ');
    const parts = [sidePair('ашигтай', countOf(stats.win), 'tone-up'), sidePair('алдагдалтай', countOf(stats.loss), 'tone-down')];
    if (stats.breakeven > 0) {
      parts.push(sidePair('тэнцсэн', countOf(stats.breakeven), null));
    }
    const rest = SIDE_REST.filter(function (key) { return stats[key] > 0; });
    if (rest.length) {
      const words = rest.map(function (key) {
        return pick(OUT_COUNTS_WORDS, key).toLowerCase() + ' ' + countOf(stats[key]);
      });
      const others = el('span');
      others.append(sidePair('бусад', countOf(rest.reduce(function (sum, key) { return sum + stats[key]; }, 0)), null),
        ' (' + words.join(', ') + ')');
      parts.push(others);
    }
    const rate = el('span');
    rate.append(sidePair('win rate', fmtPct(stats.win_rate), null), ' (n = ' + countOf(stats.n_closed) + ')');
    parts.push(rate);
    parts.forEach(function (part, index) {
      line.append(index ? ' · ' : '', part);
    });
    return line;
  }

  /* One origin's counts: the win rate, the average net R and the no-entry share, each with its n; never blended. */
  function originCard(origin, stats, sides, shown) {
    const card = el('div', 'origin-card');
    card.setAttribute('data-origin', origin);
    const head = el('div', 'origin-card-head');
    head.append(originNode(origin), el('span', 'origin-card-total', countOf(stats.total) + ' дохио'));
    const closed = countOf(stats.n_closed);
    const rate = el('div', 'origin-card-line');
    rate.append('Win rate ', el('strong', null, fmtPct(stats.win_rate)), ' (n = ' + closed + ' хаагдсан)');
    const tone = toneOf(stats.avg_net_r);
    const avg = el('div', 'origin-card-line');
    avg.append('Дундаж цэвэр R ', el('strong', 'tone-' + (tone === 'zero' ? 'muted' : tone), fmtR(stats.avg_net_r)), ' (n = ' + closed + ')');
    const share = el('div', 'origin-card-line');
    share.append('Оролтгүй дууссан ', el('strong', null, fmtPct(stats.no_entry_share)));
    const counts = el(
      'div',
      'origin-card-counts',
      OUT_COUNTS.slice(1).map(function (item) { return item[1] + ' ' + countOf(stats[item[0]]); }).join(' · ')
    );
    card.append(head, rate, avg, share);
    // The same origin split by side: how many of its BUY and of its SELL won and lost (the filter's sides only).
    if (sides) {
      for (const side of ['BUY', 'SELL']) {
        if (shown.includes(side)) {
          card.append(sideLine(side, sides[side]));
        }
      }
    }
    card.append(counts);
    return card;
  }

  /*
   * The counts of «Дохионы түүх»: always the server's, over every row of the filter whatever page is drawn (stats,
   * stats_by_origin), never worked out from the rows on screen. «Зарласан» and «Дахин тооцсон» (and «Хоцорсон»
   * when there are any) each have their own card: one blended win rate is never shown.
   */
  function outStatsNodes(data, now) {
    const stats = data.stats;
    const by = data.stats_by_origin;
    const split = sideStats(data);
    const sides = split && split.by ? split.by : null;
    const shown = data.side === 'BUY' || data.side === 'SELL' ? [data.side] : ['BUY', 'SELL'];
    const announced = data.origin === 'announced';
    const nodes = [];
    const total = el('div', 'out-total');
    total.append(el('strong', 'out-total-value', countOf(stats.total)), ' дохио энэ шүүлтүүрт · доорх тоо бүх хуудсыг хамарна');
    nodes.push(total, el('h3', 'label', 'Бүх дохиог авбал (давхацсан позиц орсон)'));
    const cards = el('div', 'origin-cards');
    if (announced) {
      cards.appendChild(originCard('live', stats, sides && sides.live, shown)); // the announced signals only
    } else {
      for (const origin of ['live', 'replay', 'late']) {
        if (origin !== 'late' || by.late.total > 0) {
          cards.appendChild(originCard(origin, by[origin], sides && sides[origin], shown));
        }
      }
    }
    nodes.push(cards);
    if (split && split.bad) {
      nodes.push(el('div', 'panel-note', 'BUY / SELL задаргааг серверийн хариунаас уншиж чадсангүй: хэлбэр нь таарахгүй байна.'));
    }
    if (announced) {
      nodes.push(
        el(
          'div',
          'panel-note',
          'Энд тоологдоогүй: дахин тооцсон ' + countOf(by.replay.total) + ', хоцорсон ' + countOf(by.late.total) +
            ' дохио («Бүх гарал»-аар тус тусад нь харна).'
        )
      );
    } else {
      const sum = by.live.total + by.late.total + by.replay.total;
      nodes.push(
        el(
          'div',
          'panel-note',
          'Гарал бүрийг тусад нь тоолсон: нэг нийлбэр win rate гаргахгүй.' + (by.late.total === 0 ? ' Хоцорсон дохио алга.' : '') +
            (sum !== stats.total
              ? ' Гарал нь тодорхойгүй ' + fmtCount(Math.max(0, stats.total - sum)) + ' мөр нийт тоонд орсон, гарлын тоонд ороогүй.'
              : '')
        )
      );
    }
    const period = data.period && typeof data.period === 'object' ? data.period : {};
    let span = pick(PERIOD_WORDS, period.name) || DASH;
    if (isNum(period.start) && isNum(period.end)) {
      // The end of today, 7 and 30 days is the moment of the answer: "now".
      const end = isNum(now) && Math.abs(period.end - now) < 300 ? 'одоо' : fmtStamp(period.end, now);
      span += ': ' + fmtStamp(period.start, now) + ' – ' + end + ' (' + zoneName() + ')';
    }
    const sideWords = data.side === 'BUY' ? 'зөвхөн BUY' : data.side === 'SELL' ? 'зөвхөн SELL' : 'BUY ба SELL';
    nodes.push(
      el(
        'div',
        'panel-note',
        span + ' · ' + sideWords + ' · ' + originsText(data) +
          ' · хаагдсан = ашигтай + алдагдалтай + тэнцсэн; win rate, дундаж R нь зөвхөн тэдгээр дээр; эдгээр картад 95% интервал тооцоогүй (дундаж цэвэр R-ийнхийг доорх «Нэмэлт хэмжүүр»-ээс харна): n цөөн бол хувь азаар их хэлбэлзэнэ'
      )
    );
    return nodes;
  }

  /* One row of the table; its time is the button that opens the row's dialog (the whole row answers a click too). */
  function outRowNode(row, i, now) {
    const outcome = row.outcome && typeof row.outcome === 'object' ? row.outcome : {};
    const tr = el('tr');
    tr.setAttribute('data-i', String(i));
    tr.setAttribute('data-id', row.id);
    tr.title = 'Дохионы дэлгэрэнгүйг нээх';
    const open = el('button', 'row-open', fmtStamp(row.signal_time, now));
    open.type = 'button';
    open.setAttribute(
      'aria-label',
      fmtDateTime(row.signal_time) + ' ' + (row.side === 'BUY' || row.side === 'SELL' ? row.side + ' ' : '') + 'дохионы дэлгэрэнгүйг нээх'
    );
    const tone = toneOf(outcome.net_r);
    const net = el('span', 'tone-' + (tone === 'zero' ? 'muted' : tone), fmtR(outcome.net_r));
    tr.append(
      cell('time', open),
      cell('', sideWord(row.side)),
      cell('', outStateNode(outcome)),
      cell('num', fmtPrice(row.zone_low) + EN_DASH + fmtPrice(row.zone_high)),
      cell('num', fmtPrice(outcome.fill_price)),
      cell('', exitText(outcome, now)),
      cell('num', net),
      cell('', referenceNode(row.reference, now)),
      cell('', swingFlagsText(row.swing)),
      cell('', originNode(row.origin)),
      gradeCell(row)
    );
    return tr;
  }

  /* The line between page 1 (refreshed every minute) and the rows loaded with «Цааш» (as they came then). */
  function outDividerNode(out, now) {
    const tr = el('tr', 'out-divider');
    const td = el(
      'td',
      null,
      'Доорх мөрүүдийг «Цааш»-аар ' + (isNum(out.loadedAt) ? fmtStamp(out.loadedAt, now) + '-д ' : '') +
        'ачаалсан, минут тутам шинэчлэгдэхгүй.'
    );
    td.colSpan = 11;
    tr.appendChild(td);
    return tr;
  }

  function renderOutcomes() {
    const out = panels.out;
    const more = panels.outMore;
    const data = out.data;
    const now = estimatedNow();
    const key = JSON.stringify([
      data, out.rows, out.cursor, out.extra, out.loadedAt, out.note, out.error, out.okServer, more.busy, more.error,
      state.offset, now === null ? '' : dayIndex(now),
    ]);
    if (key === out.viewKey) {
      return;
    }
    out.viewKey = key;
    show($('out-sim'), Boolean(data) && data.label === 'simulation');
    const cost = data && data.cost && typeof data.cost === 'object' ? data.cost : null;
    setText(
      $('out-cost'),
      cost && isNum(cost.usd)
        ? (typeof cost.label === 'string' ? cost.label : 'зардал') + ' ' + cost.usd.toFixed(2) + ' USD/oz'
        : ''
    );
    const host = $('out-stats');
    const status = $('out-status');
    const panel = $('outcomes');
    if (panel) {
      panel.classList.toggle('is-stale', Boolean(data && out.error));
    }
    if (!data) {
      // The first answer for this choice: loading, or why it could not be had (not the same words, never «Хоосон»).
      host.replaceChildren(out.error ? panelErrorNode(out, 'Дохионы үр дүнг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      status.replaceChildren();
      show(status, false);
      $('out-rows').replaceChildren();
      show($('out-wrap'), false);
      show($('out-pager'), false);
      show($('out-empty'), false);
      show($('out-real-box'), false);
      return;
    }
    // An answer is on screen: a failed refresh keeps it, marked «Хуучирсан» with the last success and a retry.
    const notes = [];
    if (out.error) {
      notes.push(staleNode(out, 'Дохионы үр дүнг шинэчилж чадсангүй; доорх тоо, мөр нь өмнөх хариу.'));
    }
    if (out.note) {
      notes.push(el('div', 'panel-note out-note', out.note));
    }
    status.replaceChildren.apply(status, notes);
    show(status, notes.length > 0);
    host.replaceChildren.apply(host, outStatsNodes(data, now));
    // «Илүү бодит нөхцөлөөр тооцвол»: the same answer's extra measures, under the help (hidden from an older server).
    safe(function () {
      renderRealistic(data);
    });

    const rows = out.rows || [];
    const body = $('out-rows');
    const active = document.activeElement;
    const focusedTr = active && active.closest && body.contains && body.contains(active) ? active.closest('tr[data-id]') : null;
    const focusedId = focusedTr ? focusedTr.getAttribute('data-id') : null;
    const fromPage = data.rows.length; // the first rows are the newest page 1
    const list = [];
    rows.forEach(function (row, i) {
      if (out.extra && i === fromPage && i > 0) {
        list.push(outDividerNode(out, now));
      }
      list.push(outRowNode(row, i, now));
    });
    body.replaceChildren.apply(body, list);
    if (focusedId !== null) {
      // The keyboard stays on the same signal's row after a refresh drew the table again.
      for (const tr of body.querySelectorAll('tr[data-id]')) {
        const button = tr.getAttribute('data-id') === focusedId ? tr.querySelector('.row-open') : null;
        if (button) {
          try {
            button.focus({ preventScroll: true });
          } catch (error) {
            button.focus();
          }
          break;
        }
      }
    }
    show($('out-wrap'), rows.length > 0);

    // «1–50 / нийт N» and «Цааш» (the next 50 under these; the counts above never change with the page).
    const canMore = rows.length > 0 && typeof out.cursor === 'string';
    setText($('out-count'), rows.length ? '1' + EN_DASH + fmtCount(rows.length) + ' / нийт ' + fmtCount(data.rows_total) : '');
    const moreButton = $('out-more');
    if (moreButton) {
      // Not disabled while loading (a disabled button drops the keyboard focus): aria-disabled, and loadMore waits.
      moreButton.setAttribute('aria-disabled', more.busy ? 'true' : 'false');
      setText(moreButton, more.busy ? 'Ачаалж байна…' : more.error ? 'Дахин оролдох' : 'Цааш');
      moreButton.title = 'Дараагийн ' + OUT_PAGE + ' мөр';
      show(moreButton, canMore);
    }
    const moreMessage = $('out-more-msg');
    if (moreMessage) {
      moreMessage.className = more.error && canMore ? 'result is-bad' : 'result';
      setText(moreMessage, more.error && canMore ? 'Дараагийн ' + OUT_PAGE + ' мөрийг авч чадсангүй. ' + panelErrorText(more.error) : '');
    }
    show($('out-pager'), rows.length > 0);

    // «Хоосон» only after a successful answer with no rows, with a way out of the filter.
    const widest = data.period && data.period.name === 'all' && data.side === 'all' && data.origin === 'all';
    setText(
      $('out-empty-text'),
      'Хоосон: ' +
        (data.origin === 'announced'
          ? 'энэ шүүлтүүрт зарласан дохио алга. «Бүх гарал»-ыг сонговол хоцорсон, дахин тооцсон дохио ч харагдана.'
          : widest
            ? 'журналд дохио хараахан алга.'
            : 'энэ шүүлтүүрт дохио алга.')
    );
    show($('out-reset'), !widest);
    show($('out-empty'), rows.length === 0);

    if (outDialog.row && feedKey(outDialog.feed) === feedKey(data.feed)) {
      // The dialog shows the newest answer's copy of its row (an open trade may have closed meanwhile); only from the
      // same feed (another feed's row with the same id is another signal). renderOutDialog redraws only on a change.
      const fresh = rows.find(function (row) { return row.id === outDialog.row.id; });
      if (fresh && fresh !== outDialog.row) {
        outDialog.row = fresh;
        safe(renderOutDialog);
      }
    }
    safe(markFocusedRows);
  }

  // ----- «Нэмэлт хэмжүүр» (GET /api/outcomes/record): per origin, apart, under the cards

  /*
   * The extra measures of the period and side on show (backend/app/core/outcome_record.py; docs/WEB.md "The extra
   * measures"): the break-even win rate, the mean net R with an approximate UTC-day block-bootstrap 95% interval (only
   * from method.min_days days), the runs known at each decision and the one-position-at-a-time result, each origin
   * apart and never blended. The page computes no statistic: it formats what the server sent, once every block adds
   * up with its own n (recordAnswer). Words carry every meaning, never a colour alone.
   */
  const RECORD_BE_REASONS = [null, 'no_closed', 'no_win', 'no_loss'];
  const RECORD_MEAN_REASONS = [null, 'no_closed', 'too_few_days'];
  const RECORD_POSITIONS = ['above', 'below', 'equal', null];
  const RECORD_SIDE_WORDS = { above: 'дээш', below: 'доош', equal: 'тэнцүү' };
  // The taken row that still holds the one slot (outcome_record.release_at): its state in words.
  const RECORD_HELD_WORDS = {
    open: 'нээлттэй',
    pending_entry: 'орохыг хүлээж буй',
    uncertain: 'тодорхойгүй',
    win: 'гарсан цаг нь журналд алга',
    loss: 'гарсан цаг нь журналд алга',
    breakeven: 'гарсан цаг нь журналд алга',
  };

  /* A mean_net_r block: n closed trades, its UTC days, the mean exactly when n > 0, both bounds exactly without a reason. */
  function recordIntervalOk(mean, n) {
    if (!mean || typeof mean !== 'object' || mean.n !== n || !Number.isInteger(mean.days) || mean.days < 0) {
      return false;
    }
    if (RECORD_MEAN_REASONS.indexOf(mean.reason) === -1 || isNum(mean.mean) !== (n > 0) || (n === 0) !== (mean.reason === 'no_closed')) {
      return false;
    }
    if (mean.reason === null) {
      return isNum(mean.lo) && isNum(mean.hi) && mean.lo <= mean.hi;
    }
    return mean.lo === null && mean.hi === null;
  }

  /*
   * One block of the record (an origin with `serial`, or one of its sides): its stats, the break-even block over the
   * same closed rows (a reason exactly when there is no rate, and the reason the counts give), the interval with the
   * same n, the runs over the same closed rows; an origin also has the one-at-a-time result (taken + skipped + not
   * judged = the origin's total; a row not judged only behind a held one) and BUY and SELL adding up to its total.
   */
  function recordBlockOk(block, serial) {
    if (!block || typeof block !== 'object' || !statsShape(block.stats)) {
      return false;
    }
    const stats = block.stats;
    const n = stats.n_closed;
    const be = block.break_even;
    if (!be || typeof be !== 'object' || be.n_closed !== n) {
      return false;
    }
    if (!['win', 'loss', 'breakeven'].every(function (key) { return Number.isInteger(be[key]) && be[key] >= 0; }) ||
        be.win + be.loss + be.breakeven !== n) {
      return false;
    }
    const reason = n === 0 ? 'no_closed' : be.win === 0 ? 'no_win' : be.loss === 0 ? 'no_loss' : null;
    if (RECORD_BE_REASONS.indexOf(be.reason) === -1 || be.reason !== reason || RECORD_POSITIONS.indexOf(be.position) === -1 ||
        (be.reason === null) !== isNum(be.break_even_win_rate) || (be.reason === null) !== (be.position !== null)) {
      return false;
    }
    if (be.reason === null && !(isNum(be.avg_win_r) && isNum(be.avg_loss_r) && isNum(be.win_rate) &&
        (be.breakeven === 0 || isNum(be.avg_breakeven_r)))) {
      return false;
    }
    if (!recordIntervalOk(block.mean_net_r, n)) {
      return false;
    }
    const runs = block.runs;
    if (!runs || typeof runs !== 'object' || runs.closed !== n || !Number.isInteger(runs.runs) || runs.runs < 0 ||
        runs.runs > runs.closed || (runs.runs === 0) !== (runs.closed === 0)) {
      return false;
    }
    if (runs.runs === 0 ? runs.largest !== null : !(Number.isInteger(runs.largest) && runs.largest >= 1 && runs.largest <= runs.closed)) {
      return false;
    }
    if (!serial) {
      return true;
    }
    const one = block.one_at_a_time;
    if (!one || typeof one !== 'object' ||
        !['taken', 'skipped', 'not_judged'].every(function (key) { return Number.isInteger(one[key]) && one[key] >= 0; }) ||
        one.taken + one.skipped + one.not_judged !== stats.total) {
      return false;
    }
    if (!statsShape(one.stats) || one.stats.total !== one.taken || !recordIntervalOk(one.mean_net_r, one.stats.n_closed)) {
      return false;
    }
    const held = one.held_by;
    if (held !== null && !(held && typeof held === 'object' && typeof held.id === 'string' && typeof held.state === 'string' &&
        isNum(held.signal_time))) {
      return false;
    }
    if (one.not_judged > 0 && held === null) {
      return false;
    }
    const sides = block.by_side;
    return Boolean(sides) && typeof sides === 'object' && recordBlockOk(sides.BUY, false) && recordBlockOk(sides.SELL, false) &&
      sides.BUY.stats.total + sides.SELL.stats.total === stats.total;
  }

  /*
   * A GET /api/outcomes/record answer checked before anything is drawn from it: the filter it was asked for, the feed
   * the page shows, the method's whole numbers (a 95% interval, as every line says) and every origin's block (with a
   * side filter, the other side counts nothing). Anything else throws, so runPanelJob keeps it as a failure.
   */
  function recordAnswer(body, period, side) {
    if (!body || typeof body !== 'object' || body.label !== 'simulation' || !body.period || typeof body.period !== 'object' ||
        body.period.name !== period || body.side !== side) {
      throw new Error('record: not the expected answer');
    }
    const feed = body.feed;
    if (!feed || typeof feed !== 'object' || feed.source !== state.source.name || feed.symbol !== state.source.symbol) {
      throw new Error('record: another feed');
    }
    const method = body.method;
    if (!method || typeof method !== 'object' || !Number.isInteger(method.resamples) || !Number.isInteger(method.seed) ||
        !Number.isInteger(method.min_days) || method.confidence !== 0.95) {
      throw new Error('record: not the expected answer');
    }
    const by = body.by_origin;
    const other = side === 'BUY' ? 'SELL' : side === 'SELL' ? 'BUY' : null;
    const ok = Boolean(by) && typeof by === 'object' && STAT_ORIGINS.every(function (origin) {
      return recordBlockOk(by[origin], true) && (other === null || by[origin].by_side[other].stats.total === 0);
    });
    if (!ok) {
      throw new Error('record: not the expected answer');
    }
    return body;
  }

  /* «Тэнцэх win rate 43.9% (…; n = 100 хаагдсан) · бодит win rate 45.0% нь үүнээс дээш», or why there is none. */
  function recordBreakEvenText(be) {
    if (be.reason === 'no_closed') {
      return 'Тэнцэх win rate: хаагдсан арилжаа алга';
    }
    if (be.reason === 'no_win' || be.reason === 'no_loss') {
      return 'Тэнцэх win rate: тооцох боломжгүй, ' + (be.reason === 'no_win' ? 'ашигтай' : 'алдагдалтай') + ' арилжаа алга (n = ' +
        countOf(be.n_closed) + ' хаагдсан)';
    }
    const even = be.breakeven > 0 ? ', тэнцсэн ' + countOf(be.breakeven) + ' нь дунджаар ' + fmtR(be.avg_breakeven_r) : '';
    return 'Тэнцэх win rate ' + fmtPct(be.break_even_win_rate) + ' (ашигтай арилжаа дунджаар ' + fmtR(be.avg_win_r) +
      ', алдагдалтай нь ' + fmtR(-be.avg_loss_r) + even + '; n = ' + countOf(be.n_closed) + ' хаагдсан) · бодит win rate ' +
      fmtPct(be.win_rate) + (be.position === 'equal' ? ' нь үүнтэй тэнцүү' : ' нь үүнээс ' + RECORD_SIDE_WORDS[be.position]);
  }

  /* Where 0 stands against the interval, in words: never a claim of an edge (the interval is no pre-registered test). */
  function recordZeroWords(mean) {
    if (mean.lo > 0) {
      return 'бүхэлдээ 0-ээс дээш, гэхдээ урьдчилан бүртгэсэн шалгалт биш тул ашигтай нь нотлогдоогүй';
    }
    if (mean.hi < 0) {
      return 'бүхэлдээ 0-ээс доош';
    }
    return '0-ийг агуулж байна, ашигтай эсэх нь тодорхойгүй';
  }

  function recordIntervalText(mean, method) {
    if (mean.reason === 'no_closed') {
      return 'Дундаж цэвэр R: хаагдсан арилжаа алга';
    }
    const lead = 'Дундаж цэвэр R ' + fmtSigned(mean.mean, 2) + ' (n = ' + countOf(mean.n) + '), 95% интервал ';
    if (mean.reason === 'too_few_days') {
      return lead + 'тооцоогүй: ' + countOf(mean.days) + ' өдөр, ' + countOf(method.min_days) + ' хэрэгтэй';
    }
    return lead + fmtSigned(mean.lo, 2) + ' … ' + fmtSigned(mean.hi, 2) + ' R (UTC өдрөөр бүлэглэсэн bootstrap, ' +
      countOf(mean.days) + ' өдөр): ' + recordZeroWords(mean);
  }

  /* «95% интервал −0.36 … +0.44 R (14 өдөр)», or why there is none. */
  function recordShortInterval(mean, method) {
    if (mean.reason === 'too_few_days') {
      return '95% интервал тооцоогүй: ' + countOf(mean.days) + ' өдөр, ' + countOf(method.min_days) + ' хэрэгтэй';
    }
    if (mean.reason !== null) {
      return '95% интервал тооцоогүй: хаагдсан арилжаа алга';
    }
    return '95% интервал ' + fmtSigned(mean.lo, 2) + ' … ' + fmtSigned(mean.hi, 2) + ' R (' + countOf(mean.days) + ' өдөр)';
  }

  function recordRunsText(runs) {
    if (runs.closed === 0) {
      return 'Цуврал: хаагдсан дохио алга';
    }
    return 'Цуврал: ' + countOf(runs.closed) + ' хаагдсан дохио ' + countOf(runs.runs) + ' цувралд (цувралд дунджаар ' +
      (runs.closed / runs.runs).toFixed(1) + ' дохио, хамгийн урт нь ' + countOf(runs.largest) + ')';
  }

  function recordOneText(one, method) {
    let text = 'Нэг удаад нэг позиц: авсан ' + countOf(one.taken) + ' · алгассан ' + countOf(one.skipped);
    if (one.not_judged > 0) {
      text += ' · шүүгээгүй ' + countOf(one.not_judged);
    }
    const stats = one.stats;
    if (stats.n_closed > 0) {
      text += ' · хаагдсан ' + countOf(stats.n_closed) + ' (ашигтай ' + countOf(stats.win) + ' · алдагдалтай ' + countOf(stats.loss) +
        (stats.breakeven > 0 ? ' · тэнцсэн ' + countOf(stats.breakeven) : '') + ') · win rate ' + fmtPct(stats.win_rate) +
        ' · дундаж цэвэр R ' + fmtSigned(one.mean_net_r.mean, 2) + ' (n = ' + countOf(stats.n_closed) + '), ' +
        recordShortInterval(one.mean_net_r, method);
    } else {
      text += ' · хаагдсан арилжаа алга';
    }
    return text + recordHeldText(one);
  }

  /* « · сүүлд авсан дохио нээлттэй: …»: the signal that still holds the one slot; '' when it is free. */
  function recordHeldText(one) {
    return one.held_by
      ? ' · сүүлд авсан дохио ' + (pick(RECORD_HELD_WORDS, one.held_by.state) || 'төлөв нь тодорхойгүй') +
        (one.not_judged > 0 ? ': түүнээс хойших дохиог хараахан шүүгээгүй' : '')
      : '';
  }

  /* «SELL (62 хаагдсан): тэнцэх win rate 43.8%, бодит 46.8% (дээш) · дундаж цэвэр R +0.07, 95% интервал … · 16 цуврал» */
  function recordSideText(side, block, method) {
    const stats = block.stats;
    if (stats.total === 0) {
      return side + ': дохио алга';
    }
    if (stats.n_closed === 0) {
      return side + ': хаагдсан арилжаа алга';
    }
    const be = block.break_even;
    const rate = be.reason === null
      ? fmtPct(be.break_even_win_rate) + ', бодит ' + fmtPct(be.win_rate) + ' (' + RECORD_SIDE_WORDS[be.position] + ')'
      : 'тооцох боломжгүй (' + (be.reason === 'no_win' ? 'ашигтай' : 'алдагдалтай') + ' арилжаа алга)';
    return side + ' (' + countOf(stats.n_closed) + ' хаагдсан): тэнцэх win rate ' + rate + ' · дундаж цэвэр R ' +
      fmtSigned(block.mean_net_r.mean, 2) + ', ' + recordShortInterval(block.mean_net_r, method) + ' · ' + countOf(block.runs.runs) +
      ' цуврал';
  }

  function recordMethodText(method) {
    return (
      'Гарал бүрийг тусад нь, дээрх шүүлтүүрээр (хугацаа, чиглэл) тооцсон; нэг нийлбэр гаргахгүй. 95% интервал: хаагдсан арилжааг UTC ' +
      'өдрөөр бүлэглэж ' + fmtCount(method.resamples) + ' удаа дахин сонгосон bootstrap (seed ' + method.seed +
      ', S1-ийн үнэлгээтэй ижил арга); өдрийн тоо ' + method.min_days + ' хүрэхгүй бол өгөхгүй. Интервал ойролцоо (өдөр цөөн үед ' +
      'нарийн гарах хандлагатай) бөгөөд урьдчилан бүртгэсэн шалгалт биш: олон шүүлтүүр, гарал, чиглэлийн аль нэгэнд 0-ээс дээш ' +
      'гарах нь санамсаргүй тохиолдож болно. Цуврал, нэг удаад нэг позицын дүрмийг «Энэ юу гэсэн үг вэ?»-оос үзнэ үү.'
    );
  }

  /* One origin's extra measures (data-record-origin: the cards above are counted by their data-origin). */
  function recordCard(origin, block, shown, method) {
    const card = el('div', 'origin-card');
    card.setAttribute('data-record-origin', origin);
    const head = el('div', 'origin-card-head');
    head.append(originNode(origin), el('span', 'origin-card-total', countOf(block.stats.total) + ' дохио'));
    card.append(
      head,
      el('div', 'origin-card-line', recordBreakEvenText(block.break_even)),
      el('div', 'origin-card-line', recordIntervalText(block.mean_net_r, method)),
      el('div', 'origin-card-line', recordRunsText(block.runs))
    );
    if (origin !== 'live') { // the announced signals' line is the headline «Нэг удаад нэг позиц авбал» (outOneNodes)
      card.append(el('div', 'origin-card-line', recordOneText(block.one_at_a_time, method)));
    }
    for (const side of ['BUY', 'SELL']) {
      if (shown.indexOf(side) !== -1) {
        const line = el('div', 'origin-card-line record-side', recordSideText(side, block.by_side[side], method));
        line.setAttribute('data-side', side);
        card.appendChild(line);
      }
    }
    return card;
  }

  /* The cards in the order of the cards above: «Зөвхөн зарласан» the announced ones only; «Бүх гарал» each origin apart. */
  function outRecordNodes(data) {
    const by = data.by_origin;
    const shown = data.side === 'BUY' || data.side === 'SELL' ? [data.side] : ['BUY', 'SELL'];
    const origins = panels.origin === 'announced' ? ['live'] : ['live', 'replay', 'late'].filter(function (origin) {
      return origin !== 'late' || by.late.stats.total > 0;
    });
    const cards = el('div', 'origin-cards');
    for (const origin of origins) {
      cards.appendChild(recordCard(origin, by[origin], shown, data.method));
    }
    return [el('h3', 'label', 'Нэмэлт хэмжүүр'), cards, el('div', 'panel-note', recordMethodText(data.method))];
  }

  /*
   * «Нэг удаад нэг позиц авбал», the first figure of «Дохионы үр дүн» (2026-12-23): the announced signals only, each taken when
   * the one before it has let the slot go, so overlapping positions are not counted as if they were apart. The mean net R
   * with its interval and where 0 stands in it, in words; no colour says a verdict.
   */
  function outOneNodes(data) {
    const one = data.by_origin.live.one_at_a_time;
    const mean = one.mean_net_r;
    const closed = ' (n = ' + countOf(one.stats.n_closed) + ' хаагдсан)';
    const lines = [];
    if (mean.reason === 'no_closed') {
      lines.push(el('div', 'out-one-line', 'Хаагдсан арилжаа алга'));
    } else {
      const lead = el('div', 'out-one-lead');
      lead.append('Дундаж цэвэр R ', el('strong', 'out-one-value', fmtSigned(mean.mean, 2)), closed);
      lines.push(
        lead,
        el('div', 'out-one-line', recordShortInterval(mean, data.method) + (mean.reason === null ? ': ' + recordZeroWords(mean) : '')),
        el('div', 'out-one-line', 'Win rate ' + fmtPct(one.stats.win_rate) + closed)
      );
    }
    lines.push(
      el('div', 'out-one-line', 'Авсан ' + countOf(one.taken) + ' · алгассан ' + countOf(one.skipped) +
        (one.not_judged > 0 ? ' · шүүгээгүй ' + countOf(one.not_judged) : '') + recordHeldText(one)),
      el('div', 'panel-note', 'Зөвхөн зарласан дохио. Өмнө авсан дохио хаагдах (эсвэл оролтгүй дуусах) хүртэл шинэ дохио авахгүй гэж тооцсон.' +
        (panels.origin === 'announced' ? '' : ' Бусад гарлынхыг доорх «Нэмэлт хэмжүүр»-ээс тус тусад нь харна.'))
    );
    return lines;
  }

  /* The headline from the record's answer (renderOutRecord): loading, the error line, or the figure, marked when stale. */
  function renderOutOne(job, data) {
    $('out-one').classList.toggle('is-stale', Boolean(data && job.error));
    const nodes = job.error
      ? [data ? staleNode(job, 'Энэ дүнг шинэчилж чадсангүй; доорх нь өмнөх хариу.')
        : panelErrorNode(job, '«Нэг удаад нэг позиц»-ын дүнг авч чадсангүй.')]
      : data ? [] : [el('div', 'empty', 'Ачаалж байна')];
    const body = $('out-one-body');
    body.replaceChildren.apply(body, nodes.concat(data ? outOneNodes(data) : []));
  }

  /*
   * «Нэмэлт хэмжүүр» under the cards and the headline over them: loading, the error line with «Дахин оролдох», or the
   * answer (with «Хуучирсан» over it after a failed refresh). An answer counts only for the period and side on show.
   */
  function renderOutRecord() {
    const host = $('out-record');
    if (!host) {
      return;
    }
    const job = panels.outRecord;
    const raw = job.data;
    const data = raw && raw.period && raw.period.name === panels.period && raw.side === panels.side ? raw : null;
    const key = JSON.stringify([data, job.error, job.okServer, panels.origin, state.offset]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    safe(function () {
      renderOutOne(job, data);
    });
    host.classList.toggle('is-stale', Boolean(data && job.error));
    if (!data) {
      host.replaceChildren(job.error ? panelErrorNode(job, 'Нэмэлт хэмжүүрийг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Нэмэлт хэмжүүрийг шинэчилж чадсангүй; доорх нь өмнөх хариу.'));
    }
    host.replaceChildren.apply(host, nodes.concat(outRecordNodes(data)));
  }

  // ----- «Илүү бодит нөхцөлөөр тооцвол» (GET /api/outcomes "realistic")

  /*
   * Two extra measures beside the stored outcomes (backend/app/core/realistic.py; docs/WEB.md "Signal outcomes"): the
   * order working only from the first whole minute 120 s after the decision, settlement in the broker's hours on the
   * calendar of core.sessions, and both together. Each is compared with the stored outcome on the same rows where both
   * are settled, each origin apart: never pooled, never in place of the figures above, no interval. The block shows
   * only what /api/outcomes sends (hidden for a server without the key); a shape that does not add up is said in words.
   */
  const REAL_MEASURES = ['react120', 'hours', 'react120_hours'];
  const REAL_WORDS = {
    react120: '2 минутын дараа захиалсан бол',
    hours: 'Брокерын цагаар тооцвол',
    react120_hours: 'Хоёуланг нь тооцвол',
  };
  // Why a row is left out of the comparison, in the order the line names them.
  const REAL_UNPAIRED_WORDS = [
    ['measure_uncertain', 'тодорхойгүй'],
    ['measure_unsettled', 'хараахан тооцоогүй'],
    ['main_uncertain', 'хаалтын мөчийн тооцоо тодорхойгүй'],
    ['main_unsettled', 'хаалтын мөчийн тооцоо дуусаагүй'],
  ];
  // A measure uncertain at the candle its order starts in: the 1 minute candles after the order are not fetched yet.
  const REAL_UNCERTAIN_WHY = {
    no_fine_data: 'Захиалга ажиллаж эхэлсэн минутаас хойших 1 минутын лаа хараахан алга. Дараа дахин шалгана.',
    fine_incomplete: '1 минутын лаа 15 минутыг бүрэн хамраагүй. Дараа дахин шалгана.',
  };

  /*
   * The "realistic" block of an /api/outcomes answer: null when the server sends none (the block stays hidden),
   * {bad: true} when it is there but does not add up (said in words), else {real}. Per origin: rows = the main counts =
   * each measure's counts; paired + unpaired = rows; both paired counts over the paired rows; rows + excluded = the
   * origin's count above. Every measure the page names must be there (an unknown extra one is ignored).
   */
  function realisticCheck(data) {
    const real = data ? data.realistic : undefined;
    if (real === undefined) {
      return null;
    }
    const blockOk = function (block, whole) {
      if (!block || typeof block !== 'object' || !statsShape(whole) || !Number.isInteger(block.rows) || block.rows < 0) {
        return false;
      }
      const excluded = block.excluded;
      if (!excluded || typeof excluded !== 'object' || !Number.isInteger(excluded.no_candles) || excluded.no_candles < 0 ||
          !Number.isInteger(excluded.pre_fix_late_fill) || excluded.pre_fix_late_fill < 0 ||
          block.rows + excluded.no_candles + excluded.pre_fix_late_fill !== whole.total) {
        return false;
      }
      if (!statsShape(block.main) || block.main.total !== block.rows) {
        return false;
      }
      return REAL_MEASURES.every(function (measure) {
        const one = block[measure];
        const pair = one && typeof one === 'object' ? one.paired : null;
        if (!pair || typeof pair !== 'object' || !statsShape(one.stats) || one.stats.total !== block.rows ||
            !Number.isInteger(pair.rows) || pair.rows < 0 || !pair.unpaired || typeof pair.unpaired !== 'object') {
          return false;
        }
        let left = 0;
        for (const item of REAL_UNPAIRED_WORDS) {
          const count = pair.unpaired[item[0]];
          if (!Number.isInteger(count) || count < 0) {
            return false;
          }
          left += count;
        }
        return pair.rows + left === block.rows && statsShape(pair.main) && statsShape(pair.measure) &&
          pair.main.total === pair.rows && pair.measure.total === pair.rows;
      });
    };
    const by = real && typeof real === 'object' ? real.by_origin : null;
    const whole = data.stats_by_origin;
    // The words say «2 минут» and «Симуляц»: a block of another reaction time or label is not drawn under them.
    const ok =
      Boolean(by) && typeof by === 'object' && real.label === 'simulation' && real.announced === false &&
      typeof real.available === 'boolean' && Number.isInteger(real.measure_version) && real.reaction_seconds === 120 &&
      (real.candles_from === null || isNum(real.candles_from)) && real.available === (real.candles_from !== null) &&
      Array.isArray(real.measures) && REAL_MEASURES.every(function (measure) { return real.measures.indexOf(measure) !== -1; }) &&
      Boolean(whole) && typeof whole === 'object' &&
      STAT_ORIGINS.every(function (origin) { return blockOk(by[origin], whole[origin]); });
    return ok ? { real: real } : { bad: true };
  }

  /* «2 минутын дараа захиалсан бол: ижил 65 дохион дээр дундаж цэвэр R +0.20 R → +0.08 R · win rate …» */
  function realPairLine(measure, pair) {
    const line = el('div', 'origin-card-line');
    line.setAttribute('data-measure', measure);
    const label = REAL_WORDS[measure];
    if (pair.rows === 0) {
      line.textContent = label + ': харьцуулах дохио хараахан алга';
      return line;
    }
    const main = pair.main;
    const other = pair.measure;
    line.append(
      label + ': ижил ' + countOf(pair.rows) + ' дохион дээр дундаж цэвэр R ',
      el('strong', null, fmtR(main.avg_net_r)),
      ' → ',
      el('strong', null, fmtR(other.avg_net_r)),
      ' · win rate ' + fmtPct(main.win_rate) + ' → ' + fmtPct(other.win_rate) + ' (n = ' + countOf(main.n_closed) + ' → ' +
        countOf(other.n_closed) + ' хаагдсан) · оролтгүй дууссан ' + countOf(main.no_entry) + ' → ' + countOf(other.no_entry)
    );
    return line;
  }

  /* One origin's measures: each paired line with what it left out, then the rows no measure was worked out for. */
  function realCard(origin, block, real) {
    const card = el('div', 'origin-card');
    card.setAttribute('data-real-origin', origin);
    const head = el('div', 'origin-card-head');
    head.append(originNode(origin), el('span', 'origin-card-total', countOf(block.rows) + ' дохио'));
    card.appendChild(head);
    if (block.rows === 0) {
      card.appendChild(el('div', 'origin-card-line', 'Энэ шүүлтүүрт тооцох дохио алга.'));
    } else {
      for (const measure of REAL_MEASURES) {
        const pair = block[measure].paired;
        card.appendChild(realPairLine(measure, pair));
        const parts = [];
        let left = 0;
        for (const item of REAL_UNPAIRED_WORDS) {
          const count = pair.unpaired[item[0]];
          if (count > 0) {
            parts.push(item[1] + ' ' + countOf(count));
            left += count;
          }
        }
        if (left > 0) {
          const counts = el('div', 'origin-card-counts', 'Харьцуулалтад ороогүй ' + countOf(left) + ': ' + parts.join(', '));
          counts.setAttribute('data-measure', measure);
          card.appendChild(counts);
        }
      }
    }
    const excluded = block.excluded;
    if (excluded.no_candles + excluded.pre_fix_late_fill > 0) {
      const parts = [];
      if (excluded.no_candles > 0) {
        parts.push('лаа хадгалагдаагүй ' + countOf(excluded.no_candles));
      }
      if (excluded.pre_fix_late_fill > 0) {
        parts.push('хоцорсон дүүргэлтийн засвараас өмнөх ' + countOf(excluded.pre_fix_late_fill));
      }
      if (excluded.no_candles > 0 && isNum(real.candles_from)) {
        parts.push('хадгалсан лаа эхэлсэн: ' + fmtDateTime(real.candles_from));
      }
      card.appendChild(el('div', 'origin-card-counts', 'Тооцоонд ороогүй: ' + parts.join(' · ')));
    }
    return card;
  }

  /* «Зөвхөн зарласан»: the announced signals only; «Бүх гарал»: each origin apart (late only when it has rows). */
  function realisticNodes(data, real) {
    if (!real.available) {
      return [el('div', 'panel-note', 'Нэмэлт хэмжүүрийн тооцоо хараахан алга: журналд хадгалсан 15 минутын лаа алга.')];
    }
    const by = real.by_origin;
    const origins = data.origin === 'announced' ? ['live'] : ['live', 'replay', 'late'].filter(function (origin) {
      return origin !== 'late' || by.late.rows + by.late.excluded.no_candles + by.late.excluded.pre_fix_late_fill > 0;
    });
    return origins.map(function (origin) {
      return realCard(origin, by[origin], real);
    });
  }

  /* The block under the help, from the answer on show (renderOutcomes): its loading, error and stale are the panel's. */
  function renderRealistic(data) {
    const host = $('out-real');
    if (!host) {
      return;
    }
    const check = realisticCheck(data);
    show($('out-real-box'), check !== null);
    if (check === null) {
      host.replaceChildren();
    } else if (check.bad) {
      host.replaceChildren(
        el('div', 'panel-note', 'Нэмэлт хэмжүүрийн тооцоог серверийн хариунаас уншиж чадсангүй: хэлбэр нь таарахгүй байна.')
      );
    } else {
      host.replaceChildren.apply(host, realisticNodes(data, check.real));
    }
  }

  /* Whether a measure stopped, without a fill, at the candle its order starts in (the minutes after it are missing). */
  function realOrderStart(v, row) {
    return v.fill_price === null && isNum(v.entry_from) && isNum(row.signal_time) &&
      v.uncertain_time === v.entry_from - ((v.entry_from - row.signal_time) % 900);
  }

  function realStateNode(v, row) {
    const tag = outStateNode(v);
    const why = v.state === 'uncertain' && realOrderStart(v, row) ? pick(REAL_UNCERTAIN_WHY, v.uncertain_reason) : undefined;
    if (why) {
      tag.title = why;
    }
    return tag;
  }

  /*
   * The row dialog's extra measures (only when the answer sends row.realistic): per measure its state, its fill or
   * exit, its net R, why it is uncertain, how long the market was closed while it was held and the minute its order
   * started working. null: none worked out for this row.
   */
  function realDetailItems(list, row, now) {
    const real = row.realistic;
    if (real === null) {
      detailItem(list, 'Нэмэлт хэмжүүр', 'Тооцоогүй: энэ дохионы 15 минутын лаа хадгалагдаагүй эсвэл хараахан тооцоогүй.');
      return;
    }
    if (!real || typeof real !== 'object') {
      return;
    }
    for (const measure of REAL_MEASURES) {
      if (!Object.prototype.hasOwnProperty.call(real, measure)) {
        continue;
      }
      const v = real[measure];
      const term = 'Нэмэлт хэмжүүр: ' + REAL_WORDS[measure];
      if (!v || typeof v !== 'object') {
        detailItem(list, term, 'Хараахан тооцоогүй.');
        continue;
      }
      const tone = toneOf(v.net_r);
      const value = [
        realStateNode(v, row),
        ' · ' + (v.exit_reason ? exitWords(v) : fillWords(v)),
        ' · цэвэр ',
        el('strong', 'tone-' + (tone === 'zero' ? 'muted' : tone), fmtR(v.net_r)),
      ];
      if (v.state === 'uncertain') {
        const own = realOrderStart(v, row) ? pick(REAL_UNCERTAIN_WHY, v.uncertain_reason) : undefined;
        value.push(' · ' + (own || pick(UNCERTAIN_WHY, v.uncertain_reason) || 'Лаагаар үр дүнг шийдэж чадаагүй.'));
      }
      const held = v.closed_candles_held;
      if (Number.isInteger(held) && held > 0) {
        const hours = Math.floor(held / 4);
        const minutes = (held % 4) * 15;
        const span = [hours ? hours + ' цаг' : '', minutes ? minutes + ' минут' : ''].filter(Boolean).join(' ');
        value.push(' · зах зээл хаалттай үед ' + span + ' хүлээсэн');
      }
      if (isNum(v.entry_from)) {
        value.push(' · захиалга ажиллаж эхэлсэн минут ' + fmtDateTime(Math.ceil(v.entry_from / 60) * 60));
      }
      detailItem(list, term, value);
    }
  }

  // ----- a row's dialog («Дохионы дэлгэрэнгүй») and «График дээр харах»

  const outDialog = { row: null, feed: null, opener: null, noReturn: false, viewKey: null };

  /* "+20.00" / "−15.30": a level's distance from the price it was measured from. */
  function signedFrom(level, base) {
    return isNum(level) && isNum(base) ? fmtSigned(level - base, 2) : DASH;
  }

  function costWords(costs, slDistance) {
    if (!isNum(costs)) {
      return DASH;
    }
    return costs.toFixed(2) + ' USD/oz' + (isNum(slDistance) && slDistance > 0 ? ' (≈ ' + (costs / slDistance).toFixed(2) + ' R)' : '');
  }

  function fillWords(outcome) {
    if (isNum(outcome.fill_price)) {
      return fmtPrice(outcome.fill_price) + (isNum(outcome.fill_time) ? ' · ' + fmtDateTime(outcome.fill_time) : '');
    }
    if (outcome.state === 'no_entry') {
      return 'Ороогүй: хүчинтэй хугацаанд үнэ орох бүсэд хүрээгүй';
    }
    if (outcome.state === 'pending_entry') {
      return 'Хараахан ороогүй: үнэ орох бүсэд хүрэхийг хүлээж байна';
    }
    return DASH;
  }

  function exitWords(outcome) {
    const reason = pick(EXIT_WORDS, outcome.exit_reason);
    if (reason && isNum(outcome.exit_price)) {
      return reason + ' · ' + fmtPrice(outcome.exit_price) + (isNum(outcome.exit_time) ? ' · ' + fmtDateTime(outcome.exit_time) : '');
    }
    return outcome.state === 'open' ? 'Хараахан гараагүй (нээлттэй)' : DASH;
  }

  /* How the outcome was settled: on M15 candles, with M1 candles, or why it is uncertain. */
  function settleWords(outcome) {
    if (outcome.state === 'uncertain') {
      return (
        'Тодорхойгүй: ' + (pick(UNCERTAIN_WHY, outcome.uncertain_reason) || 'Лаагаар үр дүнг шийдэж чадаагүй.') +
        (isNum(outcome.uncertain_time) ? ' (' + fmtDateTime(outcome.uncertain_time) + ')' : '')
      );
    }
    if (outcome.resolved_by === 'M1') {
      return 'M1 лаагаар: нэг M15 лаанд хоёр үйл явдал давхцсаныг 1 минутын лаагаар шийдсэн';
    }
    if (outcome.resolved_by === 'M15') {
      return 'M15 лаагаар';
    }
    return outcome.state === 'open' || outcome.state === 'pending_entry' ? 'Хараахан шийдэгдээгүй' : DASH;
  }

  function feedWords(row, feed) {
    const f = feed && typeof feed === 'object' ? feed : {};
    const source = typeof row.source === 'string' && row.source !== '' ? row.source : typeof f.source === 'string' ? f.source : '';
    const parts = [pick(SOURCE_NAMES, source) || source, f.symbol, f.timeframe].filter(function (part) {
      return typeof part === 'string' && part !== '';
    });
    return parts.length ? parts.join(' · ') : DASH;
  }

  function detailItem(list, term, value) {
    list.appendChild(el('dt', null, term));
    const dd = el('dd');
    for (const part of Array.isArray(value) ? value : [value]) {
      dd.append(part);
    }
    list.appendChild(dd);
  }

  /*
   * The dialog's content for one journal row, textContent only: the time in the display zone, the origin, the entry
   * zone and the reference entry, the simulation's TP / SL (from the fill) and the reference TP / SL with their
   * distances, the fill, the exit, net and gross R with the cost, how it was settled (M1, or why uncertain), the
   * reference touch apart (never counted), the stored grade and the feed.
   */
  function outDetailNodes(row, feed, now) {
    const outcome = row.outcome && typeof row.outcome === 'object' ? row.outcome : {};
    const chips = el('div', 'dialog-chips');
    chips.append(sideWord(row.side), outStateNode(outcome), originNode(row.origin), el('span', 'tag tag-warn', 'Симуляц · бодит арилжаа биш'));
    const list = el('dl', 'detail-list');
    detailItem(
      list,
      'Цаг',
      fmtDateTime(row.signal_time) + ' (' + zoneName() + ')' +
        (isNum(row.expires_at) ? ' · хүчинтэй ' + fmtStamp(row.expires_at, row.signal_time) + ' хүртэл' : '')
    );
    const badge = pick(ORIGIN_BADGES, row.origin);
    detailItem(list, 'Гарал', [originNode(row.origin), ' ' + (badge ? badge[2] : 'Гарал тодорхойгүй.')]);
    detailItem(list, 'Орох бүс', fmtPrice(row.zone_low) + EN_DASH + fmtPrice(row.zone_high) + ' · жишиг үнэ ' + fmtPrice(row.entry));
    if (isNum(outcome.fill_price)) {
      detailItem(
        list,
        'TP / SL (симуляц, орсон үнээс)',
        'TP ' + fmtPrice(outcome.take_profit) + ' (' + signedFrom(outcome.take_profit, outcome.fill_price) + ') · SL ' +
          fmtPrice(outcome.stop_loss) + ' (' + signedFrom(outcome.stop_loss, outcome.fill_price) + ')'
      );
    }
    detailItem(
      list,
      'TP / SL (жишиг үнээс)',
      'TP ' + fmtPrice(row.tp) + ' (' + signedFrom(row.tp, row.entry) + ') · SL ' + fmtPrice(row.sl) + ' (' + signedFrom(row.sl, row.entry) + ')'
    );
    detailItem(list, 'Орсон', fillWords(outcome));
    detailItem(list, 'Гарсан', exitWords(outcome));
    const tone = toneOf(outcome.net_r);
    detailItem(list, 'Үр дүн', [
      'цэвэр ',
      el('strong', 'tone-' + (tone === 'zero' ? 'muted' : tone), fmtR(outcome.net_r)),
      ' · бохир ' + fmtR(outcome.gross_r) + ' · зардал ' + costWords(outcome.costs, row.sl_distance),
    ]);
    detailItem(list, 'Шийдсэн', settleWords(outcome));
    detailItem(list, 'Жишиг түвшний хүрэлт', [referenceNode(row.reference, now), ' · ашиг, алдагдлын тоонд орохгүй']);
    detailItem(list, 'Зэрэглэл', gradeTitle(row) || DASH);
    detailItem(list, 'Эх үүсвэр', feedWords(row, feed));
    if (row.realistic !== undefined) {
      realDetailItems(list, row, now); // the extra measures, only from a server that sends them
    }
    return [
      chips,
      list,
      el('p', 'panel-note', 'Симуляц: эх үүсвэрийн M15 лаан дээрх тооцоо, брокер дээрх бодит арилжаа биш.'),
    ];
  }

  /*
   * Why a journal row cannot go on the chart: its feed is not the one the chart draws ('' when it is, or when the
   * chart's feed is not known yet). The row's own source first, then the answer's feed (source, symbol, the signal
   * timeframe).
   */
  function rowFeedProblem(row, feed, timeframe = state.timeframe) {
    const f = feed && typeof feed === 'object' ? feed : {};
    const own = typeof row.source === 'string' && row.source !== '' ? row.source : '';
    const ownSymbol = typeof row.source_symbol === 'string' && row.source_symbol !== '' ? row.source_symbol : '';
    const otherSource = own && typeof f.source === 'string' && f.source !== '' && own !== f.source;
    const otherSymbol = ownSymbol && typeof f.symbol === 'string' && f.symbol !== '' && ownSymbol !== f.symbol;
    if (otherSource || otherSymbol) {
      // The row and the answer it came with disagree: never drawn, whatever the chart shows.
      return 'Энэ дохио өөр эх үүсвэрийнх (' + (own || f.source) + (ownSymbol ? ' ' + ownSymbol : '') + '): график дээр зурахгүй.';
    }
    const words = feedMismatch({ source: own || f.source, symbol: ownSymbol || f.symbol });
    if (words) {
      return words;
    }
    if (typeof f.timeframe === 'string' && f.timeframe !== '' && timeframe && f.timeframe !== timeframe) {
      return 'Энэ дохио ' + f.timeframe + ' дүрмийнх, одоогийн дохионы дүрэм ' + timeframe + ': график дээр зурахгүй.';
    }
    return '';
  }

  /*
   * The dialog's body, rebuilt only when what it says changes (the row's data, its feed, the display zone or the
   * day its times are written against): a minute refresh brings new row objects with the same data, and rebuilding
   * the body each time would move a screen reader back to its start.
   */
  function renderOutDialog() {
    const body = $('out-dialog-body');
    if (!body || !outDialog.row) {
      return;
    }
    const now = estimatedNow();
    const key = JSON.stringify([outDialog.row, outDialog.feed, state.offset, now === null ? '' : dayIndex(now)]);
    if (key === outDialog.viewKey) {
      return;
    }
    outDialog.viewKey = key;
    body.replaceChildren.apply(body, outDetailNodes(outDialog.row, outDialog.feed, now));
  }

  function focusNode(node) {
    if (node && typeof node.focus === 'function') {
      try {
        node.focus({ preventScroll: true });
      } catch (error) {
        node.focus();
      }
    }
  }

  /*
   * A button that goes away once it has done its work (drawn again with its panel, or hidden: «Дахин оролдох», the
   * focus bar's buttons, «Шүүлтүүр цэвэрлэх») would drop the keyboard to the page's start. keepFocusAfter(button,
   * target): once the clicked button is gone (removed, or under [hidden]) the focus goes to target(), a node near it
   * that stays, unless the reader has moved the focus on meanwhile. It watches FOCUS_KEEP_MS at most.
   */
  const FOCUS_KEEP_MS = 60000;
  const FOCUSABLE = 'a[href], button, input, select, textarea, summary, [tabindex]';

  function goneNode(node) {
    return !node.isConnected || Boolean(node.closest('[hidden]'));
  }

  function keepFocusAfter(button, target) {
    if (!button || typeof window.MutationObserver !== 'function' || !document.body) {
      return;
    }
    const until = Date.now() + FOCUS_KEEP_MS;
    const observer = new window.MutationObserver(function () {
      if (Date.now() > until) {
        observer.disconnect();
        return;
      }
      if (!goneNode(button)) {
        return;
      }
      observer.disconnect();
      const active = document.activeElement;
      if (active && active !== document.body && active !== button) {
        return; // the reader went on elsewhere
      }
      const next = target();
      if (next && !goneNode(next)) {
        if (!next.matches(FOCUSABLE)) {
          next.setAttribute('tabindex', '-1'); // a panel taking the focus in place of its button
        }
        focusNode(next);
      }
    });
    observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['hidden'] });
  }

  /* «Дахин оролдох» (every one has .retry-btn): afterwards the panel's new «Дахин оролдох» when it failed again, else
     the panel itself (the nearest shown node with an id around the button, whose content was drawn again). */
  function keepRetryFocus(button) {
    let host = button.parentElement;
    while (host && !host.id) {
      host = host.parentElement;
    }
    keepFocusAfter(button, function () {
      let node = host;
      while (node && (!node.id || goneNode(node))) {
        node = node.parentElement;
      }
      if (!node) {
        return null;
      }
      const again = node.querySelector('.retry-btn');
      return again && again !== button && !goneNode(again) ? again : node;
    });
  }

  /* Any click on a «Дахин оролдох» (seen first, in the capture phase, before its own handler draws anything). */
  function onRetryClick(event) {
    const button = event.target && event.target.closest ? event.target.closest('.retry-btn') : null;
    if (button) {
      keepRetryFocus(button);
    }
  }

  /* A row picked (its time button, or anywhere on the row): its dialog opens; the focus goes to its title. */
  function openOutDialog(row, opener) {
    const dialog = $('out-dialog');
    if (!dialog || !row) {
      return;
    }
    outDialog.row = row;
    outDialog.feed = panels.out.data ? panels.out.data.feed : null;
    outDialog.opener = opener || null;
    outDialog.noReturn = false;
    outDialog.viewKey = null; // drawn afresh for the row picked
    renderOutDialog();
    const message = $('out-dialog-msg');
    if (message) {
      message.className = 'result';
      setText(message, '');
    }
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') {
        dialog.showModal();
      } else {
        dialog.setAttribute('open', '');
      }
    }
    focusNode($('out-dialog-title'));
  }

  /* noReturn: the focus does not go back to the row (the chart was asked for, or another screen shows). */
  function closeOutDialog(noReturn) {
    const dialog = $('out-dialog');
    if (!dialog || !dialog.open) {
      return;
    }
    outDialog.noReturn = Boolean(noReturn);
    if (typeof dialog.close === 'function') {
      dialog.close(); // its 'close' event: onOutDialogClose
    } else {
      dialog.removeAttribute('open');
      onOutDialogClose();
    }
  }

  /* The dialog closed (Esc, «Хаах», a click beside it): the focus goes back to the row that opened it, or to the
     same signal's row when the table was drawn again meanwhile. */
  function onOutDialogClose() {
    const back = !outDialog.noReturn && screenShown('history');
    const opener = outDialog.opener;
    const id = outDialog.row ? outDialog.row.id : null;
    outDialog.row = null;
    outDialog.feed = null;
    outDialog.opener = null;
    outDialog.noReturn = false;
    outDialog.viewKey = null;
    if (!back) {
      return;
    }
    let target = opener && opener.isConnected ? opener : null;
    if (!target && id !== null) {
      for (const tr of $('out-rows').querySelectorAll('tr[data-id]')) {
        if (tr.getAttribute('data-id') === id) {
          target = tr.querySelector('.row-open');
          break;
        }
      }
    }
    focusNode(target || $('out-wrap'));
  }

  /*
   * «График дээр харах»: refused in words when the row's feed is not the chart's (rowFeedProblem); otherwise the
   * dialog closes, «Шууд самбар» opens and the chart moves to the signal and draws its fill, TP, SL and exit
   * (focusSignal), switching to M15 or the shortest interval that holds the time when the one on screen does not.
   */
  function onOutDialogChart() {
    const row = outDialog.row;
    if (!row) {
      return;
    }
    const refused = rowFeedProblem(row, outDialog.feed) || (focusRowOf(row) ? '' : 'Энэ мөрөнд график дээр зурах түвшин дутуу байна.');
    if (refused) {
      const message = $('out-dialog-msg');
      if (message) {
        message.className = 'result is-bad';
        setText(message, refused);
      }
      announce(refused);
      return;
    }
    closeOutDialog(true);
    showOnChart(row, { autoTf: true });
  }

  function onOutRowPick(event) {
    const target = event.target && event.target.closest ? event.target.closest('tr[data-i]') : null;
    if (!target) {
      return;
    }
    const row = panels.out.rows ? panels.out.rows[Number(target.getAttribute('data-i'))] : null;
    if (row) {
      openOutDialog(row, target.querySelector('.row-open') || target);
    }
  }

  // ----- «Шууд самбар»: «Сүүлийн дохио» and «Өнөөдрийн дохио» (the journal, announced signals only)

  /*
   * Why the signals of a journal answer cannot go on the chart: their feed ({source, symbol}) is not the one
   * the chart draws (state.source). '' when it is the same, or when either side is not known yet (the
   * journal serves the running feed only, so a difference is the exception, never assumed).
   */
  function feedMismatch(feed) {
    if (!feed || typeof feed !== 'object' || !state.source.name) {
      return '';
    }
    const source = typeof feed.source === 'string' ? feed.source : '';
    const symbol = typeof feed.symbol === 'string' ? feed.symbol : '';
    const otherSource = source !== '' && source !== state.source.name;
    const otherSymbol = symbol !== '' && state.source.symbol !== '' && symbol !== state.source.symbol;
    if (!otherSource && !otherSymbol) {
      return '';
    }
    return (
      'Энэ дохио өөр эх үүсвэрийнх (' + (source || DASH) + (symbol ? ' ' + symbol : '') + '), график ' + sourceFull() +
      ' ханшийг харуулж байна: график дээр зурахгүй.'
    );
  }

  /* «Сүүлийн дохио»: the three newest announced signals with their simulated state; a row moves the chart to it. */
  function renderRecent() {
    const job = panels.recent;
    const host = $('recent-body');
    if (!host) {
      return;
    }
    const data = job.data;
    const now = estimatedNow();
    const key = JSON.stringify([
      data ? [data.rows, data.feed] : null, job.error, job.okServer, state.offset, now === null ? '' : dayIndex(now),
    ]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    if (!data) {
      // Never answered yet: loading, or why it could not be had (not the same words, and never «empty»).
      job.rows = null;
      host.replaceChildren(job.error ? panelErrorNode(job, 'Сүүлийн дохиог авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    const parts = [];
    if (job.error) {
      parts.push(staleNode(job, 'Сүүлийн дохиог шинэчилж чадсангүй.'));
    }
    const rows = data.rows.filter(function (row) { return row && typeof row === 'object'; }).slice(0, RECENT_ROWS);
    job.rows = rows;
    if (!rows.length) {
      parts.push(el('div', 'empty', 'Хоосон: сервер зарласан дохио хараахан алга.'));
    } else {
      const table = el('table', 'table recent-table is-clickable');
      const headRow = el('tr');
      for (const item of [
        ['Цаг', '', 'Дохио гарсан цаг (' + zoneName() + ')'],
        ['Чиглэл', '', ''],
        ['Симуляц', '', 'Энэ дохиогоор орсон бол юу болох байсан (бодит арилжаа биш)'],
        ['Цэвэр R', 'num', 'Зардал хассан үр дүн, R-ээр: 1R = SL-д хүрвэл алдах хэмжээ'],
      ]) {
        const th = el('th', item[1], item[0]);
        th.scope = 'col';
        if (item[2]) {
          th.title = item[2];
        }
        headRow.appendChild(th);
      }
      const head = el('thead');
      head.appendChild(headRow);
      const body = el('tbody');
      rows.forEach(function (row, i) {
        const outcome = row.outcome && typeof row.outcome === 'object' ? row.outcome : {};
        const tr = el('tr');
        tr.setAttribute('data-i', String(i));
        tr.title = 'Графикт энэ дохиог харуулах';
        const net = el('span', 'tone-' + (toneOf(outcome.net_r) === 'zero' ? 'muted' : toneOf(outcome.net_r)), fmtR(outcome.net_r));
        tr.append(
          cell('time', rowChartButton(row.signal_time, row.side, now)),
          cell('', sideWord(row.side)),
          cell('', outStateNode(outcome)),
          cell('num', net)
        );
        body.appendChild(tr);
      });
      table.append(head, body);
      const wrap = el('div', 'table-wrap');
      wrap.appendChild(table);
      parts.push(wrap);
    }
    host.replaceChildren.apply(host, parts);
    safe(markFocusedRows);
  }

  /* A row of «Сүүлийн дохио» picked: the chart moves to it, unless it belongs to another feed (said in words). */
  function onRecentPick(event) {
    const target = event.target && event.target.closest ? event.target.closest('tr[data-i]') : null;
    if (!target) {
      return;
    }
    const job = panels.recent;
    const row = job.rows ? job.rows[Number(target.getAttribute('data-i'))] : null;
    if (!row) {
      return;
    }
    const message = $('recent-msg');
    const refused = rowFeedProblem(row, job.data && job.data.feed);
    if (refused) {
      if (message) {
        message.className = 'result is-bad';
        setText(message, refused);
      }
      announce(refused);
      return;
    }
    if (message) {
      message.className = 'result';
      setText(message, '');
    }
    showOnChart(row);
  }

  /* «Өнөөдрийн дохио»: today's announced signals from the journal (not the in-memory log with its replay). */
  function renderToday() {
    const job = panels.today;
    const data = job.data;
    const rows = data ? data.rows.filter(function (row) { return row && typeof row === 'object'; }) : [];
    let total = DASH;
    let split = job.error ? 'Өнөөдрийн тоог авч чадсангүй.' : 'Ачаалж байна';
    if (data) {
      let buy = 0;
      let sell = 0;
      for (const row of rows) {
        if (row.side === 'BUY') {
          buy += 1;
        } else if (row.side === 'SELL') {
          sell += 1;
        }
      }
      total = countOf(data.stats.total);
      const all = Number.isInteger(data.rows_total) ? data.rows_total : rows.length;
      split = buy + ' BUY · ' + sell + ' SELL' + (all > rows.length ? ' (эхний ' + rows.length + ' мөрөөр)' : '');
    }
    setText($('today-total'), total);
    setText($('today-split'), split);
    const tile = $('today-tile');
    if (tile) {
      tile.classList.toggle('is-stale', Boolean(job.error && data));
    }
    setText($('today-stale-text'), job.error ? (data ? staleWords(job) + '. ' : '') + panelErrorText(job.error) : '');
    show($('today-stale'), Boolean(job.error));
  }

  // ----- «Ажиглалт: E1» (GET /api/outcomes "shadow"; observed only, never announced)

  const SHADOW_ENOUGH = 100; // closed trades before any conclusion (the owner's rule of 2026-11-25)

  function shadowLine(label, stats) {
    const line = el('div');
    const closed = Number.isInteger(stats.n_closed) ? stats.n_closed : null;
    line.append(
      el('strong', null, label + ': '),
      'хаагдсан ' + (closed === null ? DASH : fmtCount(closed)) + ' · win rate ' + fmtPct(stats.win_rate) + ' · дундаж цэвэр R ',
      el('strong', 'tone-' + (toneOf(stats.avg_net_r) === 'zero' ? 'muted' : toneOf(stats.avg_net_r)), fmtR(stats.avg_net_r))
    );
    return line;
  }

  /*
   * The E1 decision rule's line (shadow.e1.prereg; docs/prereg/2026-12-21-e1-decision.md): counts only, never a
   * statistic. The state comes from the server (draft / frozen / changed, and the one offline evaluation's guard);
   * the page never evaluates anything. A wrong shape gives no line at all, and so does closed null (a feed other than
   * the rule's binance XAUUSDT M15, whose rows never enter it).
   */
  function shadowPreregLine(p) {
    if (!p || typeof p !== 'object' || ['draft', 'frozen', 'changed'].indexOf(p.state) < 0) {
      return null;
    }
    const excluded = p.excluded && typeof p.excluded === 'object' ? p.excluded : null;
    if (!Number.isInteger(p.gate) || !Number.isInteger(p.closed) || !excluded || !Number.isInteger(excluded.late_decided)) {
      return null;
    }
    const evaluated = p.evaluated;
    if (evaluated !== null && typeof evaluated !== 'object') {
      return null;
    }
    if (evaluated && evaluated.state === 'evaluated') {
      if (typeof evaluated.passed !== 'boolean') {
        return null;
      }
      return el(
        'div',
        'shadow-note',
        'Урьдчилан бүртгэсэн шалгалт хийгдсэн (нэг удаа; өгөгдлийн ихэнхийг харсны дараа тогтоосон дүрмээр): ' +
          (evaluated.passed
            ? 'ТЭНЦСЭН — зөвхөн энэ түүврийн нотолгоо, шууд дүрэм өөрчлөгдөхгүй.'
            : 'ТЭНЦЭЭГҮЙ — давуу тал харагдсангүй; E1 муу гэсэн нотолгоо биш.') +
          ' Дэлгэрэнгүй: docs/reports доторх «e1-decision» тайлан.'
      );
    }
    if (evaluated) {
      return evaluated.state === 'running'
        ? el('div', 'shadow-note', 'Нэг удаагийн шалгалт эхэлсэн боловч дүн бичигдээгүй: эзэмшигч шалгана.')
        : null;
    }
    if (p.state === 'changed') {
      return el('div', 'shadow-note', 'Урьдчилан бүртгэсэн дүрэм эсвэл түүний код өөрчлөгдсөн байна: энэ байдлаар шалгалт хийхгүй (эзэмшигч шалгана).');
    }
    if (p.state === 'draft') {
      return el('div', 'shadow-note', 'Шалгах дүрэм: эзэмшигч хараахан баталгаажуулаагүй (төсөл).');
    }
    const closed = p.closed;
    const gate = p.gate;
    // The frozen document's own caveat (its lines 3-4 and section 11), fixed words, no count typed in: in the text,
    // not only in the title, which a phone never shows.
    const seenFirst = ' Дүрмийг өгөгдлийн ихэнхийг харсны дараа тогтоосон: сохор шалгалт биш, харсан өгөгдлөөр ТЭНЦЭХ боломжгүй ' +
      '(docs/prereg/2026-12-21-e1-decision.md, 11-р хэсэг).';
    const line = el(
      'div',
      'shadow-note',
      (closed < gate
        ? 'Урьдчилан бүртгэсэн шалгалт: ' + fmtCount(closed) + ' / ' + fmtCount(gate) +
            ' хаагдсан (зөвхөн цагтаа шийдсэн дохио; 60 секундээс хойш шийдсэн ' + fmtCount(excluded.late_decided) +
            ' дохиог тусад нь тоолно, холихгүй). ' + fmtCount(gate) + ' хүрсний дараа эзэмшигч нэг удаа шалгана; түүнээс өмнө дүгнэлт хийхгүй.'
        : 'Урьдчилан бүртгэсэн шалгалт: ' + fmtCount(closed) + ' / ' + fmtCount(gate) +
            ' хаагдсан — хэмжээнд хүрсэн. Эзэмшигч нэг удаагийн шалгалтыг ажиллуулна; дүн гартал дүгнэлт хийхгүй.') + seenFirst
    );
    line.title = 'Лаа хаагдсанаас хойш 60 секундээс илүү хоцорч шийдсэн дохиог энэ шалгалтад тоолохгүй: E1-ийн симуляц ийм дохиог зарлагдахаас өмнө биелсэн гэж тооцож болох байсан.';
    return line;
  }

  /*
   * «Ажиглалт: E1» on «Судалгаа», from its own request (all time, announced signals only: the scope is said on the
   * card). Loading, a failure without data (with «Дахин оролдох») and a stale answer are each said in words.
   */
  function renderShadow() {
    const job = panels.e1;
    const box = $('out-shadow');
    if (!box) {
      return;
    }
    const e1 = job.data;
    const key = JSON.stringify([e1, job.error, job.okServer, state.offset]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    if (!e1) {
      box.replaceChildren(job.error ? panelErrorNode(job, 'E1 ажиглалтыг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    if (e1.announced !== false) {
      box.replaceChildren(el('div', 'empty', 'Серверийн хариу E1-ийг «зарлагдахгүй» гэж заагаагүй тул харуулахгүй.'));
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'E1 ажиглалтыг шинэчилж чадсангүй.'));
    }
    const tp = isNum(e1.tp_atr) ? e1.tp_atr.toFixed(1) : DASH;
    const head = el('div', 'shadow-head');
    head.append(el('span', null, 'Ажиглалт: ' + (typeof e1.label === 'string' ? e1.label : 'E1') + ' (TP ' + tp + ' ATR) · зарлагдахгүй'));
    const tag = el('span', 'tag tag-neutral', 'Зөвхөн хэмжилт');
    tag.title = 'Энэ хувилбар дохио үүсгэхгүй, өөрчлөхгүй; карт, мэдэгдэл, и-мэйл, графикийн тэмдэглэгээ байхгүй.';
    head.appendChild(tag);
    nodes.push(head);
    nodes.push(
      el(
        'div',
        'shadow-note',
        'Ижил дохио, зөвхөн TP-г холдуулсан: TP = ' + tp + ' × ATR, SL = ' + (isNum(e1.sl_atr) ? e1.sl_atr.toFixed(1) : DASH) +
          ' × ATR (одоогийн дүрэм TP = 2.0 × ATR). Зөвхөн танд зарласан дохиог тоолно.'
      )
    );
    if (!isNum(e1.started_at)) {
      nodes.push(el('div', null, 'Ажиглалт хараахан эхлээгүй: сервер дараагийн шинэчлэлээр эхлүүлнэ.'));
    } else {
      nodes.push(el('div', null, 'Эхэлсэн: ' + fmtDateTime(e1.started_at) + ' (' + zoneName() + '). Түүнээс өмнөх дохиог тоолохгүй.'));
      const stats = e1.stats && typeof e1.stats === 'object' ? e1.stats : {};
      const main = e1.main_stats_same_signals && typeof e1.main_stats_same_signals === 'object' ? e1.main_stats_same_signals : {};
      const rows = el('div', 'shadow-rows');
      rows.append(shadowLine('E1', stats), shadowLine('Одоогийн дүрэм (ижил дохио дээр)', main));
      nodes.push(rows);
      const closed = Number.isInteger(stats.n_closed) ? stats.n_closed : 0;
      nodes.push(
        el('div', 'shadow-note', 'Одоогоор ' + fmtCount(closed) + ' / ' + SHADOW_ENOUGH + ' хаагдсан (бүх хугацаа, зөвхөн зарласан дохио; интервал тооцоогүй · n = ' + fmtCount(closed) + ').')
      );
      const pl = shadowPreregLine(e1.prereg);
      if (pl) {
        nodes.push(pl);
      }
    }
    nodes.push(
      el('div', null, 'Энэ нь баталгаа биш: шинэ өгөгдөл цуглуулж байна. Хангалттай (100-аас дээш хаагдсан) болохоос өмнө дүгнэлт хийхгүй.')
    );
    nodes.push(
      el(
        'div',
        'shadow-note',
        'Яагаад: урьдчилан бүртгэсэн 2 судалгаанд 33 хувилбараас аль нь ч тэнцээгүй; E1 хамгийн өндөр дундажтай байсан ч мөн тэнцээгүй.'
      )
    );
    box.replaceChildren.apply(box, nodes);
  }

  // ----- «Зэрэглэлээр» (GET /api/stats "by_grade"; /api/outcomes has no grade filter, so the split is the server's)

  /*
   * GET /api/stats answers 200 with by_grade {available: false, reason: "journal_unavailable"} when the journal cannot
   * be read. That is a failure of this request, not an answer: thrown as one (the code says why), so the last good
   * table stays, marked «Хуучирсан» with «Дахин оролдох», and without one the error line shows (never «no grades»).
   */
  function takeGrades(body) {
    const block = body && typeof body === 'object' ? body.by_grade : null;
    if (!block || typeof block !== 'object' || typeof block.available !== 'boolean') {
      throw new Error('stats: not the expected answer');
    }
    if (block.available !== true) {
      const failure = new Error('stats: by_grade not available');
      failure.status = 503;
      failure.code = typeof block.reason === 'string' && block.reason.length <= 40 ? block.reason : 'journal_unavailable';
      throw failure;
    }
    if (block.grades !== undefined && (block.grades === null || typeof block.grades !== 'object')) {
      throw new Error('stats: not the expected answer');
    }
    panels.grades.data = block;
  }

  /* "мэдээ саармаг 2 · AI нэгтгэл байхгүй 1": a grade's stored reasons, counted. */
  function gradeReasonsText(reasons) {
    if (!reasons || typeof reasons !== 'object') {
      return DASH;
    }
    const parts = [];
    for (const code of Object.keys(reasons)) {
      const count = reasons[code];
      if (Number.isInteger(count) && count > 0) {
        parts.push((pick(GRADE_REASONS, code) || 'шалтгаан тодорхойгүй') + ' ' + fmtCount(count));
      }
    }
    return parts.length ? parts.join(' · ') : DASH;
  }

  function gradeHeadCell(text, title) {
    const th = el('th', null, text);
    th.scope = 'col';
    th.title = title;
    return th;
  }

  function renderGrades() {
    const job = panels.grades;
    const box = $('out-grades');
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.okServer, state.offset]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    const nodes = [];
    const head = el('div', 'shadow-head');
    head.appendChild(el('span', null, 'Зэрэглэлээр: зарласан дохионы симуляц'));
    const tag = el('span', 'tag tag-neutral', 'Бүх хугацаа');
    tag.title = '«Дохионы түүх» дэлгэцийн хугацаа, BUY / SELL, гарлын шүүлтүүр энд хамаарахгүй: зөвхөн танд зарласан дохио, бүх хугацаа.';
    head.appendChild(tag);
    nodes.push(head);
    box.classList.toggle('is-stale', Boolean(data && job.error));
    if (!data) {
      nodes.push(job.error ? panelErrorNode(job, 'Зэрэглэлийн статистикийг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
    } else {
      if (job.error) {
        nodes.push(staleNode(job, 'Зэрэглэлийн статистикийг шинэчилж чадсангүй, доорх нь өмнөх хариу.'));
      }
      const started = isNum(data.grades_started_at) ? fmtDateTime(data.grades_started_at) + ' (' + zoneName() + ')' : null;
      const legacy = Number.isInteger(data.legacy_signals) ? data.legacy_signals : 0;
      nodes.push(
        el(
          'div',
          'shadow-note',
          'Зэрэглэлийг зөвхөн одооноос хэмжинэ' + (started ? ': ' + started + '-аас хойш шийдэгдсэн дохио.' : '.') +
            (legacy > 0 ? ' Түүнээс өмнөх ' + fmtCount(legacy) + ' дохио (зэрэглэл эхлэхээс өмнөх, B) тоологдохгүй.' : '')
        )
      );
      const graded = Number.isInteger(data.graded_signals) ? data.graded_signals : 0;
      const grades = data.grades && typeof data.grades === 'object' ? data.grades : {};
      if (graded === 0) {
        nodes.push(el('div', 'empty', 'Зэрэглэлтэй зарласан дохио хараахан алга.'));
      } else {
        const table = el('table', 'table grade-table');
        const thead = el('thead');
        const hr = el('tr');
        hr.append(
          gradeHeadCell('Зэрэглэл', 'Дохио шийдэгдэх үед тогтоосон зэрэглэл'),
          gradeHeadCell('Дохио', 'Энэ зэрэглэлтэй зарласан дохионы тоо'),
          gradeHeadCell('Хаагдсан', 'Ашигтай + алдагдалтай + тэнцсэн'),
          gradeHeadCell('Win rate', 'Хаагдсан дохионы ашигтайн хувь'),
          gradeHeadCell('Дундаж цэвэр R', 'Хаагдсан дохионы зардал хассан дундаж R'),
          gradeHeadCell('Шалтгаан', 'Зэрэглэлийн хадгалсан шалтгаан, тоогоор')
        );
        thead.appendChild(hr);
        const tbody = el('tbody');
        for (const letter of GRADE_LETTERS) {
          const item = pick(grades, letter);
          const stats = item && item.stats && typeof item.stats === 'object' ? item.stats : {};
          const tr = el('tr');
          const mark = el('span', 'grade-mark', letter);
          mark.setAttribute('data-grade', letter);
          const r = el('span', 'tone-' + (toneOf(stats.avg_net_r) === 'zero' ? 'muted' : toneOf(stats.avg_net_r)), fmtR(stats.avg_net_r));
          tr.append(
            cell('grade-cell', mark),
            cell('num', countOf(stats.total)),
            cell('num', countOf(stats.n_closed)),
            cell('num', fmtPct(stats.win_rate)),
            cell('num', r),
            cell('', gradeReasonsText(item && item.reasons))
          );
          tbody.appendChild(tr);
        }
        table.append(thead, tbody);
        const wrap = el('div', 'table-wrap');
        wrap.appendChild(table);
        nodes.push(wrap);
        // The server gives counts, rates and averages per grade, no interval: n is said, nothing is made up.
        const closed = GRADE_LETTERS.map(function (letter) {
          const item = pick(grades, letter);
          const stats = item && item.stats && typeof item.stats === 'object' ? item.stats : {};
          return letter + ' n = ' + countOf(stats.n_closed);
        });
        nodes.push(el('div', 'shadow-note', 'Интервал тооцоогүй · хаагдсан ' + closed.join(', ') + '.'));
      }
      nodes.push(
        el('div', 'shadow-note', 'Зэрэглэл нь амжилтын магадлал биш: зэрэглэл үр дүнтэй холбоотой эсэхийг хангалттай хаагдсан дохио цугласны дараа л мэднэ.')
      );
    }
    box.replaceChildren.apply(box, nodes);
    show(box, true);
  }

  // ----- «Дохионы чанар» (GET /api/quality: S1 «Swing-ийн эхний дохио» beside the live rule C0; observed only)

  /*
   * The S1 experiment of 2026-12-10 (pre-registered: docs/prereg/2026-12-10-s1-swing-first.md). Of the live rule's (C0)
   * announced signals, S1 keeps the first one of its side after a new M15 swing of that side is confirmed (a new swing
   * low for BUY, a new swing high for SELL); its levels, outcomes and cost are C0's own. S1 is never announced: no card,
   * notification, e-mail, chart marker or tab title, and nothing here touches one. The server computes every number
   * (journal.quality_body); the page draws them as given, checks the answer's whole shape first (a wrong shape is a
   * failure, never empty or 0) and draws nothing unless the answer says announced === false. Asked for while
   * «Судалгаа» shows (like E1), all time and both sides.
   */
  const QUALITY_URL = '/api/quality?period=all&side=all';
  const QUALITY_COSTS = ['0.30', '0.60']; // the stats' cost keys: $0.30 (primary) and $0.60 (stress), the answer's costs
  const QUALITY_COUNTS = ['opportunities', 'selected', 'entered', 'tp', 'sl', 'expired', 'no_entry', 'open', 'ambiguous', 'closed'];
  // «Бусад төлөв», in the column header's order.
  const QUALITY_OTHERS = [
    ['no_entry', 'оролтгүй'],
    ['open', 'нээлттэй'],
    ['expired', 'хугацаа дууссан'],
    ['ambiguous', 'дараалал тодорхойгүй'],
  ];
  // The rows the server left out of both samples, each counted apart (never blended into C0 or S1).
  const QUALITY_EXCLUDED = [
    ['late', 'хоцорсон'],
    ['replay', 'дахин тооцсон'],
    ['no_diag', 'оношилгооны мөргүй'],
    ['index_incomplete', 'swing-ийн тоолол бүрэн бус'],
    ['pre_fix_late_fill', 'хоцорсон оролтын засвараас өмнөх'],
  ];

  function qualityObject(value) {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
  }

  function qualityCount(value) {
    return Number.isInteger(value) && value >= 0;
  }

  function qualityNumber(value) {
    return value === null || isNum(value);
  }

  function qualityShare(value) {
    return value === null || (isNum(value) && value >= 0 && value <= 1);
  }

  /* A Stats block: whole counts; closed = TP + SL + expired; win = TP / closed (no rate while nothing closed); a number
     or null per cost for the average net R, the R per opportunity and the drawdown. */
  function qualityStatsShape(stats) {
    if (!qualityObject(stats) || !QUALITY_COUNTS.every(function (name) { return qualityCount(stats[name]); })) {
      return false;
    }
    if (stats.closed !== stats.tp + stats.sl + stats.expired) {
      return false;
    }
    const win = stats.win;
    if (!qualityObject(win) || win.num !== stats.tp || win.den !== stats.closed) {
      return false;
    }
    if (win.den === 0 ? win.rate !== null : !(isNum(win.rate) && win.rate >= 0 && win.rate <= 1)) {
      return false;
    }
    return ['avg_net_r', 'r_per_opportunity', 'max_drawdown_r'].every(function (name) {
      const values = stats[name];
      return qualityObject(values) && QUALITY_COSTS.every(function (cost) { return qualityNumber(values[cost]); });
    });
  }

  /* The forward or the pre-start block: C0, S1 and the skipped rows, the days and the signals per day. */
  function qualityBlockShape(block) {
    return (
      qualityObject(block) &&
      ['c0', 's1', 'skipped'].every(function (name) { return qualityStatsShape(block[name]); }) &&
      qualityCount(block.days) &&
      qualityObject(block.per_day) && qualityNumber(block.per_day.c0) && qualityNumber(block.per_day.s1)
    );
  }

  function qualityIntervalShape(value) {
    return qualityObject(value) && qualityNumber(value.mean) && qualityNumber(value.lo) && qualityNumber(value.hi);
  }

  /* The frozen evaluation: null until the server wrote it once, then always the same object. */
  function qualityEvaluationShape(e) {
    if (e === null) {
      return true;
    }
    const stress = qualityObject(e) ? e['stress_0.60'] : null;
    return (
      qualityObject(e) && isNum(e.computed_at) && (e.prereg_sha256 === null || typeof e.prereg_sha256 === 'string') &&
      isNum(e.cost) && qualityCount(e.days) &&
      qualityObject(e.n_closed) && qualityCount(e.n_closed.c0) && qualityCount(e.n_closed.s1) &&
      ['c0', 's1', 's1_per_opportunity', 'diff'].every(function (name) { return qualityIntervalShape(e[name]); }) &&
      qualityObject(stress) && ['c0', 's1', 'diff'].every(function (name) { return qualityIntervalShape(stress[name]); }) &&
      typeof e.passed === 'boolean' && typeof e.rule === 'string'
    );
  }

  /*
   * A GET /api/quality answer checked before anything is drawn from it: the label, the period and side asked for, the
   * definition, the pre-registration, the costs, the forward block (with its progress, the TP-first count and the
   * evaluation), the pre-start block or null, the excluded counts and the breakdown. Anything else throws, so
   * runPanelJob keeps it as a failure (with «Дахин оролдох»), never as empty or 0.
   */
  function qualityAnswer(body) {
    const top =
      qualityObject(body) && body.label === 'simulation' && typeof body.announced === 'boolean' &&
      body.period === 'all' && body.side === 'all' && qualityNumber(body.started_at) &&
      qualityObject(body.definition) && body.definition.name === 'S1' &&
      Number.isInteger(body.definition.k) && body.definition.k > 0 &&
      qualityObject(body.prereg) && typeof body.prereg.file === 'string' && body.prereg.file !== '' &&
      (body.prereg.sha256 === null || typeof body.prereg.sha256 === 'string') &&
      Number.isInteger(body.prereg.min_closed_s1) && body.prereg.min_closed_s1 > 0 &&
      Array.isArray(body.costs) && body.costs.length === 2 && body.costs[0] === 0.3 && body.costs[1] === 0.6;
    const f = top ? body.forward : null;
    const forward =
      qualityBlockShape(f) &&
      qualityObject(f.progress) && qualityCount(f.progress.n_closed_s1) &&
      Number.isInteger(f.progress.needed) && f.progress.needed > 0 &&
      qualityObject(f.tp_first) && qualityCount(f.tp_first.n) &&
      Number.isInteger(f.tp_first.needed) && f.tp_first.needed > 0 && qualityShare(f.tp_first.rate) &&
      qualityEvaluationShape(f.evaluation);
    const pre = forward ? body.pre_start : undefined;
    const rest =
      (pre === null || (qualityBlockShape(pre) && qualityCount(pre.rows))) &&
      qualityObject(body.excluded) &&
      QUALITY_EXCLUDED.every(function (pair) { return qualityCount(body.excluded[pair[0]]); }) &&
      qualityObject(body.breakdown);
    if (!top || !forward || !rest) {
      throw new Error('quality: not the expected answer');
    }
    return body;
  }

  function takeQuality(body) {
    panels.quality.data = qualityAnswer(body);
  }

  /* «12/20 (60.0%)»: TP over closed trades, as the server counted them. */
  function qualityWin(win) {
    return fmtCount(win.num) + '/' + fmtCount(win.den) + ' (' + fmtPct(win.rate) + ')';
  }

  function qualityR(value) {
    return el('span', 'tone-' + (toneOf(value) === 'zero' ? 'muted' : toneOf(value)), fmtR(value));
  }

  /* The deepest fall of the cumulative net R: a size, so no sign. */
  function qualityDrawdown(value) {
    return isNum(value) ? Math.abs(value).toFixed(2) + ' R' : DASH;
  }

  /* «1 / 0 / 2 / 0»: no entry / open / expired / order unknown. */
  function qualityOthers(stats) {
    return QUALITY_OTHERS.map(function (pair) { return fmtCount(stats[pair[0]]); }).join(' / ');
  }

  function qualityOthersSum(stats) {
    return QUALITY_OTHERS.reduce(function (sum, pair) { return sum + stats[pair[0]]; }, 0);
  }

  /* C0 and S1 side by side, inside a wrapper that scrolls sideways on a phone (the row names stay in view). */
  function qualityTable(block, label) {
    const table = el('table', 'table quality-table');
    const thead = el('thead');
    const hr = el('tr');
    const others = gradeHeadCell(
      'Бусад төлөв',
      'Оролтгүй дууссан / нээлттэй (эсвэл орохыг хүлээж буй) / хугацаа дууссан (TP, SL-ийн алинд нь ч хүрээгүй) / ' +
        'дараалал тодорхойгүй (TP, SL-ийн аль нь түрүүлснийг M1 лаагаар ч тогтоож чадаагүй)'
    );
    others.className = 'quality-others';
    others.appendChild(el('span', 'quality-th-sub', QUALITY_OTHERS.map(function (pair) { return pair[1]; }).join(' / ')));
    hr.append(
      gradeHeadCell('Дүрэм', 'C0 = одоогийн дүрэм; S1 = түүний дохионоос swing батлагдсаны дараах эхний дохио'),
      gradeHeadCell('Нийт боломж', 'Түүвэр дэх одоогийн дүрмийн (C0) бүх дохио'),
      gradeHeadCell('Сонгосон дохио', 'Энэ дүрмийн сонгосон дохио'),
      gradeHeadCell('Оролт үүссэн', 'Үнэ оролтын бүсэд орж, симуляцад арилжаа нээгдсэн'),
      gradeHeadCell('TP', 'TP-д хүрч хаагдсан'),
      gradeHeadCell('SL', 'SL-д хүрч хаагдсан'),
      others,
      gradeHeadCell('Win rate', 'TP / хаагдсан (TP + SL + хугацаа дууссан)'),
      gradeHeadCell('Дундаж цэвэр R ($0.30)', 'Хаагдсан арилжааны дундаж R, нэг унцад $0.30 зардал хассан'),
      gradeHeadCell('Дундаж цэвэр R ($0.60)', 'Хаагдсан арилжааны дундаж R, нэг унцад $0.60 зардал хассан (стресс)'),
      gradeHeadCell('Хамгийн их уналт ($0.30)', 'Хаагдсан цагийн дарааллаар хуримтлагдсан цэвэр R-ийн хамгийн их уналт')
    );
    thead.appendChild(hr);
    const tbody = el('tbody');
    const rows = [['Одоогийн дүрэм (C0)', block.c0], ['Swing-ийн эхний дохио (S1)', block.s1]];
    for (const row of rows) {
      const stats = row[1];
      const tr = el('tr');
      const name = el('th', null, row[0]);
      name.scope = 'row';
      tr.append(
        name,
        cell('num', countOf(stats.opportunities)),
        cell('num', countOf(stats.selected)),
        cell('num', countOf(stats.entered)),
        cell('num', countOf(stats.tp)),
        cell('num', countOf(stats.sl)),
        cell('num', qualityOthers(stats)),
        cell('num', qualityWin(stats.win)),
        cell('num', qualityR(stats.avg_net_r['0.30'])),
        cell('num', qualityR(stats.avg_net_r['0.60'])),
        cell('num', qualityDrawdown(stats.max_drawdown_r['0.30']))
      );
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap quality-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', label);
    wrap.tabIndex = 0; // a keyboard can scroll it sideways
    wrap.appendChild(table);
    return wrap;
  }

  function qualityPerDay(value) {
    return isNum(value) ? value.toFixed(2) : DASH;
  }

  function qualityCallout(question, answer, note) {
    const box = el('div', 'quality-callout');
    box.append(el('strong', 'quality-q', question), el('div', 'quality-a', answer));
    if (note) {
      box.appendChild(el('div', 'shadow-note', note));
    }
    return box;
  }

  function qualityCallouts(block) {
    const box = el('div', 'quality-callouts');
    const skipped = block.skipped;
    box.append(
      // Under one elapsed day the server gives no per-day value (null): say so instead of «— / өдөр … 0 өдрийн».
      block.per_day.c0 === null || block.per_day.s1 === null
        ? qualityCallout(
            'Нэг өдөрт хэдэн дохио үлдэв?',
            'Нэг өдөр хараахан болоогүй',
            'C0 ' + fmtCount(block.c0.selected) + ', S1 ' + fmtCount(block.s1.selected) + ' дохио одоогоор.'
          )
        : qualityCallout(
            'Нэг өдөрт хэдэн дохио үлдэв?',
            'C0 ' + qualityPerDay(block.per_day.c0) + ' / өдөр · S1 ' + qualityPerDay(block.per_day.s1) + ' / өдөр',
            fmtCount(block.days) + ' өдрийн дунджаар.'
          ),
      qualityCallout(
        'Алгассан дохионоос хэд нь TP, хэд нь SL хүрэв?',
        'TP ' + fmtCount(skipped.tp) + ', SL ' + fmtCount(skipped.sl) + ', бусад ' + fmtCount(qualityOthersSum(skipped)) +
          ' (' + QUALITY_OTHERS.map(function (pair) { return pair[1] + ' ' + fmtCount(skipped[pair[0]]); }).join(' / ') + ')',
        'Алгассан = C0 зарласан ч S1 сонгоогүй дохио (тухайн swing-ийн 2 дахь болон түүнээс хойших).'
      )
    );
    return box;
  }

  /* Two different questions, never one number: reaching a level (the analysis card's model, shown there only) and TP
     before SL once a trade is open (S1's own count, a rate only once the server gives one). */
  function qualityProbabilities(tpFirst) {
    const box = el('div', 'quality-probs');
    const zone = el('div');
    zone.append(
      el('strong', null, 'Бүсэд хүрэх магадлал: '),
      '«Шууд самбар» дэлгэцийн «Зах зээлийн шинжилгээ» картын «Зорилт ба хүрэх магадлал» хэсэгт (үнэ тухайн түвшинд хүрэх загвар). ' +
        'Энд тоо харуулахгүй: энэ нь доорх магадлалаас өөр асуулт.'
    );
    const first = el('div');
    first.append(
      el('strong', null, 'Оролт үүссэний дараа TP түрүүлж хүрэх магадлал: '),
      isNum(tpFirst.rate)
        ? fmtPct(tpFirst.rate) + ' (S1, TP / (TP + SL), n = ' + fmtCount(tpFirst.n) + '; интервал тооцоогүй)'
        : 'Өгөгдөл цуглуулж байна (' + fmtCount(tpFirst.n) + ' / ' + fmtCount(tpFirst.needed) + ')'
    );
    box.append(zone, first);
    return box;
  }

  function qualityProgress(progress) {
    const box = el('div', 'quality-progress');
    const words = fmtCount(progress.n_closed_s1) + ' / ' + fmtCount(progress.needed) + ' хаагдсан S1';
    const bar = el('progress');
    bar.max = progress.needed;
    bar.value = Math.min(progress.n_closed_s1, progress.needed);
    bar.setAttribute('aria-label', words);
    box.append(el('strong', 'quality-progress-text', words), bar);
    return box;
  }

  /* "+0.05 R [−0.03 … +0.12]": the mean with the server's 95% interval (none is made up). */
  function qualityInterval(value) {
    const range = fmtInterval([value.lo, value.hi], function (v) { return fmtSigned(v, 2); });
    return fmtR(value.mean) + (range ? ' ' + range : '');
  }

  function qualityHash(sha) {
    return typeof sha === 'string' && /^[0-9a-f]{12}/i.test(sha) ? sha.slice(0, 12).toLowerCase() : null;
  }

  /* The pre-registered evaluation, only as the server stored it (once, when the forward sample first had enough). */
  function qualityEvaluation(e, needed, sha) {
    const box = el('div', 'quality-eval');
    box.appendChild(el('h3', 'quality-sub', 'Урьдчилан бүртгэсэн үнэлгээ'));
    if (e === null) {
      box.appendChild(
        el(
          'div',
          'shadow-note',
          'Хараахан хийгээгүй. ' + fmtCount(needed) + ' хаагдсан S1 цугласны дараа сервер нэг удаа, урьдчилан бүртгэсэн дүрмээр ' +
            'тооцож хадгална; дараа нь дахин тооцохгүй.'
        )
      );
      return box;
    }
    const cost = '$' + e.cost.toFixed(2);
    box.appendChild(
      el(
        'div',
        null,
        'Нэг удаа тооцож хадгалсан: ' + fmtDateTime(e.computed_at) + ' (' + zoneName() + ') · зардал ' + cost + ' · ' +
          fmtCount(e.days) + ' өдөр · хаагдсан C0 ' + fmtCount(e.n_closed.c0) + ', S1 ' + fmtCount(e.n_closed.s1) + '.'
      )
    );
    const list = el('ul', 'quality-eval-list');
    const lines = [
      ['C0, нэг арилжаанд', e.c0],
      ['S1, нэг арилжаанд', e.s1],
      ['S1, C0-ийн нэг боломжид', e.s1_per_opportunity],
      ['Ялгаа S1 ' + MINUS + ' C0', e.diff],
    ];
    for (const line of lines) {
      const item = el('li');
      item.append(el('strong', null, line[0] + ': '), qualityInterval(line[1]));
      list.appendChild(item);
    }
    box.appendChild(list);
    const stress = e['stress_0.60'];
    box.appendChild(
      el(
        'div',
        'shadow-note',
        'Стресс ($0.60): C0 ' + qualityInterval(stress.c0) + ' · S1 ' + qualityInterval(stress.s1) + ' · ялгаа ' + qualityInterval(stress.diff) + '.'
      )
    );
    box.appendChild(
      el(
        'div',
        'shadow-note',
        'Дундаж цэвэр R ба 95% интервал (UTC өдрөөр бүлэглэсэн bootstrap). Тэнцэх дүрэм: ' + cost + ' зардлаар S1-ийн доод хязгаар ' +
          '0-ээс их, мөн S1 ' + MINUS + ' C0 ялгааны доод хязгаар 0-ээс их.'
      )
    );
    const verdict = el('div', 'quality-verdict');
    verdict.append(
      el('strong', null, 'Дүн: '),
      e.passed
        ? 'урьдчилан бүртгэсэн дүрмээр тэнцсэн. Шууд дүрэм үүгээр өөрчлөгдөхгүй: эзэн шийдэх хүртэл S1 зөвхөн ажиглалт хэвээр.'
        : 'урьдчилан бүртгэсэн дүрмээр тэнцээгүй. Шууд дүрэм өөрчлөгдөхгүй.'
    );
    box.appendChild(verdict);
    const then = qualityHash(e.prereg_sha256);
    const now = qualityHash(sha);
    if (then && now && then !== now) {
      box.appendChild(el('div', 'tone-warn', 'Анхаар: үнэлгээний үеийн бүртгэлийн SHA-256 (' + then + '…) одоогийнхоос (' + now + '…) өөр.'));
    }
    return box;
  }

  function renderQuality() {
    const job = panels.quality;
    const box = $('quality-body');
    if (!box) {
      return;
    }
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.okServer, state.offset]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    box.classList.toggle('is-stale', Boolean(data && job.error && data.announced === false));
    if (!data) {
      box.replaceChildren(job.error ? panelErrorNode(job, 'Дохионы чанарыг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    if (data.announced !== false) {
      // An observation is never drawn from an answer that does not say it is unannounced.
      const refused = el('div', 'empty', 'Серверийн хариу S1-ийг «зарлагдахгүй» гэж заагаагүй тул харуулахгүй.');
      box.replaceChildren.apply(box, job.error ? [panelErrorNode(job, 'Дохионы чанарыг шинэчилж чадсангүй.'), refused] : [refused]);
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Дохионы чанарыг шинэчилж чадсангүй, доорх нь өмнөх хариу.'));
    }
    const head = el('div', 'shadow-head');
    head.appendChild(el('span', null, 'Ажиглалт: S1 ' + DASH + ' Swing-ийн эхний дохио · зарлагдахгүй'));
    const tag = el('span', 'tag tag-warn', 'Симуляц');
    tag.title = 'Эх үүсвэрийн лаагаар тооцсон үр дүн: бодит арилжаа биш. S1 дохио үүсгэхгүй, өөрчлөхгүй; карт, мэдэгдэл, и-мэйл, графикийн тэмдэглэгээ байхгүй.';
    head.appendChild(tag);
    nodes.push(head);
    nodes.push(
      el(
        'p',
        'quality-def',
        'S1 нь одоогийн дүрмийн (C0) дохионоос зөвхөн swing батлагдсаны дараах эхний дохиог авна: BUY-д шинэ батлагдсан M15 swing low ' +
          '(ёроол), SELL-д шинэ батлагдсан M15 swing high (оргил) гарсны дараах тухайн чиглэлийн эхний дохио. Swing нь хоёр талынхаа ' +
          data.definition.k + ' лаанаас нам (эсвэл өндөр) лаа бөгөөд дараагийн ' + data.definition.k + ' лаа хаагдахад батлагдана. ' +
          'Оролтын бүс, TP, SL, хүчинтэй хугацаа, зардал C0-той яг адил; S1 зөвхөн дохио сонгоно.'
      )
    );
    const forward = data.forward;
    if (!isNum(data.started_at)) {
      nodes.push(el('div', null, 'Ажиглалт хараахан эхлээгүй: сервер шинэ журналаар анх ажиллахдаа эхлүүлнэ.'));
    } else {
      nodes.push(
        el(
          'div',
          null,
          'Эхэлсэн: ' + fmtDateTime(data.started_at) + ' (' + zoneName() + '). Түүнээс хойш шийдэгдэж танд зарласан дохиог л тоолно; ' +
            'хоцорсон, дахин тооцсон дохиог тоолохгүй.'
        )
      );
    }
    if (forward.c0.opportunities === 0) {
      nodes.push(el('div', 'empty', 'Хоосон: ажиглалт эхэлснээс хойш тоологдох зарласан дохио хараахан алга.'));
    } else {
      nodes.push(qualityTable(forward, 'C0 ба S1-ийн харьцуулалт, ажиглалт эхэлснээс хойш'));
      nodes.push(qualityCallouts(forward));
    }
    nodes.push(qualityProbabilities(forward.tp_first));
    nodes.push(qualityProgress(forward.progress));
    const left = QUALITY_EXCLUDED.map(function (pair) { return pair[1] + ' ' + fmtCount(data.excluded[pair[0]]); });
    nodes.push(el('div', 'shadow-note', 'Тооцоонд ороогүй: ' + left.join(', ') + '. Гарал бүрийг тусад нь тоолно, хольдоггүй.'));
    const pre = data.pre_start;
    if (pre !== null) {
      const block = el('div', 'quality-pre');
      block.appendChild(el('h3', 'quality-sub', 'Эхлэхээс өмнөх амьд дохио (тайлбар, баталгаа биш)'));
      if (pre.rows === 0) {
        block.appendChild(el('div', 'empty', 'Хоосон: эхлэхээс өмнөх, оношилгооны мөртэй ба swing-ийн тоолол бүрэн зарласан дохио алга.'));
      } else {
        block.appendChild(qualityTable(pre, 'C0 ба S1, ажиглалт эхлэхээс өмнөх амьд дохио'));
        // pre_start.rows is a subset (journal.split_samples): live rows with a diagnostics row, an s1 value and an
        // outcome not filled before the late-fill fix. The rest are counted in the «Тооцоонд ороогүй» line above.
        block.appendChild(
          el(
            'div',
            'shadow-note',
            'Ажиглалт эхлэхээс өмнө танд зарласан дохионы зөвхөн нэг хэсэг: оношилгооны мөртэй, swing-ийн тоолол бүрэн, ' +
              'хоцорсон оролтын засвараас өмнөх биш ' + fmtCount(pre.rows) + ' дохио, ' + fmtCount(pre.days) + ' өдөр (C0 ' +
              qualityPerDay(pre.per_day.c0) + ' / өдөр · S1 ' + qualityPerDay(pre.per_day.s1) + ' / өдөр). ' +
              'Бусад зарласан дохио дээрх «Тооцоонд ороогүй» мөрөнд (оношилгооны мөргүй, swing-ийн тоолол бүрэн бус, ' +
              'хоцорсон оролтын засвараас өмнөх) тоологдоно: оношилгоог зөвхөн серверийн санах ойн лааны хүрээнд байгаа ' +
              'дохиод нөхөж бичдэг. Урьдчилан бүртгэсэн түүвэр биш: үнэлгээнд орохгүй.'
          )
        );
      }
      nodes.push(block);
    }
    nodes.push(qualityEvaluation(forward.evaluation, forward.progress.needed, data.prereg.sha256));
    const hash = qualityHash(data.prereg.sha256);
    nodes.push(
      el(
        'div',
        'shadow-note',
        'Урьдчилсан бүртгэл: ' + data.prereg.file + ' (docs/prereg) · SHA-256 ' + (hash ? hash + '…' : 'файл олдсонгүй') +
          ' · босго ' + fmtCount(data.prereg.min_closed_s1) + ' хаагдсан S1.'
      )
    );
    nodes.push(
      el(
        'div',
        'quality-honest',
        'Энэ нь баталгаа биш: симуляц, бодит арилжаа биш. ' + fmtCount(forward.progress.needed) + ' хаагдсан S1 цуглахаас өмнө дүгнэлт ' +
          'хийхгүй. Шууд дүрэм (C0) өөрчлөгдөөгүй: S1 зарлагдахгүй, зөвхөн хэмжинэ.'
      )
    );
    box.replaceChildren.apply(box, nodes);
  }

  function renderOutFilters() {
    for (const button of $('out-period').querySelectorAll('[data-period]')) {
      button.setAttribute('aria-pressed', button.getAttribute('data-period') === panels.period ? 'true' : 'false');
    }
    for (const button of $('out-side').querySelectorAll('[data-side]')) {
      button.setAttribute('aria-pressed', button.getAttribute('data-side') === panels.side ? 'true' : 'false');
    }
    for (const button of $('out-origin').querySelectorAll('[data-origin]')) {
      button.setAttribute('aria-pressed', button.getAttribute('data-origin') === panels.origin ? 'true' : 'false');
    }
  }

  function chooseOutFilter(period, side, origin) {
    if (PERIODS.indexOf(period) === -1 || SIDES.indexOf(side) === -1 || ORIGINS.indexOf(origin) === -1) {
      return;
    }
    if (period === panels.period && side === panels.side && origin === panels.origin) {
      return;
    }
    const recordGone = period !== panels.period || side !== panels.side; // the record holds every origin: kept for those
    // Only the filter that changed is the reader's choice: a default he never touched is not stored with it.
    if (period !== panels.period) {
      writeStore(STORE.outPeriod, period);
    }
    if (side !== panels.side) {
      writeStore(STORE.outSide, side);
    }
    if (origin !== panels.origin) {
      writeStore(STORE.outOrigin, origin);
    }
    panels.period = period;
    panels.side = side;
    panels.origin = origin;
    renderOutFilters();
    const out = panels.out;
    out.data = null; // the old filter's numbers must not stand under the new buttons
    out.error = null; // nor the old filter's error: "loading" until this choice is answered
    out.retryAt = 0;
    out.viewKey = '';
    out.rows = null; // nor its rows: the new filter starts from its own page 1
    out.cursor = null;
    out.extra = false;
    out.listTotal = null;
    out.loadedAt = null;
    out.note = '';
    const more = panels.outMore;
    more.seq += 1; // a «Цааш» of the old filter still on its way is dropped
    more.busy = false;
    more.error = null;
    if (recordGone) {
      const rec = panels.outRecord; // nor the old filter's extra measures, nor their error
      rec.data = null;
      rec.error = null;
      rec.retryAt = 0;
      rec.viewKey = '';
    }
    safe(renderOutcomes);
    safe(renderOutRecord);
    safe(panelTick);
  }

  // ----- «Таамаг» ба «Таамгийн бүртгэл» (GET /api/ledger/latest, GET /api/ledger)

  /*
   * The prediction ledger (backend/app/ledger.py; docs/WEB.md "The prediction ledger"). At each closed M15 candle the
   * server writes, once, what each model says about the price 15 min, 1 h, 4 h and 24 h ahead; after each horizon it
   * scores the row once from the same feed's closed candle, beside the climatology baseline («Энгийн давтамж»), under a
   * reading rule frozen before the first row. The page computes no statistic: it formats what the server sent. It
   * refuses an answer of another feed and one that contradicts itself (a probability triple that does not sum to 1,
   * hits over n, a share that is not inside / n, percentiles out of order, a pass without the numbers that make it
   * one). A pass is «шалгуур давсан», never a confirmation. Measurement only: nothing here reaches a signal, a card, an
   * e-mail, a notification or the chart. The level-hit record beside it (GET /api/analysis "live_record") is that
   * model's own, under its own rule, and is never added to these numbers.
   */
  const LEDGER_LATEST_URL = '/api/ledger/latest';
  const LEDGER_URL = '/api/ledger';
  const LEVELREC_URL = '/api/analysis?window=1h'; // its "live_record" holds all three windows whatever window= says
  const LEDGER_HORIZONS = ['15m', '1h', '4h', '24h'];
  const LEDGER_SECONDS = { '15m': 900, '1h': 3600, '4h': 14400, '24h': 86400 };
  const LEDGER_WORDS = { '15m': '15 минут', '1h': '1 цаг', '4h': '4 цаг', '24h': '24 цаг' };
  const LEDGER_OF = { '15m': '15 минутын', '1h': '60 минутын', '4h': '4 цагийн', '24h': '24 цагийн' };
  // The three classes: glyph, word and colour together (the word and the number carry the meaning, never the colour).
  const LEDGER_CLASSES = [['up', '▲', 'Өсөх', 'tone-up'], ['neutral', '■', 'Саармаг', 'tone-muted'], ['down', '▼', 'Буурах', 'tone-down']];
  const LEDGER_MODELS = { climatology: 'Энгийн давтамж (сүүлийн 90 хоног)', ridge_m15: 'M15 таамаг (60 минутын загвар)' };
  const LEDGER_DIRECTIONS = { up: 'өсөх', down: 'буурах', flat: 'тодорхойгүй' };
  const LEDGER_REFERENCES = { climatology: 'энгийн давтамж', thirds: 'гуравны нэг' };
  const LEDGER_MIN_BIN_N = 100; // core.ledger.MIN_BIN_N: a measured-beside frequency is shown from this many rows on
  // Why no row is written (writer.reason, or the latest answer's reason while it is unavailable).
  const LEDGER_REASONS = {
    not_running: 'Шууд урсгал ажиллаагүй байна: шинэ таамаг бичихгүй, өмнөх бүртгэлийг харуулж байна.',
    no_prereg: 'Бүртгэлийн дүрэм (урьдчилсан бүртгэл) хараахан батлагдаагүй тул таамаг бичихгүй.',
    prereg_mismatch: 'Урьдчилсан бүртгэлийн .sha256 файл .md / .json файлууд эсвэл кодтой таарахгүй байна: таамаг бичихгүй.',
    prereg_changed: 'Урьдчилсан бүртгэл эхний мөр бичигдсэнээс хойш өөрчлөгдсөн байна: таамаг бичихгүй.',
    history_loading: 'Сүүлийн 90 хоногийн лааг эх үүсвэрээс татаж байна.',
    history_failed: 'Сүүлийн 90 хоногийн лааг татаж чадсангүй: энгийн давтамж тооцох боломжгүй. Дахин оролдоно.',
    history_unsupported: 'Энэ эх үүсвэр түүхэн лаа өгдөггүй: энгийн давтамж тооцох боломжгүй.',
    insufficient_history: 'Түүх хүрэлцэхгүй тул таамаг бичээгүй.',
    degenerate_sample: 'Сүүлийн 90 хоногийн хөдөлгөөн тооцоонд тохирохгүй тул таамаг бичээгүй.',
    market_closed: 'Зах зээл хаалттай (байж магадгүй): хаалттай цагт таамаг бичихгүй.',
    feed_not_ok: 'Ханшийн урсгал хэвийн биш тул таамаг бичихгүй.',
    no_candles: 'Лаа хараахан ирээгүй байна.',
    late: 'Энэ лааны таамгийг хаалтаас хойш 60 секундэд бичиж амжаагүй: дараагийн M15 хаалтыг хүлээнэ.',
    waiting_first_close: 'Дараагийн M15 лаа хаагдахад эхний таамаг бичигдэнэ.',
    newer_schema: 'Бүртгэлийн файл шинэ хувилбарынх тул уншиж чадсангүй.',
  };
  const LEDGER_SKIP = {
    end_closed: 'Төгсгөл нь зах зээл хаалттай цагт таарах тул энэ хугацаанд таамаг бичээгүй.',
    origin_closed: 'Зах зээл хаалттай цагт таамаг бичихгүй.',
  };
  const LEDGER_UNSCORABLE = { no_candle: 'лаа байхгүй', out_of_reach: 'хүрэх боломжгүй', inconsistent_case: 'зөрчилтэй тохиолдол' };
  const LEDGER_LEVEL_WINDOWS = [['30m', '30 минут'], ['1h', '1 цаг'], ['4h', '4 цаг']];
  const ledgerView = { horizon: storedChoice(STORE.ledgerHorizon, LEDGER_HORIZONS, '1h') };

  function ledgerCount(value) {
    return Number.isSafeInteger(value) && value >= 0;
  }

  function ledgerShare(value) {
    return isNum(value) && value >= 0 && value <= 1;
  }

  /* A number the server may leave out: null (or absent) or finite. */
  function ledgerMaybe(value) {
    return value === null || value === undefined || isNum(value);
  }

  function ledgerSameFeed(data) {
    return data.feed.source === state.source.name && data.feed.symbol === state.source.symbol;
  }

  /* {up, neutral, down}: three shares that sum to 1 within 0.001, or null (a model without probabilities). */
  function ledgerTripleOk(p) {
    if (p === null || p === undefined) {
      return true;
    }
    return typeof p === 'object' && ledgerShare(p.up) && ledgerShare(p.neutral) && ledgerShare(p.down) &&
      Math.abs(p.up + p.neutral + p.down - 1) <= 0.001;
  }

  /* The five percentiles: those given are prices in ascending order (a model without one gives null). */
  function ledgerRangeOk(range) {
    if (range === null || range === undefined) {
      return true;
    }
    if (typeof range !== 'object') {
      return false;
    }
    let last = -Infinity;
    for (const key of ['q025', 'q16', 'q50', 'q84', 'q975']) {
      const value = range[key];
      if (value === null || value === undefined) {
        continue;
      }
      if (!isNum(value) || value <= 0 || value < last) {
        return false;
      }
      last = value;
    }
    return true;
  }

  /* Coverage per level: inside <= n and the share exactly inside / n (to the server's 6 decimals). */
  function ledgerCoverageOk(list) {
    return Array.isArray(list) && list.every(function (c) {
      if (!c || typeof c !== 'object' || !isNum(c.level) || c.level <= 0 || c.level >= 1 || !ledgerCount(c.n) ||
          !ledgerCount(c.inside) || c.inside > c.n || !ledgerMaybe(c.lo) || !ledgerMaybe(c.hi)) {
        return false;
      }
      return c.n === 0 ? c.share === null || c.share === undefined : isNum(c.share) && Math.abs(c.share - c.inside / c.n) <= 0.000001;
    });
  }

  /* The lower bounds a verdict rests on: both skills' (brier_skill) or the central error's (mae_gain); null: unknown. */
  function ledgerLowerBounds(e) {
    if (e.test === 'brier_skill') {
      return isNum(e.skill_lo) && isNum(e.skill_thirds_lo) ? [e.skill_lo, e.skill_thirds_lo] : null;
    }
    if (e.test === 'mae_gain') {
      return isNum(e.mae_gain_lo) ? [e.mae_gain_lo] : null;
    }
    return null;
  }

  /* The one frozen evaluation of a (model, version, horizon): its verdict is the one its own numbers give. A pass
     needs every lower bound above 0 (the server rounds them, so a bound shown as 0 may be a pass, a negative never);
     «not passed» with every lower bound above 0 contradicts itself too. */
  function ledgerEvaluationOk(e) {
    if (e === null || e === undefined) {
      return true;
    }
    if (typeof e !== 'object' || !isNum(e.computed_at) || !ledgerCount(e.n) || !ledgerCount(e.weeks) || !ledgerCount(e.slots) ||
        (e.test !== 'brier_skill' && e.test !== 'mae_gain')) {
      return false;
    }
    const bounds = ledgerLowerBounds(e);
    if (e.verdict === 'passed') {
      return bounds !== null && bounds.every(function (lo) { return lo >= 0; });
    }
    return e.verdict === 'not_passed' && !(bounds !== null && bounds.every(function (lo) { return lo > 0; }));
  }

  /* The record beside a live row (GET /api/ledger/latest): counts, the reading rule's state, a verdict only once frozen. */
  function ledgerLiveRecordOk(r, baseline) {
    if (!r || typeof r !== 'object' || !['scored', 'pending', 'unscorable', 'weeks', 'slots'].every(function (key) {
      return ledgerCount(r[key]);
    })) {
      return false;
    }
    if (!['brier', 'brier_reference', 'skill', 'skill_lo', 'skill_hi'].every(function (key) { return ledgerMaybe(r[key]); }) ||
        (r.coverage !== undefined && !ledgerCoverageOk(r.coverage)) || typeof r.gate_met !== 'boolean') {
      return false;
    }
    const verdict = r.verdict === undefined ? null : r.verdict;
    if (verdict === null) {
      return true;
    }
    // A verdict exists only after the gate, frozen at a known time; the baseline never gets one.
    return !baseline && (verdict === 'passed' || verdict === 'not_passed') && r.gate_met && isNum(r.verdict_at);
  }

  /* The common head of both answers: this feed (never another's), the rule, the pre-registration and the writer. */
  function ledgerHeadOk(body) {
    const feed = body.feed;
    const prereg = body.prereg;
    const writer = body.writer;
    return Boolean(feed) && typeof feed === 'object' && feed.source === state.source.name && feed.symbol === state.source.symbol &&
      feed.timeframe === 'M15' && ledgerMaybe(body.updated_at) && typeof body.rule === 'string' && Boolean(prereg) &&
      typeof prereg === 'object' && typeof prereg.ok === 'boolean' && (prereg.sha256 === null || typeof prereg.sha256 === 'string') &&
      (prereg.file === null || typeof prereg.file === 'string') && Boolean(writer) && typeof writer === 'object' &&
      ['writing', 'waiting', 'off'].indexOf(writer.state) !== -1 && (writer.reason === null || typeof writer.reason === 'string');
  }

  /* A model's row at a current horizon: its probabilities, largest class, range, native band and measured-beside line. */
  function ledgerRowOk(m) {
    const p = m.p === undefined ? null : m.p;
    if (!ledgerTripleOk(p) || !ledgerRangeOk(m.range)) {
      return false;
    }
    const largest = m.largest === undefined ? null : m.largest;
    if (largest !== null && (p === null || ['up', 'neutral', 'down'].indexOf(largest) === -1 ||
        !['up', 'neutral', 'down'].every(function (name) { return p[largest] >= p[name]; }))) {
      return false;
    }
    const band = m.band;
    if (band !== null && band !== undefined && (typeof band !== 'object' || !isNum(band.low) || !isNum(band.high) ||
        band.low > band.high || !isNum(band.level) || band.level <= 0 || band.level >= 1)) {
      return false;
    }
    const native = m.native;
    if (native !== null && native !== undefined && (typeof native !== 'object' || !ledgerShare(native.up_probability))) {
      return false;
    }
    const measured = m.measured;
    if (measured !== null && measured !== undefined && (typeof measured !== 'object' ||
        ['up', 'neutral', 'down'].indexOf(measured.class) === -1 || !ledgerShare(measured.lo) || !ledgerShare(measured.hi) ||
        measured.lo >= measured.hi || !ledgerCount(measured.count) || typeof measured.enough !== 'boolean' ||
        !(measured.observed === null || ledgerShare(measured.observed)) || (measured.enough && measured.observed === null))) {
      return false;
    }
    return m.thin_tail === null || m.thin_tail === undefined || typeof m.thin_tail === 'boolean';
  }

  /* An answer that carries a current case: decided from the case (its origin_time), not from the status word, since
     "stale" only says the server's last check is old and can sit on an unavailable answer (origin_time null). */
  function ledgerCurrent(data) {
    return data.status !== 'unavailable' && isNum(data.origin_time);
  }

  /* A horizon whose rows are drawn: a current answer, an eligible case and the baseline row's reference price (an
     eligible case can still lack its baseline row, e.g. insufficient history; its skip_reason then says why). */
  function ledgerHorizonShown(data, h) {
    return ledgerCurrent(data) && h.eligible === true && h.ref_price !== null && h.ref_price !== undefined;
  }

  /* A GET /api/ledger/latest answer checked before anything is drawn from it; anything else throws (a failure, never empty). */
  function ledgerLatestAnswer(body) {
    const refuse = function () {
      throw new Error('ledger latest: not the expected answer');
    };
    if (!body || typeof body !== 'object' || !ledgerHeadOk(body) || ['ready', 'stale', 'unavailable'].indexOf(body.status) === -1 ||
        !(body.reason === null || body.reason === undefined || typeof body.reason === 'string') || !Array.isArray(body.horizons) ||
        (body.status === 'ready' && !isNum(body.origin_time))) {
      refuse();
    }
    // a stale answer over an unavailable one has no case (origin_time null) and may carry eligible null
    const current = ledgerCurrent(body);
    const seen = [];
    for (const h of body.horizons) {
      if (!h || typeof h !== 'object' || LEDGER_HORIZONS.indexOf(h.horizon) === -1 || seen.indexOf(h.horizon) !== -1 ||
          h.horizon_s !== LEDGER_SECONDS[h.horizon] || !Array.isArray(h.models) ||
          (current ? typeof h.eligible !== 'boolean' : !(h.eligible === null || h.eligible === undefined || typeof h.eligible === 'boolean'))) {
        refuse();
      }
      seen.push(h.horizon);
      const shown = ledgerHorizonShown(body, h);
      if (shown && (!isNum(h.ref_price) || h.ref_price <= 0 || !isNum(h.dead_zone) || h.dead_zone <= 0 || !isNum(h.neutral_low) ||
          !isNum(h.neutral_high) || h.neutral_low > h.neutral_high || !isNum(h.target_time) ||
          (isNum(body.origin_time) && h.target_time !== body.origin_time + h.horizon_s) ||
          !(h.disagreement === null || h.disagreement === undefined || ledgerShare(h.disagreement)))) {
        refuse();
      }
      for (const m of h.models) {
        if (!m || typeof m !== 'object' || typeof m.model !== 'string' || !m.model || typeof m.model_version !== 'string' ||
            typeof m.baseline !== 'boolean' || !ledgerLiveRecordOk(m.record, m.baseline) || (shown && !ledgerRowOk(m))) {
          refuse();
        }
      }
    }
    return body;
  }

  /* One record of GET /api/ledger: hits never over n, shares that are inside / n, a verdict only with its evaluation. */
  function ledgerRecordOk(r) {
    if (!r || typeof r !== 'object' || typeof r.model !== 'string' || !r.model || typeof r.model_version !== 'string' ||
        typeof r.baseline !== 'boolean' || !r.rows || typeof r.rows !== 'object' || !ledgerCount(r.rows.scored) ||
        !ledgerCount(r.rows.pending) || !ledgerCount(r.rows.unscorable) || !ledgerCount(r.weeks) || !ledgerCount(r.slots) ||
        typeof r.gate_met !== 'boolean') {
      return false;
    }
    const p = r.probability;
    if (p !== null && p !== undefined) {
      if (typeof p !== 'object' || !ledgerCount(p.n) || !['brier', 'brier_baseline', 'brier_thirds', 'skill', 'skill_lo', 'skill_hi',
        'skill_thirds', 'skill_thirds_lo', 'skill_thirds_hi', 'hit_rate'].every(function (key) { return ledgerMaybe(p[key]); })) {
        return false;
      }
      const calls = p.calls;
      if (!calls || typeof calls !== 'object' || !ledgerCount(calls.none)) {
        return false;
      }
      let n = 0;
      let hits = 0;
      for (const name of ['up', 'neutral', 'down']) {
        const c = calls[name];
        if (!c || !ledgerCount(c.n) || !ledgerCount(c.hits) || c.hits > c.n) {
          return false;
        }
        n += c.n;
        hits += c.hits;
      }
      if (isNum(p.hit_rate) && (n === 0 || Math.abs(p.hit_rate - hits / n) > 0.000001)) {
        return false;
      }
      if (p.base_rates !== null && p.base_rates !== undefined && !ledgerTripleOk(p.base_rates)) {
        return false;
      }
      const bins = p.reliability;
      if (bins !== null && bins !== undefined && (typeof bins !== 'object' || !['up', 'neutral', 'down'].every(function (name) {
        return bins[name] === undefined || (Array.isArray(bins[name]) && bins[name].every(function (b) {
          return Boolean(b) && ledgerShare(b.lo) && ledgerShare(b.hi) && b.lo < b.hi && ledgerShare(b.mean_predicted) &&
            ledgerShare(b.observed) && ledgerCount(b.count) && b.count > 0;
        }));
      }))) {
        return false;
      }
    }
    const range = r.range;
    if (range !== null && range !== undefined && (typeof range !== 'object' || !ledgerCount(range.n) ||
        !['mae', 'mae_stay', 'mae_gain', 'mae_gain_lo', 'mae_gain_hi'].every(function (key) { return ledgerMaybe(range[key]); }) ||
        !ledgerCoverageOk(range.coverage || []))) {
      return false;
    }
    const d = r.disagreement;
    if (d !== null && d !== undefined && (typeof d !== 'object' || !ledgerCount(d.n) ||
        !(d.mean === null || ledgerShare(d.mean)) || !(d.max === null || ledgerShare(d.max)))) {
      return false;
    }
    const verdict = r.verdict === undefined ? null : r.verdict;
    const evaluation = r.evaluation === undefined ? null : r.evaluation;
    if (!ledgerEvaluationOk(evaluation)) {
      return false;
    }
    if (verdict === null) {
      return evaluation === null;
    }
    // «passed» or «not_passed» only with the frozen evaluation that says so (and never for the baseline).
    return !r.baseline && r.gate_met && evaluation !== null && evaluation.verdict === verdict;
  }

  /* A GET /api/ledger answer checked before anything is drawn from it; anything else throws. */
  function ledgerRecordAnswer(body) {
    const refuse = function () {
      throw new Error('ledger: not the expected answer');
    };
    if (!body || typeof body !== 'object' || !ledgerHeadOk(body) || ['ready', 'empty'].indexOf(body.status) === -1) {
      refuse();
    }
    const rule = body.reading_rule;
    const counts = body.counts;
    if (!rule || typeof rule !== 'object' || !['min_weeks', 'min_scored', 'min_slots', 'draws', 'bins', 'min_bin_n'].every(function (key) {
      return Number.isSafeInteger(rule[key]) && rule[key] > 0;
    }) || !ledgerMaybe(body.since) || !ledgerMaybe(body.until) || !Array.isArray(body.horizons)) {
      refuse();
    }
    // The counts: none before the store was first read (an empty answer only), else every one of them.
    if (counts === null || counts === undefined) {
      if (body.status !== 'empty') {
        refuse();
      }
    } else if (typeof counts !== 'object' || !['written', 'cases', 'scored', 'pending', 'overdue', 'unscorable', 'other_feeds',
      'other_rules', 'other_versions'].every(function (key) { return ledgerCount(counts[key]); })) {
      refuse();
    } else {
      for (const part of ['unscorable_by_reason', 'via']) {
        const table = counts[part];
        if (table !== undefined && table !== null && (typeof table !== 'object' ||
            !Object.keys(table).every(function (key) { return ledgerCount(table[key]); }))) {
          refuse();
        }
      }
    }
    const seen = [];
    for (const h of body.horizons) {
      if (!h || typeof h !== 'object' || LEDGER_HORIZONS.indexOf(h.horizon) === -1 || seen.indexOf(h.horizon) !== -1 ||
          h.horizon_s !== LEDGER_SECONDS[h.horizon] || !Array.isArray(h.records) || !h.records.every(ledgerRecordOk)) {
        refuse();
      }
      seen.push(h.horizon);
    }
    return body;
  }

  function takeLedgerLatest(body) {
    panels.ledgerNow.data = ledgerLatestAnswer(body);
  }

  function takeLedger(body) {
    panels.ledger.data = ledgerRecordAnswer(body);
  }

  /* The level-hit record: GET /api/analysis checked by its own reader, this feed only; only what the card draws is kept. */
  function takeLevelRecord(body) {
    const answer = analysisAnswer(body, '1h');
    const source = answer.source;
    if (!source || typeof source !== 'object' || source.source !== state.source.name || source.symbol !== state.source.symbol) {
      throw new Error('levelrec: another feed');
    }
    const record = answer.live_record;
    if (!record || typeof record !== 'object' || Array.isArray(record)) {
      throw new Error('levelrec: not the expected answer');
    }
    panels.levelrec.data = { updated_at: answer.updated_at, source: { source: source.source, symbol: source.symbol }, live_record: record };
  }

  function ledgerReasonWords(reason) {
    return pick(LEDGER_REASONS, reason) || 'Таамаг одоогоор бичигдэхгүй байна.';
  }

  function ledgerModelName(model) {
    return pick(LEDGER_MODELS, model) || model;
  }

  /* One class of a model's probabilities: glyph and word, the percentage, and a bar whose width repeats the number. */
  function predictProb(kind, share) {
    const row = el('div', 'predict-prob');
    const bar = document.createElementNS(SVG_NS, 'svg');
    bar.setAttribute('class', 'predict-bar');
    bar.setAttribute('viewBox', '0 0 100 8');
    bar.setAttribute('preserveAspectRatio', 'none');
    bar.setAttribute('aria-hidden', 'true');
    bar.setAttribute('focusable', 'false');
    const track = document.createElementNS(SVG_NS, 'rect');
    track.setAttribute('width', '100');
    track.setAttribute('height', '8');
    track.setAttribute('fill', COLOR.raised);
    const fill = document.createElementNS(SVG_NS, 'rect');
    fill.setAttribute('width', (share * 100).toFixed(1));
    fill.setAttribute('height', '8');
    fill.setAttribute('fill', kind[0] === 'up' ? COLOR.up : kind[0] === 'down' ? COLOR.down : COLOR.muted);
    bar.append(track, fill);
    row.append(el('span', kind[3], kind[1] + ' ' + kind[2]), el('span', 'num', fmtPct(share, 1)), bar);
    return row;
  }

  function predictRange(m) {
    const r = m.range && typeof m.range === 'object' ? m.range : {};
    const parts = [];
    if (isNum(r.q16) && isNum(r.q84)) {
      parts.push('68% хүрээ ' + fmtPrice(r.q16) + ' – ' + fmtPrice(r.q84));
    }
    if (isNum(r.q025) && isNum(r.q975)) {
      const thin = m.thin_tail === true ? '(ойролцоо: 90 хоногт давхцаагүй ' + countOf(m.sample_slots) + ' үе л бий) ' : '';
      parts.push('95% хүрээ ' + thin + fmtPrice(r.q025) + ' – ' + fmtPrice(r.q975));
    }
    if (m.band) {
      parts.push(fmtPct(m.band.level, 0) + ' зурвас (нэрлэсэн) ' + fmtPrice(m.band.low) + ' – ' + fmtPrice(m.band.high) +
        (isNum(r.q50) ? ' · төв шугам ' + fmtPrice(r.q50) : ''));
    } else if (isNum(r.q50)) {
      parts.push('төв ' + fmtPrice(r.q50));
    }
    return parts.join(' · ');
  }

  /* «Шууд бүртгэл: …» under a model's row: n, the Brier score beside its reference (or the baseline's coverage), the verdict. */
  function predictRecord(m) {
    const r = m.record;
    if (r.scored === 0) {
      return 'Шууд бүртгэл: оноосон таамаг хараахан алга (n = 0)' + (r.pending > 0 ? ' · хүлээгдэж буй ' + fmtCount(r.pending) : '');
    }
    const parts = ['Шууд бүртгэл: оноосон n = ' + fmtCount(r.scored)];
    const coverage = (r.coverage || []).filter(function (c) { return c.n > 0; }).map(function (c) {
      return fmtPct(c.level, 0) + (m.baseline ? ' хүрээнд ' : ' зурвасанд ') + fmtPct(c.share, 1);
    });
    if (m.baseline) {
      if (coverage.length) {
        parts.push(coverage.join(', ') + ' багтсан');
      }
      parts.push('энэ бол харьцуулах суурь');
    } else {
      if (isNum(r.brier)) {
        const reference = pick(LEDGER_REFERENCES, r.reference) || DASH;
        parts.push('Brier ' + r.brier.toFixed(4) + ' (' + (isNum(r.brier_reference) ? reference + ' ' + r.brier_reference.toFixed(4) + '; ' : '') +
          'бага нь сайн)');
      } else if (coverage.length) {
        parts.push(coverage.join(', ') + ' багтсан');
      }
      parts.push(predictVerdict(r.verdict, r.verdict_at));
    }
    if (r.pending > 0) {
      parts.push('хүлээгдэж буй ' + fmtCount(r.pending));
    }
    if (r.unscorable > 0) {
      parts.push('оноох боломжгүй ' + fmtCount(r.unscorable));
    }
    return parts.join(' · ');
  }

  /* The frozen verdict in words: never «батлагдсан»; a pass is a reason for a fresh test, not a proof. */
  function predictVerdict(verdict, at) {
    const when = '(нэг удаа, ' + (isNum(at) ? fmtDate(at) : DASH) + '-нд тогтоосон)';
    if (verdict === 'passed') {
      return 'урьдчилан тогтоосон шалгуурыг давсан ' + when + ' · нотолгоо биш: шинэ бүртгэлээр дахин шалгана';
    }
    if (verdict === 'not_passed') {
      return 'шалгуурыг даваагүй ' + when;
    }
    return 'давуу тал батлагдаагүй';
  }

  function predictModel(h, m, shown) {
    const box = el('div', 'predict-model');
    const name = el('p', 'predict-name', ledgerModelName(m.model));
    if (m.baseline) {
      name.append(' · ', el('span', 'tag tag-neutral', 'харьцуулах суурь, таамаг биш'));
    }
    box.appendChild(name);
    if (shown) {
      const p = m.p || null;
      if (p && m.measured) {
        for (const kind of LEDGER_CLASSES) {
          box.appendChild(predictProb(kind, p[kind[0]]));
        }
      } else if (p) {
        // A percentage is never drawn without its measured frequency beside it (none when the largest class is shared).
        box.appendChild(el('p', 'predict-line', 'Энэ магадлалын хэмжсэн давтамж ирээгүй тул хувийг харуулахгүй.'));
      } else if (!m.range && !m.band) {
        box.appendChild(el('p', 'predict-line', 'Энэ M15 хаалтад энэ загвар таамаг бичээгүй.'));
      } else {
        box.appendChild(el('p', 'predict-line', 'Энэ загвар энэ хугацаанд магадлал өгдөггүй.'));
      }
      if (m.native) {
        box.appendChild(el('p', 'predict-line', 'Энэ загвар өөрөө ганц тоо өгдөг: ' + (pick(LEDGER_OF, h.horizon) || '') +
          ' дараах хаалт одоогийнхоос өндөр байх магадлал ' + fmtPct(m.native.up_probability, 1) + '. Гурван ангиллын хувь нь ' +
          'түүнийг суурийн «саармаг» хувьтай хослуулсан тооцоо; загварын өөрийн үг: ' +
          (pick(LEDGER_DIRECTIONS, m.native.direction) || DASH) + '.'));
      }
      const range = predictRange(m);
      if (range) {
        box.appendChild(el('p', 'predict-line', range));
      }
      if (p && m.measured) {
        const seen = m.measured;
        box.appendChild(el('p', 'predict-line', seen.enough
          ? 'Ийм магадлалыг урьд хэлэхэд бодитоор биелсэн нь: ' + fmtPct(seen.observed, 1) + ' (n = ' + fmtCount(seen.count) + ')'
          : 'Ийм магадлалын хэмжилт хүрэлцэхгүй: n = ' + fmtCount(seen.count) + ' (' + LEDGER_MIN_BIN_N + '-аас эхэлж харуулна)'));
      }
    }
    box.appendChild(el('p', 'predict-line', predictRecord(m)));
    return box;
  }

  function predictCell(data, h, now) {
    const box = el('div', 'predict-cell');
    const current = ledgerCurrent(data);
    const shown = ledgerHorizonShown(data, h);
    box.appendChild(el('p', 'predict-head', LEDGER_WORDS[h.horizon] + (current && isNum(h.target_time) ? ' · ' +
      fmtStamp(h.target_time, now) + '-д дуусна' : '')));
    if (current && !shown) {
      box.appendChild(el('p', 'predict-line', pick(LEDGER_SKIP, h.skip_reason) || pick(LEDGER_REASONS, h.skip_reason) ||
        'Энэ хугацаанд таамаг бичээгүй.'));
    } else if (shown) {
      box.appendChild(el('p', 'predict-line', 'Саармаг: ' + fmtPrice(h.neutral_low) + ' – ' + fmtPrice(h.neutral_high) + ' дотор хаагдвал'));
    }
    for (const m of h.models) {
      box.appendChild(predictModel(h, m, shown));
    }
    if (shown) {
      box.appendChild(el('p', 'predict-line', isNum(h.disagreement)
        ? 'Загваруудын зөрүү ' + h.disagreement.toFixed(2) + ' (0 = ижил, 1 = эсрэг) · тайлбар төдий, дохио биш'
        : 'Загваруудын зөрүү: энэ хугацаанд магадлал өгдөг загвар ганц тул тооцохгүй'));
    }
    return box;
  }

  /* «Таамаг» on «Шууд самбар»: loading, a failure with or without an earlier answer, another feed, the server's stale
     and unavailable states (the records still shown), one cell per horizon. */
  function renderPredict() {
    const job = panels.ledgerNow;
    const box = $('predict-body');
    if (!box) {
      return;
    }
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.okServer, state.offset, state.source.name, state.source.symbol]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    const meta = $('predict-meta');
    const chip = $('predict-chip');
    const held = data && ledgerSameFeed(data) ? data : null;
    box.classList.toggle('is-stale', Boolean(held && (job.error || held.status === 'stale')));
    if (chip) {
      const passed = Boolean(held) && held.horizons.some(function (h) {
        return h.models.some(function (m) { return !m.baseline && m.record.verdict === 'passed'; });
      });
      chip.className = held ? (passed ? 'tag tag-neutral' : 'tag tag-warn') : '';
      setText(chip, held ? (passed ? 'шалгуур давсан · баталгаа биш' : 'давуу тал батлагдаагүй') : '');
    }
    if (!held) {
      setText(meta, '');
      if (job.error) {
        box.replaceChildren(panelErrorNode(job, 'Таамгийг авч чадсангүй.'));
      } else {
        box.replaceChildren(el('div', 'empty', data ? 'Эх үүсвэр солигдсон: шинэ эх үүсвэрийн таамгийг хүлээж байна.' : 'Ачаалж байна'));
      }
      return;
    }
    const now = nowSeconds();
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Таамгийг шинэчилж чадсангүй.'));
    }
    const current = ledgerCurrent(held);
    const first = held.horizons.find(function (h) { return h.eligible === true && isNum(h.ref_price); });
    const facts = [];
    if (current && isNum(held.origin_time)) {
      facts.push('M15 хаалт ' + fmtStamp(held.origin_time, now));
    }
    facts.push('эх үүсвэр ' + sourceFull());
    if (current && first) {
      facts.push('жишиг үнэ ' + fmtPrice(first.ref_price));
    }
    facts.push(current && isNum(held.written_at) ? 'бичсэн ' + fmtStampSec(held.written_at, now) : 'шалгасан ' + fmtStampSec(held.updated_at, now));
    setText(meta, facts.join(' · '));
    if (held.status === 'stale') {
      nodes.push(el('p', 'predict-note tone-warn', 'Сервер таамгийг шинэчлээгүй байна (сүүлд ' + fmtStamp(held.updated_at, now) + ').'));
    }
    if (!current) {  // also under a stale line: the server's last known reason why no prediction is current
      nodes.push(el('p', 'predict-note tone-warn', ledgerReasonWords(held.reason || held.writer.reason)));
    }
    const horizons = LEDGER_HORIZONS.map(function (name) {
      return held.horizons.find(function (h) { return h.horizon === name; });
    }).filter(Boolean);
    if (!horizons.some(function (h) { return h.models.length > 0; })) {
      nodes.push(el('div', 'empty', 'Хоосон: бичсэн таамаг хараахан алга.'));
    } else {
      for (const h of horizons) {
        nodes.push(predictCell(held, h, now));
      }
    }
    box.replaceChildren.apply(box, nodes);
  }

  /* «+0.0003 · 95% (ойролцоо): −0.0021…+0.0030», or «интервал тооцоогүй · n = …» while the server gives none. */
  function ledgerWithInterval(value, lo, hi, n, digits) {
    if (!isNum(value)) {
      return DASH;
    }
    return fmtSigned(value, digits) + ' · ' + (isNum(lo) && isNum(hi) ? '95% (ойролцоо): ' + fmtSigned(lo, digits) + '…' +
      fmtSigned(hi, digits) : 'интервал тооцоогүй · n = ' + fmtCount(n));
  }

  /* «34.5% (407/1,180)»: hits over calls, as the server counted them. */
  function ledgerHits(hits, n) {
    return n > 0 ? fmtPct(hits / n, 1) + ' (' + fmtCount(hits) + '/' + fmtCount(n) + ')' : 'хэлээгүй (n = 0)';
  }

  /* One coverage cell; `absent`: the words when the record has no such range (see ledgerTable). */
  function ledgerCoverage(range, level, absent) {
    const c = range && Array.isArray(range.coverage) ? range.coverage.find(function (item) {
      return Math.abs(item.level - level) < 0.000001;
    }) : null;
    if (!c) {
      return absent || 'өгдөггүй';
    }
    if (c.n === 0) {
      return 'оноосон 0';
    }
    return fmtPct(c.share, 1) + ' (' + fmtCount(c.inside) + '/' + fmtCount(c.n) + ')' +
      (isNum(c.lo) && isNum(c.hi) ? ' · 95% (ойролцоо): ' + fmtPct(c.lo, 1) + '…' + fmtPct(c.hi, 1) : '');
  }

  function ledgerVerdictCell(r) {
    if (r.baseline) {
      return 'харьцуулах суурь';
    }
    const e = r.evaluation;
    if (!e) {
      return 'давуу тал батлагдаагүй · n = ' + fmtCount(r.rows.scored);
    }
    return predictVerdict(e.verdict, e.computed_at) + ' · n = ' + fmtCount(e.n) + ', ' + e.weeks + ' долоо хоног, ' + fmtCount(e.slots) + ' үе';
  }

  /* One row per model of the chosen horizon (records apart per model, version and horizon; never pooled). */
  function ledgerTable(records) {
    const table = el('table', 'table quality-table ledger-table');
    const thead = el('thead');
    const hr = el('tr');
    hr.append(
      gradeHeadCell('Загвар', 'Загвар ба түүний хувилбар: хувилбар бүр өөрийн бүртгэлтэй'),
      gradeHeadCell('Оноосон (n)', 'Хугацаа нь дуусч бодит хаалтаар оноосон таамаг'),
      gradeHeadCell('Brier (бага нь сайн)', 'Гурван ангиллын Brier оноо: 0 (төгс) – 2; гуравны нэг бүрт өгвөл 0.6667'),
      gradeHeadCell('Суурийн Brier', 'Ижил мөрүүд дээрх энгийн давтамжийн ба гуравны нэгийн Brier'),
      gradeHeadCell('Давуу байдал', '1 − Brier / суурийн Brier: 0-ээс их бол суурийнхаас сайн; интервал 8 долоо хоногоос'),
      gradeHeadCell('Хамгийн их хувьтай ангилал таарсан', 'Хамгийн их магадлалтай ангилал бодит ангилалтай таарсан хувь'),
      gradeHeadCell('Өсөх хамгийн их байхад таарсан', '«Өсөх» хамгийн их байх үед бодит нь өсөх байсан; бүгдэд «өсөх» гэвэл хэд таарахтай хамт'),
      gradeHeadCell('Буурах хамгийн их байхад таарсан', '«Буурах» хамгийн их байх үед бодит нь буурах байсан; бүгдэд «буурах» гэвэл хэд таарахтай хамт'),
      gradeHeadCell('68% хүрээнд', 'Бодит хаалт 68%-ийн хүрээнд багтсан'),
      gradeHeadCell('95% хүрээнд', 'Бодит хаалт 95%-ийн хүрээнд багтсан'),
      gradeHeadCell('Төвийн алдаа', 'Бодит хаалт ба загварын төв утгын зөрүүний дундаж (үнийн нэгжээр)'),
      gradeHeadCell('Ханш байрандаа гэвэл', 'Ханш өөрчлөгдөхгүй гэвэл гарах алдааны дундаж, ба түүнээс ялгаа'),
      gradeHeadCell('Зөрүү', 'Суурьтай харьцуулсан магадлалын зөрүү (0 = ижил, 1 = эсрэг): тайлбар төдий'),
      gradeHeadCell('Дүгнэлт', 'Урьдчилан тогтоосон шалгуураар нэг удаа гаргах дүгнэлт')
    );
    thead.appendChild(hr);
    const tbody = el('tbody');
    for (const r of records) {
      const p = r.probability || null;
      const range = r.range || null;
      const tr = el('tr');
      const name = el('th', null, ledgerModelName(r.model) + ' · хувилбар ' + r.model_version);
      name.scope = 'row';
      // Nothing scored yet: a dash; scored rows without such a number: the model does not give it.
      const absent = r.rows.scored === 0 ? DASH : 'өгдөггүй';
      let base = absent;
      let skill = absent;
      let hit = absent;
      let up = absent;
      let down = absent;
      if (p) {
        const thirds = 'гуравны нэг ' + (isNum(p.brier_thirds) ? p.brier_thirds.toFixed(4) : DASH);
        base = r.baseline ? thirds : (isNum(p.brier_baseline) ? p.brier_baseline.toFixed(4) : DASH) + ' · ' + thirds;
        skill = r.baseline
          ? 'гуравны нэгээс ' + ledgerWithInterval(p.skill_thirds, p.skill_thirds_lo, p.skill_thirds_hi, p.n, 4)
          : ledgerWithInterval(p.skill, p.skill_lo, p.skill_hi, p.n, 4) + ' · гуравны нэгээс ' +
            ledgerWithInterval(p.skill_thirds, p.skill_thirds_lo, p.skill_thirds_hi, p.n, 4);
        const calls = p.calls;
        const n = calls.up.n + calls.neutral.n + calls.down.n;
        hit = ledgerHits(calls.up.hits + calls.neutral.hits + calls.down.hits, n);
        const always = function (side, word) {
          const rate = p.base_rates && isNum(p.base_rates[side]) ? ' · бүгдэд «' + word + '» гэвэл ' + fmtPct(p.base_rates[side], 1) : '';
          return ledgerHits(calls[side].hits, calls[side].n) + rate;
        };
        up = always('up', 'өсөх');
        down = always('down', 'буурах');
      } else if (range) {
        // A model with a central value only is read by its central error against «price stays».
        skill = 'төвийн алдааны ялгаа ' + ledgerWithInterval(range.mae_gain, range.mae_gain_lo, range.mae_gain_hi, range.n, 3);
      }
      const d = r.disagreement;
      tr.append(
        name,
        cell('num', fmtCount(r.rows.scored)),
        cell('num', p ? (isNum(p.brier) ? p.brier.toFixed(4) : DASH) : absent),
        cell('num', base),
        cell('', skill),
        cell('num', hit),
        cell('', up),
        cell('', down),
        cell('num', ledgerCoverage(range, 0.68, absent)),
        cell('num', ledgerCoverage(range, 0.95, absent)),
        cell('num', range ? (isNum(range.mae) ? range.mae.toFixed(2) : DASH) : absent),
        cell('', range ? (isNum(range.mae_stay) ? range.mae_stay.toFixed(2) : DASH) + ' · ялгаа ' +
          ledgerWithInterval(range.mae_gain, range.mae_gain_lo, range.mae_gain_hi, range.n, 3) : absent),
        cell('num', d && isNum(d.mean) ? 'дундаж ' + d.mean.toFixed(3) + (isNum(d.max) ? ' · их ' + d.max.toFixed(3) : '') : DASH),
        cell('', ledgerVerdictCell(r))
      );
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap quality-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Таамгийн бүртгэл, загвар бүрээр');
    wrap.tabIndex = 0; // a keyboard can scroll it sideways
    wrap.appendChild(table);
    return wrap;
  }

  function ledgerPoint(kind, cx, cy, size) {
    if (kind === 'neutral') {
      const square = document.createElementNS(SVG_NS, 'rect');
      square.setAttribute('x', (cx - size).toFixed(1));
      square.setAttribute('y', (cy - size).toFixed(1));
      square.setAttribute('width', (size * 2).toFixed(1));
      square.setAttribute('height', (size * 2).toFixed(1));
      return square;
    }
    const tip = kind === 'up' ? -size : size;
    const path = document.createElementNS(SVG_NS, 'path');
    path.setAttribute('d', 'M' + cx.toFixed(1) + ' ' + (cy + tip).toFixed(1) + 'L' + (cx + size).toFixed(1) + ' ' +
      (cy - tip).toFixed(1) + 'L' + (cx - size).toFixed(1) + ' ' + (cy - tip).toFixed(1) + 'Z');
    return path;
  }

  /* The reliability of one model's probabilities on the live record: said against observed, one point per bin
     (a triangle up, a square or a triangle down by class, sized by its count), the diagonal, and the same bins as a
     table in a fold under it. */
  function ledgerPlot(records) {
    const box = el('div', 'ledger-plot');
    const chosen = records.find(function (r) { return !r.baseline && r.probability; }) ||
      records.find(function (r) { return r.probability; });
    if (!chosen) {
      box.appendChild(el('p', 'panel-note', 'Энэ хугацаанд магадлал өгдөг загвар алга тул нийцлийн зураг алга.'));
      return box;
    }
    const bins = [];
    const reliability = chosen.probability.reliability || {};
    for (const kind of LEDGER_CLASSES) {
      for (const bin of reliability[kind[0]] || []) {
        bins.push([kind, bin]);
      }
    }
    box.appendChild(el('p', null, 'Магадлалын нийцэл (шууд бүртгэл): хэлсэн магадлал ба бодит давтамж; цэг диагональ дээр байвал ' +
      'нийцэж байна. Загвар: ' + ledgerModelName(chosen.model) + '.'));
    if (!bins.length) {
      box.appendChild(el('div', 'empty', 'Оноосон таамаг хүрэлцэхгүй тул зураг алга (n = ' + fmtCount(chosen.probability.n) + ').'));
      return box;
    }
    const left = 44;
    const right = 312;
    const top = 10;
    const bottom = 210;
    const x = function (share) {
      return left + (right - left) * share;
    };
    const y = function (share) {
      return bottom - (bottom - top) * share;
    };
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 320 244');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', 'Магадлалын нийцэл: ' + ledgerModelName(chosen.model) + ', ' + bins.length + ' бүлэг');
    const line = function (x1, y1, x2, y2, dash) {
      const node = document.createElementNS(SVG_NS, 'line');
      node.setAttribute('x1', x1.toFixed(1));
      node.setAttribute('y1', y1.toFixed(1));
      node.setAttribute('x2', x2.toFixed(1));
      node.setAttribute('y2', y2.toFixed(1));
      node.setAttribute('stroke', dash ? COLOR.muted : COLOR.border);
      if (dash) {
        node.setAttribute('stroke-dasharray', '4 4');
      }
      svg.appendChild(node);
    };
    const text = function (tx, ty, words, anchor) {
      const node = document.createElementNS(SVG_NS, 'text');
      node.setAttribute('x', tx.toFixed(1));
      node.setAttribute('y', ty.toFixed(1));
      node.setAttribute('fill', COLOR.dim);
      node.setAttribute('font-size', '11');
      node.setAttribute('text-anchor', anchor);
      node.textContent = words;
      svg.appendChild(node);
    };
    line(left, bottom, right, bottom, false);
    line(left, bottom, left, top, false);
    line(x(0), y(0), x(1), y(1), true);
    for (const share of [0, 0.5, 1]) {
      text(x(share), bottom + 14, fmtPct(share, 0), 'middle');
      text(left - 4, y(share) + 4, fmtPct(share, 0), 'end');
    }
    text((left + right) * 0.5, bottom + 30, 'Хэлсэн магадлал', 'middle');
    text(left + 6, top + 10, 'Бодит давтамж', 'start');
    let most = 1;
    for (const pair of bins) {
      most = Math.max(most, pair[1].count);
    }
    for (const pair of bins) {
      const kind = pair[0];
      const bin = pair[1];
      const point = ledgerPoint(kind[0], x(bin.mean_predicted), y(bin.observed), 3 + 6 * Math.sqrt(bin.count / most));
      point.setAttribute('fill', kind[0] === 'up' ? COLOR.up : kind[0] === 'down' ? COLOR.down : COLOR.muted);
      point.setAttribute('fill-opacity', '0.8');
      const title = document.createElementNS(SVG_NS, 'title');
      title.textContent = kind[2] + ': хэлсэн ' + fmtPct(bin.mean_predicted, 1) + ', бодит ' + fmtPct(bin.observed, 1) + ', n = ' + fmtCount(bin.count);
      point.appendChild(title);
      svg.appendChild(point);
    }
    box.appendChild(svg);
    const fold = el('details', 'ledger-fold');
    fold.appendChild(el('summary', null, 'Хүснэгтээр харах'));
    const table = el('table', 'table');
    const thead = el('thead');
    const hr = el('tr');
    for (const word of ['Ангилал', 'Хэлсэн магадлал', 'Бодит давтамж', 'n']) {
      const th = el('th', null, word);
      th.scope = 'col';
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    const tbody = el('tbody');
    for (const pair of bins) {
      const tr = el('tr');
      const name = el('th', null, pair[0][1] + ' ' + pair[0][2] + ' · ' + fmtPct(pair[1].lo, 0) + '–' + fmtPct(pair[1].hi, 0));
      name.scope = 'row';
      tr.append(name, cell('num', fmtPct(pair[1].mean_predicted, 1)), cell('num', fmtPct(pair[1].observed, 1)), cell('num', fmtCount(pair[1].count)));
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap');
    wrap.appendChild(table);
    fold.appendChild(wrap);
    box.appendChild(fold);
    return box;
  }

  /* «Бичсэн 2,500 · оноосон 1,180 · …»: the feed's counts as the server gives them, other feeds and versions apart. */
  function ledgerCountsLine(data) {
    const c = data.counts;
    if (!c) {
      return 'Бүртгэлийн файлыг хараахан уншаагүй · эх үүсвэр ' + sourceFull();
    }
    const by = c.unscorable_by_reason && typeof c.unscorable_by_reason === 'object' ? Object.keys(c.unscorable_by_reason).filter(function (key) {
      return c.unscorable_by_reason[key] > 0;
    }).map(function (key) {
      return (pick(LEDGER_UNSCORABLE, key) || key) + ' ' + fmtCount(c.unscorable_by_reason[key]);
    }) : [];
    let line = 'Бичсэн ' + fmtCount(c.written) + ' · оноосон ' + fmtCount(c.scored) + ' · хүлээгдэж буй ' + fmtCount(c.pending) +
      ' · оноох боломжгүй ' + fmtCount(c.unscorable) + (by.length ? ' (' + by.join(' · ') + ')' : '') + ' · өмнөх хувилбарын ' +
      fmtCount(c.other_versions) + ' · өөр эх үүсвэрийн ' + fmtCount(c.other_feeds);
    if (c.other_rules > 0) {
      line += ' · өөр дүрмийн ' + fmtCount(c.other_rules);
    }
    if (c.overdue > 0) {
      line += ' · дуусаад 7 хоног өнгөрсөн ч оноогоогүй ' + fmtCount(c.overdue);
    }
    if (isNum(data.since)) {
      line += ' · ' + fmtDate(data.since) + '–' + (isNum(data.until) ? fmtDate(data.until) : DASH);
    }
    return line + ' · эх үүсвэр ' + sourceFull();
  }

  function ledgerPreregLine(data) {
    const prereg = data.prereg;
    const sha = typeof prereg.sha256 === 'string' && prereg.sha256 ? 'SHA-256 ' + prereg.sha256.slice(0, 12) + '…' : '';
    const standing = prereg.ok ? sha || DASH : (sha ? sha + ' · таарахгүй' : 'хараахан батлагдаагүй');
    return 'Урьдчилсан бүртгэл: docs/prereg/' + (prereg.file || DASH) + ' · ' + standing + ' · дүрэм ' + data.rule;
  }

  /* «Таамгийн бүртгэл» on «Судалгаа»: the chosen horizon's records as the server scored them. */
  function renderLedger() {
    const job = panels.ledger;
    const box = $('ledger-body');
    if (!box) {
      return;
    }
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.okServer, state.offset, state.source.name, state.source.symbol, ledgerView.horizon]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    const held = data && ledgerSameFeed(data) ? data : null;
    box.classList.toggle('is-stale', Boolean(held && job.error));
    if (!held) {
      if (job.error) {
        box.replaceChildren(panelErrorNode(job, 'Таамгийн бүртгэлийг авч чадсангүй.'));
      } else {
        box.replaceChildren(el('div', 'empty', data ? 'Эх үүсвэр солигдсон: шинэ эх үүсвэрийн бүртгэлийг хүлээж байна.' : 'Ачаалж байна'));
      }
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Таамгийн бүртгэлийг шинэчилж чадсангүй.'));
    }
    const group = held.horizons.find(function (h) { return h.horizon === ledgerView.horizon; });
    const records = group ? group.records : [];
    const rule = held.reading_rule;
    const tested = records.filter(function (r) { return !r.baseline; });
    let ruleLine = 'Дүгнэлт хийхэд: ' + rule.min_weeks + ' долоо хоног, ' + fmtCount(rule.min_scored) + ' оноосон таамаг, ' +
      fmtCount(rule.min_slots) + ' давхцаагүй үе хэрэгтэй.';
    if (tested.length) {
      ruleLine += ' Одоогоор: ' + tested.map(function (r) {
        return (tested.length > 1 ? ledgerModelName(r.model) + ' ' : '') + r.weeks + ' долоо хоног, ' + fmtCount(r.rows.scored) +
          ' таамаг, ' + fmtCount(r.slots) + ' үе';
      }).join('; ') + '.';
    }
    nodes.push(el('p', null, ruleLine));
    if (held.writer.state !== 'writing' && held.writer.reason) {
      nodes.push(el('p', 'tone-warn', ledgerReasonWords(held.writer.reason)));
    }
    if (held.status === 'empty' || !records.length) {
      nodes.push(el('div', 'empty', held.status === 'empty' ? 'Хоосон: оноосон таамаг хараахан алга.'
        : 'Хоосон: энэ хугацаанд оноосон таамаг хараахан алга.'));
    } else {
      nodes.push(ledgerTable(records));
      for (const r of records) {
        const native = r.range && Array.isArray(r.range.coverage) ? r.range.coverage.filter(function (c) {
          return Math.abs(c.level - 0.68) > 0.000001 && Math.abs(c.level - 0.95) > 0.000001;
        }) : [];
        for (const c of native) {
          nodes.push(el('p', 'panel-note', ledgerModelName(r.model) + ': нэрлэсэн ' + fmtPct(c.level, 0) + ' зурвасанд ' +
            ledgerCoverage(r.range, c.level)));
        }
      }
      nodes.push(ledgerPlot(records));
    }
    nodes.push(el('p', 'panel-note', ledgerCountsLine(held)));
    nodes.push(el('p', 'panel-note', ledgerPreregLine(held)));
    box.replaceChildren.apply(box, nodes);
  }

  /* The level-hit ledger beside it, as GET /api/analysis serves its "live_record": one row per window, its own rule. */
  function renderLedgerLevel() {
    const job = panels.levelrec;
    const box = $('ledger-level');
    if (!box) {
      return;
    }
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.okServer, state.offset, state.source.name, state.source.symbol]);
    if (key === job.viewKey) {
      return;
    }
    job.viewKey = key;
    const held = data && data.source.source === state.source.name && data.source.symbol === state.source.symbol ? data : null;
    box.classList.toggle('is-stale', Boolean(held && job.error));
    if (!held) {
      box.replaceChildren(job.error ? panelErrorNode(job, 'Түвшний бүртгэлийг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Түвшний бүртгэлийг шинэчилж чадсангүй.'));
    }
    const table = el('table', 'table quality-table');
    const thead = el('thead');
    const hr = el('tr');
    for (const word of ['Цонх', 'Шийдэгдсэн', 'Магадлалтай (n)', 'Brier', 'Суурийн Brier', 'Давуу байдал', 'Долоо хоног', 'Дүгнэлт']) {
      const th = el('th', null, word);
      th.scope = 'col';
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    const tbody = el('tbody');
    for (const pair of LEDGER_LEVEL_WINDOWS) {
      const r = pick(held.live_record, pair[0]);
      const ok = Boolean(r) && typeof r === 'object';
      const tr = el('tr');
      const name = el('th', null, pair[1]);
      name.scope = 'row';
      let settled = ok ? countOf(r.settled) : DASH;
      if (ok && Number.isInteger(r.pending) && r.pending > 0) {
        settled += ' · хүлээгдэж буй ' + fmtCount(r.pending);
      }
      if (ok && Number.isInteger(r.excluded) && r.excluded > 0) {
        settled += ' · хассан ' + fmtCount(r.excluded);
      }
      let verdict = DASH;
      if (ok && r.verdict === 'confirmed') {
        verdict = 'батлагдсан';
      } else if (ok && r.verdict === 'not_confirmed') {
        verdict = 'батлагдаагүй';
      } else if (ok && Number.isInteger(r.min_weeks) && Number.isInteger(r.min_scored)) {
        verdict = 'Дүгнэлт хараахан хийхгүй (' + r.min_weeks + ' долоо хоног, ' + fmtCount(r.min_scored) + ' зорилт хэрэгтэй)';
      }
      tr.append(
        name,
        cell('num', settled),
        cell('num', ok ? countOf(r.scored) : DASH),
        cell('num', ok && isNum(r.brier) ? r.brier.toFixed(4) : DASH),
        cell('num', ok && isNum(r.brier_reference) ? r.brier_reference.toFixed(4) : DASH),
        cell('num', ok && isNum(r.skill) ? fmtSigned(r.skill, 3) + (isNum(r.skill_lo) && isNum(r.skill_hi)
          ? ' · 95% (ойролцоо): ' + fmtSigned(r.skill_lo, 3) + '…' + fmtSigned(r.skill_hi, 3) : '') : DASH),
        cell('num', ok ? countOf(r.weeks) : DASH),
        cell('', verdict)
      );
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap quality-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Түвшинд хүрэх магадлалын шууд бүртгэл');
    wrap.tabIndex = 0;
    wrap.appendChild(table);
    nodes.push(wrap);
    nodes.push(el('p', 'panel-note', 'Эх үүсвэр ' + sourceFull() + ' · шалгасан ' + (isNum(held.updated_at) ? fmtStamp(held.updated_at, nowSeconds()) : DASH) +
      '. Энэ нь «Зах зээлийн шинжилгээ»-ний загварын өөрийн шууд бүртгэл: түүний дүгнэлтийг хүсэлт бүрт дахин тооцдог ' +
      '(«батлагдсан» / «батлагдаагүй»), дээрх таамгийн бүртгэлийн нэг удаа тогтоосон шалгуураас («давсан» / «даваагүй») өөр дүрэм. ' +
      'Хоёр хүснэгтийг нэмэхгүй, дундажлахгүй.'));
    box.replaceChildren.apply(box, nodes);
  }

  function renderLedgerHorizon() {
    const group = $('ledger-horizon');
    if (!group) {
      return;
    }
    for (const button of group.querySelectorAll('[data-horizon]')) {
      button.setAttribute('aria-pressed', String(button.getAttribute('data-horizon') === ledgerView.horizon));
    }
  }

  /* «Таамгийн хугацаа»: another horizon of the answer already held; nothing is asked for. */
  function chooseLedgerHorizon(name) {
    if (LEDGER_HORIZONS.indexOf(name) === -1) {
      return;
    }
    ledgerView.horizon = name;
    writeStore(STORE.ledgerHorizon, name);
    safe(renderLedgerHorizon);
    safe(renderLedger);
  }

  // ----- «Phase 4 backtest»

  const VARIANTS = [
    ['current', 'Одоогийн дүрэм'],
    ['F1', 'F1 (туршилтын)'],
    ['F2', 'F2 (туршилтын)'],
  ];
  const COST_WORDS = { '0.13': 'нэг удаагийн хэмжсэн spread', '0.30': 'тооцоолсон зардал', '0.60': 'тооцоолсон зардал' };

  function costKey(usd) {
    return usd.toFixed(2);
  }

  /* The non-reference gate rows of the backtest: [{variant, cost, gate}]. */
  function gateRows(data) {
    const rows = [];
    const gate = data && data.gate && typeof data.gate === 'object' ? data.gate : {};
    for (const variant of VARIANTS) {
      const byCost = pick(gate, variant[0]);
      if (!byCost || typeof byCost !== 'object') {
        continue;
      }
      for (const cost of Object.keys(byCost)) {
        const row = byCost[cost];
        if (row && typeof row === 'object' && row.reference_only !== true) {
          rows.push({ variant: variant[0], cost: cost, gate: row });
        }
      }
    }
    return rows;
  }

  /* The rules tile's line about the backtest. */
  function backtestNote() {
    const data = panels.bt.data;
    if (!data) {
      return panels.bt.error ? 'Backtest-ийн дүнг авч чадсангүй' : DASH;
    }
    if (data.available !== true) {
      return 'Backtest-ийн дүн алга';
    }
    const rows = gateRows(data);
    if (rows.length && rows.every(function (r) { return r.gate.interval === 'includes 0'; })) {
      return 'Backtest хийгдсэн: давуу тал батлагдаагүй';
    }
    return 'Backtest хийгдсэн';
  }

  function btHours(text) {
    if (typeof text === 'string' && text.indexOf('assumed spot-gold hours') === 0) {
      return (
        'Тооцоолсон арилжааны цаг (MOT Capital-ийн бодит хуваарь биш): Нью-Йоркийн цагаар баасан 17:00-аас ням 18:00 хүртэл, ' +
        'мөн өдөр бүр 17:00–18:00 хаалттай гэж тооцсон; АНУ-ын зуны цагийг огноогоор; баярын өдрийг тооцоогүй.'
      );
    }
    return 'Тооцоолсон арилжааны цаг (брокерын бодит хуваарь биш).';
  }

  function renderBacktest() {
    const bt = panels.bt;
    const data = bt.data;
    const key = JSON.stringify([data, bt.error, bt.okServer, state.offset]);
    if (key === bt.viewKey) {
      return;
    }
    bt.viewKey = key;
    const host = $('bt-body');
    host.classList.toggle('is-stale', Boolean(data && bt.error));
    if (!data) {
      host.replaceChildren(bt.error ? panelErrorNode(bt, 'Backtest-ийн дүнг серверээс авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    // A failed refresh: the earlier answer stays, marked «Хуучирсан» with its time and «Дахин оролдох».
    const stale = bt.error ? staleNode(bt, 'Backtest-ийн дүнг шинэчилж чадсангүй, доорх нь өмнөх хариу.') : null;
    if (data.available !== true) {
      // The server answered: its summary file cannot be read now (it never means "not done").
      host.replaceChildren.apply(host, [stale, el('div', 'empty', 'Backtest-ийн хураангуй алга (data/backtest_summary.json уншигдсангүй).')].filter(Boolean));
      return;
    }
    const nodes = stale ? [stale] : [];
    const status = data.status && typeof data.status === 'object' ? data.status : {};
    const allExperimental = VARIANTS.every(function (v) { return status[v[0]] === 'experimental'; });
    nodes.push(el('div', null, 'Төлөв: ' + (allExperimental ? 'туршилтын (одоогийн дүрэм, F1, F2 бүгд)' : 'тодорхойгүй')));

    const rows = gateRows(data);
    const allMet = rows.length > 0 && rows.every(function (r) { return r.gate.met === true; });
    const allZero = rows.length > 0 && rows.every(function (r) { return r.gate.interval === 'includes 0'; });
    let plain = '';
    if (allMet && allZero) {
      plain =
        'Түүхэн шалгалтаар ашиг нотлогдоогүй (интервал 0-ийг агуулж байна). ' +
        'Шалгуурыг бичигдсэн ёсоор нь хангасан ч энэ нь «ашигтай» гэсэн үг биш: дундаж нь азаар эерэг гарсан байж болно.';
    } else if (allZero) {
      plain = 'Түүхэн шалгалтаар ашиг нотлогдоогүй (интервал 0-ийг агуулж байна). Шалгуурыг зарим тохиолдолд хангаагүй.';
    } else if (rows.length) {
      plain = 'Зарим хувилбарын 95%-ийн интервал 0-ийг агуулаагүй. Доорх хүснэгтийг үзнэ үү.';
    }
    if (plain) {
      nodes.push(el('div', 'bt-plain', plain));
    }
    // Plain words for the table's terms, closed by default (remembered while the page is open).
    const help = el('details', 'help-details');
    help.open = bt.helpOpen === true;
    help.addEventListener('toggle', function () {
      bt.helpOpen = help.open;
    });
    help.appendChild(el('summary', null, 'Энэ юу гэсэн үг вэ?'));
    const helpList = el('ul');
    for (const item of [
      ['Backtest (түүхэн шалгалт)', 'өнгөрсөн ханшаар дүрмийг дахин тоглуулж, ямар үр дүн гарах байсныг тооцох; ирээдүйн ашгийг баталдаггүй.'],
      ['95%-ийн интервал', 'жинхэнэ дундаж үр дүн байж болох муж; 0-ийг агуулж байвал «ашигтай» гэж хэлж чадахгүй (азаар гарсан байж болно).'],
      ['Дундаж цэвэр R', 'зардал хассаны дараа нэг арилжаанд дунджаар хэдэн R олсон (1R = SL-д хүрвэл алдах хэмжээ).'],
      ['Max drawdown', 'хамгийн өндөр цэгээсээ хамгийн их уруудсан хэмжээ, R-ээр.'],
      ['Сүүлийн 30%', 'дүрэм тохируулахад ашиглаагүй, хамгийн сүүлийн өгөгдөл: шалгуурыг зөвхөн үүн дээр шалгана.'],
    ]) {
      const li = el('li');
      li.append(el('strong', null, item[0]), ': ' + item[1]);
      helpList.appendChild(li);
    }
    help.appendChild(helpList);
    nodes.push(help);
    if (typeof data.gate_rule === 'string' && data.gate_rule.indexOf('PLAN 6') === 0) {
      nodes.push(
        el('div', null, 'Шалгуур (төлөвлөгөөнд бичигдсэнээр): өгөгдлийн сүүлийн 30%-д дор хаяж 100 хаагдсан арилжаа, зардал хассаны дараа дундаж цэвэр R 0-ээс их.')
      );
    }

    const results = data.results && typeof data.results === 'object' ? data.results : {};
    const costs = Array.isArray(data.costs) ? data.costs.filter(function (c) { return c && isNum(c.usd_per_oz) && c.usd_per_oz > 0; }) : [];
    const table = el('table', 'table bt-table');
    const head = el('tr');
    for (const title of ['Хувилбар', 'Зардал (USD/oz)', 'Хаагдсан', 'Win rate [95%]', 'Дундаж цэвэр R [95%]', 'Max drawdown', 'Шалгуур', '95% интервал']) {
      const th = el('th', null, title);
      th.setAttribute('scope', 'col');
      head.appendChild(th);
    }
    const thead = el('thead');
    thead.appendChild(head);
    const tbody = el('tbody');
    for (const variant of VARIANTS) {
      for (const cost of costs) {
        const ck = costKey(cost.usd_per_oz);
        const byVariant = pick(results, variant[0]);
        const byCost = byVariant && typeof byVariant === 'object' ? pick(byVariant, ck) : null;
        const r = byCost && typeof byCost === 'object' && byCost.last_30 && typeof byCost.last_30 === 'object' ? byCost.last_30 : null;
        const gateByVariant = data.gate && typeof data.gate === 'object' ? pick(data.gate, variant[0]) : null;
        const g = gateByVariant && typeof gateByVariant === 'object' ? pick(gateByVariant, ck) : null;
        if (!r) {
          continue;
        }
        const tr = el('tr');
        const met = g && g.met === true ? 'хангасан' : g && g.met === false ? 'хангаагүй' : DASH;
        const zero = g && g.interval === 'includes 0' ? '0-г агуулсан' : g && typeof g.interval === 'string' ? '0-г агуулаагүй' : DASH;
        tr.append(
          cell('', variant[1]),
          cell('', ck + ' · ' + (pick(COST_WORDS, ck) || 'зардал')),
          cell('num', countOf(r.n_closed)),
          cell('num', fmtPct(r.win_rate) + ' ' + fmtInterval(r.win_rate_ci, function (x) { return fmtPct(x); })),
          cell('num', fmtSigned(r.avg_net_r, 3) + ' ' + fmtInterval(r.avg_net_r_ci, function (x) { return fmtSigned(x, 3); })),
          cell('num', isNum(r.max_drawdown_r) ? r.max_drawdown_r.toFixed(1) + ' R' : DASH),
          cell('', met),
          cell('', zero)
        );
        tbody.appendChild(tr);
      }
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Backtest: өгөгдлийн сүүлийн 30%');
    wrap.setAttribute('tabindex', '0');
    wrap.appendChild(table);
    nodes.push(el('div', 'swing-group-title', 'Өгөгдлийн сүүлийн 30% (шалгуурын хэсэг)'), wrap);

    const meta = el('div', 'bt-meta');
    const info = data.data && typeof data.data === 'object' ? data.data : {};
    const cut = data.cut && typeof data.cut === 'object' ? data.cut : {};
    if (typeof cut.time === 'string') {
      meta.appendChild(el('div', null, 'Сүүлийн 30% = ' + cut.time + ' UTC-ээс хойшхи дохио; эхний 70% нь түүнээс өмнөх.'));
    }
    if (typeof info.first === 'string' && typeof info.end === 'string') {
      meta.appendChild(
        el(
          'div',
          null,
          'Өгөгдөл: ' + info.first + ' – ' + info.end + ' UTC · ' + countOf(info.candles) + ' M15 лаа · ' + countOf(info.sent_signals) +
            ' илгээгдэх байсан дохио · цоорхой ' + countOf(info.holes)
        )
      );
    }
    meta.appendChild(el('div', null, btHours(data.hours_model)));
    if (typeof data.engine === 'string' && data.engine.indexOf('PLAN 6') === 0) {
      meta.appendChild(
        el(
          'div',
          null,
          'Backtest-ийн арга: дохионы дараагийн M15 лааны нээлтээр орно, SL / TP орсон үнээс, нэг удаад нэг позиц, ' +
            'нэг лаанд SL ба TP хоёулаа хүрвэл SL түрүүлсэн гэж (хатуу талаас нь) тооцно, хугацааны гаралтгүй. ' +
            '«Дохионы түүх»-ийн симуляцаас өөр арга.'
        )
      );
    }
    meta.appendChild(el('div', null, 'Зардал: 0.13 = нэг удаагийн хэмжсэн spread (зөвхөн spread); 0.30, 0.60 = тооцоолсон зардал (MOT Capital-ийн бодит зардал тодорхойгүй).'));
    if (typeof data.generated_at === 'string') {
      meta.appendChild(el('div', null, 'Тооцоолсон: ' + data.generated_at));
    }
    const report = el('div', null, 'Тайлан: ');
    report.appendChild(el('code', null, BACKTEST_REPORT));
    meta.appendChild(report);
    meta.appendChild(el('div', null, 'Энэ бол симуляц: брокер дээрх бодит арилжаа биш, санхүүгийн зөвлөгөө биш.'));
    nodes.push(meta);
    host.replaceChildren.apply(host, nodes);
  }

  // ----- «Дараагийн swing»

  const SWING_STATE = {
    up: ['Өсөх', 'up', 'up'],
    down: ['Буурах', 'down', 'down'],
    wait: ['Хүлээх', 'warn', 'pause'],
  };
  const H1_WORDS = {
    up: 'өсөх (оргил, ёроол хоёулаа өндөрсөж байна)',
    down: 'буурах (оргил, ёроол хоёулаа намсаж байна)',
    range: 'тодорхой чиггүй (хажуугийн хөдөлгөөн)',
  };
  const SWING_MISSING = {
    no_candles: 'M15 лаа хараахан алга. Ханш ирэхэд энд гарна.',
    not_enough_candles: 'Swing-ийг тооцох хэмжээний M15 лаа хараахан хүрэлцэхгүй байна.',
  };

  function pivotOk(p) {
    return p && typeof p === 'object' && isNum(p.price) && isNum(p.time);
  }

  function pricesText(list) {
    return (Array.isArray(list) ? list.filter(pivotOk) : [])
      .map(function (p) {
        return fmtPrice(p.price);
      })
      .join(' → ');
  }

  // Plain words for a beginner (the owner asked on 2026-11-25): the big picture is the 1-hour chart's
  // structure (data.state), the near term is the latest M15 break or retest; when they point different
  // ways the page says so.
  const SWING_BIG = { up: 'өгсөж байна', down: 'уруудаж байна', wait: 'тодорхой чиглэлгүй' };
  const SWING_NEAR = {
    up: { up: 'дээшээ үргэлжилж байна', down: 'дээшээ сэргэж байна', wait: 'дээшээ хөдөлж байна' },
    down: { up: 'доошоо буцаж байна', down: 'доошоо үргэлжилж байна', wait: 'доошоо хөдөлж байна' },
  };
  const SWING_EVENTS_SHOWN = 3; // «Дэлгэрэнгүй»: the last M15 events, the same level and kind once

  /* The M15 breaks and retests of the answer: [{kind: 'break' | 'retest', dir: 'up' | 'down', level, at}]. */
  function swingEvents(reasons) {
    const list = [];
    for (const reason of reasons) {
      const data = reason.data && typeof reason.data === 'object' ? reason.data : null;
      const kind = reason.code === 'm15_break' ? 'break' : reason.code === 'm15_retest' ? 'retest' : null;
      if (!kind || !data || (data.direction !== 'up' && data.direction !== 'down') || !isNum(data.level) || !isNum(data.at)) {
        continue;
      }
      list.push({ kind: kind, dir: data.direction, level: data.level, at: data.at });
    }
    return list;
  }

  /* The events newest first, each level and kind once (with its latest time). */
  function latestSwingEvents(events) {
    const byKey = new Map();
    for (const e of events) {
      const key = e.kind + '|' + e.dir + '|' + e.level.toFixed(2);
      const kept = byKey.get(key);
      if (!kept || e.at > kept.at) {
        byKey.set(key, e);
      }
    }
    return Array.from(byKey.values()).sort(function (a, b) {
      return b.at - a.at;
    });
  }

  /* One short sentence for one M15 event. */
  function swingEventText(e, now) {
    const price = fmtPrice(e.level);
    let text;
    if (e.kind === 'break') {
      text = e.dir === 'up'
        ? 'Үнэ ' + price + '-аас дээш гарч хаагдсан (эсэргүүцлийг эвдсэн).'
        : 'Үнэ ' + price + '-аас доош орж хаагдсан (дэмжлэгийг эвдсэн).';
    } else {
      text = e.dir === 'up'
        ? 'Үнэ ' + price + ' хүртэл буцаж бууж шалгаад дахин дээш хаагдсан.'
        : 'Үнэ ' + price + ' хүртэл буцаж өгсөж шалгаад дахин доош хаагдсан.';
    }
    return fmtStamp(e.at, now) + ': ' + text;
  }

  function swingLevelNode(className, sentence, price, words) {
    const box = el('div', 'swing-level ' + className);
    const left = el('div', 'swing-level-text');
    left.append(el('div', null, sentence), el('div', 'swing-sub', words));
    box.append(left, el('span', 'num', fmtPrice(price)));
    return box;
  }

  const SWING_STALE_AFTER = 2 * 900; // seconds: the analysed M15 candle closed more than two candles ago

  /* Why the swing view is out of date, or null: the feed is late or down, the server is lost, or the
     analysed candle is older than two M15 candles by the clock. */
  function swingStaleReason(data, now) {
    if (state.lost) {
      return 'сервертэй холбоо тасарсан';
    }
    const feed = state.tick && state.tick.feed;
    if (feed === 'down') {
      return 'ханш тасарсан';
    }
    if (feed === 'late') {
      return 'ханш хоцорч байна';
    }
    if (data && isNum(data.analysed_at) && isNum(now) && now - data.analysed_at > SWING_STALE_AFTER) {
      return 'шинжилсэн лаа 2 M15 лаанаас хуучин';
    }
    return null;
  }

  function renderSwing() {
    const swing = panels.swing;
    const data = swing.data;
    const now = estimatedNow();
    const stale = data && data.available === true ? swingStaleReason(data, now) : null;
    const key = JSON.stringify([data, state.offset, now === null ? '' : dayIndex(now), swing.error, swing.okServer, stale]);
    if (key === swing.viewKey) {
      return;
    }
    swing.viewKey = key;
    const host = $('swing-body');
    host.classList.toggle('is-stale', Boolean(stale));
    if (!data) {
      host.replaceChildren(swing.error ? panelErrorNode(swing, 'Swing-ийн харагдацыг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна'));
      return;
    }
    const nodes = [];
    if (swing.error) {
      nodes.push(staleNode(swing, 'Swing-ийн харагдацыг шинэчилж чадсангүй, доорх нь өмнөх хариу.'));
    }
    if (data.available !== true) {
      nodes.push(el('div', 'empty', pick(SWING_MISSING, data.reason) || 'Swing-ийн харагдац одоогоор алга.'));
      host.replaceChildren.apply(host, nodes);
      return;
    }
    const word = pick(SWING_STATE, data.state) || ['Тодорхойгүй', 'muted', 'clock'];
    const big = pick(SWING_BIG, data.state);
    const head = el('div', 'swing-state tone-' + word[1]);
    const headText = el('span', 'swing-big');
    headText.append(el('span', 'swing-big-label', 'Том зураг (1 цагийн график):'), el('span', null, big || 'тодорхойгүй'));
    head.append(icon(word[2], 24, 2.6), headText);
    if (stale) {
      const tag = el('span', 'tag tag-warn', 'Хуучирсан');
      tag.title = 'Энэ шинжилгээ шинэчлэгдээгүй: ' + stale;
      head.appendChild(tag);
    }
    nodes.push(head);
    if (stale) {
      nodes.push(el('div', 'swing-stale', 'Хуучирсан: ' + stale + '. Доорх түвшнүүд сүүлийн шинжилгээнийх, одоогийн ханшид тохирохгүй байж болно.'));
    }

    // The near term: the direction of the latest M15 break or retest only.
    const reasons = Array.isArray(data.reasons) ? data.reasons.filter(function (r) { return r && typeof r === 'object'; }) : [];
    const events = latestSwingEvents(swingEvents(reasons));
    const near = events.length ? events[0].dir : null;
    const nearLine = el('div', 'swing-near');
    nearLine.append(
      el('span', 'swing-near-label', 'Ойрын хөдөлгөөн (15 минутын график): '),
      el(
        'strong',
        near ? 'tone-' + near : 'tone-muted',
        near ? SWING_NEAR[near][data.state === 'up' || data.state === 'down' ? data.state : 'wait'] : 'тодорхой хөдөлгөөн алга'
      )
    );
    nodes.push(nearLine);
    if (near && (data.state === 'up' || data.state === 'down')) {
      if (near !== data.state) {
        const warn = el('div', 'swing-conflict');
        warn.append(
          el('strong', null, '⚠ Хоёр нь зөрж байна: итгэл бага.'),
          el(
            'span',
            null,
            ' Том зураг ' + big + ', харин сүүлийн 15 минутын лаанууд ' + (near === 'up' ? 'дээшээ' : 'доошоо') +
              ' хөдөлж байна. Аль нь давамгайлахыг доорх түвшнүүд харуулна.'
          )
        );
        nodes.push(warn);
      } else {
        nodes.push(el('div', 'swing-together', 'Хоёр нь нэг чиглэлтэй.'));
      }
    }

    // The levels, each in one plain sentence; what the word means right under it.
    const levels = el('div', 'swing-levels');
    const confirm = Array.isArray(data.confirm_levels) ? data.confirm_levels.filter(pivotOk) : [];
    for (const p of confirm) {
      const high = p.kind === 'high';
      levels.appendChild(
        swingLevelNode(
          'is-confirm',
          fmtPrice(p.price) + (high ? '-аас дээш хаагдвал өсөлт батлагдана.' : '-аас доош хаагдвал уналт батлагдана.'),
          p.price,
          'Батлах түвшин: 15 минутын графикийн ойрын ' +
            (high ? 'эсэргүүцэл (үнэ өмнө нь эндээс доош эргэж байсан).' : 'дэмжлэг (үнэ өмнө нь эндээс дээш эргэж байсан).')
        )
      );
    }
    if (!confirm.length) {
      levels.appendChild(el('div', 'swing-sub', 'Батлах түвшин алга: 15 минутын графикт ойрын эсэргүүцэл, дэмжлэг олдсонгүй.'));
    }
    if (pivotOk(data.invalidate_level) && (data.state === 'up' || data.state === 'down')) {
      const up = data.state === 'up';
      levels.appendChild(
        swingLevelNode(
          'is-invalidate',
          fmtPrice(data.invalidate_level.price) +
            (up ? '-аас доош орвол «өснө» гэсэн таамаг хүчингүй (буруу) болно.' : '-аас дээш гарвал «буурна» гэсэн таамаг хүчингүй (буруу) болно.'),
          data.invalidate_level.price,
          'Хүчингүй болох түвшин: 1 цагийн графикийн сүүлийн ' + (up ? 'өндөрссөн ёроол' : 'намссан оргил') +
            '. Үнэ үүнийг давбал том зургийн чиглэл өөрчлөгдсөн гэсэн үг.'
        )
      );
    } else {
      levels.appendChild(el('div', 'swing-sub', 'Том зураг тодорхой чиглэлгүй тул «хүчингүй болох» (таамаг буруу болох) түвшин алга.'));
    }
    nodes.push(levels);

    // «Дэлгэрэнгүй»: closed by default (remembered while the page is open); a native details element,
    // so it opens with Enter or Space too.
    const details = el('details', 'swing-details');
    details.open = swing.detailsOpen === true;
    details.addEventListener('toggle', function () {
      swing.detailsOpen = details.open;
    });
    details.appendChild(el('summary', null, 'Дэлгэрэнгүй'));
    if (isNum(data.analysed_at)) {
      details.appendChild(
        el(
          'div',
          'swing-sub',
          'Шинжилсэн лаа: M15 · ' + (isNum(data.candle_time) ? fmtStamp(data.candle_time, now) + EN_DASH : '') +
            fmtStamp(data.analysed_at, now) + ' (' + zoneName() + ')' +
            (isNum(data.last_close) ? ' · хаалт ' + fmtPrice(data.last_close) : '') + (isNum(data.atr) ? ' · ATR ' + fmtPrice(data.atr) : '')
        )
      );
    }
    const h1 = reasons.find(function (r) { return r.code === 'h1_structure'; });
    const h1Data = h1 && h1.data && typeof h1.data === 'object' ? h1.data : data.h1 && typeof data.h1 === 'object' ? data.h1 : null;
    details.appendChild(el('div', 'swing-group-title', '1 цагийн график (том зураг)'));
    const h1List = el('ul', 'swing-reasons');
    if (h1Data) {
      h1List.appendChild(el('li', null, 'Бүтэц: ' + (pick(H1_WORDS, h1Data.state) || DASH)));
      const highs = pricesText(h1Data.highs);
      const lows = pricesText(h1Data.lows);
      if (highs) {
        h1List.appendChild(el('li', null, 'Сүүлийн оргилууд: ' + highs));
      }
      if (lows) {
        h1List.appendChild(el('li', null, 'Сүүлийн ёроолууд: ' + lows));
      }
      h1List.appendChild(el('li', 'swing-sub', 'Оргил, ёроол хоёулаа өндөрсөж байвал «өгсөж байна», хоёулаа намсаж байвал «уруудаж байна» гэж үзнэ.'));
    } else {
      h1List.appendChild(el('li', null, '1 цагийн бүтцийн мэдээлэл алга.'));
    }
    details.appendChild(h1List);
    const shown = Math.min(events.length, SWING_EVENTS_SHOWN); // the heading states only what is listed
    details.appendChild(
      el('div', 'swing-group-title', '15 минутын график' + (shown > 1 ? ': сүүлийн ' + shown + ' үйл явдал' : shown === 1 ? ': сүүлийн үйл явдал' : ''))
    );
    const m15List = el('ul', 'swing-reasons');
    for (const e of events.slice(0, shown)) {
      m15List.appendChild(el('li', null, swingEventText(e, now)));
    }
    if (!events.length) {
      m15List.appendChild(el('li', null, 'Сүүлийн үед эвдрэл, буцаж шалгасан хөдөлгөөн алга.'));
    }
    for (const reason of reasons) {
      const p = reason.data && typeof reason.data === 'object' ? reason.data : null;
      if (p && isNum(p.price) && (reason.code === 'm15_resistance' || reason.code === 'm15_support')) {
        m15List.appendChild(
          el('li', 'swing-sub', (reason.code === 'm15_resistance' ? 'Ойрын эсэргүүцэл (дээд саад): ' : 'Ойрын дэмжлэг (доод түшиг): ') + fmtPrice(p.price))
        );
      }
    }
    details.appendChild(m15List);
    const raw = swingEvents(reasons).length;
    if (raw > shown) {
      details.appendChild(
        el('div', 'swing-sub', 'Давтагдсан мөрийг нэгтгэж, хамгийн сүүлийнхийг л харуулав (нийт ' + raw + ' үйл явдал).')
      );
    }
    nodes.push(details);

    const agree = el('div', 'swing-agree');
    agree.appendChild(el('div', 'swing-group-title', 'Одоогийн дохионы F1 / F2 тохирол · туршилтын'));
    const a = data.agreement;
    if (a && typeof a === 'object' && (a.side === 'BUY' || a.side === 'SELL')) {
      const yes = function (value) {
        return value === true ? 'тийм' : value === false ? 'үгүй' : DASH;
      };
      agree.appendChild(el('div', null, a.side + ' дохио' + (isNum(a.signal_time) ? ' · ' + fmtStamp(a.signal_time, now) : '')));
      agree.appendChild(el('div', null, 'F1 (swing-ийн чиглэл дохиотой таарсан): ' + yes(a.f1)));
      agree.appendChild(el('div', null, 'F2 (F1 ба тэр чиглэлд сүүлийн эвдрэл, retest): ' + yes(a.f2)));
      agree.appendChild(el('div', 'swing-sub', 'Туршилтын шүүлтүүр: дохиог хаахгүй, өөрчлөхгүй.'));
    } else {
      agree.appendChild(el('div', 'swing-sub', 'Одоо хүчинтэй дохио алга.'));
    }
    nodes.push(agree);
    host.replaceChildren.apply(host, nodes);
  }

  // ----- price lines the user asked for: an old signal's levels, the swing levels

  const swingLines = { on: readStore(STORE.swingLines) === '1', lines: [], key: '', levels: null };

  /* {min, max} of every level that must stay in view: the current signal, an old one, the swing levels. */
  function allLevels() {
    if (chart.cleanView) return null;
    let min = Infinity;
    let max = -Infinity;
    for (const levels of [chart.levels, focus.levels, swingLines.levels, analysisChart.levels]) {
      if (levels && isNum(levels.min) && isNum(levels.max)) {
        min = Math.min(min, levels.min);
        max = Math.max(max, levels.max);
      }
    }
    return min <= max ? { min: min, max: max } : null;
  }

  function removeLines(list) {
    for (const line of list) {
      try {
        chart.series.removePriceLine(line);
      } catch (error) {
        /* already gone */
      }
    }
    return [];
  }

  function addLine(list, price, color, style, labelled, title) {
    list.push(
      chart.series.createPriceLine({
        price: price,
        color: color,
        lineStyle: style,
        lineWidth: 2,
        axisLabelVisible: labelled,
        title: title,
      })
    );
  }

  /* The swing's confirmation and invalidation levels on the chart while the toggle is on. */
  function syncSwingLines() {
    const button = $('swing-lines');
    if (button) {
      button.setAttribute('aria-pressed', swingLines.on ? 'true' : 'false');
      setText(button, swingLines.on ? 'Түвшинг графикаас арилгах' : 'Эдгээр түвшнийг график дээр зурах');
    }
    if (!chart.series) {
      return;
    }
    const data = panels.swing.data;
    const prices = [];
    if (!chart.cleanView && swingLines.on && data && data.available === true) {
      for (const p of Array.isArray(data.confirm_levels) ? data.confirm_levels : []) {
        if (pivotOk(p)) {
          prices.push(['confirm', p.price]);
        }
      }
      if (pivotOk(data.invalidate_level)) {
        prices.push(['invalidate', data.invalidate_level.price]);
      }
    }
    const key = JSON.stringify(prices);
    if (key === swingLines.key) {
      return;
    }
    swingLines.lines = removeLines(swingLines.lines);
    swingLines.key = key;
    swingLines.levels = null;
    if (!prices.length) {
      return;
    }
    const style = window.LightweightCharts.LineStyle;
    let min = Infinity;
    let max = -Infinity;
    for (const item of prices) {
      if (item[0] === 'confirm') {
        addLine(swingLines.lines, item[1], COLOR.warn, style.LargeDashed, true, 'Батлагдах');
      } else {
        addLine(swingLines.lines, item[1], COLOR.invalidate, style.Solid, true, 'Таамаг буруу болох');
      }
      min = Math.min(min, item[1]);
      max = Math.max(max, item[1]);
    }
    swingLines.levels = { min: min, max: max };
  }

  function toggleSwingLines() {
    swingLines.on = !swingLines.on;
    writeStore(STORE.swingLines, swingLines.on ? '1' : '0');
    safe(syncSwingLines);
  }

  // ----- an old signal on the chart: a history or outcomes row clicked

  // autoTf: the interval may change by itself to one that holds the signal's time (a journal row's «График дээр
  // харах»); switchedFrom: the interval it changed from, said on the focus bar.
  const focus = {
    row: null, lines: [], levels: null, pendingMove: false, suggest: null, autoTf: false, switchedFrom: null, autoTarget: null,
    autoFirst: null, // the first loaded candle before the last automatic switch
    original: null, serialMissing: false,
    feed: null,
  };

  /*
   * The fields of a log row or a journal row that are drawn; null when one is missing. A journal row (signal_time)
   * that was filled also brings its simulation (sim): the fill, the TP / SL measured from the fill (the levels that
   * decided the result) and the exit. The reference TP / SL (from the reference entry) are drawn only without it.
   */
  function focusRowOf(row) {
    if (!row || typeof row !== 'object') {
      return null;
    }
    const time = isNum(row.signal_time) ? row.signal_time : row.time;
    const out = {
      side: row.side, time: time, zone_low: row.zone_low, zone_high: row.zone_high, sl: row.sl, tp: row.tp, entry: row.entry,
      sim: null, state: null, netR: null,
      expires: row.expires_at, origin: row.origin, decidedAt: row.decided_at, uncertainAt: null,
    };
    if ((out.side !== 'BUY' && out.side !== 'SELL') || ![out.time, out.zone_low, out.zone_high, out.sl, out.tp].every(isNum)) {
      return null;
    }
    const o = isNum(row.signal_time) && row.outcome && typeof row.outcome === 'object' ? row.outcome : null;
    if (o) {
      out.state = typeof o.state === 'string' ? o.state : null;
      out.netR = isNum(o.net_r) ? o.net_r : null;
      out.uncertainAt = o.uncertain_time;
      if ([o.fill_price, o.fill_time, o.take_profit, o.stop_loss].every(isNum)) {
        const exited = isNum(o.exit_price) && isNum(o.exit_time) && Boolean(pick(EXIT_WORDS, o.exit_reason));
        out.sim = {
          fill: o.fill_price, fillTime: o.fill_time, tp: o.take_profit, sl: o.stop_loss,
          exit: exited ? o.exit_price : null, exitTime: exited ? o.exit_time : null, reason: exited ? o.exit_reason : null,
        };
      }
    }
    return out;
  }

  function positionOverlayRow(picked, focused, observedAt) {
    if (!picked || !isNum(picked.expires) || picked.expires <= picked.time ||
        picked.zone_low <= 0 || picked.zone_high < picked.zone_low) {
      return null;
    }
    const sim = picked.sim;
    const entry = sim ? sim.fill : picked.entry;
    const tp = sim ? sim.tp : picked.tp;
    const sl = sim ? sim.sl : picked.sl;
    if (![entry, tp, sl].every(isNum) || Math.min(entry, tp, sl) <= 0 ||
        !(picked.side === 'BUY' ? sl < entry && entry < tp : picked.side === 'SELL' && tp < entry && entry < sl)) {
      return null;
    }
    const dispatched = (picked.origin === 'live' || picked.origin === 'late') && isNum(picked.decidedAt)
      ? Math.max(picked.time, picked.decidedAt) : picked.time;
    // A recorded fill can be at the candle open, a few seconds before the live dispatch.
    const zoneStart = sim ? Math.min(dispatched, sim.fillTime) : dispatched;
    const windowEnd = picked.state === 'uncertain' && isNum(picked.uncertainAt)
      ? Math.min(picked.expires, Math.max(zoneStart, picked.uncertainAt)) : picked.expires;
    if (zoneStart < picked.time || zoneStart >= picked.expires || (sim && sim.fillTime >= picked.expires)) {
      return null;
    }
    let end = sim ? sim.exitTime : windowEnd;
    if (sim && end === null) {
      if (picked.state === 'uncertain') {
        end = picked.uncertainAt;
      } else if (picked.state === 'open') {
        end = isNum(observedAt) ? Math.max(sim.fillTime, observedAt) : sim.fillTime;
      }
    }
    const start = sim ? sim.fillTime : zoneStart;
    if (!isNum(end) || end < start) {
      return null;
    }
    const zoneOnly = !sim && (picked.state === 'no_entry' || picked.state === 'uncertain');
    const position = zoneOnly ? { start: null, end: null, entry: null, tp: null, sl: null } : { start, end, entry, tp, sl };
    return {
      ...position, side: picked.side, zoneStart, zoneEnd: end,
      active: sim ? picked.state === 'open' : picked.state === 'pending_entry',
      zoneLow: picked.zone_low, zoneHigh: picked.zone_high, filled: Boolean(sim), focused,
    };
  }

  function resetPositionFeed(sourceChanged = false) {
    const job = panels.positions;
    Object.assign(job, { data: null, at: 0, busy: false, error: null, retryAt: 0, seq: job.seq + 1 });
    if (sourceChanged) Object.assign(job, {overview: null, okServer: null});
  }

  function pollPositionStudy() {
    const tf = SIGNAL_INTERVALS.includes(chart.tf) ? chart.tf : 'M15', job = panels.positions;
    if (!panelDue(job, PANEL_EVERY_MS.positions)) return;
    const pending = runPanelJob(job, '/api/timeframe-positions?tf=' + encodeURIComponent(tf), function (body) {
      takePositions(body, tf);
    });
    safe(renderPositionStatus);
    safe(renderChartSignalStatus);
    return pending.then(function () {
      safe(renderPositionStatus);
      safe(renderChartSignalStatus);
      safe(refreshFocusedPosition);
      safe(updateMarkers);
      safe(requestPositionRedraw);
    });
  }

  function readChartSignals(rows, tf, through, feed) {
    const step = STEP[tf], byClose = new Map();
    const trend = !ENTRY_INTERVALS.includes(tf);
    for (const row of rows) {
      if (!row || row.timeframe !== tf || (row.side !== 'BUY' && row.side !== 'SELL') ||
          rowFeedProblem(row, feed, tf) || !Number.isSafeInteger(row.candle_time) || row.candle_time < 0 ||
          !Number.isSafeInteger(row.signal_time) || row.candle_time % step !== 0 ||
          row.signal_time !== row.candle_time + step || !isNum(through) || row.signal_time > through ||
          (trend ? row.origin !== 'trend' : row.origin === 'trend') ||
          (row.origin === 'legacy_m15' && tf !== 'M15')) continue;
      if (!byClose.has(row.signal_time)) byClose.set(row.signal_time, row);
    }
    if (rows.length && !byClose.size) throw new Error('timeframe signals: invalid history');
    return Array.from(byClose.values()).sort((a, b) => b.signal_time - a.signal_time);
  }

  function chartSignalFeedStatus(body, tf, study = body.analysis) {
    let status = body.status;
    if (study && typeof study.ready === 'boolean') {
      status = study.ready ? 'ready' : ['unavailable', 'stale'].includes(study.reason) ? study.reason : 'warming_up';
    }
    if (status !== 'ready' || !ENTRY_INTERVALS.includes(tf)) return status;
    const reasons = new Set();
    for (const context of Array.isArray(body.overview) ? body.overview : []) {
      if (!context || context.ready !== false) continue;
      const higher = ['M30', 'H1', 'H4'].includes(context.timeframe) && STEP[context.timeframe] > STEP[tf];
      // The minute clock is required on every interval. Only higher confirmations need a warmed-up score.
      if (higher || (context.timeframe === 'M1' && ['unavailable', 'stale'].includes(context.reason))) reasons.add(context.reason);
    }
    if (reasons.has('unavailable')) return 'unavailable';
    if (reasons.has('stale') || (isNum(body.observed_at) && study && body.observed_at < study.as_of)) return 'stale';
    if (reasons.size || body.observed_at === null) return 'warming_up';
    return 'ready';
  }

  function readSignalOverview(body) {
    const frames = {};
    for (const tf of SIGNAL_INTERVALS) {
      const latest = body.latest_signals[tf];
      const study = body.overview.find(item => item && item.timeframe === tf);
      if (!study || latest === undefined) throw new Error('timeframe signals: missing interval');
      const through = ENTRY_INTERVALS.includes(tf) ? body.observed_at : study.as_of;
      const feed = {...body.feed, timeframe: tf};
      frames[tf] = {
        latest: latest === null ? null : readChartSignals([latest], tf, through, feed)[0],
        status: chartSignalFeedStatus(body, tf, study),
        asOf: study.as_of, score: study.score,
      };
    }
    return {feed: body.feed, frames, selectiveOnly: body.selective_only === true};
  }

  function takePositions(body, tf) {
    const feed = body && body.feed;
    if (!feed || typeof feed.source !== 'string' || !feed.source || typeof feed.symbol !== 'string' || !feed.symbol || feedMismatch(feed) ||
        feed.timeframe !== tf || !SIGNAL_INTERVALS.includes(tf) || !Array.isArray(body.rows) || !Array.isArray(body.signals) ||
        !body.latest_signals || !Array.isArray(body.overview) || !body.analysis || body.analysis.timeframe !== tf ||
        (!ENTRY_INTERVALS.includes(tf) && body.rows.length) ||
        !['ready', 'warming_up', 'stale', 'unavailable'].includes(body.status) ||
        (body.observed_at !== null && !isNum(body.observed_at))) {
      throw new Error('timeframe positions: not the expected answer');
    }
    const entries = [];
    for (const row of body.rows) {
      if (!row || row.timeframe !== tf || rowFeedProblem(row, feed, tf)) continue;
      const picked = focusRowOf(row);
      const box = positionOverlayRow(picked, false, body.observed_at);
      if (box) entries.push({ id: row.id, picked, box, qualified: row.selective_qualified === true });
    }
    if (body.rows.length && !entries.length) throw new Error('positions: no drawable rows in answer');
    const through = ENTRY_INTERVALS.includes(tf) ? body.observed_at : body.analysis.as_of;
    const overview = readSignalOverview(body);
    panels.positions.data = {
      feed, entries, signals: readChartSignals(body.signals, tf, through, feed),
      current: body.current, status: body.status, signalStatus: chartSignalFeedStatus(body, tf),
      selection: body.selection, selectiveOnly: body.selective_only === true, asOf: body.analysis.as_of,
    };
    panels.positions.overview = overview;
  }

  function currentPositionData() {
    const data = panels.positions.data;
    return data && data.feed.source === state.source.name && data.feed.symbol === state.source.symbol &&
      data.feed.timeframe === chart.tf ? data : null;
  }

  function chartPositionData() {
    const data = currentPositionData();
    return data && SIGNAL_INTERVALS.includes(chart.tf) && chart.loadedTf === chart.tf && chart.info &&
      chart.info.source === data.feed.source && chart.info.symbol === data.feed.symbol ? data : null;
  }

  function chartPositionEntries() {
    const data = chartPositionData();
    if (!data || !ENTRY_INTERVALS.includes(chart.tf)) return [];
    if (!data.selectiveOnly) return data.entries;
    return data.entries.filter(item => item.qualified || item.box.active || item.picked === focus.row);
  }

  /*
   * The boxes on the chart: all of them with «5/5 ба симуляц» on; with it off, in selective mode only the admitted
   * plans (they were announced, 2026-12-16), otherwise none.
   */
  function drawnPositionRows() {
    if (positionsOn) return positionOverlayRows();
    if (!selectiveMode()) return [];
    const rows = positionOverlayRows().filter(row => row.qualified);
    if (rows.length && !rows.some(row => row.detail)) {
      // The detailed box was one left out (an older, not admitted position): give the tags to a drawn one.
      const pick = rows.find(row => row.focused) || rows.find(row => row.active) || rows.find(row => row.filled) || rows[0];
      return rows.map(row => ({ ...row, detail: row === pick }));
    }
    return rows;
  }

  function positionOverlayRows() {
    const entries = chartPositionEntries();
    const selected = entries.find(item => item.picked === focus.row && isNum(item.box.sl));
    const detail = selected || entries.find(item => item.box.active) || entries.find(item => item.box.filled);
    return entries.map(item => ({ ...item.box, qualified: item.qualified === true, focused: item === selected,
      detail: item === detail }));
  }

  // A 5/5 confirmation older than this many candles of its interval is drawn faded (2026-12-17, the owner's request).
  const STRIP_FRESH_CANDLES = 4;

  /* How long ago, short, for a strip button: «35 мин», «9 цаг», «2 өдөр». */
  function agoShort(seconds) {
    const s = Math.max(0, seconds);
    if (s < 3600) return Math.max(1, Math.floor(s / 60)) + ' мин';
    if (s < 48 * 3600) return Math.floor(s / 3600) + ' цаг';
    return Math.floor(s / 86400) + ' өдөр';
  }

  /* The same in words: «35 минутын өмнө», «9 цагийн өмнө», «2 өдрийн өмнө». */
  function agoLong(seconds) {
    const s = Math.max(0, seconds);
    if (s < 3600) return Math.max(1, Math.floor(s / 60)) + ' минутын өмнө';
    if (s < 48 * 3600) return Math.floor(s / 3600) + ' цагийн өмнө';
    return Math.floor(s / 86400) + ' өдрийн өмнө';
  }

  /*
   * The 5/5 study's latest confirmation on an interval, outside selective mode: a study, never an announced signal,
   * and worded so (2026-12-16): «M15 · 5/5 BUY (дохио биш) · time (9 цагийн өмнө)», badge «5/5 BUY · 9 цаг». It is the
   * last time the five checks agreed, not the market now: its age is always shown, and `old` (faded) once it is
   * older than STRIP_FRESH_CANDLES candles of its interval (2026-12-17).
   */
  function signalDescription(tf, latest, status, job) {
    const parts = [tf];
    if (!ENTRY_INTERVALS.includes(tf)) parts.push('Чиглэлийн 5/5 шинжилгээ');
    const age = latest && isNum(latest.signal_time) ? Math.max(0, nowSeconds() - latest.signal_time) : null;
    if (latest) {
      parts.push('5/5 ' + latest.side + ' (дохио биш)', fmtDateTime(latest.signal_time) + ' ' + tzText() +
        (age === null ? '' : ' (' + agoLong(age) + ')'));
      if (latest.origin === 'legacy_m15') parts.push('өмнөх M15 дүрэм');
    }
    let badge = '', side = '';
    if (job.error) {
      if (status !== 'loading') parts.push(staleWords(job));
      parts.push(panelErrorText(job.error));
      badge = latest ? 'Хуучирсан' : 'Алдаа';
    } else if (status === 'loading') {
      parts.push('Шинжилгээ ачаалж байна…'); badge = '…';
    } else if (status === 'stale') {
      parts.push('Лааны мэдээлэл хоцорсон.'); badge = 'Хоцорсон';
    } else if (status === 'unavailable') {
      parts.push('Лааны мэдээлэл авах боломжгүй.'); badge = 'Өгөгдөлгүй';
    } else if (status === 'warming_up') {
      parts.push('Хаагдсан лааны түүх цуглуулж байна.'); badge = 'Түүх цуглуулж байна';
    } else if (!latest) {
      parts.push('Батлагдсан 5/5 лаа хүлээж байна.'); badge = 'Хүлээж байна';
    } else {
      side = latest.side;
    }
    const old = age !== null && isNum(STEP[tf]) && age > STRIP_FRESH_CANDLES * STEP[tf];
    const named = latest ? '5/5 ' + latest.side + (age === null ? '' : ' · ' + agoShort(age)) : '';
    return {words: parts.join(' · '), badge: [named, badge].filter(Boolean).join(' · '), side, old};
  }

  function renderDirectionSelection() {
    const node = $('chart-selected-direction'), tf = chart.tf;
    if (!node) return;
    show(node, SIGNAL_INTERVALS.includes(tf));
    node.dataset.side = '';
    if (!SIGNAL_INTERVALS.includes(tf)) {
      setText(node, '');
      return;
    }
    const data = currentPositionData(), job = panels.positions;
    const check = data && data.selection;
    // Outside selective mode the filter only marks 5/5 study episodes: not announced signals (2026-12-16).
    const parts = [selectiveMode() ? 'Шүүсэн дохио' : 'Шүүсэн 5/5 (дохио биш)', tf];
    let detail = '';
    if (job.error || !data || !check || check.cutoff !== 0.70) {
      detail = job.error ? 'Шүүлтүүрийн мэдээллийг шинэчилж чадсангүй.' :
        !data ? 'Шүүлтүүрийн төлөв ачаалж байна.' : 'Шүүлтүүрийн шалгалтын дүн алга.';
    } else {
      const {assessed, selected, scored, correct} = check;
      const counted = [assessed, selected, scored, correct].every(n => Number.isSafeInteger(n) && n >= 0) &&
        correct <= scored && scored <= selected && selected <= assessed;
      if (check.status === 'unverified') {
        if (counted) {
          detail = 'Архивын ' + fmtCount(assessed) + ' үндсэн дохионоос ' + fmtCount(selected) + ' нь шалгарсан. ';
          if (scored > 0) detail += 'Үр дүн нь тодорхой ' + fmtCount(scored) + ' дохионы ' + fmtCount(correct) + ' нь зөв байв. ';
        }
        detail += '70%-ийн онолт батлагдаагүй.';
      } else if (check.status === 'unavailable' || data.signalStatus !== 'ready') {
        detail = 'Шүүлтүүрт шаардлагатай өгөгдөл бэлэн болоогүй.';
      } else if (state.tick && state.tick.market_closed === true) {
        detail = 'Зах зээлийн хаалттай үе.';
      } else if (!state.tick || state.tick.feed !== 'ok' || state.lost || state.reconnecting) {
        detail = 'Шинэ ханш хүлээж байна.';
      } else if (check.status === 'selected') {
        const event = check.selected_signal, latest = data.signals[0], now = nowSeconds();
        const bars = chart.bars, last = bars[bars.length - 1];
        const closed = last && last.closed === false ? bars[bars.length - 2] : last;
        const admitted = !data.selectiveOnly || !ENTRY_INTERVALS.includes(tf) ||
          (event && data.entries.some(item => item.qualified && item.picked.side === event.side &&
            item.picked.time === event.signal_time));
        if (admitted && counted && scored > 0 && correct / scored >= check.cutoff &&
            chartPositionData() === data && !chart.stale && state.tick.market_closed === false &&
            event && latest && event.timeframe === tf && ['BUY', 'SELL'].includes(event.side) &&
            event.side === latest.side && event.signal_time === latest.signal_time &&
            closed && closed.closed === true && closed.time + STEP[tf] === event.signal_time &&
            Number.isSafeInteger(event.signal_time) && event.signal_time === data.asOf &&
            event.signal_time <= now && now < event.signal_time + 60) {
          node.dataset.side = event.side;
          parts.push(event.side, fmtDateTime(event.signal_time) + ' ' + tzText());
        } else {
          detail = 'Шинээр хаагдсан лааны баталгааг хүлээж байна.';
        }
      } else if (check.status === 'waiting') {
        detail = 'Шалгуур хангасан шинэ лаа хүлээж байна.';
      } else {
        detail = 'Шүүлтүүрийн төлөв тодорхойгүй.';
      }
    }
    if (!node.dataset.side) {
      parts.push('Хүлээх');
      if (data && data.selectiveOnly && !job.error && check && ['unverified','unavailable'].includes(check.status)) {
        detail += ' Шинэ оролт, дохионы мэдэгдэл түр зогссон.';
      }
      parts.push(detail);
    }
    setText(node, parts.join(' · '));
    node.dataset.compact = (selectiveMode() ? '' : '5/5 ') + (ENTRY_INTERVALS.includes(tf) ? 'Шүүсэн · ' : 'Чиглэл · ') +
      (node.dataset.side || 'Хүлээх');
    node.title = parts.join(' · ');
  }

  function renderChartSignalStatus() {
    renderDirectionSelection();
    const job = panels.positions, history = job.overview;
    const frames = history && history.feed.source === state.source.name &&
      history.feed.symbol === state.source.symbol ? history.frames : null;
    const selected = currentPositionData();
    const strip = $('chart-signal-strip'), node = $('chart-signal-status');
    let detail = null;
    for (const tf of SIGNAL_INTERVALS) {
      const info = frames && frames[tf];
      const picked = chart.tf === tf;
      const data = picked && selected;
      const latest = data ? data.signals[0] : info && info.latest;
      const status = data ? data.signalStatus : info ? info.status : 'loading';
      const view = history?.selectiveOnly || selected?.selectiveOnly || state.tick?.selective_only
        ? currentStudyDescription(tf, info, status, job)
        : signalDescription(tf, latest, status, job);
      const button = strip && strip.querySelector('[data-signal-tf="' + tf + '"]');
      if (button) {
        setText(button.querySelector('strong'), view.badge);
        button.dataset.side = view.side;
        button.dataset.age = view.old ? 'old' : ''; // faded: an old confirmation, not the market now
        button.dataset.bias = view.bias || '';
        button.setAttribute('aria-pressed', String(picked));
        button.setAttribute('aria-label', view.words);
        button.title = view.words;
        button.disabled = !tfSupported(tf);
      }
      if (picked) detail = view;
    }
    if (node) node.dataset.side = detail ? detail.side : '';
    setText(node, detail ? detail.words : '');
    show(node, Boolean(detail));
  }

  function currentStudyDescription(tf, info, status, job) {
    // The last historical episode may be hours old, even if price has already reversed.
    const now = nowSeconds();
    if (!info || job.error || status !== 'ready' || state.lost || state.tick?.feed !== 'ok' ||
        state.tick.market_closed || !Number.isSafeInteger(info.asOf) ||
        now < info.asOf || now >= info.asOf + STEP[tf]) {
      return {badge: '—', words: tf + ' · Шинэ лааны мэдээлэл хүлээж байна', side: ''};
    }
    const badge = info.score === 5 ? 'Өсөх' : info.score === -5 ? 'Буурах' : '—';
    const words = badge === '—' ? '5 шалгуур нэг чиглэлд нийцээгүй' : '5/5 · ' + badge + ' хандлага';
    const bias = info.score === 5 ? 'up' : info.score === -5 ? 'down' : '';
    return {badge, bias, words: tf + ' · ' + words + ' · ' + fmtDateTime(info.asOf) + ' ' + tzText(), side: ''};
  }

  function handleSignalPick(event) {
    const button = event.target.closest('[data-signal-tf]');
    if (button && !button.disabled) pickTimeframe(button.getAttribute('data-signal-tf'));
  }

  function renderPositionStatus() {
    const node = $('positions-status');
    const tf = chart.tf;
    const data = currentPositionData();
    let words = '';
    if (positionsOn && data && !panels.positions.error && data.status === 'ready' && ENTRY_INTERVALS.includes(tf)) {
      if (data.current && ENTRY_INTERVALS.includes(data.current.timeframe) && data.current.timeframe !== tf) words = data.current.timeframe + ' дээр оролт идэвхтэй байна.';
      else if (!data.selectiveOnly && data.signals.length && data.signalStatus === 'ready' && !data.entries.some(item => item.box.active)) {
        words = 'Дараагийн оролтыг хүлээж байна.';
      }
    }
    setText(node, words);
    show(node, Boolean(words));
  }

  function refreshFocusedPosition() {
    if (focus.original) focusSignal(focus.original, focus.autoTf, true);
  }

  function focusSignal(row, autoTf, refresh) {
    let picked = focusRowOf(row);
    if (!picked || !chart.series) {
      return;
    }
    focus.original = row;
    const data = positionsOn && currentPositionData();
    const rowTf = row.timeframe || state.timeframe;
    const match = data && rowTf === chart.tf && !rowFeedProblem(row, data.feed, rowTf) && data.entries.find(item =>
      item.picked.side === picked.side && item.picked.time === picked.time && (!row.id || item.id === row.id));
    focus.serialMissing = rowTf !== chart.tf || (positionsOn && !match);
    if (match) picked = match.picked;
    if (!positionsOn && !isNum(row.signal_time)) {
      const recent = panels.legs.recent;
      const journal = recent && recent.feed && recent.rows.find(item => item && item.side === picked.side &&
        item.signal_time === picked.time && !rowFeedProblem(item, recent.feed));
      if (journal) picked = focusRowOf(journal) || picked;
    }
    focus.row = picked;
    focus.feed = { source: row.source || state.source.name, symbol: row.source_symbol || state.source.symbol };
    if (!refresh) {
      focus.autoTf = Boolean(autoTf);
      focus.switchedFrom = null;
      focus.autoTarget = null;
      focus.autoFirst = null;
    }
    focus.lines = removeLines(focus.lines);
    focus.levels = null;
    if (!positionsOn && rowTf === chart.tf) {
      const style = window.LightweightCharts.LineStyle;
      const prices = [picked.zone_low, picked.zone_high];
      const sim = picked.sim;
      if (sim) {
        addLine(focus.lines, sim.tp, COLOR.historyTp, style.LargeDashed, true, 'TP (симуляц)');
        addLine(focus.lines, sim.sl, COLOR.historySl, style.LargeDashed, true, 'SL (симуляц)');
        addLine(focus.lines, sim.fill, COLOR.history, style.Solid, true, 'Орсон');
        prices.push(sim.tp, sim.sl, sim.fill);
        if (sim.exit !== null) prices.push(sim.exit);
      } else {
        addLine(focus.lines, picked.tp, COLOR.historyTp, style.LargeDashed, true, 'TP (жишиг)');
        addLine(focus.lines, picked.sl, COLOR.historySl, style.LargeDashed, true, 'SL (жишиг)');
        prices.push(picked.tp, picked.sl);
      }
      addLine(focus.lines, picked.zone_high, COLOR.history, style.Dotted, false, '');
      addLine(focus.lines, picked.zone_low, COLOR.history, style.Dotted, false, '');
      focus.levels = { min: Math.min.apply(null, prices), max: Math.max.apply(null, prices) };
    }
    if (!refresh) focus.pendingMove = true;
    safe(updateMarkers); // the fill and the exit as points on their candles
    safe(requestPositionRedraw);
    focusAfterLoad();
    safe(markFocusedRows);
  }

  /*
   * The old signal's points on the chart (focusSignal), on the candles of the interval on screen: its arrow when the
   * log draws none for it, the fill (a circle at the fill price) and the exit (a square at the exit price). One from
   * closed market hours sits on the last candle before them (candlePlace).
   */
  function focusMarkers(log) {
    const row = focus.row;
    const tf = chart.loadedTf;
    const list = [];
    if (!row || !tf || focus.serialMissing) {
      return list;
    }
    const inLog = log.some(function (item) { return item && item.side === row.side && item.time === row.time; });
    const at = candlePlace(row.time, tf);
    if (!inLog && at !== null) {
      list.push(markerOf(at, row.side, row.side, 'focus:signal', 1));
    }
    const sim = row.sim;
    if (sim) {
      const fillAt = candlePlace(sim.fillTime, tf);
      if (fillAt !== null) {
        list.push({
          time: toChartTime(fillAt), position: 'atPriceMiddle', price: sim.fill, shape: 'circle', color: COLOR.history,
          text: 'Орсон', id: 'focus:fill', size: 1,
        });
      }
      if (sim.exit !== null) {
        const exitAt = candlePlace(sim.exitTime, tf);
        if (exitAt !== null) {
          list.push({
            time: toChartTime(exitAt), position: 'atPriceMiddle', price: sim.exit, shape: 'square',
            color: sim.reason === 'tp' ? COLOR.up : sim.reason === 'sl' ? COLOR.down : COLOR.muted,
            text: 'Гарсан · ' + EXIT_WORDS[sim.reason], id: 'focus:exit', size: 1,
          });
        }
      }
    }
    return list;
  }

  function clearFocus() {
    if (chart.series) {
      focus.lines = removeLines(focus.lines);
    }
    focus.row = null;
    focus.feed = null;
    focus.original = null;
    focus.serialMissing = false;
    focus.levels = null;
    focus.pendingMove = false;
    focus.suggest = null;
    focus.autoTf = false;
    focus.switchedFrom = null;
    focus.autoTarget = null;
    focus.autoFirst = null;
    safe(updateMarkers);
    safe(requestPositionRedraw);
    renderFocusBar();
    safe(markFocusedRows);
  }

  /*
   * Whether the chart on screen holds the old signal's candle, or the last one before the closed hours it fell in
   * (`closed`); when it does not, a longer timeframe whose 1500 candles reach back to it (the chosen one is kept: the
   * reader decides).
   */
  function focusReach() {
    const row = focus.row;
    if (!row || chart.loadedTf !== chart.tf || !chart.bars.length) {
      return { ok: false, loading: true };
    }
    const at = candlePlace(row.time, chart.tf);
    if (at !== null) {
      return { ok: true, at: at, closed: closedAt(row.time) };
    }
    const now = estimatedNow() || row.time;
    let suggest = null;
    for (const tf of ['M15', 'H1', 'H4', 'D1']) {
      const step = STEP[tf];
      if (!(step > (STEP[chart.tf] || 0)) || !tfSupported(tf)) {
        continue;
      }
      if ((now - row.time) / step < CANDLE_LIMIT - 20) {
        suggest = tf;
        break;
      }
    }
    return { ok: false, suggest: suggest, before: candleOpen(row.time, chart.tf) < chart.bars[0].time };
  }

  /* After a load (or a click): move to the old signal when the chart can show it, and say what is shown. */
  function focusAfterLoad() {
    if (!focus.row) {
      return;
    }
    const reach = focusReach();
    if (focus.autoTf && focus.autoTarget !== null && chart.tf !== focus.autoTarget) {
      focus.autoTf = false; // the reader picked another interval meanwhile: theirs stays
    }
    if (focus.autoTf && focus.autoFirst !== null && !reach.loading && chart.bars.length && chart.bars[0].time >= focus.autoFirst) {
      focus.autoTf = false; // the longer interval brought no earlier candles (built from the same history): stop here
    }
    if (!reach.ok && !reach.loading && focus.autoTf && reach.suggest) {
      // A journal row's «График дээр харах»: the interval on screen does not hold its time, so the chart moves to
      // M15 or the shortest longer interval whose candles reach back to it. Its load comes back here; when that one's
      // loaded candles still stop short, the next longer one is tried (each step is longer: M15, H1, H4, D1 at most).
      if (focus.switchedFrom === null) {
        focus.switchedFrom = chart.tf;
      }
      focus.autoTarget = reach.suggest;
      focus.autoFirst = chart.bars.length ? chart.bars[0].time : null;
      focus.pendingMove = true;
      pickTimeframe(reach.suggest);
      renderFocusBar({ ok: false, loading: true });
      return;
    }
    if (reach.ok && focus.pendingMove && chart.api) {
      focus.pendingMove = false;
      focus.autoTf = false;
      const scale = chart.api.timeScale();
      const index = scale.timeToIndex(toChartTime(reach.at), true);
      const range = scale.getVisibleLogicalRange();
      // The width of the chosen «Харах хүрээ» (the chart may not have applied it yet), else the width in view.
      const width = isNum(viewRange.width) && viewRange.width > 0 && !viewRange.manual
        ? viewRange.width
        : range && isNum(range.from) && isNum(range.to) && range.to > range.from ? range.to - range.from : 80;
      if (isNum(index)) {
        const from = index - width * 0.6; // the signal a little right of the middle, the same zoom
        scale.setVisibleLogicalRange({ from: from, to: from + width });
      }
    }
    focus.suggest = reach.ok ? null : reach.suggest || null;
    renderFocusBar(reach);
  }

  function renderFocusBar(reach) {
    const bar = $('focus-bar');
    const row = focus.row;
    if (!row) {
      show(bar, false);
      return;
    }
    const now = estimatedNow();
    let text = 'Түүхийн дохио: ' + row.side + ' · ' + fmtStamp(row.time, now);
    if (!focus.serialMissing) text += ' · орох бүс ' + fmtPrice(row.zone_low) + EN_DASH + fmtPrice(row.zone_high);
    const sim = row.sim;
    if (focus.serialMissing && positionsOn && !ENTRY_INTERVALS.includes(chart.tf)) {
      text += ' · Байрлалыг дохионы интервал дээр харуулна.';
    } else if (focus.serialMissing) {
      text += currentPositionData() ? ' · Графикт ачаалсан дараалсан байрлалуудын дунд энэ дохио алга.' :
        ' · Дараалсан байрлалын мэдээлэл хүлээгдэж байна.';
    } else if (sim) {
      text +=
        ' · орсон ' + fmtPrice(sim.fill) + ' (' + fmtStamp(sim.fillTime, now) + ') · TP ' + fmtPrice(sim.tp) + ' · SL ' +
        fmtPrice(sim.sl) + ' (орсон үнээс)' +
        (sim.exit !== null ? ' · гарсан ' + EXIT_WORDS[sim.reason] + ' ' + fmtPrice(sim.exit) + ' (' + fmtStamp(sim.exitTime, now) + ')' : '') +
        (row.netR !== null ? ' · цэвэр ' + fmtR(row.netR) : '') + ' · симуляц, бодит арилжаа биш';
    } else {
      text += ' · TP ' + fmtPrice(row.tp) + ' · SL ' + fmtPrice(row.sl) + ' (жишиг)' + (row.state ? ' · ' + ((pick(OUT_STATE, row.state) || [DASH])[0]) : '');
    }
    if (focus.switchedFrom && focus.switchedFrom !== chart.tf) {
      text += '. Дохионы цаг ' + focus.switchedFrom + ' дээр багтаагүй тул график ' + chart.tf + ' руу шилжсэн';
    }
    const r = reach || focusReach();
    if (r.closed) {
      text += '. Энэ үед зах зээл хаалттай байсан';
    } else if (r.ok && sim && [sim.fillTime, sim.exitTime].some(function (t) { return isNum(t) && closedAt(t); })) {
      text += '. Орсон эсвэл гарсан үед зах зээл хаалттай байсан';
    }
    if (!r.ok && !r.loading) {
      text +=
        '. ' + chart.tf + ' дээр энэ цаг ачаалсан түүхэнд (' + fmtCount(chart.bars.length) + ' лаа) багтахгүй тул энд харагдахгүй' +
        (focus.suggest ? ': ' + focus.suggest + ' хугацаанд харагдана.' : '.');
    }
    setText($('focus-text'), text);
    const switchButton = $('focus-switch');
    setText(switchButton, focus.suggest ? focus.suggest + ' руу шилжих' : '');
    show(switchButton, Boolean(focus.suggest));
    show(bar, true);
  }

  /* The clicked row stays marked in both tables while its lines are on the chart. */
  function markFocusedRows() {
    const row = focus.row;
    const mark = function (body, rows, timeOf) {
      if (!body) {
        return;
      }
      for (const tr of body.querySelectorAll('[data-i]')) {
        const item = rows ? rows[Number(tr.getAttribute('data-i'))] : null;
        const on = Boolean(row && item && item.side === row.side && timeOf(item) === row.time);
        tr.classList.toggle('is-focused', on);
      }
    };
    const log = state.snap && Array.isArray(state.snap.log) ? state.snap.log.filter(function (r) { return r && typeof r === 'object'; }) : null;
    mark($('log-body'), log, function (item) { return item.time; });
    mark($('out-rows'), panels.out.rows || null, function (item) { return item.signal_time; });
    mark($('recent-body'), panels.recent.rows || null, function (item) { return item.signal_time; });
  }

  function onRowPick(event, rowsOf) {
    const target = event.target && event.target.closest ? event.target.closest('[data-i]') : null;
    if (!target) {
      return;
    }
    const rows = rowsOf();
    const row = rows ? rows[Number(target.getAttribute('data-i'))] : null;
    if (row) {
      showOnChart(row); // the tables are on «Дохионы түүх», the chart on «Шууд самбар»
    }
  }

  // ----- «Зах зээлийн шинжилгээ» (GET /api/analysis, docs/WEB.md "Market analysis")

  /*
   * «Зах зээлийн шинжилгээ» (the owner's request of 2026-12-07, XAUUSD day trading): one card under the signal card
   * (also in one column, up to 1100 px: chart, signal card, this card), drawn from GET /api/analysis
   * (backend/app/analysis.py over core/structure.py and core/levelprob.py). The page works out no structure, zone or
   * probability of its own: it shows the server's.
   *
   * - Top: the higher structure (H1 / H4 / D1) and the nearest zone of the chart's interval (of M15 while the chart
   *   shows an interval the server does not analyse).
   * - Middle: a row per timeframe «Интервал | Бүтэц | Ойрын дэмжлэг | Ойрын эсэргүүцэл | Товч үндэслэл»; a timeframe
   *   without enough closed candles (supported false) or swings (insufficient) is marked. A row (its interval is a
   *   real button) switches the chart's interval and highlights that row's nearest zones; the same row again takes
   *   the highlight off. Under it the server's conflict sentence (conflict_mn).
   * - Bottom: the window «30 мин / 1 цаг / 4 цаг» (apart from the chart's interval, remembered in this browser) and
   *   the targets «Зорилтот үнэ | Хүрэх магадлал | Үнэ хүртэлх зай | Түүхэн жишээний тоо». A probability only where
   *   the server shows one (prob a number, shown true), else «Магадлал тооцоход өгөгдөл хүрэлцээгүй»; up and down
   *   are separate numbers (never made to add up to 100%). The distance (USD and % of the price) has its own column
   *   and style, apart from the probability. A target row draws a dashed price line; the same row again removes it.
   *   A side the price has reached inside its window (the server's reason "reached") shows «Хүрсэн HH:MM» instead
   *   of a percentage and no distance; a set whose window is over (expired) shows «Цонх дууссан» on the other
   *   sides; under "insufficient" or "error" no set is shown. A level 5 ATR or more away gets a short note (its
   *   bin's number is an average over nearer levels). Without a current price the nearest zones say «ханш алга»,
   *   never «алга». The model's walk-forward record and this server's live record are two lines, never blended.
   *   The status line, the top and the timeframe table (#analysis-body) and the targets with the records
   *   (#analysis-targets) are each drawn again only when what they show changes (analysisViewKeys): never for the
   *   check's own time, so a poll keeps a reader's selection, hover and place in the tables.
   * - On the chart, the zones of the interval on screen as translucent green / red ranges under the candles (a
   *   series primitive, drawn on the canvas: no element, no inline style): filled from known_at (the moment the
   *   zone could be known; a thin dotted outline back to its pivot candle), to the right edge while it holds, to
   *   the close that broke it once broken; the holding ones with their state in words («Хүрээгүй», «Шалгасан»), the
   *   broken ones faint and dashed without words (up to 12 holding and 12 broken zones a frame). Only while the
   *   «Бүс» layer toggle is on (on by default; the chart layers below drawAnalysisZones).
   * - Asked for while «Шууд самбар» shows: every 60 s, 5 s after each M15 close (panelDue), again every 10 s (6 times
   *   at most) while the answer does not hold that close yet, and at once for another window. Only the newest
   *   request's answer is taken (runPanelJob), so a late answer never wins. The last answer of each window is kept:
   *   choosing a window again shows its targets at once when they belong to the same target set, while the new one
   *   comes (the older answer's timeframes, price and time never replace newer ones).
   * - A failure is this panel's only: the chart, the candles and the streams never wait for it (every part runs
   *   under safe(); the primitive draws under try / catch). Server strings go through textContent only.
   */
  const ANALYSIS_WINDOWS = ['30m', '1h', '4h'];
  const ANALYSIS_WINDOW_WORDS = { '30m': '30 мин', '1h': '1 цаг', '4h': '4 цаг' };
  const ANALYSIS_TFS = ['M1', 'M5', 'M15', 'M30', 'H1', 'H4', 'D1']; // the server's rows, shortest first
  const ANALYSIS_HIGHER = ['H1', 'H4', 'D1'];
  const ANALYSIS_LEVEL_TF = 'M15'; // the targets' swings and zones (the answer's level_timeframe)
  const ANALYSIS_STATUSES = ['ready', 'stale', 'error', 'insufficient'];
  const ANALYSIS_SIDES = ['up', 'down'];
  const ANALYSIS_EVERY_MS = 60000;
  const ANALYSIS_CATCHUP_MS = 10000; // an answer without the M15 close the ticks showed: asked again this much later
  const ANALYSIS_CATCHUP_TRIES = 6; // ... at most this many times per close
  const ANALYSIS_PROB_NONE = 'Магадлал тооцоход өгөгдөл хүрэлцээгүй';
  const ANALYSIS_NO_SKILL = ' (энэ цонхонд загвар энгийн давтамжаас сайн биш)'; // why "no_skill": not a lack of examples
  const ANALYSIS_WINDOW_ENDED = 'Цонх дууссан'; // a set whose window is over: its outcome is decided, no percentage
  const ANALYSIS_REACHED = 'Хүрсэн'; // a side the price reached inside its window (+ HH:MM): decided, no percentage
  const ANALYSIS_NO_PRICE = 'ханш алга'; // no current price (feed down): the nearest zones are not worked out
  // A level 5 ATR or more away sits in the open-ended 3+ ATR bin, whose number is the bin's average: on the
  // walk-forward test rows such far levels were reached less often than that average in every window
  // (docs/reports/2026-12-07-level-probability.md "Inside the nearest and the farthest bin").
  const ANALYSIS_FAR_X = 5;
  const ANALYSIS_FAR_NOTE = 'маш хол түвшин: ийм зайд түүхэнд үүнээс ч цөөн удаа хүрсэн';
  const STRUCTURE_WORDS = {
    up: ['Өсөх', 'tag-up'],
    down: ['Буурах', 'tag-down'],
    sideways: ['Хажуу', 'tag-neutral'],
    insufficient: ['Хүрэлцээгүй', 'tag-neutral'],
  };
  // «Товч үндэслэл» in the narrow column: the server's structure codes in short words (the full sentence, reason_mn,
  // is the cell's title and the line under the table).
  const STRUCTURE_BRIEF = { hh: 'оргил ↑', lh: 'оргил ↓', eh: 'оргил =', hl: 'ёроол ↑', ll: 'ёроол ↓', el: 'ёроол =' };
  const UNSUPPORTED_BRIEF = { not_available: 'эх сурвалжид алга', unavailable: 'лаа ирээгүй', error: 'тооцоолох алдаа' };
  const ZONE_SIDE_WORDS = { bullish: 'Өсөх бүс', bearish: 'Буурах бүс' };
  const ZONE_STATE_WORDS = { untouched: 'Хүрээгүй', tested: 'Шалгасан', broken: 'Эвдэрсэн' };
  const ANALYSIS_FEED_WORDS = {
    late: 'Ханш хоцорч байна.',
    down: 'Ханш тасарсан.',
    starting: 'Ханшийн урсгал эхэлж байна.',
  };
  // The zones on the canvas (it cannot read the stylesheet): the candles' teal and rose, translucent; fainter once
  // broken, stronger for the row picked.
  const ZONE_COLOR = {
    bullish: {
      fill: 'rgba(50, 200, 172, 0.14)',
      faint: 'rgba(50, 200, 172, 0.06)',
      hot: 'rgba(50, 200, 172, 0.28)',
      line: 'rgba(50, 200, 172, 0.65)',
      text: '#32c8ac',
    },
    bearish: {
      fill: 'rgba(244, 119, 135, 0.14)',
      faint: 'rgba(244, 119, 135, 0.06)',
      hot: 'rgba(244, 119, 135, 0.28)',
      line: 'rgba(244, 119, 135, 0.65)',
      text: '#f47787',
    },
  };

  // The panel's request (runPanelJob's fields) and what it keeps between answers.
  const analysisJob = {
    data: null, at: 0, busy: false, fail: 0, seq: 0, error: null, retryAt: 0, okServer: null,
    viewKey: '', // what #analysis-body shows (analysisViewKeys): drawn again only when it changes
    targetsKey: '', // ... and #analysis-targets
    window: storedChoice(STORE.analysisWindow, ANALYSIS_WINDOWS, '1h'),
    asked: null, // the window of the newest request: another window chosen is asked for at once
    byWindow: {}, // window -> {data, okServer}: the last answer of each window
    catchCandle: null, // the M15 close (open time, panels.candle) the catch-up counts for
    catchTries: 0,
    catchAt: 0, // Date.now() when the catch-up asks again; 0: none planned
    message: '', // what the last row or target click did («analysis-msg»)
    messageFrom: '', // 'row' | 'target': which click said it (an interval change takes a row's message away)
    messageSide: '', // the target side a 'target' message says is drawn ('' after a line was taken off)
    messageTf: '', // the interval a 'row' message's highlight is of ('' for a row message about nothing drawn)
    messageWhat: '', // ... and what that message says is drawn (analysisRowWhat), kept true by analysisRowMessage
    wrap: null, // the timeframe table's scroll region drawn last: its sideways scroll is kept on a redraw
  };

  // What the panel draws on the chart.
  const analysisChart = {
    primitive: null, // the series primitive of the zones (initAnalysisZones)
    series: null, // the candle series it is attached to, and its redraw request
    redraw: null,
    zones: [], // the zones of the interval on screen, in drawing order (syncAnalysisZones)
    key: '',
    dim: false, // the panel shows an older answer: the zones are drawn dimmer
    highlight: null, // {tf, keys, min, max}: the row picked, its nearest zones drawn stronger
    sides: [], // the targets drawn as dashed lines ('up', 'down')
    lines: [],
    linesKey: '',
    lineLevels: null, // {min, max} of those lines
    levels: null, // {min, max} kept inside the chart's price range (allLevels): the highlight and the lines
    zonesOn: false, // the «Бүс» layer toggle (syncLayers): off, no zone is drawn and a row click says so
    afterSync: null, // run after every syncAnalysisZones: the other chart layers of the same answer (syncSmcLayers)
  };

  function wantsAnalysis() {
    return screenShown('live');
  }

  /* An /api/analysis answer checked before anything is drawn from it; anything else throws (a failure, never empty). */
  function analysisAnswer(body, windowName) {
    const ok =
      Boolean(body) &&
      typeof body === 'object' &&
      ANALYSIS_STATUSES.indexOf(body.status) !== -1 &&
      body.window === windowName &&
      isNum(body.updated_at) &&
      Array.isArray(body.timeframes) &&
      body.timeframes.every(function (row) {
        return Boolean(row) && typeof row === 'object' && typeof row.tf === 'string' && typeof row.supported === 'boolean';
      }) &&
      (body.targets === null || (Boolean(body.targets) && typeof body.targets === 'object' && !Array.isArray(body.targets)));
    if (!ok) {
      throw new Error('analysis: not the expected answer');
    }
    return body;
  }

  /* An answer taken: the panel's data (when it is still the window on show) and the last answer of its window. */
  function takeAnalysis(body, windowName) {
    const answer = analysisAnswer(body, windowName);
    const job = analysisJob;
    job.byWindow[windowName] = { data: answer, okServer: nowSeconds() };
    if (windowName === job.window) {
      job.data = answer;
    }
  }

  /* One timeframe's row of an answer, or null. */
  function analysisRowOf(data, tf) {
    if (!data || !Array.isArray(data.timeframes)) {
      return null;
    }
    for (const row of data.timeframes) {
      if (row && typeof row === 'object' && row.tf === tf) {
        return row;
      }
    }
    return null;
  }

  /* A zone the page can draw: a known side and state, low <= high, and when it became knowable. */
  function zoneOk(z) {
    return (
      Boolean(z) &&
      typeof z === 'object' &&
      pick(ZONE_SIDE_WORDS, z.side) !== undefined &&
      pick(ZONE_STATE_WORDS, z.state) !== undefined &&
      isNum(z.low) &&
      isNum(z.high) &&
      z.low <= z.high &&
      isNum(z.known_at)
    );
  }

  function zoneKey(z) {
    return z.side + '|' + z.swing_time + '|' + z.known_at;
  }

  function zoneRangeText(z) {
    return fmtPrice(z.low) + EN_DASH + fmtPrice(z.high);
  }

  /* A target the page can show: a price above 0. */
  function targetOk(t) {
    return Boolean(t) && typeof t === 'object' && isNum(t.price) && t.price > 0;
  }

  /* The probability the server shows for a target (0 to 1), or null: then «Магадлал тооцоход өгөгдөл хүрэлцээгүй». */
  function targetProb(t) {
    return t.shown === true && isNum(t.prob) && t.prob >= 0 && t.prob <= 1 ? t.prob : null;
  }

  /* A shown probability in whole percent; never «0%» or «100%»: a measured frequency, not a certainty. */
  function probText(p) {
    const pct = Math.round(p * 100);
    if (pct >= 100) {
      return '>99%';
    }
    if (pct <= 0) {
      return '<1%';
    }
    return pct + '%';
  }

  /* Whether the panel shows an older answer: its latest request failed, or the server said "stale". */
  function analysisStale() {
    const job = analysisJob;
    return Boolean(job.data) && (Boolean(job.error) || job.data.status === 'stale');
  }

  function analysisSourceText(source) {
    if (!source || typeof source !== 'object' || typeof source.source !== 'string' || !source.source) {
      return '';
    }
    const name = pick(SOURCE_NAMES, source.source) || source.source;
    return typeof source.symbol === 'string' && source.symbol ? name + ' ' + source.symbol : name;
  }

  /*
   * When the server last had fresh data for a "stale" answer: its last check with the feed ok and the newest M15
   * candle in time (last_fresh_at), else the close of the newest M15 candle the analysis holds; never the time of a
   * check that found the feed down (updated_at moves on every check). Null when neither is known.
   */
  function analysisFreshAt(data) {
    if (isNum(data.last_fresh_at)) {
      return data.last_fresh_at;
    }
    const m15 = analysisRowOf(data, ANALYSIS_LEVEL_TF);
    return m15 && isNum(m15.as_of) ? m15.as_of : null;
  }

  // On a holiday of the server's calendar the panel says its percentages do not know holidays (the model was fitted
  // on the plain hours, core.sessions.is_open).
  function analysisHolidayText(tick) {
    return tick && tick.market_holiday && typeof tick.market_holiday === 'object'
      ? ' · Баярын хуваарь: брокер хаалттай байж магадгүй (магадлал баярыг тооцоогүй)'
      : '';
  }

  /*
   * «Шинэчилсэн 16:30 · үнэ 4203.10 · Binance XAUUSDT»: when the answer was made, the price then, the source. A "stale"
   * answer says when its data were last fresh instead («Сүүлд амжилттай 16:00»): the check itself is no news.
   */
  function analysisMetaText(data, now) {
    let when = 'Шинэчилсэн ' + fmtStamp(data.updated_at, now);
    if (data.status === 'stale') {
      const fresh = analysisFreshAt(data);
      when = 'Сүүлд амжилттай ' + (fresh === null ? DASH : fmtStamp(fresh, now));
    }
    const parts = [when];
    if (isNum(data.price)) {
      parts.push('үнэ ' + fmtPrice(data.price));
    }
    const source = analysisSourceText(data.source);
    if (source) {
      parts.push(source);
    }
    return parts.join(' · ');
  }

  /* A status line of the panel with «Дахин оролдох»: `stale` leads with «Хуучирсан · сүүлд амжилттай HH:MM». */
  function analysisBox(stale, text, retry) {
    const box = el('div', stale ? 'panel-error is-stale' : 'panel-error');
    box.setAttribute('role', 'status');
    box.appendChild(icon('warn', 16, 2.4));
    const words = el('span', 'panel-error-text');
    if (stale) {
      words.append(el('strong', 'stale-word', stale), '. ' + text);
    } else {
      words.textContent = text;
    }
    box.appendChild(words);
    const button = el('button', 'btn btn-small retry-btn', 'Дахин оролдох');
    button.type = 'button';
    button.addEventListener('click', retry);
    box.appendChild(button);
    return box;
  }

  /*
   * The line over the panel: no answer and a failure (an error line), an earlier answer and a failure (it stays,
   * under «Хуучирсан · сүүлд амжилттай HH:MM» of the page's last success), or the server's own state: "stale" (the
   * time is when the server last had fresh data: analysisFreshAt), "error" (M15 cannot be worked out, the server's
   * reason) or "insufficient" (too few M15 candles, or too few after a hole: no targets).
   */
  function analysisStatusNode(job, data, now) {
    if (!data) {
      return job.error ? panelErrorNode(job, 'Зах зээлийн шинжилгээг авч чадсангүй.') : null;
    }
    if (job.error) {
      return staleNode(job, 'Зах зээлийн шинжилгээг шинэчилж чадсангүй, доорх нь өмнөх хариу.');
    }
    const retry = function () {
      retryPanel(job);
    };
    if (data.status === 'stale') {
      const fresh = analysisFreshAt(data);
      return analysisBox(
        'Хуучирсан · сүүлд амжилттай ' + (fresh === null ? DASH : fmtStamp(fresh, now)),
        (pick(ANALYSIS_FEED_WORDS, data.feed) || 'Сервер шинжилгээг шинэчилж амжаагүй.') +
          ' Доорх нь сүүлийн шинжилгээ, одоогийн ханшид тохирохгүй байж болно.',
        retry
      );
    }
    const m15 = analysisRowOf(data, ANALYSIS_LEVEL_TF);
    if (data.status === 'error') {
      // The server's own reason (no candles from the source yet, a length it cannot give, a failed computation).
      const why = m15 && typeof m15.reason_mn === 'string' && m15.reason_mn ? m15.reason_mn : 'M15 лааг тооцож чадсангүй';
      return analysisBox('', 'Шинжилгээ бэлэн биш (M15): ' + why + '. Зорилт, магадлал тооцоогүй.', retry);
    }
    if (data.status === 'insufficient') {
      const count = m15 && Number.isInteger(m15.candles) ? ' (' + m15.candles + '/100)' : '';
      const text = m15 && m15.reason === 'hole'
        ? 'M15 дээр тасалдлаас хойш хаагдсан лаа 100-аас цөөн' + count + ' тул зорилт, магадлал тооцоогүй.'
        : 'M15 дээр хаагдсан лаа 100-аас цөөн' + count + ' тул зорилт, магадлал тооцоогүй.';
      return analysisBox('', text, retry);
    }
    return null;
  }

  /* The timeframe whose nearest zone the top line names: the chart's interval when the server analyses it, else M15. */
  function analysisNearTf(data) {
    const row = analysisRowOf(data, chart.tf);
    return row && row.supported ? chart.tf : ANALYSIS_LEVEL_TF;
  }

  /* «Ойрын бүс (M15)»: the nearer of the row's support and resistance to the price, with its state and distance. */
  function analysisNearNode(data) {
    const tf = analysisNearTf(data);
    const row = analysisRowOf(data, tf);
    const price = data.price;
    const box = el('div', 'analysis-near');
    box.appendChild(el('span', 'analysis-key', 'Ойрын бүс (' + tf + ')'));
    let best = null;
    for (const z of row && row.supported ? [row.support, row.resistance] : []) {
      if (!zoneOk(z)) {
        continue;
      }
      const gap = isNum(price) ? Math.max(0, z.side === 'bullish' ? price - z.high : z.low - price) : null;
      if (best === null || (gap !== null && (best.gap === null || gap < best.gap))) {
        best = { zone: z, gap: gap };
      }
    }
    if (!best) {
      let none = 'тооцоогүй';
      if (row && row.supported) {
        none = isNum(price) ? 'алга' : 'одоогийн ' + ANALYSIS_NO_PRICE + ' тул тооцоогүй'; // no price: not "no zone"
      }
      box.appendChild(el('span', 'tone-muted', none));
      return box;
    }
    const z = best.zone;
    box.appendChild(el('strong', z.side === 'bullish' ? 'tone-up' : 'tone-down', ZONE_SIDE_WORDS[z.side] + ' ' + zoneRangeText(z)));
    let where = '';
    if (best.gap !== null) {
      where = best.gap === 0 ? ' · үнэ бүсийн дотор' : ' · үнээс ' + fmtPrice(best.gap) + (z.side === 'bullish' ? ' доор' : ' дээр');
    }
    box.appendChild(el('span', 'analysis-near-meta', ZONE_STATE_WORDS[z.state] + where));
    if (typeof z.reason_mn === 'string' && z.reason_mn) {
      box.appendChild(el('span', 'analysis-why', z.reason_mn));
    }
    return box;
  }

  /* Top: «Том зураг» H1 / H4 / D1 and the nearest zone. */
  function analysisTopNode(data) {
    const top = el('div', 'analysis-top');
    const higher = el('div', 'analysis-higher');
    higher.appendChild(el('span', 'analysis-key', 'Том зураг'));
    const states = data.higher && typeof data.higher === 'object' ? data.higher : {};
    for (const tf of ANALYSIS_HIGHER) {
      const word = pick(STRUCTURE_WORDS, pick(states, tf));
      const chip = el('span', 'tag ' + (word ? word[1] : 'tag-neutral'), tf + ' ' + (word ? word[0] : DASH));
      chip.title = word ? tf + ' бүтэц: ' + word[0] : tf + ': бүтэц тооцоогүй';
      higher.appendChild(chip);
    }
    top.append(higher, analysisNearNode(data));
    return top;
  }

  /* A support or resistance cell: the zone's near edge (the price where it begins) and its state in words; without a
     current price «ханш алга» (the server could not place the zones against a price), never a plain dash. */
  function zoneCellNode(z, edge, priced) {
    if (!zoneOk(z)) {
      return el('span', 'tone-muted', priced === false ? ANALYSIS_NO_PRICE : DASH);
    }
    const box = el('span', 'zone-cell');
    // analysis-zone-state, never the signal card's zone-state (its own font size and layout).
    box.append(el('span', 'zone-edge', fmtPrice(edge)), el('span', 'analysis-zone-state is-' + z.state, ZONE_STATE_WORDS[z.state]));
    box.title = ZONE_SIDE_WORDS[z.side] + ' ' + zoneRangeText(z) + ' · ' + ZONE_STATE_WORDS[z.state];
    return box;
  }

  /* The full reason of a row, as the server wrote it: why it is not worked out, else its structure in words. */
  function structureReason(row) {
    const structure = row.structure && typeof row.structure === 'object' ? row.structure : {};
    const text = row.supported ? structure.reason_mn : row.reason_mn;
    return typeof text === 'string' ? text : '';
  }

  /* «Товч үндэслэл»: «оргил ↑, ёроол ↑», «оргил 1/2, ёроол 2/2» (swings confirmed / needed), «лаа 42/100», … */
  function structureBrief(row) {
    const structure = row.structure && typeof row.structure === 'object' ? row.structure : {};
    if (!row.supported) {
      if (row.reason === 'too_few_candles' || row.reason === 'hole') {
        const count = Number.isInteger(row.candles) ? row.candles : DASH;
        return (row.reason === 'hole' ? 'тасалдал · ' : '') + 'лаа ' + count + '/100';
      }
      return pick(UNSUPPORTED_BRIEF, row.reason) || 'тооцоогүй';
    }
    if (structure.state === 'insufficient') {
      const highs = Array.isArray(structure.last_highs) ? structure.last_highs.length : 0;
      const lows = Array.isArray(structure.last_lows) ? structure.last_lows.length : 0;
      return 'оргил ' + highs + '/2, ёроол ' + lows + '/2';
    }
    const codes = typeof structure.reason === 'string' ? structure.reason.split('_') : [];
    const high = pick(STRUCTURE_BRIEF, codes[0]);
    const low = pick(STRUCTURE_BRIEF, codes[1]);
    return high && low && codes.length === 2 ? high + ', ' + low : structureReason(row);
  }

  /* Middle: one row per timeframe; its interval is a real button (keyboard, screen reader); the row takes clicks too. */
  function analysisTableNode(data) {
    const table = el('table', 'table analysis-table is-clickable');
    const headRow = el('tr');
    for (const item of [
      ['Интервал', '', 'Графикийн интервал (лааны хэмжээ). Дарвал график энэ интервалд шилжиж ойрын бүсийг тодруулна'],
      ['Бүтэц', '', 'Сүүлийн хоёр батлагдсан оргил, ёроолоос: өсөх (HH, HL), буурах (LH, LL), бусад нь хажуу'],
      ['Ойрын дэмжлэг', 'num', 'Үнээс доорх (эсвэл үнийг агуулсан) эвдрээгүй өсөх бүсийн дээд зах'],
      ['Ойрын эсэргүүцэл', 'num', 'Үнээс дээрх (эсвэл үнийг агуулсан) эвдрээгүй буурах бүсийн доод зах'],
      ['Товч үндэслэл', '', ''],
    ]) {
      const th = el('th', item[1], item[0]);
      th.scope = 'col';
      if (item[2]) {
        th.title = item[2];
      }
      headRow.appendChild(th);
    }
    const head = el('thead');
    head.appendChild(headRow);
    const body = el('tbody');
    const hot = analysisChart.highlight;
    for (const tf of ANALYSIS_TFS) {
      const row = analysisRowOf(data, tf);
      if (!row) {
        continue;
      }
      const structure = row.structure && typeof row.structure === 'object' ? row.structure : {};
      const word = row.supported ? pick(STRUCTURE_WORDS, structure.state) : undefined;
      const counted = Boolean(word) && structure.state !== 'insufficient';
      const picked = Boolean(hot) && hot.tf === tf && chart.tf === tf; // only while the chart shows that interval
      const classes = [tf === chart.tf ? 'is-current' : '', counted ? '' : 'is-off', picked ? 'is-picked' : ''];
      const tr = el('tr', classes.filter(Boolean).join(' '));
      tr.setAttribute('data-tf', tf);
      const button = el('button', 'row-open', tf);
      button.type = 'button';
      button.setAttribute('data-focus', 'tf:' + tf);
      button.setAttribute('aria-pressed', picked ? 'true' : 'false');
      button.setAttribute('aria-label', tf + ': график энэ интервалд шилжиж ойрын бүсийг тодруулна');
      const first = cell('analysis-tf', button);
      if (tf === chart.tf) {
        first.appendChild(el('span', 'analysis-now', 'графикт'));
      }
      if (row.stale === true) {
        first.appendChild(el('span', 'tag tag-warn', 'хуучирсан'));
      }
      let stateNode;
      if (!row.supported) {
        stateNode = el('span', 'tag tag-neutral', 'Тооцоогүй');
      } else {
        const shown = word || ['Тодорхойгүй', 'tag-neutral'];
        stateNode = el('span', 'tag ' + shown[1], shown[0]);
      }
      const support = row.supported ? row.support : null;
      const resistance = row.supported ? row.resistance : null;
      const why = cell('analysis-why', structureBrief(row));
      why.title = structureReason(row);
      const priced = row.supported ? isNum(data.price) : null; // a supported row without a price: «ханш алга»
      tr.append(
        first,
        cell('', stateNode),
        cell('num', zoneCellNode(support, support && support.high, priced)),
        cell('num', zoneCellNode(resistance, resistance && resistance.low, priced)),
        why
      );
      body.appendChild(tr);
    }
    table.append(head, body);
    return table;
  }

  /* Whether a target set's window is over: the server says so (expired), or the page's clock has passed its end. */
  function analysisSetEnded(set, now) {
    return Boolean(set) && (set.expired === true || (isNum(set.window_end) && isNum(now) && now >= set.window_end));
  }

  /* Bottom: the targets of the window on show (fixed at their M15 close), or why there are none. */
  function analysisTargetsNodes(job, data, now) {
    const words = ANALYSIS_WINDOW_WORDS[job.window];
    if (!data || data.window !== job.window) {
      return [el('div', 'empty', job.error ? words + ' цонхны зорилтыг авч чадсангүй.' : 'Ачаалж байна')];
    }
    const set = data.targets;
    // Under "insufficient" / "error" no set is shown, even one sent along (it would look current under that line).
    if (!set || data.status === 'insufficient' || data.status === 'error') {
      let why = 'Зорилт хараахан тооцоогүй: ханш хэвийн үед M15 лаа хаагдахад тооцно.';
      if (data.status === 'insufficient') {
        why = 'M15 лаа хүрэлцэхгүй тул зорилт тооцоогүй.';
      } else if (data.status === 'error') {
        why = 'Шинжилгээ бэлэн биш тул зорилт алга.';
      }
      return [el('div', 'empty', why)];
    }
    const nodes = [];
    const when = [];
    if (isNum(set.computed_at)) {
      when.push('Тооцсон ' + fmtStampSec(set.computed_at, now));
    }
    if (isNum(set.price_at_computation)) {
      // The set is the one a training example has: the M15 close's price; the feed's price then only beside it.
      when.push('M15 хаалтын үнэ ' + fmtPrice(set.price_at_computation) + (isNum(set.price_live) ? ' (тэр үеийн ханш ' + fmtPrice(set.price_live) + ')' : ''));
    }
    if (isNum(set.window_start) && isNum(set.window_end)) {
      when.push('цонх ' + fmtStamp(set.window_start, now) + EN_DASH + fmtStamp(set.window_end, now));
    }
    nodes.push(el('p', 'analysis-when', when.join(' · ') || DASH));
    // A set whose window is over (the server says so, or the clock has passed its end): no percentage, said in words.
    const ended = analysisSetEnded(set, now);
    if (ended) {
      nodes.push(el('p', 'analysis-ended', ANALYSIS_WINDOW_ENDED + ': энэ багцын цонх өнгөрсөн тул магадлал харуулахгүй. Дараагийн M15 хаалтад шинэ зорилт гарна.'));
    }
    const table = el('table', 'table targets-table is-clickable');
    const headRow = el('tr');
    for (const item of [
      ['Зорилтот үнэ', '', 'Үнээс дээрх, доорх хамгийн ойрын батлагдсан түвшин (M15 оргил, ёроол эсвэл бүсийн зах)'],
      [
        'Хүрэх магадлал',
        '',
        words + ' цонхны дотор ийм зайтай (ATR-аар) түвшинд хүрсэн түүхэн давтамж: өдрийн бүх цагийн дундаж (сар бүрийг' +
          ' өмнөх саруудаар сургаж шалгасан). Нью-Йоркийн цагаар 08–10 (АНУ-ын өглөө) ба 18–21 цагт түвшинд үүнээс олон' +
          ' удаа, 12–17 цагт цөөн удаа хүрдэг байсан. Цонхны дотор хүрвэл хувийн оронд «Хүрсэн HH:MM».',
      ],
      ['Үнэ хүртэлх зай', 'num', 'M15 хаалтын үнээс түвшин хүртэлх зай: USD ба үнийн хувиар'],
      ['Түүхэн жишээний тоо', 'num', 'Энэ зайн бүлгийн (жишээ нь «3 ATR-аас хол») бүх түүхэн тохиолдлын тоо: хувь нь бүлгийн дундаж'],
    ]) {
      const th = el('th', item[1], item[0]);
      th.scope = 'col';
      th.title = item[2];
      headRow.appendChild(th);
    }
    const head = el('thead');
    head.appendChild(headRow);
    const body = el('tbody');
    for (const side of ANALYSIS_SIDES) {
      const target = set[side];
      const tr = el('tr');
      if (!targetOk(target)) {
        const none = cell('analysis-none', side === 'up' ? 'Үнээс дээр батлагдсан түвшин алга' : 'Үнээс доор батлагдсан түвшин алга');
        none.colSpan = 4;
        tr.appendChild(none);
        body.appendChild(tr);
        continue;
      }
      const drawn = analysisChart.sides.indexOf(side) !== -1;
      tr.setAttribute('data-side', side);
      if (drawn) {
        tr.className = 'is-picked';
      }
      const name = side === 'up' ? 'Дээд' : 'Доод';
      const priceCell = el('td', 'analysis-target');
      const label = el('span', 'analysis-side ' + (side === 'up' ? 'tone-up' : 'tone-down'));
      label.append(icon(side, 14, 2.6), el('span', null, name));
      const button = el('button', 'row-open analysis-price', fmtPrice(target.price));
      button.type = 'button';
      button.setAttribute('data-focus', 'target:' + side);
      button.setAttribute('aria-pressed', drawn ? 'true' : 'false');
      button.setAttribute(
        'aria-label',
        name + ' зорилт ' + fmtPrice(target.price) + ': график дээр тасархай шугам ' + (drawn ? 'арилгах' : 'зурах')
      );
      priceCell.append(label, button);
      if (typeof target.label_mn === 'string' && target.label_mn) {
        priceCell.appendChild(el('span', 'analysis-label', target.label_mn));
      }
      // Reached inside its window (the server says when): decided, so «Хүрсэн HH:MM» instead of a percentage and no
      // distance (the price has traded there since the close it is measured from); also once the window is over.
      const reached = target.reason === 'reached' && isNum(target.reached_at);
      const prob = ended || reached ? null : targetProb(target);
      // No percentage: the server's reason in words when it gives one (the market is closed in that window, the
      // window is over), «…өгөгдөл хүрэлцээгүй» with why when the model is no better than the base rate.
      let noneText = ANALYSIS_PROB_NONE;
      if (reached) {
        noneText = ANALYSIS_REACHED + ' ' + fmtStamp(target.reached_at, now);
      } else if (ended) {
        noneText = ANALYSIS_WINDOW_ENDED;
      } else if (target.reason === 'market_closed' && typeof target.reason_mn === 'string' && target.reason_mn) {
        noneText = target.reason_mn;
      } else if (target.why === 'no_skill') {
        noneText = ANALYSIS_PROB_NONE + ANALYSIS_NO_SKILL;
      }
      let probCell;
      if (prob === null) {
        probCell = cell(reached ? 'analysis-prob is-none is-reached' : 'analysis-prob is-none', noneText);
        if (reached && typeof target.reason_mn === 'string' && target.reason_mn) {
          probCell.title = target.reason_mn;
        }
      } else {
        probCell = cell('analysis-prob', el('strong', null, probText(prob)));
        if (isNum(target.x) && target.x >= ANALYSIS_FAR_X) {
          // Far beyond the 3 ATR bin's typical level: it was reached even less often than the bin's average shown.
          probCell.appendChild(el('span', 'analysis-far', ANALYSIS_FAR_NOTE));
        }
      }
      const distance = el('span', 'analysis-dist');
      if (reached) {
        distance.append(el('span', 'analysis-usd', DASH));
      } else {
        distance.append(
          el('span', 'analysis-usd', isNum(target.distance_usd) ? fmtPrice(target.distance_usd) + ' USD' : DASH),
          el('span', 'analysis-pct', isNum(target.distance_pct) ? 'үнийн ' + target.distance_pct.toFixed(2) + '%' : '')
        );
      }
      const count = Number.isInteger(target.n_examples) && target.n_examples >= 0 ? fmtCount(target.n_examples) : DASH;
      tr.append(priceCell, probCell, cell('num analysis-distance', distance), cell('num', count));
      body.appendChild(tr);
    }
    table.append(head, body);
    const wrap = el('div', ended ? 'table-wrap is-ended' : 'table-wrap');
    wrap.appendChild(table);
    nodes.push(wrap);
    return nodes;
  }

  /* «давуу байдал +0.36 (алдаа энгийн давтамжийнхаас 36%-иар бага)»: a Brier skill in a beginner's words. */
  function analysisSkillText(skill) {
    if (skill >= 0) {
      const pct = Math.round(Number(skill.toFixed(2)) * 100); // the same number as the one shown before it
      return 'давуу байдал ' + fmtSigned(skill, 2) + ' (алдаа энгийн давтамжийнхаас ' + pct + '%-иар бага)';
    }
    return 'давуу байдал ' + fmtSigned(skill, 2) + ' (энгийн давтамжаас муу)';
  }

  /*
   * The model's walk-forward record and this server's live record of the window on show: two lines, never blended.
   * The live line shows the live skill against the model's own base rate beside its count, and says no conclusion is
   * drawn before the reading rule fixed in advance (record.min_weeks weeks, record.min_scored rows); a note says why
   * the counts look bigger than the evidence (neighbouring windows overlap).
   */
  function analysisRecordNodes(job, data) {
    if (!data) {
      return [];
    }
    const windowName = job.window;
    const words = ANALYSIS_WINDOW_WORDS[windowName];
    const nodes = [];
    const model = data.model && typeof data.model === 'object' ? data.model : null;
    if (model && model.available === true) {
      const m = model.metrics && typeof model.metrics === 'object' ? pick(model.metrics, windowName) : undefined;
      const facts = [];
      if (m && isNum(m.skill)) {
        facts.push(analysisSkillText(m.skill) + (m.skill >= 0 ? '' : ': хувь харуулахгүй'));
      }
      if (m && Number.isInteger(m.n_test)) {
        facts.push('шалгасан жишээ ' + fmtCount(m.n_test));
      }
      if (isNum(model.trained_at)) {
        facts.push('сургасан ' + fmtDate(model.trained_at));
      }
      nodes.push(el('p', 'analysis-record', 'Загварын түүхэн шалгалт (' + words + ', сар бүрийг өмнөх саруудаар сургаж шалгасан): ' + (facts.length ? facts.join(' · ') : DASH)));
    } else {
      nodes.push(
        el(
          'p',
          'analysis-record',
          model && model.reason === 'invalid_model'
            ? 'Магадлалын загварын файл шалгалтад тэнцээгүй: хувь харуулахгүй.'
            : 'Магадлалын загвар хараахан сургаагүй: хувь харуулахгүй.'
        )
      );
    }
    const record = data.live_record && typeof data.live_record === 'object' ? pick(data.live_record, windowName) : undefined;
    // The live record is the current model's own (the server counts only the rows made under it).
    const whose = record && typeof record === 'object' && isNum(record.model_trained_at) ? 'одоогийн загвар, ' : '';
    const lead = 'Шууд бүртгэл (энэ сервер, ' + whose + words + '; түүхэн шалгалтаас тусдаа): ';
    if (record && typeof record === 'object' && Number.isInteger(record.settled)) {
      const facts = [];
      if (record.settled > 0) {
        facts.push(fmtCount(record.settled) + ' шийдэгдсэн');
        facts.push((Number.isInteger(record.hits) ? fmtCount(record.hits) : DASH) + ' хүрсэн');
        if (isNum(record.brier)) {
          facts.push('алдаа (Brier, бага нь сайн) ' + record.brier.toFixed(3) + (Number.isInteger(record.scored) ? ' (' + fmtCount(record.scored) + ' магадлалтай)' : ''));
        }
        if (isNum(record.skill)) {
          let skill = analysisSkillText(record.skill);
          // The week-block interval only from the reading rule's weeks on (the server gives none before): with
          // a few weeks it would be no 95% interval at all.
          const enough = Number.isInteger(record.weeks) && Number.isInteger(record.min_weeks) && record.weeks >= record.min_weeks;
          if (enough && isNum(record.skill_lo) && isNum(record.skill_hi)) {
            skill += ', 95% (ойролцоо): ' + fmtSigned(record.skill_lo, 2) + '…' + fmtSigned(record.skill_hi, 2);
          }
          facts.push(skill + (Number.isInteger(record.weeks) ? ', ' + record.weeks + ' долоо хоног' : ''));
        }
      } else {
        facts.push('шийдэгдсэн зорилт хараахан алга');
      }
      if (Number.isInteger(record.pending) && record.pending > 0) {
        facts.push('хүлээгдэж буй ' + fmtCount(record.pending));
      }
      if (Number.isInteger(record.excluded) && record.excluded > 0) {
        facts.push('хассан ' + fmtCount(record.excluded));
      }
      if (Number.isInteger(record.other_models) && record.other_models > 0) {
        facts.push('өмнөх загварын ' + fmtCount(record.other_models) + ' зорилтыг энд тооцоогүй');
      }
      nodes.push(el('p', 'analysis-record', lead + facts.join(' · ')));
      // «Нийцэл»: the percentage shown on average beside the share reached, over the same scored targets (the server's
      // numbers; its gap's week-block interval only from the reading rule's weeks on). An older server sends none.
      const scoredRows = record.scored;
      if (isNum(record.mean_prob) && isNum(record.reached_share) && isNum(record.calibration_gap) && Number.isInteger(scoredRows) &&
          scoredRows > 0) {
        const gap = Math.round(record.calibration_gap * 1000) / 10;
        const gapWords = gap < 0 ? Math.abs(gap).toFixed(1) + ' нэгж хувиар бага' : gap > 0 ? gap.toFixed(1) + ' нэгж хувиар их' : 'зөрүүгүй';
        const closes = Number.isInteger(record.closes) && record.closes > 0 ? ', ' + fmtCount(record.closes) + ' M15 хаалт' : '';
        const interval = isNum(record.gap_lo) && isNum(record.gap_hi)
          ? 'зөрүүгийн 95% (ойролцоо, долоо хоногоор): ' + fmtSigned(record.gap_lo * 100, 1) + '…' + fmtSigned(record.gap_hi * 100, 1) + ' нэгж хувь'
          : 'зөрүүгийн интервал тооцоогүй' + (Number.isInteger(record.min_weeks) ? ': ' + record.min_weeks + ' долоо хоногоос өмнө өгөхгүй' : '');
        nodes.push(
          el(
            'p',
            'analysis-record analysis-calibration',
            'Нийцэл: дунджаар ' + fmtPct(record.mean_prob) + ' гэж харуулсан, үүнээс ' + fmtPct(record.reached_share) + ' нь хүрсэн (' +
              gapWords + '; n = ' + fmtCount(scoredRows) + ' магадлалтай зорилт' + closes + ') · ' + interval + '.'
          )
        );
      }
      if (Number.isInteger(record.min_weeks) && Number.isInteger(record.min_scored)) {
        // The reading rule's threshold and how far the record is (never «… хүрээгүй», which reads as "targets not hit").
        const weeks = Number.isInteger(record.weeks) ? record.weeks : 0;
        const scored = Number.isInteger(record.scored) ? record.scored : 0;
        let verdict =
          'Дүгнэлт хараахан хийхгүй: үүнд ' + record.min_weeks + ' долоо хоног, ' + fmtCount(record.min_scored) +
          ' магадлалтай зорилт хэрэгтэй; одоогоор ' + weeks + ' долоо хоног, ' + fmtCount(scored) + ' зорилт.';
        if (record.verdict === 'confirmed') {
          verdict = 'Дүгнэлт: энэ цонхонд загвар энгийн давтамжаас сайн нь батлагдлаа (95% интервал 0-ээс дээш).';
        } else if (record.verdict === 'not_confirmed') {
          verdict = 'Дүгнэлт: энэ цонхонд загварын давуу байдал батлагдсангүй.';
        }
        nodes.push(
          el('p', 'panel-note analysis-record-note', verdict + ' Дараалсан зорилтын цонх давхцдаг тул тоо нь бодит нотолгооноос их мэт харагдана.')
        );
      }
    } else {
      nodes.push(el('p', 'analysis-record', lead + DASH));
    }
    return nodes;
  }

  /* The panel's control that had the keyboard ('tf:M15', 'target:up', 'region:tf'), so the redrawn one gets it back. */
  function analysisFocusKey() {
    const active = document.activeElement;
    return active && typeof active.getAttribute === 'function' ? active.getAttribute('data-focus') : null;
  }

  function restoreAnalysisFocus(key) {
    const card = $('analysis');
    const active = document.activeElement;
    if (!key || !card || (active && active !== document.body && active.isConnected)) {
      return; // nothing of the panel had it, or the reader has it somewhere that stays
    }
    focusNode(card.querySelector('[data-focus="' + key + '"]')); // our own values: 'tf:' + a timeframe, 'target:' + a side, 'region:tf'
  }

  /*
   * What the card's two rebuilt parts show, as view keys (renderAnalysis): never the check's own time (updated_at
   * moves on every check; only the meta line shows it), last_fresh_at only under "stale" (its status line names it),
   * the page's last success (okServer) only while the latest request failed (the stale line names it). The body
   * (status, top, timeframe table) does not show the targets or the records; the targets part shows nothing of the
   * timeframes or the price (its distances are from the M15 close), so a new price never rebuilds the target rows.
   */
  function analysisViewKeys(job, data, now) {
    const day = now === null ? '' : dayIndex(now);
    const failed = job.error ? [job.error, data ? job.okServer : null] : null;
    let body = null;
    let shown = null;
    if (data) {
      body = Object.assign({}, data, { updated_at: null, targets: null, model: null, live_record: null, window: null });
      if (data.status !== 'stale') {
        body.last_fresh_at = null;
      }
      shown = [data.window, data.status, data.targets, data.model, data.live_record, analysisSetEnded(data.targets, now)];
    }
    // Without the window's own answer the targets part says «Ачаалж байна» or that it failed.
    const waiting = !data || data.window !== job.window ? Boolean(job.error) : null;
    return {
      body: JSON.stringify([body, failed, state.offset, day, chart.tf, analysisChart.highlight]),
      targets: JSON.stringify([shown, waiting, job.window, state.offset, day, analysisChart.sides]),
    };
  }

  /* The card from the job: each part drawn again only when what it shows changes (analysisViewKeys). */
  function renderAnalysis() {
    const job = analysisJob;
    const host = $('analysis-body');
    const targets = $('analysis-targets');
    if (!host || !targets) {
      return;
    }
    const data = job.data;
    const now = estimatedNow();
    const card = $('analysis');
    if (card) {
      card.classList.toggle('is-stale', analysisStale());
    }
    // The meta line and the click's message follow every answer and click by themselves (no rebuild).
    setText($('analysis-meta'), data ? analysisMetaText(data, now) + analysisHolidayText(state.tick) : '');
    setText($('analysis-msg'), job.message);
    const keys = analysisViewKeys(job, data, now);
    const bodyDue = keys.body !== job.viewKey;
    const targetsDue = keys.targets !== job.targetsKey;
    if (!bodyDue && !targetsDue) {
      return;
    }
    job.viewKey = keys.body;
    job.targetsKey = keys.targets;
    const focusKey = analysisFocusKey();
    if (bodyDue) {
      renderAnalysisBody(job, host, data, now);
    }
    if (targetsDue) {
      targets.replaceChildren.apply(targets, analysisTargetsNodes(job, data, now).concat(analysisRecordNodes(job, data)));
    }
    restoreAnalysisFocus(focusKey);
  }

  /* #analysis-body: the status line, the top, the timeframe table (its sideways scroll kept), the reason, the conflict. */
  function renderAnalysisBody(job, host, data, now) {
    const left = job.wrap && isNum(job.wrap.scrollLeft) ? job.wrap.scrollLeft : 0; // the table's sideways scroll
    job.wrap = null;
    const parts = [];
    const status = analysisStatusNode(job, data, now);
    if (status) {
      parts.push(status);
    }
    if (!data) {
      if (!job.error) {
        parts.push(el('div', 'empty', 'Ачаалж байна'));
      }
    } else {
      parts.push(analysisTopNode(data));
      if (ANALYSIS_TFS.indexOf(chart.tf) === -1) {
        parts.push(el('p', 'panel-note', 'График ' + chart.tf + ' дээр бүс зурахгүй: шинжилгээ ' + ANALYSIS_TFS.join(', ') + ' интервалд.'));
      }
      parts.push(el('h3', 'analysis-sub', 'Интервал бүрийн бүтэц'));
      const wrap = el('div', 'table-wrap analysis-wrap');
      wrap.setAttribute('role', 'region');
      wrap.setAttribute('aria-label', 'Интервал бүрийн бүтэц');
      wrap.setAttribute('tabindex', '0');
      wrap.setAttribute('data-focus', 'region:tf'); // a keyboard reader scrolling it keeps the focus on a redraw
      wrap.appendChild(analysisTableNode(data));
      parts.push(wrap);
      job.wrap = wrap;
      // The full reason of the chart's interval (of M15 when the chart shows one the server does not analyse).
      const reasonRow = analysisRowOf(data, chart.tf) || analysisRowOf(data, ANALYSIS_LEVEL_TF);
      if (reasonRow && structureReason(reasonRow)) {
        const reason = el('p', 'analysis-reason');
        reason.append(el('strong', null, reasonRow.tf + ': '), structureReason(reasonRow));
        parts.push(reason);
      }
      if (typeof data.conflict_mn === 'string' && data.conflict_mn) {
        const conflict = el('div', 'analysis-conflict');
        conflict.setAttribute('role', 'note');
        conflict.append(icon('warn', 16, 2.4), el('span', null, data.conflict_mn));
        parts.push(conflict);
      }
    }
    host.replaceChildren.apply(host, parts);
    if (job.wrap && left > 0) {
      job.wrap.scrollLeft = left;
    }
  }

  /* «30 мин / 1 цаг / 4 цаг»: which window is on show. */
  function renderAnalysisWindow() {
    const group = $('analysis-window');
    if (!group) {
      return;
    }
    for (const button of group.querySelectorAll('[data-window]')) {
      button.setAttribute('aria-pressed', button.getAttribute('data-window') === analysisJob.window ? 'true' : 'false');
    }
  }

  /* Whether two answers hold the same target set (made together at one M15 close; only the window differs). */
  function sameTargetSet(a, b) {
    const one = a && a.targets;
    const two = b && b.targets;
    return Boolean(one) && Boolean(two) && isNum(one.computed_at) && one.computed_at === two.computed_at && one.candle_time === two.candle_time;
  }

  /*
   * Another window chosen: asked for at once. Meanwhile, when its last answer holds the same target set, that set is
   * shown at once: the whole kept answer when it is not older than the one on show, else only its targets (and window)
   * inside the newer answer, so the timeframes, the price, the meta and okServer never go back in time.
   */
  function chooseAnalysisWindow(windowName) {
    const job = analysisJob;
    if (ANALYSIS_WINDOWS.indexOf(windowName) === -1 || windowName === job.window) {
      return;
    }
    job.window = windowName;
    writeStore(STORE.analysisWindow, windowName);
    job.error = null; // the other window's failure is not this one's: «Ачаалж байна» until this one is answered
    job.retryAt = 0;
    job.message = '';
    job.messageFrom = '';
    job.messageSide = '';
    const kept = pick(job.byWindow, windowName);
    if (kept && sameTargetSet(kept.data, job.data)) {
      if (kept.data.updated_at >= job.data.updated_at) {
        job.data = kept.data;
        job.okServer = kept.okServer;
      } else {
        job.data = Object.assign({}, job.data, { window: windowName, targets: kept.data.targets });
      }
    }
    safe(renderAnalysisWindow);
    safe(renderAnalysis);
    safe(syncAnalysisLines);
    safe(panelTick);
  }

  /*
   * After an answer: when it does not hold the M15 close the ticks showed yet (its M15 as_of is older), it is asked
   * again in ANALYSIS_CATCHUP_MS, ANALYSIS_CATCHUP_TRIES times at most per close (the server works it out on its
   * own thread every few seconds).
   */
  function planAnalysisCatchup() {
    const job = analysisJob;
    const candle = panels.candle;
    if (candle !== job.catchCandle) {
      job.catchCandle = candle;
      job.catchTries = 0;
    }
    const m15 = analysisRowOf(job.data, ANALYSIS_LEVEL_TF);
    const behind = isNum(candle) && (!m15 || !isNum(m15.as_of) || m15.as_of < candle + STEP.M15);
    if (behind && job.catchTries < ANALYSIS_CATCHUP_TRIES) {
      job.catchTries += 1;
      job.catchAt = Date.now() + ANALYSIS_CATCHUP_MS;
    } else {
      job.catchAt = 0;
    }
  }

  /* From panelTick: GET /api/analysis?window=… when due (runPanelJob: the newest request alone is taken). */
  function tickAnalysis() {
    const job = analysisJob;
    if (!wantsAnalysis()) {
      return;
    }
    const switched = job.asked !== job.window;
    const catchup = job.catchAt > 0 && Date.now() >= job.catchAt && !job.busy;
    if (!switched && !catchup && !panelDue(job, ANALYSIS_EVERY_MS)) {
      return;
    }
    const windowName = job.window;
    job.asked = windowName;
    job.catchAt = 0;
    runPanelJob(job, '/api/analysis?window=' + encodeURIComponent(windowName), function (body) {
      takeAnalysis(body, windowName);
    }).then(function (taken) {
      if (taken) {
        safe(planAnalysisCatchup);
      }
      safe(syncAnalysisZones); // first: it follows the highlight to this answer's nearest zones
      safe(renderAnalysis); // the answer, or the error line
      safe(syncAnalysisLines);
    });
  }

  /* A timeframe row picked (its button, or anywhere on the row). */
  function onAnalysisRowPick(event) {
    const target = event.target && event.target.closest ? event.target.closest('tr[data-tf]') : null;
    if (target) {
      pickAnalysisRow(target.getAttribute('data-tf'));
    }
  }

  /*
   * A timeframe row: the chart switches to that interval and the row's nearest support and resistance are drawn
   * stronger (and kept inside the price range). The same row again, on its interval, takes the highlight off.
   */
  function pickAnalysisRow(tf) {
    const job = analysisJob;
    const row = ANALYSIS_TFS.indexOf(tf) !== -1 ? analysisRowOf(job.data, tf) : null;
    if (!row) {
      return;
    }
    const hot = analysisChart.highlight;
    job.messageTf = '';
    if (hot && hot.tf === tf && chart.tf === tf) {
      analysisChart.highlight = null;
      job.message = 'Тодруулгыг арилгалаа.';
    } else if (chart.tf !== tf && !tfSupported(tf)) {
      job.message = 'График ' + tf + ' интервалыг энэ эх үүсвэрээр харуулах боломжгүй.';
    } else {
      const next = analysisHighlight(tf);
      analysisChart.highlight = next;
      const what = analysisRowWhat(row, next, job.data);
      job.message = (chart.tf === tf ? 'График ' + tf + ' дээр: ' : 'График ' + tf + ' руу шилжлээ: ') + what;
      job.messageTf = tf; // the next answers keep this message true (analysisRowMessage)
      job.messageWhat = what;
      job.messageFrom = 'row'; // before pickTimeframe: it keeps a row's message about its own interval
      if (chart.tf !== tf) {
        pickTimeframe(tf);
      }
    }
    job.messageFrom = 'row';
    announce(job.message);
    safe(syncAnalysisZones);
    safe(renderAnalysis);
  }

  /* What a row's highlight did, in words: which of the row's nearest zones are drawn stronger, or why none is. */
  function analysisRowWhat(row, next, data) {
    if (next.sides.length && !analysisChart.zonesOn) {
      return 'ойрын бүс байгаа ч «Бүс» давхарга унтраалттай тул зурагдаагүй.';
    }
    if (next.sides.length === 2) {
      return 'ойрын дэмжлэг, эсэргүүцлийг тодруулав.';
    }
    if (next.sides.length === 1) {
      return next.sides[0] === 'bullish' ? 'ойрын дэмжлэгийг тодруулав.' : 'ойрын эсэргүүцлийг тодруулав.';
    }
    if (row && row.supported && [row.support, row.resistance].some(zoneOk)) {
      return 'ойрын бүс зах зээл хаалттай цагт үүссэн тул графикт зурагдаагүй.'; // zoneClosed
    }
    if (row && row.supported) {
      return data && isNum(data.price) ? 'энэ интервалд ойрын бүс алга.' : 'одоогийн ' + ANALYSIS_NO_PRICE + ' тул ойрын бүсийг тооцоогүй.';
    }
    return 'энэ интервалын бүтцийг тооцоогүй.';
  }

  /*
   * A row click's message after the highlight was worked out again for a new answer (syncAnalysisZones): when what
   * it now draws differs from what the message says (the feed went down and the row has no nearest zones, or they
   * came back), the message says what is drawn now, as a row click would. A target click's message is left alone.
   */
  function analysisRowMessage() {
    const job = analysisJob;
    const hot = analysisChart.highlight;
    if (job.messageFrom !== 'row' || !job.messageTf || !hot || hot.tf !== job.messageTf) {
      return;
    }
    const what = analysisRowWhat(analysisRowOf(job.data, hot.tf), hot, job.data);
    if (what === job.messageWhat) {
      return;
    }
    job.messageWhat = what;
    job.message = 'График ' + hot.tf + ' дээр: ' + what;
    setText($('analysis-msg'), job.message);
  }

  /* The highlight of a timeframe: its row's nearest support and resistance in the answer on show ({tf, keys, sides,
     min, max}); worked out again with every answer, so it follows the row. */
  function analysisHighlight(tf) {
    const row = analysisRowOf(analysisJob.data, tf);
    const zones = row && row.supported
      ? [row.support, row.resistance].filter(function (z) { return zoneOk(z) && !zoneClosed(z, tf); })
      : [];
    return {
      tf: tf,
      keys: zones.map(zoneKey),
      sides: zones.map(function (z) { return z.side; }),
      min: zones.length ? Math.min.apply(null, zones.map(function (z) { return z.low; })) : null,
      max: zones.length ? Math.max.apply(null, zones.map(function (z) { return z.high; })) : null,
    };
  }

  /*
   * The chart's interval changed (any control: the interval menu, a row, a signal): a highlight of another interval
   * goes, with the row's message about it, so the row, its aria-pressed and «analysis-msg» never claim what the
   * chart no longer shows. A row that moved the chart to its own interval keeps both.
   */
  function analysisIntervalChanged(tf) {
    const hot = analysisChart.highlight;
    if (hot && hot.tf === tf) {
      return;
    }
    analysisChart.highlight = null;
    if (analysisJob.messageFrom === 'row') {
      analysisJob.message = '';
      analysisJob.messageFrom = '';
    }
    updateAnalysisLevels();
  }

  /* A target row picked (its price button, or anywhere on the row). */
  function onAnalysisTargetPick(event) {
    const target = event.target && event.target.closest ? event.target.closest('tr[data-side]') : null;
    if (target) {
      pickAnalysisTarget(target.getAttribute('data-side'));
    }
  }

  /* A target row: its dashed price line on the chart, or off again. */
  function pickAnalysisTarget(side) {
    if (ANALYSIS_SIDES.indexOf(side) === -1) {
      return;
    }
    const job = analysisJob;
    const set = job.data && job.data.targets && typeof job.data.targets === 'object' ? job.data.targets : null;
    const name = side === 'up' ? 'Дээд' : 'Доод';
    const at = analysisChart.sides.indexOf(side);
    if (at !== -1) {
      analysisChart.sides.splice(at, 1);
      job.message = name + ' зорилтын шугамыг арилгалаа.';
      job.messageSide = '';
    } else if (set && targetOk(set[side])) {
      analysisChart.sides.push(side);
      job.message = analysisLineText(side, set[side].price);
      job.messageSide = side; // syncAnalysisLines keeps this message true when the next set moves or drops the line
    } else {
      return;
    }
    job.messageFrom = 'target';
    announce(job.message);
    safe(syncAnalysisLines);
    safe(renderAnalysis);
  }

  function analysisLineText(side, price) {
    return (side === 'up' ? 'Дээд' : 'Доод') + ' зорилт ' + fmtPrice(price) + ' график дээр тасархай шугамаар зурагдлаа.';
  }

  /* {min, max} the chart's price range keeps (allLevels): the highlighted zones on their interval, the target lines. */
  function updateAnalysisLevels() {
    let min = Infinity;
    let max = -Infinity;
    const hot = analysisChart.highlight;
    for (const levels of [hot && hot.tf === chart.tf && analysisChart.zonesOn ? hot : null, analysisChart.lineLevels]) {
      if (levels && isNum(levels.min) && isNum(levels.max)) {
        min = Math.min(min, levels.min);
        max = Math.max(max, levels.max);
      }
    }
    analysisChart.levels = min <= max ? { min: min, max: max } : null;
  }

  /*
   * The dashed lines of the targets picked, at the prices of the target set on show (one line per side). Only while
   * the targets table shows that set (the window asked for, not under "insufficient" / "error"): while another window
   * loads or has failed there is no row to click, so there is no line either; it comes back with the window's answer.
   * When the drawn lines change with a new set, a target click's message is made true again: the new price, or that
   * this set has no level on that side.
   */
  function syncAnalysisLines() {
    if (!chart.series) {
      return;
    }
    const job = analysisJob;
    const data = job.data;
    const shown = Boolean(data) && data.window === job.window && data.status !== 'insufficient' && data.status !== 'error';
    const set = shown && data.targets && typeof data.targets === 'object' ? data.targets : null;
    const wanted = [];
    for (const side of ANALYSIS_SIDES) {
      if (!chart.cleanView && analysisChart.sides.indexOf(side) !== -1 && set && targetOk(set[side])) {
        wanted.push([side, set[side].price]);
      }
    }
    const key = JSON.stringify(wanted);
    if (key === analysisChart.linesKey) {
      return;
    }
    analysisChart.lines = removeLines(analysisChart.lines);
    analysisChart.linesKey = key;
    if (job.messageFrom === 'target' && job.messageSide) {
      const side = job.messageSide;
      const drawn = wanted.filter(function (item) { return item[0] === side; })[0];
      if (drawn) {
        job.message = analysisLineText(side, drawn[1]);
      } else if (set) {
        job.message = (side === 'up' ? 'Дээд' : 'Доод') + ' зорилт: энэ удаагийн багцад түвшин алга.';
      } else {
        job.message = '';
        job.messageFrom = '';
        job.messageSide = '';
      }
      setText($('analysis-msg'), job.message);
    }
    const style = window.LightweightCharts.LineStyle;
    for (const item of wanted) {
      analysisChart.lines.push(
        chart.series.createPriceLine({
          price: item[1],
          color: item[0] === 'up' ? COLOR.up : COLOR.down,
          lineStyle: style.Dashed,
          lineWidth: 1, // thinner than TP / SL (2), and named
          axisLabelVisible: true,
          title: item[0] === 'up' ? 'Зорилт ↑' : 'Зорилт ↓',
        })
      );
    }
    const prices = wanted.map(function (item) { return item[1]; });
    analysisChart.lineLevels = prices.length ? { min: Math.min.apply(null, prices), max: Math.max.apply(null, prices) } : null;
    updateAnalysisLevels();
  }

  /* The zones' series primitive on the candle series: drawn under the candles ('bottom'), from analysisChart.zones. */
  function initAnalysisZones() {
    const renderer = {
      draw: function (target) {
        drawAnalysisZones(target);
      },
    };
    const views = [
      {
        zOrder: function () {
          return 'bottom';
        },
        renderer: function () {
          return renderer;
        },
      },
    ]; // the same array every time: the library caches by it
    analysisChart.primitive = {
      attached: function (param) {
        analysisChart.series = param.series;
        analysisChart.redraw = param.requestUpdate;
      },
      detached: function () {
        analysisChart.series = null;
        analysisChart.redraw = null;
      },
      updateAllViews: function () {},
      paneViews: function () {
        return views;
      },
    };
    chart.series.attachPrimitive(analysisChart.primitive);
  }

  /* Whether the candle of one of these moments was left off the chart because gold's market was closed. */
  function offChart(moments, tf) {
    return chart.loadedTf === tf && moments.some(function (t) {
      const at = isNum(t) ? candlePlace(t, tf) : null;
      return at !== null && at !== candleOpen(t, tf);
    });
  }

  /*
   * Whether none of the chart's candles from the one at `from` to the one at `to` (null: the newest) reached a price that
   * the answer took from them: only closed hours did. A candle over a closure (an M30 or longer: H4 at the daily break,
   * every D1) is on the chart with its market hours alone, and the analysis reads the 24/7 one. false when the chart does
   * not hold the first of them. A cent of room.
   */
  function offPrice(price, from, to, tf) {
    if (chart.loadedTf !== tf || !(STEP[tf] > STEP.M15) || !isNum(price) || !isNum(from) ||
      !chart.index.has(candleOpen(from, tf))) {
      return false;
    }
    return !chart.bars.slice(chart.index.get(candleOpen(from, tf)), to === null ? undefined : barsUpTo(to)).some(function (bar) {
      return !(price > bar.high + 0.011 || price < bar.low - 0.011);
    });
  }

  /*
   * Whether a zone comes from the source's trading while gold's market was closed: its pivot's candle, or the one whose
   * close confirmed it, or the pivot's price. The panel is worked out from 24/7 candles and lists such a zone; on the
   * chart it would lie where no candle ever traded.
   */
  function zoneClosed(z, tf) {
    return offChart([z.swing_time, z.known_at - 1], tf) ||
      offPrice(z.side === 'bullish' ? z.low : z.high, z.swing_time, z.swing_time, tf);
  }

  /* The zones of the interval on screen from the answer (none while another interval loads), in drawing order. */
  function syncAnalysisZones() {
    try {
      if (analysisChart.highlight) {
        // A failure here costs the highlight only, never this interval's zones or the layers below.
        safe(function () {
          analysisChart.highlight = analysisHighlight(analysisChart.highlight.tf); // the row's nearest zones of this answer
          analysisRowMessage(); // ... and the row click's message says what is drawn now
        });
      }
      const hot = analysisChart.highlight;
      const zones = [];
      const row = chart.series && chart.loadedTf === chart.tf ? analysisRowOf(analysisJob.data, chart.tf) : null;
      if (row && row.supported && Array.isArray(row.zones) && analysisChart.zonesOn) {
        for (const z of row.zones) {
          if (!zoneOk(z) || (typeof z.tf === 'string' && z.tf !== chart.tf) || zoneClosed(z, chart.tf)) {
            continue;
          }
          const broken = z.state === 'broken';
          if (broken && !isNum(z.state_at)) {
            continue; // a broken zone is drawn up to the close that broke it, or not at all
          }
          zones.push({
            side: z.side,
            state: z.state,
            low: z.low,
            high: z.high,
            start: isNum(z.swing_time) && z.swing_time <= z.known_at ? z.swing_time : z.known_at,
            known: z.known_at,
            end: broken ? z.state_at : null,
            hot: Boolean(hot) && hot.tf === chart.tf && hot.keys.indexOf(zoneKey(z)) !== -1,
          });
        }
        // Broken ones first (faint, in the past), then the holding ones, the highlighted on top.
        zones.sort(function (a, b) {
          return zoneRank(a) - zoneRank(b);
        });
      }
      updateAnalysisLevels();
      const dim = analysisStale();
      const key = JSON.stringify([zones, dim]);
      if (key !== analysisChart.key) {
        analysisChart.key = key;
        analysisChart.zones = zones;
        analysisChart.dim = dim;
        if (analysisChart.redraw) {
          analysisChart.redraw();
        }
      }
    } finally {
      // The other chart layers follow the same answer and interval (syncSmcLayers), even when a step above failed
      // (the highlight, the row message, the levels): never the old interval's items at the new interval's places.
      if (analysisChart.afterSync) {
        safe(analysisChart.afterSync);
      }
    }
  }

  function zoneRank(z) {
    if (z.hot) {
      return 2;
    }
    return z.state === 'broken' ? 0 : 1;
  }

  /*
   * Where a moment lies on the time axis, as a logical index (a candle of the loaded interval is its position in
   * chart.bars); between candles (a hole), before the first or after the newest one by the interval's step. Closed
   * market hours take no room: a moment in them lies between the candle before and the one after (slotsTo).
   */
  function zoneLogical(t) {
    const bars = chart.bars;
    const step = pick(STEP, chart.tf);
    if (!bars.length || !step || !isNum(t)) {
      return null;
    }
    const at = chart.index.get(t);
    if (at !== undefined) {
      return at;
    }
    const last = bars.length - 1;
    if (t < bars[0].time) {
      return (t - bars[0].time) / step;
    }
    if (t > bars[last].time) {
      const slots = slotsTo(t, chart.tf);
      return last + slots - (slots >= 1 && closedAt(t) ? 0.5 : 0);
    }
    let lo = 0;
    let hi = last;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (bars[mid].time < t) {
        lo = mid + 1;
      } else {
        hi = mid;
      }
    }
    return lo - 0.5;
  }

  /* A zone's box in media pixels ({x0: its pivot candle, x1: known_at, x2: its end, top, bottom}), or null. */
  function zoneBox(z, scale, series, width) {
    // The library places whole logical indexes only (a fraction gives 0): a moment between two candles (zoneLogical
    // in a hole, e.g. a close before the weekend) goes between their two places, as logicalX does for the layers.
    const toX = function (at) {
      if (at === null) {
        return null;
      }
      const base = Math.floor(at);
      const x = scale.logicalToCoordinate(base);
      if (at === base || !isNum(x)) {
        return x;
      }
      const next = scale.logicalToCoordinate(base + 1);
      return isNum(next) ? x + (at - base) * (next - x) : null;
    };
    const top = series.priceToCoordinate(z.high);
    const bottom = series.priceToCoordinate(z.low);
    const x1 = toX(zoneLogical(z.known));
    const x0 = toX(zoneLogical(z.start));
    let x2 = width;
    if (z.end !== null) {
      x2 = toX(zoneLogical(z.end));
    }
    if (!isNum(top) || !isNum(bottom) || !isNum(x1) || !isNum(x2) || x2 < 0 || x1 > width || x2 < x1) {
      return null;
    }
    return {
      x0: isNum(x0) ? Math.min(x0, x1) : x1,
      x1: x1,
      x2: Math.min(x2, width),
      top: Math.min(top, bottom),
      bottom: Math.max(top, bottom),
    };
  }

  /* One zone on the canvas (bitmap pixels): the fill, its top and bottom edges, the outline back to its pivot, its words. */
  function paintZone(ctx, z, box, hr, vr) {
    const color = ZONE_COLOR[z.side];
    const left = Math.round(Math.max(box.x1, 0) * hr);
    const right = Math.max(Math.round(box.x2 * hr), left + 1);
    const top = Math.round(box.top * vr);
    const bottom = Math.max(Math.round(box.bottom * vr), top + 1);
    ctx.fillStyle = z.hot ? color.hot : z.state === 'broken' ? color.faint : color.fill;
    ctx.fillRect(left, top, right - left, bottom - top);
    ctx.strokeStyle = color.line;
    ctx.lineWidth = Math.max(1, Math.round((z.hot ? 2 : 1) * hr));
    // Untouched (and the row picked): solid edges; tested or broken: dashed.
    ctx.setLineDash(z.state === 'untouched' || z.hot ? [] : [Math.round(4 * hr), Math.round(3 * hr)]);
    ctx.beginPath();
    ctx.moveTo(left, top + 0.5);
    ctx.lineTo(right, top + 0.5);
    ctx.moveTo(left, bottom - 0.5);
    ctx.lineTo(right, bottom - 0.5);
    ctx.stroke();
    const start = Math.round(Math.max(box.x0, 0) * hr);
    if (start < left) {
      // From the pivot candle to the moment the zone could be known: a thin dotted outline, no fill.
      ctx.lineWidth = Math.max(1, Math.round(hr));
      ctx.setLineDash([Math.round(2 * hr), Math.round(3 * hr)]);
      ctx.strokeRect(start + 0.5, top + 0.5, left - start, Math.max(bottom - top - 1, 1));
    }
    ctx.setLineDash([]);
    if (z.state === 'broken' && !z.hot) {
      return; // up to 12 broken zones a frame: faint and dashed, without words, so the holding zones' words stay legible
    }
    const text = ZONE_SIDE_WORDS[z.side] + ' · ' + ZONE_STATE_WORDS[z.state];
    const size = Math.round(10 * (chart.fontScale || 1) * vr);
    const pad = Math.round(4 * hr);
    ctx.font = (z.hot ? '700 ' : '600 ') + size + 'px ' + MONO;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    if (right - left >= ctx.measureText(text).width + 2 * pad) {
      ctx.fillStyle = color.text;
      // Inside the box when it is tall enough, else just over it.
      ctx.fillText(text, left + pad, bottom - top >= size + 2 ? (top + bottom) / 2 : top - size / 2 - 1);
    }
  }

  /* The primitive's drawing: every zone of the interval on screen; a failure costs this frame's zones only. */
  function drawAnalysisZones(target) {
    try {
      const list = analysisChart.zones;
      const series = analysisChart.series;
      if (!list.length || !series || !chart.api || !target || typeof target.useBitmapCoordinateSpace !== 'function') {
        return;
      }
      const scale = chart.api.timeScale();
      target.useBitmapCoordinateSpace(function (scope) {
        const ctx = scope.context;
        const hr = scope.horizontalPixelRatio;
        const vr = scope.verticalPixelRatio;
        const width = scope.bitmapSize.width / hr;
        ctx.save();
        ctx.globalAlpha = analysisChart.dim ? 0.5 : 1; // an older answer: dimmer
        for (const z of list) {
          const box = zoneBox(z, scale, series, width);
          if (box) {
            paintZone(ctx, z, box, hr, vr);
          }
        }
        ctx.restore();
      });
    } catch (error) {
      /* never the chart: the candles draw on without the zones */
    }
  }

  /*
   * The chart layers (the owner's request of 2026-12-08, from a "9 Smart Money Concepts" roadmap): one row of on / off
   * buttons in «Туршилтын давхарга» («Бүс», «Захиалгын блок (OB)», «Үнийн цоорхой (FVG)», «Бүтэц (BOS / CHoCH)»,
   * «Хөрвөх чадвар (Liquidity)», «Идэвхтэй цаг (Kill zone)»: Mongolian words, the SMC term in brackets), each one
   * remembered in this browser (STORE.layer + its name), with a short legend line per layer that is on and a note
   * beside the row that says what is drawn now. The page's own words only: the server's label / reason_mn strings
   * are never read, so the layers do not depend on them.
   *
   * Rules kept here:
   * - A way of looking and nothing else. Nothing here touches the signal card, the rule, SL / TP, a notification, the
   *   journal or the tab title. Smart Money Concepts are popular but unproven: whether a rule built on them helps is
   *   measured apart (pre-registered, research/2026-12-08-smc), and only the owner decides about the live rule.
   * - «Бүс» toggles the zones of «Зах зээлийн шинжилгээ». It starts off alongside the other optional layers.
   * - The other five (off by default) draw from the same GET /api/analysis answer the panel takes, never a request of
   *   their own: the row of the interval on screen, its "smc" {breaks, order_blocks, fvgs, liquidity, sweeps}, and the
   *   answer's "kill_zones". The page works out no structure of its own. Until the server sends them nothing is drawn
   *   and the note says «серверээс ирээгүй»; a failed request is never shown as none (no answer: «шинжилгээг авч
   *   чадсангүй»; an older answer: drawn dimmer, «хуучирсан хариу»); 0 only after a successful answer.
   * - Only what was knowable by the row's as_of (known_at <= as_of) and of the interval on screen (the server's
   *   promise, kept here too). Kill zones are a timetable (also the next hours) and are drawn on intervals up to H1
   *   only: on longer candles a 3 or 4 hour window is less than a candle.
   * - One series primitive draws them on the canvas (no element, no inline style): kill zones, FVGs and order blocks
   *   under the candles; BOS / CHoCH lines, liquidity lines and sweep marks over them. Colours of their own, apart
   *   from the candles (teal / rose), the analysis zones, the purple forecast, EMA red / blue, the history blue and the swing
   *   lines' amber by a perceptual distance (SMC_COLOR); order blocks are hatched and outlined, never a flat fill like
   *   the zones'. Up to SMC_MAX of each kind a frame, the newest by known_at.
   * - A failure costs the layers only: every part runs under safe(), the primitive draws under try / catch.
   */
  const LAYERS = [
    ['zones', 'Бүс', false],
    ['ob', 'Захиалгын блок (OB)', false],
    ['fvg', 'Үнийн цоорхой (FVG)', false],
    ['structure', 'Бүтэц (BOS / CHoCH)', false],
    ['liquidity', 'Хөрвөх чадвар (Liquidity)', false],
    ['killzones', 'Идэвхтэй цаг (Kill zone)', false],
  ];
  const SMC_MAX = 20;
  const SMC_NOT_SENT = 'серверээс ирээгүй'; // the answer has no such list (a server without the SMC layers)
  const CLOSED_LAYER = 'зах зээл хаалттай цагт үүссэн тул зурахгүй'; // everything the layer has comes from closed hours
  const KILL_ZONE_MAX_STEP = 3600; // kill zones on intervals up to H1 only
  // The answer sends the timetable from 63 days back (the H1 chart's 1,500 candles) to 2 days ahead, about 141 zones;
  // this cap only guards against a runaway list.
  const KILL_ZONE_MAX = 240;
  const SMC_BREAK_WORDS = { bos: 'BOS', choch: 'CHoCH' };
  const SMC_FVG_STATES = { open: 'Нээлттэй', partly_filled: 'Хэсэгчлэн нөхөгдсөн', filled: 'Нөхөгдсөн' };
  const SMC_POOL_SIDES = { buy: 'BSL', sell: 'SSL' };
  // A pool's label: equal highs / lows are the buy-side / sell-side liquidity (BSL / SSL) above / below them; the
  // short codes stay (the legend says what they mean), the Asian range's high / low in words.
  const SMC_POOL_WORDS = {
    equal_highs: 'BSL', equal_lows: 'SSL', pdh: 'PDH', pdl: 'PDL', asian_high: 'Азийн оргил', asian_low: 'Азийн ёроол',
  };
  const SMC_SWING_POOLS = ['equal_highs', 'equal_lows']; // known by a candle's close; the others by the end of their hours
  const KILL_ZONE_WORDS = { asian: 'Ази', london: 'Лондон', new_york: 'Нью-Йорк' };
  // The layers on the canvas. Sky blue and magenta for bullish / bearish (order blocks, BOS / CHoCH): at least 15 apart
  // in CIEDE2000 from the candles' teal / rose and the analysis zones in them, the history TP / SL lines, EMA red /
  // blue, the purple forecast, the history blue, amber, orange and white, measured as drawn over the page background
  // (test_page_smc). An order block is hatched (hatch) and outlined (line), never a flat fill like a zone's; broken,
  // both faint. Grey tints for the gaps, sand for liquidity, a faint grey for the kill zones.
  const SMC_COLOR = {
    bullish: {
      hatch: 'rgba(51, 204, 255, 0.45)',
      faint: 'rgba(51, 204, 255, 0.2)',
      line: 'rgba(51, 204, 255, 0.85)',
      text: '#33ccff',
    },
    bearish: {
      hatch: 'rgba(240, 64, 208, 0.45)',
      faint: 'rgba(240, 64, 208, 0.2)',
      line: 'rgba(240, 64, 208, 0.85)',
      text: '#f040d0',
    },
    fvgBullish: {
      fill: 'rgba(144, 164, 174, 0.14)',
      faint: 'rgba(144, 164, 174, 0.05)',
      line: 'rgba(144, 164, 174, 0.55)',
      text: '#90a4ae',
    },
    fvgBearish: {
      fill: 'rgba(188, 170, 164, 0.14)',
      faint: 'rgba(188, 170, 164, 0.05)',
      line: 'rgba(188, 170, 164, 0.55)',
      text: '#bcaaa4',
    },
    liquidity: '#e2c07d',
    kill: 'rgba(207, 216, 220, 0.06)',
    killText: '#9fb3ad',
  };
  const layerPref = storedLayers();

  // What the layers draw on the chart.
  const smcChart = {
    primitive: null, // the series primitive (initSmcLayers)
    series: null, // the candle series it is attached to, and its redraw request
    redraw: null,
    items: null, // {kill, fvg, ob, breaks, pools, sweeps}: what is drawn now (syncSmcLayers)
    key: '',
    dim: false, // the panel shows an older answer: drawn dimmer
  };

  /* Each layer's on / off as this browser left it; none kept (or anything else): the layer's default. */
  function storedLayers() {
    const out = {};
    for (const item of LAYERS) {
      const kept = readStore(STORE.layer + item[0]);
      out[item[0]] = kept === '1' ? true : kept === '0' ? false : item[2];
    }
    return out;
  }

  function toggleLayer(name) {
    if (!Object.prototype.hasOwnProperty.call(layerPref, name)) {
      return;
    }
    layerPref[name] = !layerPref[name];
    writeStore(STORE.layer + name, layerPref[name] ? '1' : '0');
    safe(syncLayers);
  }

  /* The buttons, the legend lines and the drawings, all from layerPref. */
  function syncLayers() {
    analysisChart.zonesOn = layerPref.zones;
    analysisChart.afterSync = syncSmcLayers;
    let any = false;
    let smc = false;
    for (const item of LAYERS) {
      const on = layerPref[item[0]];
      const button = $('layer-' + item[0]);
      if (button) {
        button.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
      show($('layer-legend-' + item[0]), on);
      any = any || on;
      smc = smc || (on && item[0] !== 'zones');
    }
    show($('layer-legend-smc'), smc); // «SMC: popular, unproven», once, while one of its layers is on
    show($('layer-legend'), any);
    safe(syncAnalysisZones); // the zones as «Бүс» says; it runs syncSmcLayers after them (afterSync)
  }

  /* The row's list of one kind ("smc" of the interval's row), or null when the server did not send it. */
  function smcList(row, key) {
    const smc = row && row.smc && typeof row.smc === 'object' && !Array.isArray(row.smc) ? row.smc : null;
    return smc && Array.isArray(smc[key]) ? smc[key] : null;
  }

  /* Knowable by the row's as_of and of the interval on screen (no tf, or an empty one: the row's own). */
  function smcKnown(x, row) {
    const tf = typeof x.tf === 'string' && x.tf ? x.tf : chart.tf;
    return isNum(x.known_at) && tf === chart.tf && (!isNum(row.as_of) || x.known_at <= row.as_of) && !smcClosed(x);
  }

  /*
   * Whether an object was made by the source's trading while gold's market was closed: a candle it was made from, or the
   * one whose close confirmed it, is not on the chart, or its price is one that only closed hours traded. The server
   * leaves out what a weekend's candle made or confirmed, but not a holiday's, nor the break of a swing made in closed
   * hours. A day's or a session's high and low go by the candle that made them: those hours can end in closed time.
   */
  function smcClosed(x) {
    const tf = chart.tf;
    const pool = pick(SMC_POOL_WORDS, x.kind) !== undefined;
    const swings = SMC_SWING_POOLS.indexOf(x.kind) !== -1; // several swings: any candle since the first may have the price
    const range = pool && !swings && isNum(x.start_time);
    const last = x.known_at - 1;
    const gap = isNum(x.time) && isNum(x.low); // a gap lies between its first candle and its third
    const first = gap ? x.time - STEP[tf] : null;
    const up = x.direction === 'bullish';
    return offChart([x.candle_time, x.swing_time, first, x.time, x.start_time, range ? null : last], tf) ||
      offPrice(x.low, x.candle_time, x.candle_time, tf) || offPrice(x.high, x.candle_time, x.candle_time, tf) ||
      offPrice(x.level, x.swing_time, x.swing_time, tf) || offPrice(x.extreme, x.time, last, tf) ||
      offPrice(x.price, x.start_time, swings ? null : x.start_time, tf) ||
      (gap && (offPrice(up ? x.low : x.high, first, first, tf) || offPrice(up ? x.high : x.low, last, last, tf)));
  }

  /* A layer's part of the note: what it draws, or why it draws nothing although the answer has something for it. */
  function smcCount(drawn, n, lists, closed) {
    const left = drawn ? [] : [].concat.apply([], lists).filter(smcObject).filter(closed);
    return left.length ? { why: CLOSED_LAYER } : { n: n };
  }

  function smcObject(x) {
    return Boolean(x) && typeof x === 'object';
  }

  /* The newest SMC_MAX by the moment they were known, oldest first (the newest drawn on top). */
  function smcNewest(list) {
    return list
      .slice()
      .sort(function (a, b) {
        return a.known - b.known;
      })
      .slice(-SMC_MAX);
  }

  /* Order blocks: a box from the candle to the right edge (or the close that broke it), hatched from known_at. */
  function smcOrderBlocks(list, row) {
    const out = [];
    for (const o of list) {
      if (!smcObject(o) || pick(ZONE_SIDE_WORDS, o.direction) === undefined || pick(ZONE_STATE_WORDS, o.state) === undefined ||
        !isNum(o.low) || !isNum(o.high) || o.low > o.high || !smcKnown(o, row)) {
        continue;
      }
      const broken = o.state === 'broken';
      if (broken && !isNum(o.state_at)) {
        continue; // drawn up to the close that broke it, or not at all
      }
      out.push({
        side: o.direction,
        state: o.state,
        low: o.low,
        high: o.high,
        start: isNum(o.candle_time) && o.candle_time <= o.known_at ? o.candle_time : o.known_at,
        known: o.known_at,
        end: broken ? o.state_at : null,
      });
    }
    return smcNewest(out);
  }

  /* Fair value gaps: a box from the middle candle, filled from the third candle's close, to its fill or the right edge. */
  function smcGaps(list, row) {
    const out = [];
    for (const f of list) {
      if (!smcObject(f) || pick(ZONE_SIDE_WORDS, f.direction) === undefined || pick(SMC_FVG_STATES, f.state) === undefined ||
        !isNum(f.low) || !isNum(f.high) || f.low > f.high || !smcKnown(f, row)) {
        continue;
      }
      const filled = f.state === 'filled';
      if (filled && !isNum(f.state_at)) {
        continue;
      }
      out.push({
        side: f.direction,
        state: f.state,
        low: f.low,
        high: f.high,
        start: isNum(f.time) && f.time <= f.known_at ? f.time : f.known_at,
        known: f.known_at,
        end: filled ? f.state_at : null,
      });
    }
    return smcNewest(out);
  }

  /* BOS / CHoCH: a short line at the broken level, from the swing to the candle that closed beyond it. */
  function smcBreaks(list, row) {
    const out = [];
    for (const b of list) {
      if (!smcObject(b) || pick(SMC_BREAK_WORDS, b.kind) === undefined || pick(ZONE_SIDE_WORDS, b.direction) === undefined ||
        !isNum(b.level) || !isNum(b.time) || !smcKnown(b, row)) {
        continue;
      }
      out.push({
        kind: b.kind,
        side: b.direction,
        level: b.level,
        from: isNum(b.swing_time) && b.swing_time <= b.time ? b.swing_time : b.time,
        to: b.time,
        known: b.known_at,
      });
    }
    return smcNewest(out);
  }

  /* Liquidity pools: a dotted line from known_at to the candle that swept it (or the right edge). */
  function smcPools(list, row) {
    const out = [];
    for (const p of list) {
      if (!smcObject(p) || pick(SMC_POOL_SIDES, p.side) === undefined || pick(SMC_POOL_WORDS, p.kind) === undefined ||
        !isNum(p.price) || !smcKnown(p, row)) {
        continue;
      }
      const swept = isNum(p.swept_at) && p.swept_at > p.known_at && (!isNum(row.as_of) || p.swept_at <= row.as_of);
      out.push({ side: p.side, kind: p.kind, price: p.price, from: p.known_at, swept: swept ? p.swept_at : null, known: p.known_at });
    }
    return smcNewest(out);
  }

  /*
   * Sweeps (a stop hunt / false breakout): a small mark at the wick's extreme, beyond the pool's level. Not the sweep of
   * a level that is left out because closed hours made it: the chart never had that price before.
   */
  function smcSweeps(list, row, pools) {
    const out = [];
    for (const s of list) {
      if (!smcObject(s) || pick(SMC_POOL_SIDES, s.side) === undefined || !isNum(s.level) || !isNum(s.extreme) ||
        !isNum(s.time) || s.extreme === s.level || !smcKnown(s, row)) {
        continue;
      }
      const swept = pools.filter(function (p) { return smcObject(p) && p.side === s.side && p.price === s.level; });
      if (swept.length && swept.every(smcClosed)) {
        continue;
      }
      out.push({ above: s.extreme > s.level, level: s.level, extreme: s.extreme, time: s.time, known: s.known_at });
    }
    return smcNewest(out);
  }

  /* Kill zones: the answer's timetable (UTC), in order of time. */
  function smcKillZones(list) {
    const out = [];
    for (const k of list) {
      if (smcObject(k) && pick(KILL_ZONE_WORDS, k.name) !== undefined && isNum(k.start) && isNum(k.end) && k.start < k.end) {
        out.push({ name: k.name, start: k.start, end: k.end });
      }
    }
    out.sort(function (a, b) {
      return a.start - b.start;
    });
    return out.slice(-KILL_ZONE_MAX);
  }

  /* One layer's part of the note: {n} what it draws, or {why} it draws nothing. Fills `items` with what to draw. */
  function smcLayerPart(id, row, rowWhy, data, items) {
    if (id === 'killzones') {
      const step = pick(STEP, chart.tf);
      if (!step || step > KILL_ZONE_MAX_STEP) {
        return { why: 'H1' + ablative('H1') + ' урт интервалд зурахгүй' };
      }
      if (!Array.isArray(data.kill_zones)) {
        return { why: SMC_NOT_SENT };
      }
      items.kill = smcKillZones(data.kill_zones);
      return { n: String(items.kill.length) };
    }
    if (rowWhy) {
      return { why: rowWhy };
    }
    if (id === 'zones') {
      return smcCount(analysisChart.zones.length, String(analysisChart.zones.length), [Array.isArray(row.zones) ? row.zones : []], function (z) {
        return zoneClosed(z, chart.tf);
      });
    }
    if (id === 'liquidity') {
      const pools = smcList(row, 'liquidity');
      const sweeps = smcList(row, 'sweeps');
      if (!pools && !sweeps) {
        return { why: SMC_NOT_SENT };
      }
      items.pools = pools ? smcPools(pools, row) : [];
      items.sweeps = sweeps ? smcSweeps(sweeps, row, pools || []) : [];
      // The sweeps (▼ ▲) in the legend's own words, «давж буцсан лаа».
      return smcCount(items.pools.length + items.sweeps.length, items.pools.length + ', давж буцсан лаа ' + items.sweeps.length,
        [pools || [], sweeps || []], smcClosed);
    }
    const kinds = {
      ob: ['order_blocks', 'ob', smcOrderBlocks],
      fvg: ['fvgs', 'fvg', smcGaps],
      structure: ['breaks', 'breaks', smcBreaks],
    };
    const kind = pick(kinds, id);
    const list = kind ? smcList(row, kind[0]) : null;
    if (!list) {
      return { why: SMC_NOT_SENT };
    }
    items[kind[1]] = kind[2](list, row);
    return smcCount(items[kind[1]].length, String(items[kind[1]].length), [list], smcClosed);
  }

  /* «Бүс 3 · Захиалгын блок (OB) 2 · Үнийн цоорхой (FVG), Хөрвөх чадвар (Liquidity): серверээс ирээгүй»: the same reason
   * is said once for its layers. */
  function smcPartsText(parts) {
    const groups = [];
    for (const part of parts) {
      const same = part[1].why === undefined ? null : groups.filter(function (g) { return g.why === part[1].why; })[0];
      if (same) {
        same.names.push(part[0]);
      } else {
        groups.push({ names: [part[0]], why: part[1].why, n: part[1].n });
      }
    }
    return groups
      .map(function (g) {
        return g.why === undefined ? g.names[0] + ' ' + g.n : g.names.join(', ') + ': ' + g.why;
      })
      .join(' · ');
  }

  /* What the layers draw now and the note that says it ({items, words}). */
  function smcView() {
    const items = { kill: [], fvg: [], ob: [], breaks: [], pools: [], sweeps: [] };
    const on = LAYERS.filter(function (item) {
      return layerPref[item[0]];
    });
    if (!on.length) {
      return { items: items, words: 'Шинжилгээний давхарга бүгд унтраалттай' };
    }
    const tf = chart.tf;
    const data = analysisJob.data;
    let why = '';
    if (!chart.series) {
      why = 'график ачаалагдсангүй';
    } else if (chart.loadedTf !== tf) {
      why = 'лаа ачаалж байна';
    } else if (!data) {
      why = analysisJob.error ? 'шинжилгээг авч чадсангүй' : 'шинжилгээ ачаалж байна';
    }
    if (why) {
      return { items: items, words: 'Давхарга: ' + why };
    }
    const row = ANALYSIS_TFS.indexOf(tf) !== -1 ? analysisRowOf(data, tf) : null;
    let rowWhy = '';
    if (!row) {
      rowWhy = tf + ' интервалд шинжилгээ алга (' + ANALYSIS_TFS.join(', ') + ' дээр л)';
    } else if (!row.supported) {
      rowWhy = tf + ' дээр шинжилгээ тооцоогүй';
    }
    const parts = on.map(function (item) {
      return [item[1], smcLayerPart(item[0], row, rowWhy, data, items)];
    });
    return {
      items: items,
      words: 'Давхарга (' + tf + '): ' + smcPartsText(parts) + (analysisStale() ? ' · хуучирсан хариу' : ''),
    };
  }

  /* The layers of the interval on screen from the answer, and the note; redrawn only when what they draw changes. */
  function syncSmcLayers() {
    const view = smcView();
    setText($('layer-note'), view.words);
    // In view while a layer is on (its failure too), also with «Давхарга» closed; no line while all are off.
    show($('layer-note'), LAYERS.some(function (item) { return layerPref[item[0]]; }));
    const dim = analysisStale();
    const key = JSON.stringify([view.items, dim]);
    if (key === smcChart.key) {
      return;
    }
    smcChart.key = key;
    smcChart.items = view.items;
    smcChart.dim = dim;
    if (smcChart.redraw) {
      smcChart.redraw();
    }
  }

  /* The layers' series primitive: boxes and bands under the candles ('bottom'), lines and marks over them ('normal'). */
  function initSmcLayers() {
    const below = {
      draw: function (target) {
        drawSmcLayers(target, true);
      },
    };
    const above = {
      draw: function (target) {
        drawSmcLayers(target, false);
      },
    };
    const views = [
      {
        zOrder: function () {
          return 'bottom';
        },
        renderer: function () {
          return below;
        },
      },
      {
        zOrder: function () {
          return 'normal';
        },
        renderer: function () {
          return above;
        },
      },
    ]; // the same array every time: the library caches by it
    smcChart.primitive = {
      attached: function (param) {
        smcChart.series = param.series;
        smcChart.redraw = param.requestUpdate;
      },
      detached: function () {
        smcChart.series = null;
        smcChart.redraw = null;
      },
      updateAllViews: function () {},
      paneViews: function () {
        return views;
      },
    };
    chart.series.attachPrimitive(smcChart.primitive);
  }

  /*
   * Where a moment (a kill zone's start or end) lies on the time axis as an edge, a logical position: candle i's slot
   * is i - 0.5 .. i + 0.5 for [its open, its open + step).
   */
  function smcEdge(t) {
    const at = zoneLogical(t);
    if (at === null) {
      return null;
    }
    const bars = chart.bars;
    // A candle's own time, or a moment before the first candle: half a slot back to its left edge.
    if (chart.index.has(t) || t < bars[0].time) {
      return at - 0.5;
    }
    if (t > bars[bars.length - 1].time) {
      return bars.length - 1.5 + slotsTo(t, chart.tf); // from the newest candle's left edge
    }
    // Between two candles' opens (zoneLogical gives the left edge of the later one, at): inside the earlier candle's
    // slot (on M45 a whole hour can fall inside a candle) by its share of the slot; in a hole (closed market), that
    // edge.
    const i = at - 0.5;
    const into = t - bars[i].time;
    const step = pick(STEP, chart.tf);
    return into < step ? i - 0.5 + into / step : at;
  }

  /*
   * A logical position's x in media pixels, or null. Lightweight Charts places whole logical indexes only (a fraction
   * gives 0), so a position between two slots (a slot's edge, a moment in a hole) is put between their two places.
   */
  function logicalX(scale, at) {
    if (at === null || !isNum(at)) {
      return null;
    }
    const base = Math.floor(at);
    const x = scale.logicalToCoordinate(base);
    if (!isNum(x)) {
      return null;
    }
    if (at === base) {
      return x;
    }
    const next = scale.logicalToCoordinate(base + 1);
    return isNum(next) ? x + (at - base) * (next - x) : null;
  }

  /* A moment's x in media pixels (zoneLogical), or null. */
  function smcX(paint, t) {
    return logicalX(paint.scale, zoneLogical(t));
  }

  /* A kill zone: a faint band over the whole height, its name at the top. */
  function paintKillZone(paint, k) {
    const x0 = logicalX(paint.scale, smcEdge(k.start));
    const x1 = logicalX(paint.scale, smcEdge(k.end));
    if (!isNum(x0) || !isNum(x1) || x1 <= 0 || x0 >= paint.width || x1 - x0 < 1) {
      return; // off screen, or a window that falls in a hole (closed market): no band
    }
    const ctx = paint.ctx;
    const left = Math.round(Math.max(x0, 0) * paint.hr);
    const right = Math.round(Math.min(x1, paint.width) * paint.hr);
    if (right <= left) {
      return;
    }
    ctx.fillStyle = SMC_COLOR.kill;
    ctx.fillRect(left, 0, right - left, Math.round(paint.height * paint.vr));
    const text = KILL_ZONE_WORDS[k.name];
    const pad = Math.round(4 * paint.hr);
    ctx.font = '600 ' + paint.size + 'px ' + MONO;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    if (right - left >= ctx.measureText(text).width + 2 * pad) {
      ctx.fillStyle = SMC_COLOR.killText;
      ctx.fillText(text, left + pad, pad);
    }
  }

  /* Thin diagonal lines (/) every `gap` bitmap pixels inside a box, on a grid fixed to the canvas: one path, one stroke. */
  function paintHatch(ctx, box, gap, color, hr) {
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(1, Math.round(hr));
    ctx.setLineDash([]);
    ctx.beginPath();
    for (let k = Math.ceil((box.left + box.top) / gap) * gap; k <= box.right + box.bottom; k += gap) {
      const x0 = Math.max(box.left, k - box.bottom);
      const x1 = Math.min(box.right, k - box.top);
      if (x1 > x0) {
        ctx.moveTo(x0, k - x0);
        ctx.lineTo(x1, k - x1);
      }
    }
    ctx.stroke();
  }

  /*
   * An order block or a fair value gap from known_at, a dotted outline back to its candle. A gap: a thin flat fill with
   * its top and bottom edges. An order block: hatched inside a closed outline (its left side at known_at, its right side
   * at the close that broke it), so it never reads as one of the zones' flat bands, even where the two overlap.
   */
  function paintSmcBox(paint, z, isOb) {
    const box = zoneBox(z, paint.scale, paint.series, paint.width);
    if (!box) {
      return;
    }
    const ctx = paint.ctx;
    const hr = paint.hr;
    const vr = paint.vr;
    const color = isOb ? SMC_COLOR[z.side] : SMC_COLOR[z.side === 'bullish' ? 'fvgBullish' : 'fvgBearish'];
    const done = isOb ? z.state === 'broken' : z.state === 'filled';
    const left = Math.round(Math.max(box.x1, 0) * hr);
    const right = Math.max(Math.round(box.x2 * hr), left + 1);
    const top = Math.round(box.top * vr);
    const bottom = Math.max(Math.round(box.bottom * vr), top + 1);
    if (isOb) {
      paintHatch(ctx, { left: left, right: right, top: top, bottom: bottom }, Math.max(4, Math.round(7 * hr)),
        done ? color.faint : color.hatch, hr);
    } else {
      ctx.fillStyle = done ? color.faint : color.fill;
      ctx.fillRect(left, top, right - left, bottom - top);
    }
    ctx.strokeStyle = isOb && done ? color.faint : color.line;
    ctx.lineWidth = Math.max(1, Math.round(hr));
    // Untouched / open: solid edges; tested / partly filled, broken / filled: dashed.
    ctx.setLineDash(z.state === 'untouched' || z.state === 'open' ? [] : [Math.round(4 * hr), Math.round(3 * hr)]);
    ctx.beginPath();
    ctx.moveTo(left, top + 0.5);
    ctx.lineTo(right, top + 0.5);
    ctx.moveTo(left, bottom - 0.5);
    ctx.lineTo(right, bottom - 0.5);
    if (isOb && box.x1 >= 0) {
      ctx.moveTo(left + 0.5, top);
      ctx.lineTo(left + 0.5, bottom);
    }
    if (isOb && z.end !== null && box.x2 < paint.width) {
      ctx.moveTo(right - 0.5, top);
      ctx.lineTo(right - 0.5, bottom);
    }
    ctx.stroke();
    const start = Math.round(Math.max(box.x0, 0) * hr);
    if (start < left) {
      // From its candle to the moment it could be known: a thin dotted outline, no fill.
      ctx.setLineDash([Math.round(2 * hr), Math.round(3 * hr)]);
      ctx.strokeRect(start + 0.5, top + 0.5, left - start, Math.max(bottom - top - 1, 1));
    }
    ctx.setLineDash([]);
    if (done) {
      return; // broken / filled: faint, without words
    }
    // The name at the box's right end (the analysis zones write theirs at the left): «OB ↑», «FVG ↓».
    const text = (isOb ? 'OB' : 'FVG') + (z.side === 'bullish' ? ' ↑' : ' ↓');
    const pad = Math.round(4 * hr);
    ctx.font = '600 ' + paint.size + 'px ' + MONO;
    ctx.textAlign = 'right';
    ctx.textBaseline = 'middle';
    if (right - left >= ctx.measureText(text).width + 2 * pad) {
      ctx.fillStyle = color.text;
      ctx.fillText(text, right - pad, bottom - top >= paint.size + 2 ? (top + bottom) / 2 : top - paint.size / 2 - 1);
    }
  }

  /* A BOS / CHoCH: a short line at the broken level (BOS solid, CHoCH dashed), its name over (bullish) or under it. */
  function paintBreak(paint, b) {
    const y = paint.series.priceToCoordinate(b.level);
    const x0 = smcX(paint, b.from);
    const x1 = smcX(paint, b.to);
    if (!isNum(y) || x0 === null || x1 === null || x1 < 0 || x0 > paint.width || x1 < x0) {
      return;
    }
    const ctx = paint.ctx;
    const hr = paint.hr;
    const left = Math.round(Math.max(x0, 0) * hr);
    const right = Math.max(Math.round(Math.min(x1, paint.width) * hr), left + 1);
    const yy = Math.round(y * paint.vr) + 0.5;
    const color = SMC_COLOR[b.side].text;
    ctx.strokeStyle = color;
    ctx.lineWidth = Math.max(1, Math.round(hr));
    ctx.setLineDash(b.kind === 'choch' ? [Math.round(4 * hr), Math.round(3 * hr)] : []);
    ctx.beginPath();
    ctx.moveTo(left, yy);
    ctx.lineTo(right, yy);
    ctx.stroke();
    ctx.setLineDash([]);
    const up = b.side === 'bullish';
    ctx.font = '700 ' + paint.small + 'px ' + MONO;
    ctx.textAlign = 'center';
    ctx.textBaseline = up ? 'bottom' : 'top';
    ctx.fillStyle = color;
    ctx.fillText(SMC_BREAK_WORDS[b.kind], (left + right) / 2, up ? yy - 2 * paint.vr : yy + 2 * paint.vr);
  }

  /* A liquidity pool: a dotted line, its name at the start (over a buy-side, under a sell-side one), ✕ where swept. */
  function paintPool(paint, q) {
    const y = paint.series.priceToCoordinate(q.price);
    const x0 = smcX(paint, q.from);
    let x1 = paint.width;
    if (q.swept !== null) {
      x1 = smcX(paint, q.swept - (pick(STEP, chart.tf) || 0)); // the candle that swept it (swept_at is its close)
    }
    if (!isNum(y) || x0 === null || x1 === null || x1 < 0 || x0 > paint.width || x1 < x0) {
      return;
    }
    const ctx = paint.ctx;
    const hr = paint.hr;
    const vr = paint.vr;
    const left = Math.round(Math.max(x0, 0) * hr);
    const right = Math.max(Math.round(Math.min(x1, paint.width) * hr), left + 1);
    const yy = Math.round(y * vr) + 0.5;
    ctx.strokeStyle = SMC_COLOR.liquidity;
    ctx.lineWidth = Math.max(1, Math.round(hr));
    ctx.setLineDash([Math.round(2 * hr), Math.round(3 * hr)]);
    ctx.beginPath();
    ctx.moveTo(left, yy);
    ctx.lineTo(right, yy);
    ctx.stroke();
    ctx.setLineDash([]);
    if (q.swept !== null && x1 <= paint.width) {
      const r = Math.max(2, Math.round(3 * hr));
      ctx.beginPath();
      ctx.moveTo(right - r, yy - r);
      ctx.lineTo(right + r, yy + r);
      ctx.moveTo(right - r, yy + r);
      ctx.lineTo(right + r, yy - r);
      ctx.stroke();
    }
    const text = SMC_POOL_WORDS[q.kind];
    const pad = Math.round(4 * hr);
    const buy = q.side === 'buy';
    ctx.font = '600 ' + paint.small + 'px ' + MONO;
    ctx.textAlign = 'left';
    ctx.textBaseline = buy ? 'bottom' : 'top';
    if (right - left >= ctx.measureText(text).width + 2 * pad) {
      ctx.fillStyle = SMC_COLOR.liquidity;
      ctx.fillText(text, left + pad, buy ? yy - 2 * vr : yy + 2 * vr);
    }
  }

  /* A sweep: a small triangle pointing at the wick that went past the pool (▼ over a high, ▲ under a low). */
  function paintSweep(paint, s) {
    const x = smcX(paint, s.time);
    const y = paint.series.priceToCoordinate(s.extreme);
    if (x === null || !isNum(y) || x < 0 || x > paint.width) {
      return;
    }
    const ctx = paint.ctx;
    const cx = Math.round(x * paint.hr);
    const half = Math.max(3, Math.round(4 * paint.hr));
    const tall = Math.max(5, Math.round(6 * paint.vr));
    const gap = Math.round(3 * paint.vr);
    const yy = Math.round(y * paint.vr);
    const tip = s.above ? yy - gap : yy + gap;
    const base = s.above ? tip - tall : tip + tall;
    ctx.fillStyle = SMC_COLOR.liquidity;
    ctx.beginPath();
    ctx.moveTo(cx - half, base);
    ctx.lineTo(cx + half, base);
    ctx.lineTo(cx, tip);
    ctx.closePath();
    ctx.fill();
  }

  /* The primitive's drawing (below: kill zones, gaps, order blocks; above: lines and marks); a failure costs this frame. */
  function drawSmcLayers(target, below) {
    try {
      const items = smcChart.items;
      const series = smcChart.series;
      if (!items || !series || !chart.api || !target || typeof target.useBitmapCoordinateSpace !== 'function') {
        return;
      }
      const lists = below ? [items.kill, items.fvg, items.ob] : [items.breaks, items.pools, items.sweeps];
      if (!lists.some(function (list) { return list.length > 0; })) {
        return;
      }
      const scale = chart.api.timeScale();
      target.useBitmapCoordinateSpace(function (scope) {
        const ctx = scope.context;
        const hr = scope.horizontalPixelRatio;
        const vr = scope.verticalPixelRatio;
        const paint = {
          ctx: ctx,
          hr: hr,
          vr: vr,
          width: scope.bitmapSize.width / hr,
          height: scope.bitmapSize.height / vr,
          scale: scale,
          series: series,
          size: Math.round(10 * (chart.fontScale || 1) * vr),
          small: Math.round(9 * (chart.fontScale || 1) * vr),
        };
        ctx.save();
        try {
          ctx.globalAlpha = smcChart.dim ? 0.5 : 1; // an older answer: dimmer
          if (below) {
            items.kill.forEach(function (k) { paintKillZone(paint, k); });
            items.fvg.forEach(function (f) { paintSmcBox(paint, f, false); });
            items.ob.forEach(function (o) { paintSmcBox(paint, o, true); });
          } else {
            items.breaks.forEach(function (b) { paintBreak(paint, b); });
            items.pools.forEach(function (q) { paintPool(paint, q); });
            items.sweeps.forEach(function (s) { paintSweep(paint, s); });
          }
        } finally {
          ctx.restore();
        }
      });
    } catch (error) {
      /* never the chart: the candles draw on without the layers */
    }
  }

  // ----- the right panel's tabs

  function selectTab(name, moveFocus) {
    if (name !== 'swing' && name !== 'signal') {
      return;
    }
    panels.tab = name;
    writeStore(STORE.tab, name);
    for (const tab of $('side').querySelectorAll('[data-tab]')) {
      if (tab.getAttribute('role') !== 'tab') {
        continue;
      }
      const on = tab.getAttribute('data-tab') === name;
      tab.setAttribute('aria-selected', on ? 'true' : 'false');
      tab.setAttribute('tabindex', on ? '0' : '-1');
      if (on && moveFocus) {
        tab.focus();
      }
    }
    show($('swing'), name === 'swing');
    show($('signal'), name === 'signal');
    safe(renderTabDot);
  }

  function renderTabDot() {
    const card = state.tick && state.tick.card;
    show($('tab-signal-dot'), panels.tab !== 'signal' && Boolean(card) && card.kind === 'signal');
  }

  // ----- news: the next-event tile, the calendar card, the window banner, the digest card (GET /api/news)

  /*
   * One answer of GET /api/news per refresh: every NEWS_EVERY_MS, after an M15 candle closed, and at
   * once when the snapshot's news summary changes (calendar state, active window, next event). The
   * tile, the calendar card, the banner and the digest card are all drawn from that one answer; only
   * the clock moves between answers (the countdowns, the age, which window is active now). Ages and
   * fetch times are the server's (last_success_at, fetched_at), never this browser's request time.
   * Nothing here takes part in a signal: the server's news filter decides, the page only shows it.
   * Server strings go through textContent only; a source link opens only https on NEWS_LINK_HOSTS.
   */
  const NEWS_EVERY_MS = 60000;
  const NEWS_ROWS_SHOWN = 80; // calendar rows drawn; the rest are counted
  const NEWS_LOG_SHOWN = 10; // filter decisions listed in the card
  const NEWS_BANNER_LOG = 3; // ... and in the banner (those inside the active window)
  const NEWS_PROVIDERS = {
    tradingeconomics: 'Trading Economics',
    csv: 'CSV туршилтын өгөгдөл',
    official: 'Албан ёсны хуваарь (BEA, Fed, NY Fed) + Forex Factory',
  };
  // The official calendar's sources (calendar.sources), each shown with ✓ or ✗ and, on ✗, its error in a plain word.
  const NEWS_SOURCE_NAMES = { bea: 'BEA', fed: 'Fed', nyfed: 'NY Fed', ff: 'Forex Factory' };
  const NEWS_SOURCE_ERRORS = {
    network: 'холбогдсонгүй',
    timeout: 'хугацаа хэтэрсэн',
    throttled: 'хэт олон хүсэлт',
    blocked: 'хүсэлтийг хаасан',
    http_404: 'хуудас олдсонгүй',
    bad_payload: 'уншиж чадсангүй',
    too_large: 'хэт том хариу',
    redirected: 'өөр хаяг руу шилжүүлсэн',
    not_published: 'энэ сарынх гараагүй',
    skipped: 'цагт нэг л удаа асууна',
    internal: 'дотоод алдаа',
  };
  const NEWS_SOURCE_WAITING = 'нэг сарын хуваарь хараахан гараагүй'; // published: false (normal, not an error)
  const NEWS_IMPACT = { high: ['Өндөр нөлөө', 'is-high'], medium: ['Дунд нөлөө', 'is-medium'], low: ['Бага нөлөө', 'is-low'] };
  const NEWS_STATUS_TAGS = {
    released: ['Гарсан', 'tag-neutral'],
    tentative: ['Цаг тодорхойгүй', 'tag-warn'],
    postponed: ['Хойшилсон', 'tag-warn'],
    cancelled: ['Цуцлагдсан', 'tag-neutral'],
    removed: ['Жагсаалтаас хасагдсан', 'tag-neutral'],
  };
  const NEWS_PRECISION = { estimated: 'Цаг ойролцоо', date: 'Зөвхөн өдөр' };
  // The event dialog's words for every status and precision the server sends (docs/WEB.md "News").
  const NEWS_STATUS_WORDS = {
    scheduled: 'Товлогдсон',
    confirmed: 'Баталгаажсан',
    released: 'Гарсан',
    tentative: 'Цаг тодорхойгүй',
    postponed: 'Хойшилсон',
    cancelled: 'Цуцлагдсан',
    removed: 'Жагсаалтаас хасагдсан',
  };
  const NEWS_PRECISION_WORDS = { exact: 'цаг тодорхой', estimated: 'цаг ойролцоо', date: 'зөвхөн өдөр нь тодорхой' };
  // The news filter's mode as one badge (calendar.filter_mode), apart from the release time and the watch window.
  const NEWS_MODE_BADGES = {
    shadow: ['Ажиглалтын горим · дохиог хаахгүй', 'tag-warn'],
    enforce: ['Хэрэгжүүлэх горим · цонхонд шинэ дохио гарахгүй', 'tag-down'],
    off: ['Мэдээний шүүлтүүр унтраалттай', 'tag-neutral'],
  };
  // The calendar table's columns: the release time and the watch window each in a column of their own.
  const NEWS_HEADS = [
    ['Мэдээний цаг', 'Үйл явдал гарах цаг, хуудасны цагийн бүсээр'],
    ['Үйл явдал', 'Нэр дээр дарж дэлгэрэнгүйг нээнэ'],
    ['Нөлөө', 'Нөлөө ба валют'],
    ['Ажиглах цонх', 'Мэдээний цонх: 30 минутын өмнөөс 15 минутын дараа хүртэл; зөвхөн өндөр нөлөөтэй, цаг нь тодорхой USD мэдээнд'],
  ];
  // The calendar's last failure (calendar.error.kind), in words; the server's English message is not shown.
  const NEWS_ERRORS = {
    no_key: 'API түлхүүр тохируулаагүй байна',
    unauthorized: 'API түлхүүрийг үйлчилгээ хүлээн аваагүй (401)',
    quota: 'Үйлчилгээний өдрийн хязгаар дууссан (403)',
    throttled: 'Хэт олон хүсэлт: үйлчилгээ түр хүлээлгэж байна',
    bad_request: 'Хүсэлтийг үйлчилгээ хүлээн аваагүй (400)',
    bad_payload: 'Үйлчилгээний хариуг уншиж чадсангүй',
    network: 'Үйлчилгээ рүү холбогдож чадсангүй',
    daily_cap: 'Өдрийн хүсэлтийн дээд хязгаарт хүрсэн',
    file_missing: 'CSV файл олдсонгүй',
    bad_file: 'CSV файлыг уншиж чадсангүй (толгой мөр эсвэл бүтэц буруу)',
    internal: 'Серверийн дотоод алдаа',
    timeout: 'Үйлчилгээ хугацаандаа хариу өгсөнгүй',
    blocked: 'Эх сурвалж хүсэлтийг хаасан (403)',
    http_404: 'Эх сурвалжийн хуудас олдсонгүй (404)',
    too_large: 'Эх сурвалжийн хариу хэт том байсан',
    redirected: 'Эх сурвалж өөр хаяг руу шилжүүлсэн',
    not_published: 'NY Fed энэ сарын хуваариа гаргаагүй байна',
    skipped: 'Forex Factory-г цагт нэг л удаа асууна',
  };
  const NEWS_MODES = {
    shadow: ['Ажиглалтын горим (shadow)', 'Ажиглалтын горим: дохиог хаахгүй, зөвхөн тэмдэглэнэ.'],
    enforce: ['Хэрэгжүүлэх горим (enforce)', 'Мэдээний цонхны үед шинэ дохио гарахгүй.'],
    off: ['Шүүлтүүр унтраалттай (off)', 'Мэдээний цонхыг тооцохгүй: дохиог хаахгүй, тэмдэглэхгүй.'],
  };
  const NEWS_POLICIES = {
    allow: 'Календарь бэлэн биш үед дохио анхааруулгатай гарна (allow).',
    hold: 'Календарь бэлэн биш үед шинэ дохио түр саатуулагдана (hold).',
  };
  const NEWS_ACTIONS = {
    would_block: ['Ажиглалт: хаах байсан, илгээсэн', 'tag-warn'],
    blocked: ['Хаасан', 'tag-down'],
    held: ['Календарь бэлэн биш: түр саатуулсан', 'tag-down'],
    unavailable_allowed: ['Календарь бэлэн биш: анхааруулгатай илгээсэн', 'tag-warn'],
  };
  const WEEKDAYS = ['Ням', 'Даваа', 'Мягмар', 'Лхагва', 'Пүрэв', 'Баасан', 'Бямба'];
  // Source links the page opens (https only): the calendar service and the agencies that publish the events.
  const NEWS_LINK_HOSTS = [
    'tradingeconomics.com', 'bls.gov', 'bea.gov', 'census.gov', 'dol.gov', 'federalreserve.gov', 'newyorkfed.org',
    'treasury.gov', 'eia.gov', 'ismworld.org', 'conference-board.org', 'umich.edu', 'ecb.europa.eu',
  ];

  /* The server's clock: from the ticks, or else carried from the news answer (its age at answer time). */
  function newsNow() {
    const now = estimatedNow();
    if (now !== null) {
      return now;
    }
    const news = panels.news;
    return isNum(news.serverAt) ? news.serverAt + Math.max(0, Date.now() - news.gotWall) / 1000 : null;
  }

  function takeNews(body) {
    const cal = body && typeof body === 'object' ? body.calendar : null;
    if (!cal || typeof cal !== 'object' || typeof cal.status !== 'string') {
      throw new Error('news: not the expected answer');
    }
    let serverAt = null;
    if (isNum(cal.last_success_at) && isNum(cal.age_seconds)) {
      serverAt = cal.last_success_at + cal.age_seconds;
    } else if (cal.next_event && isNum(cal.next_event.scheduled_at) && isNum(cal.next_event.in_seconds)) {
      serverAt = cal.next_event.scheduled_at - cal.next_event.in_seconds;
    }
    const news = panels.news;
    news.data = body;
    news.serverAt = serverAt;
    news.gotWall = Date.now();
  }

  /* The answer's events that the page can draw: an id, a name and a time. */
  function newsEvents(cal) {
    if (!cal || !Array.isArray(cal.events)) {
      return [];
    }
    return cal.events.filter(function (e) {
      return e && typeof e === 'object' && typeof e.id === 'string' && isNum(e.scheduled_at);
    });
  }

  function opensWindow(e) {
    return e.opens_window === true && e.window && isNum(e.window.start) && isNum(e.window.end) && e.window.end > e.window.start;
  }

  /* The windows as one span where they overlap or touch (as the server shows them), with their events. */
  function newsSpans(cal) {
    const list = newsEvents(cal).filter(opensWindow).sort(function (a, b) {
      return a.window.start - b.window.start;
    });
    const spans = [];
    for (const e of list) {
      const last = spans[spans.length - 1];
      if (last && e.window.start <= last.end) {
        last.end = Math.max(last.end, e.window.end);
        last.events.push(e);
      } else {
        spans.push({ start: e.window.start, end: e.window.end, events: [e] });
      }
    }
    return spans;
  }

  function activeSpan(cal, now) {
    if (!isNum(now)) {
      return null;
    }
    for (const span of newsSpans(cal)) {
      if (span.start <= now && now < span.end) {
        return span;
      }
    }
    return null;
  }

  /* The next event that opens a window (the server's next_event, judged by the clock now). */
  function nextNewsEvent(cal, now) {
    if (!isNum(now)) {
      return null;
    }
    let best = null;
    for (const e of newsEvents(cal)) {
      if (opensWindow(e) && e.scheduled_at > now && (best === null || e.scheduled_at < best.scheduled_at)) {
        best = e;
      }
    }
    return best;
  }

  /* "UTC+8", "UTC−3:30": the display zone's offset. */
  function tzText() {
    const total = Math.round(state.offset * 60);
    const abs = Math.abs(total);
    return 'UTC' + (total < 0 ? MINUS : '+') + Math.floor(abs / 60) + (abs % 60 ? ':' + pad2(abs % 60) : '');
  }

  /* A countdown: mm:ss within the hour, then hours and minutes, then days and hours. */
  function fmtCountdown(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    if (total < 3600) {
      return pad2(Math.floor(total / 60)) + ':' + pad2(total % 60);
    }
    if (total < 86400) {
      return Math.floor(total / 3600) + ' ц ' + pad2(Math.floor((total % 3600) / 60)) + ' мин';
    }
    return Math.floor(total / 86400) + ' хоног ' + Math.floor((total % 86400) / 3600) + ' ц';
  }

  /* How old the calendar is, in minutes or more (the card is drawn again each minute). */
  function newsAgeText(seconds) {
    const value = Math.max(0, Math.floor(seconds));
    if (value < 60) {
      return '1 минут хүрэхгүй өмнө';
    }
    if (value < 3600) {
      return Math.floor(value / 60) + ' мин өмнө';
    }
    if (value < 86400) {
      return Math.floor(value / 3600) + ' ц ' + Math.floor((value % 3600) / 60) + ' мин өмнө';
    }
    return Math.floor(value / 86400) + ' хоногийн өмнө';
  }

  function fmtNewsValue(value) {
    return isNum(value) ? String(Math.round(value * 1e6) / 1e6) : null;
  }

  /* A source link the page may open: https, no credentials or port, a host on NEWS_LINK_HOSTS (or `hosts`). */
  function newsLink(url, hosts) {
    if (typeof url !== 'string' || url.length > 500) {
      return null;
    }
    let parsed;
    try {
      parsed = new URL(url);
    } catch (error) {
      return null;
    }
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password || parsed.port) {
      return null;
    }
    const host = parsed.hostname.toLowerCase();
    const allowed = (Array.isArray(hosts) ? hosts : NEWS_LINK_HOSTS).some(function (name) {
      return host === name || host.endsWith('.' + name);
    });
    return allowed ? parsed : null;
  }

  function dayTitle(seconds, now) {
    const label = fmtDay(seconds) + ' ' + WEEKDAYS[shifted(seconds).getUTCDay()];
    if (isNum(now)) {
      const diff = dayIndex(seconds) - dayIndex(now);
      if (diff === 0) {
        return 'Өнөөдөр · ' + label;
      }
      if (diff === 1) {
        return 'Маргааш · ' + label;
      }
    }
    return label;
  }

  function impactDot(impact) {
    const word = pick(NEWS_IMPACT, impact) || ['Нөлөө тодорхойгүй', 'is-unknown'];
    const dot = el('span', 'impact-dot ' + word[1]);
    dot.title = word[0];
    const wrap = el('span', 'impact');
    wrap.append(dot, el('span', 'sr-only', word[0]));
    return wrap;
  }

  function newsErrorText(error) {
    if (!error || typeof error !== 'object') {
      return '';
    }
    return pick(NEWS_ERRORS, error.kind) || 'Алдаа (' + String(error.kind || '?').slice(0, 40) + ')';
  }

  /* One source's error kind in a plain word ('HTTP 500' for other statuses). */
  function newsSourceError(kind) {
    const word = pick(NEWS_SOURCE_ERRORS, kind);
    if (word) {
      return word;
    }
    const http = /^http_(\d{3})$/.exec(String(kind || ''));
    return http ? 'HTTP ' + http[1] : 'алдаа';
  }

  /* "BEA ✓ · Fed ✓ · NY Fed ✓ · Forex Factory ✗ (холбогдсонгүй)" and a tooltip with the events per source; null without a list. */
  function newsSourcesLine(cal) {
    if (!cal || !Array.isArray(cal.sources)) {
      return null;
    }
    const parts = [];
    const counts = [];
    for (const s of cal.sources.slice(0, 10)) {
      if (!s || typeof s !== 'object' || typeof s.name !== 'string') {
        continue;
      }
      const name = pick(NEWS_SOURCE_NAMES, s.name) || s.name.slice(0, 20);
      if (s.ok === true) {
        parts.push(name + ' ✓' + (s.published === false ? ' (' + NEWS_SOURCE_WAITING + ')' : ''));
      } else {
        parts.push(name + ' ✗ (' + newsSourceError(s.error_kind) + ')');
      }
      if (Number.isInteger(s.events)) {
        counts.push(name + ' ' + s.events);
      }
    }
    if (!parts.length) {
      return null;
    }
    const title = counts.length ? 'Хамрах хугацаанд эх сурвалж бүрээс уншсан мөр: ' + counts.join(', ') : '';
    return { text: parts.join(' · '), title: title };
  }

  /* «Ажиглах цонх 21:00–21:45 · дохиог хаахгүй»: the event's watch window apart from its release time, and what the mode does in it. */
  function newsSpanText(e, cal) {
    if (!e || !e.window || !isNum(e.window.start) || !isNum(e.window.end)) {
      return '';
    }
    const mode = cal && cal.filter_mode;
    const does =
      mode === 'enforce' ? 'цонхны үед шинэ дохио гарахгүй' : mode === 'off' ? 'шүүлтүүр унтраалттай' : mode === 'shadow' ? 'дохиог хаахгүй (ажиглалт)' : '';
    return 'Ажиглах цонх ' + fmtClock(e.window.start) + EN_DASH + fmtClock(e.window.end) + (does ? ' · ' + does : '');
  }

  /* The "Дараагийн мэдээ" tile: drawn every second (the countdowns). */
  function renderNewsTile(now) {
    const news = panels.news;
    const cal = news.data && news.data.calendar;
    let value = DASH;
    let name = '';
    let when = '';
    let span = '';
    let flag = '';
    let flagKind = '';
    let stale = false;
    let shownEvent = null;
    if (!cal) {
      name = news.error ? 'Мэдээний календарийг авч чадсангүй.' : 'Ачаалж байна';
    } else if (cal.status === 'disabled') {
      name = 'Календарь унтраалттай';
    } else if (cal.status === 'loading') {
      name = 'Сервер календарийг анх удаа татаж байна';
    } else if (cal.status === 'error') {
      name = 'Календарийг татаж чадсангүй: ' + newsErrorText(cal.error);
    } else {
      stale = cal.status === 'stale';
      const next = nextNewsEvent(cal, now);
      const active = activeSpan(cal, now); // a window open now (not the next event's watch window: `span`)
      if (next) {
        shownEvent = next;
        value = fmtCountdown(next.scheduled_at - now);
        const impact = pick(NEWS_IMPACT, next.impact);
        name = String(next.name || next.id) + ' · ' + (next.currency || DASH) + (impact ? ' · ' + impact[0] : '');
        when = 'Мэдээ гарах цаг ' + fmtStamp(next.scheduled_at, now) + ' (' + tzText() + ')';
        span = newsSpanText(next, cal);
      } else {
        name = isNum(now) ? 'Ойрын хугацаанд цонх нээх мэдээ алга' : 'Серверийн цаг тодорхойгүй';
      }
      if (active) {
        flag = 'Мэдээний цонх идэвхтэй (' + fmtStamp(active.end, now) + ' хүртэл)';
        flagKind = 'down';
      } else if (next) {
        flag = 'Мэдээний цонх эхэлтэл ' + fmtCountdown(next.window.start - now);
        flagKind = next.window.start - now < 3600 ? 'warn' : '';
      }
      if (stale) {
        name = 'Хуучирсан календарь · ' + name;
      }
    }
    // The latest /api/news request failed: the earlier answer stays, marked «Хуучирсан» with its time.
    const failed = Boolean(news.error);
    $('news-tile').classList.toggle('is-stale', stale || (failed && Boolean(cal)));
    const valueNode = $('news-next-value');
    setText(valueNode, value);
    valueNode.title = value === DASH ? '' : 'Мэдээ гарах хүртэл';
    setText($('news-next-name'), name);
    setText($('news-next-time'), when);
    show($('news-next-time'), when !== '');
    setText($('news-next-span'), span);
    show($('news-next-span'), span !== '');
    // «Дэлгэрэнгүй»: the event's dialog (the same as on «Календарь») over this screen.
    news.tileEvent = shownEvent;
    show($('news-tile-more'), shownEvent !== null);
    setText($('news-tile-stale-text'), failed ? (cal ? staleWords(news) + '. ' : '') + panelErrorText(news.error) : '');
    show($('news-tile-stale'), failed);
    const flagNode = $('news-next-window');
    setText(flagNode, flag);
    const flagClass = 'flag' + (flagKind ? ' flag-' + flagKind : '');
    if (flagNode.className !== flagClass) {
      flagNode.className = flagClass;
    }
    show(flagNode, flag !== '');
  }

  function decisionNode(row, now) {
    const line = el('li', 'news-decision');
    line.appendChild(el('span', 'news-decision-time', fmtStamp(row.signal_time, now)));
    if (row.side === 'BUY' || row.side === 'SELL') {
      line.appendChild(el('span', 'tag ' + (row.side === 'BUY' ? 'tag-up' : 'tag-down'), row.side));
    }
    const action = pick(NEWS_ACTIONS, row.action);
    line.appendChild(el('span', 'tag ' + (action ? action[1] : 'tag-neutral'), action ? action[0] : String(row.action || DASH).slice(0, 40)));
    const parts = [];
    if (typeof row.event_name === 'string' && row.event_name) {
      parts.push(row.event_name + (Number.isInteger(row.revision) && row.revision > 1 ? ' (засвар ' + row.revision + ')' : ''));
    } else if (typeof row.event_id === 'string' && row.event_id) {
      parts.push(row.event_id);
    }
    if (row.checked === 'dispatch') {
      parts.push('илгээх үеийн календараар');
    }
    // Live rows say whether the signal reached the owner (a blocked or held one did not).
    const origin = row.origin === 'live' ? (row.announced === true ? 'зарласан' : 'зарлаагүй') : pick(ORIGIN_NAMES, row.origin);
    if (origin) {
      parts.push(origin);
    }
    const mode = pick(NEWS_MODES, row.mode);
    if (mode) {
      parts.push(mode[0]);
    }
    line.appendChild(el('span', 'news-decision-text', parts.join(' · ')));
    return line;
  }

  function newsDecisions(data) {
    return data && Array.isArray(data.decisions)
      ? data.decisions.filter(function (r) { return r && typeof r === 'object' && isNum(r.signal_time); })
      : [];
  }

  /*
   * The snapshot's news summary in the banner's terms, while GET /api/news has not answered yet
   * (it failed, or is still on its way): the mode, the calendar's state and the active window.
   */
  function snapNewsBanner(now) {
    const summary = state.snap && state.snap.news;
    if (!summary || typeof summary !== 'object') {
      return null;
    }
    const active = summary.active_window;
    let span = null;
    if (isNum(now) && active && typeof active === 'object' && isNum(active.start) && isNum(active.end) && active.start <= now && now < active.end) {
      const events = Array.isArray(active.events)
        ? active.events.filter(function (e) { return e && typeof e === 'object' && isNum(e.scheduled_at); })
        : [];
      span = { start: active.start, end: active.end, events: events };
    }
    return {
      cal: {
        filter_mode: summary.mode,
        unavailable: summary.unavailable,
        unavailable_policy: summary.unavailable_policy,
        status: summary.calendar,
      },
      span: span,
    };
  }

  /* The window banner (above the chart, apart from the signal card, which can show an older signal). */
  function renderNewsBanner(now) {
    const news = panels.news;
    const host = $('news-banner');
    const data = news.data;
    let cal = data && data.calendar;
    let span = cal ? activeSpan(cal, now) : null;
    if (!cal) {
      const fallback = snapNewsBanner(now);
      if (fallback) {
        cal = fallback.cal;
        span = fallback.span;
      }
    }
    const mode = cal && pick(NEWS_MODES, cal.filter_mode) ? cal.filter_mode : null;
    const unavailable = Boolean(cal && mode === 'enforce' && cal.unavailable === true && !span);
    const logs = span
      ? newsDecisions(data).filter(function (r) { return r.signal_time >= span.start && r.signal_time <= span.end; }).slice(0, NEWS_BANNER_LOG)
      : [];
    // Each event's own window is in the key: when GET /api/news answers after the snapshot's fallback
    // (which has none), the banner is drawn again with them.
    const key = JSON.stringify([
      span && [span.start, span.end, span.events.map(function (e) {
        return [e.id, e.name, e.scheduled_at, e.window ? [e.window.start, e.window.end] : null];
      })],
      mode, unavailable, cal && cal.unavailable_policy, cal && cal.status, logs, state.offset,
      isNum(now) ? dayIndex(now) : null,
    ]);
    if (key === news.bannerKey) {
      return;
    }
    news.bannerKey = key;
    if (!span && !unavailable) {
      host.replaceChildren();
      show(host, false);
      return;
    }
    const kind = span ? mode || 'shadow' : 'unavailable';
    host.className = 'card news-banner is-' + kind;
    const head = el('div', 'news-banner-head');
    head.appendChild(icon(kind === 'enforce' ? 'stop' : kind === 'off' ? 'clock' : 'warn', 20, 2.4));
    const texts = el('div', 'news-banner-text');
    let title;
    let line;
    if (!span) {
      title = cal.unavailable_policy === 'hold' ? 'Календарь бэлэн биш: шинэ дохио түр саатуулагдана' : 'Календарь бэлэн биш: дохио анхааруулгатай гарна';
      line = 'Хэрэгжүүлэх горим (enforce). ' + (pick(NEWS_POLICIES, cal.unavailable_policy) || '');
    } else if (kind === 'enforce') {
      title = 'Шинэ дохио түр хаагдсан';
      line = 'Мэдээний цонх идэвхтэй: ' + fmtStamp(span.end, now) + ' хүртэл (' + tzText() + '). Дохионы карт дээр өмнө гарсан хүчинтэй дохио харагдаж болно.';
    } else if (kind === 'off') {
      title = 'Мэдээний цонх идэвхтэй: ' + fmtStamp(span.end, now) + ' хүртэл (' + tzText() + ')';
      line = 'Мэдээний шүүлтүүр унтраалттай (off): дохиог хаахгүй, тэмдэглэхгүй.';
    } else {
      title = 'Мэдээний цонх идэвхтэй: ' + fmtStamp(span.end, now) + ' хүртэл (' + tzText() + ')';
      line = 'Ажиглалтын горим: дохиог хаахгүй, зөвхөн тэмдэглэнэ.';
    }
    texts.append(el('strong', 'news-banner-title', title), el('span', 'news-banner-line', line));
    head.appendChild(texts);
    if (mode) {
      head.appendChild(el('span', 'tag ' + (kind === 'enforce' ? 'tag-down' : kind === 'off' ? 'tag-neutral' : 'tag-warn'), NEWS_MODES[mode][0]));
    }
    const nodes = [head];
    if (span) {
      const list = el('ul', 'news-banner-events');
      for (const e of span.events) {
        // The snapshot's summary carries no window per event (only the span's): then none is shown.
        const own = e.window && isNum(e.window.start) && isNum(e.window.end)
          ? ' (цонх ' + fmtClock(e.window.start) + EN_DASH + fmtClock(e.window.end) + ')'
          : '';
        list.appendChild(el('li', null, fmtStamp(e.scheduled_at, now) + ' · ' + String(e.name || e.id) + own));
      }
      nodes.push(list);
    }
    if (logs.length) {
      const log = el('ul', 'news-log-list');
      for (const row of logs) {
        log.appendChild(decisionNode(row, now));
      }
      nodes.push(el('div', 'news-banner-sub', 'Энэ цонхны шүүлтүүрийн бүртгэл:'), log);
    }
    host.replaceChildren.apply(host, nodes);
    show(host, true);
  }

  function newsStatusNodes(cal, now) {
    const nodes = [];
    const status = cal.status;
    const updated = isNum(cal.last_success_at)
      ? 'Шинэчилсэн: ' + fmtStamp(cal.last_success_at, now) + (isNum(now) ? ' (' + newsAgeText(now - cal.last_success_at) + ')' : '')
      : '';
    const nextAt = isNum(cal.next_refresh_at) && (!isNum(now) || cal.next_refresh_at > now) ? 'дараагийн шинэчлэл ' + fmtStamp(cal.next_refresh_at, now) : '';
    if (status === 'disabled') {
      nodes.push(el('div', 'empty', 'Календарь унтраалттай: сервер дээр календарийн эх үүсвэр сонгоогүй (TRADEPILOT_CALENDAR_PROVIDER=off). Мэдээний цонх тооцогдохгүй.'));
    } else if (status === 'loading') {
      nodes.push(el('div', 'empty', 'Сервер календарийг анх удаа татаж байна. Хариу ирэхэд энд гарна.'));
    } else if (status === 'error') {
      const box = el('div', 'news-state is-error');
      box.appendChild(icon('warn', 16, 2.4));
      box.appendChild(
        el('span', null, 'Календарийг татаж чадсангүй: ' + newsErrorText(cal.error) + '.' + (nextAt ? ' Сервер дахин оролдоно (' + nextAt + ').' : ' Сервер дахин оролдоно.'))
      );
      nodes.push(box);
    } else if (status === 'stale') {
      const box = el('div', 'news-state is-stale');
      box.appendChild(icon('clock', 16, 2.4));
      box.appendChild(
        el(
          'span',
          null,
          'Календарь хуучирсан' + (isNum(cal.last_success_at) && isNum(now) ? ': сүүлд ' + newsAgeText(now - cal.last_success_at) + ' шинэчилсэн' : '') +
            '. Доорх жагсаалт хуучин байж болно; сервер дахин оролдоно' + (nextAt ? ' (' + nextAt + ')' : '') + '.'
        )
      );
      nodes.push(box);
    } else if (status === 'ready') {
      nodes.push(el('div', 'news-state is-ready', [updated, nextAt].filter(Boolean).join(' · ')));
      if (cal.empty === true) {
        const cover = cal.coverage && isNum(cal.coverage.start) && isNum(cal.coverage.end)
          ? ' (' + fmtDay(cal.coverage.start) + EN_DASH + fmtDay(cal.coverage.end - 1) + ')'
          : '';
        nodes.push(el('div', 'empty', 'Календарь бэлэн, гэвч хамрах хугацаанд' + cover + ' үйл явдал алга.'));
      }
    } else {
      nodes.push(el('div', 'empty', 'Календарийн төлөв тодорхойгүй.'));
    }
    if (status === 'stale' && updated) {
      nodes.push(el('div', 'news-state', updated));
    }
    if (cal.error && typeof cal.error === 'object' && status !== 'error') {
      nodes.push(
        el('div', 'news-state is-note', 'Сүүлийн оролдлого амжилтгүй' + (isNum(cal.fetched_at) ? ' (' + fmtStamp(cal.fetched_at, now) + ')' : '') + ': ' + newsErrorText(cal.error) + '.')
      );
    }
    const bad = Array.isArray(cal.bad_rows) ? cal.bad_rows.filter(function (r) { return r && Number.isInteger(r.line); }) : [];
    if (bad.length) {
      nodes.push(
        el('div', 'news-state is-note', 'Уншиж чадаагүй ' + bad.length + ' мөрийг алгассан (мөр ' + bad.slice(0, 8).map(function (r) { return r.line; }).join(', ') + (bad.length > 8 ? ', …' : '') + ').')
      );
    }
    if (Number.isInteger(cal.max_requests_per_day) && Number.isInteger(cal.requests_today)) {
      nodes.push(el('div', 'news-state is-note', 'Өнөөдрийн хүсэлт: ' + cal.requests_today + ' / ' + cal.max_requests_per_day + ' (UTC өдөр).'));
    }
    return nodes;
  }

  /* Why an event opens no watch window, by the documented rule (the server decides; this only names the reason). */
  function noWindowWhy(e) {
    const why = [];
    if (e.impact !== 'high') {
      why.push('нөлөө өндөр биш');
    }
    if (e.currency !== 'USD') {
      why.push('USD биш');
    }
    if (e.time_precision !== 'exact') {
      why.push('цаг нь тодорхой биш');
    }
    if (['tentative', 'postponed', 'cancelled', 'removed'].indexOf(e.status) !== -1) {
      why.push(NEWS_STATUS_WORDS[e.status].toLowerCase());
    }
    return why;
  }

  /* One event as a table row: the release time, the event (a button that opens its dialog), the impact and currency,
     and the watch window in a column of its own. `i`: its place in panels.news.rows (data-i). */
  function newsRowNode(e, i, now) {
    const tr = el('tr', 'news-row');
    const past = isNum(now) && e.scheduled_at < now && !(opensWindow(e) && now < e.window.end);
    const inWindow = isNum(now) && opensWindow(e) && e.window.start <= now && now < e.window.end;
    tr.classList.toggle('is-past', past);
    tr.classList.toggle('is-window', inWindow);
    tr.classList.toggle('is-off', e.status === 'cancelled' || e.status === 'removed');
    tr.setAttribute('data-i', String(i));
    const time = cell('time news-time', e.time_precision === 'date' ? 'Өдөржин' : fmtClock(e.scheduled_at));
    const precision = pick(NEWS_PRECISION, e.time_precision);
    if (precision) {
      time.appendChild(el('span', 'news-sub', precision));
    }
    const main = cell('news-event', null);
    const head = el('div', 'news-head');
    const open = el('button', 'row-open news-name', String(e.name || e.id));
    open.type = 'button';
    open.title = 'Дэлгэрэнгүйг нээх';
    head.appendChild(open);
    const status = pick(NEWS_STATUS_TAGS, e.status);
    if (status) {
      head.appendChild(el('span', 'tag ' + status[1], status[0]));
    }
    main.appendChild(head);
    const values = [['Бодит', e.actual], ['Таамаг', e.forecast], ['Өмнөх', e.previous]]
      .map(function (pair) { const text = fmtNewsValue(pair[1]); return text === null ? null : pair[0] + ': ' + text; })
      .filter(Boolean);
    const meta = el('div', 'news-meta');
    if (values.length) {
      meta.appendChild(el('span', 'news-values', values.join(' · ')));
    }
    if (isNum(e.previous_scheduled_at) && e.previous_scheduled_at !== e.scheduled_at) {
      meta.appendChild(
        el('span', 'news-moved', 'Цаг өөрчлөгдсөн: ' + fmtStamp(e.previous_scheduled_at, now) + ' → ' + fmtStamp(e.scheduled_at, now) + (Number.isInteger(e.revision) ? ' (засвар ' + e.revision + ')' : ''))
      );
    } else if (Number.isInteger(e.revision) && e.revision > 1) {
      meta.appendChild(el('span', 'news-moved', 'Засвар ' + e.revision + ': төлөв эсвэл ангилал өөрчлөгдсөн'));
    }
    if (meta.childNodes ? meta.childNodes.length : meta.children.length) {
      main.appendChild(meta);
    }
    const impact = cell('news-impact-cell', null);
    const impactLine = el('span', 'news-impact');
    impactLine.append(impactDot(e.impact), el('span', 'news-cur', typeof e.currency === 'string' && e.currency ? e.currency : DASH));
    impact.appendChild(impactLine);
    const span = cell('time news-window', null);
    if (opensWindow(e)) {
      span.appendChild(el('span', null, fmtClock(e.window.start) + EN_DASH + fmtClock(e.window.end)));
      if (inWindow) {
        span.appendChild(el('span', 'tag tag-down', 'идэвхтэй'));
      }
    } else {
      span.appendChild(el('span', 'dim', 'Цонх нээхгүй'));
    }
    tr.append(time, main, impact, span);
    return tr;
  }

  /* The calendar's events as one table, a row group per day of the display zone. */
  function newsTableNode(list, now) {
    const table = el('table', 'table news-table');
    const thead = el('thead');
    const hr = el('tr');
    for (const head of NEWS_HEADS) {
      const th = el('th', null, head[0]);
      th.scope = 'col';
      th.title = head[1];
      hr.appendChild(th);
    }
    thead.appendChild(hr);
    table.appendChild(thead);
    let body = null;
    let day = null;
    list.forEach(function (e, i) {
      const index = dayIndex(e.scheduled_at);
      if (index !== day || body === null) {
        day = index;
        body = el('tbody');
        const tr = el('tr', 'news-day-row');
        const th = el('th', 'news-day', dayTitle(e.scheduled_at, now));
        th.colSpan = NEWS_HEADS.length;
        th.scope = 'rowgroup';
        tr.appendChild(th);
        body.appendChild(tr);
        table.appendChild(body);
      }
      body.appendChild(newsRowNode(e, i, now));
    });
    return table;
  }

  /*
   * The event dialog's content, textContent only: the release time with its precision, the watch window (or why there
   * is none) and the mode, each apart; impact, currency, status, the revision and the moved time, the numbers the
   * server gives (actual / forecast / previous), the sources that agree on the time (official provider) and the
   * source link (https on the allow-list only).
   */
  function newsDetailNodes(e, cal, now) {
    const chips = el('div', 'dialog-chips');
    const impact = pick(NEWS_IMPACT, e.impact);
    chips.appendChild(el('span', 'tag ' + (e.impact === 'high' ? 'tag-down' : e.impact === 'medium' ? 'tag-warn' : 'tag-neutral'), impact ? impact[0] : 'Нөлөө тодорхойгүй'));
    const currency = typeof e.currency === 'string' && e.currency ? e.currency : null;
    chips.appendChild(el('span', 'tag tag-neutral', currency || 'Валют тодорхойгүй'));
    const badge = cal ? pick(NEWS_MODE_BADGES, cal.filter_mode) : null;
    if (badge) {
      chips.appendChild(el('span', 'tag ' + badge[1], badge[0]));
    }
    const list = el('dl', 'detail-list');
    const precision = pick(NEWS_PRECISION_WORDS, e.time_precision);
    detailItem(
      list,
      'Мэдээ гарах цаг',
      (e.time_precision === 'date' ? fmtDay(e.scheduled_at) + ' (өдөржин)' : fmtDateTime(e.scheduled_at)) + ' (' + tzText() + ')' +
        (precision ? ' · ' + precision : '')
    );
    if (opensWindow(e)) {
      const active = isNum(now) && e.window.start <= now && now < e.window.end;
      detailItem(
        list,
        'Ажиглах цонх',
        fmtDateTime(e.window.start) + ' ' + EN_DASH + ' ' + fmtClock(e.window.end) + ' (' + tzText() + ')' + (active ? ' · одоо идэвхтэй' : '')
      );
    } else {
      const why = noWindowWhy(e);
      detailItem(list, 'Ажиглах цонх', 'Цонх нээхгүй' + (why.length ? ' (' + why.join(', ') + ')' : ''));
    }
    const mode = cal ? pick(NEWS_MODES, cal.filter_mode) : null;
    detailItem(list, 'Шүүлтүүрийн горим', mode ? mode[1] : 'Тодорхойгүй');
    detailItem(list, 'Нөлөө', impact ? impact[0] : DASH);
    detailItem(list, 'Валют', currency || DASH);
    detailItem(list, 'Төлөв', pick(NEWS_STATUS_WORDS, e.status) || 'Тодорхойгүй');
    const revision = [];
    if (Number.isInteger(e.revision)) {
      revision.push('засвар ' + e.revision);
    }
    if (isNum(e.previous_scheduled_at) && e.previous_scheduled_at !== e.scheduled_at) {
      revision.push('цаг өөрчлөгдсөн: ' + fmtStamp(e.previous_scheduled_at, now) + ' → ' + fmtStamp(e.scheduled_at, now));
    }
    if (isNum(e.observed_at)) {
      revision.push('энэ засварыг ' + fmtStamp(e.observed_at, now) + '-д анх харсан');
    }
    detailItem(list, 'Засвар', revision.length ? revision.join(' · ') : DASH);
    const values = [['Бодит', e.actual], ['Таамаг', e.forecast], ['Өмнөх', e.previous]]
      .map(function (pair) { const text = fmtNewsValue(pair[1]); return text === null ? null : pair[0] + ': ' + text; })
      .filter(Boolean);
    detailItem(list, 'Тоо', values.length ? values.join(' · ') : 'Сервер өгөөгүй');
    if (cal && cal.provider === 'official' && typeof e.provider_revision === 'string' && e.provider_revision) {
      detailItem(list, 'Цагийг өгсөн эх сурвалж', e.provider_revision.slice(0, 120));
    }
    const link = newsLink(e.source_url);
    if (link) {
      const a = el('a', 'news-link', link.hostname.replace(/^www\./, ''));
      a.href = link.href;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      detailItem(list, 'Эх сурвалж', a);
    } else {
      detailItem(list, 'Эх сурвалж', 'Холбоос алга');
    }
    return [
      chips,
      list,
      el('p', 'panel-note', 'Мэдээний цонх дохиог зөвхөн хэрэгжүүлэх горимд (enforce) хаана; ажиглалтын горимд (shadow) зөвхөн тэмдэглэнэ. Календарь бол зөвлөгөө биш.'),
    ];
  }

  // The event dialog: the event shown, the node that opened it (the focus goes back there), whether it should not, the
  // screen it was opened on (the calendar's table, or the «Дараагийн мэдээ» tile on «Шууд самбар») and what it shows.
  const newsDialog = { event: null, opener: null, noReturn: false, screen: null, viewKey: null };

  /*
   * The dialog's title and body, rebuilt only when what they say changes: the event (a new revision), the calendar's
   * mode and provider, the display zone, the day its times are written against and whether its window is open now.
   * renderNews runs every second and passes once a minute; rebuilding the body then would move a screen reader back to
   * its start and drop the keyboard from the source link.
   */
  function renderNewsDialog() {
    const event = newsDialog.event;
    if (!event) {
      return;
    }
    const cal = panels.news.data && panels.news.data.calendar;
    const now = newsNow();
    const w = event.window;
    const active = isNum(now) && w && isNum(w.start) && isNum(w.end) && w.start <= now && now < w.end;
    const key = JSON.stringify([
      event, cal ? [cal.filter_mode, cal.provider] : null, state.offset, isNum(now) ? dayIndex(now) : '', active,
    ]);
    if (key === newsDialog.viewKey) {
      return;
    }
    newsDialog.viewKey = key;
    setText($('news-dialog-title'), String(event.name || event.id));
    const body = $('news-dialog-body');
    if (body) {
      body.replaceChildren.apply(body, newsDetailNodes(event, cal, now));
    }
  }

  function openNewsDialog(event, opener) {
    const dialog = $('news-dialog');
    if (!dialog || !event) {
      return;
    }
    newsDialog.event = event;
    newsDialog.opener = opener || null;
    newsDialog.noReturn = false;
    newsDialog.screen = screens.current;
    newsDialog.viewKey = null; // drawn afresh for the event picked
    renderNewsDialog();
    if (!dialog.open) {
      if (typeof dialog.showModal === 'function') {
        dialog.showModal();
      } else {
        dialog.setAttribute('open', '');
      }
    }
    focusNode($('news-dialog-title'));
  }

  function closeNewsDialog(noReturn) {
    const dialog = $('news-dialog');
    if (!dialog || !dialog.open) {
      return;
    }
    newsDialog.noReturn = Boolean(noReturn);
    if (typeof dialog.close === 'function') {
      dialog.close(); // its 'close' event: onNewsDialogClose
    } else {
      dialog.removeAttribute('open');
      onNewsDialogClose();
    }
  }

  /* Closed (Esc, «Хаах», a click beside it): the focus goes back to the button that opened it (the event's name, or
     the tile's «Дэлгэрэнгүй»), or the same event's row when the table was drawn again meanwhile. */
  function onNewsDialogClose() {
    const screen = newsDialog.screen;
    const back = !newsDialog.noReturn && screen !== null && screenShown(screen);
    const opener = newsDialog.opener;
    const id = newsDialog.event ? newsDialog.event.id : null;
    newsDialog.event = null;
    newsDialog.opener = null;
    newsDialog.noReturn = false;
    newsDialog.screen = null;
    newsDialog.viewKey = null;
    if (!back) {
      return;
    }
    let target = opener && opener.isConnected && !opener.hidden ? opener : null;
    if (!target && screen === 'live') {
      const more = $('news-tile-more');
      target = more && !more.hidden ? more : document.querySelector('#news-tile .card-link');
    }
    if (!target && id !== null) {
      const rows = panels.news.rows || [];
      for (const tr of $('news-list').querySelectorAll('tr[data-i]')) {
        const e = rows[Number(tr.getAttribute('data-i'))];
        if (e && e.id === id) {
          target = tr.querySelector('.row-open');
          break;
        }
      }
    }
    focusNode(target || $('news-list'));
  }

  function onNewsRowPick(event) {
    const target = event.target && event.target.closest ? event.target.closest('tr[data-i]') : null;
    if (!target) {
      return;
    }
    const e = panels.news.rows ? panels.news.rows[Number(target.getAttribute('data-i'))] : null;
    if (e) {
      openNewsDialog(e, target.querySelector('.row-open') || target);
    }
  }

  /* The calendar card: drawn when the answer, the error, the filter, the zone or the minute changes. */
  function renderNews() {
    const news = panels.news;
    const now = newsNow();
    const minute = isNum(now) ? Math.floor(now / 60) : null;
    const key = JSON.stringify([news.version, news.error, state.offset, news.all, minute]);
    if (key === news.viewKey) {
      return;
    }
    news.viewKey = key;
    const data = news.data;
    const cal = data && data.calendar;
    setText($('news-zone'), zoneName() + ', ' + tzText());
    const provider = cal && pick(NEWS_PROVIDERS, cal.provider);
    setText($('news-provider'), provider || '');
    show($('news-provider'), Boolean(provider));
    const sources = newsSourcesLine(cal);
    const sourcesNode = $('news-sources');
    setText(sourcesNode, sources ? sources.text : '');
    if (sourcesNode) {
      sourcesNode.title = sources ? sources.title : '';
    }
    show(sourcesNode, Boolean(sources));
    show($('news-test'), Boolean(cal && cal.provider === 'csv'));
    // The mode on its own badge (from the API), apart from each event's release time and watch window.
    const badge = cal ? pick(NEWS_MODE_BADGES, cal.filter_mode) : null;
    const badgeNode = $('news-mode-badge');
    if (badgeNode) {
      setText(badgeNode, badge ? badge[0] : '');
      badgeNode.className = 'tag ' + (badge ? badge[1] : 'tag-neutral');
      show(badgeNode, Boolean(badge));
    }
    const modeHost = $('news-mode');
    if (cal && pick(NEWS_MODES, cal.filter_mode)) {
      const mode = NEWS_MODES[cal.filter_mode];
      const line = el('div', 'news-mode-line is-' + cal.filter_mode);
      line.append(el('strong', null, mode[0]), el('span', null, ' ' + mode[1]));
      const parts = [line];
      if (cal.filter_mode === 'enforce' && pick(NEWS_POLICIES, cal.unavailable_policy)) {
        parts.push(el('div', 'news-mode-line', NEWS_POLICIES[cal.unavailable_policy]));
      }
      modeHost.replaceChildren.apply(modeHost, parts);
    } else {
      modeHost.replaceChildren();
    }
    const statusHost = $('news-status');
    const listHost = $('news-list');
    const logHost = $('news-log');
    const top = [];
    // A failed request is never «no news»: with an earlier answer «Хуучирсан · сүүлд амжилттай HH:MM» over it,
    // without one the error line; both with «Дахин оролдох».
    if (news.error) {
      top.push(cal ? staleNode(news, 'Мэдээний календарийг шинэчилж чадсангүй, доорх нь өмнөх хариу.') : panelErrorNode(news, 'Мэдээний календарийг авч чадсангүй.'));
    }
    if (!cal) {
      if (!news.error) {
        top.push(el('div', 'empty', 'Ачаалж байна'));
      }
      statusHost.replaceChildren.apply(statusHost, top);
      listHost.replaceChildren();
      news.rows = null;
      show(listHost, false);
      show($('news-filters'), false);
      setText($('news-hidden'), '');
      logHost.replaceChildren(el('div', 'empty', news.error ? 'Бүртгэлийг авч чадсангүй.' : 'Ачаалж байна'));
      return;
    }
    statusHost.replaceChildren.apply(statusHost, top.concat(newsStatusNodes(cal, now)));
    // The events of today and the next days (the display zone), USD only unless «Бүх валют».
    const today = isNum(now) ? dayIndex(now) : null;
    const all = newsEvents(cal).filter(function (e) { return today === null || dayIndex(e.scheduled_at) >= today; });
    const shown = news.all ? all : all.filter(function (e) { return e.currency === 'USD'; });
    const hidden = all.length - shown.length;
    setText($('news-hidden'), hidden > 0 ? 'USD бус ' + hidden + ' үйл явдал нуугдсан.' : '');
    const drawn = shown.slice(0, NEWS_ROWS_SHOWN);
    news.rows = drawn; // a row's data-i points here (onNewsRowPick)
    const rows = [];
    if (drawn.length) {
      rows.push(newsTableNode(drawn, now));
    }
    if (shown.length > NEWS_ROWS_SHOWN) {
      rows.push(el('div', 'panel-note', 'Эхний ' + NEWS_ROWS_SHOWN + ' үйл явдлыг харууллаа (нийт ' + shown.length + ').'));
    }
    if (!rows.length && (cal.status === 'ready' || cal.status === 'stale') && cal.empty !== true) {
      // A successful answer without events from today on: «Хоосон» is said only here.
      rows.push(el('div', 'empty', news.all ? 'Хоосон: өнөөдрөөс хойш үйл явдал алга.' : 'Хоосон: өнөөдрөөс хойш USD үйл явдал алга.'));
    }
    listHost.replaceChildren.apply(listHost, rows);
    listHost.classList.toggle('is-stale', cal.status === 'stale' || Boolean(news.error));
    show(listHost, rows.length > 0);
    if (newsDialog.event) {
      // The dialog shows the newest revision of its event (the id stays across revisions).
      const id = newsDialog.event.id;
      const fresh = newsEvents(cal).filter(function (e) { return e.id === id; })[0];
      if (fresh) {
        newsDialog.event = fresh;
      }
      safe(renderNewsDialog);
    }
    show($('news-filters'), rows.length > 0 || hidden > 0); // nothing to filter while the calendar is off or failed
    // The news filter's recent decisions (its audit log).
    if (data.decisions === null) {
      logHost.replaceChildren(el('div', 'empty', 'Шүүлтүүрийн бүртгэлийн файлыг одоо уншиж чадсангүй.'));
    } else {
      const decisions = newsDecisions(data).slice(0, NEWS_LOG_SHOWN);
      if (!decisions.length) {
        logHost.replaceChildren(el('div', 'empty', 'Мэдээний цонхонд таарсан дохио одоогоор бүртгэгдээгүй.'));
      } else {
        const list = el('ul', 'news-log-list');
        for (const row of decisions) {
          list.appendChild(decisionNode(row, now));
        }
        logHost.replaceChildren(list);
      }
    }
  }

  // The AI digest (Phase 8): states, the gold bias and the reasons of a grade, in words.
  const DIGEST_STATUS_WORDS = {
    disabled: 'унтраалттай',
    ready: 'бэлэн',
    stale: 'энэ цагийнх гараагүй',
    error: 'алдаатай',
    no_evidence: 'уншиж дүгнэх мэдээ алга',
  };
  // The digest's view of gold: [words, tag class, what it means for a signal's grade].
  const DIGEST_BIAS = {
    bullish: ['Алтанд эерэг', 'tag-up', 'Мэдээ алтны үнэ өсөх тал руу: BUY дохио A, SELL дохио C зэрэглэл авна.'],
    bearish: ['Алтанд сөрөг', 'tag-down', 'Мэдээ алтны үнэ буурах тал руу: SELL дохио A, BUY дохио C зэрэглэл авна.'],
    neutral: ['Алтанд саармаг', 'tag-neutral', 'Мэдээ нэг тал руу хазайгаагүй: бүх дохио B зэрэглэл авна.'],
  };
  // The status line of the digest card, in plain words (the reason comes after it where there is one).
  const DIGEST_HEADLINES = {
    ready: ['AI нэгтгэл бэлэн', 'tag-info'],
    stale: ['Өмнөх цагийн AI нэгтгэл', 'tag-warn'],
    error: ['AI нэгтгэл алдаатай', 'tag-down'],
    no_evidence: ['Уншиж дүгнэх мэдээ алга', 'tag-neutral'],
    disabled: ['AI нэгтгэл унтраалттай', 'tag-neutral'],
  };
  // Why the digest is off, said after «AI нэгтгэл унтраалттай».
  const DIGEST_OFF_WHY = { no_key: 'түлхүүр тохируулаагүй', off: 'тохиргоонд асаагаагүй' };
  const DIGEST_NOTE = 'AI зөвхөн зэрэглэл өгнө: дохионы чиглэл, түвшинг өөрчлөхгүй.';
  // Links in the digest's sources: https on these hosts only (the agencies the headlines come from and the calendar).
  const DIGEST_LINK_HOSTS = ['federalreserve.gov', 'bls.gov', 'bea.gov', 'tradingeconomics.com'];
  const GRADE_LETTERS = ['A', 'B', 'C']; // a grade the server sent; anything else is shown as a dash
  // A stored grade's reason in plain words (core/grade.py); the tooltip reads «<letter>: <words>».
  const GRADE_REASONS = {
    agrees: 'мэдээ дохиотой нэг чиглэлтэй',
    against: 'мэдээ дохионы эсрэг',
    neutral: 'мэдээ саармаг',
    no_digest: 'AI нэгтгэл байхгүй',
    disabled: 'AI нэгтгэл унтраалттай байсан',
    expired: 'хугацаа нь дууссан',
    no_evidence: 'уншиж дүгнэх мэдээ байгаагүй',
    error: 'AI нэгтгэл алдаатай байсан',
    bad_sources: 'AI оролтод байгаагүй эх сурвалж нэрлэсэн тул нэгтгэлийг хүлээж аваагүй',
    before_phase8: 'зэрэглэл эхлэхээс өмнөх',
  };
  const GRADE_LEGACY = 'before_phase8';
  // The AI service the server uses (digest.provider), by name; anything else is «AI загвар».
  const DIGEST_PROVIDERS = { openai: 'OpenAI', gemini: 'Gemini' };
  // Why a slot has no digest (digest.error_reason), in words; the server's codes are never shown raw.
  // The service's own failures (DIGEST_SERVICE_ERRORS) start with its name.
  const DIGEST_ERRORS = {
    off: 'Сервер дээр AI нэгтгэл унтраалттай (TRADEPILOT_DIGEST_ENABLED=false, анхдагч).',
    no_key: 'AI загварын API түлхүүр тохируулаагүй тул хүсэлт илгээхгүй.',
    no_store: 'Нэгтгэлийн файл тохируулаагүй.',
    store_unavailable: 'Нэгтгэлийн файлыг одоо уншиж чадсангүй.',
    not_generated_yet: 'AI нэгтгэл хараахан гараагүй.',
    expired: 'Сүүлийн нэгтгэлийн хугацаа дууссан.',
    no_evidence: 'Сүүлийн 72 цагт албан ёсны шинэ мэдээ, гарсан тоо байгаагүй тул AI-аас асуугаагүй.',
    bad_schema: 'Хариуны бүтцийн тодорхойлолт AI загварт тохирохгүй байна (серверийн алдаа).',
    bad_sources: 'AI оролтод байгаагүй эх сурвалж нэрлэсэн тул хүлээж аваагүй.',
    bad_language: 'Хураангуй монголоор биш байсан тул хүлээж аваагүй.',
    bad_enum: 'Чиглэлийн утга буруу байсан тул хүлээж аваагүй.',
    bad_type: 'Хариуны талбар буруу төрөлтэй байсан тул хүлээж аваагүй.',
    too_long: 'Хариу хэт урт байсан тул хүлээж аваагүй.',
    daily_cap: 'Өдрийн хүсэлтийн дээд хязгаарт хүрсэн.',
    interrupted: 'Сервер нэгтгэл хийж байхдаа зогссон.',
    input_unavailable: 'Мэдээний оролтыг уншиж чадсангүй.',
    internal: 'Серверийн дотоод алдаа.',
    too_large: 'Хариу хэт том байсан.',
  };
  // Said after the service's name: «OpenAI хугацаандаа хариулаагүй.»
  const DIGEST_SERVICE_ERRORS = {
    http_429: ' хэт олон хүсэлт гэж татгалзсан (429).',
    throttled: ' хэт олон хүсэлт гэж түр татгалзсан (429). Дараагийн цагт дахин оролдоно.',
    quota: ' дансны кредит эсвэл зарцуулалтын хязгаар дууссан (429). Төлбөрийн тохиргоогоо шалгана уу.',
    unauthorized: ' API түлхүүрийг хүлээж аваагүй (401). Түлхүүрээ шалгана уу.',
    forbidden: ' хандалтыг хориглосон (403).',
    bad_request: ' хүсэлтийг буруу гэж үзсэн (400).',
    timeout: ' хугацаандаа хариулаагүй.',
    network: ' руу холбогдож чадсангүй.',
    malformed: ' буруу бүтэцтэй хариу өгсөн.',
    blocked: ' хүсэлтийг хаасан.',
    refusal: ' хариулахаас татгалзсан.',
    not_completed: ' хариугаа дуусгаагүй.',
    // Stopped by the service's filter, not cut off for length or time (OpenAI's content_filter, Gemini's SAFETY).
    incomplete_content_filter: ' хариуг агуулгын шүүлтүүрээр зогсоосон.',
    finish_safety: ' хариуг агуулгын шүүлтүүрээр зогсоосон.',
  };

  /* The service's name for the texts: «OpenAI», «Gemini», else «AI загвар». */
  function digestProviderName(provider) {
    return pick(DIGEST_PROVIDERS, provider) || 'AI загвар';
  }

  /* «Загвар: gpt-6-luna (OpenAI)»: the model of the slot shown and the service that made it (digest.provider);
     no brackets when the server could not tell the service. null when there is no model to show. */
  function digestModelLine(d) {
    if (typeof d.model !== 'string' || !d.model || d.status === 'disabled') {
      return null;
    }
    const service = pick(DIGEST_PROVIDERS, d.provider);
    return 'Загвар: ' + d.model + (service ? ' (' + service + ')' : '');
  }

  function digestErrorWords(reason, provider) {
    if (typeof reason !== 'string' || !reason) {
      return null;
    }
    const known = pick(DIGEST_ERRORS, reason);
    if (known) {
      return known;
    }
    const who = digestProviderName(provider);
    const service = pick(DIGEST_SERVICE_ERRORS, reason);
    if (service) {
      return who + service;
    }
    if (/^http_5[0-9][0-9]$/.test(reason)) {
      return who + ' үйлчилгээний алдаа (' + reason.slice(5) + ').';
    }
    if (/^http_[0-9]{3}$/.test(reason)) {
      return who + ' хүсэлтийг хүлээж аваагүй (' + reason.slice(5) + ').';
    }
    if (/^(finish|incomplete)(_[a-z_]{1,30})?$/.test(reason)) {
      return who + ' хариугаа дуусгаж амжаагүй (дутуу тасарсан).';
    }
    if (/^failed(_[a-z_]{1,40})?$/.test(reason)) {
      return who + ' хариу үүсгэж чадсангүй.';
    }
    return 'Тодорхойгүй алдаа.';
  }

  function gradeLetter(row) {
    return row && typeof row.grade === 'string' && GRADE_LETTERS.indexOf(row.grade) !== -1 ? row.grade : null;
  }

  function isLegacyGrade(row) {
    return Boolean(row) && row.grade_reason === GRADE_LEGACY;
  }

  /* «B: AI нэгтгэл байхгүй»: the stored letter and its stored reason in words ('' when the server gave neither). */
  function gradeTitle(row) {
    const letter = gradeLetter(row);
    if (!letter) {
      return '';
    }
    const words = pick(GRADE_REASONS, row.grade_reason);
    return letter + ': ' + (words || 'шалтгаан тодорхойгүй');
  }

  /* The card's chip: the grade the server fixed when it decided the signal, with its reason. */
  function gradeChip(card) {
    const letter = gradeLetter(card);
    const title = gradeTitle(card);
    const chip = chipNode((letter || DASH) + ' зэрэглэл', '', null, title ? title + ' (дохио шийдэгдэх үед тогтоосон, өөрчлөгдөхгүй)' : '');
    chip.classList.add('grade-chip');
    if (letter) {
      chip.setAttribute('data-grade', letter);
    }
    return chip;
  }

  /* A table cell with the stored grade; a row from before Phase 8 says so in words. */
  function gradeCell(row) {
    const letter = gradeLetter(row);
    const node = cell('grade-cell', null);
    const mark = el('span', 'grade-mark', letter || DASH);
    if (letter) {
      mark.setAttribute('data-grade', letter);
    }
    node.appendChild(mark);
    if (isLegacyGrade(row)) {
      node.appendChild(el('span', 'grade-legacy', 'зэрэглэл эхлэхээс өмнөх'));
    }
    const title = gradeTitle(row);
    if (title) {
      node.title = title; // read as the cell's description; the letter stays its text
    }
    return node;
  }

  function digestList(title, lines) {
    const items = Array.isArray(lines) ? lines.filter(function (line) { return typeof line === 'string' && line; }) : [];
    if (!items.length) {
      return null;
    }
    const box = el('div', 'digest-part');
    box.appendChild(el('div', 'label', title));
    const list = el('ul', 'digest-list');
    for (const line of items) {
      list.appendChild(el('li', null, line));
    }
    box.appendChild(list);
    return box;
  }

  function digestSources(sources, now) {
    const rows = Array.isArray(sources) ? sources.filter(function (s) { return s && typeof s === 'object' && typeof s.title === 'string' && s.title; }) : [];
    if (!rows.length) {
      return null;
    }
    const box = el('div', 'digest-part');
    box.appendChild(el('div', 'label', 'Эх сурвалж'));
    const list = el('ul', 'digest-list');
    for (const s of rows) {
      const li = el('li');
      const link = newsLink(s.link, DIGEST_LINK_HOSTS);
      const when = isNum(s.published_at) ? ' · ' + fmtStamp(s.published_at, now) : '';
      if (link) {
        const a = el('a', 'news-link', s.title);
        a.href = link.href;
        a.target = '_blank';
        a.rel = 'noopener noreferrer';
        li.appendChild(a);
        li.appendChild(el('span', 'tone-muted', when));
      } else {
        li.textContent = s.title + when;
      }
      list.appendChild(li);
    }
    box.appendChild(list);
    return box;
  }

  /* The card's status line: [words, tag class], with the reason where the status needs one. */
  function digestHeadline(d, content) {
    const base = pick(DIGEST_HEADLINES, d.status);
    if (d.status === 'disabled') {
      const why = pick(DIGEST_OFF_WHY, d.error_reason);
      return [base[0] + (why ? ' (' + why + ')' : ''), base[1]];
    }
    if (d.status === 'stale' && !content) {
      return d.error_reason === 'expired' ? ['AI нэгтгэлийн хугацаа дууссан', 'tag-warn'] : ['AI нэгтгэл хараахан гараагүй', 'tag-neutral'];
    }
    return base;
  }

  function digestNode(d, now) {
    const box = el('div', 'digest');
    const bias = pick(DIGEST_BIAS, d.gold_bias);
    const content = Boolean((d.status === 'ready' || d.status === 'stale') && bias);
    const line = digestHeadline(d, content);
    const head = el('div', 'digest-head');
    head.appendChild(el('span', 'tag ' + line[1], line[0]));
    if (content) {
      const chip = el('span', 'tag digest-bias ' + bias[1], bias[0]);
      chip.title = bias[2];
      head.appendChild(chip);
    }
    box.appendChild(head);
    if (d.status === 'disabled') {
      box.appendChild(el('div', 'empty', digestErrorWords(d.error_reason, d.error_provider) || 'AI нэгтгэл унтраалттай.'));
      box.appendChild(el('div', 'small tone-muted', 'Шинэ дохио бүр B зэрэглэлтэй гарна (B: AI нэгтгэл унтраалттай). Дохио өөрөө өөрчлөгдөхгүй.'));
    } else if (content) {
      if (typeof d.summary_mn === 'string' && d.summary_mn) {
        box.appendChild(el('p', 'digest-summary', d.summary_mn));
      }
      for (const part of [digestList('Шалтгаан', d.reasons), digestList('Эрсдэл', d.risks), digestSources(d.sources, now)]) {
        if (part) {
          box.appendChild(part);
        }
      }
      if (d.status === 'stale') {
        const why = digestErrorWords(d.error_reason, d.error_provider);
        box.appendChild(
          el('div', 'small tone-warn', 'Энэ цагийн нэгтгэл ' + (why ? 'гараагүй: ' + why : 'хараахан гараагүй.') + ' Өмнөх цагийнх хүчинтэй хэвээр.')
        );
      }
    } else {
      const why = d.status === 'error' ? 'Шалтгаан: ' + (digestErrorWords(d.error_reason, d.error_provider) || 'тодорхойгүй.') : digestErrorWords(d.error_reason, d.error_provider) || 'Энэ цагийн AI нэгтгэл алга.';
      box.appendChild(el('div', 'empty', why));
      box.appendChild(el('div', 'small tone-muted', 'Одоо гарах дохио B зэрэглэл авна; дохио өөрөө өөрчлөгдөхгүй.'));
    }
    const meta = [];
    if (content) {
      // The digest in force: when it was made, until when it counts, and the news it read.
      if (isNum(d.generated_at)) {
        meta.push('Гарсан: ' + fmtStamp(d.generated_at, now));
      }
      if (isNum(d.expires_at)) {
        meta.push('Хүчинтэй: ' + fmtStamp(d.expires_at, now) + ' хүртэл');
      }
      if (isNum(d.input_cutoff)) {
        meta.push('Мэдээ: ' + fmtStamp(d.input_cutoff, now) + '-аас өмнөх');
      }
    } else if (d.status === 'stale') {
      // An old digest that no longer counts.
      if (isNum(d.generated_at)) {
        meta.push('Сүүлийн нэгтгэл гарсан: ' + fmtStamp(d.generated_at, now));
      }
      if (isNum(d.expires_at)) {
        meta.push(fmtStamp(d.expires_at, now) + ' хүртэл хүчинтэй байсан');
      }
    } else if (isNum(d.generated_at)) {
      meta.push('Оролдсон: ' + fmtStamp(d.generated_at, now)); // error / no_evidence: when the slot was tried
    }
    const modelLine = digestModelLine(d);
    if (modelLine) {
      meta.push(modelLine);
    }
    if (isNum(d.next_slot_at) && !content) {
      meta.push('Дараагийн оролдлого: ' + fmtStamp(d.next_slot_at, now));
    }
    if (meta.length) {
      box.appendChild(el('div', 'small tone-muted digest-meta', meta.join(' · ') + ' (' + tzText() + ')'));
    }
    box.appendChild(el('div', 'digest-note', DIGEST_NOTE));
    return box;
  }

  /*
   * The digest card (Phase 8): the server's digest block of GET /api/news, drawn as it is. The page
   * never makes a grade: every grade shown on the page is the one the server fixed for the signal.
   * Server strings go through textContent; a source link opens only https on NEWS_LINK_HOSTS.
   */
  function renderDigest() {
    const news = panels.news;
    const host = $('digest-body');
    const digest = news.data && news.data.digest && typeof news.data.digest === 'object' ? news.data.digest : null;
    let node;
    if (!news.data) {
      node = news.error ? panelErrorNode(news, 'AI нэгтгэлийн төлөвийг авч чадсангүй.') : el('div', 'empty', 'Ачаалж байна');
    } else if (!digest || typeof digest.status !== 'string' || !pick(DIGEST_STATUS_WORDS, digest.status)) {
      node = el('div', 'empty', 'AI нэгтгэлийн төлөвийг тодорхойлж чадсангүй.');
    } else {
      node = digestNode(digest, newsNow());
    }
    const nodes = [node];
    if (news.data && news.error) {
      nodes.unshift(staleNode(news, 'AI нэгтгэлийн төлөвийг шинэчилж чадсангүй, доорх нь өмнөх хариу.'));
    }
    const key = JSON.stringify([digest || null, Boolean(news.data), news.error, news.okServer, state.offset]);
    if (key !== news.digestKey) {
      news.digestKey = key;
      host.replaceChildren.apply(host, nodes);
      setText($('digest-state'), digestStateWords(digest, news));
    }
  }

  /* The digest fold's summary: its state in a few words, read without opening it. */
  function digestStateWords(digest, news) {
    if (!news.data) {
      return news.error ? 'авч чадсангүй' : 'ачаалж байна';
    }
    if (!digest || typeof digest.status !== 'string' || !pick(DIGEST_STATUS_WORDS, digest.status)) {
      return 'төлөв тодорхойгүй';
    }
    const bias = pick(DIGEST_BIAS, digest.gold_bias);
    const content = Boolean((digest.status === 'ready' || digest.status === 'stale') && bias);
    const words = digestHeadline(digest, content)[0] + (content ? ' · ' + bias[0] : '');
    return news.error ? 'Хуучирсан · ' + words : words;
  }

  /* Every second (the watchdog): the countdowns, the banner by the clock, the card each minute. */
  function renderNewsClock() {
    const now = newsNow();
    safe(function () {
      renderNewsTile(now);
    });
    safe(function () {
      renderNewsBanner(now);
    });
    safe(renderNews);
  }

  function renderNewsAll() {
    panels.news.version += 1;
    safe(renderNews);
    safe(renderDigest);
    renderNewsClock();
  }

  function renderNewsFilter() {
    for (const button of $('news-currency').querySelectorAll('[data-currency]')) {
      button.setAttribute('aria-pressed', (button.getAttribute('data-currency') === 'all') === panels.news.all ? 'true' : 'false');
    }
  }

  /* The snapshot's news summary: when it changes (a window, the next event, the calendar state), ask now. */
  function newsSnapKey() {
    const summary = state.snap && state.snap.news;
    if (!summary || typeof summary !== 'object') {
      return '';
    }
    const active = summary.active_window;
    const next = summary.next_event;
    return JSON.stringify([
      summary.mode, summary.unavailable_policy, summary.calendar, summary.provider, summary.unavailable,
      active && [active.start, active.end], next && [next.id, next.scheduled_at],
    ]);
  }

  // ----- full screen: the chart block (the Fullscreen API, or the window when it is refused)

  // mode: null | 'api' | 'window'. ask: the number of the latest full-screen request; wanted: the user
  // still wants full screen (false once they left it), so a late answer to a request never acts alone.
  const fs = { mode: null, held: null, heldUntil: 0, askTimer: null, ask: 0, wanted: false, studiesOpen: false };
  const FS_FONT = 13; // the chart's font in full screen (11 otherwise): axes and TP / SL labels
  const FS_ASK_MS = 1500; // a full-screen request without an answer this long: the window mode

  function fullscreenElement() {
    return document.fullscreenElement || document.webkitFullscreenElement || null;
  }

  /* Keep what is in view across the change of size: the logical range, applied again after the resize. */
  function holdView() {
    if (!chart.api) {
      return;
    }
    const range = chart.api.timeScale().getVisibleLogicalRange();
    if (range && isNum(range.from) && isNum(range.to) && range.to > range.from) {
      fs.held = { from: range.from, to: range.to };
      fs.heldUntil = Date.now() + 1000;
    }
  }

  function applyHeldView() {
    if (!fs.held || !chart.api) {
      return;
    }
    if (Date.now() > fs.heldUntil) {
      fs.held = null;
      return;
    }
    chart.api.timeScale().setVisibleLogicalRange({ from: fs.held.from, to: fs.held.to });
  }

  /*
   * In full screen (either mode) only the chart block can be used: everything around it is made inert, so Tab does
   * not walk into the rail and the cards hidden behind the window-fill block (nor a screen reader read them). Each
   * ancestor's other children up to <body> are marked, except the polite live region (announce) and a node that was
   * inert already; exactly those are freed again when full screen ends.
   */
  const fsInert = [];

  function setPageInert(on) {
    while (fsInert.length) {
      fsInert.pop().removeAttribute('inert');
    }
    let node = on ? $('chart') : null;
    while (node && node.parentElement && node !== document.body) {
      for (const other of Array.from(node.parentElement.children)) {
        if (other !== node && other.id !== 'sr-live' && other.tagName !== 'SCRIPT' && !other.hasAttribute('inert')) {
          other.setAttribute('inert', '');
          fsInert.push(other);
        }
      }
      node = node.parentElement;
    }
  }

  function setFullMode(mode) {
    const card = $('chart');
    if (!card || fs.mode === mode) {
      return;
    }
    if (!fs.held || Date.now() > fs.heldUntil) {
      holdView();
    }
    // A late API response can replace window mode without leaving the full-screen layout.
    const studies = card.querySelector('#layers-fold');
    if (mode && !card.classList.contains('is-full')) {
      fs.studiesOpen = studies.open;
      studies.open = true;
    } else if (!mode) {
      studies.open = fs.studiesOpen;
    }
    fs.mode = mode;
    chart.cleanView = Boolean(mode);
    card.classList.toggle('is-full', mode !== null);
    card.classList.toggle('is-window', mode === 'window');
    safe(function () {
      setPageInert(mode !== null);
    });
    const root = document.documentElement;
    if (root && root.classList) {
      root.classList.toggle('chart-max', mode === 'window');
    }
    const button = $('fs-btn');
    button.setAttribute('aria-pressed', mode ? 'true' : 'false');
    const words = mode ? 'Дэлгэц дүүргэхээс гарах' : 'Дэлгэц дүүргэх';
    setText($('fs-text'), words);
    button.title = mode ? words + ' (Esc)' : words;
    show($('fs-icon-on'), !mode);
    show($('fs-icon-off'), Boolean(mode));
    if (chart.api) {
      chart.fontScale = mode ? FS_FONT / 11 : 1;
      safe(syncPriceLines);
      safe(syncAnalysisLines);
      safe(syncSwingLines);
      safe(requestPositionRedraw);
      safe(updateMarkers);
      chart.api.applyOptions({ layout: { fontSize: mode ? FS_FONT : 11 } });
    }
    if (chart.menuOpen) {
      setTfMenu(false);
    }
    // The resize comes from the browser's layout: put the same candles back once it has happened.
    window.requestAnimationFrame(function () {
      safe(applyHeldView);
      window.requestAnimationFrame(function () {
        safe(applyHeldView);
        safe(updatePriceLabel);
        safe(updateFollowButton);
      });
    });
  }

  function enterFull() {
    const card = $('chart');
    holdView();
    fs.wanted = true;
    const request = ++fs.ask;
    const ask = card.requestFullscreen || card.webkitRequestFullscreen;
    if (typeof ask !== 'function' || document.fullscreenEnabled === false) {
      setFullMode('window'); // no Fullscreen API here (an iPhone): the browser window instead
      return;
    }
    let answer;
    try {
      answer = ask.call(card, { navigationUI: 'hide' });
    } catch (error) {
      setFullMode('window');
      return;
    }
    // Refused, or no answer at all (an embedded browser can leave the request pending): the
    // browser window instead. Should the real full screen come later, fullscreenchange takes over.
    // Only while this is still the request the user wants: an answer that comes after they left
    // full screen (or asked again) changes nothing.
    const current = function () {
      return request === fs.ask && fs.wanted;
    };
    const fallback = function () {
      if (!current()) {
        return;
      }
      window.clearTimeout(fs.askTimer);
      fs.askTimer = null;
      if (fullscreenElement() !== card && fs.mode === null) {
        setFullMode('window');
      }
    };
    window.clearTimeout(fs.askTimer);
    fs.askTimer = window.setTimeout(fallback, FS_ASK_MS);
    if (answer && typeof answer.then === 'function') {
      answer.then(function () {
        if (current()) {
          window.clearTimeout(fs.askTimer);
          fs.askTimer = null;
        }
      }, fallback);
    }
  }

  function leaveFull() {
    holdView();
    fs.wanted = false; // a request still unanswered no longer counts
    window.clearTimeout(fs.askTimer);
    fs.askTimer = null;
    if (fs.mode === 'api' && fullscreenElement()) {
      const leave = document.exitFullscreen || document.webkitExitFullscreen;
      if (typeof leave === 'function') {
        const answer = leave.call(document);
        if (answer && typeof answer.then === 'function') {
          answer.then(null, function () {
            setFullMode(null);
          });
        }
        return; // fullscreenchange does the rest
      }
    }
    setFullMode(null);
  }

  /* Entered or left by the browser (the button, Esc, F11's own exit): the page follows. */
  function onFullscreenChange() {
    const on = fullscreenElement() === $('chart');
    if (on) {
      if (!fs.wanted) {
        // A request answered after the user had left full screen: undo it, the page stays as it is.
        const leave = document.exitFullscreen || document.webkitExitFullscreen;
        if (typeof leave === 'function') {
          const answer = leave.call(document);
          if (answer && typeof answer.then === 'function') {
            answer.then(null, function () {});
          }
        }
        return;
      }
      if (fs.mode === 'window') {
        fs.mode = null; // from the window mode into the real one: one state, the real one
      }
      setFullMode('api');
    } else if (fs.mode === 'api') {
      holdView(); // the chart has not been resized yet: this is still the view to keep
      fs.wanted = false; // left by the browser (Esc): a late answer must not bring it back
      setFullMode(null);
    }
  }

  function onFullClick() {
    if (fs.mode) {
      leaveFull();
    } else {
      enterFull();
    }
  }

  // ----- «MT5 ханш тулгах»: prices typed by hand, compared with the source's at that moment

  // The readings list (GET /api/mt5-checks) is a job of its own: every request is numbered (list.seq) and only the
  // newest one's answer is drawn, so a refresh after a saved check is never dropped behind an older request.
  const mt5 = {
    busy: false, typed: null, data: null, listAt: 0, listKey: '', until: 0,
    list: { data: null, busy: false, seq: 0, error: null, okServer: null },
  };
  const MT5_REASONS = {
    implausible:
      'Оруулсан ханш эх үүсвэрийнхээс хэт зөрүүтэй, эсвэл spread хэт өргөн байна (spread үнийн 0.1%-иас их, эсвэл дунд ханш 0.5%-иас их зөрсөн). Тоогоо шалгана уу.',
    market_closed: 'Алтны зах зээл энэ цагт ихэвчлэн хаалттай байдаг. Хадгалбал «хаалттай үеийн уншилт» гэж тэмдэглэгдэж, дүгнэлтэд тооцогдохгүй.',
    frozen: 'MT5 өмнөх уншилттай яг ижил тоо харуулж байна (60 секундээс илүү өмнө): терминал шинэчлэгдээгүй байж магадгүй.',
  };
  const MT5_FLAGS = { confirmed_unusual: 'хэвийн бус (баталсан)', market_closed: 'хаалттай үе: дүгнэлтэд тооцохгүй' };
  const MT5_SPACING_MS = 2000; // the server takes one check every 2 seconds

  /* A typed price as the server reads it (mt5check.parse_price): a number with a decimal point or comma. */
  function parseTypedPrice(text) {
    const value = String(text === undefined || text === null ? '' : text).trim();
    if (!/^\d{1,7}([.,]\d{1,8})?$/.test(value)) {
      return null;
    }
    const number = Number(value.replace(',', '.'));
    return isNum(number) && number > 0 && number <= 1000000 ? number : null;
  }

  function mt5Message(text, kind) {
    const node = $('mt5-msg');
    node.className = kind ? 'mt5-msg is-' + kind : 'mt5-msg';
    setText(node, text);
  }

  async function postJSON(path, body) {
    const controller = typeof AbortController === 'function' ? new AbortController() : null;
    let timer = null;
    const limit = new Promise(function (resolve, reject) {
      timer = window.setTimeout(function () {
        if (controller) {
          controller.abort();
        }
        reject(new Error('timeout'));
      }, REQUEST_TIMEOUT_MS);
    });
    const answer = (async function () {
      const options = { method: 'POST', headers: { Accept: 'application/json' } };
      if (body !== undefined) {
        options.headers['Content-Type'] = 'application/json';
        options.body = JSON.stringify(body);
      }
      if (controller) {
        options.signal = controller.signal;
      }
      const response = await request(path, options);
      let data = null;
      try {
        data = await response.json();
      } catch (error) {
        data = null;
      }
      const wait = Number(response.headers && response.headers.get ? response.headers.get('Retry-After') : NaN);
      return { status: response.status, data: data, retryAfter: isNum(wait) ? wait : null };
    })();
    answer.catch(function () {});
    try {
      return await Promise.race([answer, limit]);
    } finally {
      window.clearTimeout(timer);
    }
  }

  async function sendMt5(confirm) {
    if (mt5.busy || !mt5.typed) {
      return;
    }
    const wait = mt5.until - Date.now();
    if (wait > 0) {
      mt5Message(Math.ceil(wait / 1000) + ' секундийн дараа дахин тулгах боломжтой.', 'bad');
      return;
    }
    mt5.busy = true;
    mt5.until = Date.now() + MT5_SPACING_MS;
    $('mt5-submit').disabled = true;
    $('mt5-yes').disabled = true;
    mt5Message('Эх үүсвэрээс тэр мөчийн Bid, Ask-ийг асууж байна', '');
    try {
      const answer = await postJSON('/api/mt5-check', { bid: mt5.typed.bid, ask: mt5.typed.ask, confirm: confirm });
      const data = answer.data;
      if (answer.status === 200 && data && data.mt5 && data.source) {
        mt5.data = data;
        show($('mt5-confirm'), false);
        mt5Message(data.saved === true ? 'Уншилт хадгалагдлаа.' : '', 'ok');
        $('mt5-bid').value = '';
        $('mt5-ask').value = '';
        mt5.typed = null;
        renderMt5Result();
        loadMt5List(true); // a new request even while an older one is on its way: the saved check must appear
      } else if (answer.status === 200) {
        // The server ran the check, but its answer cannot be read: whether it was saved shows in the list.
        mt5Message('Хариуг уншиж чадсангүй: хадгалагдсан эсэхийг доорх жагсаалтаас шалгана уу.', 'bad');
        loadMt5List(true);
      } else if (answer.status === 409 && data && data.detail && data.detail.code === 'confirm_needed') {
        const reasons = Array.isArray(data.detail.reasons) ? data.detail.reasons : [];
        const host = $('mt5-reasons');
        const nodes = [el('strong', null, 'Хадгалахаас өмнө баталгаа хэрэгтэй:')];
        for (const reason of reasons) {
          const code = reason && reason.code;
          nodes.push(el('div', null, '• ' + (pick(MT5_REASONS, code) || 'Энэ уншилт хэвийн бус харагдаж байна.')));
        }
        nodes.push(el('div', 'swing-sub', 'Оруулсан: Bid ' + mt5.typed.bid + ' · Ask ' + mt5.typed.ask + '. Хадгалбал тэмдэглэгээтэй хадгалагдана.'));
        host.replaceChildren.apply(host, nodes);
        show($('mt5-confirm'), true);
        mt5Message('', '');
      } else if (answer.status === 429) {
        const seconds = isNum(answer.retryAfter) ? Math.max(1, Math.ceil(answer.retryAfter)) : 2;
        mt5.until = Date.now() + seconds * 1000;
        mt5Message('Хэт ойрхон: 2 секундэд нэг л удаа тулгана. ' + seconds + ' секундийн дараа дахин дарна уу.', 'bad');
      } else if (answer.status === 422) {
        mt5Message('Сервер тоог хүлээж авсангүй: Bid, Ask хоёулаа эерэг тоо, Bid нь Ask-аас их биш байх ёстой.', 'bad');
      } else if (answer.status === 403) {
        mt5Message('Сервер хүсэлтийг хүлээж авсангүй (хуудасны хаяг таарсангүй). Хуудсыг дахин ачаалаад оролдоно уу.', 'bad');
      } else if (answer.status === 503 && data && data.detail && data.detail.code === 'source_refused') {
        // The source asked us to stay away (HTTP 418 / 429): no new check before its wait is over.
        const seconds = isNum(answer.retryAfter) ? Math.max(1, Math.ceil(answer.retryAfter)) : 60;
        mt5.until = Date.now() + seconds * 1000;
        mt5Message(
          'Эх үүсвэр хүсэлтийг түр хүлээж авахгүй байна (хэт олон хүсэлт). ' + seconds + ' секундийн дараа дахин тулгана уу. Оруулсан тоо хадгалагдаагүй, талбарт үлдсэн.',
          'bad'
        );
      } else if (answer.status === 503 && data && data.detail && data.detail.code === 'readings_unavailable') {
        mt5Message(
          'Уншилтын файлыг (data/price_compare.csv) нээж чадсангүй: өөр программ (жишээ нь Excel) түгжсэн байж магадгүй. Файлыг хаагаад дахин тулгана уу. Юу ч хадгалагдаагүй.',
          'bad'
        );
      } else if (answer.status === 503 && data && data.detail && data.detail.code === 'no_bid_ask') {
        // A source such as Twelve Data gives one price, no bid / ask: there is nothing to compare with.
        const named = pick(SOURCE_NAMES, data.detail.source) || 'Энэ эх үүсвэр';
        mt5Message(
          named + ' одоо Bid, Ask өгөхгүй байна (зөвхөн нэг үнэ, жишээ нь Twelve Data) тул MT5-ийн Bid, Ask-тай тулгах боломжгүй. ' +
            'Тулгалтыг Bid, Ask өгдөг эх үүсвэр (жишээ нь Binance) ажиллаж байхад хийнэ. Юу ч хадгалагдаагүй.',
          'bad'
        );
      } else if (answer.status === 503 && data && data.detail && data.detail.code === 'quote_too_old') {
        const age = isNum(data.detail.age) ? ' (' + Math.round(data.detail.age) + ' секундын өмнөх)' : '';
        mt5Message('Эх үүсвэрийн Bid, Ask хуучирсан байна' + age + '. Хэсэг хүлээгээд дахин оролдоно уу. Юу ч хадгалагдаагүй.', 'bad');
      } else if (answer.status === 503 && data && data.detail && data.detail.code === 'no_quote') {
        mt5Message('Эх үүсвэр одоогоор ханш өгсөнгүй. Хэсэг хүлээгээд дахин оролдоно уу. Юу ч хадгалагдаагүй.', 'bad');
      } else if (answer.status === 503) {
        mt5Message('Эх үүсвэрээс одоогийн Bid, Ask-ийг авч чадсангүй (эсвэл хуучирсан). Хэсэг хүлээгээд дахин оролдоно уу. Юу ч хадгалагдаагүй.', 'bad');
      } else {
        mt5Message('Тулгаж чадсангүй (алдааны код ' + answer.status + '). Юу ч хадгалагдаагүй.', 'bad');
      }
    } catch (error) {
      if (!(error instanceof AuthError)) {
        mt5Message(
          error && error.message === 'timeout'
            ? 'Сервер ' + Math.round(REQUEST_TIMEOUT_MS / 1000) + ' секундэд хариу өгсөнгүй. Хадгалагдсан эсэхийг доорх жагсаалтаас шалгана уу.'
            : 'Сервертэй холбогдож чадсангүй. Юу ч хадгалагдаагүй байж магадгүй: доорх жагсаалтыг шалгана уу.',
          'bad'
        );
        loadMt5List(true);
      }
    } finally {
      mt5.busy = false;
      $('mt5-submit').disabled = false;
      $('mt5-yes').disabled = false;
    }
  }

  function onMt5Submit(event) {
    if (event && event.preventDefault) {
      event.preventDefault();
    }
    const bidText = $('mt5-bid').value;
    const askText = $('mt5-ask').value;
    const bid = parseTypedPrice(bidText);
    const ask = parseTypedPrice(askText);
    $('mt5-bid').setAttribute('aria-invalid', bid === null ? 'true' : 'false');
    $('mt5-ask').setAttribute('aria-invalid', ask === null ? 'true' : 'false');
    if (bid === null || ask === null) {
      mt5Message('Bid, Ask хоёуланд эерэг тоо бичнэ үү, жишээ нь 4062.08 эсвэл 4062,08.', 'bad');
      return;
    }
    if (bid > ask) {
      $('mt5-bid').setAttribute('aria-invalid', 'true');
      mt5Message('Bid нь Ask-аас их байж болохгүй. Дарааллыг шалгана уу (эхлээд Bid, дараа нь Ask).', 'bad');
      return;
    }
    show($('mt5-confirm'), false);
    mt5.typed = { bid: String(bidText).trim(), ask: String(askText).trim() };
    sendMt5(false);
  }

  function mt5Line(label, parts) {
    const line = el('div', 'mt5-line');
    line.appendChild(el('span', 'mt5-line-label', label));
    for (const part of parts) {
      line.appendChild(typeof part === 'string' ? el('span', 'num', part) : part);
    }
    return line;
  }

  function renderMt5Result() {
    const data = mt5.data;
    const host = $('mt5-result');
    if (!data || !data.mt5 || !data.source) {
      show(host, false);
      return;
    }
    const m = data.mt5;
    const src = data.source;
    const name = pick(SOURCE_NAMES, src.name) || (typeof src.name === 'string' ? src.name : 'Эх үүсвэр');
    const diff = function (value) {
      return el('span', 'num tone-' + (toneOf(value) === 'zero' ? 'muted' : toneOf(value)), fmtSigned(value, 2));
    };
    const nodes = [
      mt5Line('Гараар оруулсан MT5 ханш', ['Bid ' + fmtPrice(m.bid), 'Ask ' + fmtPrice(m.ask), 'spread ' + fmtPrice(m.spread)]),
      mt5Line(name + ' ханш (тэр мөчид)', [
        'Bid ' + fmtPrice(src.bid),
        'Ask ' + fmtPrice(src.ask),
        'spread ' + fmtPrice(src.spread),
        isNum(src.age) ? 'ханшны нас ' + src.age.toFixed(1) + ' сек' : '',
      ]),
    ];
    const bidLine = el('span', 'num');
    bidLine.append('Bid − Bid ', diff(data.bid_diff));
    const askLine = el('span', 'num');
    askLine.append('Ask − Ask ', diff(data.ask_diff));
    const midLine = el('span', 'num');
    midLine.append('дунд ханш ', diff(data.mid_diff));
    nodes.push(mt5Line('Зөрүү: MT5 − ' + name, [bidLine, askLine, midLine]));
    nodes.push(
      mt5Line('Шалгасан цаг', [fmtStampSec(data.checked_at, estimatedNow()) + ' (' + zoneName() + ')', fmtUtcClock(data.checked_at)])
    );
    if (isNum(data.zone_half_width) && data.zone_half_width > 0 && isNum(data.mid_diff)) {
      nodes.push(
        mt5Line('Орох бүсийн хагас өргөн (0.25 × ATR)', [
          fmtPrice(data.zone_half_width),
          'дунд зөрүү үүний ' + Math.round((Math.abs(data.mid_diff) / data.zone_half_width) * 100) + '%',
        ])
      );
    }
    if (pick(MT5_FLAGS, data.flag)) {
      nodes.push(el('div', 'tone-warn', 'Тэмдэглэгээ: ' + pick(MT5_FLAGS, data.flag)));
    }
    nodes.push(el('div', 'swing-sub', 'Энэ тоог график, дохио, таамаг ашиглахгүй. Зөвхөн эх үүсвэр сонгоход зориулсан харьцуулалт.'));
    host.replaceChildren.apply(host, nodes);
    show(host, true);
  }

  /* A /api/mt5-checks answer the page can draw from: the readings (a list, maybe empty) and the progress (or null). */
  function mt5ListShape(body) {
    return (
      Boolean(body) && typeof body === 'object' && Array.isArray(body.readings) &&
      (body.progress === null || body.progress === undefined || typeof body.progress === 'object')
    );
  }

  /*
   * GET /api/mt5-checks. On «Тохиргоо» opening (at most every 10 s) and, forced, after a check (saved, or perhaps
   * saved): a forced request is sent even while an older one is on its way, and every request is numbered, so only
   * the newest answer is drawn (an older list without the saved reading never overwrites it). A failure keeps the
   * list on screen, marked «Хуучирсан · сүүлд амжилттай HH:MM», with «Дахин оролдох»; without a list the error line.
   */
  async function loadMt5List(force) {
    const job = mt5.list;
    if (state.leaving) {
      return;
    }
    if (force !== true && (job.busy || (mt5.listAt && Date.now() - mt5.listAt < 10000))) {
      return;
    }
    const seq = job.seq + 1;
    job.seq = seq;
    job.busy = true;
    mt5.listAt = Date.now();
    if (!job.data && !job.error) {
      safe(renderMt5List); // the first list is on its way: «Ачаалж байна»
    }
    try {
      const body = await getJSON('/api/mt5-checks');
      if (seq !== job.seq) {
        return; // a newer request was sent meanwhile (a saved check): only its answer is drawn
      }
      if (!mt5ListShape(body)) {
        throw new Error('mt5-checks: not the expected answer');
      }
      job.data = body;
      job.error = null;
      job.okServer = nowSeconds();
    } catch (error) {
      if (seq !== job.seq || error instanceof AuthError) {
        return;
      }
      job.error = panelFailure(error);
    } finally {
      if (seq === job.seq) {
        job.busy = false;
      }
    }
    safe(renderMt5List);
  }

  function retryMt5List() {
    loadMt5List(true);
  }

  function renderMt5List() {
    const job = mt5.list;
    const body = job.data;
    const progress = body && body.progress && typeof body.progress === 'object' ? body.progress : null;
    const readings = body && Array.isArray(body.readings) ? body.readings.filter(function (r) { return r && typeof r === 'object'; }) : [];
    const key = JSON.stringify([Boolean(body), progress, readings, job.error, job.okServer, state.offset]);
    if (key === mt5.listKey) {
      return;
    }
    mt5.listKey = key;
    const host = $('mt5-list');
    const progressHost = $('mt5-progress');
    host.classList.toggle('is-stale', Boolean(body && job.error));
    if (!body) {
      // No list yet: «Ачаалж байна» while the first is on its way, else the error line (never an empty list).
      progressHost.replaceChildren(
        job.error
          ? panelErrorNode(job, 'Сүүлийн уншилтуудыг авч чадсангүй.', '«Тохиргоо»-г дахин нээхэд дахин асууна.', retryMt5List)
          : el('div', 'empty', 'Ачаалж байна')
      );
      host.replaceChildren();
      show(host, false);
      return;
    }
    const parts = [];
    if (job.error) {
      parts.push(staleNode(job, 'Сүүлийн уншилтуудыг шинэчилж чадсангүй, доорх нь өмнөх жагсаалт.', retryMt5List, '«Тохиргоо»-г дахин нээхэд дахин асууна.'));
    }
    if (progress) {
      const target = Number.isInteger(progress.target) ? progress.target : 20;
      const hours = Number.isInteger(progress.min_hours) ? progress.min_hours : 6;
      let text =
        'Явц: ' + countOf(progress.readings) + ' / ' + target + ' уншилт, ' + countOf(progress.hours) + ' / ' + hours + ' өөр цагт' +
        (progress.left_out > 0 ? ' (хаалттай үеийн ' + countOf(progress.left_out) + ' уншилтыг тооцоогүй)' : '');
      text += progress.done === true ? '. Хангалттай: эх үүсвэрийг сонгох дүгнэлт гаргаж болно.' : '.';
      parts.push(el('span', null, text));
    }
    if (!readings.length) {
      // A successful answer with no reading of this feed: «Хоосон» only here.
      parts.push(el('div', 'empty', 'Хоосон: энэ эх үүсвэрийн уншилт хараахан алга.'));
    }
    progressHost.replaceChildren.apply(progressHost, parts);
    if (!readings.length) {
      host.replaceChildren();
      show(host, false);
      return;
    }
    const table = el('table', 'table');
    const head = el('tr');
    for (const title of ['Цаг', 'MT5 Bid', 'MT5 Ask', 'Эх үүсвэр Bid', 'Эх үүсвэр Ask', 'Bid зөрүү', 'Ask зөрүү', 'Дунд зөрүү', 'Тэмдэглэгээ']) {
      const th = el('th', null, title);
      th.setAttribute('scope', 'col');
      head.appendChild(th);
    }
    const thead = el('thead');
    thead.appendChild(head);
    const tbody = el('tbody');
    const now = estimatedNow();
    for (const r of readings) {
      const tr = el('tr');
      tr.append(
        cell('time', fmtStampSec(r.time, now)),
        cell('num', fmtPrice(r.mt5_bid)),
        cell('num', fmtPrice(r.mt5_ask)),
        cell('num', fmtPrice(r.source_bid)),
        cell('num', fmtPrice(r.source_ask)),
        cell('num', fmtSigned(r.bid_diff, 2)),
        cell('num', fmtSigned(r.ask_diff, 2)),
        cell('num', fmtSigned(r.mid_diff, 2)),
        cell('', (pick(MT5_FLAGS, r.flag) || '') + (r.origin === 'cli' ? (r.flag ? ' · ' : '') + 'скриптээр' : ''))
      );
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    host.replaceChildren(table);
    show(host, true);
  }

  // ----- wiring of the panels

  function wirePanels() {
    // Each part on its own (safe): a node the page lacks costs that part only, never the boot.
    safe(function () {
      // Esc: first the timeframe menu (its own handler), then the window full screen.
      // Registered before wireTimeframes, so it still sees an open menu.
      document.addEventListener('keydown', function (event) {
        if (event.key !== 'Escape' || chart.menuOpen) {
          return;
        }
        if (fs.mode === 'window') {
          leaveFull();
        }
      });
      on('fs-btn', 'click', onFullClick);
      document.addEventListener('fullscreenchange', onFullscreenChange);
      document.addEventListener('webkitfullscreenchange', onFullscreenChange);
    });

    safe(function () {
      // «MT5 ханш тулгах» sits on «Тохиргоо» (#mt5-btn on the chart is a link there); its list loads
      // when that screen opens (showScreen).
      on('mt5-form', 'submit', onMt5Submit);
      on('mt5-yes', 'click', function () {
        sendMt5(true);
      });
      on('mt5-no', 'click', function () {
        show($('mt5-confirm'), false);
        mt5Message('Хадгалаагүй.', '');
      });
    });

    safe(function () {
      // The focus bar hides once its lines are gone (or the interval switched): the keyboard goes to the chart's title.
      const toChartTitle = function () {
        return $('chart-title');
      };
      const clear = on('focus-clear', 'click', function () {
        keepFocusAfter(clear, toChartTitle);
        clearFocus();
      });
      const switcher = on('focus-switch', 'click', function () {
        if (focus.suggest) {
          keepFocusAfter(switcher, toChartTitle);
          focus.pendingMove = true;
          pickTimeframe(focus.suggest);
        }
      });
    });

    safe(function () {
      on('swing-lines', 'click', toggleSwingLines);
    });

    safe(function () {
      // «Хэлбэлзлийн хүрээ»: the horizon is asked for at once; the lookback switches inside the answer already held.
      on('volcone-horizon', 'click', function (event) {
        const button = event.target.closest('[data-horizon]');
        if (button) {
          chooseVolConeHorizon(button.getAttribute('data-horizon'));
        }
      });
      on('volcone-lookback', 'click', function (event) {
        const button = event.target.closest('[data-lookback]');
        if (button) {
          chooseVolConeLookback(button.getAttribute('data-lookback'));
        }
      });
      safe(renderVolCone);
    });

    safe(function () {
      // «Хэлбэлзлийн хүрээ · Урт хугацаа»: both switches turn inside the one answer already held.
      on('volcone-daily-horizon', 'click', function (event) {
        const button = event.target.closest('[data-horizon]');
        if (button) {
          chooseDayConeHorizon(button.getAttribute('data-horizon'));
        }
      });
      on('volcone-daily-lookback', 'click', function (event) {
        const button = event.target.closest('[data-lookback]');
        if (button) {
          chooseDayConeLookback(button.getAttribute('data-lookback'));
        }
      });
      safe(renderDayCone);
    });

    safe(function () {
      // «Зах зээлийн шинжилгээ»: a timeframe row (its interval is a button) moves the chart and highlights its nearest
      // zones; a target row draws its dashed line; the window («30 мин / 1 цаг / 4 цаг») is apart from the interval.
      on('analysis-body', 'click', onAnalysisRowPick);
      on('analysis-targets', 'click', onAnalysisTargetPick);
      on('analysis-window', 'click', function (event) {
        const button = event.target.closest('[data-window]');
        if (button) {
          chooseAnalysisWindow(button.getAttribute('data-window'));
        }
      });
      // «Таамгийн бүртгэл»: the horizon switches inside the answer already held (every horizon comes in one answer).
      on('ledger-horizon', 'click', function (event) {
        const button = event.target.closest('[data-horizon]');
        if (button) {
          chooseLedgerHorizon(button.getAttribute('data-horizon'));
        }
      });
    });

    safe(function () {
      // «Харах хүрээ»: the visible range only (pickViewRange never loads candles or changes the interval).
      on('range-pick', 'click', function (event) {
        const button = event.target.closest('[data-range]');
        if (button) {
          pickViewRange(button.getAttribute('data-range'), button);
        }
      });
      on('range-compact', 'change', event => pickViewRange(event.target.value));
      on('forecast-toggle', 'click', toggleForecast);
      rangeCone.on = readStore(STORE.rangeCone) === '1'; // off unless the reader turned it on (2026-12-16)
      rangeCone.forecastOn = forecastPref.on && !weekOnly();
      rangeCone.focusNext = rangeCone.on || rangeCone.forecastOn;
      on('range-cone-toggle', 'click', toggleRangeCone);
      on('week-toggle', 'click', () => { toggleWeek(); if (weekOnly()) syncForecast(); });
      on('outlook-help', 'click', function () {
        const guide = $('outlook-guide');
        this.setAttribute('aria-expanded', String(guide.hidden));
        show(guide, guide.hidden);
      });
      on('week-line', 'click', () => toggleWeekLayer('line'));
      on('week-bands', 'click', () => toggleWeekLayer('bands'));
      safe(syncWeek);
      safe(syncRangeCone);
      on('positions-toggle', 'click', togglePositions);
      on('chart-signal-strip', 'click', handleSignalPick);
      syncPositionToggle();
      on('ema-toggle', 'click', toggleEma); // «EMA 50 / 100»: lines over the candles, a view only
      on('turns-toggle', 'click', toggleTurns)?.setAttribute('aria-pressed', String(chart.turnsOn));
      // The chart layers «Бүс» .. «Идэвхтэй цаг (Kill zone)»: each button turns its layer on or off (a view only).
      on('chart-layers', 'click', function (event) {
        const button = event.target.closest('[data-layer]');
        if (button) {
          toggleLayer(button.getAttribute('data-layer'));
        }
      });
    });

    safe(function () {
      // «Давхарга» above the chart: the layer toggles in one fold, closed by default and open or closed as the
      // reader left it. Its summary counts the toggles that are on (drawn on this interval or not); the notes of
      // the ones that are on stay outside the fold.
      const fold = on('layers-fold', 'toggle', function () {
        // Expanding the tools for full screen must not change the normal layout preference.
        if (!fs.mode) writeStore(STORE.layersFold, fold.open ? '1' : '0');
      });
      if (!fold) {
        return;
      }
      fold.open = readStore(STORE.layersFold) === '1';
      const count = $('layers-count');
      const recount = function () {
        const n = fold.querySelectorAll('button[aria-pressed="true"], #week-toggle[aria-expanded="true"]').length;
        setText(count, n > 0 ? String(n) : '');
        show(count, n > 0);
        const summary = $('layers-summary');
        if (summary) {
          summary.setAttribute('aria-label', n > 0 ? 'Давхарга, ' + n + ' асаалттай' : 'Давхарга');
        }
      };
      recount();
      if (window.MutationObserver) {
        new MutationObserver(recount).observe(fold, {
          subtree: true, attributes: true, attributeFilter: ['aria-pressed', 'aria-expanded'],
        });
      }
    });

    safe(function () {
      // «Үндэслэл» under the signal card: closed by default, open or closed as the reader left it.
      const fold = on('reasons-fold', 'toggle', function () {
        writeStore(STORE.reasons, fold && fold.open ? '1' : '0');
      });
    });

    safe(function () {
      // «Сүүлийн дохио» (a row, or its time button, moves the chart to that signal), the tile's «Дэлгэрэнгүй» (the next
      // event's dialog) and the tiles' «Дахин оролдох».
      on('recent-body', 'click', onRecentPick);
      on('news-tile-more', 'click', function (event) {
        openNewsDialog(panels.news.tileEvent, event.currentTarget);
      });
      on('news-tile-retry', 'click', function () {
        retryPanel(panels.news);
      });
      on('today-retry', 'click', function () {
        retryPanel(panels.today);
      });
    });

    safe(function () {
      // «Календарь»: an event's name opens its dialog; the AI digest is a fold (closed by default, remembered).
      on('news-list', 'click', onNewsRowPick);
      const dialog = on('news-dialog', 'close', onNewsDialogClose);
      on('news-dialog', 'click', function (event) {
        // A click on the backdrop beside the dialog closes it.
        if (event.target !== dialog || !dialog.getBoundingClientRect) {
          return;
        }
        const box = dialog.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
          closeNewsDialog(false);
        }
      });
      on('news-dialog-close', 'click', function () {
        closeNewsDialog(false);
      });
      const fold = on('digest-fold', 'toggle', function () {
        writeStore(STORE.digest, fold && fold.open ? '1' : '0');
      });
    });

    safe(function () {
      // The parts drawn from /api/state: «Дахин оролдох» asks for it again now.
      for (const id of ['alerts-retry', 'reasons-retry', 'rules-retry', 'data-status-retry']) {
        on(id, 'click', function () {
          refreshSnapshot();
        });
      }
    });

    safe(function () {
      on('news-currency', 'click', function (event) {
        const button = event.target.closest('[data-currency]');
        if (!button) {
          return;
        }
        panels.news.all = button.getAttribute('data-currency') === 'all';
        writeStore(STORE.newsAll, panels.news.all ? '1' : '0');
        renderNewsFilter();
        safe(renderNews);
      });
    });

    safe(function () {
      const tabs = $('side').querySelector('.tabs');
      tabs.addEventListener('click', function (event) {
        const tab = event.target.closest('[data-tab]');
        if (tab) {
          selectTab(tab.getAttribute('data-tab'), false);
        }
      });
      tabs.addEventListener('keydown', function (event) {
        // ARIA tabs: Left / Right move to the previous / next tab (wrapping), Home to the first, End to the last.
        const names = Array.prototype.map.call(tabs.querySelectorAll('[role="tab"]'), function (tab) {
          return tab.getAttribute('data-tab');
        });
        const count = names.length;
        const at = names.indexOf(panels.tab);
        let next = null;
        if (event.key === 'ArrowRight') {
          next = (at + 1) % count;
        } else if (event.key === 'ArrowLeft') {
          next = (at - 1 + count) % count;
        } else if (event.key === 'Home') {
          next = 0;
        } else if (event.key === 'End') {
          next = count - 1;
        }
        if (next !== null && count > 0) {
          event.preventDefault();
          selectTab(names[next], true);
        }
      });
    });

    safe(function () {
      on('out-period', 'click', function (event) {
        const button = event.target.closest('[data-period]');
        if (button) {
          chooseOutFilter(button.getAttribute('data-period'), panels.side, panels.origin);
        }
      });
      on('out-side', 'click', function (event) {
        const button = event.target.closest('[data-side]');
        if (button) {
          chooseOutFilter(panels.period, button.getAttribute('data-side'), panels.origin);
        }
      });
      on('out-origin', 'click', function (event) {
        const button = event.target.closest('[data-origin]');
        if (button) {
          chooseOutFilter(panels.period, panels.side, button.getAttribute('data-origin'));
        }
      });
    });

    safe(function () {
      // A row of the reference log: «Шууд самбар» opens and the chart moves to that signal (showOnChart).
      const logRows = function () {
        return state.snap && Array.isArray(state.snap.log) ? state.snap.log.filter(function (r) { return r && typeof r === 'object'; }) : null;
      };
      on('log-body', 'click', function (event) {
        onRowPick(event, logRows);
      });
      on('log-retry', 'click', function () {
        refreshSnapshot();
      });
    });

    safe(function () {
      on('paper-newer', 'click', function () { loadPaperHistory(-1); });
      on('paper-older', 'click', function () { loadPaperHistory(1); });
    });

    safe(function () {
      // «Дохионы түүх»: a row opens its dialog (its time is a button); «Цааш»; «Шүүлтүүр цэвэрлэх» lifts every filter.
      on('out-rows', 'click', onOutRowPick);
      on('out-more', 'click', loadMore);
      const reset = on('out-reset', 'click', function () {
        // The button goes with the empty state: the keyboard goes to the period filter, now «Бүх хугацаа».
        keepFocusAfter(reset, function () {
          return document.querySelector('#out-period [aria-pressed="true"]');
        });
        chooseOutFilter('all', 'all', 'all');
      });
      const dialog = on('out-dialog', 'close', onOutDialogClose);
      on('out-dialog', 'click', function (event) {
        // A click on the backdrop beside the dialog closes it (the dialog's own padding is the dialog too).
        if (event.target !== dialog || !dialog.getBoundingClientRect) {
          return;
        }
        const box = dialog.getBoundingClientRect();
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) {
          closeOutDialog(false);
        }
      });
      on('out-dialog-close', 'click', function () {
        closeOutDialog(false);
      });
      on('out-dialog-chart', 'click', onOutDialogChart);
    });
  }

  /* The display zone changed (a new snapshot): every panel with times is drawn again now, not with its next answer. */
  function renderZoneParts() {
    safe(renderRecent);
    safe(renderToday);
    safe(renderPaperHistory);
    safe(renderOutcomes);
    safe(renderOutRecord);
    safe(renderOutDialog);
    safe(renderShadow);
    safe(renderQuality);
    safe(renderPredict);
    safe(renderLedger);
    safe(renderLedgerLevel);
    safe(renderGrades);
    safe(renderBacktest);
    safe(renderSwing);
    safe(renderMt5List);
    safe(renderNewsAll);
    safe(renderNewsDialog);
    safe(renderForecastEval);
    safe(renderDataStatus);
    safe(renderAnalysis);
  }

  function initPanels() {
    safe(function () {
      selectTab(panels.tab, false);
    });
    safe(function () {
      const fold = $('reasons-fold');
      if (fold) {
        fold.open = readStore(STORE.reasons) === '1';
      }
    });
    safe(function () {
      const fold = $('digest-fold');
      if (fold) {
        fold.open = readStore(STORE.digest) === '1';
      }
    });
    safe(renderRecent);
    safe(renderToday);
    safe(syncForecast); // the toggle as this browser left it (off by default)
    safe(syncEma); // «EMA 50 / 100» as this browser left it (off by default)
    safe(syncLayers); // the chart layers as this browser left them («Бүс» on, the rest off by default)
    safe(renderOutFilters);
    safe(renderOutcomes);
    safe(renderShadow);
    safe(renderQuality);
    safe(renderPredict);
    safe(renderLedger);
    safe(renderLedgerLevel);
    safe(renderLedgerHorizon); // «Таамгийн хугацаа» as this browser left it (1 цаг by default)
    safe(renderLogStatus);
    safe(renderGrades);
    safe(renderSwing);
    safe(renderBacktest);
    safe(syncSwingLines);
    safe(renderNewsFilter);
    safe(renderNewsAll);
    safe(renderForecastEval);
    safe(renderSnapStatus);
    safe(renderAnalysisWindow); // «30 мин / 1 цаг / 4 цаг» as this browser left it (1 цаг by default)
    safe(renderAnalysis);
  }

  // ------------------------------------------------------------ notifications

  function permission() {
    if (!('Notification' in window)) {
      return 'unsupported';
    }
    if (window.isSecureContext === false) {
      return 'insecure';
    }
    return window.Notification.permission;
  }

  function renderNotifyButton() {
    const button = $('notify-btn');
    const glyph = $('notify-icon');
    const state_ = notif.broken && permission() === 'granted' ? 'broken' : permission();
    const on = state_ === 'granted' && notif.enabled;
    let words = 'Мэдэгдэл асаах';
    let hint = 'Шинэ дохио гарахад хөтчийн мэдэгдэл харуулна.';
    if (state_ === 'broken') {
      words = 'Энэ хөтөч мэдэгдэл харуулж чадахгүй';
      hint = 'Хөтөч зөвшөөрсөн ч мэдэгдлийг харуулсангүй (утасны хөтчид ийм байдаг). Компьютерын хөтөч ашиглана уу.';
    } else if (state_ === 'unsupported') {
      words = 'Хөтөч мэдэгдэл дэмжихгүй';
      hint = 'Энэ хөтөч мэдэгдэл харуулж чадахгүй.';
    } else if (state_ === 'insecure') {
      words = 'Мэдэгдэлд HTTPS хэрэгтэй';
      hint = 'Хөтчийн мэдэгдэл зөвхөн HTTPS эсвэл localhost хаягаар ажиллана.';
    } else if (state_ === 'denied') {
      words = 'Мэдэгдлийг хөтөч хориглосон';
      hint = 'Хөтчийн тохиргооноос энэ сайтад мэдэгдэл зөвшөөрнө үү.';
    } else if (on) {
      words = 'Мэдэгдэл асаалттай';
      hint = 'Дарвал мэдэгдлийг унтраана.';
    }
    setText($('notify-text'), words);
    button.title = hint;
    button.setAttribute('aria-pressed', on ? 'true' : 'false');
    button.disabled = state_ === 'unsupported' || state_ === 'insecure' || state_ === 'broken';
    const name = on ? 'bell' : 'bellOff';
    if (glyph.getAttribute('data-icon') !== name) {
      glyph.setAttribute('data-icon', name);
      glyph.replaceChildren(icon(name, 18, 2));
    }
  }

  /* «Хөдөлгөөнт дэвсгэр» (2026-12-14, the owner's request from a reference video; gold since 2026-12-17 with «Алтан
     шил», the owner's choice): gold points drift over the glass window and the ones close to each other are joined by
     thin lines; the mouse joins the points near it and draws them in a little. Some points glow and every point
     twinkles slowly, and a fine gold dust rises behind them. A canvas of its own (#bg-net: fixed, under the cards,
     aria-hidden), never data. About 30 frames a second; nothing drawn while the chart is in full screen; the browser
     stops it while the tab is hidden. One still frame when the reader asked for reduced motion. Switched off on
     «Тохиргоо», in this browser only. */
  const BG_NET = {
    on: readStore(STORE.bgNet) !== '0',
    canvas: null,
    ctx: null,
    points: [],
    dust: [],
    halo: null, // the soft gold glow, drawn once and stamped behind the glowing points
    w: 0,
    h: 0,
    pointer: null,
    frame: 0,
    last: 0,
    running: false,
  };
  const BG_NET_LINK = 130; // px: two points closer than this are joined
  const BG_NET_REACH = 170; // px: the mouse joins and draws in the points this close
  const BG_NET_STEP = 1000 / 30;
  const BG_NET_RGB = '242, 193, 92'; // the lines: a richer gold than the pale accent (--gold), like the coins'
  // The points' golds, pale to deep, so the field reads as metal catching the light, not one flat colour.
  const BG_NET_SHADES = ['255, 228, 168', '242, 193, 92', '222, 148, 52'];
  const BG_NET_HALO = 64; // px: the side of the glow drawn once

  function bgNetHalo() {
    const sprite = document.createElement('canvas');
    sprite.width = BG_NET_HALO;
    sprite.height = BG_NET_HALO;
    const g = typeof sprite.getContext === 'function' ? sprite.getContext('2d') : null;
    if (!g) {
      return null;
    }
    const half = BG_NET_HALO / 2;
    const fade = g.createRadialGradient(half, half, 0, half, half, half);
    fade.addColorStop(0, 'rgba(255, 224, 156, 0.45)');
    fade.addColorStop(0.32, 'rgba(242, 178, 76, 0.16)');
    fade.addColorStop(1, 'rgba(242, 178, 76, 0)');
    g.fillStyle = fade;
    g.fillRect(0, 0, BG_NET_HALO, BG_NET_HALO);
    return sprite;
  }

  // A grain of the dust: anywhere at the start, later from just under the bottom edge.
  function bgNetMote(w, h, anywhere) {
    return {
      x: Math.random() * w,
      y: anywhere ? Math.random() * h : h + 4,
      r: 0.4 + Math.random() * 0.8,
      rise: 0.12 + Math.random() * 0.3, // px a frame
      phase: Math.random() * Math.PI * 2,
      pace: 0.0006 + Math.random() * 0.0012, // radians a millisecond: the twinkle and the sway
    };
  }

  const BG_NET_GROW = 120; // px: a window that grew less than this (a phone's address bar) moves nothing in
  // After a resize, for a point or grain that was there before: outside the new size it gets a new spot; when the
  // window grew by BG_NET_GROW or more, a share of them moves into the new strip, so the field stays even (the new ones
  // are placed over the whole new size). A smaller growth moves nothing; the drift and the rising dust fill the strip.
  function bgNetSpread(item, w, h, oldW, oldH, below) {
    if (item.x > w || item.y > h + below) {
      item.x = Math.random() * w;
      item.y = Math.random() * h;
      return;
    }
    if (oldW > 0 && w - oldW >= BG_NET_GROW && Math.random() < 1 - oldW / w) {
      item.x = oldW + Math.random() * (w - oldW);
    }
    if (oldH > 0 && h - oldH >= BG_NET_GROW && Math.random() < 1 - oldH / h) {
      item.y = oldH + Math.random() * (h - oldH);
    }
  }

  function bgNetSize() {
    const net = BG_NET;
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5);
    const w = Math.max(1, window.innerWidth);
    const h = Math.max(1, window.innerHeight);
    const oldW = net.w;
    const oldH = net.h;
    net.w = w;
    net.h = h;
    net.canvas.width = Math.round(w * ratio);
    net.canvas.height = Math.round(h * ratio);
    net.ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    // The ones there before are spread first; the new ones are placed over the whole new size.
    net.points.forEach(function (p) {
      bgNetSpread(p, w, h, oldW, oldH, 0);
    });
    net.dust.forEach(function (m) {
      bgNetSpread(m, w, h, oldW, oldH, 4);
    });
    const want = Math.max(28, Math.min(110, Math.round((w * h) / 12500)));
    while (net.points.length < want) {
      const glows = Math.random() < 0.2;
      net.points.push({
        x: Math.random() * w,
        y: Math.random() * h,
        vx: (Math.random() - 0.5) * 0.4,
        vy: (Math.random() - 0.5) * 0.4,
        r: glows ? 1.7 + Math.random() * 1.1 : 0.9 + Math.random() * 1.1,
        glows: glows,
        shade: BG_NET_SHADES[Math.floor(Math.random() * BG_NET_SHADES.length)],
        phase: Math.random() * Math.PI * 2,
        pace: 0.0008 + Math.random() * 0.0016, // one twinkle every 2 to 8 seconds
      });
    }
    net.points.length = want;
    const motes = Math.max(24, Math.min(120, Math.round((w * h) / 14000)));
    while (net.dust.length < motes) {
      net.dust.push(bgNetMote(w, h, true));
    }
    net.dust.length = motes;
  }

  // How bright a point or a grain is at this moment: 0.1 to 1, slowly; still frames use the moment 0.
  function bgNetTwinkle(item, now) {
    return 0.55 + 0.45 * Math.sin(item.phase + now * item.pace);
  }

  function bgNetMove(p) {
    const ptr = BG_NET.pointer;
    if (ptr) {
      const dx = ptr.x - p.x;
      const dy = ptr.y - p.y;
      const d = Math.sqrt(dx * dx + dy * dy);
      if (d > 1 && d < BG_NET_REACH) {
        p.vx += (dx / d) * 0.015;
        p.vy += (dy / d) * 0.015;
      }
    }
    const speed = Math.sqrt(p.vx * p.vx + p.vy * p.vy);
    if (speed > 0.9) {
      p.vx *= 0.9 / speed;
      p.vy *= 0.9 / speed;
    } else if (speed < 0.08) {
      p.vx += (Math.random() - 0.5) * 0.05;
      p.vy += (Math.random() - 0.5) * 0.05;
    }
    p.x += p.vx;
    p.y += p.vy;
    if (p.x < 0 || p.x > BG_NET.w) {
      p.vx = -p.vx;
      p.x = Math.max(0, Math.min(BG_NET.w, p.x));
    }
    if (p.y < 0 || p.y > BG_NET.h) {
      p.vy = -p.vy;
      p.y = Math.max(0, Math.min(BG_NET.h, p.y));
    }
  }

  // The dust rises and sways; a grain that leaves the top comes back from below somewhere else.
  function bgNetRise(m, now) {
    m.y -= m.rise;
    m.x += Math.sin(m.phase + now * m.pace) * 0.18;
    if (m.y < -4) {
      Object.assign(m, bgNetMote(BG_NET.w, BG_NET.h, false));
    }
  }

  function bgNetDraw(move, now) {
    const net = BG_NET;
    const ctx = net.ctx;
    const pts = net.points;
    const at = move ? now : 0;
    ctx.clearRect(0, 0, net.w, net.h);
    if (move) {
      pts.forEach(bgNetMove);
      net.dust.forEach(function (m) {
        bgNetRise(m, at);
      });
    }
    net.dust.forEach(function (m) {
      ctx.fillStyle = 'rgba(' + BG_NET_SHADES[0] + ', ' + (0.12 + 0.38 * bgNetTwinkle(m, at)).toFixed(3) + ')';
      ctx.beginPath();
      ctx.arc(m.x, m.y, m.r, 0, Math.PI * 2);
      ctx.fill();
    });
    ctx.lineWidth = 0.7;
    for (let i = 0; i < pts.length; i += 1) {
      for (let j = i + 1; j < pts.length; j += 1) {
        const dx = pts[i].x - pts[j].x;
        const dy = pts[i].y - pts[j].y;
        const d = Math.sqrt(dx * dx + dy * dy);
        if (d < BG_NET_LINK) {
          ctx.strokeStyle = 'rgba(' + BG_NET_RGB + ', ' + ((1 - d / BG_NET_LINK) * 0.34).toFixed(3) + ')';
          ctx.beginPath();
          ctx.moveTo(pts[i].x, pts[i].y);
          ctx.lineTo(pts[j].x, pts[j].y);
          ctx.stroke();
        }
      }
    }
    const ptr = net.pointer;
    if (ptr) {
      pts.forEach(function (p) {
        const d = Math.sqrt((ptr.x - p.x) * (ptr.x - p.x) + (ptr.y - p.y) * (ptr.y - p.y));
        if (d < BG_NET_REACH) {
          ctx.strokeStyle = 'rgba(' + BG_NET_RGB + ', ' + ((1 - d / BG_NET_REACH) * 0.5).toFixed(3) + ')';
          ctx.beginPath();
          ctx.moveTo(ptr.x, ptr.y);
          ctx.lineTo(p.x, p.y);
          ctx.stroke();
        }
      });
    }
    if (net.halo) {
      ctx.globalCompositeOperation = 'lighter'; // glows add up like light
      pts.forEach(function (p) {
        if (p.glows) {
          const side = p.r * 9;
          ctx.globalAlpha = bgNetTwinkle(p, at) * 0.75;
          ctx.drawImage(net.halo, p.x - side / 2, p.y - side / 2, side, side);
        }
      });
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = 'source-over';
    }
    pts.forEach(function (p) {
      ctx.fillStyle = 'rgba(' + p.shade + ', ' + (0.5 + 0.45 * bgNetTwinkle(p, at)).toFixed(3) + ')';
      ctx.beginPath();
      ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
      ctx.fill();
    });
  }

  function bgNetTick(now) {
    if (!BG_NET.running) {
      return;
    }
    BG_NET.frame = window.requestAnimationFrame(bgNetTick);
    const full = document.documentElement.classList.contains('chart-max') ||
      Boolean(document.fullscreenElement || document.webkitFullscreenElement);
    if (full || now - BG_NET.last < BG_NET_STEP) {
      return; // nothing of the background shows behind a full-screen chart
    }
    BG_NET.last = now;
    bgNetDraw(true, now);
  }

  function renderBgNetButton() {
    const button = $('bgnet-btn');
    if (!button) {
      return;
    }
    const words = BG_NET.on ? 'Хөдөлгөөнт дэвсгэр асаалттай' : 'Хөдөлгөөнт дэвсгэр унтраалттай';
    button.setAttribute('aria-pressed', BG_NET.on ? 'true' : 'false');
    setText($('bgnet-text'), words);
  }

  function syncBackgroundNet() {
    const net = BG_NET;
    if (net.canvas) {
      show(net.canvas, net.on);
      const animate = net.on && !reducedMotion();
      if (animate && !net.running) {
        net.running = true;
        net.last = 0;
        net.frame = window.requestAnimationFrame(bgNetTick);
      } else if (!animate && net.running) {
        net.running = false;
        window.cancelAnimationFrame(net.frame);
        net.frame = 0;
      }
      if (net.on && !animate) {
        bgNetDraw(false); // reduced motion: one still frame
      }
    }
    renderBgNetButton();
  }

  function onBgNetClick() {
    BG_NET.on = !BG_NET.on;
    writeStore(STORE.bgNet, BG_NET.on ? '1' : '0');
    syncBackgroundNet();
  }

  function initBackgroundNet() {
    const canvas = $('bg-net');
    const ctx = canvas && typeof canvas.getContext === 'function' ? canvas.getContext('2d') : null;
    if (ctx && typeof window.requestAnimationFrame === 'function') {
      BG_NET.canvas = canvas;
      BG_NET.ctx = ctx;
      BG_NET.halo = bgNetHalo();
      bgNetSize();
      window.addEventListener('resize', function () {
        bgNetSize();
        if (BG_NET.on && !BG_NET.running) {
          bgNetDraw(false);
        }
      }, { passive: true });
      window.addEventListener('pointermove', function (event) {
        BG_NET.pointer = event.pointerType === 'mouse' ? { x: event.clientX, y: event.clientY } : null;
      }, { passive: true });
      document.addEventListener('mouseout', function (event) {
        if (!event.relatedTarget) {
          BG_NET.pointer = null; // the mouse left the window
        }
      });
      try {
        window.matchMedia('(prefers-reduced-motion: reduce)').addEventListener('change', syncBackgroundNet);
      } catch (error) {
        /* an older browser: the choice made at load stays */
      }
    }
    syncBackgroundNet();
  }

  function renderSoundButton() {
    const button = $('sound-btn');
    const glyph = $('sound-icon');
    const words = notif.sound ? 'Дуут дохио асаалттай' : 'Дуут дохио унтраалттай';
    button.setAttribute('aria-pressed', notif.sound ? 'true' : 'false');
    button.setAttribute('aria-label', words);
    button.title = words;
    setText($('sound-text'), words);
    const name = notif.sound ? 'sound' : 'mute';
    if (glyph.getAttribute('data-icon') !== name) {
      glyph.setAttribute('data-icon', name);
      glyph.replaceChildren(icon(name, 18, 2));
    }
  }

  function askPermission() {
    return new Promise(function (resolve) {
      try {
        const result = window.Notification.requestPermission(resolve);
        if (result && typeof result.then === 'function') {
          result.then(resolve, function () {
            resolve(window.Notification.permission);
          });
        }
      } catch (error) {
        resolve('denied');
      }
    });
  }

  async function onNotifyClick() {
    const current = permission();
    if (current === 'unsupported' || current === 'insecure') {
      return;
    }
    if (current === 'granted') {
      notif.enabled = !notif.enabled;
    } else {
      const answer = await askPermission();
      notif.enabled = answer === 'granted' ? true : notif.enabled;
    }
    writeStore(STORE.notify, notif.enabled ? '1' : '0');
    renderNotifyButton();
    if (permission() === 'granted' && notif.enabled) {
      pushNotice('TradePilot AI', 'Мэдэгдэл асаалттай. Шинэ дохио гарахад энд мэдэгдэнэ.', 'tradepilot-hello');
    }
  }

  function onSoundClick() {
    notif.sound = !notif.sound;
    writeStore(STORE.sound, notif.sound ? '1' : '0');
    renderSoundButton();
    if (notif.sound) {
      beep('signal');
    }
  }

  function pushNotice(title, body, tag, closeAfterMs) {
    if (permission() !== 'granted' || !notif.enabled) {
      return false;
    }
    try {
      const notice = new window.Notification(title, { body: body, tag: tag, icon: '/static/favicon.svg', lang: 'mn' });
      if (notif.broken) {
        // It works after all (another browser version, a setting changed): forget the mark.
        notif.broken = false;
        writeStore(STORE.broken, '0');
        safe(renderNotifyButton);
      }
      notice.onclick = function () {
        try {
          window.focus();
        } catch (error) {
          /* not allowed here */
        }
        notice.close();
      };
      if (isNum(closeAfterMs) && closeAfterMs > 0) {
        // A signal's notice must not outlive the signal.
        window.setTimeout(function () {
          notice.close();
        }, Math.min(closeAfterMs, 6 * 3600 * 1000));
      }
      return true;
    } catch (error) {
      // Some mobile browsers grant the permission and then allow notifications from a
      // service worker only. The page must not go on saying that notifications are on.
      if (!notif.broken) {
        notif.broken = true;
        writeStore(STORE.broken, '1'); // for the next visit: the button must not say "on" again
        safe(renderNotifyButton);
      }
      return false;
    }
  }

  /* A short beep made here (WebAudio): only after the user has touched the page and with sound on. */
  function beep(kind) {
    if (!notif.sound || !notif.interacted) {
      return;
    }
    try {
      const Ctor = window.AudioContext || window.webkitAudioContext;
      if (!Ctor) {
        return;
      }
      if (!notif.audio) {
        notif.audio = new Ctor();
      }
      const audio = notif.audio;
      if (audio.state === 'suspended') {
        audio.resume();
      }
      const tones = kind === 'alert' ? [[440, 0, 0.28]] : [[880, 0, 0.14], [1174.66, 0.17, 0.2]];
      for (const tone of tones) {
        const start = audio.currentTime + 0.02 + tone[1];
        const oscillator = audio.createOscillator();
        const gain = audio.createGain();
        oscillator.type = 'sine';
        oscillator.frequency.value = tone[0];
        gain.gain.setValueAtTime(0.0001, start);
        gain.gain.exponentialRampToValueAtTime(0.18, start + 0.02);
        gain.gain.exponentialRampToValueAtTime(0.0001, start + tone[2]);
        oscillator.connect(gain);
        gain.connect(audio.destination);
        oscillator.start(start);
        oscillator.stop(start + tone[2] + 0.03);
      }
    } catch (error) {
      /* no sound on this device */
    }
  }

  /*
   * A word in front of the tab's title while nobody looks. Two kinds, each with an end:
   * - a new signal ("BUY XAUUSD"): shown while the card is that signal, and dropped when the
   *   signal has expired by the clock. The clock runs without ticks too, so a lost server
   *   cannot leave the word there. Hidden, not dropped, while the card is something else for a
   *   moment (the feed-down card): it is back when the same signal is on the card again.
   * - a feed alert: "stopped" stays while the ticks say the feed is down; "back to normal"
   *   goes after ALERT_FLAG_MS.
   * The signal's word comes first: an alert never takes its place.
   */
  function looking() {
    return document.visibilityState === 'visible' && document.hasFocus();
  }

  function flagSignal(text, row) {
    if (looking() || !isNum(row.time) || !isNum(row.expires_at)) {
      return;
    }
    notif.signalFlag = { text: text, time: row.time, until: row.expires_at };
    paintTitle();
  }

  function flagAlert(text, level) {
    if (looking()) {
      return;
    }
    notif.alertFlag = { text: text, down: level === 'down', wall: Date.now(), mono: performance.now() };
    paintTitle();
  }

  function clearTitle() {
    notif.signalFlag = null;
    notif.alertFlag = null;
    paintTitle();
  }

  /* Drop the flags that have ended and write the title. Called on every tick and every second. */
  function paintTitle() {
    const tick = state.tick;
    let text = null;
    const signal = notif.signalFlag;
    if (signal) {
      // The server's clock carried on by whichever of this PC's two clocks moved further.
      const now = tick && isNum(tick.now) ? tick.now + idleMs() / 1000 : null;
      if (now === null || now >= signal.until) {
        notif.signalFlag = null;
      } else if ((tick.selective_only && tick.selected_signal && tick.selected_signal.time === signal.time) ||
                 (!tick.selective_only && tick.card && tick.card.kind === 'signal' && tick.card.time === signal.time)) {
        text = signal.text;
      }
    }
    const alert = notif.alertFlag;
    if (alert) {
      const ended = alert.down
        ? Boolean(tick) && tick.feed !== 'down'
        : Math.max(Date.now() - alert.wall, performance.now() - alert.mono) >= ALERT_FLAG_MS;
      if (ended) {
        notif.alertFlag = null;
      } else if (text === null) {
        text = alert.text;
      }
    }
    const title = text === null ? notif.titleBase : text + ' · ' + notif.titleBase;
    if (document.title !== title) {
      document.title = title;
    }
  }

  /*
   * One signal, seen in the log of a snapshot or on the card of a tick: announced once, and only while it can be acted on.
   * `email` null: this run of the server did not announce it (decided again from history after a restart, or too late), so
   * neither does the page: it only counts as seen. A row without the key (an older server, a selected plan) is loud.
   */
  function noteSignal(row, now) {
    const stored = Number(readStore(STORE.signal));
    const shownElsewhere = Number.isFinite(stored) && stored >= row.time;
    notif.lastSignal = row.time;
    writeStore(STORE.signal, row.time);
    if (row.email !== null && (row.side === 'BUY' || row.side === 'SELL') && isNum(row.expires_at) && isNum(now) && row.expires_at > now) {
      signalNotice(row, now, !shownElsewhere);
    }
  }

  /*
   * While /api/state fails, the ticks still carry the signal card. A signal newer than the
   * last one seen is announced from that card, so a failing snapshot costs the log and the
   * reasons but not the notification. The snapshot that comes later finds it already seen.
   */
  function checkTickSignal() {
    const tick = state.tick;
    if (tick && tick.selective_only) {
      const row = tick.selected_signal;
      if (notif.baseline && !state.lost && tick.feed === 'ok' && row && row.selected === true &&
          isNum(row.time) && row.time > notif.lastSignal && tick.now >= row.time && tick.now - row.time < 60) {
        noteSignal(row, tick.now);
      }
      return;
    }
    const card = tick && tick.card;
    if (!notif.baseline || snapshotJob.fails === 0 || state.lost || !card || card.kind !== 'signal') {
      return;
    }
    if (isNum(card.time) && card.time > notif.lastSignal) {
      noteSignal(card, tick.now);
    }
  }

  /*
   * A new signal: the newest log row's time is greater than the last one seen.
   * The first snapshot after the page loaded only sets that baseline. The
   * baseline is also kept in localStorage so a second open tab does not show
   * the same notification again.
   */
  function checkNotifications(snap) {
    const log = Array.isArray(snap.log) ? snap.log : [];
    const alerts = Array.isArray(snap.alerts) ? snap.alerts : [];
    const selected = snap.selected_signal;
    const newest = snap.selective_only
      ? (snap.feed === 'ok' && selected && selected.selected === true && isNum(selected.time) &&
         snap.now >= selected.time && snap.now - selected.time < 60 ? selected : null)
      : (log.length && log[0] && isNum(log[0].time) ? log[0] : null);
    let newestAlert = 0;
    for (const alert of alerts) {
      if (alert && isNum(alert.time) && alert.time > newestAlert) {
        newestAlert = alert.time;
      }
    }

    if (!notif.baseline) {
      notif.baseline = true;
      notif.lastSignal = newest ? newest.time : 0;
      notif.lastAlert = newestAlert;
      writeStore(STORE.signal, notif.lastSignal);
      return;
    }

    if (newest && newest.time > notif.lastSignal) {
      noteSignal(newest, isNum(snap.now) ? snap.now : estimatedNow());
    }

    if (!snap.selective_only && newestAlert > notif.lastAlert) {
      const since = notif.lastAlert;
      notif.lastAlert = newestAlert;
      const fresh = alerts
        .filter(function (alert) {
          return alert && isNum(alert.time) && alert.time > since && (alert.level === 'down' || alert.code === 'feed_back');
        })
        .sort(function (a, b) {
          return a.time - b.time;
        });
      for (const alert of fresh) {
        const words = pick(LEVEL_WORDS, String(alert.level)) || String(alert.level);
        pushNotice('TradePilot · ' + words, String(alert.text || ''), 'tradepilot-alert-' + alert.time);
        flagAlert(words, alert.level);
      }
      if (fresh.length) {
        beep('alert');
      }
    }
  }

  /* One line of the real status for a notification: rules, backtest, news filter, AI digest. */
  function statusLine() {
    const rules = state.snap && state.snap.rules && typeof state.snap.rules === 'object' ? state.snap.rules : null;
    const parts = ['Туршилтын дүрэм'];
    const bt = rules && rules.backtest && typeof rules.backtest === 'object' ? rules.backtest : null;
    if (bt && bt.state === 'done') {
      parts.push(bt.intervals_include_zero === 'all' ? 'backtest хийгдсэн: давуу тал батлагдаагүй' : 'backtest хийгдсэн');
    }
    if (rules && rules.news_filter === 'off') {
      parts.push('мэдээний шүүлтүүр унтраалттай');
    }
    const digestWords = rules ? pick(DIGEST_STATUS_WORDS, rules.digest) : null;
    if (digestWords) {
      parts.push('AI нэгтгэл: ' + digestWords);
    }
    return parts.join(' · ');
  }

  /* How long a signal is still valid, in whole minutes rounded down (the e-mail says the same: notify.left_words). */
  function leftWords(seconds) {
    const minutes = Math.floor(seconds / 60);
    return minutes >= 1 ? minutes + ' минут үлдсэн' : '1 минут хүрэхгүй хугацаа үлдсэн';
  }

  /*
   * The notice's line on earlier signals of its side ('' for none). Nothing is asked for while the page is hidden, so the
   * rows can be hours old here: a count from such rows says from when it is, and when they show none open (or there are
   * none) a signal the server counts as one of a run says that number, and that the rest is not known.
   */
  function noticeRepeat(row, now) {
    const about = signalJournal(row);
    if (about.open && about.open.same > 0) {
      return 'Давталт: өмнөх ' + about.open.same + ' ' + row.side + ' нээлттэй (симуляц' +
        (about.fresh ? '' : ', ' + fmtStamp(about.at, now) + '-д тооцсон') + ')';
    }
    return !about.fresh && row.run > 1
      ? 'Дараалсан ' + row.run + ' дахь ' + row.side + '. Өмнөх ' + row.side + ' симуляцаар нээлттэй эсэх нь тодорхойгүй.'
      : '';
  }

  function signalNotice(row, now, withPopup) {
    const dir = row.side === 'BUY' ? 1 : -1;
    if (row.selected === true) {
      const title = state.symbol + ' · ' + row.timeframe + ' · Шалгарсан ' + row.side;
      const body = 'Симуляцын орох бүс ' + fmtPrice(row.zone_low) + '–' + fmtPrice(row.zone_high) +
        '\nОрсон үнээс SL ' + fmtSigned(-dir * row.sl_distance) + ' · TP ' + fmtSigned(dir * row.tp_distance) +
        '\n' + fmtClock(row.expires_at) + ' хүртэл хүчинтэй';
      if (withPopup) pushNotice(title, body, 'tradepilot-selected-' + row.time, (row.expires_at - now) * 1000);
      beep('signal');
      flagSignal(title, row);
      return;
    }
    // The grade the server stored for this signal; none is made up here.
    const grade = gradeTitle(row);
    const title = state.symbol + ' ' + row.side + ' · ' + (gradeLetter(row) || DASH) + ' зэрэглэл';
    // First what the reader must know before the levels: it comes late, the price has left the zone, it is a repeat.
    const card = state.tick && state.tick.card;
    const outside = card && card.kind === 'signal' && card.time === row.time && card.side === row.side && card.state === 'outside_zone';
    const body = [
      now - row.time > LATE_AFTER_S
        ? 'Хоцорсон дохио: лаа ' + Math.floor((now - row.time) / 60) + ' минутын өмнө хаагдсан, ' + leftWords(row.expires_at - now) + '.'
        : '',
      outside ? 'Ханш орох бүсээс гарсан. Хөөж орохгүй.' : '',
      noticeRepeat(row, now),
      'Орох бүс: ' + fmtPrice(row.zone_low) + ' ' + EN_DASH + ' ' + fmtPrice(row.zone_high),
      'SL ' + fmtSigned(-dir * row.sl_distance) + ' · TP ' + fmtSigned(dir * row.tp_distance) + ' (орсон үнээс)',
      fmtClock(row.expires_at) + ' хүртэл хүчинтэй',
      'Зэрэглэл ' + (grade || DASH),
      statusLine(),
    ].filter(Boolean).join('\n');
    if (withPopup) {
      pushNotice(title, body, 'tradepilot-signal-' + row.time, (row.expires_at - now) * 1000);
    }
    beep('signal');
    flagSignal(row.side + ' ' + state.symbol, row);
  }

  // ---------------------------------------------------------------- UI wiring

  /*
   * What the test e-mail's answer means, in words: [text, kind]. `answer` is postJSON's {status, data} or null,
   * `error` what it threw. A 200 whose body cannot be read, a time-out or a lost connection leave it unknown whether
   * the e-mail went out: said so, never "not sent".
   */
  function emailTestWords(answer, error) {
    if (error) {
      if (error.message === 'timeout') {
        return ['Сервер ' + Math.round(REQUEST_TIMEOUT_MS / 1000) + ' секундэд хариу өгсөнгүй: и-мэйл илгээгдсэн эсэх тодорхойгүй.', 'bad'];
      }
      return ['Сервертэй холбогдож чадсангүй: и-мэйл илгээгдсэн эсэх тодорхойгүй.', 'bad'];
    }
    if (!answer || !isNum(answer.status)) {
      return ['Хариуг уншиж чадсангүй: и-мэйл илгээгдсэн эсэх тодорхойгүй.', 'bad'];
    }
    if (answer.status === 409) {
      return ['И-мэйл тохируулаагүй байна.', 'bad'];
    }
    if (answer.status === 429) {
      // One test e-mail a minute (the server's spacing): the last one may well have gone out.
      const wait = isNum(answer.retryAfter) ? Math.max(1, Math.ceil(answer.retryAfter)) : 60;
      return ['Туршилтын и-мэйл саяхан илгээсэн. ' + wait + ' секундийн дараа дахин оролдоно уу.', 'bad'];
    }
    if (answer.status !== 200) {
      return ['Илгээж чадсангүй (алдааны код ' + answer.status + ').', 'bad'];
    }
    const data = answer.data;
    if (!data || typeof data !== 'object' || typeof data.ok !== 'boolean') {
      return ['Хариуг уншиж чадсангүй: и-мэйл илгээгдсэн эсэх тодорхойгүй.', 'bad'];
    }
    return data.ok ? ['Туршилтын бодит и-мэйл илгээгдлээ.', 'ok'] : ['И-мэйл илгээж чадсангүй. SMTP тохиргоог шалгана уу.', 'bad'];
  }

  /* «Бодит туршилтын и-мэйл илгээх»: sends a REAL e-mail to the configured address (POST /api/notify/test), through
     the shared POST helper with its time limit. Only the reader's own click sends it; no test or check presses it. */
  async function onEmailTest() {
    const button = $('email-test');
    if (button.disabled) {
      return;
    }
    button.disabled = true;
    setResult('Илгээж байна', '');
    let answer = null;
    let failure = null;
    try {
      answer = await postJSON('/api/notify/test');
    } catch (error) {
      if (error instanceof AuthError) {
        button.disabled = false;
        return;
      }
      failure = error || new Error('network');
    }
    const words = emailTestWords(answer, failure);
    setResult(words[0], words[1]);
    button.disabled = false;
  }

  async function onLogout() {
    const button = $('logout-btn');
    const words = 'Системээс гарах';
    button.disabled = true;
    try {
      const response = await fetch('/api/logout', { method: 'POST', credentials: 'same-origin', cache: 'no-store' });
      if (!response.ok) {
        throw new Error('HTTP ' + response.status);
      }
    } catch (error) {
      button.disabled = false;
      setText(button, 'Гарч чадсангүй');
      window.setTimeout(function () {
        setText(button, words);
      }, 3000);
      return;
    }
    state.leaving = true;
    closeStream();
    closeChartStream();
    if (state.leaveTimer !== null) {
      // The session had ended and the page was about to leave by itself: one navigation, this one.
      window.clearTimeout(state.leaveTimer);
      state.leaveTimer = null;
    }
    window.location.assign('/login');
  }

  // ----- screens: five hash-routed screens and the rail (the owner's UI map, 2026-12-04)

  /*
   * One page, five screens: #live «Шууд самбар» (the default), #history «Дохионы түүх», #research
   * «Судалгаа», #calendar «Календарь» and #settings «Тохиргоо». A section is found by its data-screen;
   * its id never equals the hash (the browser would jump to it). Changing screens only hides the
   * others: the streams, the snapshot and the panel polling keep running (which panels are asked for
   * follows the screen: wantsOutcomes, wantsGrades). The one chart lives on «Шууд самбар»; hidden, its
   * container is 0 px wide (autoSize) and the chart forgets its zoom, so the view is captured when the
   * screen is left and put back once the chart has its size again.
   */
  const ROUTES = ['live', 'history', 'research', 'calendar', 'settings'];
  const screens = {
    current: null, // the route on show; null before boot shows the first one
    view: null, // the chart's view captured when «Шууд самбар» was left (captureScreenView)
    shown: 0, // counts every show and leave of «Шууд самбар»: a restore still waiting for its frames is dropped
    restoring: false, // «Шууд самбар» shows and its view waits for the chart's size
    pendingView: null, // that view
    after: null, // what waits for the chart to show with its size (whenChartShown): the newest request only
  };

  /* The route a location hash asks for: a route name; null for the skip link's #main (the screen stays);
     'live' for anything else (an empty hash, an old address such as #chart or #outcomes, a typo). */
  function routeOf(hash) {
    const name = typeof hash === 'string' ? hash.replace(/^#/, '') : '';
    if (ROUTES.indexOf(name) !== -1) {
      return name;
    }
    return name === 'main' ? null : 'live';
  }

  function screenShown(name) {
    return screens.current === name;
  }

  /* What the chart shows, kept while its screen is hidden: captureView plus the zoom (span: candles in
     view), the right edge's distance from the newest candle (gap) and the timeframe. The gap is measured
     from the newest candle, not from the end of the time axis, which reaches past it (the forecast's slots). */
  function captureScreenView() {
    const view = captureView();
    if (!view) {
      return null;
    }
    const scale = chart.api.timeScale();
    const range = scale.getVisibleLogicalRange();
    const last = scale.timeToIndex(toChartTime(chart.bars[chart.bars.length - 1].time), false);
    const known = range && isNum(range.from) && isNum(range.to);
    view.span = known ? range.to - range.from : null;
    view.gap = known && isNum(last) ? range.to - last : null;
    view.tf = chart.loadedTf;
    return view;
  }

  /* Back on «Шууд самбар» with its size: the same candles at the same zoom; when nothing was kept (the chart
     was never shown, or shows another timeframe now) the view a fresh load starts with (startView: the chosen
     «Харах хүрээ», else the newest candles at the default zoom). */
  function restoreScreenView(view) {
    if (!chart.api || !chart.bars.length) {
      return;
    }
    const scale = chart.api.timeScale();
    if (!view || view.tf !== chart.loadedTf) {
      startView();
      return;
    }
    if (view.following) {
      // Following the newest candle: the same distance from it and as many candles in view as before
      // (new candles may have come meanwhile, and the 0 px wide chart did not keep the zoom).
      const last = scale.timeToIndex(toChartTime(chart.bars[chart.bars.length - 1].time), false);
      if (isNum(last) && isNum(view.span) && view.span > 0 && isNum(view.gap)) {
        scale.setVisibleLogicalRange({ from: last + view.gap - view.span, to: last + view.gap });
      } else {
        toRealTime(scale);
      }
      return;
    }
    restoreView(view);
  }

  function leaveLive() {
    screens.shown += 1; // a restore still waiting for its frames is dropped
    if (chart.menuOpen) {
      setTfMenu(false);
    }
    // Shown so briefly that its view was not put back yet: the view to keep is still the one waiting.
    screens.view = screens.restoring ? screens.pendingView : captureScreenView();
    screens.restoring = false;
    screens.pendingView = null;
    if (fs.mode) {
      leaveFull(); // after the capture: the view kept is the one the user looked at
    }
  }

  function enterLive() {
    const token = ++screens.shown;
    screens.restoring = true;
    screens.pendingView = screens.view;
    screens.view = null;
    // The browser lays the screen out and the chart takes its size (autoSize) in the next frame; the
    // view goes back in the one after, as after a change of full screen (setFullMode).
    window.requestAnimationFrame(function () {
      window.requestAnimationFrame(function () {
        if (token !== screens.shown || !screenShown('live')) {
          return;
        }
        const view = screens.pendingView;
        screens.restoring = false;
        screens.pendingView = null;
        viewRange.pending = false; // the view is put back now (startView marks it again if there is still no size)
        safe(function () {
          restoreScreenView(view);
        });
        const waiting = screens.after;
        screens.after = null;
        if (waiting) {
          safe(waiting);
        }
        safe(updatePriceLabel);
        safe(updateFollowButton);
      });
    });
  }

  /* Run fn once the chart shows with its size: at once on «Шууд самбар», else when it is shown next.
     Only the newest request waits (an older one would move the chart somewhere the user left). */
  function whenChartShown(fn) {
    if (screenShown('live') && !screens.restoring) {
      screens.after = null;
      safe(fn);
      return;
    }
    screens.after = fn;
  }

  function focusScreenTitle(name) {
    const title = document.querySelector('[data-screen="' + name + '"] .screen-title');
    if (title && typeof title.focus === 'function') {
      try {
        title.focus({ preventScroll: true });
      } catch (error) {
        title.focus();
      }
    }
    try {
      window.scrollTo({ top: 0, left: 0, behavior: 'instant' });
    } catch (error) {
      window.scrollTo(0, 0);
    }
  }

  /* Show one screen and hide the others. moveFocus: the screen's h1 takes the focus and the page goes
     to its top (a change by the reader); false at boot, where the focus stays where the browser put it. */
  function showScreen(name, moveFocus) {
    const target = ROUTES.indexOf(name) !== -1 ? name : 'live';
    const before = screens.current;
    if (target === before) {
      if (moveFocus) {
        focusScreenTitle(target);
      }
      return;
    }
    if (before === 'live') {
      safe(leaveLive);
    }
    if (before === 'history') {
      safe(function () {
        closeOutDialog(true);
      });
    }
    // The event dialog opens on «Календарь» and from the «Дараагийн мэдээ» tile: it closes with any change of screen.
    safe(function () {
      closeNewsDialog(true);
    });
    screens.current = target;
    for (const section of document.querySelectorAll('[data-screen]')) {
      const on = section.getAttribute('data-screen') === target;
      if (section.hidden === on) {
        section.hidden = !on;
      }
    }
    for (const link of document.querySelectorAll('[data-route]')) {
      if (link.getAttribute('data-route') === target) {
        link.setAttribute('aria-current', 'page');
      } else {
        link.removeAttribute('aria-current');
      }
    }
    if (moveFocus) {
      focusScreenTitle(target);
    }
    if (target === 'live' && before !== null) {
      safe(enterLive); // at boot the chart is made on a screen already on show: nothing to put back
    }
    if (target === 'settings') {
      safe(loadMt5List); // the MT5 readings list loads when «Тохиргоо» opens
      safe(renderDataStatus);
    }
    safe(panelTick); // a panel this screen shows is asked for now, not at the next second
  }

  /* Go to a screen as a link does: through the address, so Back returns to the screen before. */
  function goToScreen(name) {
    if (routeOf(window.location.hash) === name) {
      showScreen(name, true);
      return;
    }
    window.location.hash = name;
  }

  function replaceHash(name) {
    try {
      window.history.replaceState(window.history.state, '', '#' + name);
    } catch (error) {
      /* the address stays as it was; the screen on show is still the right one */
    }
  }

  function onHashChange() {
    const hash = window.location.hash;
    const name = routeOf(hash);
    if (name === null) {
      return; // the skip link's #main: the screen on show stays
    }
    if (hash !== '' && hash !== '#' + name) {
      replaceHash(name); // an old or unknown address: «Шууд самбар»
    }
    showScreen(name, true);
  }

  /* A history row picked: «Шууд самбар» opens and the chart moves to that signal and draws its levels.
     options.autoTf: the interval may change to one that holds the signal's time (focusAfterLoad). */
  function showOnChart(row, options) {
    if (!focusRowOf(row)) {
      return;
    }
    const autoTf = Boolean(options && options.autoTf);
    whenChartShown(function () {
      focusSignal(row, autoTf);
    });
    if (!screenShown('live')) {
      goToScreen('live');
    }
  }

  function initScreens() {
    const asked = routeOf(window.location.hash);
    const name = asked === null ? 'live' : asked;
    if (window.location.hash !== '' && window.location.hash !== '#' + name) {
      replaceHash(name);
    }
    showScreen(name, false);
    window.addEventListener('hashchange', onHashChange);
    safe(function () {
      // The skip link: the focus moves to the main column; the address and the screen stay.
      const skip = document.querySelector('.skip-link');
      if (skip) {
        skip.addEventListener('click', function (event) {
          const main = $('main');
          if (main) {
            event.preventDefault();
            main.focus();
          }
        });
      }
    });
    safe(function () {
      // The rail link of the screen on show changes no address (no hashchange): back to its top and title.
      for (const link of document.querySelectorAll('[data-route]')) {
        link.addEventListener('click', function (event) {
          const route = link.getAttribute('data-route');
          if (route === screens.current && routeOf(window.location.hash) === route) {
            event.preventDefault();
            focusScreenTitle(route);
          }
        });
      }
    });
  }

  // ----- one build for the page, its script and its stylesheet

  /*
   * The server reads the page files once at start-up and stamps their build id into the page
   * (<meta name="tp-build">) and into /api/state "build". A tab opened before a restart with new files
   * keeps the old script: when the two differ, the page says so with a reload button. It never reloads
   * by itself (the reader may be in the middle of something).
   */
  function pageBuild() {
    const meta = document.querySelector('meta[name="tp-build"]');
    const value = meta ? meta.getAttribute('content') : null;
    return typeof value === 'string' ? value.trim() : '';
  }

  /* Both builds must be known: a page or a server without a build id is never called out of date. */
  function buildDiffers(page, server) {
    return typeof page === 'string' && page !== '' && typeof server === 'string' && server !== '' && page !== server;
  }

  const PAGE_BUILD = pageBuild();

  function renderBuild() {
    const snap = state.snap;
    show($('build-banner'), Boolean(snap) && buildDiffers(PAGE_BUILD, snap.build));
  }

  function wire() {
    safe(wirePanels); // before wireTimeframes: its Esc handler must still see an open menu
    safe(wireTimeframes);
    safe(function () {
      // Every «Дахин оролдох»: the keyboard stays near it when its panel is drawn again (keepRetryFocus).
      document.addEventListener('click', onRetryClick, true);
    });
    safe(function () {
      on('notify-btn', 'click', onNotifyClick);
      on('sound-btn', 'click', onSoundClick);
      on('bgnet-btn', 'click', onBgNetClick);
      on('logout-btn', 'click', onLogout);
      on('email-test', 'click', onEmailTest); // sends a real e-mail: only the reader's own click
      on('chart-follow', 'click', onFollowClick);
      on('build-reload', 'click', function () {
        window.location.reload();
      });
    });

    safe(initBackgroundNet);

    safe(function () {
      const touched = function () {
        notif.interacted = true;
        window.removeEventListener('pointerdown', touched, true);
        window.removeEventListener('keydown', touched, true);
      };
      window.addEventListener('pointerdown', touched, true);
      window.addEventListener('keydown', touched, true);
    });

    safe(function () {
      window.addEventListener('focus', clearTitle);
      document.addEventListener('visibilitychange', function () {
        if (document.visibilityState !== 'visible') {
          if (live.hiddenSince === null) {
            live.hiddenSince = Date.now(); // the chart stream is given back if it stays hidden (awayLong)
          }
          return;
        }
        live.hiddenSince = null;
        if (document.hasFocus()) {
          clearTitle();
        }
        requestCandles(); // the page was away: load the candles again
        if (state.tick && state.tick.v !== state.snapV) {
          refreshSnapshot();
        }
        checkStream();
        safe(checkChartStream);
        safe(renderNotifyButton);
      });
      window.addEventListener('online', function () {
        checkStream();
        safe(checkChartStream);
      });
      window.addEventListener('pagehide', function (event) {
        if (!event.persisted) {
          closeStream();
          closeChartStream();
        }
      });
      window.addEventListener('pageshow', function (event) {
        if (event.persisted && !state.leaving) {
          stream.broken = true;
          checkStream();
          safe(checkChartStream);
        }
      });
    });
  }

  // ----- «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» (GET /api/vol-cone-now, docs/WEB.md "The cone that follows the present")

  /*
   * The cone's model version 3: one band for the close one trading day later, its shape from the daily file and its width
   * from this feed's last 74 trading days. Its own model, records and log, never added to the cards of versions 1 and 2.
   * Before its text is frozen and its one back-test has run the page shows nothing of it. When that back-test failed, or
   * its own log has taken the band off, one line under version 2's card says so (#volcone-now-line) and no band is ever
   * drawn. The card shows figures only together with a band. Every number is the server's; the model's constants that the
   * words name are checked against the core by test_page_volcone_now. A view only: it never feeds the signal rule, a card,
   * a notification or the chart.
   */
  const NOWCONE_EVERY_MS = 60000;
  const NOWCONE_STATUSES = ['ready', 'stale', 'market_closed', 'warming_up', 'unavailable', 'not_passed', 'taken_off'];
  const NOWCONE_NEED = 75; // day prices behind a width
  const NOWCONE_RATIO = [2 / 3, 3 / 2]; // small below the first, large above the second
  const NOWCONE_LIMITS = { '68': [0.58, 0.78], '95': [0.9, 1] }; // the figures of 2026 and of the feed's test are bad outside
  const NOWCONE_STOP = { n: 60, '68': 30, '95': 51 }; // a full block with that many or fewer inside takes the band off
  const NOWCONE_RIVALS = ['all', '10y', 'late'];
  const NOWCONE_SIZES = { small: 'Хөдөлгөөн бага үед', middle: 'Хөдөлгөөн дунд үед', large: 'Хөдөлгөөн их үед' };
  const NOWCONE_WORDS = {
    // Why there is no band, where dayConeState has no words of its own for it.
    why: {
      history_too_short: 'Өдрийн түүхийн файл дахь түүх хэт богино тул хүрээ тооцоогүй.',
      log_unavailable: 'Шууд бүртгэлийг уншиж чадсангүй. Хүрээг хассан эсэхийг мэдэхгүй тул харуулахгүй.',
      invalid_record: 'Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй. Тиймээс хүрээг харуулахгүй.',
      other_model: 'Түүхэн шалгалтын бүртгэл өөр загварынх: ашиглаагүй. Тиймээс хүрээг харуулахгүй.',
      other_file: 'Түүхэн шалгалтыг өөр файл дээр хийсэн: ашиглаагүй. Тиймээс хүрээг харуулахгүй.',
      other_prereg: 'Түүхэн шалгалтын бүртгэл өөр урьдчилсан бүртгэлийнх: ашиглаагүй. Тиймээс хүрээг харуулахгүй.',
    },
    // Why the feed gives no width (size.reason), from the answer's own size.
    size: {
      not_verified: function (size) {
        return 'Өргөнийг тооцох ' + fmtDateTime(size.t0) + '-ийн үнэ серверийн бүртгэлд хараахан бүрэн ороогүй тул хүрээ гаргаагүй. Бүртгэл нөхөгдмөгц гарна.';
      },
      no_candle: function (size, next) {
        return fmtDateTime(size.t0) + '-д эх үүсвэрт хаалтын үнэ байгаагүй тул өргөнийг тооцоогүй.' + (next ? ' Дараагийн тооцоо: ' + next + '.' : '');
      },
      too_few_days: function (size) {
        return 'Өргөнийг тооцоход 75 арилжааны өдрийн үнэ хэрэгтэй: 75 өдрөөс ' + size.have + ' нь цугларсан.';
      },
      days_missing: function () {
        return 'Сүүлийн 75 өдрийн үнийн дунд 3-аас олон арилжааны өдөр дутуу тул өргөнийг тооцоогүй.';
      },
      implausible_move: function () {
        return 'Өдрийн үнүүдийн дунд нэг өдөрт 25%-иас их зөрсөн үнэ байгаа тул өргөнийг тооцоогүй: үнэ буруу байж магадгүй.';
      },
      no_movement: function () {
        return 'Сүүлийн 74 өдөрт үнэ огт хөдлөөгүй гэж бүртгэгдсэн тул өргөнийг тооцоогүй.';
      },
    },
    // The four conditions of the one back-test (verdict.failed).
    failed: {
      average: 'бүх өдрийн дундаж хувь тогтоосон хязгаарт байгаа нь батлагдаагүй',
      sizes: 'хөдөлгөөн бага, дунд, их үеийн аль нэгд хувь нь хязгаараас гарсан',
      years: 'хангалттай олон жилд хувь нь хязгаарт байгаагүй',
      rivals: 'өмнөх хүрээнүүдээс, эсвэл хуучирсан хэмжээтэй өөрөөсөө илүү нь батлагдаагүй',
    },
    side: { narrow: 'хэт нарийн', wide: 'хэт өргөн' },
  };
  const nowCone = {
    key: '',
    // want: the feed of the request on its way (pollNowCone).
    job: { data: null, seq: 0, busy: false, at: 0, error: null, retryAt: 0, fail: 0, okServer: null, want: '' },
  };

  function nowConeLive(body) {
    return body.status === 'ready' || body.status === 'stale';
  }

  /* T0: 04:00 UTC of a day. */
  function nowConeIsT0(value) {
    return volconeInt(value) && value % 86400 === 14400;
  }

  /* The present size: null, a value with its word (the one its ratio gives), or a reason. */
  function nowConeSizeOk(size) {
    if (size === null) {
      return true;
    }
    if (!dayConeObject(size) || typeof size.available !== 'boolean' || !nowConeIsT0(size.t0) || !nowConeIsT0(size.next_t0) ||
        size.next_t0 <= size.t0 || size.need !== NOWCONE_NEED || !volconeInt(size.have) || size.have > size.need) {
      return false;
    }
    if (!size.available) {
      return dayConeText(size.reason) && size.value === null && size.ratio === null && size.word === null;
    }
    return size.reason === null && size.have === size.need && isNum(size.value) && size.value > 0 &&
      (size.ratio === null ? size.word === null : isNum(size.ratio) && size.ratio > 0 &&
        size.word === (size.ratio < NOWCONE_RATIO[0] ? 'small' : size.ratio > NOWCONE_RATIO[1] ? 'large' : 'usual'));
  }

  /* The verdict of the accepted record: null without one, else the known names of what failed, none on a pass. */
  function nowConeVerdictOk(verdict, accepted) {
    if (!accepted) {
      return verdict === null;
    }
    return dayConeObject(verdict) && Array.isArray(verdict.failed) && verdict.passed === (verdict.failed.length === 0) &&
      verdict.failed.every(function (name, i) { return pick(NOWCONE_WORDS.failed, name) && verdict.failed.indexOf(name) === i; });
  }

  /* Why the band is gone for good: a block the stop rule reads as failed, or the gate's evaluation. */
  function nowConeOffOk(off) {
    return dayConeObject(off) && volconeHitsOk(off) && off.n > 0 && volconeInt(off.at) && dayConeText(off.source) &&
      dayConeText(off.symbol) && (off.by === 'gate' || (off.by === 'stop' && off.n === NOWCONE_STOP.n &&
        (off.inside68 <= NOWCONE_STOP['68'] || off.inside95 <= NOWCONE_STOP['95'])));
  }

  /* The answer's own fields. The key, the accepted record, its verdict, what took the band off and the status belong
     together: a band only with a key, a record that passed, a size and nothing that took it off. */
  function nowConeHeadOk(body) {
    const live = nowConeLive(body);
    const prereg = body.prereg;
    const file = body.record_file;
    const gate = body.gate;
    if (body.model_version !== 3 || body.model !== 'volcone-now' || !dayConeText(body.calendar) ||
        !(body.status === 'stale' || body.status === 'unavailable' ? dayConeText(body.reason) : body.reason === null) ||
        !(body.opens_at === null || (body.status === 'market_closed' && volconeInt(body.opens_at))) ||
        !dayConeOr(body.next_origin, volconeInt) || !dayConeObject(gate) || !volconeInt(gate.min_scored) || gate.min_scored === 0 ||
        !volconeInt(gate.min_weeks) || gate.min_weeks === 0) {
      return false;
    }
    if (!dayConeObject(prereg) || !dayConeText(prereg.file) || !dayConeOr(prereg.reason, dayConeText) ||
        !(prereg.sha256 === null || (typeof prereg.sha256 === 'string' && /^[0-9a-f]{64}$/.test(prereg.sha256) && prereg.reason === null)) ||
        !dayConeObject(file) || typeof file.available !== 'boolean' || (file.available && prereg.sha256 === null) ||
        !dayConeOr(file.reason, dayConeText) || !dayConeOr(file.generated_at, volconeInt) || !dayConeOr(file.data_sha256, dayConeText) ||
        !dayConeOr(file.data_last_date, dayConeText)) {
      return false;
    }
    if (!nowConeVerdictOk(body.verdict, file.available) || !nowConeSizeOk(body.size) || (body.size !== null && !file.available) ||
        !dayConeOr(body.off, nowConeOffOk) || (body.status === 'not_passed') !== (file.available && !body.verdict.passed)) {
      return false;
    }
    if (pick(NOWCONE_WORDS.size, body.reason) && (body.size === null || body.size.reason !== body.reason)) {
      return false; // the words for it are made from the size
    }
    if (body.status === 'taken_off') {
      return file.available && body.off !== null;
    }
    return !live || (file.available && body.off === null && body.size !== null && body.size.available);
  }

  /* A band: its start on the day of the size, two points, five prices in order. Without one every field of it is empty. */
  function nowConeBandOk(body) {
    if (!nowConeLive(body)) {
      return ['as_of', 'anchor', 'end_time', 'end', 'first_date', 'last_date', 'broke'].every(function (key) { return body[key] === null; }) &&
        Array.isArray(body.points) && body.points.length === 0 && body.samples === 0;
    }
    return volconeInt(body.as_of) && body.as_of % 900 === 0 && body.size.t0 <= body.as_of && body.as_of < body.size.next_t0 &&
      isNum(body.anchor) && body.anchor > 0 && typeof body.broke === 'boolean' && volconeInt(body.samples) && body.samples > 0 &&
      dayConeIsDate(body.first_date) && dayConeIsDate(body.last_date) && body.first_date < body.last_date &&
      dayConePointsOk(body, { sessions: 1, end_time: body.end_time }, { points: body.points, end: body.end });
  }

  /* The counts of the walk, or of its part of 2026. */
  function nowConePartOk(part) {
    return volconeTallyOk(part) && part.n > 0 && volconeInt(part.since) && volconeInt(part.last) && part.since <= part.last;
  }

  function nowConeWalkOk(walk) {
    const sizes = Object.keys(NOWCONE_SIZES);
    return nowConePartOk(walk) && Array.isArray(walk.interval68) && Array.isArray(walk.interval95) && dayConeYearsOk(walk.by_year, walk) &&
      walk.blocks === Object.keys(walk.by_year).length && dayConeObject(walk.years) && volconeInt(walk.years.held) &&
      volconeInt(walk.years.judged) && walk.years.held <= walk.years.judged && walk.years.judged <= walk.blocks &&
      dayConeHas(walk.sizes, sizes) && sizes.every(function (name) { return volconeHitsOk(walk.sizes[name]); }) &&
      ['n', 'inside68', 'inside95'].every(function (key) {
        return sizes.reduce(function (sum, name) { return sum + walk.sizes[name][key]; }, 0) === walk[key];
      }) &&
      dayConeHas(walk.rivals, NOWCONE_RIVALS) && NOWCONE_RIVALS.every(function (name) {
        const rival = walk.rivals[name];
        const pair = rival.interval; // of a ratio: its ends may lie above 1
        return volconeInt(rival.n) && rival.n > 0 && isNum(rival.ratio) && rival.ratio > 0 && Array.isArray(pair) && pair.length === 2 &&
          pair.every(isNum) && pair[0] > 0 && pair[0] <= pair[1];
      });
  }

  /* The four records: the walk and its 2026 are there with the accepted record only, the feed's test never without it. */
  function nowConeRecordOk(body) {
    const record = body.record;
    const accepted = body.record_file.available;
    return dayConeHas(record, ['walk', 'recent', 'transfer', 'forward']) &&
      ['walk', 'recent'].every(function (name) {
        const part = record[name];
        return part.available === accepted && (!accepted ? dayConeOr(part.reason, dayConeText)
          : part.reason === null && (name === 'walk' ? nowConeWalkOk(part) : nowConePartOk(part)));
      }) &&
      dayConeRecordOk(record.transfer, 'transfer', body.gate) && dayConeRecordOk(record.forward, 'forward', body.gate) &&
      (accepted || (!record.transfer.available && !record.forward.available));
  }

  /* Whether some counts are bad, and to which side (core.volcone_now.off_side). */
  function nowConeSide(part) {
    const share = function (band) { return part['inside' + band] / part.n; };
    if (part.n === 0) {
      return null;
    }
    return share('68') < NOWCONE_LIMITS['68'][0] || share('95') < NOWCONE_LIMITS['95'][0] ? 'narrow'
      : share('68') > NOWCONE_LIMITS['68'][1] ? 'wide' : null;
  }

  /* A warning is the one its counts give. With a band it may be missing only once the forward log has its evaluation. */
  function nowConeWarningsOk(body) {
    const forward = body.record.forward;
    const needed = nowConeLive(body) && forward.available && forward.evaluation === null;
    return dayConeObject(body.warnings) && ['recent', 'transfer'].every(function (name) {
      const part = body.record[name];
      const due = part.available ? nowConeSide(part) : null;
      return body.warnings[name] === due || (body.warnings[name] === null && !needed);
    });
  }

  /* A GET /api/vol-cone-now answer checked before anything is drawn from it (its shape: VolConeNowService.block); anything
     else throws (a failure, never empty). A reason the page does not know is not a failure: it gets neutral words. */
  function readNowCone(body) {
    const refuse = function (why) {
      throw new Error('now cone: ' + why);
    };
    if (!dayConeObject(body) || !dayConeObject(body.feed)) {
      refuse('not the expected answer');
    }
    if (body.feed.source !== state.source.name || body.feed.symbol !== state.source.symbol || body.feed.timeframe !== 'M15') {
      refuse('another feed');
    }
    if (NOWCONE_STATUSES.indexOf(body.status) === -1) {
      refuse('unknown status');
    }
    if (!nowConeHeadOk(body)) {
      refuse('head');
    }
    if (!dayConeFileOk(body.data, nowConeLive(body))) {
      refuse('daily file');
    }
    if (!nowConeBandOk(body)) {
      refuse('band');
    }
    if (!nowConeRecordOk(body)) {
      refuse('record');
    }
    if (!nowConeWarningsOk(body)) {
      refuse('warnings');
    }
    return body;
  }

  /* Where an answer speaks: on the card, in the line under version 2's card, or nowhere ('': the text is not frozen, its
     one back-test has not run, or the server has not looked yet). */
  function nowConePlace(body) {
    if (body.status === 'not_passed' || body.status === 'taken_off') {
      return 'line';
    }
    return body.reason === 'no_prereg' || body.reason === 'no_record' || (body.status === 'warming_up' && body.prereg.sha256 === null)
      ? '' : 'card';
  }

  /* When the next width is worked out; '' for an old answer whose next T0 has passed (its feed has been away since). */
  function nowConeNext(body) {
    return body.size.next_t0 === body.next_origin ? dayConeWhen(body.next_origin) : '';
  }

  /* Why there is no band. */
  function nowConeWhy(body) {
    const size = pick(NOWCONE_WORDS.size, body.reason);
    return size ? size(body.size, nowConeNext(body)) : pick(NOWCONE_WORDS.why, body.reason) || dayConeState(body);
  }

  /* How large the moves are now, and beside the usual size when the server could compare the two. */
  function nowConeSizeWords(size) {
    const words = 'Сүүлийн 74 арилжааны өдөрт (15 орчим долоо хоног) алт өдөрт дунджаар ' + (100 * size.value).toFixed(2) +
      '% хөдөлсөн, дээш, доошийг ялгалгүй. Ойрын өдрүүд илүү нөлөөтэй.';
    if (size.word === null) {
      return words;
    }
    return words + ' Энэ нь 1975 оноос хойшхи ердийн ' + (size.word === 'large' ? 'хэмжээнээс ' + size.ratio.toFixed(1) + ' дахин их.'
      : size.word === 'small' ? 'хэмжээнээс бага: ердийнхийн ' + (100 * size.ratio).toFixed(0) + '% орчим.' : 'хэмжээтэй ойролцоо.');
  }

  /* Why the band was taken off for good. The counts may be another feed's: it is off on every feed, and they say whose. */
  function nowConeOffWords(off) {
    const inside = '68%-ийн хүрээнд ' + fmtCount(off.inside68) + ', 95%-ийн хүрээнд ' + fmtCount(off.inside95) + ' нь багтсан. ';
    const other = off.source !== state.source.name || off.symbol !== state.source.symbol;
    return 'Энэ хүрээг ' + fmtDate(off.at) + '-нд бүрмөсөн хассан: ' + (off.by === 'stop'
      ? off.n + ' хаалтаас ' + inside + 'Үлдээхийн тулд 30-аас болон 51-ээс олон байх ёстой байсан.'
      : 'бодит цагийн бүртгэлийн ' + fmtCount(off.n) + ' хаалтаас ' + inside + 'Дүгнэлт: хүрээ хэт нарийн.') +
      (other ? ' Энэ тоо өөр эх үүсвэрийнх: ' + (pick(SOURCE_NAMES, off.source) || off.source) + ' ' + off.symbol + '.' : '');
  }

  /* The line under version 2's card: what became of this model, under its own name, then the size of the moves now. */
  function nowConeLine(body) {
    const first = el('p');
    first.append(el('strong', null, 'Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл.'), ' ' + (body.status === 'taken_off'
      ? nowConeOffWords(body.off)
      : 'Одоогийн хэлбэлзлийг дагадаг шинэ хүрээг түүхэн үнэ дээр нэг удаа шалгасан. Шаардлага хангаагүй: ' +
        body.verdict.failed.map(function (name) { return NOWCONE_WORDS.failed[name]; }).join('; ') +
        '. Тиймээс харуулахгүй, тоог нь өөрчилж дахин шалгахгүй.'));
    return body.size === null || !body.size.available ? [first]
      : [first, el('p', null, nowConeSizeWords(body.size) + ' Тооцсон: ' + dayConeWhen(body.size.t0) + '.')];
  }

  function nowConeYear(seconds) {
    return dayConeRowDate(seconds).slice(0, 4);
  }

  /* The sentences above the band: an old band, bad figures of 2026 or of the feed's test, a close outside since T0, an old
     file. Without a band: why there is none. */
  function nowConeNotes(body) {
    if (!nowConeLive(body)) {
      return [el('div', 'empty', nowConeWhy(body))];
    }
    const lines = body.status === 'stale' ? [dayConeState(body)] : [];
    const list = [['recent', nowConeYear(body.record.recent.last) + ' онд'], ['transfer', 'манай эх үүсвэрийн үнээр шалгахад']];
    for (const item of list) {
      const side = body.warnings[item[0]];
      if (side !== null) {
        const part = body.record[item[0]];
        const share = function (hit) {
          return part.n < VOLCONE_MIN_PCT_N ? hit + ' / ' + part.n : (100 * hit / part.n).toFixed(1) + '%';
        };
        lines.push('Анхаар: ' + item[1] + ' 68%-ийн хүрээнд хаалтын ' + share(part.inside68) + ', 95%-ийн хүрээнд ' + share(part.inside95) +
          ' нь багтсан (' + fmtCount(part.n) + ' өдөр): хүрээ ' + NOWCONE_WORDS.side[side] + ' байсан.');
      }
    }
    if (body.broke) {
      const at = fmtStamp(body.size.t0, body.as_of); // with its date when the band starts on another day than T0
      const next = nowConeNext(body);
      lines.push(at + ' цагаас хойш ханш ' + at + '-ийн үнээс тооцсон 95%-ийн хүрээнээс гарсан. Энэ хөдөлгөөн өргөнд хараахан ороогүй тул ' +
        'одоо харагдаж байгаа хүрээ хэтэрхий нарийн байж магадгүй.' + (next ? ' Дараагийн тооцоо: ' + next + '.' : ''));
    }
    if (body.data.old) {
      lines.push('Өдрийн түүхийн файл ' + fmtCount(body.data.age_days) + ' өдөр хуучин: дахин татаж оруулах цаг болсон.');
    }
    return lines.map(function (line) { return el('p', 'tone-warn', line); });
  }

  /* The prices of version 2's 1-day band of the whole history, from the answer its card holds: only of the same start. */
  function nowConeOlder(body) {
    const old = dayCone.job.data;
    if (!old || old.as_of !== body.as_of || old.feed.source !== body.feed.source || old.feed.symbol !== body.feed.symbol) {
      return null;
    }
    return old.horizons['1d'].models.all.end;
  }

  /*
   * One upright bar for the close one trading day later: the 95% band faint, the 68% band strong, the start a dot, and
   * version 2's 95% band a thin dashed line round it. Nothing joins the start and the bar: what the price does in between
   * is not known here. One hue, words instead of arrows and no middle: the model says nothing about a direction.
   */
  function renderNowConePlot(host, body, older) {
    const top = 14;
    const bottom = 168;
    const start = 64;
    const at = 172; // the middle of the bar
    const end = body.end;
    const range = function (a, b) { return fmtPrice(a) + '–' + fmtPrice(b); };
    const day = WEEKDAYS[shifted(body.end_time).getUTCDay()];
    const label = day + ' ' + fmtDay(body.end_time) + ': 68% ' + range(end.p16, end.p84) + ', 95% ' + range(end.p025, end.p975) + '.' +
      (older ? ' Бүх түүхийн 95%-ийн хүрээ: ' + range(older.p025, older.p975) + '.' : '');
    const svg = volconeSvg('svg', { viewBox: '0 0 360 206', role: 'img', focusable: 'false' });
    svg.setAttribute('aria-label', 'Нэг арилжааны өдрийн дараах хаалтын хүрээ, суурь үнэ ' + fmtPrice(body.anchor) + '. ' + label);
    let lo = Math.min(body.anchor, end.p025, older ? older.p025 : end.p025);
    let hi = Math.max(body.anchor, end.p975, older ? older.p975 : end.p975);
    const pad = (hi - lo) * 0.04 || body.anchor * 0.001;
    lo -= pad;
    hi += pad;
    const y = function (price) { return top + (bottom - top) * (hi - price) / (hi - lo); };
    const text = function (x, height, words, more) {
      svg.appendChild(volconeSvg('text', Object.assign({ x: x, y: height.toFixed(1), fill: COLOR.muted, 'font-size': 11 }, more), words));
    };
    const box = function (width, low, high, more) {
      const height = Math.max(1, y(low) - y(high));
      svg.appendChild(volconeSvg('rect', Object.assign({ x: at - width / 2, y: y(high).toFixed(1), width: width, height: height.toFixed(1) }, more)));
    };
    svg.appendChild(volconeSvg('circle', { cx: start, cy: y(body.anchor).toFixed(1), r: 4, fill: COLOR.accent }));
    text(start, y(body.anchor) - 9, fmtPrice(body.anchor), { 'text-anchor': 'middle' });
    box(28, end.p025, end.p975, { fill: COLOR.accent, 'fill-opacity': '0.22', stroke: COLOR.accent, 'stroke-width': 1, 'data-band': '95' });
    box(28, end.p16, end.p84, { fill: COLOR.accent, 'fill-opacity': '0.55', 'data-band': '68' });
    if (older) {
      box(42, older.p025, older.p975, { fill: 'none', stroke: COLOR.zone, 'stroke-width': 1, 'stroke-dasharray': '4 3', 'data-band': 'older' });
    }
    for (const mark of [[start, 'Суурь', body.as_of], [at, day, body.end_time]]) {
      text(mark[0], 186, mark[1], { 'text-anchor': 'middle' });
      text(mark[0], 200, fmtDay(mark[2]), { 'text-anchor': 'middle', fill: COLOR.dim });
    }
    // The words beside the bar, top to bottom, pushed apart where its edges are close and kept inside the picture.
    const names = [['p975', '95% дээд '], ['p84', '68% дээд '], ['p16', '68% доод '], ['p025', '95% доод ']];
    const ys = names.map(function (name) { return y(end[name[0]]) + 4; });
    for (let i = 1; i < ys.length; i += 1) {
      ys[i] = Math.max(ys[i], ys[i - 1] + 13);
    }
    for (let i = ys.length - 1, floor = bottom + 4; i >= 0; i -= 1, floor -= 13) {
      ys[i] = Math.min(ys[i], floor);
    }
    names.forEach(function (name, i) { text(at + 29, ys[i], name[1] + fmtPrice(end[name[0]]), { 'data-label': name[0] }); });
    host.replaceChildren(svg);
  }

  /*
   * One cell of the record table: closed inside (with its rate and interval) and, under it, inside all the way, each with
   * its own number of cases. The running forward log is counts only until its one evaluation, as version 2's.
   */
  function nowConeCell(part, band, running) {
    const td = cell('');
    const count = function (hit, n) {
      return running && n > 0 ? fmtCount(hit) + ' / ' + fmtCount(n) : volconeCount(hit, n);
    };
    td.appendChild(el('div', null, count(part['inside' + band], part.n)));
    if (part.n >= VOLCONE_MIN_PCT_N && Array.isArray(part['interval' + band])) {
      td.appendChild(dayConeInterval(part['interval' + band], part['inside' + band], part.n, VOLCONE_BANDS[band][2]));
    }
    if (part.n > 0) {
      td.appendChild(el('div', 'nowcone-stayed', 'бүх хугацаанд дотор: ' +
        (part.n_path > 0 ? count(part['stayed' + band], part.n_path) : 'бүх лаа нь бүтэн мөр алга')));
    }
    return td;
  }

  /* The record table's rows: the walk, its 2026, the test on this feed, the forward log's evaluation once it is there, and the log. */
  function nowConeRecordRows(record) {
    const walk = record.walk;
    const e = record.forward.available ? record.forward.evaluation : null;
    const list = [
      ['Түүхэн шалгалт (' + nowConeYear(walk.since) + '–' + nowConeYear(walk.last) + ' он)', walk],
      [nowConeYear(record.recent.last) + ' он (дүгнэлтэд ороогүй)', record.recent],
      [sourceFull() + ' дээр шалгасан (туршилтын, дүгнэлтгүй)', record.transfer],
    ];
    if (e) {
      list.push(['Шууд бүртгэлийн дүгнэлт (' + fmtDate(e.evaluated_at) + ', ' + fmtCount(e.weeks) + ' долоо хоног)', e]);
    }
    list.push(['Шууд бүртгэл', record.forward]);
    return list.map(function (item) {
      const tr = el('tr');
      const part = item[1];
      tr.appendChild(dayConeHeadCell(item[0]));
      if (part.available === false) {
        const why = cell('', pick(DAYCONE_WORDS.record, part.reason) || 'Бүртгэл одоогоор алга.');
        why.colSpan = 2;
        tr.appendChild(why);
      } else {
        tr.append.apply(tr, Object.keys(VOLCONE_BANDS).map(function (band) {
          return part === e ? dayConeCell(e, band, 'evaluation') : nowConeCell(part, band, part === record.forward);
        }));
      }
      return tr;
    });
  }

  /* The lines under the record table: each record's period, and where the forward log stands on its way to its evaluation. */
  function nowConeRecordLines(body) {
    const walk = body.record.walk;
    const transfer = body.record.transfer;
    const forward = body.record.forward;
    const made = body.record_file.generated_at;
    const lines = ['Түүхэн шалгалт: ' + dayConeRowDate(walk.since) + '–' + dayConeRowDate(walk.last) + ', ' + fmtCount(walk.blocks) + ' жил' +
      (made === null ? '' : '; ' + fmtDateTime(made) + '-нд нэг удаа тооцсон') + '. ' + fmtCount(walk.years.judged) + ' жилээс ' +
      fmtCount(walk.years.held) + ' жилд нь 68%-ийн хүрээнд хаалтын 58–78% нь багтсан.'];
    if (transfer.available && transfer.last !== null) {
      const left = dayConeOpenRows(transfer);
      lines.push(sourceFull() + ' дээр шалгасан хугацаа: ' + fmtDate(transfer.since) + '–' + fmtDate(transfer.last) + (left ? '; ' + left : '') + '.');
    }
    if (!forward.available) {
      return lines;
    }
    const open = dayConeOpenRows(forward);
    const e = forward.evaluation;
    lines.push((forward.since === null ? 'Шууд бүртгэл: мөр хараахан алга.'
      : 'Шууд бүртгэл: ' + fmtDateTime(forward.since) + '-ээс' + (open ? '; ' + open : '') + '.') +
      (body.next_origin === null ? '' : ' Дараагийн бичлэг: ' + dayConeWhen(body.next_origin) + '.'));
    if (e) {
      const waiting = dayConeOpenRows(e);
      lines.push('Дүгнэлтийг ' + fmtDate(e.last_as_of) + ' хүртэл эхэлсэн ' + fmtCount(e.n) + ' үнэлэгдсэн мөрөөр нэг удаа гаргасан' +
        (waiting ? ' (тэр үед ' + waiting + ')' : '') + '. Энэ дүгнэлт зөвхөн бүртгэлийн хугацаанд хамаарна.');
    } else if (forward.gate_met) {
      lines.push('Урьдчилан тогтоосон босгод хүрсэн (' + fmtCount(forward.n) + ' үнэлэгдсэн, ' + fmtCount(forward.blocks) +
        ' долоо хоног): дүгнэлтийг сервер дараагийн шинэчлэлээр нэг удаа гаргана.');
    } else {
      lines.push('Шууд бүртгэлээс дүгнэлт хийхэд эрт: ' + fmtCount(forward.n) + ' / ' + fmtCount(body.gate.min_scored) + ' үнэлэгдсэн, ' +
        fmtCount(forward.blocks) + ' / ' + fmtCount(body.gate.min_weeks) + ' долоо хоног. Босгод хүрэх хүртэл зөвхөн тоог харуулна.');
    }
    const others = forward.other_versions + forward.other_prereg;
    if (others > 0) {
      lines.push('Өөр хувилбар эсвэл өөр урьдчилсан бүртгэлийн ' + fmtCount(others) + ' мөр энд тоологдоогүй.');
    }
    return lines;
  }

  function nowConeFill(id, nodes) {
    const host = $(id);
    host.replaceChildren.apply(host, nodes);
  }

  /* Everything that is shown with a band and only with one. */
  function renderNowConeBand(body, older) {
    const size = body.size;
    const file = body.data;
    const next = nowConeNext(body);
    const walk = body.record.walk;
    const note = function (line) { return el('p', 'panel-note', line); };
    setText($('volcone-now-size'), nowConeSizeWords(size));
    renderNowConePlot($('volcone-now-plot'), body, older);
    setText($('volcone-now-older'), older ? 'Тасархай шугам: бүх түүхийн 95%-ийн хүрээ (одоогийн хэлбэлзлийг тооцдоггүй).' : '');
    show($('volcone-now-older'), Boolean(older));
    nowConeFill('volcone-now-edges', Object.keys(VOLCONE_BANDS).map(function (band) {
      const tr = el('tr');
      tr.appendChild(dayConeHeadCell(band + '%'));
      for (const edge of VOLCONE_BANDS[band].slice(0, 2)) {
        tr.appendChild(cell('num', dayConePrice(body.end[edge], body.anchor)));
      }
      return tr;
    }));
    nowConeFill('volcone-now-lines', [
      'Суурь үнэ: ' + sourceFull() + ' M15 хаалт ' + dayConeWhen(body.as_of) + ' · ' + fmtPrice(body.anchor) + '. Төгсөх (1 арилжааны өдрийн дараа): ' +
        dayConeWhen(body.end_time) + ' ' + tzText() + '.',
      'Өргөн: ' + sourceFull() + ', ' + fmtDateTime(size.t0) + '-д тооцсон' + (next ? '; дараагийн тооцоо: ' + next : '') + '. Хэлбэр: ' +
        (pick(DAYCONE_WORDS.source, file.source) || file.source) + ', ' + file.symbol + ' spot, өдрийн хаалт, ' + dayConeDate(body.first_date) + ' – ' +
        dayConeDate(body.last_date) + ', ' + fmtCount(body.samples) + ' өөрчлөлт.',
    ].map(note));
    setText($('volcone-now-when'), 'Өргөнийг арилжааны өдөр бүр ' + (state.offset === 8 ? 'Улаанбаатарын' : tzText()) + ' цагаар ' +
      fmtClock(size.t0) + '-д нэг удаа тооцно. Том хөдөлгөөнийг урьдчилж мэдэхгүй: хүрээ дараа нь л өргөсөж, шуурга намжсаны дараа хэдэн ' +
      'долоо хоног хэтэрхий өргөн байж болно.');
    nowConeFill('volcone-now-rows', nowConeRecordRows(body.record));
    nowConeFill('volcone-now-record-lines', nowConeRecordLines(body).map(note));
    const parts = Object.keys(NOWCONE_SIZES).map(function (name) { return [NOWCONE_SIZES[name], walk.sizes[name]]; })
      .concat(Object.keys(walk.by_year).sort().reverse().map(function (year) { return [year, walk.by_year[year]]; }));
    nowConeFill('volcone-now-part-rows', parts.map(function (part) {
      const tr = el('tr');
      tr.append(dayConeHeadCell(part[0]), cell('num', volconeCount(part[1].inside68, part[1].n)), cell('num', volconeCount(part[1].inside95, part[1].n)));
      return tr;
    }));
  }

  /*
   * The card and the line from nowCone.job. Redrawn only when what they say has changed (version 2's band of the same
   * start is part of it; the time of the last good answer only while a failure shows it). A drawing that broke off is
   * tried again. The regions that take the keyboard and the folds stay the same nodes.
   */
  function renderNowCone() {
    const card = $('volcone-now');
    const line = $('volcone-now-line');
    if (!card || !line) {
      return;
    }
    const job = nowCone.job;
    // Nothing of an answer of another feed is drawn.
    const held = job.data && job.data.feed.source === state.source.name && job.data.feed.symbol === state.source.symbol ? job.data : null;
    const band = held !== null && nowConeLive(held);
    const older = band ? nowConeOlder(held) : null;
    const key = JSON.stringify([held, older, job.error, job.error ? [job.okServer, dayIndex(estimatedNow())] : null, state.offset,
      state.source.name, state.source.symbol]);
    if (key === nowCone.key) {
      return;
    }
    nowCone.key = '';
    const place = held ? nowConePlace(held) : job.error ? 'card' : '';
    const nodes = [];
    if (place && job.error) {
      nodes.push(held ? staleNode(job, 'Одоогийн хэлбэлзлийн мэдээлэл шинэчлэгдсэнгүй.')
        : panelErrorNode(job, 'Одоогийн хэлбэлзлийн хүрээг авч чадсангүй.'));
    }
    if (place && held) {
      nodes.push.apply(nodes, place === 'line' ? nowConeLine(held) : nowConeNotes(held));
    }
    // A part that is put away is emptied too: no number of an earlier answer stays in the page.
    nowConeFill('volcone-now-note', place === 'card' ? nodes : []);
    show($('volcone-now-note'), place === 'card' && nodes.length > 0);
    nowConeFill('volcone-now-line', place === 'line' ? nodes : []);
    $('volcone-now-body').classList.toggle('is-stale', band && Boolean(job.error || held.status === 'stale'));
    if (band) {
      renderNowConeBand(held, older);
    } else {
      ['size', 'plot', 'older', 'edges', 'lines', 'when', 'rows', 'record-lines', 'part-rows'].forEach(function (id) {
        dayConeClear('volcone-now-' + id);
      });
    }
    show($('volcone-now-band'), band);
    show(card, place === 'card');
    show(line, place === 'line');
    nowCone.key = key; // only now: a drawing that threw is not taken for done
  }

  /* From panelTick, as pollDayCone: while «Шууд самбар» shows and the feed is known, every NOWCONE_EVERY_MS (and after an
     M15 close), at once when the answer held is of another feed. */
  function pollNowCone() {
    safe(renderNowCone);
    const job = nowCone.job;
    if (state.leaving || !screenShown('live') || !state.source.name) {
      return;
    }
    const want = state.source.name + '|' + state.source.symbol;
    if (job.busy && job.want === want) {
      return; // the answer for this feed is on its way
    }
    const moved = job.busy || (job.data !== null && job.data.feed.source + '|' + job.data.feed.symbol !== want);
    if (moved ? job.retryAt && Date.now() < job.retryAt : !panelDue(job, NOWCONE_EVERY_MS)) {
      return;
    }
    job.want = want;
    runPanelJob(job, '/api/vol-cone-now', function (body) {
      job.data = readNowCone(body);
    }).then(renderNowCone);
  }

  // ----- «Хэлбэлзлийн хүрээ · Урт хугацаа» (GET /api/vol-cone-daily, docs/WEB.md "The long-lookback cone")

  /*
   * The cone's model version 2: bands for the ends of the next 1 and 5 trading days, from the percentage changes of the
   * owner's daily spot file, put on this feed's last M15 close. Its own model and its own three records (the registered
   * walk on the daily rows, the exploratory test on this feed's candles, the forward log), never added to the panel
   * above it. Every number is the server's; a rate is worked out only from VOLCONE_MIN_PCT_N rows on, and never for the
   * running forward log (counts only until its one frozen evaluation). Without the key of the frozen pre-registration
   * no band and no record is drawn. A view only: it never feeds the signal rule, a card, a notification or the chart.
   * One answer holds both horizons and both histories, so the two switches never ask again.
   */
  const DAYCONE_HORIZONS = { '1d': 1, '5d': 5 }; // trading days (core/volcone_daily.py HORIZONS)
  const DAYCONE_LOOKBACKS = ['all', '10y'];
  const DAYCONE_STATUSES = ['ready', 'stale', 'market_closed', 'warming_up', 'unavailable'];
  const DAYCONE_STORE = { horizon: 'tradepilot.volconeDaily.horizon', lookback: 'tradepilot.volconeDaily.lookback' };
  const DAYCONE_EVERY_MS = 60000;
  const DAYCONE_WORDS = {
    // Why there is no band (status "unavailable", reason); file_expired and invalid_file have more to say (dayConeState).
    why: {
      no_prereg: 'Энэ загварын урьдчилсан бүртгэл батлагдаагүй тул хүрээг хараахан тооцоогүй. Батлагдах хүртэл хүрээ, бүртгэлийн аль ч тоо энд гарахгүй.',
      prereg_changed: 'Урьдчилсан бүртгэл эсвэл тооцооны код өөрчлөгдсөн тул хүрээг харуулахгүй. Бүртгэлийн тоо ч мөн адил харагдахгүй.',
      code_changed: 'Урьдчилсан бүртгэл эсвэл тооцооны код өөрчлөгдсөн тул хүрээг харуулахгүй. Бүртгэлийн тоо ч мөн адил харагдахгүй.',
      frozen_later: 'Урьдчилсан бүртгэл батлагдсан ч хүчинтэй болох цаг нь хараахан болоогүй: тэр цаг хүртэл хүрээ тооцохгүй, бүртгэл эхлэхгүй.',
      no_file: 'Өдрийн түүхийн файл алга.',
      feed_down: 'Ханшийн урсгал тасарсан тул хүрээ тавих суурь үнэ алга.',
      feed_late: 'Ханшийн урсгал хоцорч байгаа тул хүрээ тавих суурь үнэ хараахан алга.',
      feed_not_running: 'Шууд урсгал ажиллахгүй байгаа тул хүрээ тавих суурь үнэ алга.',
      no_candles: 'Эх үүсвэрийн M15 лаа одоогоор алга: хүрээ тавих суурь үнэ байхгүй.',
      failed: 'Сервер хүрээг тооцоолж чадсангүй.',
    },
    // Why this history has no band while the other one may have (horizons.<h>.models.<l>.reason).
    model: {
      history_too_short: 'Файлын түүх сонгосон хугацаанд хүрэхгүй тул энэ түүхээр хүрээ тооцоогүй.',
      too_few_separate: 'Давхцахгүй үе цөөн тул энэ түүхээр хүрээ тооцоогүй.',
      too_few_samples: 'Түүхэн өөрчлөлт цөөн тул энэ түүхээр хүрээ тооцоогүй.',
    },
    // Why a record is not shown (record.<walk | transfer | forward>.reason): words, never a number.
    record: {
      no_record: 'Түүхэн шалгалтын бүртгэл алга.',
      invalid_record: 'Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй.',
      other_model: 'Түүхэн шалгалтын бүртгэл өөр загварынх: ашиглаагүй.',
      other_file: 'Түүхэн шалгалтыг өөр файл дээр хийсэн: ашиглаагүй.',
      other_prereg: 'Түүхэн шалгалтын бүртгэл өөр урьдчилсан бүртгэлийнх: ашиглаагүй.',
      not_measured: 'Энэ эх үүсвэр дээр хараахан шалгаагүй.',
      other_feed: 'Өөр эх үүсвэр дээр шалгасан тоо: энд харуулахгүй.',
      log_unavailable: 'Шууд бүртгэлийг уншиж чадсангүй.',
      no_prereg: 'Урьдчилсан бүртгэл батлагдаагүй: бүртгэл эхлээгүй.',
      prereg_changed: 'Урьдчилсан бүртгэл эсвэл код өөрчлөгдсөн: бүртгэлийг харуулахгүй.',
      code_changed: 'Урьдчилсан бүртгэл эсвэл код өөрчлөгдсөн: бүртгэлийг харуулахгүй.',
      frozen_later: 'Урьдчилсан бүртгэлийн цаг болоогүй: бүртгэл эхлээгүй.',
    },
    // The forward log's verdict speaks of its own period only (the walk's three words are VOLCONE_WORDS.verdict).
    verdict: {
      ok: 'бүртгэлийн хугацаанд нэрлэсэн хувиас ялгаа илрээгүй',
      narrow: 'бүртгэлийн хугацаанд нарийн байсан',
      wide: 'бүртгэлийн хугацаанд өргөн байсан',
    },
    scope: 'Энэ дүгнэлт зөвхөн бүртгэлийн хугацаанд хамаарна. Хэлбэлзэл их, бага үе удаан үргэлжилдэг тул урт хугацаанд зөв хүрээ ч нэгээс гурван жилийн бүртгэлд нарийн эсвэл өргөн гарах нь элбэг. Шууд бүртгэлийн дөрвөн цуваа ч нэг л үнийн түүхээс гарсан тул бие биеэ батлахгүй.',
    source: { 'investing.com': 'Investing.com' },
  };
  const dayCone = {
    horizon: storedChoice(DAYCONE_STORE.horizon, Object.keys(DAYCONE_HORIZONS), '1d'),
    lookback: storedChoice(DAYCONE_STORE.lookback, DAYCONE_LOOKBACKS, 'all'),
    key: '',
    // want: the feed of the request on its way (pollDayCone).
    job: { data: null, seq: 0, busy: false, at: 0, error: null, retryAt: 0, fail: 0, okServer: null, want: '' },
  };

  function dayConeObject(value) {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
  }

  /* A code or a name the server gave: a string with something in it. */
  function dayConeText(value) {
    return typeof value === 'string' && value !== '';
  }

  function dayConeOr(value, test) {
    return value === null || test(value);
  }

  function dayConeIsDate(value) {
    return typeof value === 'string' && /^[0-9]{4}-[0-9]{2}-[0-9]{2}$/.test(value);
  }

  /* An object with exactly these keys, each an object of its own. */
  function dayConeHas(table, names) {
    return dayConeObject(table) && Object.keys(table).length === names.length && names.every(function (name) {
      return dayConeObject(pick(table, name));
    });
  }

  /* The counts by calendar year add up to the whole. */
  function dayConeYearsOk(years, whole) {
    if (!dayConeObject(years)) {
      return false;
    }
    const names = Object.keys(years);
    return names.every(function (year) { return /^[0-9]{4}$/.test(year) && volconeHitsOk(years[year]); }) &&
      ['n', 'inside68', 'inside95'].every(function (key) {
        return names.reduce(function (sum, year) { return sum + years[year][key]; }, 0) === whole[key];
      });
  }

  /* Both intervals are there and each verdict is the one its interval gives (core.volcone.band_verdict). */
  function dayConeVerdictsOk(part) {
    return Object.keys(VOLCONE_BANDS).every(function (band) {
      const pair = part['interval' + band];
      const nominal = VOLCONE_BANDS[band][2];
      return Array.isArray(pair) && volconeIntervalOk(pair) &&
        part['verdict' + band] === (pair[1] < nominal ? 'narrow' : pair[0] > nominal ? 'wide' : 'ok');
    });
  }

  /* The forward log's one frozen evaluation: made on rows the log still holds, at or above the gate. */
  function dayConeEvaluationOk(e, forward, gate) {
    return dayConeObject(e) && volconeHitsOk(e) && volconeInt(e.weeks) && volconeInt(e.pending) &&
      volconeInt(e.unscorable) && volconeInt(e.evaluated_at) && volconeInt(e.last_as_of) && e.last_as_of < e.evaluated_at &&
      e.n >= gate.min_scored && e.weeks >= gate.min_weeks && e.n <= forward.n && e.weeks <= forward.blocks &&
      dayConeYearsOk(e.by_year, e) && dayConeVerdictsOk(e);
  }

  /* One record of one series ("walk", "transfer" or "forward"): its counts, or not available with a reason (null only
     before the server's first check). Only the walk and the evaluation have a verdict. */
  function dayConeRecordOk(r, kind, gate) {
    if (!dayConeObject(r) || typeof r.available !== 'boolean') {
      return false;
    }
    if (!r.available) {
      return dayConeOr(r.reason, dayConeText);
    }
    if (r.reason !== null || r.block !== (kind === 'walk' ? 'year' : 'week') || !volconeTallyOk(r) ||
        !['rows', 'pending', 'unscorable', 'blocks'].every(function (key) { return volconeInt(r[key]); }) ||
        r.n + r.pending + r.unscorable !== r.rows || r.blocks > r.n || (r.n > 0 && r.blocks === 0) ||
        !dayConeYearsOk(r.by_year, r) || !dayConeOr(r.since, Number.isSafeInteger) || !dayConeOr(r.last, Number.isSafeInteger) ||
        (r.since === null) !== (r.rows === 0) || (r.last === null) !== (r.n === 0) || (r.last !== null && r.last < r.since)) {
      return false;
    }
    if (kind === 'walk') {
      return dayConeVerdictsOk(r);
    }
    if (r.verdict68 !== null || r.verdict95 !== null) {
      return false;
    }
    if (kind === 'transfer') { // intervals from 12 weeks on, null before: a missing one would stop the drawing half way
      return dayConeOr(r.interval68, Array.isArray) && dayConeOr(r.interval95, Array.isArray);
    }
    return r.interval68 === null && r.interval95 === null && volconeInt(r.other_versions) && volconeInt(r.other_prereg) &&
      r.gate_met === (r.n >= gate.min_scored && r.blocks >= gate.min_weeks) &&
      dayConeOr(r.evaluation, function (e) { return dayConeEvaluationOk(e, r, gate); });
  }

  /* A band: one point per trading day from the start on, whole days later each, five prices above 0 in order, all equal
     to the anchor at the start; "end" is the last point. */
  function dayConePointsOk(body, part, model) {
    const points = model.points;
    if (!Array.isArray(points) || points.length !== part.sessions + 1) {
      return false;
    }
    let before = null;
    for (let k = 0; k < points.length; k += 1) {
      const p = points[k];
      if (!dayConeObject(p) || p.step !== k || !Number.isSafeInteger(p.time) || (p.time - body.as_of) % 86400 !== 0 ||
          (k === 0 ? p.time !== body.as_of : p.time <= before)) {
        return false;
      }
      before = p.time;
      for (let i = 0; i < VOLCONE_PRICES.length; i += 1) {
        const value = p[VOLCONE_PRICES[i]];
        if (!isNum(value) || value <= 0 || (i > 0 && value < p[VOLCONE_PRICES[i - 1]]) || (k === 0 && value !== body.anchor)) {
          return false;
        }
      }
    }
    const last = points[points.length - 1];
    return last.time === part.end_time && dayConeObject(model.end) && VOLCONE_PRICES.every(function (key) {
      return model.end[key] === last[key];
    });
  }

  function dayConeModelOk(body, part, model, live) {
    if (typeof model.available !== 'boolean' || !volconeInt(model.samples) || !volconeInt(model.separate) ||
        !dayConeOr(model.first_date, dayConeIsDate) || !dayConeOr(model.last_date, dayConeIsDate)) {
      return false;
    }
    if (!model.available) {
      return dayConeText(model.reason) && Array.isArray(model.points) && model.points.length === 0 && model.end === null;
    }
    return live && model.reason === null && model.samples > 0 && model.separate > 0 && model.first_date !== null &&
      model.last_date !== null && model.first_date < model.last_date && dayConePointsOk(body, part, model);
  }

  /* The daily file's facts: dates and counts only. With a band every fact is there. */
  function dayConeFileOk(file, live) {
    return dayConeObject(file) && dayConeText(file.source) && dayConeText(file.symbol) && file.timeframe === 'D1' &&
      ['reason', 'detail', 'sha256'].every(function (key) { return dayConeOr(file[key], dayConeText); }) &&
      ['rows', 'used_rows', 'sunday_rows', 'first_year', 'age_days'].every(function (key) { return dayConeOr(file[key], volconeInt); }) &&
      ['first_date', 'last_date'].every(function (key) { return dayConeOr(file[key], dayConeIsDate); }) &&
      dayConeOr(file.old, function (value) { return typeof value === 'boolean'; }) &&
      (!live || ['sha256', 'first_year', 'first_date', 'last_date', 'age_days', 'old'].every(function (key) { return file[key] !== null; }));
  }

  /* The answer's own fields: a band (its start and price) with "ready" and "stale" only, a reason with "stale" and
     "unavailable" only, the opening time with "market_closed" only; and no band without the pre-registration's key. */
  function dayConeHeadOk(body, live) {
    const prereg = body.prereg;
    const file = body.record_file;
    return body.model_version === 2 && body.model === 'volcone-daily' && dayConeText(body.calendar) &&
      (body.status === 'stale' || body.status === 'unavailable' ? dayConeText(body.reason) : body.reason === null) &&
      (live ? Number.isSafeInteger(body.as_of) && body.as_of > 0 && body.as_of % 900 === 0 && isNum(body.anchor) && body.anchor > 0
        : body.as_of === null && body.anchor === null) &&
      (body.opens_at === null || (body.status === 'market_closed' && volconeInt(body.opens_at))) &&
      dayConeObject(prereg) && dayConeText(prereg.file) && dayConeOr(prereg.reason, dayConeText) &&
      (prereg.sha256 === null ? !live : typeof prereg.sha256 === 'string' && /^[0-9a-f]{64}$/.test(prereg.sha256) && prereg.reason === null) &&
      dayConeObject(file) && typeof file.available === 'boolean' && dayConeOr(file.reason, dayConeText) &&
      dayConeOr(file.generated_at, volconeInt) && dayConeOr(file.data_sha256, dayConeText) && dayConeOr(file.data_last_date, dayConeText);
  }

  /* A GET /api/vol-cone-daily answer checked before anything is drawn from it (its shape: VolConeDailyService.block);
     anything else throws (a failure, never empty). A reason the page does not know is not a failure: it gets neutral
     words. */
  function readDayCone(body) {
    const refuse = function (why) {
      throw new Error('day cone: ' + why);
    };
    if (!dayConeObject(body) || !dayConeObject(body.feed)) {
      refuse('not the expected answer');
    }
    if (body.feed.source !== state.source.name || body.feed.symbol !== state.source.symbol || body.feed.timeframe !== 'M15') {
      refuse('another feed');
    }
    if (DAYCONE_STATUSES.indexOf(body.status) === -1) {
      refuse('unknown status');
    }
    const live = body.status === 'ready' || body.status === 'stale';
    if (!dayConeHeadOk(body, live)) {
      refuse('head');
    }
    if (!dayConeFileOk(body.data, live)) {
      refuse('daily file');
    }
    const names = Object.keys(DAYCONE_HORIZONS);
    if (!dayConeHas(body.horizons, names)) {
      refuse('not the two horizons');
    }
    let bands = 0;
    for (const name of names) {
      const part = body.horizons[name];
      const gate = part.gate;
      if (part.sessions !== DAYCONE_HORIZONS[name] || !dayConeOr(part.next_origin, volconeInt) || !dayConeObject(gate) ||
          !volconeInt(gate.min_scored) || gate.min_scored === 0 || !volconeInt(gate.min_weeks) || gate.min_weeks === 0 ||
          (live ? !Number.isSafeInteger(part.end_time) || part.end_time < body.as_of + part.sessions * 86400 : part.end_time !== null)) {
        refuse(name + ': horizon');
      }
      if (!dayConeHas(part.models, DAYCONE_LOOKBACKS)) {
        refuse(name + ': not the two histories');
      }
      for (const lookback of DAYCONE_LOOKBACKS) {
        const model = part.models[lookback];
        if (!dayConeModelOk(body, part, model, live)) {
          refuse(name + ' ' + lookback + ': model');
        }
        bands += model.available ? 1 : 0;
        const record = model.record;
        if (!dayConeHas(record, ['walk', 'transfer', 'forward']) || !Object.keys(record).every(function (kind) {
          return dayConeRecordOk(record[kind], kind, gate) && (body.prereg.sha256 !== null || !record[kind].available);
        })) {
          refuse(name + ' ' + lookback + ': record');
        }
      }
    }
    if (live && bands === 0) {
      refuse('no band');
    }
    return body;
  }

  /* «2026.12.22 12:00 (Мягмар)»: always with its date, so the words stay true however long the answer is on show. */
  function dayConeWhen(seconds) {
    return fmtDateTime(seconds) + ' (' + WEEKDAYS[shifted(seconds).getUTCDay()] + ')';
  }

  /* A date of the daily file («2026-12-21»), and the date of a walk's row (its as_of is that date at 00:00 UTC). */
  function dayConeDate(text) {
    return text.replace(/-/g, '.');
  }

  function dayConeRowDate(seconds) {
    return dayConeDate(new Date(seconds * 1000).toISOString().slice(0, 10));
  }

  /* «3642.00 (−0.22%)»: a price of the band and how far it is from the anchor, for a price of another quote. */
  function dayConePrice(price, anchor) {
    return fmtPrice(price) + ' (' + fmtSigned(100 * (price / anchor - 1), 2) + '%)';
  }

  /* Why there is no band, or that the band is of an old close: the status and its reason in words. */
  function dayConeState(body) {
    const file = body.data;
    if (body.status === 'warming_up') {
      return 'Хүрээг бэлдэж байна: серверийн эхний тооцоо эсвэл зах зээл нээгдсэний дараах эхний M15 хаалтыг хүлээж байна.';
    }
    if (body.status === 'market_closed') {
      return 'Зах зээл хаалттай: өдрийн файлд амралтын өдрийн үнэ байхгүй тул хүрээ тооцохгүй.' +
        (body.opens_at === null ? '' : ' Нээгдэх: ' + dayConeWhen(body.opens_at) + '.');
    }
    if (body.status === 'stale') {
      const why = pick(VOLCONE_WORDS.down, body.reason);
      return 'Ханшийн мэдээлэл хоцорсон: доорх хүрээ ' + fmtDateTime(body.as_of) + '-ийн хаалтынх.' + (why ? ' ' + why : '');
    }
    if (body.reason === 'file_expired') {
      return 'Өдрийн түүхийн файл ' + (file.age_days === null ? 'хэт' : fmtCount(file.age_days) + ' өдөр') +
        ' хуучирсан тул хүрээ тооцохгүй: дахин татаж оруулна уу.';
    }
    if (body.reason === 'invalid_file') {
      if (file.reason === 'unreadable') {
        return 'Өдрийн түүхийн файл байгаа ч сервер нээж чадсангүй: өөр программ (жишээ нь Excel) түгжсэн байж магадгүй. Файлыг солих шаардлагагүй, сервер дахин оролдоно.';
      }
      return file.reason === null
        ? 'Өдрийн түүхийн файл дахь түүх хэт богино тул хүрээ тооцоогүй.'
        : 'Өдрийн түүхийн файлыг уншиж чадсангүй: файлыг дахин татаж оруулна уу.';
    }
    return pick(DAYCONE_WORDS.why, body.reason) || 'Хүрээ одоогоор алга: сервер энэ хуудасны мэдэхгүй шалтгаан хэлсэн.';
  }

  function dayConeModelWords(model) {
    const words = pick(DAYCONE_WORDS.model, model.reason) || 'Энэ түүхээр хүрээ одоогоор алга.';
    const count = { too_few_separate: model.separate, too_few_samples: model.samples };
    return volconeInt(pick(count, model.reason)) ? words + ' Файлд байгаа нь: ' + fmtCount(count[model.reason]) + '.' : words;
  }

  /* The line of an interval: «завсар 65.1–71.2%». Where every row (or none) fell inside, the draws have nothing to
     differ in and the ends meet at 1 (or 0): that is said in words, instead of a figure that reads as certainty.
     ``nominal``: the band's nominal share. An end just beside it is never rounded onto it (94.98%, not 95.0%): the
     interval would contradict the verdict under it. */
  function dayConeInterval(pair, hit, n, nominal) {
    if (hit === n) {
      return el('div', null, 'бүх мөр дотор хаагдсан тул завсар гараагүй: баталгаа биш');
    }
    if (hit === 0) {
      return el('div', null, 'нэг ч мөр дотор хаагдаагүй тул завсар гараагүй: баталгаа биш');
    }
    if (pair[0] >= 1 || pair[1] <= 0) {
      return el('div', null, 'завсар гараагүй: баталгаа биш');
    }
    let digits = pair[0] > 0.999 || pair[1] < 0.001 ? 3 : 1; // never rounded to a whole 100 or 0
    while (digits < 4 && pair.some(function (end) {
      return end !== nominal && (end * 100).toFixed(digits) === (nominal * 100).toFixed(digits);
    })) {
      digits += 1;
    }
    const line = el('div');
    line.append('завсар ', el('span', 'daycone-range', (pair[0] * 100).toFixed(digits) + '–' + (pair[1] * 100).toFixed(digits) + '%'));
    return line;
  }

  /*
   * One cell of the record table, a line for each thing it says. kind 'walk', 'transfer' or 'evaluation': the count
   * closed inside with its rate, its interval and (not for the transfer test) its verdict, all of them only from
   * VOLCONE_MIN_PCT_N rows on. 'inside' and 'stayed': the running forward log, counts only; 'stayed' counts only the
   * rows whose path has every candle (n_path), and says so in words when none has.
   */
  function dayConeCell(part, band, kind) {
    const td = cell('');
    if (kind === 'inside' || kind === 'stayed') {
      const n = kind === 'stayed' ? part.n_path : part.n;
      td.textContent = n > 0 ? fmtCount(part[kind + band]) + ' / ' + fmtCount(n)
        : part.n > 0 ? 'бүх лаа нь бүтэн мөр алга' : volconeCount(0, 0);
      return td;
    }
    const hit = part['inside' + band];
    td.appendChild(el('div', null, volconeCount(hit, part.n)));
    if (part.n >= VOLCONE_MIN_PCT_N && part['interval' + band] !== null) {
      td.appendChild(dayConeInterval(part['interval' + band], hit, part.n, VOLCONE_BANDS[band][2]));
      const verdict = kind === 'evaluation' ? DAYCONE_WORDS.verdict : VOLCONE_WORDS.verdict;
      if (part['verdict' + band] !== null) {
        td.appendChild(el('div', 'daycone-verdict', verdict[part['verdict' + band]]));
      }
    }
    return td;
  }

  function dayConeHeadCell(text) {
    const th = el('th', null, text);
    th.scope = 'row';
    return th;
  }

  /* The record table's rows: the walk, the test on this feed, the forward log and (once frozen) its evaluation. */
  function dayConeRecordRows(record) {
    const forward = record.forward;
    const e = forward.available ? forward.evaluation : null;
    const list = [
      ['Түүхэн шалгалт (spot өдрийн)', record.walk, 'walk'],
      [sourceFull() + ' дээр шалгасан (туршилтын, дүгнэлтгүй)', record.transfer, 'transfer'],
    ];
    if (e) {
      list.push(['Шууд бүртгэлийн дүгнэлт (' + fmtDate(e.evaluated_at) + ', ' + fmtCount(e.weeks) + ' долоо хоног)', e, 'evaluation']);
    }
    list.push([forward.available ? 'Шууд бүртгэл: хаалт дотор' : 'Шууд бүртгэл', forward, 'inside']);
    if (forward.available) {
      list.push(['Шууд бүртгэл: бүх хугацаанд дотор', forward, 'stayed']);
    }
    return list.map(function (item) {
      const tr = el('tr');
      tr.appendChild(dayConeHeadCell(item[0]));
      if (item[2] !== 'evaluation' && !item[1].available) {
        const why = cell('', pick(DAYCONE_WORDS.record, item[1].reason) || 'Бүртгэл одоогоор алга.');
        why.colSpan = 2;
        tr.appendChild(why);
      } else {
        tr.append(dayConeCell(item[1], '68', item[2]), dayConeCell(item[1], '95', item[2]));
      }
      return tr;
    });
  }

  /* Rows that wait or could not be scored, named beside a count; '' when there is none. */
  function dayConeOpenRows(part) {
    const words = [];
    if (part.pending > 0) {
      words.push('хүлээгдэж буй ' + fmtCount(part.pending));
    }
    if (part.unscorable > 0) {
      words.push('үнэлэх боломжгүй ' + fmtCount(part.unscorable));
    }
    return words.join(', ');
  }

  /* The lines under the record table: each record's period, that the four walks share one price history, and where the
     forward log stands on its way to the one evaluation. */
  function dayConeRecordLines(body, part, model) {
    const lines = [];
    const walk = model.record.walk;
    const transfer = model.record.transfer;
    const forward = model.record.forward;
    if (walk.available) {
      const made = body.record_file.generated_at;
      lines.push('Түүхэн шалгалт: ' + dayConeRowDate(walk.since) + '–' + dayConeRowDate(walk.last) + ', ' + fmtCount(walk.blocks) + ' жил' +
        (made === null ? '' : '; ' + fmtDateTime(made) + '-нд тооцсон') +
        '. Дөрвөн цуваа нэг л үнийн түүхээс гарсан тул бие биеэ батлахгүй.');
    }
    if (transfer.available && transfer.since !== null) {
      const left = dayConeOpenRows(transfer);
      lines.push(sourceFull() + ' дээр шалгасан хугацаа: ' + fmtDate(transfer.since) + '–' +
        (transfer.last === null ? DASH : fmtDate(transfer.last)) + (left ? '; ' + left : '') + '.');
    }
    if (!forward.available) {
      return lines;
    }
    const open = dayConeOpenRows(forward);
    // the server writes no forward row for a history without a band, so no next record is announced for it
    lines.push((forward.since === null ? 'Шууд бүртгэл: мөр хараахан алга.' : 'Шууд бүртгэл: ' + fmtDateTime(forward.since) + '-ээс' +
      (open ? '; ' + open : '') + '.') +
      (model.available && part.next_origin !== null ? ' Дараагийн бичлэг: ' + dayConeWhen(part.next_origin) + '.' : ''));
    if (forward.n_path < forward.n) {
      lines.push('Лаа дутуу ' + fmtCount(forward.n - forward.n_path) + ' мөрийг «бүх хугацаанд дотор» гэсэн тоонд оруулаагүй.');
    }
    const e = forward.evaluation;
    if (e) {
      const waiting = dayConeOpenRows(e);
      lines.push('Дүгнэлтийг ' + fmtDate(e.last_as_of) + ' хүртэл эхэлсэн ' + fmtCount(e.n) + ' үнэлэгдсэн мөрөөр нэг удаа гаргасан' +
        (waiting ? ' (тэр үед ' + waiting + ')' : '') + '. ' + DAYCONE_WORDS.scope);
    } else if (forward.gate_met) {
      lines.push('Урьдчилан тогтоосон босгод хүрсэн (' + fmtCount(forward.n) + ' үнэлэгдсэн, ' + fmtCount(forward.blocks) +
        ' долоо хоног): дүгнэлтийг сервер дараагийн шинэчлэлээр нэг удаа гаргана.');
    } else {
      lines.push('Шууд бүртгэлээс дүгнэлт хийхэд эрт: ' + fmtCount(forward.n) + ' / ' + fmtCount(part.gate.min_scored) + ' үнэлэгдсэн, ' +
        fmtCount(forward.blocks) + ' / ' + fmtCount(part.gate.min_weeks) + ' долоо хоног. Босгод хүрэх хүртэл зөвхөн тоог харуулна.');
    }
    const others = forward.other_versions + forward.other_prereg;
    if (others > 0) {
      lines.push('Өөр хувилбар эсвэл өөр урьдчилсан бүртгэлийн ' + fmtCount(others) + ' мөр энд тоологдоогүй.');
    }
    return lines;
  }

  /*
   * One upright bar for the end of each trading day: the 95% band faint, the 68% band strong, the median a tick across,
   * and the anchor a dot at the start. Nothing joins them: what the price does in between is not known here. One hue, so
   * neither side reads as a direction; the words beside the last bar, the note and the label carry the meaning. One
   * height scale for every choice, from all the bands of the answer: turning a switch shows how much wider 5 days are
   * than 1 and how much the band depends on the history.
   */
  function renderDayConePlot(host, body, model) {
    const width = 360;
    const top = 14;
    const bottom = 168;
    const half = 22; // half a day label
    const bar = 20;
    const labels = 88; // the words beside the last bar
    const points = model.points;
    const last = points.length - 1;
    const end = model.end;
    const day = function (p) {
      return WEEKDAYS[shifted(p.time).getUTCDay()] + ' ' + fmtDay(p.time);
    };
    const ranges = function (p) {
      return '68% ' + fmtPrice(p.p16) + '–' + fmtPrice(p.p84) + ', 95% ' + fmtPrice(p.p025) + '–' + fmtPrice(p.p975) + ', төв ' + fmtPrice(p.p50);
    };
    const svg = volconeSvg('svg', { viewBox: '0 0 ' + width + ' 206', role: 'img', focusable: 'false' });
    svg.setAttribute('aria-label', 'Арилжааны өдөр бүрийн төгсгөлийн хүрээ, суурь үнэ ' + fmtPrice(body.anchor) + '. ' +
      points.slice(1).map(function (p) { return day(p) + ': ' + ranges(p); }).join('. ') + '.');
    let lo = body.anchor;
    let hi = body.anchor;
    for (const horizon of Object.keys(DAYCONE_HORIZONS)) {
      for (const lookback of DAYCONE_LOOKBACKS) {
        for (const p of body.horizons[horizon].models[lookback].points) { // [] without a band
          lo = Math.min(lo, p.p025);
          hi = Math.max(hi, p.p975);
        }
      }
    }
    const pad = (hi - lo) * 0.04 || body.anchor * 0.001;
    lo -= pad;
    hi += pad;
    const step = Math.min(90, (width - 2 * half - bar / 2 - labels) / last);
    const left = (width - (half + step * last + bar / 2 + labels)) / 2 + half;
    const x = function (k) {
      return left + step * k;
    };
    const y = function (price) {
      return top + (bottom - top) * (hi - price) / (hi - lo);
    };
    const words = function (k, first, second) {
      svg.appendChild(volconeSvg('text', { x: x(k).toFixed(1), y: 186, fill: COLOR.muted, 'font-size': 11, 'text-anchor': 'middle' }, first));
      svg.appendChild(volconeSvg('text', { x: x(k).toFixed(1), y: 200, fill: COLOR.dim, 'font-size': 11, 'text-anchor': 'middle' }, second));
    };
    svg.appendChild(volconeSvg('circle', { cx: x(0).toFixed(1), cy: y(body.anchor).toFixed(1), r: 4, fill: COLOR.accent }));
    svg.appendChild(volconeSvg('text', {
      x: x(0).toFixed(1), y: (y(body.anchor) - 9).toFixed(1), fill: COLOR.muted, 'font-size': 11, 'text-anchor': 'middle',
    }, fmtPrice(body.anchor)));
    words(0, 'Суурь', fmtDay(points[0].time));
    for (let k = 1; k <= last; k += 1) {
      const p = points[k];
      const group = volconeSvg('g', { 'data-step': k, 'aria-hidden': 'true' }); // the picture's label has these words already
      group.appendChild(volconeSvg('title', {}, day(p) + ': ' + ranges(p)));
      for (const band of [['95', '0.22'], ['68', '0.55']]) {
        const high = y(p[VOLCONE_BANDS[band[0]][1]]);
        const rect = volconeSvg('rect', {
          x: (x(k) - bar / 2).toFixed(1), y: high.toFixed(1), width: bar, height: Math.max(1, y(p[VOLCONE_BANDS[band[0]][0]]) - high).toFixed(1),
          fill: COLOR.accent, 'fill-opacity': band[1], 'data-band': band[0],
        });
        if (band[0] === '95') { // its ends must be seen: the faint fill alone is lost on the page's glass
          rect.setAttribute('stroke', COLOR.accent);
          rect.setAttribute('stroke-width', '1');
        }
        group.appendChild(rect);
      }
      group.appendChild(volconeSvg('line', {
        x1: (x(k) - bar / 2 - 3).toFixed(1), y1: y(p.p50).toFixed(1), x2: (x(k) + bar / 2 + 3).toFixed(1), y2: y(p.p50).toFixed(1),
        stroke: COLOR.zone, 'stroke-width': 2, 'data-band': 'p50',
      }));
      svg.appendChild(group);
      words(k, WEEKDAYS[shifted(p.time).getUTCDay()], fmtDay(p.time));
    }
    // The words beside the last bar, top to bottom, pushed apart where its edges are close and kept inside the picture.
    const names = [['p975', '95% ↑ '], ['p84', '68% ↑ '], ['p50', 'Төв '], ['p16', '68% ↓ '], ['p025', '95% ↓ ']];
    const ys = names.map(function (name) { return y(end[name[0]]) + 4; });
    for (let i = 1; i < ys.length; i += 1) {
      ys[i] = Math.max(ys[i], ys[i - 1] + 13);
    }
    for (let i = ys.length - 1, floor = bottom + 4; i >= 0; i -= 1, floor -= 13) {
      ys[i] = Math.min(ys[i], floor);
    }
    names.forEach(function (name, i) {
      svg.appendChild(volconeSvg('text', {
        x: (x(last) + bar / 2 + 7).toFixed(1), y: ys[i].toFixed(1), fill: COLOR.muted, 'font-size': 11, 'data-label': name[0],
      }, name[1] + fmtPrice(end[name[0]])));
    });
    host.replaceChildren(svg);
  }

  function dayConeClear(id) {
    $(id).replaceChildren();
  }

  /* The band part: the plot, both bands' edges at the horizon's end with their distance from the anchor, the median, and
     where every number comes from. */
  function renderDayConeBand(body, part, model) {
    renderDayConePlot($('volcone-daily-plot'), body, model);
    $('volcone-daily-edges').replaceChildren.apply($('volcone-daily-edges'), Object.keys(VOLCONE_BANDS).map(function (band) {
      const tr = el('tr');
      tr.appendChild(dayConeHeadCell(band + '%'));
      for (const edge of VOLCONE_BANDS[band].slice(0, 2)) {
        tr.appendChild(cell('num', dayConePrice(model.end[edge], body.anchor)));
      }
      return tr;
    }));
    setText($('volcone-daily-median'), 'Төв (медиан) ' + dayConePrice(model.end.p50, body.anchor) + ': түүхэн өөрчлөлтүүдийн дунд утга, таамаг биш.');
    const file = body.data;
    $('volcone-daily-lines').replaceChildren(
      el('p', 'panel-note', 'Түүх: ' + (pick(DAYCONE_WORDS.source, file.source) || file.source) + ', ' + file.symbol + ' spot, өдрийн хаалт, ' +
        dayConeDate(model.first_date) + ' – ' + dayConeDate(model.last_date) + '. Суурь үнэ: ' + sourceFull() + ' M15 хаалт ' +
        dayConeWhen(body.as_of) + ' · ' + fmtPrice(body.anchor) + '. Төгсөх: ' + dayConeWhen(part.end_time) + ' ' + tzText() + '.'),
      el('p', 'panel-note', fmtCount(model.samples) + ' түүхэн өөрчлөлт · давхцахгүй ' + fmtCount(model.separate) + ' үе (бие даасан гэсэн үг биш).')
    );
  }

  /* The record part: the table, its lines, and the walk's counts by year in a fold. */
  function renderDayConeRecord(body, part, model) {
    const walk = model.record.walk;
    $('volcone-daily-rows').replaceChildren.apply($('volcone-daily-rows'), dayConeRecordRows(model.record));
    $('volcone-daily-record-lines').replaceChildren.apply($('volcone-daily-record-lines'),
      dayConeRecordLines(body, part, model).map(function (line) { return el('p', 'panel-note', line); }));
    show($('volcone-daily-years'), walk.available);
    const years = walk.available ? Object.keys(walk.by_year).sort().reverse() : [];
    $('volcone-daily-year-rows').replaceChildren.apply($('volcone-daily-year-rows'), years.map(function (year) {
      const tr = el('tr');
      const row = walk.by_year[year];
      tr.append(dayConeHeadCell(year), cell('num', volconeCount(row.inside68, row.n)), cell('num', volconeCount(row.inside95, row.n)));
      return tr;
    }));
  }

  /*
   * The card from dayCone.job. Redrawn only when what it says has changed (the time of the last good answer, and the day
   * it is read on, count only while a failure shows them: from the next day on that time carries its date). A drawing
   * that broke off is tried again. The regions that take the keyboard and the fold stay the same nodes; only their rows
   * are replaced.
   */
  function renderDayCone() {
    const note = $('volcone-daily-note');
    if (!note) {
      return;
    }
    const job = dayCone.job;
    const data = job.data;
    const key = JSON.stringify([data, job.error, job.error ? [job.okServer, dayIndex(estimatedNow())] : null, dayCone.horizon,
      dayCone.lookback, state.offset, state.source.name, state.source.symbol]);
    if (key === dayCone.key) {
      return;
    }
    dayCone.key = '';
    for (const pair of [['volcone-daily-horizon', 'data-horizon', dayCone.horizon], ['volcone-daily-lookback', 'data-lookback', dayCone.lookback]]) {
      const group = $(pair[0]);
      if (group) {
        for (const button of group.querySelectorAll('[' + pair[1] + ']')) {
          button.setAttribute('aria-pressed', String(button.getAttribute(pair[1]) === pair[2]));
        }
      }
    }
    // Nothing of an answer of another feed is drawn.
    const held = data && data.feed.source === state.source.name && data.feed.symbol === state.source.symbol ? data : null;
    const part = held ? held.horizons[dayCone.horizon] : null;
    const model = part ? part.models[dayCone.lookback] : null;
    const file = held ? held.data : null;
    // Without the key of the frozen pre-registration there is nothing to draw but words, and so nothing to choose.
    const keyed = Boolean(held) && held.prereg.sha256 !== null;
    show($('volcone-daily-controls'), keyed);
    setText($('volcone-daily-sub'), keyed && dayCone.lookback === '10y' ? 'Урт хугацаа (spot өдрийн, сүүлийн 10 жил)'
      : 'Урт хугацаа (spot өдрийн' + (file && file.first_year !== null ? ', ' + file.first_year + ' оноос' : '') + ')');
    $('volcone-daily-body').classList.toggle('is-stale', Boolean(held && (job.error || held.status === 'stale')));
    const nodes = [];
    if (!held) {
      nodes.push(job.error ? panelErrorNode(job, 'Урт хугацааны хүрээг авч чадсангүй.')
        : el('div', 'empty', data ? 'Эх үүсвэр солигдсон: шинэ эх үүсвэрийн хүрээг хүлээж байна.' : 'Ачаалж байна'));
    } else {
      if (job.error) {
        nodes.push(staleNode(job, 'Урт хугацааны хүрээ шинэчлэгдсэнгүй.'));
      }
      if (held.status === 'stale') {
        nodes.push(el('p', 'tone-warn', dayConeState(held)));
      } else if (held.status !== 'ready') {
        nodes.push(el('div', 'empty', dayConeState(held)));
      }
      if (part.end_time !== null && !model.available) {
        nodes.push(el('p', 'tone-warn', dayConeModelWords(model)));
      }
      if (file.old && held.reason !== 'file_expired') { // that sentence asks for the new file already
        nodes.push(el('p', 'tone-warn', 'Өдрийн түүхийн файл ' + (file.age_days === null ? '' : fmtCount(file.age_days) + ' өдөр ') +
          'хуучин: дахин татаж оруулах цаг болсон.'));
      }
    }
    note.replaceChildren.apply(note, nodes);
    show(note, nodes.length > 0);
    // A part that is put away is emptied too: no number of an earlier answer stays in the page.
    const band = keyed && model.available;
    if (band) {
      renderDayConeBand(held, part, model);
    } else {
      ['volcone-daily-plot', 'volcone-daily-edges', 'volcone-daily-median', 'volcone-daily-lines'].forEach(dayConeClear);
    }
    show($('volcone-daily-band'), band);
    if (keyed) {
      renderDayConeRecord(held, part, model);
    } else {
      ['volcone-daily-rows', 'volcone-daily-record-lines', 'volcone-daily-year-rows'].forEach(dayConeClear);
    }
    show($('volcone-daily-record'), keyed);
    dayCone.key = key; // only now: a drawing that threw is not taken for done
  }

  /* From panelTick: one answer for every choice, while «Шууд самбар» shows and the feed is known; every DAYCONE_EVERY_MS
     (and after an M15 close), at once when the answer held is of another feed. */
  function pollDayCone() {
    safe(renderDayCone);
    const job = dayCone.job;
    if (state.leaving || !screenShown('live') || !state.source.name) {
      return;
    }
    const want = state.source.name + '|' + state.source.symbol;
    if (job.busy && job.want === want) {
      return; // the answer for this feed is on its way
    }
    const moved = job.busy || (job.data !== null && job.data.feed.source + '|' + job.data.feed.symbol !== want);
    if (moved ? job.retryAt && Date.now() < job.retryAt : !panelDue(job, DAYCONE_EVERY_MS)) {
      return;
    }
    job.want = want;
    runPanelJob(job, '/api/vol-cone-daily', function (body) {
      job.data = readDayCone(body);
    }).then(renderDayCone);
  }

  function chooseDayConeHorizon(name) {
    if (!pick(DAYCONE_HORIZONS, name)) {
      return;
    }
    dayCone.horizon = name;
    writeStore(DAYCONE_STORE.horizon, name);
    safe(renderDayCone);
  }

  function chooseDayConeLookback(name) {
    if (DAYCONE_LOOKBACKS.indexOf(name) === -1) {
      return;
    }
    dayCone.lookback = name;
    writeStore(DAYCONE_STORE.lookback, name);
    safe(renderDayCone);
  }

  // ----- «Хэлбэлзлийн хүрээ» (GET /api/vol-cone, docs/WEB.md "The volatility cone")

  /*
   * A cone of the feed's own closed M15 closes for 4 h, 24 h and 7 days, under three lookbacks, built only from windows
   * that started in the same market state as the cone (open, or closed over a weekend or a holiday). It is always shown
   * beside how often the price really closed inside it: the back-test record (exploratory) and the forward log (written
   * before the outcome, settled once), each per market state and never pooled. A view only: it never feeds the signal
   * rule, a card, a notification or the chart. The page types no coverage figure: every count is the server's, and a
   * rate is worked out from them only from VOLCONE_MIN_PCT_N rows on. The horizon is asked for at once; the lookback
   * switches inside the answer already held (every lookback comes in one answer).
   */
  const VOLCONE_HORIZONS = ['4h', '24h', '7d'];
  const VOLCONE_LOOKBACKS = ['3m', '1y', 'long'];
  const VOLCONE_STATES = ['open', 'closed'];
  const VOLCONE_STATUSES = ['ready', 'stale', 'warming_up', 'unavailable'];
  const VOLCONE_STORE = { horizon: 'tradepilot.volcone.horizon', lookback: 'tradepilot.volcone.lookback' };
  const VOLCONE_EVERY_MS = 60000;
  const VOLCONE_MIN_PCT_N = 20; // below this many rows a rate is not shown, only the counts
  // horizon_seconds of each horizon (core/volcone.py HORIZONS: 16 x 15 min, 24 x 1 h, 28 x 6 h).
  const VOLCONE_SPAN = { '4h': 14400, '24h': 86400, '7d': 604800 };
  const VOLCONE_PRICES = ['p025', 'p16', 'p50', 'p84', 'p975'];
  // The two bands by name (core/volcone.py BANDS), their edges and the nominal share a frozen verdict is read against.
  const VOLCONE_BANDS = { '68': ['p16', 'p84', 0.68], '95': ['p025', 'p975', 0.95] };
  const VOLCONE_WORDS = {
    horizon: { '4h': '4 цагийн', '24h': '24 цагийн', '7d': '7 хоногийн' },
    state: { open: 'Зах зээлийн төлөв: нээлттэй.', closed: 'Зах зээлийн төлөв: хаалттай (амралтын өдөр, баяр).' },
    stateWord: { open: 'нээлттэй', closed: 'хаалттай' },
    verdict: { ok: 'нэрлэсэн хувиас ялгаа илрээгүй', narrow: 'хүрээ нарийн гарсан', wide: 'хүрээ өргөн гарсан' },
    // Why a record is not shown (record.<state>.backtest / .forward "reason"): words, never a number.
    record: {
      no_record: 'Түүхэн шалгалтын бүртгэл алга.',
      invalid_record: 'Түүхэн шалгалтын бүртгэлийг уншиж чадсангүй.',
      other_feed: 'Түүхэн шалгалтын бүртгэл өөр эх үүсвэр эсвэл өөр загварынх: ашиглаагүй.',
      other_model: 'Түүхэн шалгалтын бүртгэл өөр эх үүсвэр эсвэл өөр загварынх: ашиглаагүй.',
      not_measured: 'Энэ загварыг түүхэн шалгалтад хэмжээгүй.',
      no_prereg: 'Шууд бүртгэл эхлээгүй.',
      prereg_changed: 'Урьдчилсан бүртгэлийн файл өөрчлөгдсөн: шууд бүртгэл зогссон.',
      log_unavailable: 'Шууд бүртгэлийг уншиж чадсангүй.',
    },
    fill: {
      capped: 'Өнөөдрийн татах хязгаарт хүрсэн: маргааш үргэлжилнэ.',
      // "paused" follows a refused call and a failed one alike (no answer, an unreadable answer): neutral words
      paused: 'Хуучин лааг татах сүүлийн оролдлого амжилтгүй болсон: дараа дахин оролдоно.',
      unsupported: 'Энэ эх үүсвэр хуучин лааг өгдөггүй: түүх зөвхөн сервер ажиллах үед хуримтлагдана.',
    },
    // Why the server has no cone (status "unavailable") or serves an old one (status "stale").
    down: {
      feed_down: 'Ханшийн урсгал тасарсан.',
      failed: 'Сервер хүрээг тооцоолж чадсангүй.',
      feed_late: 'Ханшийн урсгал хоцорч байна.',
      feed_not_running: 'Шууд урсгал ажиллахгүй байна.',
      old_candle: 'Сүүлийн M15 лаа хуучирсан.',
    },
  };
  const volcone = {
    horizon: storedChoice(VOLCONE_STORE.horizon, VOLCONE_HORIZONS, '4h'),
    lookback: storedChoice(VOLCONE_STORE.lookback, VOLCONE_LOOKBACKS, '3m'),
    key: '',
    // want: the horizon and feed of the request on its way (pollVolCone), so a choice is asked for once.
    job: { data: null, seq: 0, busy: false, at: 0, error: null, retryAt: 0, fail: 0, okServer: null, want: '' },
  };

  function volconeInt(value) {
    return Number.isSafeInteger(value) && value >= 0;
  }

  /* A bootstrap interval [lo, hi] of a share (both in [0, 1], lo <= hi), or null where the server gave none. */
  function volconeIntervalOk(pair) {
    return pair === null || pair === undefined || (Array.isArray(pair) && pair.length === 2 && isNum(pair[0]) &&
      isNum(pair[1]) && pair[0] >= 0 && pair[0] <= pair[1] && pair[1] <= 1);
  }

  /* {n, inside68, inside95} of one part of a record (an origin hour, the explored period). */
  function volconeHitsOk(part) {
    return Boolean(part) && typeof part === 'object' && volconeInt(part.n) && volconeInt(part.inside68) &&
      volconeInt(part.inside95) && part.inside68 <= part.inside95 && part.inside95 <= part.n;
  }

  /* One series' counts, by core.volcone.check_record's rules: inside 68 <= inside 95 <= n, stayed 68 <= stayed 95 <=
     the complete paths <= n, and nothing stayed inside that did not also close inside. */
  function volconeTallyOk(t) {
    const counts = ['n', 'inside68', 'inside95', 'n_path', 'stayed68', 'stayed95'];
    if (!counts.every(function (key) { return volconeInt(t[key]); })) {
      return false;
    }
    if (!(t.inside68 <= t.inside95 && t.inside95 <= t.n && t.stayed68 <= t.stayed95 && t.stayed95 <= t.n_path &&
        t.n_path <= t.n && t.stayed68 <= t.inside68 && t.stayed95 <= t.inside95)) {
      return false;
    }
    for (const key of ['rows', 'pending', 'unscorable', 'weeks', 'other_versions', 'other_prereg']) {
      if (t[key] !== undefined && !volconeInt(t[key])) {
        return false;
      }
    }
    if (!volconeIntervalOk(t.interval68) || !volconeIntervalOk(t.interval95)) {
      return false;
    }
    if (t.explored !== undefined && t.explored !== null && !volconeHitsOk(t.explored)) {
      return false;
    }
    const hours = t.by_origin_hour;
    if (hours !== undefined && hours !== null) {
      if (typeof hours !== 'object' || Array.isArray(hours)) {
        return false;
      }
      for (const hour of Object.keys(hours)) {
        if (!/^(?:[01][0-9]|2[0-3])$/.test(hour) || !volconeHitsOk(hours[hour])) {
          return false;
        }
      }
    }
    return true;
  }

  /* A frozen evaluation: its date, n, weeks, the hours it rests on and both intervals, each verdict the one its
     interval gives (core.volcone.band_verdict). Without them no verdict word is shown. */
  function volconeEvaluationOk(e) {
    if (e === null || e === undefined) {
      return true;
    }
    if (typeof e !== 'object' || !isNum(e.evaluated_at) || !volconeHitsOk(e) || !volconeInt(e.weeks) || e.weeks <= 0) {
      return false;
    }
    const hours = e.hours;
    if (!hours || typeof hours !== 'object' || Array.isArray(hours) || !Object.keys(hours).length ||
        !Object.keys(hours).every(function (hour) { return /^(?:[01][0-9]|2[0-3])$/.test(hour) && volconeInt(hours[hour]); })) {
      return false;
    }
    return Object.keys(VOLCONE_BANDS).every(function (band) {
      const pair = e['interval' + band];
      const nominal = VOLCONE_BANDS[band][2];
      if (!Array.isArray(pair) || !volconeIntervalOk(pair)) {
        return false;
      }
      const verdict = pair[1] < nominal ? 'narrow' : pair[0] > nominal ? 'wide' : 'ok';
      return e['verdict' + band] === verdict;
    });
  }

  /* model.record: per market state, the back-test and the forward record, each available with its counts or not
     with a reason. A record the server did not send is said so in words (volconeRecordCell). */
  function volconeRecordOk(record) {
    if (record === undefined || record === null) {
      return true;
    }
    if (typeof record !== 'object') {
      return false;
    }
    return VOLCONE_STATES.every(function (name) {
      const pair = record[name];
      if (!pair || typeof pair !== 'object') {
        return false;
      }
      return ['backtest', 'forward'].every(function (kind) {
        const r = pair[kind];
        if (!r || typeof r !== 'object' || typeof r.available !== 'boolean') {
          return false;
        }
        if (!r.available) {
          return typeof r.reason === 'string' && r.reason !== '';
        }
        return volconeTallyOk(r) && (kind === 'backtest' || volconeEvaluationOk(r.evaluation));
      });
    });
  }

  /* An available model's points: steps + 1 of them, step k at as_of + k * step_seconds, five prices above 0 in order,
     all equal to the anchor at step 0, and "end" equal to the last point. */
  function volconePointsOk(body, model) {
    const points = model.points;
    if (!Array.isArray(points) || points.length !== body.steps + 1) {
      return false;
    }
    for (let k = 0; k < points.length; k += 1) {
      const p = points[k];
      if (!p || typeof p !== 'object' || p.step !== k || p.time !== body.as_of + k * body.step_seconds) {
        return false;
      }
      for (let i = 0; i < VOLCONE_PRICES.length; i += 1) {
        const value = p[VOLCONE_PRICES[i]];
        if (!isNum(value) || value <= 0 || (i > 0 && value < p[VOLCONE_PRICES[i - 1]]) || (k === 0 && value !== body.anchor)) {
          return false;
        }
      }
    }
    const last = points[points.length - 1];
    return Boolean(model.end) && typeof model.end === 'object' && VOLCONE_PRICES.every(function (key) {
      return model.end[key] === last[key];
    });
  }

  /* A GET /api/vol-cone answer checked before anything is drawn from it; anything else throws (a failure, never empty). */
  function readVolCone(body, horizon) {
    const refuse = function (why) {
      throw new Error('vol cone: ' + why);
    };
    if (!body || typeof body !== 'object' || !body.feed || typeof body.feed !== 'object') {
      refuse('not the expected answer');
    }
    if (body.feed.source !== state.source.name || body.feed.symbol !== state.source.symbol || body.feed.timeframe !== 'M15') {
      refuse('another feed');
    }
    if (VOLCONE_HORIZONS.indexOf(horizon) === -1 || body.horizon !== horizon) {
      refuse('another horizon');
    }
    if (VOLCONE_STATUSES.indexOf(body.status) === -1) {
      refuse('unknown status');
    }
    const models = body.models;
    if (!models || typeof models !== 'object' || Array.isArray(models) || Object.keys(models).length !== VOLCONE_LOOKBACKS.length ||
        !VOLCONE_LOOKBACKS.every(function (name) {
          return Object.prototype.hasOwnProperty.call(models, name) && Boolean(models[name]) && typeof models[name] === 'object';
        })) {
      refuse('not the three lookbacks');
    }
    const gate = body.gate;
    if (!gate || typeof gate !== 'object' || !Number.isSafeInteger(gate.min_scored) || gate.min_scored <= 0 ||
        !Number.isSafeInteger(gate.min_weeks) || gate.min_weeks <= 0) {
      refuse('no reading rule');
    }
    const live = body.status === 'ready' || body.status === 'stale';
    if (live && (!Number.isSafeInteger(body.as_of) || body.as_of <= 0 || body.as_of % 900 !== 0 || !isNum(body.anchor) ||
        body.anchor <= 0 || body.horizon_seconds !== VOLCONE_SPAN[horizon] || !Number.isSafeInteger(body.steps) ||
        body.steps <= 0 || !Number.isSafeInteger(body.step_seconds) || body.steps * body.step_seconds !== body.horizon_seconds ||
        body.end_time !== body.as_of + body.horizon_seconds || VOLCONE_STATES.indexOf(body.state) === -1)) {
      refuse('incomplete cone');
    }
    for (const name of VOLCONE_LOOKBACKS) {
      const model = models[name];
      if (typeof model.available !== 'boolean') {
        refuse(name + ': no availability');
      }
      if (model.available) {
        if (!live || model.state !== body.state || !volconePointsOk(body, model) || !Number.isSafeInteger(model.independent) ||
            model.independent <= 0 || typeof model.tail_weak !== 'boolean' || !volconeInt(model.samples)) {
          refuse(name + ': incomplete model');
        }
      } else if (typeof model.reason !== 'string' || !model.reason || !Array.isArray(model.points) || model.points.length !== 0) {
        refuse(name + ': unavailable without a reason');
      }
      if (!volconeRecordOk(model.record)) {
        refuse(name + ': record');
      }
    }
    return body;
  }

  /* «{hit} / {n} ({pct}%)»: hits over scored rows; under VOLCONE_MIN_PCT_N rows the counts only. */
  function volconeCount(hit, n) {
    if (n === 0) {
      return '0 үнэлэгдсэн';
    }
    const counts = fmtCount(hit) + ' / ' + fmtCount(n);
    if (n < VOLCONE_MIN_PCT_N) {
      return counts + ' · цөөн тул хувь тооцоогүй';
    }
    return counts + ' (' + (100 * hit / n).toFixed(1) + '%)';
  }

  function volconeDate(seconds) {
    return isNum(seconds) ? fmtDate(seconds) : DASH;
  }

  function volconeRecordWords(reason) {
    return pick(VOLCONE_WORDS.record, reason) || 'Бүртгэл одоогоор алга.';
  }

  /*
   * One cell of the record table: the back-test or the forward record of one market state, band '68' or '95', kind
   * 'inside' (closed inside) or 'stayed' (stayed inside the whole time). A record that is not available says why in
   * words, never a number; closed inside carries its bootstrap interval or says there is none yet; the pending and
   * unscorable rows are named beside.
   */
  function volconeRecordCell(record, band, kind) {
    if (!record || typeof record !== 'object') {
      return 'Бүртгэлийн мэдээлэл ирээгүй.';
    }
    if (!record.available) {
      return volconeRecordWords(record.reason);
    }
    const parts = [volconeCount(record[kind + band], kind === 'stayed' ? record.n_path : record.n)];
    if (kind === 'inside') {
      const pair = record['interval' + band];
      parts.push(Array.isArray(pair)
        ? 'бутстрап завсар ' + (pair[0] * 100).toFixed(1) + '–' + (pair[1] * 100).toFixed(1) + '%'
        : 'завсар тооцоогүй · n = ' + fmtCount(record.n));
    }
    if (volconeInt(record.pending) && record.pending > 0) {
      parts.push('хүлээгдэж буй ' + fmtCount(record.pending));
    }
    if (volconeInt(record.unscorable) && record.unscorable > 0) {
      parts.push('үнэлэх боломжгүй ' + fmtCount(record.unscorable));
    }
    return parts.join(' · ');
  }

  /* Where the history fill stands (history.fill): '' while it is idle. */
  function volconeFillLine(history) {
    const fill = history && history.fill && typeof history.fill === 'object' ? history.fill : null;
    if (!fill) {
      return '';
    }
    const parts = [];
    if (fill.state === 'filling') {
      parts.push('Хуучин лааг татаж байна: одоогоор ' + (isNum(history.span_days) ? history.span_days.toFixed(1) : DASH) + ' өдөр.');
    } else if (pick(VOLCONE_WORDS.fill, fill.state)) {
      parts.push(VOLCONE_WORDS.fill[fill.state]);
    }
    if (fill.exhausted === true) {
      parts.push('Эх үүсвэрт үүнээс өмнөх лаа алга.');
    }
    return parts.join(' ');
  }

  /* «Түүх хүрэлцэхгүй: …»: why a lookback has no cone, with the history held and where its fill stands. */
  function volconeReason(model, data) {
    const history = data && data.history && typeof data.history === 'object' ? data.history : {};
    const count = function (value) {
      return volconeInt(value) ? fmtCount(value) : DASH;
    };
    let text;
    if (model.reason === 'history_too_short') {
      text = 'Түүх хүрэлцэхгүй: энэ загварт ' + (isNum(model.need_days) ? fmtCount(model.need_days) : DASH) +
        ' өдрийн түүх хэрэгтэй, энэ эх үүсвэрт ' + (isNum(model.have_days) ? model.have_days.toFixed(1) : DASH) +
        ' өдрийнх бий (' + volconeDate(history.first_time) + '-ээс эхэлсэн).';
    } else if (model.reason === 'too_few_independent') {
      text = 'Түүх хүрэлцэхгүй: энэ түүхэнд ' + (pick(VOLCONE_WORDS.horizon, data.horizon) || DASH) + ' давхцахгүй ' +
        count(model.independent) + ' үе л багтана (' + count(model.need) + ' хэрэгтэй). Урт загвар сонгоно уу.';
    } else if (model.reason === 'history_holes') {
      text = 'Түүх хүрэлцэхгүй: энэ хугацааны лааны ' +
        (isNum(model.missing_open_share) ? (model.missing_open_share * 100).toFixed(1) : DASH) + '% нь дутуу.';
    } else if (model.reason === 'too_few_samples') {
      text = 'Түүх хүрэлцэхгүй: зах зээлийн энэ төлөвт ' + count(model.samples) + ' жишээ (' + count(model.need) + ' хэрэгтэй).';
    } else if (model.reason === 'invalid_history') {
      text = 'Лааны өгөгдөл бүрэн бус байна.';
    } else if (model.reason === 'no_candles') {
      text = 'Эх үүсвэрийн M15 лаа одоогоор алга.';
    } else if (model.reason === 'stale') {
      text = 'Сүүлийн M15 лаа хоцорсон тул энэ загварыг тооцоогүй.';
    } else {
      text = 'Энэ загвар одоогоор бэлэн биш.';
    }
    if (isNum(history.first_time) && isNum(history.last_time)) {
      text += ' Хадгалсан түүх: ' + volconeDate(history.first_time) + '–' + volconeDate(history.last_time) +
        (isNum(history.span_days) ? ' (' + history.span_days.toFixed(1) + ' өдөр)' : '') + '.';
    }
    const fill = volconeFillLine(history);
    return fill ? text + ' ' + fill : text;
  }

  function volconeSvg(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const name of Object.keys(attrs)) {
      node.setAttribute(name, String(attrs[name]));
    }
    if (text !== undefined) {
      node.textContent = text;
    }
    return node;
  }

  /*
   * One distribution in two halves: the 95% and 68% bands above the median filled with the up colour, below it with
   * the down colour, the median dashed, the anchor a dot. Words carry the meaning beside the colours: the right-edge
   * labels with their arrows and «Төв», the halves' captions, and the label read by a screen reader.
   */
  function renderVolConePlot(host, data, model) {
    const left = 8;
    const right = 392;
    const top = 10;
    const bottom = 158;
    const points = model.points;
    const end = model.end;
    const svg = volconeSvg('svg', { viewBox: '0 0 540 190', role: 'img', focusable: 'false' });
    svg.setAttribute('aria-label', (pick(VOLCONE_WORDS.horizon, data.horizon) || '') + ' хүрээ: 68% ' + fmtPrice(end.p16) + '–' +
      fmtPrice(end.p84) + ', 95% ' + fmtPrice(end.p025) + '–' + fmtPrice(end.p975) + ', төв ' + fmtPrice(end.p50));
    let lo = Infinity;
    let hi = -Infinity;
    for (const p of points) {
      lo = Math.min(lo, p.p025);
      hi = Math.max(hi, p.p975);
    }
    const pad = (hi - lo) * 0.06 || data.anchor * 0.001;
    lo -= pad;
    hi += pad;
    const last = points.length - 1;
    const x = function (k) {
      return left + (right - left) * k / last;
    };
    const y = function (price) {
      return top + (bottom - top) * (hi - price) / (hi - lo);
    };
    svg.appendChild(volconeSvg('line', { x1: left, y1: bottom, x2: right, y2: bottom, stroke: COLOR.border }));
    const bands = [['p84', 'p975', COLOR.up, '0.14'], ['p50', 'p84', COLOR.up, '0.30'], ['p16', 'p50', COLOR.down, '0.30'],
      ['p025', 'p16', COLOR.down, '0.14']];
    for (const band of bands) {
      const upper = points.map(function (p, k) { return x(k).toFixed(1) + ',' + y(p[band[1]]).toFixed(1); });
      const lower = points.map(function (p, k) { return x(k).toFixed(1) + ',' + y(p[band[0]]).toFixed(1); }).reverse();
      svg.appendChild(volconeSvg('polygon', {
        points: upper.concat(lower).join(' '), fill: band[2], 'fill-opacity': band[3], 'data-band': band[0] + '-' + band[1],
      }));
    }
    svg.appendChild(volconeSvg('polyline', {
      points: points.map(function (p, k) { return x(k).toFixed(1) + ',' + y(p.p50).toFixed(1); }).join(' '),
      fill: 'none', stroke: COLOR.muted, 'stroke-width': 1.5, 'stroke-dasharray': '5 4', 'data-band': 'p50',
    }));
    svg.appendChild(volconeSvg('circle', { cx: x(0), cy: y(data.anchor).toFixed(1), r: 3.5, fill: COLOR.accent }));
    // The halves' captions, inside them three quarters of the way along.
    const at = Math.round(last * 0.75);
    const mid = points[at];
    svg.appendChild(volconeSvg('text', {
      x: x(at).toFixed(1), y: (y((mid.p84 + mid.p975) * 0.5) + 4).toFixed(1), fill: COLOR.dim, 'font-size': 11, 'text-anchor': 'middle',
    }, '↑ өсөх тал'));
    svg.appendChild(volconeSvg('text', {
      x: x(at).toFixed(1), y: (y((mid.p025 + mid.p16) * 0.5) + 4).toFixed(1), fill: COLOR.dim, 'font-size': 11, 'text-anchor': 'middle',
    }, '↓ буурах тал'));
    // The right-edge labels, top to bottom, pushed apart where the bands are close.
    const labels = [['p975', '95% ↑ '], ['p84', '68% ↑ '], ['p50', 'Төв '], ['p16', '68% ↓ '], ['p025', '95% ↓ ']];
    const ys = labels.map(function (label) { return y(end[label[0]]) + 4; });
    for (let i = 1; i < ys.length; i += 1) {
      ys[i] = Math.max(ys[i], ys[i - 1] + 13);
    }
    const overflow = ys[ys.length - 1] - (bottom + 4);
    for (let i = 0; i < ys.length; i += 1) {
      ys[i] = Math.max(12, ys[i] - Math.max(0, overflow));
    }
    labels.forEach(function (label, i) {
      svg.appendChild(volconeSvg('text', {
        x: right + 8, y: ys[i].toFixed(1), fill: COLOR.muted, 'font-size': 11, 'data-label': label[0],
      }, label[1] + fmtPrice(end[label[0]])));
    });
    // The time axis: start, middle and end.
    const half = Math.floor(last * 0.5);
    [[0, 'start'], [half, 'middle'], [last, 'end']].forEach(function (tick) {
      svg.appendChild(volconeSvg('text', {
        x: x(tick[0]).toFixed(1), y: 182, fill: COLOR.dim, 'font-size': 11, 'text-anchor': tick[1],
      }, fmtStamp(points[tick[0]].time, data.as_of)));
    });
    host.replaceChildren(svg);
  }

  /* The 4 h cone only: the served state's record by origin hour (UTC hours, shown in the display zone). */
  function renderVolConeHours(host, record) {
    const part = function (r) {
      return r && r.available && r.by_origin_hour && typeof r.by_origin_hour === 'object' ? r.by_origin_hour : {};
    };
    const back = part(record && record.backtest);
    const forward = part(record && record.forward);
    const hours = Object.keys(back).concat(Object.keys(forward)).filter(function (hour, i, list) {
      return list.indexOf(hour) === i;
    });
    if (!hours.length) {
      host.replaceChildren();
      return;
    }
    const clock = function (hour) {
      return fmtClock(Number(hour) * 3600);
    };
    hours.sort(function (a, b) {
      return clock(a) < clock(b) ? -1 : clock(a) > clock(b) ? 1 : 0;
    });
    const table = el('table', 'table volcone-table');
    const thead = el('thead');
    const hr = el('tr');
    hr.append(
      gradeHeadCell('Эхэлсэн цаг (' + zoneName() + ')', 'Хүрээ бичигдсэн цаг; хаалтан дотор UTC'),
      gradeHeadCell('Түүхэн шалгалт 68%', 'Түүхэн шалгалтад 68%-ийн хүрээнд хаагдсан / үнэлэгдсэн'),
      gradeHeadCell('Түүхэн шалгалт 95%', 'Түүхэн шалгалтад 95%-ийн хүрээнд хаагдсан / үнэлэгдсэн'),
      gradeHeadCell('Шууд бүртгэл 68%', 'Шууд бүртгэлд 68%-ийн хүрээнд хаагдсан / үнэлэгдсэн'),
      gradeHeadCell('Шууд бүртгэл 95%', 'Шууд бүртгэлд 95%-ийн хүрээнд хаагдсан / үнэлэгдсэн')
    );
    thead.appendChild(hr);
    const tbody = el('tbody');
    const count = function (row, band) {
      return row ? volconeCount(row['inside' + band], row.n) : DASH;
    };
    for (const hour of hours) {
      const tr = el('tr');
      const name = el('th', null, clock(hour) + ' (' + hour + ':00 UTC)');
      name.scope = 'row';
      const b = pick(back, hour);
      const f = pick(forward, hour);
      tr.append(name, cell('num', count(b, '68')), cell('num', count(b, '95')), cell('num', count(f, '68')), cell('num', count(f, '95')));
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Эхэлсэн цагаар (4 цагийн хүрээ)');
    wrap.tabIndex = 0;
    wrap.appendChild(table);
    host.replaceChildren(el('p', 'analysis-sub', 'Эхэлсэн цагаар (4 цагийн хүрээ)'), wrap);
  }

  /* The bands' prices and the served market state's records side by side (no prices where the lookback has no cone). */
  function volconeTable(data, model, record) {
    const table = el('table', 'table volcone-table');
    table.appendChild(el('caption', null, 'Бүртгэл: зах зээл ' + VOLCONE_WORDS.stateWord[data.state] + ' үед эхэлсэн хүрээнүүд.'));
    const thead = el('thead');
    const hr = el('tr');
    hr.appendChild(gradeHeadCell('Хүрээ', 'Түүхэн хаалтуудын голын 68% эсвэл 95% нь багтсан зай'));
    if (model.available) {
      hr.append(
        gradeHeadCell('Доод хязгаар', 'Хугацааны эцсийн доод хязгаар (' + sourceFull() + ')'),
        gradeHeadCell('Дээд хязгаар', 'Хугацааны эцсийн дээд хязгаар (' + sourceFull() + ')')
      );
    }
    hr.append(
      gradeHeadCell('Түүхэн шалгалт: хаалт дотор', 'Өнгөрсөн өгөгдөл дээр давтан тооцсон: хугацааны сүүлийн хаалт хүрээнд багтсан'),
      gradeHeadCell('Шууд бүртгэл: хаалт дотор', 'Урьдчилан бичсэн хүрээ: хугацааны сүүлийн хаалт хүрээнд багтсан'),
      gradeHeadCell('Шууд бүртгэл: бүх хугацаанд дотор', 'Урьдчилан бичсэн хүрээ: ханш хугацааны туршид эцсийн хоёр хязгаараас гараагүй')
    );
    thead.appendChild(hr);
    const tbody = el('tbody');
    for (const band of Object.keys(VOLCONE_BANDS)) {
      const tr = el('tr');
      const name = el('th', null, band + '%');
      name.scope = 'row';
      tr.appendChild(name);
      if (model.available) {
        tr.append(cell('num', fmtPrice(model.end[VOLCONE_BANDS[band][0]])), cell('num', fmtPrice(model.end[VOLCONE_BANDS[band][1]])));
      }
      tr.append(
        cell('', volconeRecordCell(record && record.backtest, band, 'inside')),
        cell('', volconeRecordCell(record && record.forward, band, 'inside')),
        cell('', volconeRecordCell(record && record.forward, band, 'stayed'))
      );
      tbody.appendChild(tr);
    }
    table.append(thead, tbody);
    const wrap = el('div', 'table-wrap');
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Хэлбэлзлийн хүрээ ба түүний бүртгэл');
    wrap.tabIndex = 0;
    wrap.appendChild(table);
    return wrap;
  }

  /* The record lines under the table: the back-test's period, the part seen while the model was chosen, the forward
     log's start, the reading rule (or the one frozen evaluation), rows of other versions, and the other state apart. */
  function volconeRecordLines(data, model, record) {
    const lines = [];
    const now = nowSeconds();
    const back = record && record.backtest;
    if (back && back.available) {
      const file = data.record_file && typeof data.record_file === 'object' ? data.record_file : {};
      lines.push('Түүхэн шалгалт: ' + volconeDate(back.from) + '–' + volconeDate(back.to) + ', ' +
        (isNum(file.generated_at) ? fmtDateTime(file.generated_at) : DASH) + '-нд тооцсон.');
      const explored = file.explored && typeof file.explored === 'object' ? file.explored : null;
      if (explored && back.explored && back.explored.n > 0) {
        lines.push('Үүнээс ' + volconeDate(explored.from) + '–' + volconeDate(explored.to) +
          ' хугацааг загвар сонгохдоо урьдчилан харсан: 68% ' + volconeCount(back.explored.inside68, back.explored.n) +
          ', 95% ' + volconeCount(back.explored.inside95, back.explored.n) + '.');
      }
    }
    const forward = record && record.forward;
    if (forward && forward.available) {
      // the server writes no forward row for a lookback without a cone, so no next record is announced for it
      const next = model.available === true && isNum(data.next_origin) ? ' Дараагийн бичлэг ' + fmtStamp(data.next_origin, now) + '.' : '';
      lines.push((isNum(forward.since) ? 'Шууд бүртгэл: ' + fmtDateTime(forward.since) + '-ээс.' : 'Шууд бүртгэл: мөр хараахан алга.') + next);
      const e = forward.evaluation;
      if (e) {
        const hours = Object.keys(e.hours).sort().map(function (hour) {
          return hour + ':00 UTC (' + fmtCount(e.hours[hour]) + ')';
        }).join(', ');
        const band = function (name) {
          const pair = e['interval' + name];
          return name + '% ' + VOLCONE_WORDS.verdict[e['verdict' + name]] + ' (' + (pair[0] * 100).toFixed(1) + '–' +
            (pair[1] * 100).toFixed(1) + '%)';
        };
        lines.push('Урьдчилан тогтоосон шалгалт (' + volconeDate(e.evaluated_at) + '; n = ' + fmtCount(e.n) + ', ' + e.weeks +
          ' долоо хоног; эхэлсэн цаг: ' + hours + '): ' + band('68') + ', ' + band('95') + '.');
      } else if (forward.gate_met === true) {
        lines.push('Урьдчилан тогтоосон босгод хүрсэн (' + fmtCount(forward.n) + ' үнэлэгдсэн, ' + countOf(forward.weeks) +
          ' долоо хоног): шалгалтыг дараагийн шинэчлэлээр нэг удаа тогтооно.');
      } else {
        lines.push('Дүгнэлт хийхэд эрт: ' + fmtCount(forward.n) + ' / ' + fmtCount(data.gate.min_scored) + ' үнэлэгдсэн, ' +
          countOf(forward.weeks) + ' / ' + data.gate.min_weeks + ' долоо хоног.');
      }
      const others = (volconeInt(forward.other_versions) ? forward.other_versions : 0) +
        (volconeInt(forward.other_prereg) ? forward.other_prereg : 0);
      if (others > 0) {
        lines.push('Өөр хувилбар эсвэл өөр урьдчилсан бүртгэлийн ' + fmtCount(others) + ' мөр энд тоологдоогүй.');
      }
    }
    const other = data.state === 'open' ? 'closed' : 'open';
    const apart = model.record && typeof model.record === 'object' ? model.record[other] : null;
    if (apart) {
      // Each record's counts per band, or once the words for why it is not there (those words name the record).
      const part = function (r, name) {
        if (r && r.available) {
          return name + ' 68% ' + volconeRecordCell(r, '68', 'inside') + ', 95% ' + volconeRecordCell(r, '95', 'inside');
        }
        return r ? volconeRecordWords(r.reason).replace(/\.$/, '') : name + ': бүртгэлийн мэдээлэл ирээгүй';
      };
      lines.push('Нөгөө төлөв (' + VOLCONE_WORDS.stateWord[other] + ') тусдаа бүртгэлтэй: ' + part(apart.backtest, 'түүхэн шалгалт') +
        '; ' + part(apart.forward, 'шууд бүртгэл') + '.');
    }
    return lines;
  }

  /* The panel from volcone.job (13.3 of the spec): loading, a failure with or without an earlier answer, another
     feed or horizon held, the server's warming-up, unavailable and stale states, a lookback without a cone, a cone. */
  function renderVolCone() {
    const box = $('volcone-body');
    if (!box) {
      return;
    }
    const job = volcone.job;
    const data = job.data;
    // the day, while a failure shows the time of the last good answer: from the next day on it carries its date
    const key = JSON.stringify([data, job.error, job.okServer, job.error ? dayIndex(estimatedNow()) : null, volcone.horizon,
      volcone.lookback, state.offset, state.source.name, state.source.symbol]);
    if (key === volcone.key) {
      return;
    }
    volcone.key = key;
    for (const pair of [['volcone-horizon', 'data-horizon', volcone.horizon], ['volcone-lookback', 'data-lookback', volcone.lookback]]) {
      const group = $(pair[0]);
      if (group) {
        for (const button of group.querySelectorAll('[' + pair[1] + ']')) {
          button.setAttribute('aria-pressed', String(button.getAttribute(pair[1]) === pair[2]));
        }
      }
    }
    const meta = $('volcone-meta');
    const sameFeed = Boolean(data) && data.feed.source === state.source.name && data.feed.symbol === state.source.symbol;
    const held = sameFeed && data.horizon === volcone.horizon ? data : null;
    box.classList.toggle('is-stale', Boolean(held && (job.error || held.status === 'stale')));
    if (!held) {
      // Nothing of an answer of another feed or horizon is drawn.
      setText(meta, '');
      if (job.error) {
        box.replaceChildren(panelErrorNode(job, 'Хэлбэлзлийн хүрээг авч чадсангүй.'));
      } else {
        box.replaceChildren(el('div', 'empty', data && !sameFeed ? 'Эх үүсвэр солигдсон: шинэ эх үүсвэрийн хүрээг хүлээж байна.' : 'Ачаалж байна'));
      }
      return;
    }
    const nodes = [];
    if (job.error) {
      nodes.push(staleNode(job, 'Хэлбэлзлийн хүрээ шинэчлэгдсэнгүй.'));
    }
    if (held.status === 'warming_up' || held.status === 'unavailable') {
      setText(meta, 'Эх үүсвэр: ' + sourceFull());
      const words = held.status === 'warming_up'
        ? ('Лааны түүхийг ачаалж байна. ' + volconeFillLine(held.history)).trim()
        : 'Эх үүсвэрийн M15 лаа одоогоор алга.' + (pick(VOLCONE_WORDS.down, held.reason) ? ' ' + VOLCONE_WORDS.down[held.reason] : '');
      nodes.push(el('div', 'empty', words));
      box.replaceChildren.apply(box, nodes);
      return;
    }
    const now = nowSeconds();
    const model = held.models[volcone.lookback];
    const record = model.record && typeof model.record === 'object' ? model.record[held.state] : null;
    setText(meta, 'Эх үүсвэр: ' + sourceFull() + ' · M15 хаалт ' + fmtStamp(held.as_of, now) + ' → ' + fmtStamp(held.end_time, now) +
      ' ' + tzText() + ' · суурь үнэ ' + fmtPrice(held.anchor));
    if (held.status === 'stale') {
      nodes.push(el('p', 'tone-warn', 'Ханшийн мэдээлэл хоцорсон: сүүлийн хаалт ' + fmtStamp(held.as_of, now) + '-ийн хүрээ.' +
        (pick(VOLCONE_WORDS.down, held.reason) ? ' ' + VOLCONE_WORDS.down[held.reason] : '')));
    }
    nodes.push(el('p', 'volcone-state', VOLCONE_WORDS.state[held.state]));
    if (model.available) {
      nodes.push(el('p', null, fmtCount(model.samples) + ' түүхэн жишээ · давхцахгүй ' + fmtCount(model.independent) + ' үе · ' +
        volconeDate(model.window_start) + '-ээс'));
      if (held.touches_closed === true) {
        nodes.push(el('p', null, 'Энэ хугацаанд алтны зах зээлийн хаалттай цаг (амралтын өдөр, завсарлага) орно.'));
      }
      const plot = el('div', 'volcone-plot');
      renderVolConePlot(plot, held, model);
      nodes.push(plot);
    } else {
      nodes.push(el('p', 'tone-warn', volconeReason(model, held)));
    }
    nodes.push(volconeTable(held, model, record));
    if (model.available) {
      nodes.push(el('p', null, 'Төв (медиан) ' + fmtPrice(model.end.p50) + ': өмнөх хаалтуудын дунд утга, таамаг биш.'));
      if (model.tail_weak) {
        nodes.push(el('p', 'tone-warn', '95%-ийн зах сул: давхцахгүй ' + fmtCount(model.independent) + ' үе л бий.'));
      }
    }
    for (const line of volconeRecordLines(held, model, record)) {
      nodes.push(el('p', 'panel-note', line));
    }
    if (held.horizon === '4h') {
      const hours = el('div', 'volcone-hours');
      renderVolConeHours(hours, record);
      if (hours.children.length) {
        nodes.push(hours);
      }
    }
    box.replaceChildren.apply(box, nodes);
  }

  /* From panelTick: the answer for the horizon chosen, while «Шууд самбар» shows and the feed is known; every
     VOLCONE_EVERY_MS (and after an M15 close), at once when the answer held is of another horizon or feed. */
  function pollVolCone() {
    safe(renderVolCone);
    const job = volcone.job;
    if (state.leaving || !screenShown('live') || !state.source.name) {
      return;
    }
    const want = volcone.horizon + '|' + state.source.name + '|' + state.source.symbol;
    if (job.busy && job.want === want) {
      return; // the answer for this choice is on its way
    }
    const held = job.data ? job.data.horizon + '|' + job.data.feed.source + '|' + job.data.feed.symbol : null;
    const moved = job.busy || (held !== null && held !== want);
    if (moved ? job.retryAt && Date.now() < job.retryAt : !panelDue(job, VOLCONE_EVERY_MS)) {
      return;
    }
    job.want = want;
    const horizon = volcone.horizon;
    runPanelJob(job, '/api/vol-cone?horizon=' + encodeURIComponent(horizon), function (body) {
      job.data = readVolCone(body, horizon);
    }).then(renderVolCone);
  }

  function chooseVolConeHorizon(name) {
    if (VOLCONE_HORIZONS.indexOf(name) === -1) {
      return;
    }
    volcone.horizon = name;
    writeStore(VOLCONE_STORE.horizon, name);
    const job = volcone.job;
    job.error = null;
    job.retryAt = 0;
    job.at = 0;
    safe(renderVolCone);
    safe(panelTick);
  }

  function chooseVolConeLookback(name) {
    if (VOLCONE_LOOKBACKS.indexOf(name) === -1) {
      return;
    }
    volcone.lookback = name;
    writeStore(VOLCONE_STORE.lookback, name);
    safe(renderVolCone);
  }

  // --------------------------------------------------------------------- boot

  async function boot() {
    safe(wire); // each part on its own: a node the page lacks costs that part, never the boot
    safe(renderNotifyButton);
    safe(renderSoundButton);
    safe(initScreens); // the screen of the address (#live by default), before the chart is made
    safe(initChart);
    safe(initTimeframes);
    safe(initPanels);
    window.setInterval(watchdog, 1000);

    const first = refreshSnapshot(); // GET /api/state
    loadCandles(true); // GET /api/candles for the timeframe picked last time, at the same time
    await first;
    openStream(); // then the live stream
    live.started = true;
    openChartStream(); // and the chart's own candle stream for the timeframe on screen
  }

  boot();
})();

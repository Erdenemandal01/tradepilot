"""Application settings, read from environment variables and an optional .env file."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Every variable is prefixed with TRADEPILOT_, for example TRADEPILOT_SYMBOL."""

    model_config = SettingsConfigDict(
        env_prefix="TRADEPILOT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    symbol: str = "XAUUSD"
    # Only M15: the rule, the H1 filter and the outcome simulator (core/simulate.py, 900-second candles)
    # are built for it. The chart's timeframe is a separate view (M1 to MN12) and needs no setting here.
    signal_timeframe: str = "M15"
    min_bars: int = 300
    stale_after_seconds: int = 60

    # Price source (Phase 3): binance, twelvedata or csv.
    price_source: str = "binance"
    binance_symbol: str = "XAUUSDT"
    twelvedata_symbol: str = "XAU/USD"
    twelvedata_api_key: SecretStr = SecretStr("")
    csv_path: str = "data/xauusd_m15.csv"
    csv_timeframe: str = "M15"

    # Live feed (the web app's own loop): how often the source is asked, how
    # many candles are kept in memory, and when a silent feed is emailed about.
    live_enabled: bool = True
    poll_seconds: float = 2.0
    history_candles: int = 1500
    alert_after_seconds: int = 300
    # The chart's live candle stream (Binance's public kline WebSocket). Off: the chart is
    # refreshed by polling only. Signals never depend on it either way.
    chart_stream: bool = True
    # Times in emails are shown in this zone (UTC+8 is Ulaanbaatar).
    display_utc_offset_hours: int = 8

    # The forecast model written by `python -m backend.scripts.train_forecast`.
    # No file: no forecast is shown.
    forecast_model_path: str = "data/forecast_model.json"
    # Offline directional classifier and its evidence. Strict mode admits only verified fresh episodes.
    selective_model_path: str = "data/selective_direction_model.json"
    selective_only: bool = False

    # The «Зах зээлийн шинжилгээ» panel (GET /api/analysis, backend/app/analysis.py). The level-hit model
    # written by `python -m backend.scripts.train_levelprob` (no file: no percentages, re-read when it
    # changes) and the live prediction log (SQLite, its own file; written only while the live feed runs).
    # Neither is in git (data/ is ignored).
    levelprob_model_path: str = "data/levelprob_model.json"
    level_predictions_path: str = "data/level_predictions.db"
    # The prediction ledger («Таамаг», «Таамгийн бүртгэл»; GET /api/ledger/latest, GET /api/ledger;
    # backend/app/ledger.py): what each model said at every closed M15 candle and what the price really did,
    # written once, scored under the frozen pre-registration docs/prereg/2026-12-20-prediction-ledger.*.
    # SQLite, its own file; written only while the live feed runs and the pre-registration is frozen.
    prediction_ledger_path: str = "data/prediction_ledger.db"

    # The signal journal (SQLite, standard library): one row per sent signal with its simulated
    # outcome ("Симуляц"). It survives a restart. Not in git (data/ is ignored).
    journal_path: str = "data/signals.db"
    # Round-trip cost in USD per ounce used for the simulated outcomes' net R. An ESTIMATE
    # ("тооцоолсон зардал") until the owner gives MOT Capital's real spread and commission.
    outcome_cost_usd: float = 0.30
    # The Phase 4 backtest summary written by `python -m backend.scripts.backtest` (shown on the page).
    backtest_summary_path: str = "data/backtest_summary.json"
    # MT5 price checks typed on the page are added here, in compare_prices' format.
    price_compare_path: str = "data/price_compare.csv"

    # Backups of the data files that cannot be rebuilt (backend/app/backup.py, docs/DEPLOY.md "Backups of the
    # data"). Empty: off, no copy is made. A folder (best outside the repository, for example next to it): the
    # server copies the databases and JSON files there every backup_hours, keeping the newest backup of each of
    # the last backup_keep_daily days and backup_keep_weekly weeks.
    backup_dir: str = ""
    backup_hours: float = 24.0
    backup_keep_daily: int = 14
    backup_keep_weekly: int = 8

    # Economic calendar and the news window filter (Phase 5, backend/app/news, docs/WEB.md "News").
    # off (default: no file, no network; the page says the calendar is off), csv (a file kept by hand
    # or a test fixture), tradingeconomics (needs the owner's key and its Enterprise plan; frugal: see the
    # cap below) or official (free, no key: BEA, the Fed, the New York Fed and Forex Factory, combined in
    # backend/app/news/official; one refresh reads up to five small files and counts once against the cap).
    calendar_provider: Literal["off", "csv", "tradingeconomics", "official"] = "off"
    calendar_csv_path: str = "data/calendar_fixture.csv"
    calendar_api_key: SecretStr = SecretStr("")  # Trading Economics; only in .env, never shown or logged
    # Hours between refreshes; empty: 6 for Trading Economics (at least 1), 3 for official (at least 1:
    # Forex Factory is never asked more than once an hour), 1 for CSV (a CSV file is also read again as
    # soon as it changes).
    calendar_refresh_hours: float | None = None
    # Hard cap on requests to the calendar service per UTC day (kept across restarts in the cache file).
    calendar_max_requests_per_day: int = 12
    # The last good snapshot with every event's revisions; reloaded at start-up.
    calendar_cache_path: str = "data/calendar_cache.json"
    # off | shadow (default: record the would-be block, still send) | enforce (block as NEWS_WINDOW).
    news_filter_mode: Literal["off", "shadow", "enforce"] = "shadow"
    # Enforce mode while the calendar is unavailable (disabled, loading, stale, error, outside its
    # coverage): allow (signals flow with a visible warning) or hold (new announcements are held).
    news_unavailable_policy: Literal["allow", "hold"] = "allow"
    # Every live decision the news filter touched (SQLite, its own file).
    news_audit_path: str = "data/news_decisions.db"

    # The hourly AI news digest (Phase 8, backend/app/news/digest.py, docs/WEB.md "News"). It only grades
    # sent signals (A / B / C); it never creates, flips, blocks or changes one. Off by default: status
    # "disabled", no request. With it on but no key: still "disabled" (no_key), no request.
    digest_enabled: bool = False
    # Which AI service writes the digest: auto (default: OpenAI when an OpenAI key is set, else Gemini),
    # gemini or openai. A chosen service without its own key stays "disabled" (no_key): the other
    # service's key is never used instead.
    digest_provider: Literal["auto", "gemini", "openai"] = "auto"
    gemini_api_key: SecretStr = SecretStr("")  # only in .env, never shown or logged (Google AI Studio)
    # Empty: the default model named in backend/app/news/digest.py (DEFAULT_MODEL, chosen from Google's
    # model list when Phase 8 was built); set it when Google retires that model.
    gemini_model: str = ""
    gemini_timeout_seconds: float = 30.0
    openai_api_key: SecretStr = SecretStr("")  # only in .env, never shown or logged (platform.openai.com)
    # Empty: the default model named in backend/app/news/digest.py (OPENAI_DEFAULT_MODEL, chosen from
    # OpenAI's pricing page on 2026-12-04); set it when OpenAI retires that model.
    openai_model: str = ""
    openai_timeout_seconds: float = 30.0
    digest_max_requests_per_day: int = 30  # one slot per hour needs 24; a slot is never retried
    digest_expiry_extra_minutes: int = 60  # a slot's digest counts until its hour's end + this
    digest_path: str = "data/news_digests.db"
    # Official RSS / Atom headlines read for the digest (only while it is on and has a key). Names from the
    # allow-list in backend/app/news/headlines.py (FEEDS): fed, fed_all, bls_empsit, bls_cpi, bls_ppi, bls_jolts.
    headline_sources: str = "fed,bls_empsit,bls_cpi"
    headline_refresh_minutes: float = 30.0
    headline_max_requests_per_day: int = 150  # all feeds together, per UTC day, kept across restarts
    headlines_path: str = "data/news_headlines.db"

    # Login. Both are written by `python -m backend.scripts.set_password`.
    password_hash: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    session_hours: int = 12
    cookie_secure: bool = False  # set true once the site is served over HTTPS
    # Behind a reverse proxy on the same PC (Tailscale Funnel): every request comes from 127.0.0.1,
    # and the proxy puts the real client address in X-Forwarded-For. True: that header is read for the
    # login brake, but only when the direct peer is a loopback address. Never on without such a proxy.
    trust_proxy_headers: bool = False

    # Email (SMTP). Empty host or recipients: no email is sent.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    email_from: str = ""
    email_to: str = ""  # comma-separated addresses

    @field_validator("signal_timeframe", mode="before")
    @classmethod
    def _signal_timeframe_m15(cls, value: object) -> object:
        # The simulated outcomes are worked out on 900-second candles only (core/simulate.py BAR_SECONDS):
        # another signal timeframe would leave every outcome wrong or unsettled. " m15 " is read as M15.
        text = value.strip().upper() if isinstance(value, str) else value
        if text != "M15":
            raise ValueError(
                "TRADEPILOT_SIGNAL_TIMEFRAME must be M15: the signal rule, its H1 filter and the outcome "
                "simulator work on M15 candles only (the chart's timeframe is a separate view, chosen on the page)"
            )
        return text

    @field_validator("calendar_refresh_hours", mode="before")
    @classmethod
    def _empty_is_default(cls, value: object) -> object:
        # TRADEPILOT_CALENDAR_REFRESH_HOURS= (left empty in .env) means "the provider's default".
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("gemini_model", "openai_model", mode="before")
    @classmethod
    def _model_text(cls, value: object) -> object:
        # TRADEPILOT_GEMINI_MODEL= / TRADEPILOT_OPENAI_MODEL= (left empty) means "the default model";
        # spaces around a name are dropped.
        return value.strip() if isinstance(value, str) else value

    @field_validator("digest_provider", mode="before")
    @classmethod
    def _provider_text(cls, value: object) -> object:
        # TRADEPILOT_DIGEST_PROVIDER= (left empty) means auto; "OpenAI" or " gemini " are read as written.
        if isinstance(value, str):
            value = value.strip().lower()
            return value or "auto"
        return value


@lru_cache
def get_settings() -> Settings:
    return Settings()

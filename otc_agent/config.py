"""Settings, read from environment variables or a .env file (prefix OTC_)."""
from __future__ import annotations

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

INTERVALS = (5, 15, 30, 60)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OTC_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8000
    db_url: str = "sqlite:///otc_agent.db"
    instrument: str = "sim:EURUSD"
    profile: str = "Faizan"

    # signal timing
    candle_seconds: int = 5
    entry_lead_s: float = Field(8.0, ge=4.0, description="candle close -> entry window")
    alert_before_s: float = 3.0
    expiry_s: float = Field(15.0, gt=0)
    max_alert_lateness_s: float = 0.25
    max_clock_uncertainty_s: float = 0.75
    max_signal_delay_s: float = 2.5
    max_move_atr: float = 2.5

    # data quality
    stale_after_s: float = 5.0
    reconnect_after_s: float = 12.0
    candle_grace_s: float = 0.6
    max_flat_fill: int = 3
    backoff_base_s: float = 1.0
    backoff_max_s: float = 30.0

    # strategy and paper trading
    strategy: str = "mean_reversion"
    strategy_params: dict = {}
    stake: float = 10.0
    sim_payout: float = 0.80
    recalibrate_every: int = 25
    history_ticks: int = 500_000
    min_ranked_trades: int = 30

    # Deriv (public, unauthenticated market data only)
    deriv_enabled: bool = True
    deriv_url: str = "wss://api.derivws.com/trading/v1/options/ws/public"
    deriv_symbols: str = "frxEURUSD,R_100"
    deriv_history_ticks: int = 100_000
    broker_price_retention_h: float = 24.0

    # OTC data vendors (each is off until its key is set). See docs/PROVIDERS.md
    otcharts_key: str = ""
    otcharts_url: str = "https://otcharts.com"
    otcharts_venue: str = Field("otc", description="otc = Pocket Option, quotex, iq, binodex")
    otcharts_history_bars: int = Field(4320, ge=0, description="more than one page needs a plan with history")
    quotc_key: str = ""
    quotc_url: str = "wss://wss.quotc.net"
    quotc_symbols: str = "EURUSD"

    # saved replays
    save_replays: bool = True
    keep_replay_data: int = Field(10, ge=1, description="automatic runs whose prices are kept for re-checking")

    # notifications (all optional)
    ntfy_topic: str = ""
    ntfy_url: str = "https://ntfy.sh"
    telegram_token: str = ""
    telegram_chat_id: str = ""
    telegram_api: str = "https://api.telegram.org"
    webhook_url: str = ""

    @model_validator(mode="after")
    def _check(self):
        if self.candle_seconds not in INTERVALS:
            raise ValueError(f"candle_seconds must be one of {INTERVALS}")
        if self.entry_lead_s <= self.alert_before_s:
            raise ValueError("entry_lead_s must be longer than alert_before_s")
        return self

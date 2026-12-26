from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator


class BankerTradeTicket(BaseModel):
    """
    Strongly-typed execution contract between Agent 7 (BANKER) and Agent 8 (SNIPER).
    SNIPER independently validates every incoming ticket against this model before
    submitting any paper, testnet, or live order.
    """

    model_config = ConfigDict(extra="allow")

    proposal_uid: str = Field(min_length=1)
    symbol: str = Field(min_length=1)
    side: Literal["LONG", "SHORT"]
    order_type: str = Field(min_length=1)
    entry_price: float = Field(gt=0)
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)
    quantity: float = Field(gt=0)
    effective_leverage: float = Field(gt=0)
    risk_amount_usd: float = Field(ge=0)
    banker_approved: Literal[True]

    strategy_name: Optional[str] = None
    notional_usd: Optional[float] = None
    margin_required_usd: Optional[float] = None
    max_loss_usd: Optional[float] = None
    liquidation_price: Optional[float] = None
    created_at: Optional[str] = None
    ticket_hash: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _normalize_side(cls, data: object) -> object:
        if isinstance(data, dict) and isinstance(data.get("side"), str):
            return {**data, "side": data["side"].upper()}
        return data

    @model_validator(mode="after")
    def _validate_price_ordering(self) -> BankerTradeTicket:
        if self.side == "LONG" and not (self.stop_loss < self.entry_price < self.take_profit):
            raise ValueError("Invalid LONG SL/entry/TP ordering (expected stop_loss < entry_price < take_profit).")
        if self.side == "SHORT" and not (self.take_profit < self.entry_price < self.stop_loss):
            raise ValueError("Invalid SHORT TP/entry/SL ordering (expected take_profit < entry_price < stop_loss).")
        return self

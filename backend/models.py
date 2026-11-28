from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    request_id: str = Field(min_length=8, max_length=128)
    # The shipment selected in the driver app, so drivers needn't type IDs.
    shipment_id: str | None = Field(default=None, max_length=64)
    # Ignored for drivers, whose conversation is keyed by driver ID.
    session_id: str | None = Field(default=None, min_length=8, max_length=128)


class HoldRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shipment_id: str
    slot_id: str
    idempotency_key: str = Field(min_length=8, max_length=128)


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    hold_id: str
    idempotency_key: str = Field(min_length=8, max_length=128)


class DemoTokenRequest(BaseModel):
    subject: str = "demo-driver"
    role: str = "driver"
    driver_id: str | None = "DRV013"
    facility_id: str | None = None


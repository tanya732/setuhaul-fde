from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = Field(min_length=8, max_length=128)
    request_id: str = Field(min_length=8, max_length=128)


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


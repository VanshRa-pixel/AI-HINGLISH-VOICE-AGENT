"""Pydantic models mirroring the Supabase schema, used for validation
and for structuring tool-call inputs/outputs consistently."""
from __future__ import annotations

import datetime as dt
from typing import Optional
from pydantic import BaseModel, Field


class Customer(BaseModel):
    id: Optional[str] = None
    phone_number: str
    full_name: Optional[str] = None
    email: Optional[str] = None


class Appointment(BaseModel):
    id: Optional[str] = None
    customer_id: str
    call_id: Optional[str] = None
    service_id: str
    staff_id: str
    location_id: str
    start_time: dt.datetime
    end_time: dt.datetime
    status: str = "booked"


class ChatTurn(BaseModel):
    call_id: str
    customer_id: str
    role: str  # user | assistant | system | tool
    content: str
    tool_name: Optional[str] = None
    tool_args: Optional[dict] = None
    tool_result: Optional[dict] = None


class CallSession(BaseModel):
    id: Optional[str] = None
    customer_id: str
    call_sid: str
    status: str = "in_progress"
    started_at: Optional[dt.datetime] = Field(default_factory=dt.datetime.utcnow)

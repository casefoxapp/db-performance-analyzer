# Copyright 2026 CaseFox (https://casefox.com)
# SPDX-License-Identifier: Apache-2.0
from pydantic import BaseModel, Field
from typing import Literal


class SetupRequest(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=12, max_length=200)
    setup_code: str | None = Field(default=None, max_length=200)


class LoginRequest(BaseModel):
    username: str
    password: str


class ChangePassword(BaseModel):
    current_password: str
    new_password: str = Field(min_length=12, max_length=200)


SslMode = Literal["disable", "prefer", "require", "verify-ca", "verify-full"]


class ServerCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    db_type: Literal["mysql", "postgresql", "sqlserver"]
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(ge=1, le=65535)
    database_name: str | None = None
    username: str = Field(min_length=1, max_length=120)
    password: str
    ssl_mode: SslMode = "prefer"
    collect_interval_sec: int = Field(default=60, ge=15, le=3600)
    environment: str = Field(default="production", max_length=40)
    enabled: bool = True


class ServerUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    database_name: str | None = None
    username: str | None = None
    password: str | None = None  # empty or missing keeps the saved password
    ssl_mode: SslMode | None = None
    collect_interval_sec: int | None = Field(default=None, ge=15, le=3600)
    environment: str | None = Field(default=None, max_length=40)
    enabled: bool | None = None


class AdvisorRun(BaseModel):
    use_ai: bool = False


class AISettings(BaseModel):
    enabled: bool = True
    base_url: str = "https://api.openai.com/v1"
    model: str = Field(min_length=1, max_length=120)
    api_key: str | None = None  # None keeps the saved key; "" removes it
    send_query_text: bool = True
    auto_review: bool = False


class ResetPassword(BaseModel):
    new_password: str = Field(min_length=12, max_length=200)


class GeneralSettings(BaseModel):
    retention_days: int = Field(ge=1, le=365)
    auto_advise: bool = True
    webhook_url: str | None = Field(default="", max_length=1000)
    webhook_min_severity: Literal["info", "warning", "critical"] = "warning"


class AskRequest(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    history: list[dict] = []


class QueryRef(BaseModel):
    qkey: str
    use_ai: bool = False


# ------------------------------------------------------------------ 0.4

Severity = Literal["info", "warning", "critical"]


class Channel(BaseModel):
    enabled: bool = False
    url: str | None = Field(default="", max_length=1000)
    to: str | None = Field(default="", max_length=1000)
    min_severity: Severity | None = None
    kinds: list[str] | None = None


class SmsChannel(Channel):
    provider: Literal["twilio", "plivo"] = "twilio"
    account: str | None = Field(default="", max_length=120)  # Twilio Account SID / Plivo Auth ID
    token: str | None = None  # None keeps the saved auth token; "" removes it
    sender: str | None = Field(default="", max_length=40)  # sending number, E.164 (+15551234567)


class AlertRule(BaseModel):
    metric: str = Field(max_length=60)
    op: Literal[">", ">=", "<", "<="]
    value: float
    severity: Severity = "warning"
    server_id: int | None = None
    enabled: bool = True


class AlertSettings(BaseModel):
    min_severity: Severity = "warning"
    kinds: dict[str, bool] = {}
    email: Channel = Channel()
    slack: Channel = Channel()
    teams: Channel = Channel()
    webhook: Channel = Channel()
    sms: SmsChannel = SmsChannel()
    rules: list[AlertRule] = []
    public_url: str | None = Field(default="", max_length=300)
    smtp_host: str | None = Field(default="", max_length=255)
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_user: str | None = Field(default="", max_length=255)
    smtp_password: str | None = None  # None keeps the saved password
    smtp_from: str | None = Field(default="", max_length=255)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    report_enabled: bool = False
    report_day: int = Field(default=0, ge=0, le=6)
    report_hour: int = Field(default=7, ge=0, le=23)
    report_to: str | None = Field(default="", max_length=1000)


class ChannelTest(BaseModel):
    channel: Literal["email", "slack", "teams", "webhook", "sms"]


class MarkerCreate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    version: str | None = Field(default=None, max_length=80)
    server: str | int | None = None  # server id or name; empty = every server
    at: str | None = None  # ISO 8601; default now
    url: str | None = Field(default=None, max_length=500)


class TokenCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=80)
    password: str = Field(min_length=12, max_length=200)
    role: Literal["admin", "viewer"] = "admin"


class UserRole(BaseModel):
    role: Literal["admin", "viewer"]


class AppRule(BaseModel):
    app: str = Field(min_length=1, max_length=80)
    pattern: str = Field(min_length=1, max_length=300)
    field: Literal["text", "schema"] = "text"


class CloudWatchOptions(BaseModel):
    enabled: bool = False
    region: str | None = Field(default="", max_length=40)
    instance_id: str | None = Field(default="", max_length=120)
    cluster_id: str | None = Field(default="", max_length=120)
    access_key_id: str | None = Field(default="", max_length=128)
    secret_access_key: str | None = None  # None keeps the saved secret; "" removes it


class ServerOptions(BaseModel):
    app_rules: list[AppRule] = []
    cloudwatch: CloudWatchOptions = CloudWatchOptions()
    disk_size_gb: float | None = Field(default=None, ge=0)

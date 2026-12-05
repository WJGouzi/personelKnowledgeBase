from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from kb.database import model_configuration_state, transaction
from kb.models import Model, ModelCall, ModelCallContext, Setting

SETTING = "model_cost_settings"
ZONE = ZoneInfo("Asia/Shanghai")
BUCKETS = ("input", "cache_read", "cache_write", "output")
MILLION = Decimal(1_000_000)
AMOUNT = Annotated[Decimal, Field(ge=0, max_digits=14, decimal_places=6, allow_inf_nan=False)]
CURRENCY = Literal["CNY", "USD"]
USAGE_KEYS = {
    "input_tokens", "output_tokens", "prompt_tokens", "completion_tokens", "total_tokens",
    "prompt_cache_hit_tokens", "prompt_cache_miss_tokens", "cache_read_input_tokens", "cache_creation_input_tokens",
}


class Rate(BaseModel):
    currency: CURRENCY = "CNY"
    input: AMOUNT | None = None
    cache_read: AMOUNT | None = None
    cache_write: AMOUNT | None = None
    output: AMOUNT | None = None
    per_request: AMOUNT | None = None


class CostSettings(BaseModel):
    revision: int = 0
    rates: dict[str, Rate] = Field(default_factory=dict, max_length=200)
    currency: CURRENCY = "CNY"
    daily_limit: AMOUNT | None = None
    monthly_limit: AMOUNT | None = None
    warning_percent: int = Field(default=80, ge=1, le=100)


def settings_for(session):
    row = session.get(Setting, SETTING)
    return CostSettings.model_validate(row.value) if row else CostSettings()


def token_count(value):
    return value if type(value) is int and 0 <= value < 10**12 else None


def filter_usage(reported):
    if not isinstance(reported, dict):
        return {}
    usage = {key: value for key in USAGE_KEYS if (value := token_count(reported.get(key))) is not None}
    details = reported.get("prompt_tokens_details")
    if isinstance(details, dict):
        for key, label in (("cached_tokens", "prompt_cache_hit_tokens"), ("cache_write_tokens", "prompt_cache_write_tokens")):
            if label not in usage and (value := token_count(details.get(key))) is not None:
                usage[label] = value
    return usage


def normalize_usage(usage, endpoint):
    if not usage:
        return {}
    output = usage.get("output_tokens", usage.get("completion_tokens"))
    total = usage.get("total_tokens")
    if endpoint == "/messages":
        source = usage.get("input_tokens")
        read = usage.get("cache_read_input_tokens", 0)
        write = usage.get("cache_creation_input_tokens", 0)
    else:
        read = usage.get("prompt_cache_hit_tokens", 0)
        write = usage.get("prompt_cache_write_tokens", 0)
        prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
        if prompt is None and total is not None and (endpoint in {"/embeddings", "/rerank"} or output is not None):
            prompt = max(0, total - (output or 0))
        if prompt is not None:
            read = min(prompt, read)
            write = min(prompt - read, write)
        source = max(0, prompt - read - write) if prompt is not None else usage.get("prompt_cache_miss_tokens")
    if endpoint in {"/embeddings", "/rerank"} and output is None:
        output = 0
    counts = dict(input=source, cache_read=read, cache_write=write, output=output)
    if total is not None:
        counts["unclassified"] = max(0, total - sum(value for value in counts.values() if value is not None))
    return counts


def calculate_cost(rate, counts, request_count=1):
    if rate is None:
        return None
    subtotal = (rate.per_request or Decimal(0)) * request_count
    priced = rate.per_request is not None
    missing = []
    request_only = rate.per_request is not None and all(getattr(rate, key) is None for key in BUCKETS)
    for key in BUCKETS:
        number = counts.get(key)
        price = getattr(rate, key)
        if number and price is not None:
            subtotal += price * number / MILLION
            priced = True
        elif not request_only and (number is None or (number and price is None)):
            missing.append(key)
    if counts.get("unclassified") and not request_only:
        missing.append("unclassified")
    return {"currency": rate.currency, "amount": format(subtotal, "f") if priced or not missing else None, "missing": missing,
            "rates": rate.model_dump(mode="json")}


def empty_totals():
    return {"calls": 0, "unpriced": 0, "unreported": 0, "tokens": {key: 0 for key in (*BUCKETS, "unclassified")},
            "amounts": defaultdict(Decimal)}


def add_usage(totals, counts, cost):
    totals["calls"] += 1
    totals["unreported"] += not counts
    totals["unpriced"] += not cost or bool(cost["missing"])
    for key in totals["tokens"]:
        totals["tokens"][key] += counts.get(key) or 0
    if cost and cost["amount"] is not None:
        totals["amounts"][cost["currency"]] += Decimal(cost["amount"])


def public_totals(totals):
    return {**totals, "amounts": {currency: format(amount, "f") for currency, amount in totals["amounts"].items()}}


def operation_totals(session, operation_id, started_at):
    totals = empty_totals()
    rows = session.scalars(
        select(ModelCallContext.details).join(ModelCall, ModelCall.id == ModelCallContext.call_id).where(
            ModelCall.created_at >= started_at, ModelCallContext.details["operation_id"].as_string() == operation_id,
        )
    )
    for entry in rows:
        add_usage(totals, entry.get("token_buckets", {}), entry.get("cost"))
    return public_totals(totals)


def ledger(factory, settings, now=None):
    now = (now or datetime.now(timezone.utc)).astimezone(ZONE)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    today, month = empty_totals(), empty_totals()
    days, models, purposes = (defaultdict(empty_totals) for _ in range(3))
    recent = []
    with factory() as session:
        rows = session.execute(
            select(ModelCall, ModelCallContext.details)
            .outerjoin(ModelCallContext)
            .where(ModelCall.created_at >= start, ModelCall.created_at <= now)
            .order_by(ModelCall.created_at.desc(), ModelCall.id)
            .execution_options(yield_per=250)
        )
        for call, context in rows:
            context = context or {}
            timestamp = call.created_at
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            day = timestamp.astimezone(ZONE).date()
            counts = context.get("token_buckets", normalize_usage(call.usage, call.endpoint))
            cost = context.get("cost")
            purpose = context.get("purpose") or "unknown"
            model = (call.model_id, context.get("model_name") or call.model_id)
            for group in (month, days[day.isoformat()], models[model], purposes[purpose]):
                add_usage(group, counts, cost)
            if day == now.date():
                add_usage(today, counts, cost)
            if len(recent) < 40:
                recent.append({"id": call.id, "created_at": timestamp, "model_name": model[1], "purpose": purpose,
                               "status_code": call.status_code, "tokens": counts, "cost": cost})
    budgets = []
    for period, total, limit in (("day", today, settings.daily_limit), ("month", month, settings.monthly_limit)):
        amount = total["amounts"].get(settings.currency, Decimal(0))
        ratio = amount * 100 / limit if limit else None
        status = ("disabled" if limit is None else "reached" if amount >= limit else
                  "warning" if ratio >= settings.warning_percent else "normal")
        budgets.append({"period": period, "currency": settings.currency, "status": status,
                        "amount": str(amount), "limit": str(limit) if limit is not None else None,
                        "percent": float(ratio) if ratio is not None else None})
    return {"today": public_totals(today), "month": public_totals(month), "budgets": budgets,
            "days": [{"date": key, **public_totals(value)} for key, value in sorted(days.items())],
            "models": [{"id": key[0], "label": key[1], **public_totals(value)} for key, value in models.items()],
            "purposes": [{"label": key, **public_totals(value)} for key, value in purposes.items()], "recent": recent}


def install_costs(app, factory):
    @app.get("/api/costs/settings")
    def cost_settings():
        with factory() as session:
            return settings_for(session)

    @app.put("/api/costs/settings")
    def update_cost_settings(body: CostSettings):
        with transaction(factory) as session:
            # Serialize cost setting edits without changing the model configuration revision.
            model_configuration_state(session)
            previous = settings_for(session)
            if previous.revision != body.revision:
                raise HTTPException(409, "计费设置已变化，请刷新后重试")
            added = body.rates.keys() - previous.rates.keys()
            if any(session.get(Model, model_id) is None for model_id in added):
                raise ValueError("所选模型已不存在")
            body.revision += 1
            session.merge(Setting(name=SETTING, value=body.model_dump(mode="json")))
            return body

    @app.get("/api/costs")
    def cost_summary():
        with factory() as session:
            configuration = settings_for(session)
        return ledger(factory, configuration)

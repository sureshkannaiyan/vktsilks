from __future__ import annotations

import json
import httpx


class AICreditsLow(RuntimeError):
    def __init__(self, providers: list[str]):
        self.providers = list(dict.fromkeys(providers))
        names = " and ".join(self.providers)
        super().__init__(f"AI credits are insufficient for {names}. Please add AI credits to proceed.")


def provider_credits_low(exc: Exception) -> bool:
    if not isinstance(exc, httpx.HTTPStatusError):
        return False
    response = exc.response
    try:
        payload = response.json()
        text = json.dumps(payload, ensure_ascii=False).lower()
    except (ValueError, TypeError):
        text = (response.text or "").lower()
    explicit = (
        "insufficient_quota", "billing_hard_limit", "billing limit", "insufficient credits",
        "insufficient credit", "low balance", "not enough credits", "out of credits",
        "credit balance", "wallet balance", "payment required", "exceeded your current quota",
        "quota exceeded", "billing_not_active", "credits are exhausted", "no credits", "balance is insufficient",
    )
    return response.status_code == 402 or any(term in text for term in explicit)


def credits_message(provider: str) -> str:
    return f"{provider} AI credits are insufficient. Please add AI credits to proceed, then try again."

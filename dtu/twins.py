"""Digital Twin Universe (DTU) for QuotaPulse external SaaS dependencies.

Inspired by StrongDM's DTU pattern: high-fidelity behavioral clones of Stripe & Slack
that run locally at thousands of scenarios/sec with deterministic chaos injection
(429 rate limits, duplicate webhook deliveries, transient 503s) and zero API cost.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


class DTUTransientError(RuntimeError):
    """Retryable transient error (e.g. HTTP 429 or 503) simulated by a Digital Twin."""

    retryable = True


@dataclass
class StripeDigitalTwin:
    """Behavioral twin of Stripe PaymentIntents & Webhook delivery."""

    fail_first_n_429: int = 0
    duplicate_webhook_count: int = 1
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _payment_intents: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    _by_idempotency: Dict[str, str] = field(default_factory=dict)
    _calls: List[Dict[str, Any]] = field(default_factory=list)
    _failures_injected: int = 0

    def create_payment_intent(
        self,
        tenant_id: str,
        invoice_id: str,
        amount_cents: int,
        idempotency_key: str,
    ) -> Dict[str, Any]:
        with self._lock:
            self._calls.append(
                {
                    "op": "create_payment_intent",
                    "tenant_id": tenant_id,
                    "invoice_id": invoice_id,
                    "amount_cents": amount_cents,
                    "idempotency_key": idempotency_key,
                }
            )
            if self._failures_injected < self.fail_first_n_429:
                self._failures_injected += 1
                raise DTUTransientError("429 Too Many Requests (Stripe DTU injected)")

            if idempotency_key in self._by_idempotency:
                pi_id = self._by_idempotency[idempotency_key]
                return dict(self._payment_intents[pi_id])

            pi_id = f"pi_dtu_{len(self._payment_intents) + 1}"
            pi = {
                "id": pi_id,
                "tenant_id": tenant_id,
                "invoice_id": invoice_id,
                "amount_cents": amount_cents,
                "status": "requires_confirmation",
            }
            self._payment_intents[pi_id] = pi
            self._by_idempotency[idempotency_key] = pi_id
            return dict(pi)

    def confirm_and_emit_webhooks(
        self,
        pi_id: str,
        webhook_handler: Callable[[Dict[str, Any]], Any],
    ) -> List[Any]:
        """Simulates Stripe confirming payment and delivering 1..N duplicate webhooks."""
        with self._lock:
            pi = self._payment_intents[pi_id]
            pi["status"] = "succeeded"
            event = {
                "id": f"evt_dtu_{pi_id}",
                "type": "invoice.payment_succeeded",
                "data": {
                    "payment_intent_id": pi_id,
                    "tenant_id": pi["tenant_id"],
                    "invoice_id": pi["invoice_id"],
                    "amount_cents": pi["amount_cents"],
                },
            }
        results = []
        for _ in range(max(1, self.duplicate_webhook_count)):
            results.append(webhook_handler(dict(event)))
        return results

    @property
    def telemetry(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "total_calls": len(self._calls),
                "unique_payment_intents": len(self._payment_intents),
                "failures_injected": self._failures_injected,
            }


@dataclass
class SlackDigitalTwin:
    """Behavioral twin of Slack Incoming Webhook API for quota alerts."""

    fail_first_n_503: int = 0
    _lock: threading.RLock = field(default_factory=threading.RLock)
    _messages: List[Dict[str, Any]] = field(default_factory=list)
    _failures_injected: int = 0

    def post_quota_alert(
        self,
        tenant_id: str,
        threshold_pct: int,
        usage_pct: float,
        dedupe_key: str,
    ) -> Dict[str, Any]:
        with self._lock:
            if self._failures_injected < self.fail_first_n_503:
                self._failures_injected += 1
                raise DTUTransientError("503 Service Unavailable (Slack DTU injected)")

            msg = {
                "tenant_id": tenant_id,
                "threshold_pct": threshold_pct,
                "usage_pct": usage_pct,
                "dedupe_key": dedupe_key,
            }
            self._messages.append(msg)
            return {"ok": True, "ts": f"dtu_{len(self._messages)}"}

    @property
    def messages(self) -> List[Dict[str, Any]]:
        with self._lock:
            return list(self._messages)

    @property
    def telemetry(self) -> Dict[str, Any]:
        with self._lock:
            dedupe_keys = [m["dedupe_key"] for m in self._messages]
            return {
                "total_alerts": len(self._messages),
                "unique_alert_keys": len(set(dedupe_keys)),
                "duplicate_alerts": len(dedupe_keys) - len(set(dedupe_keys)),
                "failures_injected": self._failures_injected,
            }

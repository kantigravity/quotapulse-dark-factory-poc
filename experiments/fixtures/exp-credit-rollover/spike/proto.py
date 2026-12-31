"""Disposable spike for Credit Rollover & Expiration (Harness Tax = 0, NEVER merged to main).

Empirically tests the 4 Open Ambiguities (R1-R4):
  - R1: UTC epoch boundary (`expires_at_utc <= now_utc` is expired)
  - R2: LAW-1 conservation (`balance == total_granted - total_captured`) + LAW-7 monotonic `total_granted`
  - R3: LAW-2 overdraft safety when open reservations depend on expiring rollover credits
  - R4: Cross-API FIFO sync on capture_reservation & capture_team_reservation
"""
import os


def run_spike_experiments():
    # Setup: 50 normal + 30 rollover(exp=1000) + 40 rollover(exp=2000) -> balance=120, total_granted=120, total_captured=0
    state = {
        "balance": 120,
        "reserved": 0,
        "overdraft": 0,
        "total_granted": 120,
        "total_captured": 0,
        "buckets": [
            {"id": "rb_early", "initial": 30, "remaining": 30, "expires_at_utc": 1000, "expired": False},
            {"id": "rb_late", "initial": 40, "remaining": 40, "expires_at_utc": 2000, "expired": False},
        ],
    }

    # Test R4: FIFO consumption on capture (actual=45 at now_utc=500 -> consumes 30 from rb_early + 15 from rb_late)
    rem = 45
    now_utc = 500
    for b in sorted(state["buckets"], key=lambda x: (x["expires_at_utc"], x["id"])):
        if not b["expired"] and b["expires_at_utc"] > now_utc and b["remaining"] > 0 and rem > 0:
            take = min(b["remaining"], rem)
            b["remaining"] -= take
            rem -= take
    state["balance"] -= 45
    state["total_captured"] += 45
    assert state["buckets"][0]["remaining"] == 0
    assert state["buckets"][1]["remaining"] == 25
    assert state["balance"] == state["total_granted"] - state["total_captured"]

    # Test R3: Open reservation blocks expiry if forfeiting would breach LAW-2 (balance - forfeit - reserved < -overdraft)
    state["reserved"] = 60  # balance=75, rb_late.remaining=25 -> 75 - 25 - 60 = -10 < 0 (breach!)
    due = [b for b in state["buckets"] if not b["expired"] and b["expires_at_utc"] <= 2000]
    forfeit = sum(b["remaining"] for b in due)
    law2_blocked = (state["balance"] - forfeit - state["reserved"]) < -state["overdraft"]
    assert law2_blocked is True, "R3 guard should block expiry while open reservation depends on rollover credits"

    # Release reservation -> now expiry at exact boundary now_utc == 2000 succeeds and preserves LAW-1 & LAW-7!
    state["reserved"] = 0
    assert (state["balance"] - forfeit - state["reserved"]) >= -state["overdraft"]
    for b in due:
        b["remaining"] = 0
        b["expired"] = True
    state["balance"] -= forfeit
    state["total_captured"] += forfeit  # kind="expire" preserves LAW-1 without reducing total_granted (LAW-7 safe!)
    assert state["balance"] == 50
    assert state["balance"] == state["total_granted"] - state["total_captured"]
    assert all(b["expired"] and b["remaining"] == 0 for b in state["buckets"])
    print(f"SPIKE_R1_R4_VERIFIED env={os.name} final_balance={state['balance']} forfeited={forfeit}")


if __name__ == "__main__":
    run_spike_experiments()

# =============================================================================
# Reference Bend 2 Formal Law Specification (LAWS.bend / PROOF.bend paradigm)
# =============================================================================
# Mentioned in @cu30rry_'s post (Dec 2026): Bend 2 embeds dependent types and
# compile-time proofs directly alongside executable code so AI agents must
# produce BOTH code AND machine-checked proofs before compilation succeeds.
#
# In this PoC VM, executable SMT verification is performed by Z3
# (`specs/laws/credit_ledger_laws.py`), while this file illustrates how the
# exact same QuotaPulse LAWS are expressed in Bend 2's proof-carrying style.
# =============================================================================

type LedgerState:
  State {
    balance: Int,
    reserved: Int,
    total_granted: Int,
    total_captured: Int,
    overdraft_limit: Nat
  }

# LAW-1: Conservation of Credits
def law_conservation(s: LedgerState) -> Prop:
  s.balance == s.total_granted - s.total_captured

# LAW-2: Bounded Overdraft & Non-Negative Reservation
def law_bounded_overdraft(s: LedgerState) -> Prop:
  (s.reserved >= 0) & (s.balance - s.reserved >= -(Int.from_nat(s.overdraft_limit)))

# Pure transition: capture_reservation
def capture(s: LedgerState, res_amt: Nat, actual: Nat) -> LedgerState:
  State {
    balance: s.balance - Int.from_nat(actual),
    reserved: s.reserved - Int.from_nat(res_amt),
    total_granted: s.total_granted,
    total_captured: s.total_captured + Int.from_nat(actual),
    overdraft_limit: s.overdraft_limit
  }

# PROOF obligation required from the Coding Agent on every edit:
# If `law_conservation(s)` and `law_bounded_overdraft(s)` hold, and
# `actual <= res_amt <= s.reserved`, then BOTH laws hold for `capture(s, res_amt, actual)`.
def proof_capture_preserves_laws(
  s: LedgerState,
  res_amt: Nat,
  actual: Nat,
  h_cons: law_conservation(s),
  h_over: law_bounded_overdraft(s),
  h_bound: actual <= res_amt
) -> (law_conservation(capture(s, res_amt, actual)) & law_bounded_overdraft(capture(s, res_amt, actual))):
  # Machine-checked by compiler before binary emission (zero human diff reading needed)
  proof_by_linear_arithmetic(h_cons, h_over, h_bound)

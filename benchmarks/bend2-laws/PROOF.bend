import Base
import ./Ledger.bend as L
import ./LAWS.bend as Laws

# ============================================================================
# AI-Authored Machine-Checked Proofs (Verified by `bend PROOF.bend --verdict`)
# ============================================================================

# Helper lemma: (amt + b) + c == amt + (b + c)
law add_assoc:
  for amt: Nat
  for b: Nat
  for c: Nat
  {Nat.add(Nat.add(amt, b), c) == Nat.add(amt, Nat.add(b, c)) : Nat}

def add_assoc(amt, b, c):
  match amt:
    case 0n:
      {==}
    case 1n+p:
      %add_assoc(p, b, c) : {1n+Nat.add(Nat.add(p, b), c) == 1n+_ : Nat}
      {==}

# Helper: reserve_if_allowed preserves balance + captured == granted for BOTH Bool branches
law reserve_if_conserves:
  for ok: Bool
  for b: Nat
  for r: Nat
  for g: Nat
  for c: Nat
  for amt: Nat
  for h: {Nat.add(b, c) == g : Nat}
  {Nat.add(
    L.state_balance(L.reserve_if_allowed(ok, b, r, g, c, amt)),
    L.state_captured(L.reserve_if_allowed(ok, b, r, g, c, amt))
  ) == L.state_granted(L.reserve_if_allowed(ok, b, r, g, c, amt)) : Nat}

def reserve_if_conserves(ok, b, r, g, c, amt, h):
  match ok:
    case True{}:
      h
    case False{}:
      h

# PROOF LAW-1a: grant_credits preserves credit conservation for ALL Nat inputs
def Laws.law1_grant_conserves(b, r, g, c, amt, h):
  %h : {Nat.add(Nat.add(amt, b), c) == Nat.add(amt, _) : Nat}
  add_assoc(amt, b, c)

# PROOF LAW-1b: reserve_credits preserves credit conservation for ALL Nat inputs
def Laws.law1_reserve_conserves(b, r, g, c, amt, h):
  reserve_if_conserves(Nat.is_le(Nat.add(r, amt), b), b, r, g, c, amt, h)

# PROOF LAW-1c: release_reservation preserves credit conservation for ALL Nat inputs
def Laws.law1_release_conserves(b, r, g, c, amt, h):
  h

# PROOF LAW-2: Zero-balance account rejects any 1n+amt reservation
def Laws.law2_zero_balance_blocks_reserve(g, c, amt):
  {==}

# PROOF LAW-5a: PAID has zero outgoing transitions
def Laws.law5_paid_is_terminal(dst):
  match dst:
    case L.Draft{}:
      {==}
    case L.Issued{}:
      {==}
    case L.Paid{}:
      {==}
    case L.Voided{}:
      {==}

# PROOF LAW-5b: VOIDED has zero outgoing transitions
def Laws.law5_voided_is_terminal(dst):
  match dst:
    case L.Draft{}:
      {==}
    case L.Issued{}:
      {==}
    case L.Paid{}:
      {==}
    case L.Voided{}:
      {==}

# PROOF LAW-5c: DRAFT -> PAID is forbidden
def Laws.law5_no_draft_to_paid():
  {==}

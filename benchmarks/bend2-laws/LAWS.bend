import Base
import ./Ledger.bend as L

# ============================================================================
# Human-Authored Laws for QuotaPulse (AI agents MUST NOT edit LAWS.bend)
# ============================================================================

# LAW-1a: Granting any amount `amt` preserves Credit Conservation:
#         balance + total_captured == total_granted
law law1_grant_conserves:
  for b: Nat
  for r: Nat
  for g: Nat
  for c: Nat
  for +amt: Nat
  for h: {Nat.add(b, c) == g : Nat}
  {Nat.add(
    L.state_balance(L.grant_credits(L.State{b, r, g, c}, amt)),
    L.state_captured(L.grant_credits(L.State{b, r, g, c}, amt))
  ) == L.state_granted(L.grant_credits(L.State{b, r, g, c}, amt)) : Nat}

# LAW-1b: Reserving credits never alters balance, captured, or granted -> conservation holds
law law1_reserve_conserves:
  for +b: Nat
  for +r: Nat
  for g: Nat
  for c: Nat
  for +amt: Nat
  for h: {Nat.add(b, c) == g : Nat}
  {Nat.add(
    L.state_balance(L.reserve_credits(L.State{b, r, g, c}, amt)),
    L.state_captured(L.reserve_credits(L.State{b, r, g, c}, amt))
  ) == L.state_granted(L.reserve_credits(L.State{b, r, g, c}, amt)) : Nat}

# LAW-1c: Releasing a reservation preserves Credit Conservation
law law1_release_conserves:
  for b: Nat
  for r: Nat
  for g: Nat
  for c: Nat
  for amt: Nat
  for h: {Nat.add(b, c) == g : Nat}
  {Nat.add(
    L.state_balance(L.release_reservation(L.State{b, r, g, c}, amt)),
    L.state_captured(L.release_reservation(L.State{b, r, g, c}, amt))
  ) == L.state_granted(L.release_reservation(L.State{b, r, g, c}, amt)) : Nat}

# LAW-2: Zero-balance Free tenant can NEVER reserve positive credits (1n + amt)
law law2_zero_balance_blocks_reserve:
  for g: Nat
  for c: Nat
  for +amt: Nat
  {L.state_reserved(L.reserve_credits(L.State{0n, 0n, g, c}, 1n+amt)) == 0n : Nat}

# LAW-5a: PAID is a terminal absorbing state (no outgoing transitions for ANY dst)
law law5_paid_is_terminal:
  for dst: L.InvoiceStatus
  {L.can_transition(L.Paid{}, dst) == False{} : Bool}

# LAW-5b: VOIDED is a terminal absorbing state (no outgoing transitions for ANY dst)
law law5_voided_is_terminal:
  for dst: L.InvoiceStatus
  {L.can_transition(L.Voided{}, dst) == False{} : Bool}

# LAW-5c: DRAFT cannot jump directly to PAID
law law5_no_draft_to_paid:
  {L.can_transition(L.Draft{}, L.Paid{}) == False{} : Bool}

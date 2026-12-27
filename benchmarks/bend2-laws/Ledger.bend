import Base

type LedgerState is Data:
  State{balance: Nat, reserved: Nat, total_granted: Nat, total_captured: Nat}

type InvoiceStatus is Data:
  Draft{}
  Issued{}
  Paid{}
  Voided{}

def state_balance(s: LedgerState) -> Nat:
  match s:
    case State{b, _, _, _}:
      b

def state_reserved(s: LedgerState) -> Nat:
  match s:
    case State{_, r, _, _}:
      r

def state_granted(s: LedgerState) -> Nat:
  match s:
    case State{_, _, g, _}:
      g

def state_captured(s: LedgerState) -> Nat:
  match s:
    case State{_, _, _, c}:
      c

# Pure transition: Grant credits
def grant_credits(s: LedgerState, +amt: Nat) -> LedgerState:
  match s:
    case State{b, r, g, c}:
      State{Nat.add(amt, b), r, Nat.add(amt, g), c}

# Helper matching on Bool (Bend 2.0.41 has no `if` expression yet)
def reserve_if_allowed(ok: Bool, b: Nat, r: Nat, g: Nat, c: Nat, amt: Nat) -> LedgerState:
  match ok:
    case True{}:
      State{b, Nat.add(r, amt), g, c}
    case False{}:
      State{b, r, g, c}

# Pure transition: Reserve credits (Free tier: reserved + amt <= balance)
def reserve_credits(s: LedgerState, +amt: Nat) -> LedgerState:
  match s:
    case State{+b, +r, g, c}:
      reserve_if_allowed(Nat.is_le(Nat.add(r, amt), b), b, r, g, c, amt)

# Pure transition: Release reservation (bounded by reserved)
def release_reservation(s: LedgerState, amt: Nat) -> LedgerState:
  match s:
    case State{b, r, g, c}:
      State{b, Nat.sub(r, amt), g, c}

# Pure transition table: Invoice State Machine (LAW-5)
def can_transition(src: InvoiceStatus, dst: InvoiceStatus) -> Bool:
  match src dst:
    case Draft{} Issued{}:
      True{}
    case Draft{} Voided{}:
      True{}
    case Issued{} Paid{}:
      True{}
    case Issued{} Voided{}:
      True{}
    case _ _:
      False{}

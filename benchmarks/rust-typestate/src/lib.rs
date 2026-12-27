//! QuotaPulse Pure Functional Core in Rust (`#![forbid(unsafe_code)]`, `#![no_std]`-compatible design).
//!
//! Demonstrates Rust's compile-time AI guardrails:
//! 1. Physical I/O isolation: `#![no_std]` (using only `extern crate alloc`) makes it a COMPILE ERROR
//!    for an AI agent to import `std::fs`, `std::net`, `std::time`, or SQLite inside the domain core!
//! 2. Typestate Pattern + Affine Ownership (move semantics): `Invoice<Draft>` -> `Invoice<Issued>`
//!    -> `Invoice<Paid> | Invoice<Voided>`. Consuming `self` makes double-transition and
//!    `void(paid_invoice)` mathematically UNCOMPILABLE!
//! 3. NonZero/Positive newtypes (`PositiveCredits`) eliminate invalid-amount states at construction.

#![no_std]
#![forbid(unsafe_code)]

extern crate alloc;

use alloc::collections::BTreeSet;
use alloc::string::{String, ToString};
use alloc::vec::Vec;
use core::marker::PhantomData;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PlanTier {
    Free,
    Pro,
    Enterprise,
}

impl PlanTier {
    pub const fn overdraft_limit(self) -> i64 {
        match self {
            PlanTier::Free => 0,
            PlanTier::Pro => 100,
            PlanTier::Enterprise => 1000,
        }
    }
}

/// Newtype guaranteeing strictly positive credits (> 0) at construction.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct PositiveCredits(i64);

impl PositiveCredits {
    pub fn new(value: i64) -> Result<Self, DomainError> {
        if value > 0 {
            Ok(Self(value))
        } else {
            Err(DomainError::InvalidAmount)
        }
    }

    pub const fn get(self) -> i64 {
        self.0
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DomainError {
    InvalidAmount,
    InsufficientCredits,
    ReservationNotFound,
    ReservationNotOpen,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ReservationStatus {
    Open,
    Captured { actual: i64 },
    Released,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Reservation {
    pub reservation_id: String,
    pub amount: PositiveCredits,
    pub status: ReservationStatus,
    pub idempotency_key: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TenantState {
    pub tenant_id: String,
    pub plan: PlanTier,
    pub balance: i64,
    pub reserved: i64,
    pub total_granted: i64,
    pub total_captured: i64,
    pub reservations: Vec<Reservation>,
    pub processed_keys: BTreeSet<String>,
}

impl TenantState {
    pub fn new(tenant_id: &str, plan: PlanTier, initial_credits: i64) -> Result<Self, DomainError> {
        if initial_credits < 0 {
            return Err(DomainError::InvalidAmount);
        }
        let mut st = Self {
            tenant_id: tenant_id.to_string(),
            plan,
            balance: 0,
            reserved: 0,
            total_granted: 0,
            total_captured: 0,
            reservations: Vec::new(),
            processed_keys: BTreeSet::new(),
        };
        if initial_credits > 0 {
            let amt = PositiveCredits::new(initial_credits)?;
            (st, _) = st.grant_credits(amt, "init");
        }
        Ok(st)
    }

    pub const fn available_credits(&self) -> i64 {
        self.balance - self.reserved
    }

    pub fn grant_credits(mut self, amount: PositiveCredits, key: &str) -> (Self, bool) {
        let mut scoped = String::from("grant:");
        scoped.push_str(key);
        if self.processed_keys.contains(&scoped) {
            return (self, false);
        }
        self.balance += amount.get();
        self.total_granted += amount.get();
        self.processed_keys.insert(scoped);
        (self, true)
    }

    pub fn reserve_credits(
        mut self,
        reservation_id: &str,
        amount: PositiveCredits,
        key: &str,
    ) -> Result<(Self, bool), DomainError> {
        let mut scoped = String::from("reserve:");
        scoped.push_str(key);
        if self.processed_keys.contains(&scoped) {
            return Ok((self, false));
        }
        let projected_available = self.balance - (self.reserved + amount.get());
        if projected_available < -self.plan.overdraft_limit() {
            return Err(DomainError::InsufficientCredits);
        }
        self.reserved += amount.get();
        self.reservations.push(Reservation {
            reservation_id: reservation_id.to_string(),
            amount,
            status: ReservationStatus::Open,
            idempotency_key: scoped.clone(),
        });
        self.processed_keys.insert(scoped);
        Ok((self, true))
    }

    pub fn capture_reservation(
        mut self,
        reservation_id: &str,
        actual_amount: i64,
        key: &str,
    ) -> Result<(Self, bool), DomainError> {
        let mut scoped = String::from("capture:");
        scoped.push_str(reservation_id);
        scoped.push(':');
        scoped.push_str(key);
        if self.processed_keys.contains(&scoped) {
            return Ok((self, false));
        }
        let res = self
            .reservations
            .iter_mut()
            .find(|r| r.reservation_id == reservation_id)
            .ok_or(DomainError::ReservationNotFound)?;
        if res.status != ReservationStatus::Open {
            return Err(DomainError::ReservationNotOpen);
        }
        if actual_amount < 0 || actual_amount > res.amount.get() {
            return Err(DomainError::InvalidAmount);
        }
        let held = res.amount.get();
        res.status = ReservationStatus::Captured { actual: actual_amount };
        self.balance -= actual_amount;
        self.reserved -= held;
        self.total_captured += actual_amount;
        self.processed_keys.insert(scoped);
        Ok((self, true))
    }

    pub fn release_reservation(
        mut self,
        reservation_id: &str,
        key: &str,
    ) -> Result<(Self, bool), DomainError> {
        let mut scoped = String::from("release:");
        scoped.push_str(reservation_id);
        scoped.push(':');
        scoped.push_str(key);
        if self.processed_keys.contains(&scoped) {
            return Ok((self, false));
        }
        let res = self
            .reservations
            .iter_mut()
            .find(|r| r.reservation_id == reservation_id)
            .ok_or(DomainError::ReservationNotFound)?;
        if res.status != ReservationStatus::Open {
            return Err(DomainError::ReservationNotOpen);
        }
        let held = res.amount.get();
        res.status = ReservationStatus::Released;
        self.reserved -= held;
        self.processed_keys.insert(scoped);
        Ok((self, true))
    }

    pub fn verify_invariants(&self) -> Result<(), &'static str> {
        if self.balance != self.total_granted - self.total_captured {
            return Err("LAW-1 violation: balance != total_granted - total_captured");
        }
        if self.reserved < 0 || self.available_credits() < -self.plan.overdraft_limit() {
            return Err("LAW-2 violation: overdraft or negative reserved");
        }
        let open_sum: i64 = self
            .reservations
            .iter()
            .filter(|r| r.status == ReservationStatus::Open)
            .map(|r| r.amount.get())
            .sum();
        if self.reserved != open_sum {
            return Err("LAW-3 violation: reserved != sum(open)");
        }
        Ok(())
    }
}

pub struct Draft;
pub struct Issued;
pub struct Paid;
pub struct Voided;

/// LAW-5: Compile-Time Typestate Invoice State Machine (Zero Runtime Cost!).
///
/// Moving `self` by value prevents BOTH illegal transitions AND use-after-transition.
///
/// ```compile_fail
/// use quotapulse_core::{Invoice, PositiveCredits};
/// let draft = Invoice::new_draft("inv_1", "t1", PositiveCredits::new(5000).unwrap());
/// let issued = draft.issue();
/// let paid = issued.pay("evt_1");
/// let _illegal = paid.void(); // COMPILE ERROR: no method `void` on `Invoice<Paid>`!
/// ```
///
/// ```compile_fail
/// use quotapulse_core::{Invoice, PositiveCredits};
/// let draft = Invoice::new_draft("inv_2", "t1", PositiveCredits::new(5000).unwrap());
/// let _illegal = draft.pay("evt_1"); // COMPILE ERROR: cannot pay a Draft invoice!
/// ```
///
/// ```compile_fail
/// use quotapulse_core::{Invoice, PositiveCredits};
/// let draft = Invoice::new_draft("inv_3", "t1", PositiveCredits::new(5000).unwrap());
/// let _issued1 = draft.issue();
/// let _issued2 = draft.issue(); // COMPILE ERROR: affine move prevents double-issue!
/// ```
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Invoice<S> {
    pub invoice_id: String,
    pub tenant_id: String,
    pub amount_cents: PositiveCredits,
    pub payment_event_id: Option<String>,
    _state: PhantomData<S>,
}

impl Invoice<Draft> {
    pub fn new_draft(invoice_id: &str, tenant_id: &str, amount_cents: PositiveCredits) -> Self {
        Self {
            invoice_id: invoice_id.to_string(),
            tenant_id: tenant_id.to_string(),
            amount_cents,
            payment_event_id: None,
            _state: PhantomData,
        }
    }

    pub fn issue(self) -> Invoice<Issued> {
        Invoice {
            invoice_id: self.invoice_id,
            tenant_id: self.tenant_id,
            amount_cents: self.amount_cents,
            payment_event_id: None,
            _state: PhantomData,
        }
    }

    pub fn void(self) -> Invoice<Voided> {
        Invoice {
            invoice_id: self.invoice_id,
            tenant_id: self.tenant_id,
            amount_cents: self.amount_cents,
            payment_event_id: None,
            _state: PhantomData,
        }
    }
}

impl Invoice<Issued> {
    pub fn pay(self, payment_event_id: &str) -> Invoice<Paid> {
        Invoice {
            invoice_id: self.invoice_id,
            tenant_id: self.tenant_id,
            amount_cents: self.amount_cents,
            payment_event_id: Some(payment_event_id.to_string()),
            _state: PhantomData,
        }
    }

    pub fn void(self) -> Invoice<Voided> {
        Invoice {
            invoice_id: self.invoice_id,
            tenant_id: self.tenant_id,
            amount_cents: self.amount_cents,
            payment_event_id: None,
            _state: PhantomData,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use alloc::format;

    // Deterministic Xorshift64 PRNG for zero-dep stateful fuzzing (500 traces x 50 ops = 25,000 steps)
    struct Rng(u64);
    impl Rng {
        fn next(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, lo: i64, hi: i64) -> i64 {
            lo + (self.next() % ((hi - lo + 1) as u64)) as i64
        }
    }

    #[test]
    fn typestate_invoice_happy_path() {
        let draft = Invoice::new_draft("inv_1", "t1", PositiveCredits::new(5000).unwrap());
        let issued = draft.issue();
        let paid = issued.pay("evt_1");
        assert_eq!(paid.payment_event_id.as_deref(), Some("evt_1"));
    }

    #[test]
    fn stateful_property_verification_25000_steps() {
        let mut rng = Rng(0xDEAD_BEEF_2026_1226);
        let plans = [PlanTier::Free, PlanTier::Pro, PlanTier::Enterprise];

        for trace in 0..500 {
            let plan = plans[(rng.next() as usize) % plans.len()];
            let init = rng.range(0, 500);
            let mut st = TenantState::new("rust_t", plan, init).unwrap();
            let mut open_ids: Vec<String> = Vec::new();

            for step in 0..50 {
                let op = rng.next() % 4;
                match op {
                    0 => {
                        let amt = PositiveCredits::new(rng.range(1, 300)).unwrap();
                        let key = format!("g_{trace}_{step}");
                        let (s1, a1) = st.grant_credits(amt, &key);
                        let (s2, a2) = s1.clone().grant_credits(amt, &key);
                        assert!(a1 && !a2 && s1 == s2);
                        st = s2;
                    }
                    1 => {
                        let amt = PositiveCredits::new(rng.range(1, 300)).unwrap();
                        let rid = format!("r_{trace}_{step}");
                        let key = format!("rk_{trace}_{step}");
                        let expected_ok =
                            st.balance - (st.reserved + amt.get()) >= -st.plan.overdraft_limit();
                        match st.clone().reserve_credits(&rid, amt, &key) {
                            Ok((s1, applied)) => {
                                assert!(expected_ok && applied);
                                st = s1;
                                open_ids.push(rid);
                            }
                            Err(DomainError::InsufficientCredits) => {
                                assert!(!expected_ok);
                            }
                            Err(e) => panic!("unexpected err: {e:?}"),
                        }
                    }
                    2 if !open_ids.is_empty() => {
                        let rid = open_ids.remove(0);
                        let held = st
                            .reservations
                            .iter()
                            .find(|r| r.reservation_id == rid)
                            .unwrap()
                            .amount
                            .get();
                        let actual = rng.range(0, held);
                        let key = format!("ck_{trace}_{step}");
                        let (s1, applied) = st.capture_reservation(&rid, actual, &key).unwrap();
                        assert!(applied);
                        st = s1;
                    }
                    3 if !open_ids.is_empty() => {
                        let rid = open_ids.remove(0);
                        let key = format!("rel_{trace}_{step}");
                        let (s1, applied) = st.release_reservation(&rid, &key).unwrap();
                        assert!(applied);
                        st = s1;
                    }
                    _ => {}
                }
                st.verify_invariants().unwrap();
            }
        }
    }
}

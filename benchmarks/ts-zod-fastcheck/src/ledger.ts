/**
 * QuotaPulse Pure Functional Core in Strict TypeScript + Zod + Branded Types.
 *
 * Demonstrates TypeScript's AI-controllability mechanisms:
 * 1. Branded Types (`PositiveInt`, `TenantId`, `IdempotencyKey`) prevent primitive obsession at compile time.
 * 2. Discriminated Unions (`Invoice`) make illegal state payloads unrepresentable.
 * 3. Zod schemas enforce boundary parsing at the imperative shell edge.
 */
import { z } from "zod";

declare const brand: unique symbol;
export type Brand<T, B extends string> = T & { readonly [brand]: B };

export type TenantId = Brand<string, "TenantId">;
export type IdempotencyKey = Brand<string, "IdempotencyKey">;
export type PositiveInt = Brand<number, "PositiveInt">;
export type NonNegativeInt = Brand<number, "NonNegativeInt">;

export const TenantIdSchema = z
  .string()
  .trim()
  .min(1)
  .transform((v) => v as TenantId);

export const IdempotencyKeySchema = z
  .string()
  .trim()
  .min(1)
  .transform((v) => v as IdempotencyKey);

export const PositiveIntSchema = z
  .number()
  .int()
  .positive()
  .transform((v) => v as PositiveInt);

export const NonNegativeIntSchema = z
  .number()
  .int()
  .nonnegative()
  .transform((v) => v as NonNegativeInt);

export const PlanTierSchema = z.enum(["free", "pro", "enterprise"]);
export type PlanTier = z.infer<typeof PlanTierSchema>;

export const OVERDRAFT_LIMIT: Readonly<Record<PlanTier, number>> = {
  free: 0,
  pro: 100,
  enterprise: 1000,
};

export type Reservation =
  | {
      readonly status: "open";
      readonly reservationId: string;
      readonly tenantId: TenantId;
      readonly amount: PositiveInt;
      readonly idempotencyKey: string;
    }
  | {
      readonly status: "captured";
      readonly reservationId: string;
      readonly tenantId: TenantId;
      readonly amount: PositiveInt;
      readonly capturedAmount: NonNegativeInt;
      readonly idempotencyKey: string;
    }
  | {
      readonly status: "released";
      readonly reservationId: string;
      readonly tenantId: TenantId;
      readonly amount: PositiveInt;
      readonly idempotencyKey: string;
    };

export type DraftInvoice = {
  readonly status: "draft";
  readonly invoiceId: string;
  readonly tenantId: TenantId;
  readonly amountCents: PositiveInt;
};

export type IssuedInvoice = {
  readonly status: "issued";
  readonly invoiceId: string;
  readonly tenantId: TenantId;
  readonly amountCents: PositiveInt;
};

export type PaidInvoice = {
  readonly status: "paid";
  readonly invoiceId: string;
  readonly tenantId: TenantId;
  readonly amountCents: PositiveInt;
  readonly paymentEventId: string;
};

export type VoidedInvoice = {
  readonly status: "voided";
  readonly invoiceId: string;
  readonly tenantId: TenantId;
  readonly amountCents: PositiveInt;
};

export type Invoice = DraftInvoice | IssuedInvoice | PaidInvoice | VoidedInvoice;

export interface TenantState {
  readonly tenantId: TenantId;
  readonly plan: PlanTier;
  readonly balance: number;
  readonly reserved: number;
  readonly totalGranted: number;
  readonly totalCaptured: number;
  readonly reservations: readonly Reservation[];
  readonly processedKeys: ReadonlySet<string>;
}

export class DomainError extends Error {}
export class InsufficientCreditsError extends DomainError {}
export class InvalidAmountError extends DomainError {}
export class ReservationError extends DomainError {}

export function createTenant(
  rawTenantId: string,
  plan: PlanTier,
  initialCredits = 0
): TenantState {
  const tenantId = TenantIdSchema.parse(rawTenantId);
  const init = NonNegativeIntSchema.parse(initialCredits);
  const base: TenantState = {
    tenantId,
    plan,
    balance: 0,
    reserved: 0,
    totalGranted: 0,
    totalCaptured: 0,
    reservations: [],
    processedKeys: new Set<string>(),
  };
  if (init > 0) {
    return grantCredits(base, PositiveIntSchema.parse(init), IdempotencyKeySchema.parse("init"))[0];
  }
  return base;
}

export function grantCredits(
  state: TenantState,
  amount: PositiveInt,
  key: IdempotencyKey
): readonly [TenantState, boolean] {
  const scoped = `grant:${key}`;
  if (state.processedKeys.has(scoped)) {
    return [state, false];
  }
  const nextKeys = new Set(state.processedKeys);
  nextKeys.add(scoped);
  return [
    {
      ...state,
      balance: state.balance + amount,
      totalGranted: state.totalGranted + amount,
      processedKeys: nextKeys,
    },
    true,
  ];
}

export function reserveCredits(
  state: TenantState,
  reservationId: string,
  amount: PositiveInt,
  key: IdempotencyKey
): readonly [TenantState, Reservation, boolean] {
  const scoped = `reserve:${key}`;
  if (state.processedKeys.has(scoped)) {
    const existing = state.reservations.find((r) => r.idempotencyKey === scoped);
    if (!existing) throw new ReservationError("missing idempotent reservation");
    return [state, existing, false];
  }
  const limit = OVERDRAFT_LIMIT[state.plan];
  const projectedAvailable = state.balance - (state.reserved + amount);
  if (projectedAvailable < -limit) {
    throw new InsufficientCreditsError(`available=${state.balance - state.reserved}, req=${amount}`);
  }
  const res: Reservation = {
    status: "open",
    reservationId,
    tenantId: state.tenantId,
    amount,
    idempotencyKey: scoped,
  };
  const nextKeys = new Set(state.processedKeys);
  nextKeys.add(scoped);
  return [
    {
      ...state,
      reserved: state.reserved + amount,
      reservations: [...state.reservations, res],
      processedKeys: nextKeys,
    },
    res,
    true,
  ];
}

export function captureReservation(
  state: TenantState,
  reservationId: string,
  actualAmount: NonNegativeInt,
  key: IdempotencyKey
): readonly [TenantState, boolean] {
  const scoped = `capture:${reservationId}:${key}`;
  if (state.processedKeys.has(scoped)) {
    return [state, false];
  }
  const idx = state.reservations.findIndex((r) => r.reservationId === reservationId);
  if (idx === -1) throw new ReservationError("reservation not found");
  const target = state.reservations[idx]!;
  if (target.status !== "open") throw new ReservationError("reservation is not open");
  if (actualAmount > target.amount) {
    throw new InvalidAmountError(`actual ${actualAmount} > reserved ${target.amount}`);
  }
  const updated: Reservation = {
    status: "captured",
    reservationId: target.reservationId,
    tenantId: target.tenantId,
    amount: target.amount,
    capturedAmount: actualAmount,
    idempotencyKey: target.idempotencyKey,
  };
  const nextRes = state.reservations.map((r, i) => (i === idx ? updated : r));
  const nextKeys = new Set(state.processedKeys);
  nextKeys.add(scoped);
  return [
    {
      ...state,
      balance: state.balance - actualAmount,
      reserved: state.reserved - target.amount,
      totalCaptured: state.totalCaptured + actualAmount,
      reservations: nextRes,
      processedKeys: nextKeys,
    },
    true,
  ];
}

export function releaseReservation(
  state: TenantState,
  reservationId: string,
  key: IdempotencyKey
): readonly [TenantState, boolean] {
  const scoped = `release:${reservationId}:${key}`;
  if (state.processedKeys.has(scoped)) {
    return [state, false];
  }
  const idx = state.reservations.findIndex((r) => r.reservationId === reservationId);
  if (idx === -1) throw new ReservationError("reservation not found");
  const target = state.reservations[idx]!;
  if (target.status !== "open") throw new ReservationError("reservation is not open");
  const updated: Reservation = {
    status: "released",
    reservationId: target.reservationId,
    tenantId: target.tenantId,
    amount: target.amount,
    idempotencyKey: target.idempotencyKey,
  };
  const nextRes = state.reservations.map((r, i) => (i === idx ? updated : r));
  const nextKeys = new Set(state.processedKeys);
  nextKeys.add(scoped);
  return [
    {
      ...state,
      reserved: state.reserved - target.amount,
      reservations: nextRes,
      processedKeys: nextKeys,
    },
    true,
  ];
}

// Type-level Invoice State Machine (LAW-5 enforced at compile time!)
export function issueInvoice(inv: DraftInvoice): IssuedInvoice {
  return { ...inv, status: "issued" };
}

export function payInvoice(inv: IssuedInvoice, paymentEventId: string): PaidInvoice {
  if (!paymentEventId) throw new InvalidAmountError("paymentEventId required");
  return { ...inv, status: "paid", paymentEventId };
}

// Accepts ONLY DraftInvoice | IssuedInvoice — passing PaidInvoice is a COMPILE ERROR!
export function voidInvoice(inv: DraftInvoice | IssuedInvoice): VoidedInvoice {
  return { ...inv, status: "voided" };
}

export function verifyInvariants(state: TenantState): string | null {
  if (state.balance !== state.totalGranted - state.totalCaptured) {
    return `LAW-1 violation: balance=${state.balance} != granted(${state.totalGranted}) - captured(${state.totalCaptured})`;
  }
  const limit = OVERDRAFT_LIMIT[state.plan];
  if (state.reserved < 0 || state.balance - state.reserved < -limit) {
    return `LAW-2 violation: available=${state.balance - state.reserved} < -${limit}`;
  }
  const openSum = state.reservations
    .filter((r) => r.status === "open")
    .reduce((acc, r) => acc + r.amount, 0);
  if (state.reserved !== openSum) {
    return `LAW-3 violation: reserved=${state.reserved} != openSum=${openSum}`;
  }
  return null;
}

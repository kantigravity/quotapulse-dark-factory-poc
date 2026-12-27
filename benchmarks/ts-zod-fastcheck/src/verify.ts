/**
 * fast-check Stateful Property-Based Verification + Compile-Time Negative Guard Tests.
 */
import * as fc from "fast-check";
import {
  captureReservation,
  createTenant,
  grantCredits,
  IdempotencyKeySchema,
  InsufficientCreditsError,
  issueInvoice,
  NonNegativeIntSchema,
  OVERDRAFT_LIMIT,
  payInvoice,
  PlanTier,
  PositiveIntSchema,
  releaseReservation,
  reserveCredits,
  TenantState,
  verifyInvariants,
  voidInvoice,
  DraftInvoice,
  TenantIdSchema,
} from "./ledger.js";

// 1. Compile-time negative guard verification (checked by tsc with @ts-expect-error!):
function _compileTimeLaw5Proof(): void {
  const draft: DraftInvoice = {
    status: "draft",
    invoiceId: "inv_1",
    tenantId: TenantIdSchema.parse("t1"),
    amountCents: PositiveIntSchema.parse(5000),
  };
  const issued = issueInvoice(draft);
  const paid = payInvoice(issued, "evt_1");

  // @ts-expect-error LAW-5: voiding a PaidInvoice MUST fail TypeScript compilation
  voidInvoice(paid);
  // @ts-expect-error LAW-5: paying a DraftInvoice directly MUST fail TypeScript compilation
  payInvoice(draft, "evt_2");
}
void _compileTimeLaw5Proof;

// 2. fast-check Stateful Model-Based PBT across arbitrary sequences of operations
type Op =
  | { kind: "grant"; amount: number }
  | { kind: "reserve"; amount: number }
  | { kind: "capture"; frac: number }
  | { kind: "release" };

const opArb: fc.Arbitrary<Op> = fc.oneof(
  fc.record({ kind: fc.constant("grant" as const), amount: fc.integer({ min: 1, max: 300 }) }),
  fc.record({ kind: fc.constant("reserve" as const), amount: fc.integer({ min: 1, max: 300 }) }),
  fc.record({ kind: fc.constant("capture" as const), frac: fc.double({ min: 0, max: 1, noNaN: true }) }),
  fc.record({ kind: fc.constant("release" as const) })
);

const t0 = performance.now();

fc.assert(
  fc.property(
    fc.constantFrom<PlanTier>("free", "pro", "enterprise"),
    fc.integer({ min: 0, max: 500 }),
    fc.array(opArb, { minLength: 1, maxLength: 50 }),
    (plan, initCredits, ops) => {
      let state: TenantState = createTenant("ts_tenant", plan, initCredits);
      const openIds: string[] = [];
      let seq = 0;

      for (const op of ops) {
        seq += 1;
        if (op.kind === "grant") {
          const amt = PositiveIntSchema.parse(op.amount);
          const key = IdempotencyKeySchema.parse(`g_${seq}`);
          const [s1, app1] = grantCredits(state, amt, key);
          const [s2, app2] = grantCredits(s1, amt, key);
          if (!app1 || app2 || s1.balance !== s2.balance) {
            throw new Error("LAW-4 idempotency violation on grant");
          }
          state = s2;
        } else if (op.kind === "reserve") {
          const amt = PositiveIntSchema.parse(op.amount);
          const key = IdempotencyKeySchema.parse(`r_${seq}`);
          const rid = `res_${seq}`;
          const limit = OVERDRAFT_LIMIT[state.plan];
          if (state.balance - (state.reserved + amt) < -limit) {
            let threw = false;
            try {
              reserveCredits(state, rid, amt, key);
            } catch (e) {
              if (e instanceof InsufficientCreditsError) threw = true;
            }
            if (!threw) throw new Error("LAW-2 overdraft guard failed");
          } else {
            const [s1, , app1] = reserveCredits(state, rid, amt, key);
            if (!app1) throw new Error("expected reservation applied");
            state = s1;
            openIds.push(rid);
          }
        } else if (op.kind === "capture" && openIds.length > 0) {
          const rid = openIds.shift()!;
          const res = state.reservations.find((r) => r.reservationId === rid)!;
          const actual = NonNegativeIntSchema.parse(Math.floor(res.amount * op.frac));
          const key = IdempotencyKeySchema.parse(`c_${seq}`);
          const [s1, app1] = captureReservation(state, rid, actual, key);
          if (!app1) throw new Error("expected capture applied");
          state = s1;
        } else if (op.kind === "release" && openIds.length > 0) {
          const rid = openIds.shift()!;
          const key = IdempotencyKeySchema.parse(`rel_${seq}`);
          const [s1, app1] = releaseReservation(state, rid, key);
          if (!app1) throw new Error("expected release applied");
          state = s1;
        }

        const err = verifyInvariants(state);
        if (err) throw new Error(err);
      }
    }
  ),
  { numRuns: 200 }
);

const elapsedMs = Number((performance.now() - t0).toFixed(1));
console.log(
  JSON.stringify({
    stack: "TypeScript (strict + Branded + Zod + fast-check)",
    passed: true,
    numRuns: 200,
    compileTimeGuards: ["LAW-5 (voidInvoice/payInvoice discriminated union)", "Branded PositiveInt/TenantId"],
    runtimePbtLaws: ["LAW-1", "LAW-2", "LAW-3", "LAW-4"],
    duration_ms: elapsedMs,
  })
);

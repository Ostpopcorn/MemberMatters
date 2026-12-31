# Subscriptions: behaviour

The rules MemberMatters follows for a member's subscription: which events are
allowed in which state, what each event changes, and what always holds. They cover
the period while the Profile columns are still read, phases 1a to 3 in
[target](target.md).

Each rule is either **implemented**, and the code and tests match it, or
**decided**, and names the phase that builds it. The reasons are in
[decisions](decisions.md).

## Words

| Word | Meaning |
| --- | --- |
| Member | A `Profile`. |
| Subscription | One `Subscription` row: one payer paying for one tier, from start to end. A row is never reused: a member who comes back gets a new one (D1). |
| Tier | `MemberTier`, a Stripe product: what a subscription is for. A subscription's tier never changes (D17). |
| Plan | `PaymentPlan`, a Stripe price: what is paid and how often. A subscription's plan is the price it bills now, and can change to another plan of the same tier (D17). |
| Payer | The member a subscription bills. `Profile.current_subscription` is the subscription this member pays for, not the one that gives them access (D2). |
| Current subscription | The subscription `Profile.current_subscription` points at. A member has at most one. |
| Payment | One `Payment` row: one Stripe invoice for a subscription, `unpaid`, `paid` or `void`, and the plan it was paid under (D18). |
| Live | `active` or `cancelling`. |
| Access | `Profile.state`. It is separate from the subscription's state: a live subscription does not grant access by itself (see [Access](#access)). |
| Lock | `Profile.state_locked`: an admin's decision that outranks billing. |
| Billing check | The nightly integrity check, `manage.py check_stripe_drift`. It compares the Profile columns and the `Subscription` table with Stripe and with each other. |

## States

| State | Meaning | `Profile.subscription_status` |
| --- | --- | --- |
| `active` | Runs on and renews at the end of each period. | `active`, or `pending` |
| `cancelling` | Runs until the end of the paid period, then ends. | `cancelling` |
| `cancelled` | Over, and final: it never becomes live again (D1). | `inactive` |

An invoice signup is `pending` until its first invoice is paid. A pending
subscription is live: it is in a grace period for the first payment (D12). The
member gets access once it is paid. If Stripe ends it unpaid, the signup lapses.
*Implemented.*

`Subscription.legacy_status` keeps the column's four values, `pending` included.
The status can also be derived from the subscription's state and payments (see
[Payments](#payments)); once the two have agreed for two weeks, the mirror writes
the derived status and `legacy_status` is dropped (D21).

## Transitions

Each column is the state of the member's current subscription before the event;
"none" means the member has no current subscription. The table is
`subscriptions/transitions.py`; this one says the same in words.

A current subscription is `cancelled` only in data from before the
`Subscription` table: Profile columns that say `inactive` but still name a plan or
a Stripe subscription. The billing check reports each one as
`current_subscription_cancelled`, and an admin corrects it (D14).

| Event | none | `pending` | `active` | `cancelling` | `cancelled` |
| --- | --- | --- | --- | --- | --- |
| Member signs up | Starts one: `active` (card) or `pending` (invoice) | Refused | Refused | Refused | Refused |
| Member cancels | Refused | Ends it now: `cancelled` | `cancelling` | Stays `cancelling`; succeeds | A new subscription, `cancelling` (D9) |
| Member resumes | Refused | Refused | Refused | `active`, or `pending` for an invoice signup never paid | Refused (D10) |
| Admin cancels at period end | Nothing to change; the member is deactivated | `cancelling` | `cancelling` | Stays `cancelling` | A new subscription, `cancelling` (D9) |
| Admin cancels now | Nothing to change; the member is deactivated | `cancelled` | `cancelled` | `cancelled` | Ends it; no current subscription |
| Stripe: invoice paid | Not current; admins are told about the payment | `active` | No change | No change | A new subscription, `active` (D9) |
| Stripe: subscription deleted | Not current; ignored | `cancelled` | `cancelled` | `cancelled` | Ends it; no current subscription |

Two more Stripe events change no state. `invoice.payment_failed` emails the member.
`customer.subscription.updated` sends an invoice-billed member a reminder once
their invoice is past due, unless the member is locked.

Rules about the table:

- **One table in the code is the only source of these rules** (D7). The writer,
  `subscriptions/records.py`, refuses any event the table does not allow, and the
  views and webhooks consult the table before calling Stripe. *Implemented.*
- **The state alone decides whether an event is allowed** (D8). Whether a Stripe
  subscription ID exists does not choose the command. A member's command that acts
  on an existing subscription calls Stripe with its ID, so without one it is
  refused as a data error, which the billing check reports
  (`status_without_subscription`). A missing plan is an error. *Implemented.*
- **An admin's buttons work whatever the columns say, unless Stripe refuses**
  (D16). An admin's cancel without a Stripe ID, at period end or now, deactivates
  the member and leaves the columns and rows as they are. *Implemented.* A cancel
  that Stripe refuses changes nothing, and the admin's dialog says it failed.
  *Implemented.* Make Member and Cancel membership warn the admin where the result
  leaves the columns inconsistent: both when the columns say inactive but still
  name a Stripe subscription, and Cancel membership when there is no Stripe ID to
  cancel by. The warnings come from `admin_heads_up()` in
  `subscriptions/transitions.py`. *Implemented.*
- **A cancelled subscription is never live again** (D9). An event that would make
  one live starts a new subscription with the same plan and Stripe ID, and the
  cancelled row stays cancelled. *Implemented.*
- **Columns that differ from a cancelled current subscription start a new one**
  (D4, D9), such as a status set back to `active` in the Django admin, or by older
  code after a rollback. The cancelled row keeps its plan and status. *Implemented.*
- **A subscription keeps its tier** (D17). Columns naming another plan of the same
  tier update the current subscription in place. Columns naming a plan of another
  tier end it and start a new one with the same Stripe subscription.
  *Implemented.*
- **Adoption records when it ends or starts a subscription.** A subscription the
  columns end ends now, and a new one that takes over the same Stripe subscription
  starts now. *Implemented.*
- **Resuming is possible only while `cancelling`** (D10). After a subscription has
  ended, the member signs up again. *Implemented.*
- **A member may resume a cancellation made by an admin** (D11). An admin who wants
  to stop that locks the member. *Implemented.*
- **A member learns that a command is refused before trying it.** Where the table
  refuses a member's sign up, cancel or resume while the columns name a
  subscription, the plan page shows a message to contact the organisers in place
  of the button. Where the member has no subscription at all, as after Make Member,
  the button is left out. The plan page reads this from `member_button()` in
  `subscriptions/transitions.py`. *Implemented.*
- **A webhook acts on the subscription the event names** (D20), found among the
  payer's subscriptions by its Stripe ID. Only the current subscription changes
  state. An invoice event for one of the payer's earlier subscriptions records its
  payment there and changes nothing else. A paid subscription invoice for any
  subscription that is not current is also reported to admins. Before the webhook
  reads the rows, the member's billing columns are adopted (D4). *Implemented.*

## Stripe calls

| Event | Stripe |
| --- | --- |
| Member signs up | Creates the subscription. For invoice billing, finalises the first invoice so Stripe sends it at once. |
| Member cancels a pending signup | Deletes the subscription. |
| Member cancels an active subscription | Sets cancel at period end. |
| Member resumes | Clears cancel at period end. |
| Admin cancels at period end | Sets cancel at period end. |
| Admin cancels now | Deletes the subscription. |
| Stripe: subscription deleted | Voids the subscription's open invoices. |

While Stripe runs the clock, Stripe decides when a period ends and when a
`cancelling` subscription ends; MemberMatters follows its webhooks.

`manage.py backfill_billing_history` reads Stripe and never writes to it (D22).

## Payments

A `Payment` is one Stripe invoice, recorded on the subscription it belongs to
(D18). Only `subscriptions/payments.py` writes payments. Recording one changes no
subscription and no Profile column. *Implemented.*

| Stripe reports | The payment |
| --- | --- |
| `invoice.finalized` | Recorded `unpaid`, with the amount due, the period its subscription lines pay for and its due date. |
| `invoice.paid` | `paid`, with the amount paid and when. Recorded for a locked member too: the lock holds their state, not the record of their money. |
| `invoice.payment_failed` | Stays `unpaid`. |
| `invoice.voided` | `void`. |
| A draft invoice | Not recorded. |
| An uncollectible invoice | `unpaid`: it is still owed, and Stripe still takes payment for it. |

Rules about payments:

- **`paid` and `void` are final.** A report of another state, such as an older
  event delivered late, leaves the state, the amount and the payment date as they
  are. A replayed report changes nothing. *Implemented.*
- **An invoice belongs to the subscription that was current when it was raised**,
  when several of a payer's subscriptions share one Stripe subscription (D9, D17).
  That holds for an invoice paid later too, even when paying it starts a new
  subscription in place of a cancelled one. Webhooks and the backfill follow the
  same rule, so the order they arrive in doesn't matter, and a payment stays with
  the subscription it was first recorded on. *Implemented.*
- **A one-off charge billed with a renewal doesn't count towards the period.** Its
  line is dated when it was added. The period is that of the invoice's subscription
  lines, or of all its lines if it has none. *Implemented.*
- **Amounts are copied, in whole cents.** A later change to a plan's price leaves
  past payments alone. *Implemented.*
- **A payment records the plan it was paid under**, found by the Stripe price on
  the invoice's subscription line. When an invoice charges more than one price,
  such as after a change of plan in the middle of a period, it is the price of the
  line whose period ends last, and a full line before a proration. A price that no
  plan has leaves the plan empty, and a later report fills it once the plan
  exists. Once recorded, the plan never changes. *Implemented.* A price changed in
  the Stripe dashboard isn't supported until changing a price is a feature (see
  [target](target.md)): an invoice for only the difference can be recorded with no
  plan or the old one. The billing check reports the member as `plan_mismatch`.
- **The status follows from the state and the payments** (D21). `inactive` for a
  cancelled subscription, `cancelling` for a cancelling one, and for an active one
  `pending` if it is billed by invoice and no payment for its Stripe subscription
  has been paid, otherwise `active`. *Checked nightly;* the mirror writes it once
  the checks have passed for two weeks.
- **A payment made while the member is locked is held.** It is recorded as paid, and
  the member stays `pending` until an admin unlocks them and uses Make Member, which
  makes them `active`. The billing check lists a held payment as information.
  *Implemented.* Once the status is derived, such a member is `active` at once: the
  status says what they paid, and the lock still keeps them out.
- **Payments and dates from before payments were recorded are filled in from
  Stripe** by `manage.py backfill_billing_history`, which adds only what the rows
  lack (D22). With `--history`, it also adds the payer's ended Stripe subscriptions
  as cancelled rows. *Implemented.*

A subscription's dates: `started_at` is set when it starts, or by the backfill.
`cancel_at` is when a `cancelling` subscription ends, set by the backfill and
cleared when the subscription is resumed or paid for. `cancelled_at` is when it
ended.

## Access

| Event | The member's access (`Profile.state`) |
| --- | --- |
| Member signs up, card | Activated if the signup requirements are met. |
| Member signs up, invoice | Waits for the first payment; the member is emailed that payment is awaited. |
| Stripe: invoice paid | Activated if not already active and the requirements are met; otherwise the member is told what is missing. |
| Member cancels a pending signup | The signup is cancelled. |
| Admin cancels now | Deactivated. |
| Admin cancels without a Stripe ID | Deactivated at once, at period end or now; the billing columns and rows are left as they are (D16). |
| Admin makes member | Activated, unless locked; the billing columns and rows are left as they are (D16), except that a payment held by a lock takes effect. |
| Stripe: subscription deleted | Deactivated. A signup that never activated lapses, and the member is emailed. |
| Cancelling at period end, resuming | No change until the subscription ends. |

**A lock outranks billing.** A locked member cannot sign up or resume. A payment does
not activate a locked member who is not active; admins are told instead. A
cancellation does not deactivate a locked member who is active. *Implemented.*

**After a subscription has ended**, a deactivated member's plan page shows the plan
picker. *Decided, before phase 2:* it offers "Become a member again" (D13).

## Rules that always hold

Each rule names the billing check finding that reports a break of it.

| Rule | Finding |
| --- | --- |
| A member has at most one live subscription. | `several_live_subscriptions` (critical) |
| The current subscription is live, or there is none. | `current_subscription_cancelled` (warning) |
| The Profile columns say what the current subscription says. | `mirror_mismatch` (critical) |
| A `cancelled` subscription never becomes live again (D1). | None |
| A subscription never changes its payer or its Stripe ID. | None; only the writer changes rows |
| Only `subscriptions/records.py` writes subscriptions and the three Profile columns. An edit of the columns in the Django admin is brought into the rows. | None |
| A live subscription has the member's billing method; a cancelled one keeps the method it ended with. An edit in the Django admin is brought into the current row. | `mirror_mismatch` (critical) |
| A Stripe invoice is recorded as one payment, by `subscriptions/payments.py` only. | None; a unique constraint on the invoice ID |
| A `paid` or `void` payment never changes state (D18). | None |
| A paid payment has a payment date and an amount. | `payment_without_paid_date`, `payment_without_amount` (warning) |
| A subscription's payments don't pay for the same time twice. | `overlapping_payments` (warning) |
| Stripe's latest invoice for a subscription is recorded, in the state Stripe has it in. | `invoice_not_recorded` (warning) |
| A subscription that is running has a paid payment, unless it is a signup awaiting its first. | `derived_status_mismatch` (critical) for an active invoice member, otherwise `no_paid_payment` (warning) |
| The status derived from the state and the payments is the recorded status (D21). | `derived_status_mismatch` (critical) |
| `Profile.subscription_first_created` is the date of the member's earliest paid payment. | `first_payment_mismatch` (info) |

## Known differences

Decided rules the current code does not follow yet.

| Rule | Current code | Lands in |
| --- | --- | --- |
| D13: "Become a member again" | Shows the plan picker without that wording | Before phase 2 |
| D21: the mirror writes the status derived from payments, and `legacy_status` is dropped | The mirror copies `legacy_status` | Phase 1b, once the checks D21 names have passed for two weeks |

## Out of scope

- Which emails each event sends.
- MemberBucks and other one-off payments.
- MemberMatters' own clock, households and two tiers: see [target](target.md).

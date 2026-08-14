# factory_customizations — Custody Management

A standalone ERPNext **v16** app for managing employee custody (cash advances) with full
integration into the standard accounting engine. It contains **zero modifications** to
ERPNext or HRMS core — everything lives in this app and can be installed independently.

## What it does

- **Custody Request** (`CUST-REQ-.YYYY.-`) — employee requests money for business purposes;
  goes through an approval workflow (Custody Approver) before funds are issued.
- **Custody** (`CUST-.YYYY.-`) — the actual holding document. Two modes:
  - **Temporary**: fixed amount, must be settled and/or returned; lifecycle
    `Draft → Awaiting Funding → Issued → Partially Settled → Settled → Closed`.
  - **Permanent**: an open credit line; supports **replenishment** cycles;
    lifecycle `Draft → Awaiting Funding → Issued → Active → Closed` (close is
    explicit and requires zero balance).
- **Custody Replenishment** (`CUST-REP-.YYYY.-`) — funds a *permanent* custody
  through a standard Payment Entry (Pay).
- **Custody Return** (`CUST-RET-.YYYY.-`) — returns unspent custody cash to a
  Cash/Bank account through a standard Payment Entry (Receive).
- **Custody Reimbursement** (`CUST-REIM-.YYYY.-`) — reimburses the employee's
  personal funding through a standard Payment Entry (Pay), capped at the
  unreimbursed personal amount.
- **Custody Settlement** (`CUST-SET-.YYYY.-`) — an **accounting source document**
  (like a Purchase Invoice). It posts **General Ledger entries directly against
  itself** to settle purchases against real references (**Purchase Invoice, Sales
  Invoice, Expense Claim, Employee Advance**), optionally funding part of each
  line from the **employee's own money** (credited to Employee Payable). No
  intermediate Journal Entry is ever created; the settlement is the independent,
  traceable accounting voucher (`GL Entry.voucher_type = "Custody Settlement"`).
  Rows that reference a Purchase Invoice reduce that invoice's outstanding through
  the standard Payment Ledger, exactly as a Payment Entry does. A settlement may
   optionally draw custody funding from **more than one custody** of the same
   employee via the *Funding Allocations* table (Phase 3.1); all allocated
   custodies must belong to the same employee and company.
- **Custody Transfer** (`CUST-TRN-.YYYY.-`) — moves available balance between
  submitted custodies. Same-employee/same-account transfers are subledger-only;
  transfers between employees or custody accounts create a standard Journal Entry.
  Cross-employee transfers are disabled by default and can be enabled in Custody
  Settings. Cancellation uses fungible funds: the destination must have at least
  the transfer amount currently available.

### Multi-custody settlement (Phase 3.1)

When **Custody Settings → Allow Multi-Custody Settlement** is enabled (default),
a Custody Settlement can carry a *Funding Allocations* child table. Each row
draws a custody-funded amount from a separate Custody:

- All allocated custodies must be **submitted**, **active**, and belong to the
  **same employee and company** as the settlement's primary custody
  (cross-employee is hard-blocked).
- The strict identity `Σ(allocation.amount) + total_personal = Σ(item.debit)`
  is enforced; each allocation amount must be `≤` that custody's available
  balance.
- One GL **Cr** row is posted per allocation against that custody's account
  (party = its employee); the **Dr** rows (Account + Party + Reference) are
  unchanged. Personal funding posts a single Cr to Employee Payable.
- Every involved custody is row-locked (`SELECT … FOR UPDATE`, sorted by name to
  avoid deadlocks) and its balance is re-validated **after** the lock is acquired
  during submit, so concurrent settlements cannot double-spend a custody.
- **Personal funding is attributed only to the primary custody** for the
  reimbursement cap: a multi-custody settlement's `total_personal` is reimbursable
  only through the primary custody's reimbursement flow.
- Cancelling the settlement reverses all GL entries (`make_reverse_gl_entries`),
  restoring every involved custody's balance and any Purchase Invoice outstanding.

## How the accounting works

All cash movement is posted through **standard ERPNext Payment Entries**.
Settlements post **General Ledger entries directly** through ERPNext's standard
accounting API (`make_gl_entries` / `make_reverse_gl_entries`) — the settlement is
the GL voucher, never a separate Journal Entry. No raw GL Entry or Payment Ledger
Entry records are ever created or deleted by this app, and no raw SQL is issued
against the accounting tables. ERPNext natively enforces party/account matching
and reference outstanding limits, and submit/cancel is fully reversible.

- **Custody submission** does **not** post any GL; it only marks the custody
  `Awaiting Funding`.
- **Funding** (Custody → Fund Custody): a standard **Payment Entry** (Pay)
  `Dr Custody Account / Cr Cash-Bank`, then the custody becomes `Issued`.
- **Settlement** (direct GL on the **Custody Settlement** document):
  `Dr Expense/Party accounts (+ Purchase Invoice reference)`,
  `Cr Custody (custody-consumed portion, party=Employee)`,
  `Cr Employee Payable (employee personal portion)`.
- **Replenishment** (permanent, a standalone **Custody Replenishment** doc):
  a standard **Payment Entry** (Pay) `Dr Custody / Cr Cash-Bank`.
- **Return** (standalone **Custody Return** doc): a standard **Payment Entry**
  (Receive) `Dr Cash-Bank / Cr Custody`.
- **Reimbursement** (standalone **Custody Reimbursement** doc, paying back the
  employee's personal funds): a standard **Payment Entry** (Pay)
  `Dr Employee Payable / Cr Cash-Bank`.

Balance model (live, not stored):

```
Current Balance = Funded + Σ Replenishments + Σ Transfer In
                 − Σ Settlements(custody portion) − Σ Returns − Σ Transfer Out
```

Where per settlement `custody portion = total debit − total employee personal`.
Overspending above the available custody balance is only possible through the
employee's personal portion (never the custody account).

### Cancellation & deletion

Every cash movement is created through the standard submit/cancel APIs, so
cancelling any application document cancels **only** the accounting document it
created and restores the live balance. A **Custody Settlement** cancels by
reversing its own GL entries (`make_reverse_gl_entries`), which also restores any
Purchase Invoice outstanding through the Payment Ledger. Cancelling a **Custody**
cascades safely through only its direct, app-owned dependents (Reimbursement →
Return → Replenishment → Settlement → Transfer → Funding Payment Entry). Deleting
a custody after cancellation removes the exclusively-owned Payment Entries,
Settlements, Transfers and application documents it created; ERPNext's accounting
audit trail (the balanced, cancelled ledger rows) is preserved as for any
cancelled accounting document.

### Production upgrade note (Custody Settlement direct-GL architecture)

A **Custody Settlement** posts GL entries directly against itself; it does **not**
create a Journal Entry. Earlier development builds linked each settlement to a
generated Journal Entry (via a `journal_entry` field and a `Journal Entry.custody_settlement`
custom field). Those obsolete links are removed by `bench migrate`.

If you are upgrading a **production** site that already contains settlements
created under the old Journal-Entry design, those settlements still have a linked
Journal Entry that is their accounting voucher. **These legacy settlements are not
converted automatically.** Before deploying this version to production, manually
review and re-create any submitted legacy settlements (cancel the old settlement +
its linked Journal Entry, then re-enter and submit it under the new direct-GL
design), or write a one-time reviewed migration patch. The new architecture
applies only to settlements created after the upgrade.

## Configuration

One-time setup (automatic on `after_install` / `after_migrate`):

1. Go to **Custody → Custody Settings** (or search "Custody Settings").
2. Add a row for each company:
   - **Custody Account** — a `Receivable` account (like Employee Advance).
   - **Employee Payable Account** — where employee personal funding is credited.
   - **Payment Account** — Cash/Bank used for issue, replenishment and reimbursement.
   - **Return To Account** — Cash/Bank where unspent custody cash is returned.

Falls back to Company defaults (`default_employee_advance_account`,
`default_payable_account`, `default_cash_account`) when left empty.

## Roles

| Role | Permissions |
| --- | --- |
| `Custody User` | create/read/write/submit Requests, Custody, Settlements |
| `Custody Approver` | approves/rejects Requests |
| `Accounts User` | read-only on Requests; read/submit on Custody & Settlements |
| `Accounts Manager` | full access incl. cancel/amend |

## Reports

- **Custody Balance** (Script Report) — live balances per custody, with optional
  filters on Company, Custody Type and Status.

## Development

- Target: ERPNext `16.x` / Frappe `16.x` (also HRMS `16.x` only because `Employee Advance`
  is referenced as a settlement reference type).
- This app intentionally does **not** use the HRMS `Employee Advance` or `Expense Claim`
  workflows as primary custody documents; those documents remain untouched.
- Tests are an API-driven live-site suite (see `tests/`), because the environment has no
  local bench.

## Install

Push this repo to a git host, then on Frappe Cloud: **New App → paste repository URL**,
install the app on your site, and run `bench migrate` (Frappe Cloud does this
automatically on install).

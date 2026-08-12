# factory_customizations — Custody Management

A standalone ERPNext **v16** app for managing employee custody (cash advances) with full
integration into the standard accounting engine. It contains **zero modifications** to
ERPNext or HRMS core — everything lives in this app and can be installed independently.

## What it does

- **Custody Request** (`CUST-REQ-.YYYY.-`) — employee requests money for business purposes;
  goes through an approval workflow (Custody Approver) before funds are issued.
- **Custody** (`CUST-.YYYY.-`) — the actual holding document. Two modes:
  - **Temporary**: fixed amount, must be settled and/or returned; lifecycle
    `Draft → Issued → Partially Settled → Settled → Closed`.
  - **Permanent**: an open credit line; supports **replenishment** cycles;
    lifecycle `Draft → Issued → Active → Closed` (close is explicit and requires zero balance).
- **Custody Settlement** (`CUST-SET-.YYYY.-`) — settles purchases against the custody
  against real references (**Purchase Invoice, Sales Invoice, Expense Claim, Employee Advance**),
  optionally funding part of each line from the **employee's own money**
  (credited to Employee Payable) and optionally returning unspent cash.

## How the accounting works

All posting happens through **standard ERPNext Journal Entries** — never raw GL entries.
ERPNext natively enforces party/account matching and reference outstanding limits on the
JE, and its submit/cancel is fully reversible.

- **Issue**: `Dr Custody / Cr Cash`
- **Settlement** (one JE): `Dr Expense accounts (party + reference)`,
  `Cr Custody (custody-consumed portion, party=Employee)`,
  `Cr Employee Payable (employee personal portion)`,
  and when cash is returned: `Dr Return account / Cr Custody`.
- **Replenishment** (permanent): `Dr Custody / Cr Cash`
- **Reimbursement** (paying back the employee's personal funds):
  `Dr Employee Payable / Cr Cash`

Balance model (live, not stored):

```
Current Balance = Issued + Σ Replenishments − Σ Settlements(custody portion) − Σ Returns
```

Where per settlement `custody portion = total debit − total employee personal`.
Overspending above the available custody balance is only possible through the employee's
personal portion (never the custody account).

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

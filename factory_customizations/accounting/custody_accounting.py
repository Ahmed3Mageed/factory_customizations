# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

"""
Core accounting engine for the Custody module (Phase 2 - Money Movement).

All cash movements are performed through standard ERPNext Payment Entries.
Settlements are posted through standard ERPNext Journal Entries.
No raw GL Entry or Payment Ledger Entry records are ever created by this module
and no raw SQL DELETE is ever issued against the accounting tables.

The Custody balance lifecycle is:

    Funded     = amount of the submitted Funding Payment Entry (0 until funded)
    Replenished= sum of submitted Custody Replenishments
    Settled    = sum of submitted Custody Settlements (custody_consumed)
    Returned   = sum of submitted Custody Returns

    Current Balance = Funded + Replenished - Settled - Returned

where per settlement:

    custody_consumed = total_debit - total_personal

`total_personal` (employee personal funding) never touches the custody
account - it is credited to the Employee Payable account instead and is paid
back through a Custody Reimbursement Payment Entry.
"""

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.accounts.utils import get_account_currency
from erpnext.setup.utils import get_exchange_rate

# Reference DocTypes supported on settlement lines.
# Each maps to a reference type the standard Journal Entry supports.
SUPPORTED_REFERENCE_DOCTYPES = {
	"Purchase Invoice": {"party_field": "supplier", "party_type": "Supplier", "account_field": "credit_to"},
	"Sales Invoice": {"party_field": "customer", "party_type": "Customer", "account_field": "debit_to"},
	"Expense Claim": {"party_field": "employee", "party_type": "Employee", "account_field": "payable_account"},
	"Employee Advance": {"party_field": "employee", "party_type": "Employee", "account_field": "advance_account"},
}

# Reverse processing order for cancellation (dependencies first).
DEPENDENT_DOCTYPES = [
	"Custody Reimbursement",
	"Custody Return",
	"Custody Replenishment",
	"Custody Settlement",
	"Custody Transfer",
]

# Payment Entry link fields owned by the custody module (see setup.py
# CUSTODY_CUSTOM_FIELDS). A Payment Entry carrying any of these is exclusively
# owned by the linked custody document: direct cancellation would bypass the
# owning document's balance/rollback logic.
CUSTODY_PAYMENT_ENTRY_LINK_FIELDS = (
	"custody",
	"custody_return",
	"custody_replenishment",
	"custody_reimbursement",
)

_CUSTODY_PE_LINK_DOCTYPES = {
	"custody": "Custody",
	"custody_return": "Custody Return",
	"custody_replenishment": "Custody Replenishment",
	"custody_reimbursement": "Custody Reimbursement",
}


# ---------------------------------------------------------------------------
# Settings / defaults
# ---------------------------------------------------------------------------

def get_company_currency(company):
	return frappe.get_cached_value("Company", company, "default_currency")


def get_custody_settings(company):
	settings = frappe.get_single("Custody Settings")
	for row in settings.get("defaults") or []:
		if row.company == company:
			return row
	return None


def get_custody_setting(fieldname):
	"""Read a single value from Custody Settings directly from tabSingles."""
	val = frappe.db.sql(
		"select value from `tabSingles` where doctype = 'Custody Settings' and field = %s",
		(fieldname,),
	)
	return val[0][0] if val and val[0] else None


def validate_custody_policy(employee, amount, amount_label=None):
	"""Enforce the Custody Settings policy limits shared by Custody and Custody Request.

	- max_custody_amount: ceiling on a single custody.
	- allow_multiple_open_custodies: at most one open custody per employee.
	- max_active_custodies_per_employee: cap on simultaneous open custodies.

	``amount_label`` prefixes the max-amount message ("Custody amount" /
	"Requested amount") so each caller keeps its exact user-facing wording.
	"""
	amount = flt(amount)
	label = amount_label or _("Amount")

	max_amount = flt(get_custody_setting("max_custody_amount"))
	if max_amount > 0 and amount > max_amount:
		frappe.throw(
			_("{0} {1} exceeds the maximum allowed custody limit of {2} configured in Custody Settings.").format(
				label, amount, max_amount
			)
		)

	allow_multiple = get_custody_setting("allow_multiple_open_custodies")
	if allow_multiple is not None and str(allow_multiple) == "0":
		open_count = frappe.db.count(
			"Custody",
			{"employee": employee, "docstatus": 1, "status": ["in", ["Issued", "Active", "Partially Settled", "Awaiting Funding"]]}
		)
		if open_count > 0:
			frappe.throw(
				_("Employee {0} already has an active custody. Multiple open custodies are disabled in Custody Settings.").format(
					employee
				)
			)

	max_active = flt(get_custody_setting("max_active_custodies_per_employee"))
	if max_active and int(max_active) > 0:
		open_count = frappe.db.count(
			"Custody",
			{"employee": employee, "docstatus": 1, "status": ["in", ["Issued", "Active", "Partially Settled", "Awaiting Funding"]]}
		)
		if open_count >= int(max_active):
			frappe.throw(
				_("Employee {0} has reached the maximum limit of {1} active custodies allowed simultaneously.").format(
					employee, int(max_active)
				)
			)


def get_default_account(company, field):
	"""Resolve a default account: Custody Settings -> Company fallback. Never hard-coded."""
	settings = get_custody_settings(company)
	if settings and settings.get(field):
		return settings.get(field)

	company_doc = frappe.get_cached_doc("Company", company)
	if field == "custody_account":
		return company_doc.get("default_employee_advance_account")
	if field == "employee_payable_account":
		return company_doc.get("default_payable_account")
	if field == "expense_account":
		return company_doc.get("default_expense_account")
	if field in ("payment_account", "return_to_account"):
		return company_doc.get("default_cash_account")
	return None


# ---------------------------------------------------------------------------
# Account validation
# ---------------------------------------------------------------------------

def validate_account_company(account, company):
	if not account:
		frappe.throw(_("Account is mandatory."))
	acc = frappe.db.get_value("Account", account, ["company", "is_group"], as_dict=True)
	if not acc:
		frappe.throw(_("Account {0} does not exist.").format(frappe.bold(account)))
	if acc.company != company:
		frappe.throw(_("Account {0} does not belong to Company {1}.").format(frappe.bold(account), frappe.bold(company)))
	if acc.is_group:
		frappe.throw(_("Account {0} is a group account and cannot be used in transactions.").format(frappe.bold(account)))


def validate_custody_account(account, company):
	validate_account_company(account, company)
	account_type = frappe.get_cached_value("Account", account, "account_type")
	if account_type != "Receivable":
		frappe.throw(
			_("Custody account {0} should be of type 'Receivable' (like Employee Advance), found type '{1}'.").format(
				frappe.bold(account), account_type or "None"
			)
		)


def validate_payment_account(account, company):
	validate_account_company(account, company)
	account_type = frappe.get_cached_value("Account", account, "account_type")
	if account_type not in ("Bank", "Cash"):
		frappe.throw(
			_("Payment account {0} must be a Cash/Bank account, found type '{1}'.").format(
				frappe.bold(account), account_type or "None"
			)
		)


def validate_employee_payable_account(account, company):
	validate_account_company(account, company)
	account_type = frappe.get_cached_value("Account", account, "account_type")
	if account_type not in ("Payable", "Receivable"):
		frappe.throw(
			_("Employee payable account {0} should be of type Payable/Receivable, found type '{1}'.").format(
				frappe.bold(account), account_type or "None"
			)
		)


# ---------------------------------------------------------------------------
# Balance calculation
# ---------------------------------------------------------------------------

def get_funded_amount(custody_name):
	"""Amount actually funded through the submitted Funding Payment Entry (0 until funded)."""
	row = frappe.db.get_value(
		"Custody", custody_name, ["amount", "funding_payment_entry"], as_dict=True
	)
	if not row or not row.funding_payment_entry:
		return 0.0
	if frappe.db.get_value("Payment Entry", row.funding_payment_entry, "docstatus") != 1:
		return 0.0
	return flt(row.amount)


def get_submitted_replenished_amount(custody_name):
	return flt(
		frappe.db.sql(
			"""select ifnull(sum(amount), 0) from `tabCustody Replenishment`
			where custody = %s and docstatus = 1""",
			custody_name,
		)[0][0]
	)


def get_total_returned_amount(custody_name):
	return flt(
		frappe.db.sql(
			"""select ifnull(sum(amount), 0) from `tabCustody Return`
			where custody = %s and docstatus = 1""",
			custody_name,
		)[0][0]
	)


def get_total_reimbursed_submitted(custody_name):
	return flt(
		frappe.db.sql(
			"""select ifnull(sum(amount), 0) from `tabCustody Reimbursement`
			where custody = %s and docstatus = 1""",
			custody_name,
		)[0][0]
	)


def get_custody_totals(custody_name):
	"""Custody-funded consumption + personal/debit totals for a custody.

	``custody_consumed`` is the amount actually drawn from this custody across
	all submitted settlements:

	* multi-custody settlements: the sum of their ``Custody Settlement Funding
	  Allocation`` rows that point at this custody;
	* single-custody settlements (no allocation rows): their ``custody_consumed``
	  where this custody is the settlement's primary custody.

	``transfer_in`` and ``transfer_out`` are submitted transfer movements. They
	are calculated from transfer documents rather than GL entries so same-account
	transfers remain visible in the subledger.

	``total_personal`` and ``total_debit`` are settlement-level fields and are
	attributed to the settlement's *primary* custody (see Phase 3.1 decision:
	personal funding is reimbursable only through the primary custody). They are
	0 for a custody that only ever appears as a secondary allocation target.
	"""
	return frappe.db.sql(
		"""
		select
			( select ifnull(sum(alloc.amount), 0)
			  from `tabCustody Settlement Funding Allocation` alloc
			  inner join `tabCustody Settlement` ms on ms.name = alloc.parent
			  where alloc.custody = %s and ms.docstatus = 1 )
			+
			( select ifnull(sum(s.custody_consumed), 0)
			  from `tabCustody Settlement` s
			  where s.custody = %s and s.docstatus = 1
			    and not exists (
			        select 1 from `tabCustody Settlement Funding Allocation` a
			        where a.parent = s.name
			    ) )
			as custody_consumed,
			( select ifnull(sum(s.total_personal), 0)
			  from `tabCustody Settlement` s
			  where s.custody = %s and s.docstatus = 1 ) as total_personal,
			( select ifnull(sum(s.total_debit), 0)
			  from `tabCustody Settlement` s
			  where s.custody = %s and s.docstatus = 1 ) as total_debit,
			( select ifnull(sum(t.amount), 0)
			  from `tabCustody Transfer` t
			  where t.destination_custody = %s and t.docstatus = 1 ) as transfer_in,
			( select ifnull(sum(t.amount), 0)
			  from `tabCustody Transfer` t
			  where t.source_custody = %s and t.docstatus = 1 ) as transfer_out
		""",
		(custody_name, custody_name, custody_name, custody_name, custody_name, custody_name),
		as_dict=True,
	)[0]


def get_current_balance(custody_name):
	"""Current effective custody balance from the complete lifecycle
	(Funded + Replenishments + Transfer In - Settlements(custody portion)
	- Returns - Transfer Out)."""
	totals = get_custody_totals(custody_name)
	return (
		flt(get_funded_amount(custody_name))
		+ get_submitted_replenished_amount(custody_name)
		+ flt(totals.transfer_in)
		- totals.custody_consumed
		- get_total_returned_amount(custody_name)
		- flt(totals.transfer_out)
	)


# Public alias
get_custody_balance = get_current_balance


def get_custody_stats(custody_name):
	"""Aggregate the balance/stats used by the custody reports for one custody.

	Issues exactly the same underlying queries each report previously issued
	inline, so returned numbers (and query pattern) are unchanged. Values are
	normalised with flt(); custody_balance previously assigned some raw Decimal
	columns — numerically identical and serializes identically in reports."""
	totals = get_custody_totals(custody_name)
	personal = flt(totals.total_personal)
	reimbursed = flt(get_total_reimbursed_submitted(custody_name))
	return frappe._dict(
		{
			"funded": flt(get_funded_amount(custody_name)),
			"replenished": flt(get_submitted_replenished_amount(custody_name)),
			"settled": flt(totals.custody_consumed),
			"returned": flt(get_total_returned_amount(custody_name)),
			"balance": flt(get_current_balance(custody_name)),
			"personal": personal,
			"reimbursed": reimbursed,
			"reimbursement_due": max(0.0, personal - reimbursed),
		}
	)


def get_total_personal_submitted(custody_name):
	"""Sum of employee-personal funding across submitted settlements."""
	return get_custody_totals(custody_name).total_personal


def lock_custody(custody_name):
	"""Serialize balance consumption with SELECT ... FOR UPDATE on the custody row.

	Call inside the same transaction that will mutate balances (submit/cancel of
	funding, settlement, replenishment, return or reimbursement)."""
	if not custody_name:
		return
	frappe.db.get_value("Custody", custody_name, "name", for_update=True)


def lock_custodies(custody_names):
	"""Acquire FOR UPDATE row locks on every given custody in a deterministic,
	deduplicated, ascending order.

	Sorted acquisition is the deadlock-free protocol for transactions that touch
	overlapping custody sets: any two transactions locking the same rows always
	acquire them in the same order, so they serialize instead of deadlocking.
	Balances must be re-validated AFTER the locks are acquired.

	Call inside the same transaction that will mutate the custody balances."""
	for custody_name in sorted({name for name in (custody_names or []) if name}):
		lock_custody(custody_name)


# ---------------------------------------------------------------------------
# Dependency discovery (Phase 2 - explicit links only, never text matching)
# ---------------------------------------------------------------------------

def get_dependent_documents(custody_name, include_draft=False):
	"""Return all app-owned documents linked to a custody via explicit link fields.

	Returns an ordered dict in reverse-accounting order (dependencies first):
	reimbursements -> returns -> replenishments -> settlements -> transfers.
	"""
	result = {}
	for doctype in DEPENDENT_DOCTYPES:
		filters = {}
		if not include_draft:
			filters["docstatus"] = ["in", [1, 2]]
		if doctype == "Custody Transfer":
			result[doctype] = frappe.get_all(
				doctype,
				filters=filters,
				or_filters={"source_custody": custody_name, "destination_custody": custody_name},
				pluck="name",
			)
		else:
			filters["custody"] = custody_name
			result[doctype] = frappe.get_all(doctype, filters=filters, pluck="name")
	return result


def get_custody_dependency_closure(custody_name):
	"""Complete set of custody rows mutated when ``custody_name`` is cancelled or
	deleted.

	The cascade cancels every submitted dependent document (settlements,
	replenishments, returns, reimbursements, transfers). Each dependent touches
	more than its own ``custody`` field on the way out: a multi-custody
	settlement refreshes the status/history of every allocation custody, and a
	transfer refreshes both legs. Locking the full closure up front - instead of
	acquiring locks incrementally as each dependent is cancelled - guarantees
	two overlapping cascades serialize on the shared rows instead of deadlocking.

	Returns a set of custody names; always includes ``custody_name`` itself.
	"""
	closure = {custody_name}
	if not custody_name:
		return closure

	# Multi-custody settlements where this custody is the primary: each cancels
	# into every allocation custody's rows (history + status refresh).
	for settlement in frappe.get_all(
		"Custody Settlement",
		filters={"custody": custody_name, "docstatus": 1},
		pluck="name",
	):
		for allocation_custody in frappe.get_all(
			"Custody Settlement Funding Allocation",
			filters={"parent": settlement},
			pluck="custody",
		):
			if allocation_custody:
				closure.add(allocation_custody)

	# Transfers touching this custody on either leg: cancelling them refreshes
	# both source and destination custody rows.
	for transfer in frappe.get_all(
		"Custody Transfer",
		filters={"docstatus": 1},
		or_filters={"source_custody": custody_name, "destination_custody": custody_name},
		fields=["source_custody", "destination_custody"],
	):
		closure.update([transfer.source_custody, transfer.destination_custody])

	return {name for name in closure if name}


def cancel_dependent_documents(custody_name):
	"""Cancel every submitted app-owned dependent document in reverse accounting order.

	Each dependent document's own on_cancel cancels its Payment Entry / Journal Entry.
	Runs inside the caller's transaction; any failure aborts the whole cascade.

	The complete dependency closure (see get_custody_dependency_closure) is
	pre-locked in deterministic sorted order so the cascade never acquires row
	locks incrementally while cancelling dependents."""
	lock_custodies(get_custody_dependency_closure(custody_name))
	for doctype in DEPENDENT_DOCTYPES:
		if doctype == "Custody Transfer":
			names = frappe.get_all(
				doctype,
				filters={"docstatus": 1},
				or_filters={"source_custody": custody_name, "destination_custody": custody_name},
				pluck="name",
			)
		else:
			names = frappe.get_all(doctype, filters={"custody": custody_name, "docstatus": 1}, pluck="name")
		for name in names:
			doc = frappe.get_doc(doctype, name)
			doc.cancel()


# ---------------------------------------------------------------------------
# Party / reference validation
# ---------------------------------------------------------------------------

def validate_party(party_type, party, company):
	if not party_type or not party:
		return
	if not frappe.db.exists("Party Type", party_type):
		frappe.throw(_("Party Type {0} is not valid.").format(frappe.bold(party_type)))
	if not frappe.db.exists(party_type, party):
		frappe.throw(_("{0} {1} does not exist.").format(frappe.bold(party_type), frappe.bold(party)))
	# A party with a company field must belong to the same company. Supplier /
	# Customer have no company field (they are company-agnostic), so only
	# compare when the doctype actually defines one.
	if frappe.get_meta(party_type).has_field("company"):
		party_company = frappe.db.get_value(party_type, party, "company")
		if party_company and party_company != company:
			frappe.throw(_("{0} {1} belongs to Company {2}.").format(frappe.bold(party_type), frappe.bold(party), frappe.bold(party_company)))


def get_reference_meta(reference_doctype):
	meta = SUPPORTED_REFERENCE_DOCTYPES.get(reference_doctype)
	if not meta:
		frappe.throw(
			_("Reference Doctype {0} is not supported. Supported: {1}").format(
				frappe.bold(reference_doctype), ", ".join(SUPPORTED_REFERENCE_DOCTYPES.keys())
			)
		)
	return meta


def get_reference_party_account(reference_doctype, reference_name, company):
	"""Return the accounting account used by the reference document for its party.

	Purchase Invoice -> credit_to; Sales Invoice -> debit_to;
	Expense Claim -> payable_account; Employee Advance -> advance_account.
	"""
	meta = get_reference_meta(reference_doctype)
	return frappe.db.get_value(reference_doctype, reference_name, meta["account_field"])


def get_reference_outstanding(reference_doctype, reference_name):
	if reference_doctype in ("Purchase Invoice", "Sales Invoice"):
		return flt(frappe.db.get_value(reference_doctype, reference_name, "outstanding_amount"))
	if reference_doctype == "Expense Claim":
		claim = frappe.db.get_value(
			"Expense Claim", reference_name, ["total_sanctioned_amount", "total_amount_reimbursed"], as_dict=True
		)
		return flt(flt(claim.total_sanctioned_amount) - flt(claim.total_amount_reimbursed))
	if reference_doctype == "Employee Advance":
		return flt(frappe.db.get_value("Employee Advance", reference_name, "pending_amount"))
	return None


def validate_reference(doc, item):
	"""Validate a reference document on a settlement item.

	Enforces: doctype supported, exists, submitted, not cancelled, same company,
	party match, account match with the reference's actual accounting account,
	and sufficient outstanding amount.
	"""
	if not item.reference_doctype:
		if item.reference_name:
			frappe.throw(_("Row {0}: Reference Name cannot be set without Reference Doctype.").format(item.idx))
		return

	if not item.reference_name:
		frappe.throw(_("Row {0}: Reference Name is mandatory when Reference Doctype is set.").format(item.idx))

	reference_doctype = item.reference_doctype
	reference_name = item.reference_name
	meta = get_reference_meta(reference_doctype)

	ref_fields = ["docstatus", "company", meta["party_field"], meta["account_field"]]
	if frappe.get_meta(reference_doctype).has_field("currency"):
		ref_fields.append("currency")

	ref = frappe.db.get_value(
		reference_doctype,
		reference_name,
		ref_fields,
		as_dict=True,
	)
	if not ref:
		frappe.throw(_("Row {0}: {1} {2} does not exist.").format(item.idx, reference_doctype, reference_name))
	if ref.docstatus != 1:
		frappe.throw(_("Row {0}: {1} {2} must be submitted before it can be settled.").format(item.idx, reference_doctype, reference_name))
	if ref.company and ref.company != doc.company:
		frappe.throw(
			_("Row {0}: {1} {2} belongs to Company {3}, not {4}.").format(
				item.idx, reference_doctype, reference_name, frappe.bold(ref.company), frappe.bold(doc.company)
			)
		)

	# Reference currency guard (D-3 single-currency enforcement)
	company_currency = get_company_currency(doc.company)
	ref_currency = ref.get("currency")
	if ref_currency and ref_currency != company_currency:
		frappe.throw(
			_(
				"Row {0}: {1} {2} currency ({3}) does not match Company currency ({4}). "
				"Multi-currency settlement is not supported in V2."
			).format(item.idx, reference_doctype, reference_name, ref_currency, company_currency)
		)

	# Party match
	expected_party = ref.get(meta["party_field"])
	expected_party_type = meta["party_type"]
	if item.party_type and item.party:
		if item.party_type != expected_party_type or item.party != expected_party:
			frappe.throw(
				_("Row {0}: {1} {2} belongs to {3} {4}, not {5} {6}.").format(
					item.idx, reference_doctype, reference_name, expected_party_type, expected_party, item.party_type, item.party
				)
			)
	elif item.party_type or item.party:
		frappe.throw(_("Row {0}: Party Type and Party must both be set for reference {1} {2}.").format(item.idx, reference_doctype, reference_name))

	# Critical account-matching rule: settlement account must equal the reference's party account.
	ref_account = ref.get(meta["account_field"])
	if ref_account and item.account != ref_account:
		frappe.throw(
			_(
				"Row {0}: Account {1} does not match the account {2} actually used by {3} {4}. "
				"Please select the matching account."
			).format(
				item.idx, frappe.bold(item.account), frappe.bold(ref_account), reference_doctype, reference_name
			)
		)

	# Outstanding check
	outstanding = get_reference_outstanding(reference_doctype, reference_name)
	if outstanding is not None and flt(item.debit) > outstanding:
		frappe.throw(
			_("Row {0}: Settlement amount {1} cannot be greater than the outstanding amount {2} of {3} {4}.").format(
				item.idx, flt(item.debit), outstanding, reference_doctype, reference_name
			)
		)

	# Duplicate settlement protection (server side) across all settlements in the company
	if doc.docstatus == 0 and reference_doctype in SUPPORTED_REFERENCE_DOCTYPES:
		already = frappe.db.sql(
			"""select ifnull(sum(item.debit), 0)
			from `tabCustody Settlement Item` item
			inner join `tabCustody Settlement` parent on parent.name = item.parent
			where item.reference_doctype = %s
			  and item.reference_name = %s
			  and parent.company = %s
			  and parent.docstatus = 1
			  and parent.name != %s""",
			(reference_doctype, reference_name, doc.company, doc.name or ""),
		)[0][0]
		if flt(already) + flt(item.debit) > outstanding:
			frappe.throw(
				_("Row {0}: Duplicate/over settlement of {1} {2}. Already settled {3}, available {4}.").format(
					item.idx, reference_doctype, reference_name, already, outstanding
				)
			)


# ---------------------------------------------------------------------------
# Journal Entry line helpers
# ---------------------------------------------------------------------------

def make_amount_fields(row, account, amount, company, posting_date, side):
	"""Populate amount fields on a JE account row honouring currency conventions.

	side: 'debit' or 'credit'.
	"""
	account_currency = get_account_currency(account)
	company_currency = get_company_currency(company)
	amount = flt(amount)

	row["account_currency"] = account_currency
	if account_currency == company_currency:
		if side == "debit":
			row["debit_in_account_currency"] = amount
			row["debit"] = amount
		else:
			row["credit_in_account_currency"] = amount
			row["credit"] = amount
	else:
		exchange_rate = flt(
			get_exchange_rate(account_currency, company_currency, posting_date) or 1
		)
		row["exchange_rate"] = exchange_rate
		if side == "debit":
			row["debit_in_account_currency"] = amount
			row["debit"] = amount * exchange_rate
		else:
			row["credit_in_account_currency"] = amount
			row["credit"] = amount * exchange_rate


# ---------------------------------------------------------------------------
# Payment Entry helpers (Phase 2 - all cash movements go through standard PEs)
# ---------------------------------------------------------------------------

def submit_payment_entry(
	company,
	posting_date,
	payment_type,
	party_type,
	party,
	paid_from,
	paid_to,
	amount,
	reference_doc,
	custody=None,
	dependency_field=None,
	dependency_value=None,
	remark=None,
	mode_of_payment=None,
	reference_no=None,
	reference_date=None,
	bank_charges_account=None,
	bank_charges_amount=None,
	bank_charges_cost_center=None,
):
	"""Create and submit a standard Payment Entry (Pay/Receive). Returns the PE name.

	paid_from / paid_to semantics follow ERPNext Payment Entry:
	  - Pay:     party account is `paid_to` (debited), Cash/Bank is `paid_from` (credited).
	  - Receive: Cash/Bank is `paid_from` (debited), party account is `paid_to` (credited).

	The PE is linked back to the custody (and optionally its source document) through
	app-owned Link fields so cancellation/deletion can be cascaded explicitly.
	"""
	amount = flt(amount)
	if amount <= 0:
		frappe.throw(_("Payment amount must be greater than zero."))
	if not paid_from or not paid_to:
		frappe.throw(_("Paid From and Paid To accounts are mandatory."))

	pe = frappe.new_doc("Payment Entry")
	pe.payment_type = payment_type
	pe.company = company
	pe.posting_date = posting_date
	pe.party_type = party_type
	pe.party = party
	pe.paid_from = paid_from
	pe.paid_to = paid_to
	pe.paid_amount = amount
	pe.received_amount = amount

	if mode_of_payment and frappe.get_meta("Payment Entry").has_field("mode_of_payment"):
		pe.mode_of_payment = mode_of_payment

	pe.reference_no = reference_no or "{0}-{1}".format(reference_doc.doctype, reference_doc.name)
	pe.reference_date = reference_date or posting_date
	pe.custom_remarks = 1
	pe.remarks = remark or _("Custody {0} - {1} {2}").format(custody or reference_doc.name, payment_type, amount)

	if bank_charges_amount and flt(bank_charges_amount) > 0:
		if not bank_charges_account:
			frappe.throw(_("Bank Charges Account is mandatory when bank charges amount is set."))
		charges_amount = flt(bank_charges_amount)
		charges_cost_center = bank_charges_cost_center or frappe.get_cached_value("Company", company, "cost_center")
		pe.append("deductions", {
			"account": bank_charges_account,
			"amount": charges_amount,
			"cost_center": charges_cost_center,
			"description": _("Bank transaction charges for {0}").format(custody or reference_doc.name),
		})
		if payment_type == "Pay":
			pe.paid_amount = amount + charges_amount
			pe.received_amount = amount
		else:
			pe.paid_amount = amount
			pe.received_amount = amount - charges_amount

	if custody and frappe.get_meta("Payment Entry").has_field("custody"):
		pe.custody = custody
	if dependency_field and dependency_value and frappe.get_meta("Payment Entry").has_field(dependency_field):
		pe.set(dependency_field, dependency_value)

	pe.save()
	pe.submit()
	return pe.name


def get_custody_linked_reference(pe):
	"""Return (owning doctype, owning name) if the Payment Entry is owned by a
	custody document through one of the app link fields, else (None, None)."""
	for field in CUSTODY_PAYMENT_ENTRY_LINK_FIELDS:
		if pe.get(field):
			return _CUSTODY_PE_LINK_DOCTYPES[field], pe.get(field)
	return None, None


def validate_payment_entry_cancel(doc, method=None):
	"""Reject direct cancellation of Payment Entries owned by the custody module.

	Registered as a Payment Entry ``before_cancel`` doc_event. It runs after the
	standard permission checks but BEFORE any ledger reversal (ERPNext reverses
	GL/PLE rows in the controller's ``on_cancel``) and before the Payment Entry
	row is persisted, so a rejected cancel leaves the Payment Entry, its ledger
	rows, the owning document and every custody balance untouched.

	Internal cancellations (the owning Custody / Custody Return / Custody
	Replenishment / Custody Reimbursement document's own on_cancel, or the
	delete-with-dependents cascade) go through ``cancel_payment_entry``, which
	marks the document with ``flags.custody_internal_cancel`` and is therefore
	allowed. Unrelated Payment Entries are never affected.
	"""
	if doc.flags.get("custody_internal_cancel"):
		return
	owning_doctype, owning_name = get_custody_linked_reference(doc)
	if owning_doctype:
		frappe.throw(
			_("Payment Entry {0} is linked to {1} {2} and cannot be cancelled directly. "
			  "Cancel the {1} document instead - it will cancel this Payment Entry automatically.").format(
				frappe.bold(doc.name), owning_doctype, frappe.bold(owning_name)
			)
		)


def cancel_payment_entry(pe_name, ignore_links=False):
	"""Cancel a submitted Payment Entry using the standard API. Safe to call on any docstatus."""
	if not pe_name:
		return
	pe = frappe.get_doc("Payment Entry", pe_name)
	if pe.docstatus == 1:
		if ignore_links:
			pe.flags.ignore_links = True
		# Internal app-driven cancellation: mark the document so the Payment
		# Entry before_cancel guard (validate_payment_entry_cancel) allows it.
		pe.flags.custody_internal_cancel = True
		pe.cancel()

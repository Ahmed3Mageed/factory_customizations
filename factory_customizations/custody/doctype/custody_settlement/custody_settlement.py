# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, getdate

from erpnext.controllers.accounts_controller import AccountsController

from factory_customizations.accounting.custody_accounting import (
	get_current_balance,
	get_default_account,
	get_reference_meta,
	get_reference_outstanding as _get_ref_outstanding,
	lock_custodies,
	make_amount_fields,
	validate_account_company,
	validate_employee_payable_account,
	validate_party,
	validate_reference,
)


class CustodySettlement(AccountsController):
	def validate(self):
		self.validate_company_and_custody()
		self.validate_dates()
		self.validate_items()
		self.validate_totals()
		self.validate_funding_allocations()
		self.validate_balance_availability()
		self.validate_conditional_accounts()

	def before_submit(self):
		# Row-lock EVERY involved custody (primary + all allocation custodies) in a
		# consistent, sorted, deduplicated order so concurrent settlements cannot
		# double-spend a custody and so two settlements locking overlapping custody
		# sets cannot deadlock. Balances are re-validated AFTER the locks are
		# acquired.
		lock_custodies(self._get_involved_custodies())
		self.validate_balance_availability()

	def on_submit(self):
		# A Custody Settlement is itself the accounting source document (like a
		# Purchase Invoice). It posts General Ledger entries directly against itself
		# (voucher_type = "Custody Settlement", voucher_no = self.name) and never
		# creates a separate Journal Entry. ERPNext maintains the Payment Ledger for
		# the Receivable/Payable rows; rows that reference a Purchase Invoice reduce
		# that invoice's outstanding through the standard PLE / outstanding path.
		self._make_gl_entries()
		self.add_history_to_custody()
		self.update_custody_status()

	def on_cancel(self):
		# Reversing the GL entries (and the linked Payment Ledger rows) restores the
		# Purchase Invoice outstanding and the custody balance in one standard step.
		from erpnext.accounts.general_ledger import make_reverse_gl_entries

		# Serialize against concurrent balance mutations on every involved custody
		# (primary + allocation custodies) in deterministic sorted order, exactly
		# as submit does. The transaction already holds these rows when this runs
		# inside a custody cancellation cascade (the closure was pre-locked).
		lock_custodies(self._get_involved_custodies())

		# A source accounting document is always back-linked by its own ledger rows,
		# so the standard cancel back-link guard would otherwise refuse the cancel.
		# Tell Frappe to ignore those ledger/repost doctypes for this cancel, exactly
		# as Purchase Invoice / Journal Entry do.
		self.ignore_linked_doctypes = (
			"GL Entry",
			"Payment Ledger Entry",
			"Repost Item Valuation",
			"Repost Payment Ledger",
			"Repost Payment Ledger Items",
			"Repost Accounting Ledger",
			"Repost Accounting Ledger Items",
			"Unreconcile Payment",
			"Unreconcile Payment Entries",
		)
		self.remove_history_from_custody()
		make_reverse_gl_entries(voucher_type=self.doctype, voucher_no=self.name, update_outstanding="Yes")
		self.update_custody_status()

	# on_trash is inherited from AccountsController: it only removes linked ledger
	# rows when the Accounts Settings flag "delete_linked_ledger_entries" is on
	# (default off). The app never deletes GL Entry / Payment Ledger Entry rows
	# directly; a cancelled settlement's balanced ledger rows stay as ERPNext's
	# audit trail, exactly as for any cancelled accounting document.

	# ------------------------------------------------------------------
	# Validation
	# ------------------------------------------------------------------

	def validate_company_and_custody(self):
		if not self.company:
			frappe.throw(_("Company is mandatory."))
		if not self.custody:
			frappe.throw(_("Custody is mandatory."))

		custody = frappe.get_doc("Custody", self.custody)
		if custody.docstatus != 1:
			frappe.throw(_("Custody {0} must be submitted before settlement.").format(self.custody))
		if custody.status in ("Closed", "Cancelled"):
			frappe.throw(_("Custody {0} is {1} and cannot be settled.").format(self.custody, custody.status))
		if custody.company != self.company:
			frappe.throw(_("Custody {0} belongs to Company {1}.").format(self.custody, custody.company))

	def validate_dates(self):
		if not self.posting_date:
			self.posting_date = frappe.utils.today()
		custody_posting = frappe.db.get_value("Custody", self.custody, "issue_date")
		if custody_posting and getdate(self.posting_date) < getdate(custody_posting):
			frappe.throw(
				_("Settlement posting date cannot be earlier than the custody posting date {0}.").format(custody_posting)
			)

	def validate_items(self):
		if not self.get("items"):
			frappe.throw(_("At least one settlement item is required."))

		company_currency = frappe.get_cached_value("Company", self.company, "default_currency")
		custody_account = frappe.db.get_value("Custody", self.custody, "custody_account")
		allocated_custody_accounts = {
			frappe.db.get_value("Custody", a.custody, "custody_account")
			for a in (self.get("funding_allocations") or [])
			if a.custody
		}
		prohibited_custody_accounts = {custody_account} | allocated_custody_accounts

		for item in self.get("items"):
			if flt(item.debit) <= 0:
				frappe.throw(_("Row {0}: Debit amount must be greater than zero.").format(item.idx))
			if item.personal_amount is None:
				item.personal_amount = 0
			if flt(item.personal_amount) < 0:
				frappe.throw(_("Row {0}: Personal amount cannot be negative.").format(item.idx))
			if flt(item.personal_amount) > flt(item.debit):
				frappe.throw(
					_("Row {0}: Personal amount {1} cannot exceed the debit amount {2}.").format(
						item.idx, flt(item.personal_amount), flt(item.debit)
					)
				)

			# 1. Account existence, company match, non-group
			validate_account_company(item.account, self.company)

			# 2. Hard-blocked account categories: Cash/Bank and Self-Custody
			account_type = frappe.get_cached_value("Account", item.account, "account_type")
			if account_type in ("Bank", "Cash"):
				frappe.throw(
					_(
						"Row {0}: Settlement cannot be posted directly to Cash/Bank account {1}. "
						"Use Custody Return or Custody Replenishment instead."
					).format(item.idx, frappe.bold(item.account))
				)
			if item.account in prohibited_custody_accounts:
				frappe.throw(
					_("Row {0}: Cannot settle against the custody account {1} of Custody {2}.").format(
						item.idx, frappe.bold(item.account), frappe.bold(self.custody)
					)
				)

			# 3. Account currency guard (D-3 single-currency enforcement)
			acc_currency = frappe.get_cached_value("Account", item.account, "account_currency")
			if acc_currency and acc_currency != company_currency:
				frappe.throw(
					_(
						"Row {0}: Account {1} uses currency {2}, which does not match Company currency {3}. "
						"Multi-currency settlement is not supported."
					).format(item.idx, frappe.bold(item.account), acc_currency, company_currency)
				)

			validate_party(item.party_type, item.party, self.company)
			validate_reference(self, item)

	def validate_totals(self):
		self.total_debit = flt(sum(flt(i.debit) for i in self.get("items")))
		self.total_personal = flt(sum(flt(i.personal_amount) for i in self.get("items")))
		# Default single-custody consumption; overridden by validate_funding_allocations
		# when multi-custody funding allocations are present.
		self.custody_consumed = flt(self.total_debit - self.total_personal)
		self.total_settled = self.total_debit
		self.balance_before = flt(get_current_balance(self.custody))
		self.balance_after = flt(self.balance_before - self._primary_consumed())

		if flt(self.total_settled) <= 0:
			frappe.throw(_("Total settlement amount must be greater than zero."))
		if self.custody_consumed < 0:
			frappe.throw(_("Total personal amount cannot exceed total debit amount."))

	def validate_funding_allocations(self):
		"""Multi-custody funding (Phase 3.1).

		When ``funding_allocations`` is populated, custody funding comes from the
		listed custodies (one GL Cr per allocation) instead of the single primary
		custody. All custodies must belong to the same employee + company as the
		primary custody (cross-employee is hard-blocked in V2). The strict identity
		``sum(allocation.amount) + total_personal == total_debit`` is enforced.
		Personal funding remains attributable only to the primary custody.
		"""
		allocations = self.get("funding_allocations") or []
		if not allocations:
			return  # single-custody mode (unchanged behaviour)

		if not frappe.get_single_value("Custody Settings", "allow_multi_custody_settlement"):
			frappe.throw(
				_("Multi-custody settlement is disabled in Custody Settings. "
				  "Clear the Funding Allocations table or enable the setting.")
			)

		primary = frappe.get_doc("Custody", self.custody)
		total_allocated = 0.0
		seen = set()
		for a in allocations:
			if not a.custody:
				frappe.throw(_("Row {0}: Custody is required in Funding Allocations.").format(a.idx))
			if a.custody in seen:
				frappe.throw(_("Row {0}: Custody {1} is allocated more than once.").format(a.idx, a.custody))
			seen.add(a.custody)

			if flt(a.amount) <= 0:
				frappe.throw(_("Row {0}: Allocation amount must be greater than zero.").format(a.idx))

			dep = frappe.db.get_value("Custody", a.custody,
				["docstatus", "status", "company", "employee", "currency", "custody_account"], as_dict=True)
			if not dep:
				frappe.throw(_("Row {0}: Custody {1} does not exist.").format(a.idx, a.custody))
			if dep.docstatus != 1:
				frappe.throw(_("Row {0}: Custody {1} must be submitted.").format(a.idx, a.custody))
			if dep.status in ("Closed", "Cancelled"):
				frappe.throw(_("Row {0}: Custody {1} is {2}.").format(a.idx, a.custody, dep.status))
			if dep.company != self.company:
				frappe.throw(_("Row {0}: Custody {1} belongs to Company {2}, not {3}.").format(
					a.idx, a.custody, dep.company, self.company))
			# Hard block: cross-employee allocation is not allowed in V2.
			if dep.employee != primary.employee:
				frappe.throw(_("Row {0}: Custody {1} belongs to a different employee. "
					"Cross-employee settlement is not allowed.").format(a.idx, a.custody))
			if dep.currency != primary.currency:
				frappe.throw(_("Row {0}: Custody {1} uses a different currency.").format(a.idx, a.custody))

			# Per-allocation available balance (preliminary; re-checked after the row lock).
			if flt(a.amount) > flt(get_current_balance(a.custody)):
				frappe.throw(_("Row {0}: Allocation {1} exceeds the available balance of Custody {2}.").format(
					a.idx, flt(a.amount), a.custody))

			a.allocated_account = dep.custody_account
			a.allocated_employee = dep.employee
			total_allocated += flt(a.amount)

		# Strict identity: allocations + personal == total debit.
		diff = flt(total_allocated + self.total_personal - self.total_debit)
		if abs(diff) > 0.001:
			frappe.throw(
				_("Funding allocations ({0}) + personal funding ({1}) must equal total debit ({2}).").format(
					flt(total_allocated), flt(self.total_personal), flt(self.total_debit)
				)
			)
		# In multi-custody mode the custody-funded portion is exactly the allocations.
		self.custody_consumed = flt(total_allocated)
		self.balance_before = flt(get_current_balance(self.custody))
		self.balance_after = flt(self.balance_before - self._primary_consumed())

	def _get_involved_custodies(self):
		"""All custodies this settlement touches (primary + every allocation)."""
		names = {self.custody}
		for a in (self.get("funding_allocations") or []):
			if a.custody:
				names.add(a.custody)
		return names

	def _primary_consumed(self):
		"""Amount drawn from the primary custody by this settlement."""
		allocations = self.get("funding_allocations") or []
		if allocations:
			return flt(sum(flt(a.amount) for a in allocations if a.custody == self.custody))
		return flt(self.custody_consumed)

	def validate_balance_availability(self):
		"""Each custody-funded source must be covered by that custody's current
		balance. The personal portion is funded by the employee and is never
		constrained by the custody balance. Called both from validate() and again
		from before_submit() AFTER the row locks are acquired."""
		allocations = self.get("funding_allocations") or []
		if allocations:
			for a in allocations:
				balance = flt(get_current_balance(a.custody))
				if flt(a.amount) > balance:
					frappe.throw(
						_("Row {0}: Allocation {1} exceeds the current balance {2} of Custody {3}.").format(
							a.idx, flt(a.amount), balance, a.custody)
					)
		else:
			balance_before = flt(get_current_balance(self.custody))
			if flt(self.custody_consumed) > balance_before:
				frappe.throw(
					_(
						"Settlement exceeds the current custody balance. Custody portion {0} is greater than the "
						"available balance {1}. Increase the personal (employee-funded) portion or reduce the amount."
					).format(flt(self.custody_consumed), balance_before)
				)

	def validate_conditional_accounts(self):
		if flt(self.total_personal) > 0:
			if not self.employee_payable_account:
				self.employee_payable_account = get_default_account(self.company, "employee_payable_account")
			if not self.employee_payable_account:
				frappe.throw(
					_("Employee Payable Account is mandatory when employee personal funding is used. Configure it in Custody Settings.")
				)
			validate_employee_payable_account(self.employee_payable_account, self.company)

	# ------------------------------------------------------------------
	# Accounting - direct GL entries (no Journal Entry document)
	# ------------------------------------------------------------------

	def _make_gl_entries(self):
		from erpnext.accounts.general_ledger import make_gl_entries

		posting_date = getdate(self.posting_date)
		custody = frappe.get_doc("Custody", self.custody)
		gl_map = []

		for item in self.get("items"):
			gl_map.append(self._build_gl_row(
				account=item.account,
				party_type=item.party_type,
				party=item.party,
				side="debit",
				amount=item.debit,
				custody=custody,
				item=item,
				posting_date=posting_date,
				against_voucher_type=item.reference_doctype,
				against_voucher=item.reference_name,
			))

		# Cr Custody account(s) for the custody-funded portion. With multi-custody
		# funding allocations, one Cr row is posted per allocation against that
		# allocation's custody account (party = that custody's employee). Without
		# allocations, a single Cr is posted against the primary custody.
		allocations = self.get("funding_allocations") or []
		if allocations:
			for a in allocations:
				dep = frappe.get_doc("Custody", a.custody)
				gl_map.append(self._build_gl_row(
					account=dep.custody_account,
					party_type="Employee",
					party=dep.employee,
					side="credit",
					amount=a.amount,
					custody=dep,
					posting_date=posting_date,
				))
		elif flt(self.custody_consumed) > 0:
			gl_map.append(self._build_gl_row(
				account=custody.custody_account,
				party_type="Employee",
				party=custody.employee,
				side="credit",
				amount=self.custody_consumed,
				custody=custody,
				posting_date=posting_date,
			))

		# Cr Employee Payable for the employee personal-funding portion
		if flt(self.total_personal) > 0:
			gl_map.append(self._build_gl_row(
				account=self.employee_payable_account,
				party_type="Employee",
				party=custody.employee,
				side="credit",
				amount=self.total_personal,
				custody=custody,
				posting_date=posting_date,
			))

		if gl_map:
			make_gl_entries(gl_map, update_outstanding="Yes")

	def _build_gl_row(self, account, party_type, party, side, amount, custody,
			item=None, posting_date=None, against_voucher_type=None, against_voucher=None):
		"""Build a single GL dict via AccountsController.get_gl_dict.

		party_type/party are resolved for Receivable/Payable accounts only (ERPNext
		requires a party on those); they are cleared for other account types.
		against_voucher_type/against_voucher drive the Payment Ledger and the
		Purchase Invoice outstanding reduction for referenced PI rows.
		"""
		account_type = frappe.get_cached_value("Account", account, "account_type")
		is_party_account = account_type in ("Receivable", "Payable")

		if is_party_account and not party_type:
			# A referenced document uses its own party; otherwise the funds are
			# owed by/owed to the custody employee.
			if against_voucher_type and against_voucher:
				meta = get_reference_meta(against_voucher_type)
				party_type = meta["party_type"]
				party = frappe.db.get_value(against_voucher_type, against_voucher, meta["party_field"])
			else:
				party_type = "Employee"
				party = custody.employee
		if not is_party_account:
			# Party is only allowed (and only meaningful) on Receivable/Payable rows.
			party_type = None
			party = None

		row = {"account": account, "party_type": party_type, "party": party}
		make_amount_fields(row, account, amount, self.company, posting_date, side)
		if item and item.get("cost_center"):
			row["cost_center"] = item.cost_center
		elif frappe.get_cached_value("Account", account, "root_type") in ("Income", "Expense"):
			row["cost_center"] = frappe.get_cached_value("Company", self.company, "cost_center")
		if item and item.get("project"):
			row["project"] = item.project
		if against_voucher_type and against_voucher and is_party_account:
			# GL Entry stores these as against_voucher_type / against_voucher, and
			# the Payment Ledger uses them to reduce the Purchase Invoice outstanding.
			row["against_voucher_type"] = against_voucher_type
			row["against_voucher"] = against_voucher
		return self.get_gl_dict(row, account_currency=frappe.get_cached_value("Account", account, "account_currency"))

	# ------------------------------------------------------------------
	# Custody linkage
	# ------------------------------------------------------------------

	def add_history_to_custody(self):
		# Single-custody: one history row on the primary custody. Multi-custody:
		# one history row on EACH contributing custody, recording that custody's
		# allocation amount as the consumed amount.
		allocations = self.get("funding_allocations") or []
		if allocations:
			for a in allocations:
				custody = frappe.get_doc("Custody", a.custody)
				custody.add_settlement_history(self, consumed_override=a.amount)
				custody.update_custody_status()
		else:
			custody = frappe.get_doc("Custody", self.custody)
			custody.add_settlement_history(self)
			custody.update_custody_status()

	def remove_history_from_custody(self):
		for custody_name in self._get_involved_custodies():
			custody = frappe.get_doc("Custody", custody_name)
			custody.remove_settlement_history(self.name)

	def update_custody_status(self):
		for custody_name in self._get_involved_custodies():
			frappe.get_doc("Custody", custody_name).update_custody_status()

	# ------------------------------------------------------------------
	# UI helpers
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def get_reference_outstanding(self, reference_doctype, reference_name):
		if not reference_doctype or not reference_name:
			return None
		try:
			return _get_ref_outstanding(reference_doctype, reference_name)
		except Exception:
			frappe.log_error(
				title="Custody Settlement get_reference_outstanding",
				message=frappe.get_traceback(),
			)
			return None


@frappe.whitelist()
def make_settlement_from_purchase_invoice(purchase_invoice, custody=None, amount=None):
	"""Scaffold a draft Custody Settlement pre-filled from a submitted Purchase Invoice."""
	pi = frappe.get_doc("Purchase Invoice", purchase_invoice)
	if pi.docstatus != 1:
		frappe.throw(_("Purchase Invoice {0} must be submitted.").format(purchase_invoice))
	if flt(pi.outstanding_amount) <= 0:
		frappe.throw(_("Purchase Invoice {0} has no outstanding balance.").format(purchase_invoice))

	amount = flt(amount) if amount else flt(pi.outstanding_amount)
	if amount > flt(pi.outstanding_amount):
		frappe.throw(
			_("Settlement amount {0} exceeds invoice outstanding amount {1}.").format(
				amount, pi.outstanding_amount
			)
		)

	settlement = frappe.new_doc("Custody Settlement")
	settlement.company = pi.company
	settlement.posting_date = frappe.utils.today()
	if custody:
		settlement.custody = custody

	settlement.append(
		"items",
		{
			"account": pi.credit_to,
			"party_type": "Supplier",
			"party": pi.supplier,
			"reference_doctype": "Purchase Invoice",
			"reference_name": pi.name,
			"reference_outstanding": pi.outstanding_amount,
			"debit": amount,
			"personal_amount": 0,
			"cost_center": pi.cost_center,
			"project": pi.project,
		},
	)
	return settlement

# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from erpnext.accounts.utils import get_account_currency

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import (
	cancel_dependent_documents,
	cancel_payment_entry,
	get_custody_balance,
	get_custody_dependency_closure,
	get_custody_setting,
	get_custody_totals,
	get_default_account,
	get_submitted_replenished_amount,
	get_total_returned_amount,
	lock_custodies,
	submit_payment_entry,
	validate_custody_account,
	validate_employee_payable_account,
	validate_payment_account,
)
from factory_customizations.accounting.integrity_guards import (
	validate_appointment_immutability,
	validate_employee_appointment,
)


class Custody(Document):
	def validate(self):
		# Appointment immutability runs first so a currency change on a submitted
		# custody is reported as an appointment change, not as a company mismatch.
		validate_appointment_immutability(self)
		self.validate_company_and_amount()
		self.set_default_accounts()
		self.validate_accounts()
		self.validate_funded_amount_is_locked()
		self.refresh_balance_fields()

	def before_submit(self):
		# Phase 2: submission NEVER posts GL. It only marks the custody as ready
		# to be funded. Cash movement happens later through the Funding Payment Entry.
		# Phase 3.4b: only an existing, Active employee can be appointed as custodian.
		validate_employee_appointment(self.employee, self.company)
		self.status = "Awaiting Funding"

	def on_submit(self):
		self.update_custody_status()

	def on_update_after_submit(self):
		self.update_custody_status()

	def before_cancel(self):
		self.ignore_linked_doctypes = (
			"GL Entry",
			"Payment Ledger Entry",
			"Repost Item Valuation",
			"Repost Payment Ledger",
			"Repost Accounting Ledger",
		)

	def on_cancel(self):
		# Cascade in reverse accounting order:
		# Reimbursement -> Return -> Replenishment -> Settlement -> Funding PE.
		self.cascade_cancel_dependents()
		self.cancel_funding_payment_entry()
		if self.custody_request:
			frappe.db.set_value("Custody Request", self.custody_request, "custody", "")
			self.db_set("custody_request", "")
		self.db_set("status", "Cancelled")
		self.refresh_balance_fields(save=True)

	def on_trash(self):
		# Only reached for draft/cancelled custodys (submitted ones are blocked by Frappe).
		if self.docstatus == 1:
			return
		self.delete_dependent_documents()

	# ------------------------------------------------------------------
	# Validation
	# ------------------------------------------------------------------

	def validate_company_and_amount(self):
		if not self.company:
			frappe.throw(_("Company is mandatory."))
		if flt(self.amount) <= 0:
			frappe.throw(_("Custody amount must be greater than zero."))
		if not self.employee:
			frappe.throw(_("Custodian (Employee) is mandatory."))
		if not self.currency:
			self.currency = frappe.get_cached_value("Company", self.company, "default_currency")
		else:
			company_currency = frappe.get_cached_value("Company", self.company, "default_currency")
			if self.currency != company_currency:
				frappe.throw(
					_("Currency mismatch: Custody currency {0} does not match Company currency {1}.").format(
						self.currency, company_currency
					)
				)

		# Custody Settings policy limits (enforced on draft/new custodies)
		if self.docstatus == 0:
			max_amount = flt(get_custody_setting("max_custody_amount"))
			if max_amount > 0 and flt(self.amount) > max_amount:
				frappe.throw(
					_("Custody amount {0} exceeds the maximum allowed custody limit of {1} configured in Custody Settings.").format(
						flt(self.amount), max_amount
					)
				)

			allow_multiple = get_custody_setting("allow_multiple_open_custodies")
			if allow_multiple is not None and str(allow_multiple) == "0":
				open_count = frappe.db.count(
					"Custody",
					{"employee": self.employee, "docstatus": 1, "status": ["in", ["Issued", "Active", "Partially Settled", "Awaiting Funding"]]}
				)
				if open_count > 0:
					frappe.throw(
						_("Employee {0} already has an active custody. Multiple open custodies are disabled in Custody Settings.").format(
							self.employee
						)
					)

			max_active = flt(get_custody_setting("max_active_custodies_per_employee"))
			if max_active and int(max_active) > 0:
				open_count = frappe.db.count(
					"Custody",
					{"employee": self.employee, "docstatus": 1, "status": ["in", ["Issued", "Active", "Partially Settled", "Awaiting Funding"]]}
				)
				if open_count >= int(max_active):
					frappe.throw(
						_("Employee {0} has reached the maximum limit of {1} active custodies allowed simultaneously.").format(
							self.employee, int(max_active)
						)
					)

	def set_default_accounts(self):
		if not self.custody_account:
			self.custody_account = get_default_account(self.company, "custody_account")
		if not self.employee_payable_account:
			self.employee_payable_account = get_default_account(self.company, "employee_payable_account")
		if not self.payment_account:
			self.payment_account = get_default_account(self.company, "payment_account")

	def validate_accounts(self):
		if not self.custody_account:
			frappe.throw(_("Custody Account is mandatory. Configure it in Custody Settings or the Company default."))
		if not self.employee_payable_account:
			frappe.throw(_("Employee Payable Account is mandatory. Configure it in Custody Settings or the Company default."))
		if not self.payment_account:
			frappe.throw(_("Payment Account is mandatory. Configure it in Custody Settings or the Company default."))

		validate_custody_account(self.custody_account, self.company)
		validate_employee_payable_account(self.employee_payable_account, self.company)
		validate_payment_account(self.payment_account, self.company)

	def validate_funded_amount_is_locked(self):
		if self.docstatus == 1 and self.funding_payment_entry:
			old_amount = frappe.db.get_value("Custody", self.name, "amount")
			if old_amount is not None and flt(old_amount) != flt(self.amount):
				frappe.throw(
					_("The custody amount cannot be changed after it has been funded by Payment Entry {0}.").format(
						self.funding_payment_entry
					)
				)

	def refresh_balance_fields(self, save=False):
		values = self.get_balance_fields()
		if save:
			self.db_set(values)
		else:
			for key, value in values.items():
				setattr(self, key, value)

	def get_balance_fields(self):
		if not self.name:
			return {
				"balance": 0,
				"total_settled": 0,
				"total_returned": 0,
				"total_personal": 0,
				"total_replenished": 0,
				"total_transferred_in": 0,
				"total_transferred_out": 0,
			}
		totals = get_custody_totals(self.name)
		return {
			"balance": flt(get_custody_balance(self.name)),
			"total_settled": flt(totals.custody_consumed),
			"total_returned": flt(get_total_returned_amount(self.name)),
			"total_personal": flt(totals.total_personal),
			"total_replenished": flt(get_submitted_replenished_amount(self.name)),
			"total_transferred_in": flt(totals.transfer_in),
			"total_transferred_out": flt(totals.transfer_out),
		}

	# ------------------------------------------------------------------
	# Funding (Phase 2 - standard Payment Entry)
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def fund_custody(
		self,
		payment_account=None,
		posting_date=None,
		mode_of_payment=None,
		reference_no=None,
		reference_date=None,
		bank_charges_account=None,
		bank_charges_amount=None,
		bank_charges_cost_center=None,
	):
		"""Create and submit the Funding Payment Entry (Pay) and mark the custody Issued.

		Party: Employee | Account Paid To: Custody Account | Paid From: Bank/Cash.
		Supports Mode of Payment, Cheque / Reference details, and Bank charges.
		"""
		require_custody_roles("fund", self)
		self.check_permission("write")
		lock_custodies([self.name])
		if self.docstatus != 1:
			frappe.throw(_("Only a submitted custody can be funded."))
		if self.status != "Awaiting Funding":
			frappe.throw(
				_("Custody {0} is not awaiting funding (current status: {1}).").format(self.name, self.status)
			)
		if self.funding_payment_entry:
			frappe.throw(
				_("Custody {0} is already funded by Payment Entry {1}.").format(
					self.name, self.funding_payment_entry
				)
			)

		account = payment_account or self.payment_account or get_default_account(self.company, "payment_account")
		if not account:
			frappe.throw(_("Payment (Bank/Cash) account is mandatory to fund the custody."))
		validate_payment_account(account, self.company)

		posting_date = getdate(posting_date or self.issue_date or frappe.utils.today())
		pe_name = submit_payment_entry(
			company=self.company,
			posting_date=posting_date,
			payment_type="Pay",
			party_type="Employee",
			party=self.employee,
			paid_from=account,
			paid_to=self.custody_account,
			amount=self.amount,
			reference_doc=self,
			custody=self.name,
			remark=_("Fund custody {0} to {1}").format(self.name, self.employee),
			mode_of_payment=mode_of_payment,
			reference_no=reference_no,
			reference_date=reference_date,
			bank_charges_account=bank_charges_account,
			bank_charges_amount=bank_charges_amount,
			bank_charges_cost_center=bank_charges_cost_center,
		)

		self.db_set({"funding_payment_entry": pe_name, "status": "Issued"})
		if self.custody_request:
			frappe.db.set_value("Custody Request", self.custody_request, "status", "Issued")
		self.refresh_balance_fields(save=True)
		self.update_custody_status()
		frappe.msgprint(
			_("Custody {0} funded through Payment Entry {1}.").format(self.name, pe_name), alert=True
		)
		return pe_name

	# ------------------------------------------------------------------
	# Cancellation / deletion cascade
	# ------------------------------------------------------------------

	def get_submitted_settlements(self):
		return frappe.get_all(
			"Custody Settlement", filters={"custody": self.name, "docstatus": 1}, pluck="name"
		)

	def get_submitted_transfers(self):
		return frappe.get_all(
			"Custody Transfer",
			filters={"docstatus": 1},
			or_filters={"source_custody": self.name, "destination_custody": self.name},
			pluck="name",
		)

	def cascade_cancel_dependents(self):
		"""Cancel all submitted dependents (each cancels its own PE/JE) inside this transaction."""
		cancel_dependent_documents(self.name)

	def cancel_funding_payment_entry(self):
		if not self.funding_payment_entry:
			return
		# No ignore_links: by the time on_cancel runs the custody is already
		# docstatus=2 in the DB, so it no longer counts as a submitted back-link
		# to the Payment Entry and the standard cancel check passes cleanly.
		cancel_payment_entry(self.funding_payment_entry)
		self.db_set("funding_payment_entry", "")

	def get_linked_payment_entries(self):
		return frappe.get_all(
			"Payment Entry", filters={"custody": self.name}, pluck="name"
		)

	def delete_dependent_documents(self):
		"""Delete every accounting + application document created by this custody.

		Runs after the custody (and its dependents) have been cancelled, so every
		accounting effect is already reversed.  Payment Entries owned by this
		custody (the funding PE) and by Reimbursement/Return/Replenishment are
		deleted with ``force=True``: ERPNext only removes linked GL/PLE rows when
		the ``delete_linked_ledger_entries`` account setting is on (default off),
		and a cancelled accounting voucher is always back-linked by its (now
		balanced) GL entries, so the standard link check would otherwise refuse
		the delete.  ``force`` still runs permission + on_trash checks and never
		touches GL/PLE rows directly - the cancelled voucher's audit trail simply
		stays behind as ERPNext keeps it for every cancelled accounting document.

		Custody Settlement posts GL entries directly (it is an AccountsController
		source document); its ledger rows are cleaned by the inherited
		AccountsController.on_trash, so no Journal Entry step exists here.

		Order: settlement-history audit rows -> application documents (each drops
		its own accounting voucher) -> the funding Payment Entry.
		"""
		# 1. audit rows on the custody that back-link to settlements (normally
		#    already removed during on_cancel; defensive).
		for row in list(self.get("settlement_history") or []):
			row.delete(ignore_permissions=True)

		# 2. application documents (draft/cancelled). Reimbursement/Return/
		#    Replenishment each force-delete their own cancelled Payment Entry
		#    from on_trash. A Custody Settlement is itself an accounting source
		#    document (its GL entries are posted against it directly), so it is
		#    back-linked by its own balanced ledger rows and must be force-deleted,
		#    exactly like a cancelled Payment Entry; its AccountsController.on_trash
		#    still runs and cleans ledger rows per the Accounts Settings flag.
		for doctype in ("Custody Reimbursement", "Custody Return", "Custody Replenishment"):
			for name in frappe.get_all(doctype, filters={"custody": self.name}, pluck="name"):
				frappe.delete_doc(doctype, name)
		for name in frappe.get_all(
			"Custody Transfer",
			filters={"docstatus": ["in", [0, 2]]},
			or_filters={"source_custody": self.name, "destination_custody": self.name},
			pluck="name",
		):
			frappe.delete_doc("Custody Transfer", name, force=True, ignore_missing=True)
		for name in frappe.get_all("Custody Settlement", filters={"custody": self.name}, pluck="name"):
			frappe.delete_doc("Custody Settlement", name, force=True, ignore_missing=True)

		# 3. remaining Payment Entries owned directly by the custody (the funding
		#    PE). App-doc PEs were already deleted in step 2; ignore_missing keeps
		#    this idempotent.
		for pe_name in self.get_linked_payment_entries():
			frappe.delete_doc("Payment Entry", pe_name, force=True, ignore_missing=True)

	@frappe.whitelist()
	def delete_with_dependents(self):
		""""As if it never existed" - cancel + delete the custody and every document it created.

		Runs inside one transaction: any failure rolls the whole cascade back.
		The dependent-document cleanup is performed by on_trash (triggered by
		frappe.delete_doc below) which calls delete_dependent_documents.
		"""
		require_custody_roles("cancel", self)
		self.check_permission("delete")
		lock_custodies(get_custody_dependency_closure(self.name))

		if self.docstatus == 1:
			# on_cancel cascades: Reimbursement -> Return -> Replenishment -> Settlement -> Funding PE
			self.cancel()

		# clear remaining app-owned links before deleting the parent last
		self.db_set("funding_payment_entry", "")
		if self.custody_request:
			frappe.db.set_value("Custody Request", self.custody_request, "custody", "")
			self.db_set("custody_request", "")

		# Frappe checks Link fields before invoking Custody.on_trash. Remove
		# cancelled/draft transfers here so their source/destination links do not
		# block deletion of the custody parent.
		for name in frappe.get_all(
			"Custody Transfer",
			filters={"docstatus": ["in", [0, 2]]},
			or_filters={"source_custody": self.name, "destination_custody": self.name},
			pluck="name",
		):
			frappe.delete_doc("Custody Transfer", name, force=True, ignore_missing=True)

		frappe.delete_doc("Custody", self.name, ignore_doctypes=["GL Entry", "Payment Ledger Entry"])
		return True

	# ------------------------------------------------------------------
	# Settlement linkage
	# ------------------------------------------------------------------

	def add_settlement_history(self, settlement, consumed_override=None):
		"""Append a history row (called by Custody Settlement on_submit/on_cancel).

		For multi-custody settlements, the caller passes the per-custody amount via
		``consumed_override``. Personal funding is attributed only to the
		settlement's primary custody (Phase 3.1 decision)."""
		history = self.append("settlement_history", {})
		history.settlement = settlement.name
		history.posting_date = settlement.posting_date
		history.total_debit = settlement.total_debit
		history.custody_consumed = (
			consumed_override if consumed_override is not None else settlement.custody_consumed
		)
		history.personal = (
			settlement.total_personal if self.name == settlement.custody else 0
		)
		history.returned = 0
		history.balance_after = get_custody_balance(self.name)
		history.db_insert()
		return history

	def add_transfer_history(self, transfer, direction):
		history = self.append("settlement_history", {})
		history.transfer = transfer.name
		history.posting_date = transfer.posting_date
		history.transfer_direction = direction
		history.transfer_amount = transfer.amount
		history.balance_after = get_custody_balance(self.name)
		history.db_insert()
		return history

	def remove_settlement_history(self, settlement_name):
		for row in list(self.get("settlement_history") or []):
			if row.settlement == settlement_name:
				row.delete(ignore_permissions=True)

	def remove_transfer_history(self, transfer_name):
		for row in list(self.get("settlement_history") or []):
			if row.transfer == transfer_name:
				row.delete(ignore_permissions=True)

	def update_custody_status(self):
		if self.docstatus != 1:
			return
		self.refresh_balance_fields(save=True)
		if self.status in ("Closed", "Cancelled", "Awaiting Funding"):
			return
		if not (self.funding_payment_entry and frappe.db.get_value("Payment Entry", self.funding_payment_entry, "docstatus") == 1):
			return

		balance = flt(self.balance)
		totals = get_custody_totals(self.name)
		if self.custody_type == "Permanent":
			if self.status == "Issued":
				self.db_set("status", "Active")
		else:
			if balance == 0 and self.status not in ("Settled",):
				self.db_set("status", "Settled")
			elif balance != 0:
				new_status = "Partially Settled" if (totals.custody_consumed or totals.transfer_out) else "Issued"
				if new_status != self.status:
					self.db_set("status", new_status)

	# ------------------------------------------------------------------
	# Other actions
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def close(self):
		"""Close the custody. Requires zero current balance."""
		require_custody_roles("close", self)
		self.check_permission("write")
		if self.status in ("Closed", "Cancelled"):
			return
		balance = flt(get_custody_balance(self.name))
		if balance != 0:
			frappe.throw(
				_("Custody cannot be closed with a current balance of {0}. Settle or return the balance first.").format(
					balance
				)
			)
		self.db_set({"status": "Closed", "close_date": frappe.utils.today()})
		frappe.msgprint(_("Custody {0} has been closed.").format(self.name), alert=True)
		return True

	# ------------------------------------------------------------------
	# Queries used by the UI
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def get_current_balance(self):
		return get_custody_balance(self.name)

	@frappe.whitelist()
	def get_account_currency(self, account):
		return get_account_currency(account)

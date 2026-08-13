# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, getdate

from erpnext.accounts.utils import get_account_currency

from factory_customizations.accounting.custody_accounting import (
	get_custody_balance,
	get_custody_totals,
	get_default_account,
	get_submitted_replenished_amount,
	get_total_personal_submitted,
	get_total_reimbursed_submitted,
	party_line,
	submit_journal_entry,
	validate_custody_account,
	validate_employee_payable_account,
	validate_payment_account,
)


class Custody(Document):
	def validate(self):
		self.validate_company_and_amount()
		self.set_default_accounts()
		self.validate_accounts()
		self.validate_child_totals()

	def before_submit(self):
		if not self.journal_entry:
			self.status = "Issued"
			je_name = self._create_issue_journal_entry()
			self.journal_entry = je_name

	def on_submit(self):
		self.update_custody_status()

	def on_update_after_submit(self):
		self.update_custody_status()

	def on_cancel(self):
		if self.get_submitted_settlements():
			frappe.throw(
				_("Custody {0} cannot be cancelled because submitted Custody Settlements exist. Cancel them first.").format(
					self.name
				)
			)
		self._cancel_replenishments_and_reimbursements()
		if self.custody_request:
			frappe.db.set_value("Custody Request", self.custody_request, "custody", "")
			self.db_set("custody_request", "")
		if self.journal_entry and frappe.db.get_value("Journal Entry", self.journal_entry, "docstatus") == 1:
			frappe.get_doc("Journal Entry", self.journal_entry).cancel()
			self.db_set("journal_entry", "")

	def _cancel_replenishments_and_reimbursements(self):
		"""Cancel JEs of submitted replenishment/reimbursement rows and reset them to Pending."""
		for row in list(self.get("replenishments") or []):
			if row.status == "Submitted" and row.journal_entry:
				je = frappe.get_doc("Journal Entry", row.journal_entry)
				if je.docstatus == 1:
					je.cancel()
				frappe.db.set_value("Custody Replenishment", row.name, {"status": "Pending", "journal_entry": ""})
		for row in list(self.get("reimbursements") or []):
			if row.status == "Submitted" and row.journal_entry:
				je = frappe.get_doc("Journal Entry", row.journal_entry)
				if je.docstatus == 1:
					je.cancel()
				frappe.db.set_value("Employee Reimbursement", row.name, {"status": "Pending", "journal_entry": ""})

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

	def validate_child_totals(self):
		self.total_replenished = flt(
			sum(flt(r.amount) for r in self.get("replenishments") or [] if r.status == "Submitted")
		)
		self.total_reimbursed = flt(
			sum(flt(r.amount) for r in self.get("reimbursements") or [] if r.status == "Submitted")
		)
		if self.is_new():
			# unsaved document (name may already be assigned by autoname): no settlements exist yet
			self.total_settled = 0
			self.total_returned = 0
			self.total_personal = 0
			self.balance = flt(self.amount)
			return
		totals = get_custody_totals(self.name)
		self.total_settled = totals.custody_consumed
		self.total_returned = totals.total_returned
		self.total_personal = totals.total_personal
		self.balance = get_custody_balance(self.name)

	# ------------------------------------------------------------------
	# Accounting actions
	# ------------------------------------------------------------------

	def _create_issue_journal_entry(self):
		posting_date = getdate(self.issue_date or frappe.utils.today())
		remark = _("Custody issue {0} to {1}").format(self.name, self.employee)
		rows = [party_line(self.custody_account, "Employee", self.employee, self.company, posting_date, "debit", self.amount, cost_center=None)]
		rows.append(party_line(self.payment_account, None, None, self.company, posting_date, "credit", self.amount))
		return submit_journal_entry(self.company, posting_date, rows, self, remark)

	@frappe.whitelist()
	def replenish(self):
		"""Submit all 'Pending' replenishment rows (Permanent custody only)."""
		self.check_permission("write")
		if self.custody_type != "Permanent":
			frappe.throw(_("Replenishment is allowed only for Permanent custody."))
		if self.status not in ("Issued", "Active"):
			frappe.throw(_("Replenishment is allowed only for Issued/Active custody."))

		pending = [r for r in self.get("replenishments") or [] if r.status == "Pending"]
		if not pending:
			frappe.throw(_("No pending replenishment rows to submit."))

		posting_date = getdate(self.issue_date or frappe.utils.today())
		for row in pending:
			if flt(row.amount) <= 0:
				frappe.throw(_("Replenishment row {0}: amount must be greater than zero.").format(row.idx))
			remark = _("Custody replenishment {0} for {1}").format(row.idx, self.name)
			rows = [party_line(self.custody_account, "Employee", self.employee, self.company, posting_date, "debit", row.amount)]
			rows.append(party_line(row.payment_account or self.payment_account, None, None, self.company, posting_date, "credit", row.amount))
			je_name = submit_journal_entry(self.company, posting_date, rows, self, remark)
			frappe.db.set_value("Custody Replenishment", row.name, {"status": "Submitted", "journal_entry": je_name})

		self.reload()
		self.update_custody_status()
		return True

	@frappe.whitelist()
	def reimburse(self):
		"""Submit all 'Pending' employee reimbursement rows.

		Reimbursements pay back the employee's personal funds. They are capped
		by the total personal funding already submitted in settlements.
		"""
		self.check_permission("write")
		if self.status not in ("Issued", "Active", "Partially Settled", "Settled"):
			frappe.throw(_("Reimbursement is allowed only on issued custody."))

		pending = [r for r in self.get("reimbursements") or [] if r.status == "Pending"]
		if not pending:
			frappe.throw(_("No pending reimbursement rows to submit."))

		total_personal = get_total_personal_submitted(self.name)
		total_reimbursed = get_total_reimbursed_submitted(self.name)
		requested = sum(flt(r.amount) for r in pending)

		if total_reimbursed + requested > total_personal:
			frappe.throw(
				_("Reimbursement of {0} exceeds the employee's submitted personal funding of {1} (already reimbursed {2}).").format(
					requested, total_personal, total_reimbursed
				)
			)

		posting_date = getdate(self.issue_date or frappe.utils.today())
		for row in pending:
			if flt(row.amount) <= 0:
				frappe.throw(_("Reimbursement row {0}: amount must be greater than zero.").format(row.idx))
			remark = _("Employee reimbursement {0} for {1}").format(row.idx, self.name)
			rows = [party_line(self.employee_payable_account, "Employee", self.employee, self.company, posting_date, "debit", row.amount)]
			rows.append(party_line(row.payment_account or self.payment_account, None, None, self.company, posting_date, "credit", row.amount))
			je_name = submit_journal_entry(self.company, posting_date, rows, self, remark)
			frappe.db.set_value("Employee Reimbursement", row.name, {"status": "Submitted", "journal_entry": je_name})

		self.reload()
		self.update_custody_status()
		return True

	@frappe.whitelist()
	def close(self):
		"""Close the custody. Requires zero current balance."""
		self.check_permission("write")
		if self.status in ("Closed", "Cancelled"):
			return
		balance = get_custody_balance(self.name)
		if flt(balance) != 0:
			frappe.throw(
				_("Custody cannot be closed with a current balance of {0}. Settle or return the balance first.").format(
					flt(balance)
				)
			)
		self.db_set({"status": "Closed", "close_date": frappe.utils.today()})
		frappe.msgprint(_("Custody {0} has been closed.").format(self.name), alert=True)
		return True

	# ------------------------------------------------------------------
	# Settlement linkage
	# ------------------------------------------------------------------

	def get_submitted_settlements(self):
		return frappe.get_all(
			"Custody Settlement", filters={"custody": self.name, "docstatus": 1}, pluck="name"
		)

	def add_settlement_history(self, settlement):
		"""Append a history row (called by Custody Settlement on_submit/on_cancel)."""
		history = self.append("settlement_history", {})
		history.settlement = settlement.name
		history.posting_date = settlement.posting_date
		history.total_debit = settlement.total_debit
		history.custody_consumed = settlement.custody_consumed
		history.personal = settlement.total_personal
		history.returned = settlement.returned_amount
		history.balance_after = get_custody_balance(self.name)
		history.journal_entry = settlement.journal_entry
		history.save()
		return history

	def remove_settlement_history(self, settlement_name):
		for row in list(self.get("settlement_history") or []):
			if row.settlement == settlement_name:
				row.delete()

	def update_custody_status(self):
		if self.docstatus != 1:
			return
		balance = flt(get_custody_balance(self.name))
		totals = get_custody_totals(self.name)
		self.db_set(
			{
				"balance": balance,
				"total_settled": totals.custody_consumed,
				"total_returned": totals.total_returned,
				"total_personal": totals.total_personal,
				"total_replenished": get_submitted_replenished_amount(self.name),
			}
		)
		if self.custody_type == "Temporary":
			if self.status == "Closed" or self.status == "Cancelled":
				return
			if balance == 0 and self.status not in ("Settled",):
				self.db_set("status", "Settled")
			elif balance != 0:
				new_status = "Partially Settled" if totals.custody_consumed else "Issued"
				if new_status != self.status:
					self.db_set("status", new_status)
		else:
			if self.status == "Issued":
				self.db_set("status", "Active")

	# ------------------------------------------------------------------
	# Queries used by the UI
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def get_current_balance(self):
		return get_custody_balance(self.name)

	@frappe.whitelist()
	def get_account_currency(self, account):
		return get_account_currency(account)

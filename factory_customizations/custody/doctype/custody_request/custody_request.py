# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt

from factory_customizations.accounting.authorization import require_custody_roles
from factory_customizations.accounting.custody_accounting import get_custody_setting


class CustodyRequest(Document):
	def validate(self):
		self.validate_mandatory()

	def before_submit(self):
		if self.status != "Draft":
			frappe.throw(_("Only Draft requests can be submitted."))
		self.validate_mandatory()
		self.status = "Pending Approval"

	def before_cancel(self):
		if self.status == "Issued":
			frappe.throw(_("This request has already been issued as a Custody and cannot be cancelled."))
		self.status = "Cancelled"
		self.flags.ignore_permissions = False

	def validate_mandatory(self):
		if not self.employee:
			frappe.throw(_("Custodian (Employee) is mandatory."))
		if not self.custody_type:
			frappe.throw(_("Custody Type is mandatory."))
		if flt(self.requested_amount) <= 0:
			frappe.throw(_("Requested amount must be greater than zero."))
		if not self.company:
			frappe.throw(_("Company is mandatory."))
		if not self.currency:
			self.currency = frappe.get_cached_value("Company", self.company, "default_currency")

		# Custody Settings policy limits
		max_amount = flt(get_custody_setting("max_custody_amount"))
		if max_amount > 0 and flt(self.requested_amount) > max_amount:
			frappe.throw(
				_("Requested amount {0} exceeds the maximum allowed custody limit of {1} configured in Custody Settings.").format(
					flt(self.requested_amount), max_amount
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

	# ------------------------------------------------------------------
	# Approval workflow
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def approve(self, reason=None):
		self._require_approver()
		if self.status not in ("Pending Approval", "Rejected"):
			frappe.throw(_("Only a 'Pending Approval' request can be approved."))
		# db_set on the submitted doc (frappe disallows changing status via save after submission)
		self.db_set(
			{
				"status": "Approved",
				"approved_by": frappe.session.user,
				"approved_on": frappe.utils.today(),
				"approval_remark": reason,
			}
		)

	@frappe.whitelist()
	def reject(self, reason=None):
		self._require_approver()
		if self.status != "Pending Approval":
			frappe.throw(_("Only a 'Pending Approval' request can be rejected."))
		# db_set on the submitted doc (frappe disallows changing status via save after submission)
		self.db_set(
			{
				"status": "Rejected",
				"approved_by": frappe.session.user,
				"approved_on": frappe.utils.today(),
				"approval_remark": reason or _("Rejected"),
			}
		)

	def _require_approver(self):
		require_custody_roles("approve", self)

	# ------------------------------------------------------------------
	# Issue
	# ------------------------------------------------------------------

	@frappe.whitelist()
	def create_custody(self):
		if self.status != "Approved":
			frappe.throw(_("Custody can only be created from an approved request."))
		if self.custody:
			frappe.throw(_("A Custody has already been created for this request: {0}").format(self.custody))

		custody = frappe.new_doc("Custody")
		custody.custody_request = self.name
		custody.employee = self.employee
		custody.company = self.company
		custody.custody_type = self.custody_type
		custody.amount = self.requested_amount
		custody.currency = self.currency
		custody.issue_date = self.requested_date or frappe.utils.today()
		custody.expected_return_date = self.expected_return_date
		custody.flags.ignore_mandatory = True
		custody.insert()
		self.db_set("custody", custody.name)
		frappe.msgprint(
			_("Custody {0} has been created. Edit and submit it to issue the funds.").format(custody.name),
			alert=True,
		)
		return custody.name

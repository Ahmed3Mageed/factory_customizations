import frappe

# Explicit app-owned links that let the custody module discover, cancel and
# delete only the accounting documents it created. Added as Custom Fields on
# standard ERPNext doctypes (no ERPNext/HRMS core modification).
CUSTODY_CUSTOM_FIELDS = [
	{
		"dt": "Payment Entry",
		"fieldname": "custody",
		"fieldtype": "Link",
		"label": "Custody",
		"options": "Custody",
	},
	{
		"dt": "Payment Entry",
		"fieldname": "custody_return",
		"fieldtype": "Link",
		"label": "Custody Return",
		"options": "Custody Return",
	},
	{
		"dt": "Payment Entry",
		"fieldname": "custody_replenishment",
		"fieldtype": "Link",
		"label": "Custody Replenishment",
		"options": "Custody Replenishment",
	},
	{
		"dt": "Payment Entry",
		"fieldname": "custody_reimbursement",
		"fieldtype": "Link",
		"label": "Custody Reimbursement",
		"options": "Custody Reimbursement",
	},
]

# Custom Field records that the custody module no longer uses. They are deleted
# idempotently on migrate so the site schema stays clean after the Phase 2
# direct-GL architecture change (a Custody Settlement is now an accounting
# source document and no longer creates a Journal Entry).
OBSOLETE_CUSTOM_FIELDS = [
	"Journal Entry-custody_settlement",
]


def create_roles():
	"""Create the roles required by the custody module (idempotent)."""
	for role in ("Custody User", "Custody Approver"):
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)


def create_custody_settings():
	"""Create a default Custody Settings record if none exists, and ensure feature
	defaults are applied to an existing record (idempotent). The JSON default only
	applies when the record is first created, so an explicit set is needed for
	records that pre-date a newly added Check field."""
	if not frappe.db.exists("Custody Settings", "Custody Settings"):
		frappe.get_doc({"doctype": "Custody Settings"}).insert(ignore_permissions=True)
	if frappe.db.get_single_value("Custody Settings", "allow_multi_custody_settlement") is None:
		frappe.db.set_single_value("Custody Settings", "allow_multi_custody_settlement", 1)
	if frappe.db.get_single_value("Custody Settings", "allow_cross_employee_transfer") is None:
		frappe.db.set_single_value("Custody Settings", "allow_cross_employee_transfer", 0)
	if frappe.db.get_single_value("Custody Settings", "require_transfer_approval") is None:
		frappe.db.set_single_value("Custody Settings", "require_transfer_approval", 0)
	if frappe.db.get_single_value("Custody Settings", "allow_multiple_open_custodies") is None:
		frappe.db.set_single_value("Custody Settings", "allow_multiple_open_custodies", 1)


def create_custom_fields():
	"""Register the app-owned link fields on Payment Entry (idempotent).

	Also delete Custom Field records this module no longer uses (the Custody
	Settlement direct-GL architecture removed the Journal Entry link).
	"""
	from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

	for name in OBSOLETE_CUSTOM_FIELDS:
		frappe.delete_doc("Custom Field", name, ignore_missing=True)

	grouped = {}
	for entry in CUSTODY_CUSTOM_FIELDS:
		field = dict(entry)
		dt = field.pop("dt")
		grouped.setdefault(dt, []).append(field)
	create_custom_fields(grouped)


def sync_workspace_and_reports():
	"""Ensure workspace, number cards, and reports are reloaded on migrate."""
	for report in (
		"custody_balance",
		"custody_ledger",
		"employee_statement",
		"custody_aging",
		"reimbursement_outstanding",
		"employee_custody_summary",
		"custody_by_type",
	):
		try:
			frappe.reload_doc("custody", "report", report, force=True)
		except Exception:
			frappe.log_error(
				title="factory_customizations: reload custody report {0}".format(report),
				message=frappe.get_traceback(),
			)

	for card in (
		"active_custodies",
		"total_outstanding_balance",
		"pending_request_approvals",
		"pending_transfer_approvals",
		"overdue_custodies",
		"replenishments_this_month",
	):
		try:
			frappe.reload_doc("custody", "number_card", card, force=True)
		except Exception:
			frappe.log_error(
				title="factory_customizations: reload custody number card {0}".format(card),
				message=frappe.get_traceback(),
			)

	try:
		if frappe.db.exists("Workspace", "Custody"):
			frappe.db.sql("DELETE FROM `tabWorkspace Link` WHERE parent = 'Custody'")
			frappe.db.sql("DELETE FROM `tabWorkspace Shortcut` WHERE parent = 'Custody'")
			frappe.db.sql("DELETE FROM `tabWorkspace Number Card` WHERE parent = 'Custody'")
			frappe.db.sql("DELETE FROM `tabWorkspace Custom Block` WHERE parent = 'Custody'")
			frappe.db.sql("DELETE FROM `tabWorkspace Quick List` WHERE parent = 'Custody'")
			frappe.db.sql("DELETE FROM `tabWorkspace` WHERE name = 'Custody'")
		frappe.reload_doc("custody", "workspace", "custody_management", force=True)
	except Exception:
		frappe.log_error(
			title="factory_customizations: sync custody workspace",
			message=frappe.get_traceback(),
		)


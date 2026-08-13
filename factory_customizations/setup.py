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
	"""Create a default Custody Settings record if none exists."""
	if not frappe.db.exists("Custody Settings", "Custody Settings"):
		frappe.get_doc({"doctype": "Custody Settings"}).insert(ignore_permissions=True)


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

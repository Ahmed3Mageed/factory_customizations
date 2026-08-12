import frappe


def create_roles():
	"""Create the roles required by the custody module (idempotent)."""
	for role in ("Custody User", "Custody Approver"):
		if not frappe.db.exists("Role", role):
			frappe.get_doc({"doctype": "Role", "role_name": role, "desk_access": 1}).insert(ignore_permissions=True)


def create_custody_settings():
	"""Create a default Custody Settings record if none exists."""
	if not frappe.db.exists("Custody Settings", "Custody Settings"):
		frappe.get_doc({"doctype": "Custody Settings"}).insert(ignore_permissions=True)

app_name = "factory_customizations"
app_title = "Factory Customizations"
app_publisher = "Factory Customizations Team"
app_description = "General Accounting Custody Management for ERPNext v16 - Custody Request, Custody and Custody Settlement."
app_email = "admin@example.com"
app_license = "MIT"

# Apps this app depends on. frappe and erpnext must be installed on the site.
required_apps = ["erpnext"]

# Includes in <head>
# ------------------

doctype_js = {
	"Purchase Invoice": "public/js/purchase_invoice.js",
}

override_doctype_class = {
	"Payment Entry": "factory_customizations.custody.overrides.payment_entry.CustodyPaymentEntry",
}

override_whitelisted_methods = {
	"erpnext.accounts.doctype.payment_entry.payment_entry.get_reference_details": "factory_customizations.custody.overrides.payment_entry.get_custody_payment_reference_details",
}

override_doctype_dashboards = {
	"Employee": "factory_customizations.custody.dashboard_fixtures.get_employee_dashboard_data",
	"Purchase Invoice": "factory_customizations.custody.dashboard_fixtures.get_purchase_invoice_dashboard_data",
	"Payment Entry": "factory_customizations.custody.dashboard_fixtures.get_payment_entry_dashboard_data",
}

# Fixtures
# --------
# fixtures = [
#     {"dt": "Custom Field", "filters": [["name", "in", []]]},
# ]

# DocType Events
# --------------
# A Payment Entry carrying one of the app's custody link fields is exclusively
# owned by the linked custody document. Reject direct cancellation so users can
# never cancel a funding / replenishment / return / reimbursement Payment Entry
# behind the owning document's back (see validate_payment_entry_cancel).
#
# Master data referenced by custody documents (Employee, Account, Cost Center,
# Purchase Invoice, Supplier) is protected from deletion even by force /
# ignore_links deletes, which bypass Frappe's native link checks (see
# integrity_guards.py). A Purchase Invoice additionally cannot be cancelled
# while a non-cancelled Custody Settlement references it.
#
# Financial cancel actions (custody and every application document that moves
# cash or GL) require Accounts Manager; the centralized role check runs in
# before_cancel so a rejected cancel never touches the database (see
# authorization.py).
doc_events = {
	"Payment Entry": {
		"before_cancel": "factory_customizations.accounting.custody_accounting.validate_payment_entry_cancel",
	},
	"Employee": {
		"before_delete": "factory_customizations.accounting.integrity_guards.before_delete_employee",
	},
	"Account": {
		"before_delete": "factory_customizations.accounting.integrity_guards.before_delete_account",
	},
	"Cost Center": {
		"before_delete": "factory_customizations.accounting.integrity_guards.before_delete_cost_center",
	},
	"Purchase Invoice": {
		"before_cancel": "factory_customizations.accounting.integrity_guards.before_cancel_purchase_invoice",
		"before_delete": "factory_customizations.accounting.integrity_guards.before_delete_purchase_invoice",
	},
	"Supplier": {
		"before_delete": "factory_customizations.accounting.integrity_guards.before_delete_supplier",
	},
	"Custody": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
	"Custody Settlement": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
	"Custody Replenishment": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
	"Custody Return": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
	"Custody Reimbursement": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
	"Custody Transfer": {
		"before_cancel": "factory_customizations.accounting.authorization.before_cancel_custody_document",
	},
}

# After Install / After Migrate
# -----------------------------
def after_migrate():
    from factory_customizations.setup import (
        create_custom_fields,
        create_roles,
        create_custody_settings,
        sync_workspace_and_reports,
    )

    create_custom_fields()
    create_roles()
    create_custody_settings()
    sync_workspace_and_reports()


def after_install():
    from factory_customizations.setup import (
        create_custom_fields,
        create_roles,
        create_custody_settings,
        sync_workspace_and_reports,
    )

    create_custom_fields()
    create_roles()
    create_custody_settings()
    sync_workspace_and_reports()

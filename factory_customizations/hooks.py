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
doc_events = {
	"Payment Entry": {
		"before_cancel": "factory_customizations.accounting.custody_accounting.validate_payment_entry_cancel",
	},
}

# After Install / After Migrate
# -----------------------------
def after_migrate():
    from factory_customizations.setup import (
        create_custom_fields,
        create_roles,
        create_custody_settings,
    )

    create_custom_fields()
    create_roles()
    create_custody_settings()


def after_install():
    from factory_customizations.setup import (
        create_custom_fields,
        create_roles,
        create_custody_settings,
    )

    create_custom_fields()
    create_roles()
    create_custody_settings()

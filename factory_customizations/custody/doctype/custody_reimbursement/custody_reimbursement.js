// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.ui.form.on("Custody Reimbursement", {
	refresh: function (frm) {
		if (frm.doc.docstatus === 1) {
			const can_view_ledger = frappe.user.has_role(["Accounts User", "Accounts Manager", "System Manager"]) || frappe.session.user === "Administrator";
			if (can_view_ledger && frm.doc.payment_entry) {
				frm.add_custom_button(
					__("View Accounting Entries"),
					function () {
						frappe.set_route("query-report", "General Ledger", {
							voucher_no: frm.doc.payment_entry,
							company: frm.doc.company,
						});
					},
					__("Actions")
				);
			}
		}
	},
});

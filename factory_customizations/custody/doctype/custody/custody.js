frappe.ui.form.on("Custody", {
	refresh: function (frm) {
		frm.page.clear_menu();

		if (!frm.is_new() && frm.doc.docstatus === 1) {
			if (frm.doc.status === "Awaiting Funding") {
				frm.add_custom_button(
					__("Fund Custody"),
					function () {
						frappe.prompt(
							[
								{
									fieldname: "payment_account",
									label: __("Payment Account (Cash/Bank)"),
									fieldtype: "Link",
									options: "Account",
									get_query: function () {
										return {
											filters: { company: frm.doc.company, account_type: ["in", ["Cash", "Bank"]] },
										};
									},
									reqd: 1,
									default: frm.doc.payment_account,
								},
								{ fieldname: "posting_date", label: __("Posting Date"), fieldtype: "Date", default: frm.doc.issue_date },
							],
							function (values) {
								frm.call("fund_custody", { payment_account: values.payment_account, posting_date: values.posting_date }).then(() => frm.reload_doc());
							},
							__("Fund Custody")
						);
					},
					__("Actions")
				);
			}

			if (!["Closed", "Cancelled"].includes(frm.doc.status)) {
				frm.add_custom_button(
					__("Close"),
					function () {
						frappe.confirm(__("Close this custody? The current balance must be zero."), function () {
							frm.call("close").then(() => frm.reload_doc());
						});
					},
					__("Actions")
				);
			}
		}

		if (!frm.is_new() && frm.doc.docstatus === 2) {
			frm.add_custom_button(
				__("Delete with Dependents"),
				function () {
					frappe.confirm(
						__(
							"Permanently delete this custody and every Payment Entry, Journal Entry and application document it created? This cannot be undone."
						),
						function () {
							frm.call("delete_with_dependents").then(() => frappe.set_route("List", "Custody"));
						}
					);
				},
				__("Actions")
			);
		}
	},
});
frappe.ui.form.on("Custody Transfer", {
	refresh(frm) {
		if (frm.doc.docstatus === 0 && frm.doc.source_custody && frm.doc.destination_custody) {
			const source_account = frm.doc.source_custody_account;
			const destination_account = frm.doc.destination_custody_account;
			const source_employee = frm.doc.source_employee;
			const destination_employee = frm.doc.destination_employee;
			if (source_account && destination_account && source_employee && destination_employee) {
				const journal_required = source_account !== destination_account || source_employee !== destination_employee;
				frm.set_intro(
					journal_required
						? __("This transfer will create a Journal Entry.")
						: __("This transfer will be recorded as a subledger movement without a Journal Entry."),
					"blue"
				);
			}
		}

		if (frm.doc.docstatus === 0 && !frm.is_new()) {
			if (frm.doc.status === "Pending Approval" || frm.doc.status === "Draft" || frm.doc.status === "Rejected") {
				frm.add_custom_button(
					__("Approve"),
					function () {
						frappe.prompt(
							{ label: __("Approval Remark (optional)"), fieldname: "reason", fieldtype: "Data" },
							function (values) {
								frm.call("approve", { reason: values.reason }).then(() => frm.reload_doc());
							}
						);
					},
					__("Approval")
				);
				frm.add_custom_button(
					__("Reject"),
					function () {
						frappe.prompt(
							{ label: __("Rejection Reason"), fieldname: "reason", fieldtype: "Small Text" },
							function (values) {
								frm.call("reject", { reason: values.reason }).then(() => frm.reload_doc());
							}
						);
					},
					__("Approval")
				);
			}
		if (frm.doc.docstatus === 1) {
			const can_view_ledger = frappe.user.has_role(["Accounts User", "Accounts Manager", "System Manager"]) || frappe.session.user === "Administrator";
			if (can_view_ledger) {
				frm.add_custom_button(
					__("View Accounting Entries"),
					function () {
						if (frm.doc.journal_entry) {
							frappe.set_route("query-report", "General Ledger", {
								voucher_no: frm.doc.journal_entry,
								company: frm.doc.company,
							});
						} else {
							frappe.set_route("query-report", "Custody Ledger", {
								company: frm.doc.company,
								custody: frm.doc.source_custody,
							});
						}
					},
					__("Actions")
				);
			}
		}
	},
});

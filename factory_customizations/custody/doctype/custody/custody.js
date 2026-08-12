frappe.ui.form.on("Custody", {
	refresh: function (frm) {
		frm.page.clear_menu();

		if (!frm.is_new() && frm.doc.docstatus === 1) {
			if (
				frm.doc.custody_type === "Permanent" &&
				["Issued", "Active"].includes(frm.doc.status)
			) {
				frm.add_custom_button(
					__("Submit Replenishments"),
					function () {
						frappe.confirm(
							__("Submit all pending replenishment rows and post their Journal Entries?"),
							function () {
								frm.call("replenish").then((r) => frm.reload_doc());
							}
						);
					},
					__("Actions")
				);
			}

			if (["Issued", "Active", "Partially Settled", "Settled"].includes(frm.doc.status)) {
				frm.add_custom_button(
					__("Submit Reimbursements"),
					function () {
						frappe.confirm(
							__("Submit all pending employee reimbursement rows and post their Journal Entries?"),
							function () {
								frm.call("reimburse").then((r) => frm.reload_doc());
							}
						);
					},
					__("Actions")
				);
			}

			if (!["Closed", "Cancelled"].includes(frm.doc.status)) {
				frm.add_custom_button(
					__("Close"),
					function () {
						frappe.confirm(
							__("Close this custody? The current balance must be zero."),
							function () {
								frm.call("close").then((r) => frm.reload_doc());
							}
						);
					},
					__("Actions")
				);
			}
		}
	},
});

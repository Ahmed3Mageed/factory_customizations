frappe.ui.form.on("Custody Request", {
	refresh: function (frm) {
		if (frm.doc.status === "Pending Approval") {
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

		if (frm.doc.status === "Approved" && !frm.doc.custody) {
			frm.add_custom_button(
				__("Create Custody"),
				function () {
					frm.call("create_custody").then((r) => {
						if (r && r.message) {
							frappe.set_route("Form", "Custody", r.message);
						} else {
							frm.reload_doc();
						}
					});
				},
				__("Create")
			).addClass("btn-primary");
		}
	},
});

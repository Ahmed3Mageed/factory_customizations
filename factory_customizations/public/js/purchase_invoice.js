// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.ui.form.on("Purchase Invoice", {
	refresh(frm) {
		if (frm.doc.docstatus === 1 && flt(frm.doc.outstanding_amount) > 0) {
			frm.add_custom_button(
				__("Pay from Custody"),
				function () {
					const d = new frappe.ui.Dialog({
						title: __("Pay from Custody"),
						fields: [
							{
								label: __("Custody"),
								fieldname: "custody",
								fieldtype: "Link",
								options: "Custody",
								reqd: 1,
								get_query: function () {
									return {
										filters: {
											company: frm.doc.company,
											docstatus: 1,
											status: ["in", ["Issued", "Active", "Partially Settled"]],
											currency: frm.doc.currency,
										},
									};
								},
								onchange: function () {
									const val = d.get_value("custody");
									if (val) {
										frappe.db.get_value("Custody", val, ["balance", "employee_name"]).then((r) => {
											if (r && r.message) {
												d.set_value("available_balance", r.message.balance);
												d.set_value("custodian", r.message.employee_name);
											}
										});
									}
								},
							},
							{
								label: __("Custodian"),
								fieldname: "custodian",
								fieldtype: "Data",
								read_only: 1,
							},
							{
								label: __("Available Custody Balance"),
								fieldname: "available_balance",
								fieldtype: "Currency",
								read_only: 1,
							},
							{
								label: __("Amount to Pay"),
								fieldname: "amount_to_pay",
								fieldtype: "Currency",
								default: frm.doc.outstanding_amount,
								reqd: 1,
							},
						],
						primary_action_label: __("Create Settlement"),
						primary_action(values) {
							if (flt(values.amount_to_pay) <= 0) {
								frappe.msgprint(__("Amount to pay must be greater than zero."));
								return;
							}
							if (flt(values.amount_to_pay) > flt(frm.doc.outstanding_amount)) {
								frappe.msgprint(
									__("Amount to pay cannot exceed the invoice outstanding amount ({0}).", [
										frm.doc.outstanding_amount,
									])
								);
								return;
							}
							d.hide();
							frappe.model.with_doctype("Custody Settlement", function () {
								const new_doc = frappe.model.get_new_doc("Custody Settlement");
								new_doc.company = frm.doc.company;
								new_doc.custody = values.custody;
								new_doc.posting_date = frappe.datetime.get_today();
								const item = frappe.model.add_child(new_doc, "items");
								item.account = frm.doc.credit_to;
								item.party_type = "Supplier";
								item.party = frm.doc.supplier;
								item.reference_doctype = "Purchase Invoice";
								item.reference_name = frm.doc.name;
								item.reference_outstanding = frm.doc.outstanding_amount;
								item.debit = values.amount_to_pay;
								item.personal_amount = 0;
								item.cost_center = frm.doc.cost_center;
								item.project = frm.doc.project;
								frappe.set_route("Form", "Custody Settlement", new_doc.name);
							});
						},
					});
					d.show();
				},
				__("Actions")
			);
		}
	},
});

frappe.ui.form.on("Custody", {
	refresh: function (frm) {
		const is_admin = frappe.session.user === "Administrator";
		const can_fund = is_admin || frappe.user.has_role(["Accounts User", "Accounts Manager", "System Manager"]);
		const can_close = is_admin || frappe.user.has_role(["Accounts Manager", "System Manager"]);

		if (!frm.is_new() && frm.doc.docstatus === 1) {
			// 1. Funding button on Awaiting Funding
			if (frm.doc.status === "Awaiting Funding" && can_fund) {
				frm.add_custom_button(
					__("Fund"),
					function () {
						const d = new frappe.ui.Dialog({
							title: __("Fund Custody - {0}", [frm.doc.name]),
							fields: [
								{
									fieldname: "mode_of_payment",
									label: __("Mode of Payment"),
									fieldtype: "Link",
									options: "Mode of Payment",
									onchange: function () {
										const val = d.get_value("mode_of_payment");
										if (val) {
											frappe.db.get_value("Mode of Payment Account", { parent: val, company: frm.doc.company }, "default_account").then((r) => {
												if (r && r.message && r.message.default_account) {
													d.set_value("payment_account", r.message.default_account);
												}
											});
										}
									},
								},
								{
									fieldname: "payment_account",
									label: __("Payment Account (Cash/Bank)"),
									fieldtype: "Link",
									options: "Account",
									get_query: function () {
										return {
											filters: { company: frm.doc.company, account_type: ["in", ["Cash", "Bank"]], is_group: 0 },
										};
									},
									reqd: 1,
									default: frm.doc.payment_account,
								},
								{
									fieldname: "posting_date",
									label: __("Posting Date"),
									fieldtype: "Date",
									default: frm.doc.issue_date || frappe.datetime.get_today(),
									reqd: 1,
								},
								{
									fieldtype: "Section Break",
									label: __("Cheque / Reference Details"),
									collapsible: 1,
								},
								{
									fieldname: "reference_no",
									label: __("Cheque / Reference No"),
									fieldtype: "Data",
								},
								{
									fieldname: "reference_date",
									label: __("Cheque / Reference Date"),
									fieldtype: "Date",
								},
								{
									fieldtype: "Section Break",
									label: __("Bank Charges / Deductions"),
									collapsible: 1,
								},
								{
									fieldname: "bank_charges_amount",
									label: __("Bank Charges / Fee Amount"),
									fieldtype: "Currency",
								},
								{
									fieldname: "bank_charges_account",
									label: __("Bank Charges Account"),
									fieldtype: "Link",
									options: "Account",
									get_query: function () {
										return {
											filters: { company: frm.doc.company, is_group: 0 },
										};
									},
								},
								{
									fieldname: "bank_charges_cost_center",
									label: __("Cost Center"),
									fieldtype: "Link",
									options: "Cost Center",
									get_query: function () {
										return {
											filters: { company: frm.doc.company, is_group: 0 },
										};
									},
								},
							],
							primary_action_label: __("Issue Payment"),
							primary_action(values) {
								if (flt(values.bank_charges_amount) > 0 && !values.bank_charges_account) {
									frappe.msgprint(__("Bank Charges Account is required when bank charges amount is set."));
									return;
								}
								d.hide();
								frm.call("fund_custody", {
									payment_account: values.payment_account,
									posting_date: values.posting_date,
									mode_of_payment: values.mode_of_payment,
									reference_no: values.reference_no,
									reference_date: values.reference_date,
									bank_charges_account: values.bank_charges_account,
									bank_charges_amount: values.bank_charges_amount,
									bank_charges_cost_center: values.bank_charges_cost_center,
								}).then(() => frm.reload_doc());
							},
						});
						d.show();
					}
				).addClass("btn-primary");
			}

			// 2. Standard Create actions on active/funded custody
			if (["Issued", "Active", "Partially Settled"].includes(frm.doc.status)) {
				frm.add_custom_button(
					__("Settlement"),
					function () {
						frappe.model.with_doctype("Custody Settlement", function () {
							const new_doc = frappe.model.get_new_doc("Custody Settlement");
							new_doc.company = frm.doc.company;
							new_doc.custody = frm.doc.name;
							new_doc.posting_date = frappe.datetime.get_today();
							frappe.set_route("Form", "Custody Settlement", new_doc.name);
						});
					},
					__("Create")
				);

				frm.add_custom_button(
					__("Return Cash"),
					function () {
						frappe.model.with_doctype("Custody Return", function () {
							const new_doc = frappe.model.get_new_doc("Custody Return");
							new_doc.company = frm.doc.company;
							new_doc.custody = frm.doc.name;
							new_doc.employee = frm.doc.employee;
							new_doc.custody_type = frm.doc.custody_type;
							new_doc.currency = frm.doc.currency;
							new_doc.return_date = frappe.datetime.get_today();
							new_doc.amount = flt(frm.doc.balance);
							frappe.set_route("Form", "Custody Return", new_doc.name);
						});
					},
					__("Create")
				);

				frm.add_custom_button(
					__("Transfer Balance"),
					function () {
						frappe.model.with_doctype("Custody Transfer", function () {
							const new_doc = frappe.model.get_new_doc("Custody Transfer");
							new_doc.company = frm.doc.company;
							new_doc.source_custody = frm.doc.name;
							new_doc.posting_date = frappe.datetime.get_today();
							new_doc.amount = flt(frm.doc.balance);
							frappe.set_route("Form", "Custody Transfer", new_doc.name);
						});
					},
					__("Create")
				);

				if (frm.doc.custody_type === "Permanent") {
					frm.add_custom_button(
						__("Replenishment"),
						function () {
							frappe.model.with_doctype("Custody Replenishment", function () {
								const new_doc = frappe.model.get_new_doc("Custody Replenishment");
								new_doc.company = frm.doc.company;
								new_doc.custody = frm.doc.name;
								new_doc.employee = frm.doc.employee;
								new_doc.custody_type = frm.doc.custody_type;
								new_doc.currency = frm.doc.currency;
								new_doc.replenishment_date = frappe.datetime.get_today();
								frappe.set_route("Form", "Custody Replenishment", new_doc.name);
							});
						},
						__("Create")
					);
				}

				if (flt(frm.doc.total_personal) > 0) {
					frm.add_custom_button(
						__("Reimbursement"),
						function () {
							frappe.model.with_doctype("Custody Reimbursement", function () {
								const new_doc = frappe.model.get_new_doc("Custody Reimbursement");
								new_doc.company = frm.doc.company;
								new_doc.custody = frm.doc.name;
								new_doc.employee = frm.doc.employee;
								new_doc.custody_type = frm.doc.custody_type;
								new_doc.currency = frm.doc.currency;
								new_doc.reimbursement_date = frappe.datetime.get_today();
								frappe.set_route("Form", "Custody Reimbursement", new_doc.name);
							});
						},
						__("Create")
					);
				}
			}

			// 3. Close action when balance is zero
			if (!["Closed", "Cancelled", "Awaiting Funding"].includes(frm.doc.status) && can_close) {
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

			// 4. Ledger view action
			if (can_fund) {
				frm.add_custom_button(
					__("View Custody Ledger"),
					function () {
						frappe.set_route("query-report", "Custody Ledger", {
							company: frm.doc.company,
							custody: frm.doc.name,
						});
					},
					__("Actions")
				);
			}
		}

		if (!frm.is_new() && frm.doc.docstatus === 2 && can_close) {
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
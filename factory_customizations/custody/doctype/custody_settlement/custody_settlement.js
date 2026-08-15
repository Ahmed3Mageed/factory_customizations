frappe.ui.form.on("Custody Settlement", {
	custody: function (frm) {
		if (frm.doc.custody) {
			frappe.db.get_doc("Custody", frm.doc.custody).then((custody) => {
				if (custody.docstatus !== 1) {
					frappe.msgprint(__("Selected Custody is not submitted yet."));
					frm.set_value("custody", null);
					return;
				}
				frm.set_value("employee", custody.employee);
				frm.set_value("employee_name", custody.employee_name);
				frm.set_value("company", custody.company);
				frm.set_value("department", custody.department);
				frm.set_value("custody_type", custody.custody_type);
				frm.set_value("custody_account", custody.custody_account);
				frm.set_value("currency", custody.currency);
				frm.set_value("balance_before", custody.balance);
			});
		}
	},

	refresh: function (frm) {
		if (frm.is_new()) {
			frm.set_value("posting_date", frappe.datetime.get_today());
		}
		frm.trigger("recalculate");
		// Hide the Multi-Custody Funding section when the feature is disabled.
		frappe.db.get_single_value("Custody Settings", "allow_multi_custody_settlement").then((enabled) => {
			frm.toggle_display("multi_custody_section", !!enabled);
			frm.toggle_display("funding_allocations", !!enabled);
		});

		if (frm.doc.docstatus === 1) {
			const can_view_ledger = frappe.user.has_role(["Accounts User", "Accounts Manager", "System Manager"]) || frappe.session.user === "Administrator";
			if (can_view_ledger) {
				frm.add_custom_button(
					__("View Accounting Entries"),
					function () {
						frappe.set_route("query-report", "General Ledger", {
							voucher_no: frm.doc.name,
							company: frm.doc.company,
						});
					},
					__("Actions")
				);
			}
		}
	},

	recalculate: function (frm) {
		if (!frm.doc.items) return;
		let total_debit = 0;
		let total_personal = 0;
		frm.doc.items.forEach((row) => {
			total_debit += flt(row.debit);
			total_personal += flt(row.personal_amount);
		});
		frm.set_value("total_debit", flt(total_debit, precision("total_debit")));
		frm.set_value("total_personal", flt(total_personal, precision("total_personal")));
		frm.set_value(
			"custody_consumed",
			flt(total_debit - total_personal, precision("custody_consumed"))
		);
		frm.set_value(
			"total_settled",
			flt(total_debit, precision("total_settled"))
		);
		frm.set_value(
			"balance_after",
			flt(
				frm.doc.balance_before - (total_debit - total_personal),
				precision("balance_after")
			)
		);
	},
});

frappe.ui.form.on("Custody Settlement Item", {
	items_add: function (frm) {
		frm.trigger("recalculate");
	},
	items_remove: function (frm) {
		frm.trigger("recalculate");
	},
	reference_doctype: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		row.reference_outstanding = null;
		if (row.reference_doctype && row.reference_name) {
			frm.call("get_reference_outstanding", {
				reference_doctype: row.reference_doctype,
				reference_name: row.reference_name,
			}).then((r) => {
				frappe.model.set_value(cdt, cdn, "reference_outstanding", r.message);
			});
		}
	},
	reference_name: function (frm, cdt, cdn) {
		frm.trigger("reference_doctype", cdt, cdn);
	},
	debit: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (flt(row.personal_amount) > flt(row.debit)) {
			frappe.msgprint(__("Row {0}: Personal amount cannot exceed the debit amount.", [row.idx]));
			frappe.model.set_value(cdt, cdn, "personal_amount", row.debit);
		}
		frm.trigger("recalculate");
	},
	personal_amount: function (frm, cdt, cdn) {
		let row = locals[cdt][cdn];
		if (flt(row.personal_amount) > flt(row.debit)) {
			frappe.msgprint(__("Row {0}: Personal amount cannot exceed the debit amount.", [row.idx]));
			frappe.model.set_value(cdt, cdn, "personal_amount", row.debit);
		}
		frm.trigger("recalculate");
	},
});

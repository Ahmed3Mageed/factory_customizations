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
	},
});

// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.query_reports["Reimbursement Outstanding"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
			reqd: 1,
		},
		{
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
		},
		{
			fieldname: "custody",
			label: __("Custody"),
			fieldtype: "Link",
			options: "Custody",
		},
	],
};

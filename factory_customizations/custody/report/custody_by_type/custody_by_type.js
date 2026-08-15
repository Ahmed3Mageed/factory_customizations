// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.query_reports["Custody by Type"] = {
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
			fieldname: "custody_type",
			label: __("Custody Type"),
			fieldtype: "Select",
			options: "\nTemporary\nPermanent",
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: "\nIssued\nPartially Settled\nSettled\nActive\nClosed",
		},
	],
};

// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.query_reports["Custody Balance"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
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

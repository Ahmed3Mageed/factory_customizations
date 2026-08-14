// Copyright (c) 2026, Factory Customizations Team and contributors
// For license information, please see license.txt

frappe.query_reports["Custody Aging"] = {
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
			fieldname: "custody_type",
			label: __("Custody Type"),
			fieldtype: "Select",
			options: "\nTemporary\nPermanent",
		},
		{
			fieldname: "as_on_date",
			label: __("As on Date"),
			fieldtype: "Date",
			default: frappe.datetime.get_today(),
			reqd: 1,
		},
	],
};

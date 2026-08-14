# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt

from factory_customizations.accounting.custody_accounting import (
	get_total_personal_submitted,
	get_total_reimbursed_submitted,
)


def execute(filters=None):
	filters = filters or {}
	columns = get_columns()
	data = get_data(filters)
	return columns, data


def get_columns():
	return [
		{"fieldname": "custody", "label": _("Custody"), "fieldtype": "Link", "options": "Custody", "width": 140},
		{"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 120},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 140},
		{"fieldname": "company", "label": _("Company"), "fieldtype": "Link", "options": "Company", "width": 120},
		{"fieldname": "employee_payable_account", "label": _("Employee Payable Account"), "fieldtype": "Link", "options": "Account", "width": 180},
		{"fieldname": "total_personal", "label": _("Total Personal Funded"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "total_reimbursed", "label": _("Total Reimbursed"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "outstanding_reimbursement", "label": _("Outstanding Reimbursement Due"), "fieldtype": "Currency", "width": 160},
	]


def get_data(filters):
	if not filters.get("company"):
		frappe.throw(_("Company filter is mandatory."))

	conditions = ["c.docstatus = 1"]
	query_params = {"company": filters["company"]}
	conditions.append("c.company = %(company)s")

	if filters.get("employee"):
		conditions.append("c.employee = %(employee)s")
		query_params["employee"] = filters["employee"]

	if filters.get("custody"):
		conditions.append("c.name = %(custody)s")
		query_params["custody"] = filters["custody"]

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name as custody, c.employee, c.employee_name, c.company, c.employee_payable_account
		from `tabCustody` c
		where {cond_str}
		order by c.employee asc, c.creation desc
		""",
		query_params,
		as_dict=True,
	)

	data = []
	for c in custodies:
		personal = flt(get_total_personal_submitted(c.custody))
		if personal <= 0:
			continue

		reimbursed = flt(get_total_reimbursed_submitted(c.custody))
		due = max(0.0, personal - reimbursed)

		if due > 0:
			row = {
				"custody": c.custody,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"company": c.company,
				"employee_payable_account": c.employee_payable_account,
				"total_personal": personal,
				"total_reimbursed": reimbursed,
				"outstanding_reimbursement": due,
			}
			data.append(row)

	return data

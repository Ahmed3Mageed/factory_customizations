# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, getdate

from factory_customizations.accounting.custody_accounting import (
	get_current_balance,
	get_custody_totals,
	get_funded_amount,
	get_submitted_replenished_amount,
	get_total_reimbursed_submitted,
	get_total_returned_amount,
)


def execute(filters=None):
	filters = filters or {}
	if not filters.get("company"):
		frappe.throw(_("Company filter is mandatory."))

	columns = get_columns()
	data = get_data(filters)
	return columns, data


def get_columns():
	return [
		{"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 120},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 150},
		{"fieldname": "total_custodies", "label": _("Total Custodies"), "fieldtype": "Int", "width": 110},
		{"fieldname": "active_custodies", "label": _("Active Custodies"), "fieldtype": "Int", "width": 110},
		{"fieldname": "total_funded", "label": _("Total Funded"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_replenished", "label": _("Total Replenished"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_settled", "label": _("Total Settled"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_returned", "label": _("Total Returned"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "current_balance", "label": _("Outstanding Balance"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "total_personal", "label": _("Personal Funded"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_reimbursed", "label": _("Reimbursed"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "reimbursement_due", "label": _("Reimbursement Due"), "fieldtype": "Currency", "width": 130},
	]


def get_data(filters):
	conditions = ["c.docstatus = 1", "c.company = %(company)s"]
	query_params = {"company": filters["company"]}

	if filters.get("employee"):
		conditions.append("c.employee = %(employee)s")
		query_params["employee"] = filters["employee"]

	from_date = getdate(filters.get("from_date")) if filters.get("from_date") else None
	to_date = getdate(filters.get("to_date")) if filters.get("to_date") else None
	if from_date:
		conditions.append("c.issue_date >= %(from_date)s")
		query_params["from_date"] = from_date
	if to_date:
		conditions.append("c.issue_date <= %(to_date)s")
		query_params["to_date"] = to_date

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name as custody, c.employee, c.employee_name, c.status
		from `tabCustody` c
		where {cond_str}
		order by c.employee asc, c.creation desc
		""",
		query_params,
		as_dict=True,
	)

	employees_map = {}
	for c in custodies:
		emp = c.employee
		if emp not in employees_map:
			employees_map[emp] = {
				"employee": emp,
				"employee_name": c.employee_name,
				"total_custodies": 0,
				"active_custodies": 0,
				"total_funded": 0.0,
				"total_replenished": 0.0,
				"total_settled": 0.0,
				"total_returned": 0.0,
				"current_balance": 0.0,
				"total_personal": 0.0,
				"total_reimbursed": 0.0,
				"reimbursement_due": 0.0,
			}

		rec = employees_map[emp]
		rec["total_custodies"] += 1
		if c.status in ("Issued", "Active", "Partially Settled"):
			rec["active_custodies"] += 1

		totals = get_custody_totals(c.custody)
		rec["total_funded"] += flt(get_funded_amount(c.custody))
		rec["total_replenished"] += flt(get_submitted_replenished_amount(c.custody))
		rec["total_settled"] += flt(totals.custody_consumed)
		rec["total_returned"] += flt(get_total_returned_amount(c.custody))
		rec["current_balance"] += flt(get_current_balance(c.custody))
		rec["total_personal"] += flt(totals.total_personal)
		rec["total_reimbursed"] += flt(get_total_reimbursed_submitted(c.custody))

	data = list(employees_map.values())
	for row in data:
		row["reimbursement_due"] = max(0.0, row["total_personal"] - row["total_reimbursed"])

	return data

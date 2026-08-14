# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt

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
	columns = get_columns()
	data = get_data(filters)
	return columns, data


def get_columns():
	return [
		{"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 120},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 140},
		{"fieldname": "custody", "label": _("Custody"), "fieldtype": "Link", "options": "Custody", "width": 140},
		{"fieldname": "custody_type", "label": _("Custody Type"), "fieldtype": "Data", "width": 100},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 110},
		{"fieldname": "issue_date", "label": _("Issue Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "funded_amount", "label": _("Funded"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "replenished_amount", "label": _("Replenished"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "settled_custody", "label": _("Settled"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "returned_amount", "label": _("Returned"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "balance", "label": _("Custody Balance"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_personal", "label": _("Personal Funded"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_reimbursed", "label": _("Reimbursed"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "reimbursement_due", "label": _("Reimbursement Due"), "fieldtype": "Currency", "width": 130},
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

	if filters.get("status"):
		conditions.append("c.status = %(status)s")
		query_params["status"] = filters["status"]

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name as custody, c.employee, c.employee_name, c.custody_type, c.status,
		       c.issue_date, c.amount, c.company
		from `tabCustody` c
		where {cond_str}
		order by c.employee asc, c.creation desc
		""",
		query_params,
		as_dict=True,
	)

	data = []
	for c in custodies:
		totals = get_custody_totals(c.custody)
		funded = flt(get_funded_amount(c.custody))
		replenished = flt(get_submitted_replenished_amount(c.custody))
		settled = flt(totals.custody_consumed)
		returned = flt(get_total_returned_amount(c.custody))
		balance = flt(get_current_balance(c.custody))
		personal = flt(totals.total_personal)
		reimbursed = flt(get_total_reimbursed_submitted(c.custody))
		due = max(0.0, personal - reimbursed)

		row = {
			"employee": c.employee,
			"employee_name": c.employee_name,
			"custody": c.custody,
			"custody_type": c.custody_type,
			"status": c.status,
			"issue_date": c.issue_date,
			"funded_amount": funded,
			"replenished_amount": replenished,
			"settled_custody": settled,
			"returned_amount": returned,
			"balance": balance,
			"total_personal": personal,
			"total_reimbursed": reimbursed,
			"reimbursement_due": due,
		}
		data.append(row)

	return data

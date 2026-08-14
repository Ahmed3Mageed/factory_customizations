# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import date_diff, flt, getdate

from factory_customizations.accounting.custody_accounting import get_current_balance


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
		{"fieldname": "custody_type", "label": _("Custody Type"), "fieldtype": "Data", "width": 100},
		{"fieldname": "status", "label": _("Status"), "fieldtype": "Data", "width": 110},
		{"fieldname": "issue_date", "label": _("Issue Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "expected_return_date", "label": _("Expected Return"), "fieldtype": "Date", "width": 110},
		{"fieldname": "days_outstanding", "label": _("Age (Days)"), "fieldtype": "Int", "width": 90},
		{"fieldname": "current_balance", "label": _("Current Balance"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "range_0_30", "label": _("0-30 Days"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "range_31_60", "label": _("31-60 Days"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "range_61_90", "label": _("61-90 Days"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "range_90_above", "label": _("90+ Days"), "fieldtype": "Currency", "width": 110},
		{"fieldname": "overdue_status", "label": _("Overdue Status"), "fieldtype": "Data", "width": 130},
	]


def get_data(filters):
	if not filters.get("company"):
		frappe.throw(_("Company filter is mandatory."))

	conditions = ["c.docstatus = 1", "c.status not in ('Closed', 'Cancelled')"]
	query_params = {"company": filters["company"]}
	conditions.append("c.company = %(company)s")

	if filters.get("employee"):
		conditions.append("c.employee = %(employee)s")
		query_params["employee"] = filters["employee"]

	if filters.get("custody_type"):
		conditions.append("c.custody_type = %(custody_type)s")
		query_params["custody_type"] = filters["custody_type"]

	as_on = getdate(filters.get("as_on_date") or frappe.utils.today())

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name as custody, c.employee, c.employee_name, c.custody_type, c.status,
		       c.issue_date, c.expected_return_date, c.company
		from `tabCustody` c
		where {cond_str}
		order by c.issue_date asc, c.creation asc
		""",
		query_params,
		as_dict=True,
	)

	data = []
	for c in custodies:
		balance = flt(get_current_balance(c.custody))
		if balance <= 0:
			continue

		issue = getdate(c.issue_date or as_on)
		age_days = max(0, date_diff(as_on, issue))

		# Aging buckets
		r0_30 = balance if age_days <= 30 else 0.0
		r31_60 = balance if 31 <= age_days <= 60 else 0.0
		r61_90 = balance if 61 <= age_days <= 90 else 0.0
		r90_plus = balance if age_days > 90 else 0.0

		# Overdue status based on expected return date
		overdue_status = _("Current")
		if c.expected_return_date:
			expected = getdate(c.expected_return_date)
			overdue_days = date_diff(as_on, expected)
			if overdue_days > 0:
				overdue_status = _("Overdue by {0}d").format(overdue_days)

		row = {
			"custody": c.custody,
			"employee": c.employee,
			"employee_name": c.employee_name,
			"custody_type": c.custody_type,
			"status": c.status,
			"issue_date": c.issue_date,
			"expected_return_date": c.expected_return_date,
			"days_outstanding": age_days,
			"current_balance": balance,
			"range_0_30": r0_30,
			"range_31_60": r31_60,
			"range_61_90": r61_90,
			"range_90_above": r90_plus,
			"overdue_status": overdue_status,
		}
		data.append(row)

	return data

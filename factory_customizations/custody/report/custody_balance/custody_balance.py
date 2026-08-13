# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe

from factory_customizations.accounting.custody_accounting import (
	get_current_balance,
	get_custody_totals,
	get_submitted_replenished_amount,
	get_total_returned_amount,
)


def execute(filters=None):
	filters = filters or {}
	columns = get_columns()
	data = get_data(filters)
	chart = get_chart(data)
	return columns, data, None, chart


def get_columns():
	return [
		{"fieldname": "name", "label": "Custody", "fieldtype": "Link", "options": "Custody", "width": 140},
		{"fieldname": "employee", "label": "Employee", "fieldtype": "Link", "options": "Employee", "width": 120},
		{"fieldname": "employee_name", "label": "Employee Name", "fieldtype": "Data", "width": 150},
		{"fieldname": "company", "label": "Company", "fieldtype": "Link", "options": "Company", "width": 120},
		{"fieldname": "custody_type", "label": "Custody Type", "fieldtype": "Data", "width": 100},
		{"fieldname": "status", "label": "Status", "fieldtype": "Data", "width": 120},
		{"fieldname": "amount", "label": "Issued Amount", "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_replenished", "label": "Replenished", "fieldtype": "Currency", "width": 110},
		{"fieldname": "total_settled", "label": "Settled (Custody)", "fieldtype": "Currency", "width": 120},
		{"fieldname": "total_personal", "label": "Employee Personal", "fieldtype": "Currency", "width": 130},
		{"fieldname": "total_returned", "label": "Returned", "fieldtype": "Currency", "width": 110},
		{"fieldname": "balance", "label": "Current Balance", "fieldtype": "Currency", "width": 120},
	]


def get_data(filters):
	conditions = "docstatus = 1"
	if filters.get("company"):
		conditions += " and company = %(company)s"
	if filters.get("custody_type"):
		conditions += " and custody_type = %(custody_type)s"
	if filters.get("status"):
		conditions += " and status = %(status)s"

	custodies = frappe.db.sql(
		f"""select name, employee, employee_name, company, custody_type, status, currency, amount
		from `tabCustody` where {conditions} order by creation desc, name desc""",
		filters,
		as_dict=True,
	)

	data = []
	for c in custodies:
		totals = get_custody_totals(c.name)
		c.total_replenished = get_submitted_replenished_amount(c.name)
		c.total_settled = totals.custody_consumed
		c.total_personal = totals.total_personal
		c.total_returned = get_total_returned_amount(c.name)
		c.balance = get_current_balance(c.name)
		data.append(c)

	return data


def get_chart(data):
	if not data:
		return None
	return {
		"data": {
			"labels": [d.name for d in data],
			"datasets": [
				{
					"name": "Issued + Replenished",
					"values": [d.amount + d.total_replenished for d in data],
				},
				{
					"name": "Current Balance",
					"values": [d.balance for d in data],
				},
			],
		},
		"type": "bar",
		"height": 250,
	}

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
	get_total_returned_amount,
)


def execute(filters=None):
	filters = filters or {}
	if not filters.get("company"):
		frappe.throw(_("Company filter is mandatory."))

	columns = get_columns()
	data = get_data(filters)
	chart = get_chart(data)
	return columns, data, None, chart


def get_columns():
	return [
		{"fieldname": "custody_type", "label": _("Custody Type"), "fieldtype": "Data", "width": 140},
		{"fieldname": "total_custodies", "label": _("Total Count"), "fieldtype": "Int", "width": 110},
		{"fieldname": "active_custodies", "label": _("Active Count"), "fieldtype": "Int", "width": 110},
		{"fieldname": "total_funded", "label": _("Total Funded"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "total_replenished", "label": _("Total Replenished"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "total_settled", "label": _("Total Settled"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "total_returned", "label": _("Total Returned"), "fieldtype": "Currency", "width": 130},
		{"fieldname": "current_balance", "label": _("Current Balance"), "fieldtype": "Currency", "width": 140},
	]


def get_data(filters):
	conditions = ["c.docstatus = 1", "c.company = %(company)s"]
	query_params = {"company": filters["company"]}

	if filters.get("custody_type"):
		conditions.append("c.custody_type = %(custody_type)s")
		query_params["custody_type"] = filters["custody_type"]

	if filters.get("status"):
		conditions.append("c.status = %(status)s")
		query_params["status"] = filters["status"]

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name as custody, c.custody_type, c.status
		from `tabCustody` c
		where {cond_str}
		order by c.custody_type asc, c.creation desc
		""",
		query_params,
		as_dict=True,
	)

	type_map = {}
	for c in custodies:
		k = c.custody_type or _("Unspecified")
		if k not in type_map:
			type_map[k] = {
				"custody_type": k,
				"total_custodies": 0,
				"active_custodies": 0,
				"total_funded": 0.0,
				"total_replenished": 0.0,
				"total_settled": 0.0,
				"total_returned": 0.0,
				"current_balance": 0.0,
			}

		rec = type_map[k]
		rec["total_custodies"] += 1
		if c.status in ("Issued", "Active", "Partially Settled"):
			rec["active_custodies"] += 1

		totals = get_custody_totals(c.custody)
		rec["total_funded"] += flt(get_funded_amount(c.custody))
		rec["total_replenished"] += flt(get_submitted_replenished_amount(c.custody))
		rec["total_settled"] += flt(totals.custody_consumed)
		rec["total_returned"] += flt(get_total_returned_amount(c.custody))
		rec["current_balance"] += flt(get_current_balance(c.custody))

	return list(type_map.values())


def get_chart(data):
	if not data:
		return None
	return {
		"data": {
			"labels": [d["custody_type"] for d in data],
			"datasets": [
				{
					"name": _("Issued + Replenished"),
					"values": [d["total_funded"] + d["total_replenished"] for d in data],
				},
				{
					"name": _("Current Balance"),
					"values": [d["current_balance"] for d in data],
				},
			],
		},
		"type": "bar",
		"height": 250,
	}

# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, getdate


def execute(filters=None):
	filters = filters or {}
	columns = get_columns()
	data = get_data(filters)
	return columns, data


def get_columns():
	return [
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date", "width": 110},
		{"fieldname": "custody", "label": _("Custody"), "fieldtype": "Link", "options": "Custody", "width": 140},
		{"fieldname": "employee", "label": _("Employee"), "fieldtype": "Link", "options": "Employee", "width": 120},
		{"fieldname": "employee_name", "label": _("Employee Name"), "fieldtype": "Data", "width": 140},
		{"fieldname": "voucher_type", "label": _("Voucher Type"), "fieldtype": "Data", "width": 150},
		{"fieldname": "voucher_no", "label": _("Voucher No"), "fieldtype": "Dynamic Link", "options": "voucher_type", "width": 160},
		{"fieldname": "debit", "label": _("Debit (In)"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "credit", "label": _("Credit (Out)"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "balance", "label": _("Balance"), "fieldtype": "Currency", "width": 120},
		{"fieldname": "remarks", "label": _("Remarks"), "fieldtype": "Data", "width": 220},
	]


def get_data(filters):
	if not filters.get("company"):
		frappe.throw(_("Company filter is mandatory."))

	conditions = ["c.docstatus = 1"]
	query_params = {"company": filters["company"]}
	conditions.append("c.company = %(company)s")

	if filters.get("custody"):
		conditions.append("c.name = %(custody)s")
		query_params["custody"] = filters["custody"]

	if filters.get("employee"):
		conditions.append("c.employee = %(employee)s")
		query_params["employee"] = filters["employee"]

	cond_str = " and ".join(conditions)

	custodies = frappe.db.sql(
		f"""
		select c.name, c.employee, c.employee_name, c.company, c.currency, c.issue_date, c.amount,
		       c.funding_payment_entry, c.creation
		from `tabCustody` c
		where {cond_str}
		order by c.creation asc, c.name asc
		""",
		query_params,
		as_dict=True,
	)

	if not custodies:
		return []

	from_date = getdate(filters.get("from_date")) if filters.get("from_date") else None
	to_date = getdate(filters.get("to_date")) if filters.get("to_date") else None

	data = []

	for c in custodies:
		entries = []

		# 1. Funding entry
		if c.funding_payment_entry and frappe.db.get_value("Payment Entry", c.funding_payment_entry, "docstatus") == 1:
			pe_date = frappe.db.get_value("Payment Entry", c.funding_payment_entry, "posting_date")
			entries.append({
				"posting_date": pe_date or c.issue_date,
				"custody": c.name,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"voucher_type": "Payment Entry",
				"voucher_no": c.funding_payment_entry,
				"debit": flt(c.amount),
				"credit": 0.0,
				"remarks": _("Initial Funding"),
				"creation": c.creation,
			})

		# 2. Replenishments
		replenishments = frappe.db.sql(
			"""
			select name, replenishment_date as posting_date, amount, remarks, creation
			from `tabCustody Replenishment`
			where custody = %s and docstatus = 1
			order by replenishment_date asc, creation asc
			""",
			c.name,
			as_dict=True,
		)
		for r in replenishments:
			entries.append({
				"posting_date": r.posting_date,
				"custody": c.name,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"voucher_type": "Custody Replenishment",
				"voucher_no": r.name,
				"debit": flt(r.amount),
				"credit": 0.0,
				"remarks": r.remarks or _("Replenishment"),
				"creation": r.creation,
			})

		# 3. Settlements (primary & allocations)
		# A. Single-custody settlements (primary, no allocation table)
		single_settlements = frappe.db.sql(
			"""
			select s.name, s.posting_date, s.custody_consumed, s.remarks, s.creation
			from `tabCustody Settlement` s
			where s.custody = %s and s.docstatus = 1
			  and not exists (
			      select 1 from `tabCustody Settlement Funding Allocation` a
			      where a.parent = s.name
			  )
			order by s.posting_date asc, s.creation asc
			""",
			c.name,
			as_dict=True,
		)
		for s in single_settlements:
			if flt(s.custody_consumed) > 0:
				entries.append({
					"posting_date": s.posting_date,
					"custody": c.name,
					"employee": c.employee,
					"employee_name": c.employee_name,
					"voucher_type": "Custody Settlement",
					"voucher_no": s.name,
					"debit": 0.0,
					"credit": flt(s.custody_consumed),
					"remarks": s.remarks or _("Settlement"),
					"creation": s.creation,
				})

		# B. Multi-custody allocations pointing at this custody
		multi_allocations = frappe.db.sql(
			"""
			select s.name, s.posting_date, a.amount, s.remarks, s.creation
			from `tabCustody Settlement Funding Allocation` a
			inner join `tabCustody Settlement` s on s.name = a.parent
			where a.custody = %s and s.docstatus = 1
			order by s.posting_date asc, s.creation asc
			""",
			c.name,
			as_dict=True,
		)
		for m in multi_allocations:
			if flt(m.amount) > 0:
				entries.append({
					"posting_date": m.posting_date,
					"custody": c.name,
					"employee": c.employee,
					"employee_name": c.employee_name,
					"voucher_type": "Custody Settlement",
					"voucher_no": m.name,
					"debit": 0.0,
					"credit": flt(m.amount),
					"remarks": m.remarks or _("Multi-Custody Settlement Allocation"),
					"creation": m.creation,
				})

		# 4. Returns
		returns = frappe.db.sql(
			"""
			select name, return_date as posting_date, amount, remarks, creation
			from `tabCustody Return`
			where custody = %s and docstatus = 1
			order by return_date asc, creation asc
			""",
			c.name,
			as_dict=True,
		)
		for ret in returns:
			entries.append({
				"posting_date": ret.posting_date,
				"custody": c.name,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"voucher_type": "Custody Return",
				"voucher_no": ret.name,
				"debit": 0.0,
				"credit": flt(ret.amount),
				"remarks": ret.remarks or _("Cash Return"),
				"creation": ret.creation,
			})

		# 5. Transfers In (Destination)
		transfers_in = frappe.db.sql(
			"""
			select name, posting_date, amount, remarks, creation, source_custody
			from `tabCustody Transfer`
			where destination_custody = %s and docstatus = 1
			order by posting_date asc, creation asc
			""",
			c.name,
			as_dict=True,
		)
		for ti in transfers_in:
			entries.append({
				"posting_date": ti.posting_date,
				"custody": c.name,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"voucher_type": "Custody Transfer",
				"voucher_no": ti.name,
				"debit": flt(ti.amount),
				"credit": 0.0,
				"remarks": ti.remarks or _("Transfer from {0}").format(ti.source_custody),
				"creation": ti.creation,
			})

		# 6. Transfers Out (Source)
		transfers_out = frappe.db.sql(
			"""
			select name, posting_date, amount, remarks, creation, destination_custody
			from `tabCustody Transfer`
			where source_custody = %s and docstatus = 1
			order by posting_date asc, creation asc
			""",
			c.name,
			as_dict=True,
		)
		for to in transfers_out:
			entries.append({
				"posting_date": to.posting_date,
				"custody": c.name,
				"employee": c.employee,
				"employee_name": c.employee_name,
				"voucher_type": "Custody Transfer",
				"voucher_no": to.name,
				"debit": 0.0,
				"credit": flt(to.amount),
				"remarks": to.remarks or _("Transfer to {0}").format(to.destination_custody),
				"creation": to.creation,
			})

		# Sort entries chronologically
		entries.sort(key=lambda x: (getdate(x["posting_date"]), x["creation"]))

		# Compute running balance
		running_balance = 0.0
		for e in entries:
			running_balance += flt(e["debit"]) - flt(e["credit"])
			e["balance"] = running_balance

			# Apply date filters
			entry_date = getdate(e["posting_date"])
			if from_date and entry_date < from_date:
				continue
			if to_date and entry_date > to_date:
				continue
			data.append(e)

	return data

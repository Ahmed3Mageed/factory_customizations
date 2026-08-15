# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe


def get_employee_dashboard_data(data=None):
	data = data or frappe._dict()
	if not getattr(data, "transactions", None):
		data.transactions = []

	data.transactions.append({
		"label": "Custody",
		"items": ["Custody Request", "Custody"],
	})
	return data


def get_purchase_invoice_dashboard_data(data=None):
	data = data or frappe._dict()
	if not getattr(data, "transactions", None):
		data.transactions = []
	if not getattr(data, "internal_links", None):
		data.internal_links = {}

	data.internal_links["Custody Settlement"] = ["items", "reference_name"]
	data.transactions.append({
		"label": "Custody Settlement",
		"items": ["Custody Settlement"],
	})
	return data


def get_payment_entry_dashboard_data(data=None):
	data = data or frappe._dict()
	if not getattr(data, "transactions", None):
		data.transactions = []
	if not getattr(data, "non_standard_fieldnames", None):
		data.non_standard_fieldnames = {}

	data.non_standard_fieldnames["Custody"] = "funding_payment_entry"
	data.non_standard_fieldnames["Custody Replenishment"] = "payment_entry"
	data.non_standard_fieldnames["Custody Return"] = "payment_entry"
	data.non_standard_fieldnames["Custody Reimbursement"] = "payment_entry"

	data.transactions.append({
		"label": "Custody",
		"items": ["Custody", "Custody Replenishment", "Custody Return", "Custody Reimbursement"],
	})
	return data

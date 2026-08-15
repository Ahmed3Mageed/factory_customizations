# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class CustodySettings(Document):
	def on_update(self):
		# keep only one row per company
		seen = set()
		dupes = []
		for row in self.get("defaults") or []:
			if row.company in seen:
				dupes.append(row)
			seen.add(row.company)
		for row in dupes:
			self.remove(row)
		if dupes:
			frappe.msgprint(_("Duplicate Company rows were removed."), alert=True)
		frappe.clear_cache(doctype="Custody Settings")

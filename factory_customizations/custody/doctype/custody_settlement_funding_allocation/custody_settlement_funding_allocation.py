# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

# NOTE: This DocType is a child table owned by Custody Settlement. It records
# how a multi-custody settlement draws custody-funded amounts from each
# contributing Custody. All custodies must belong to the same employee and
# company as the settlement's primary custody (validated on the parent).

from frappe.model.document import Document


class CustodySettlementFundingAllocation(Document):
	pass

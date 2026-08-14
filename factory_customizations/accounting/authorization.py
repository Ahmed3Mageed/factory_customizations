# Copyright (c) 2026, Factory Customizations Team and contributors
# For license information, please see license.txt

"""Centralized custody action authorization (Phase 3.5).

One helper, ``require_custody_roles``, gates every approved financial action.
It is additive: standard DocType permission checks still run and are never
replaced - this guard only rejects users who would otherwise pass them but
lack the required custody role for the requested action.

Role matrix:

- ``Custody User``: draft/create operational documents only.
- ``Accounts User``: fund, replenish, return, reimburse, transfer.
- ``Accounts Manager``: everything above plus close, cancel, amend.
- ``System Manager``: administrative override (always allowed).
- ``Custody Approver``: request approval only (approve/reject).

A rejected authorization raises before any state change, so it always results
in zero mutation.
"""

import frappe
from frappe import _

# A user needs ONE of the listed roles for the action. System Manager is
# implied everywhere and checked separately (administrative override).
CUSTODY_ACTION_ROLES = {
	"fund": ("Accounts User", "Accounts Manager"),
	"replenish": ("Accounts User", "Accounts Manager"),
	"return": ("Accounts User", "Accounts Manager"),
	"reimburse": ("Accounts User", "Accounts Manager"),
	"transfer": ("Accounts User", "Accounts Manager"),
	"close": ("Accounts Manager",),
	"cancel": ("Accounts Manager",),
	"approve": ("Custody Approver", "Accounts Manager"),
}

CUSTODY_ACTION_LABELS = {
	"fund": _("fund a custody"),
	"replenish": _("submit a custody replenishment"),
	"return": _("submit a custody return"),
	"reimburse": _("submit a custody reimbursement"),
	"transfer": _("submit a custody transfer"),
	"close": _("close a custody"),
	"cancel": _("cancel a custody document"),
	"approve": _("approve/reject a custody request or transfer"),
}


def require_custody_roles(action, doc=None):
	"""Reject ``action`` unless the session user has an allowed role.

	Raises before any state change, so a rejected authorization causes zero
	mutation. ``doc`` (optional) is only used to build the error message.
	"""
	roles = set(frappe.get_roles())
	if "System Manager" in roles:
		return
	required = CUSTODY_ACTION_ROLES[action]
	if roles.intersection(required):
		return
	what = CUSTODY_ACTION_LABELS[action]
	who = ", ".join(required)
	if doc and doc.get("name"):
		msg = _("You do not have the required custody role to {0} {1} {2}. Required: {3}.").format(
			what, doc.doctype, frappe.bold(doc.name), frappe.bold(who)
		)
	else:
		msg = _("You do not have the required custody role to {0}. Required: {1}.").format(
			what, frappe.bold(who)
		)
	frappe.throw(msg, title=_("Permission Error"))


def before_cancel_custody_document(doc, method=None):
	"""doc_event: financial cancel requires Accounts Manager (or System Manager)."""
	require_custody_roles("cancel", doc)

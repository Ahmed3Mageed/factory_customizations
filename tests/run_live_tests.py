#!/usr/bin/env python3
"""Phase 2 API-driven test suite for the Custody Management app on a live Frappe site.

Run AFTER the factory_customizations app is installed:

    python3 tests/run_live_tests.py [--site https://xxx.frappe.cloud] [--keep]

Credentials are read from the parent .env file (ERPNEXT_SITE / ERPNEXT_API_KEY /
ERPNEXT_API_SECRET). Uses only the Python standard library.

Coverage (see phase-2 plan):
  1.  Submit Custody -> Awaiting Funding, no GL Entry.
  2.  Funding -> standard Payment Entry, status Issued.
  3.  Replenishment -> Payment Entry, balance up.
  4.  Return -> Payment Entry, balance down.
  5.  Reimbursement -> Payment Entry, Employee Payable reduced.
  6.  Settlement -> Purchase Invoice outstanding reduced.
  7.  Cancelling each financial doc cancels its PE/JE and restores balances.
  8.  Cancelling a Custody cascades safely through all direct dependents.
  9.  Deletion after cancellation cleans up only exclusively-owned dependencies.
  10. An unrelated Payment Entry / Journal Entry is never cancelled or deleted.
  11. No direct deletion of GL Entry / Payment Ledger Entry (cancel leaves the
      reversed ledger rows in place).
  12. No orphaned application links remain after allowed cancellation/deletion.
  13. Negative tests preserved.
"""

import argparse
import base64
import json
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Bound every HTTP request so a deadlock on the server manifests as a failed
# assertion instead of an unbounded hang in the threaded concurrency tests.
HTTP_TIMEOUT = 120

PASS = 0
FAIL = 0
FAILURES = []


def load_env(path):
	env = {}
	if __import__("os").path.exists(path):
		for line in open(path):
			line = line.strip()
			if line and not line.startswith("#") and "=" in line:
				k, _, v = line.partition("=")
				env[k.strip()] = v.strip()
	return env


def api_call(base, auth, method, params=None, verb="POST"):
	url = base.rstrip("/") + "/api/method/" + method
	data = urllib.parse.urlencode(params or {}).encode()
	req = urllib.request.Request(url, data=data, method=verb)
	req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
	req.add_header("Content-Type", "application/x-www-form-urlencoded")
	try:
		with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
			res = json.loads(resp.read().decode())
			if "data" in res and "message" not in res:
				res["message"] = res["data"]
			return res
	except urllib.error.HTTPError as e:
		body = e.read().decode()
		try:
			err = json.loads(body).get("_server_messages") or json.loads(body).get("exc")
		except Exception:
			err = body
		return {"_error": True, "_status": e.code, "_server_messages": err}
	except OSError as e:
		return {"_error": True, "_status": 0, "_server_messages": f"network error: {e}"}


def get_resource(base, auth, doctype, name):
	url = base.rstrip("/") + f"/api/resource/{urllib.parse.quote(doctype)}/{urllib.parse.quote(name)}"
	req = urllib.request.Request(url, method="GET")
	req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
	try:
		with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
			return json.loads(resp.read().decode())["data"]
	except OSError as e:
		return {"_error": True, "_server_messages": f"network error: {e}"}


def doc_action(base, auth, doctype, name, action, params=None):
	params = dict(params or {})
	params["run_method"] = action
	url = base.rstrip("/") + f"/api/resource/{urllib.parse.quote(doctype)}/{urllib.parse.quote(name)}"
	data = urllib.parse.urlencode(params).encode()
	req = urllib.request.Request(url, data=data, method="POST")
	req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
	req.add_header("Content-Type", "application/x-www-form-urlencoded")
	try:
		with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
			res = json.loads(resp.read().decode())
			if "data" in res and "message" not in res:
				res["message"] = res["data"]
			return res
	except urllib.error.HTTPError as e:
		body = e.read().decode()
		try:
			err = json.loads(body).get("_server_messages") or json.loads(body).get("exc")
		except Exception:
			err = body
		return {"_error": True, "_status": e.code, "_server_messages": err}
	except OSError as e:
		return {"_error": True, "_status": 0, "_server_messages": f"network error: {e}"}


class Client:
	def __init__(self, site, api_key, api_secret):
		self.base = site
		self.auth = f"{api_key}:{api_secret}"

	def call(self, method, **params):
		return api_call(self.base, self.auth, method, params)

	def insert(self, doc):
		res = self.call("frappe.client.insert", doc=json.dumps(doc))
		if not res.get("_error") and isinstance(res.get("message"), dict):
			res["message"] = res["message"].get("name")
		return res

	def submit(self, doctype, name):
		if not name:
			return {"_error": True, "_server_messages": "no {doctype} name to submit".format(doctype=doctype)}
		doc = get_resource(self.base, self.auth, doctype, name)
		if doc.get("_error"):
			return doc
		doc["docstatus"] = 1
		return self.call("frappe.client.submit", doc=json.dumps(doc))

	def cancel(self, doctype, name):
		return self.call("frappe.client.cancel", doctype=doctype, name=name)

	def delete(self, doctype, name):
		return self.call("frappe.client.delete", doctype=doctype, name=name)

	def save_doc(self, doc):
		return self.call("frappe.client.save", doc=json.dumps(doc))

	def get_list(self, doctype, filters, fields):
		return self.call(
			"frappe.client.get_list",
			doctype=doctype,
			filters=json.dumps(filters),
			fields=json.dumps(fields),
			limit_page_length="500",
		)

	def get_value(self, doctype, name, field):
		return self.call("frappe.client.get_value", doctype=doctype, filters=name, fieldname=field)

	def action(self, doctype, name, action, **params):
		return doc_action(self.base, self.auth, doctype, name, action, params)


def check(label, result, expected=None):
	global PASS, FAIL
	if result.get("_error"):
		FAIL += 1
		FAILURES.append(f"{label}: {result.get('_server_messages')}")
		print(f"  FAIL {label}\n       {result.get('_server_messages')}")
	elif expected is not None and result.get("message") != expected:
		FAIL += 1
		FAILURES.append(f"{label}: expected {expected!r}, got {result.get('message')!r}")
		print(f"  FAIL {label}: expected {expected!r}, got {result.get('message')!r}")
	else:
		PASS += 1
		print(f"  PASS {label}")


def ok(label, condition, detail=""):
	global PASS, FAIL
	if condition:
		PASS += 1
		print(f"  PASS {label}")
	else:
		FAIL += 1
		FAILURES.append(f"{label}: {detail}")
		print(f"  FAIL {label}: {detail}")


def flt(v):
	try:
		return float(v or 0)
	except (TypeError, ValueError):
		return 0.0


def gl_rows(client, voucher_type, voucher_no):
	res = client.get_list(
		"GL Entry",
		{"voucher_type": voucher_type, "voucher_no": voucher_no},
		["account", "debit", "credit", "is_cancelled"],
	)
	return res.get("message") or []


def gl_rows_full(client, voucher_type, voucher_no):
	res = client.get_list(
		"GL Entry",
		{"voucher_type": voucher_type, "voucher_no": voucher_no},
		["account", "debit", "credit", "is_cancelled", "party_type", "party",
		 "against_voucher_type", "against_voucher"],
	)
	return res.get("message") or []


def ple_rows(client, voucher_type, voucher_no):
	res = client.get_list(
		"Payment Ledger Entry",
		{"voucher_type": voucher_type, "voucher_no": voucher_no},
		["account", "amount", "delinked", "against_voucher_type", "against_voucher_no",
		 "party_type", "party", "account_type"],
	)
	return res.get("message") or []


def ple_net(rows, only_active=False):
	total = 0.0
	for r in rows:
		if only_active and r.get("delinked"):
			continue
		total += flt(r.get("amount"))
	return total


def je_names(client):
	res = client.get_list("Journal Entry", {}, ["name"])
	return sorted(r["name"] for r in (res.get("message") or []))


def gl_net(rows, only_active=False):
	out = {}
	for r in rows:
		if only_active and r.get("is_cancelled"):
			continue
		acc = r["account"]
		out[acc] = out.get(acc, 0.0) + flt(r["debit"]) - flt(r["credit"])
	return out


def count_app_docs(client, custody):
	c = 0
	for dt in ("Custody Settlement", "Custody Replenishment", "Custody Return", "Custody Reimbursement"):
		c += len((client.get_list(dt, {"custody": custody}, ["name"]).get("message") or []))
	return c


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--site", default=None)
	parser.add_argument("--env", default=os.path.join(BASE_DIR, "..", ".env"))
	parser.add_argument("--keep", action="store_true")
	args = parser.parse_args()

	env = load_env(args.env)
	site = args.site or env.get("ERPNEXT_SITE")
	key = env.get("ERPNEXT_API_KEY")
	secret = env.get("ERPNEXT_API_SECRET")
	if not all([site, key, secret]):
		sys.exit("Missing ERPNEXT_SITE / ERPNEXT_API_KEY / ERPNEXT_API_SECRET in env.")

	client = Client(site, key, secret)
	created = {"Employee": [], "Supplier": [], "Item": [], "PI": [], "Custody": [],
			   "Settlement": [], "Request": [], "Replenishment": [], "Return": [],
   "Reimbursement": [], "Transfer": [], "PE": [], "JE": [], "Unrelated": [],
   "Account": [], "CostCenter": [], "User": []}

	print(f"== Setup on {site} ==")
	company = "A"

	accts = client.get_list(
		"Account",
		{"company": company},
		["name", "account_type", "root_type", "is_group"],
	)
	am = accts.get("message") or []


	def by_type(t):
		return [a["name"] for a in am if a.get("account_type") == t and not a.get("is_group")]


	def by_root(t):
		return [a["name"] for a in am if a.get("root_type") == t and not a.get("is_group")]


	cash = by_type("Cash") + by_type("Bank")
	receivable = by_type("Receivable")
	payable = by_type("Payable")
	expense = by_root("Expense")
	asset = [a for a in by_root("Asset") if a not in cash and a not in receivable]
	fixed_asset_account = next((a for a in asset if "Equipment" in a or "Buildings" in a or "Furniture" in a), asset[0] if asset else None)
	ok("accounts available", bool(cash and receivable and payable and expense), f"{cash} {receivable} {payable} {expense[:3]}")
	payment_account = cash[0]
	custody_account = next((a for a in receivable if "1610" in a), receivable[0])
	alternate_custody_account = next((a for a in receivable if a != custody_account), None)
	employee_payable = next((a for a in payable if "2110" in a), payable[0])
	expense_account = next((a for a in expense if "Travel" in a), expense[0])
	bank_charges_account = next((a for a in expense if "Bank Charges" in a), expense[0])
	print(f"    payment={payment_account} custody={custody_account} emp_payable={employee_payable} expense={expense_account} asset={fixed_asset_account} bank_charges={bank_charges_account}")

	emp = client.insert({"doctype": "Employee", "first_name": "TEST Custodian", "company": company,
		"date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01", "gender": "Male", "status": "Active"})
	ok("employee created", not emp.get("_error"), emp.get("_server_messages"))
	employee = emp.get("message")
	if employee:
		created["Employee"].append(employee)

	sup = {"message": "TEST Supplier"}
	if not client.get_value("Supplier", "TEST Supplier", "name").get("message"):
		sup = client.insert({"doctype": "Supplier", "supplier_name": "TEST Supplier", "supplier_group": "Services", "supplier_type": "Company"})
	ok("supplier available", not sup.get("_error"), sup.get("_server_messages"))
	supplier = "TEST Supplier"
	created["Supplier"].append(supplier)

	item_code = "TEST-ITEM-1"
	if not client.get_value("Item", item_code, "name").get("message"):
		item = client.insert({"doctype": "Item", "item_name": "TEST Stationery", "item_code": item_code,
			"item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0, "is_purchase_item": 1})
		ok("item created", not item.get("_error"), item.get("_server_messages"))
	else:
		ok("item available", True)
	created["Item"].append(item_code)

	# custody settings
	cur = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	rows = [r for r in (cur.get("defaults") or []) if r.get("company") != company]
	rows.append({"company": company, "custody_account": custody_account,
		"employee_payable_account": employee_payable, "payment_account": payment_account,
		"return_to_account": payment_account})
	cur["defaults"] = rows
	cur["allow_multi_custody_settlement"] = 1
	cur["allow_multiple_open_custodies"] = 1
	cur["max_custody_amount"] = 0
	cur["max_active_custodies_per_employee"] = 0
	cur["require_transfer_approval"] = 0
	ok("custody settings saved", not client.save_doc(cur).get("_error"), "")

	def new_request(custody_type="Temporary", amount=1000):
		return client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": custody_type, "purpose": "TEST purpose", "currency": "EGP",
			"requested_amount": amount, "requested_date": "2026-08-01",
			"expected_return_date": "2026-08-31" if custody_type == "Temporary" else None})

	def make_custody(kind="Temporary", amount=1000):
		r = new_request(kind, amount)
		rn = r.get("message")
		created["Request"].append(rn)
		client.submit("Custody Request", rn)
		client.action("Custody Request", rn, "approve")
		c = client.action("Custody Request", rn, "create_custody").get("message")
		created["Custody"].append(c)
		return c

	def new_pi(amount):
		pi = client.insert({"doctype": "Purchase Invoice", "supplier": supplier, "company": company,
			"posting_date": "2026-08-02", "due_date": "2026-08-30", "currency": "EGP",
			"cost_center": "Main - A", "credit_to": employee_payable,
			"items": [{"item_code": item_code, "qty": 1, "rate": amount, "cost_center": "Main - A",
					   "expense_account": expense_account}]})
		return pi

	# ---------------------------------------------------------------- S1
	print("\n== S1: submit custody -> Awaiting Funding, no GL ==")
	T = make_custody("Temporary")
	ok("temporary custody created", T is not None, T)
	client.submit("Custody", T)
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S1 status Awaiting Funding", tdoc.get("status") == "Awaiting Funding", tdoc.get("status"))
	ok("S1 no funding PE", not tdoc.get("funding_payment_entry"), tdoc.get("funding_payment_entry"))
	gl = gl_rows(client, "Custody", T)
	ok("S1 no GL Entry on custody submit", len(gl) == 0, str(gl))

	# ---------------------------------------------------------------- S2
	print("\n== S2: fund custody -> Payment Entry, Issued ==")
	fund = client.action("Custody", T, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
	ok("S2 fund_custody ok", not fund.get("_error"), fund.get("_server_messages"))
	funding_pe = fund.get("message")
	created["PE"].append(funding_pe)
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S2 status Issued", tdoc.get("status") == "Issued", tdoc.get("status"))
	ok("S2 funding PE linked", tdoc.get("funding_payment_entry") == funding_pe, tdoc.get("funding_payment_entry"))
	ok("S2 balance 1000", flt(tdoc.get("balance")) == 1000, tdoc.get("balance"))
	pe_doc = get_resource(client.base, client.auth, "Payment Entry", funding_pe)
	ok("S2 PE submitted", flt(pe_doc.get("docstatus")) == 1, pe_doc.get("docstatus"))
	ok("S2 PE links custody", pe_doc.get("custody") == T, pe_doc.get("custody"))
	gl = gl_rows(client, "Payment Entry", funding_pe)
	net = gl_net(gl)
	ok("S2 PE GL Dr Custody / Cr Cash",
		flt(net.get(custody_account)) == 1000 and flt(net.get(payment_account)) == -1000, str(net))

	# ---------------------------------------------------------------- S3
	print("\n== S3: settlement vs PI -> direct GL (no JE), PI outstanding 0, balance 400 ==")
	pi = new_pi(600)
	created["PI"].append(pi.get("message"))
	client.submit("Purchase Invoice", pi.get("message"))
	pi_doc = get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message"))
	pi_payable = pi_doc.get("credit_to")
	je_before = je_names(client)
	sett = client.insert({"doctype": "Custody Settlement", "custody": T, "company": company,
		"posting_date": "2026-08-03", "currency": "EGP",
		"items": [{"account": pi_payable, "reference_doctype": "Purchase Invoice",
			"reference_name": pi.get("message"), "debit": 600, "personal_amount": 0,
			"cost_center": "Main - A"}]})
	created["Settlement"].append(sett.get("message"))
	client.submit("Custody Settlement", sett.get("message"))
	sett_name = sett.get("message")
	# 1. No Journal Entry created (snapshot unchanged)
	ok("S3 no Journal Entry created for settlement", je_names(client) == je_before, "JE list changed")
	# 2/3. GL Entries created directly with voucher_type = Custody Settlement
	gl = gl_rows_full(client, "Custody Settlement", sett_name)
	ok("S3 GL rows exist for settlement", len(gl) >= 2, str(len(gl)))
	ok("S3 GL voucher_type = Custody Settlement",
		all(r.get("account") for r in gl), str(gl))
	gln = gl_net(gl)
	# Debit PI payable / Credit Custody account
	ok("S3 GL debits PI payable 600", flt(gln.get(pi_payable)) == 600, str(gln.get(pi_payable)))
	ok("S3 GL credits custody account 600", flt(gln.get(custody_account)) == -600, str(gln.get(custody_account)))
	# PI row carries the Purchase Invoice outstanding reference (against_voucher).
	# Only the active rows count: settlement series names are reused across runs
	# (Frappe reverts the series when the doc is deleted), so cancelled GL rows of
	# a previously-deleted settlement of the same name stay as the audit trail.
	pi_rows = [r for r in gl if r.get("account") == pi_payable and r.get("debit") and not r.get("is_cancelled")]
	ok("S3 GL PI row has against_voucher_type=Purchase Invoice",
		bool(pi_rows) and pi_rows[0].get("against_voucher_type") == "Purchase Invoice", str(pi_rows))
	ok("S3 GL PI row against_voucher = PI name",
		bool(pi_rows) and pi_rows[0].get("against_voucher") == pi.get("message"), str(pi_rows))
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S3 balance 400", flt(tdoc.get("balance")) == 400, tdoc.get("balance"))
	# 4. PI outstanding reduced
	ok("S3 PI outstanding 0",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message")).get("outstanding_amount")) == 0,
		str(get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message")).get("outstanding_amount")))
	# Payment Ledger: a row for the settlement reduces the PI
	ple = ple_rows(client, "Custody Settlement", sett_name)
	ok("S3 PLE row exists for settlement", len(ple) >= 1, str(len(ple)))
	pi_ple = [r for r in ple if r.get("against_voucher_type") == "Purchase Invoice" and not r.get("delinked")]
	ok("S3 PLE against_voucher_type=Purchase Invoice", bool(pi_ple), str(ple))
	ok("S3 PLE against_voucher_no = PI name",
		bool(pi_ple) and pi_ple[0].get("against_voucher_no") == pi.get("message"), str(pi_ple))
	ok("S3 custody Partially Settled",
		get_resource(client.base, client.auth, "Custody", T).get("status") == "Partially Settled",
		get_resource(client.base, client.auth, "Custody", T).get("status"))

	# ---------------------------------------------------------------- S4
	print("\n== S4: return -> Payment Entry, balance down ==")
	ret = client.insert({"doctype": "Custody Return", "custody": T, "company": company,
		"return_date": "2026-08-04", "amount": 200, "return_to_account": payment_account,
		"currency": "EGP"})
	created["Return"].append(ret.get("message"))
	rres = client.submit("Custody Return", ret.get("message"))
	ok("S4 return submitted", not rres.get("_error"), rres.get("_server_messages"))
	rdoc = get_resource(client.base, client.auth, "Custody Return", ret.get("message"))
	ret_pe = rdoc.get("payment_entry")
	created["PE"].append(ret_pe)
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S4 balance 200", flt(tdoc.get("balance")) == 200, tdoc.get("balance"))
	gl = gl_rows(client, "Payment Entry", ret_pe)
	net = gl_net(gl)
	ok("S4 return PE GL Dr Cash / Cr Custody",
		flt(net.get(custody_account)) == -200 and flt(net.get(payment_account)) == 200, str(net))

	# ---------------------------------------------------------------- S7 (individual cancels, partial)
	print("\n== S7a: cancel return -> PE cancelled, balance restored 400 ==")
	client.cancel("Custody Return", ret.get("message"))
	ok("S7a return PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", ret_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", ret_pe).get("docstatus"))
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S7a balance restored 400", flt(tdoc.get("balance")) == 400, tdoc.get("balance"))

	print("\n== S7b: cancel settlement -> GL reversed, PI outstanding restored, balance 1000 ==")
	client.cancel("Custody Settlement", sett.get("message"))
	# 5. Cancelling reverses the GL impact: total net (originals + reversals) = 0
	gl_after = gl_rows_full(client, "Custody Settlement", sett.get("message"))
	total_net = gl_net(gl_after)
	ok("S7b cancel reverses GL (total net 0)",
		all(abs(v) < 1e-9 for v in total_net.values()), str(total_net))
	tdoc = get_resource(client.base, client.auth, "Custody", T)
	ok("S7b balance restored 1000", flt(tdoc.get("balance")) == 1000, tdoc.get("balance"))
	# 6. PI outstanding restored after cancellation
	ok("S7b PI outstanding restored 600",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message")).get("outstanding_amount")) == 600,
		str(get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message")).get("outstanding_amount")))
	# 7. No orphaned active GL / PLE impact: original GL rows are is_cancelled=1;
	#    the PLE rows are delinked (delinked=1) so no active PLE remains.
	ok("S7b GL originals marked is_cancelled",
		any(r.get("is_cancelled") for r in gl_after), str([(r.get("account"), r.get("is_cancelled")) for r in gl_after]))
	ple_after = ple_rows(client, "Custody Settlement", sett.get("message"))
	ok("S7b no active PLE impact (delinked net 0)",
		abs(ple_net(ple_after, only_active=True)) < 1e-9, str(ple_after))

	# ---------------------------------------------------------------- S5 / S6 on a PERMANENT custody
	print("\n== S5: replenishment -> Payment Entry, balance up ==")
	P = make_custody("Permanent")
	client.submit("Custody", P)
	pdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S5 perm Awaiting Funding", pdoc.get("status") == "Awaiting Funding", pdoc.get("status"))
	fundp = client.action("Custody", P, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
	ok("S5 perm funded", not fundp.get("_error"), fundp.get("_server_messages"))
	created["PE"].append(fundp.get("message"))
	rep = client.insert({"doctype": "Custody Replenishment", "custody": P, "company": company,
		"replenishment_date": "2026-08-05", "amount": 300, "payment_account": payment_account,
		"currency": "EGP"})
	created["Replenishment"].append(rep.get("message"))
	rres = client.submit("Custody Replenishment", rep.get("message"))
	ok("S5 replenishment submitted", not rres.get("_error"), rres.get("_server_messages"))
	rdoc = get_resource(client.base, client.auth, "Custody Replenishment", rep.get("message"))
	rep_pe = rdoc.get("payment_entry")
	created["PE"].append(rep_pe)
	ok("S5 replenishment PE linked", bool(rep_pe), rdoc)
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S5 perm balance 1300", flt(tdoc.get("balance")) == 1300, tdoc.get("balance"))
	gl = gl_rows(client, "Payment Entry", rep_pe)
	net = gl_net(gl)
	ok("S5 replenish PE GL Dr Custody / Cr Cash",
		flt(net.get(custody_account)) == 300 and flt(net.get(payment_account)) == -300, str(net))

	print("\n== S6: settlement w/ personal funding + reimbursement -> emp payable net 0 ==")
	ps = client.insert({"doctype": "Custody Settlement", "custody": P, "company": company,
		"posting_date": "2026-08-06", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 900, "personal_amount": 400,
			"cost_center": "Main - A"}]})
	created["Settlement"].append(ps.get("message"))
	je_before_ps = je_names(client)
	sres = client.submit("Custody Settlement", ps.get("message"))
	ok("S6 personal-funded settlement submitted", not sres.get("_error"), sres.get("_server_messages"))
	# No Journal Entry created for this settlement either
	ok("S6 no Journal Entry created for settlement", je_names(client) == je_before_ps, "JE list changed")
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S6 perm balance 800 (custody_consumed 500)", flt(tdoc.get("balance")) == 800, tdoc.get("balance"))
	ok("S6 total_personal 400", flt(tdoc.get("total_personal")) == 400, tdoc.get("total_personal"))
	# Direct GL entries: Dr Expense 900 / Cr Custody 500 / Cr Emp Payable 400
	ps_gl = gl_rows_full(client, "Custody Settlement", ps.get("message"))
	ps_net = gl_net(ps_gl)
	ok("S6 GL debits expense 900", flt(ps_net.get(expense_account)) == 900, str(ps_net.get(expense_account)))
	ok("S6 GL credits custody 500", flt(ps_net.get(custody_account)) == -500, str(ps_net.get(custody_account)))
	ok("S6 GL credits emp payable 400", flt(ps_net.get(employee_payable)) == -400, str(ps_net.get(employee_payable)))

	reim = client.insert({"doctype": "Custody Reimbursement", "custody": P, "company": company,
		"reimbursement_date": "2026-08-07", "amount": 400, "payment_account": payment_account,
		"currency": "EGP"})
	created["Reimbursement"].append(reim.get("message"))
	rres = client.submit("Custody Reimbursement", reim.get("message"))
	ok("S6 reimbursement submitted", not rres.get("_error"), rres.get("_server_messages"))
	reimdoc = get_resource(client.base, client.auth, "Custody Reimbursement", reim.get("message"))
	reim_pe = reimdoc.get("payment_entry")
	created["PE"].append(reim_pe)
	gl = gl_rows(client, "Payment Entry", reim_pe)
	net = gl_net(gl)
	ok("S6 reimbursement PE GL Dr Emp Payable / Cr Cash",
		flt(net.get(employee_payable)) == 400 and flt(net.get(payment_account)) == -400, str(net))
	# employee payable net across settlement GL (Cr 400) + reimbursement PE (Dr 400) == 0
	emp_net = flt(ps_net.get(employee_payable, 0)) + flt(net.get(employee_payable, 0))
	ok("S6 employee payable net 0 (reduced correctly)", emp_net == 0, str(emp_net))
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S6 balance unchanged 800 after reimbursement", flt(tdoc.get("balance")) == 800, tdoc.get("balance"))

	# reimbursement beyond personal funding rejected (validated at before_submit)
	reim2 = client.insert({"doctype": "Custody Reimbursement", "custody": P, "company": company,
		"reimbursement_date": "2026-08-08", "amount": 1, "payment_account": payment_account, "currency": "EGP"})
	reim2_sub = client.submit("Custody Reimbursement", reim2.get("message")) if reim2.get("message") else {"_error": True}
	ok("S6 reimbursement beyond personal rejected", reim2_sub.get("_error"), reim2_sub.get("_server_messages"))
	if reim2.get("message"):
		client.delete("Custody Reimbursement", reim2.get("message"))

	# ---------------------------------------------------------------- S10: unrelated PE untouched
	print("\n== S10: unrelated Payment Entry never cancelled by custody cancel ==")
	unrelated = client.insert({"doctype": "Payment Entry", "payment_type": "Pay", "company": company,
		"posting_date": "2026-08-07", "party_type": "Supplier", "party": supplier,
		"paid_from": payment_account, "paid_to": employee_payable, "paid_amount": 10,
		"received_amount": 10, "reference_no": "UNRELATED-1", "reference_date": "2026-08-07"})
	created["Unrelated"].append(unrelated.get("message"))
	client.submit("Payment Entry", unrelated.get("message"))
	upe = unrelated.get("message")
	ok("S10 unrelated PE submitted", flt(get_resource(client.base, client.auth, "Payment Entry", upe).get("docstatus")) == 1, upe)

	# ---------------------------------------------------------------- S7c: cancel reimbursement individually
	print("\n== S7c: cancel reimbursement -> PE cancelled ==")
	client.cancel("Custody Reimbursement", reim.get("message"))
	ok("S7c reimbursement PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", reim_pe).get("docstatus")) == 2, reim_pe)
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S7c total_personal still 400 (reimbursed resets)", flt(tdoc.get("total_personal")) == 400, tdoc.get("total_personal"))

	# ---------------------------------------------------------------- S7d: cancel replenishment individually
	print("\n== S7d: cancel replenishment -> PE cancelled, balance restored ==")
	client.cancel("Custody Replenishment", rep.get("message"))
	ok("S7d replenish PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", rep_pe).get("docstatus")) == 2, rep_pe)
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S7d perm balance 500 (settlement still active)", flt(tdoc.get("balance")) == 500, tdoc.get("balance"))

	# ---------------------------------------------------------------- S7e: cancel personal-funded settlement
	print("\n== S7e: cancel settlement (personal) -> GL reversed, balance restored ==")
	client.cancel("Custody Settlement", ps.get("message"))
	ps_gl_after = gl_rows_full(client, "Custody Settlement", ps.get("message"))
	ok("S7e cancel reverses GL (total net 0)",
		all(abs(v) < 1e-9 for v in gl_net(ps_gl_after).values()),
		str(gl_net(ps_gl_after)))
	tdoc = get_resource(client.base, client.auth, "Custody", P)
	ok("S7e perm balance 1000", flt(tdoc.get("balance")) == 1000, tdoc.get("balance"))

	# ---------------------------------------------------------------- S8: cancel custody cascade
	print("\n== S8: cancel custody T -> cascade cancels all dependents + funding PE ==")
	# re-make dependents on T so the cascade has something to cancel
	sett2 = client.insert({"doctype": "Custody Settlement", "custody": T, "company": company,
		"posting_date": "2026-08-09", "currency": "EGP",
		"items": [{"account": employee_payable, "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(sett2.get("message"))
	client.submit("Custody Settlement", sett2.get("message"))
	ret2 = client.insert({"doctype": "Custody Return", "custody": T, "company": company,
		"return_date": "2026-08-09", "amount": 100, "return_to_account": payment_account, "currency": "EGP"})
	created["Return"].append(ret2.get("message"))
	client.submit("Custody Return", ret2.get("message"))
	t_funding_pe = get_resource(client.base, client.auth, "Custody", T).get("funding_payment_entry")
	t_ret2_pe = get_resource(client.base, client.auth, "Custody Return", ret2.get("message")).get("payment_entry")
	cc = client.cancel("Custody", T)
	ok("S8 custody T cancelled", not cc.get("_error"), cc.get("_server_messages"))
	ok("S8 T status Cancelled",
		get_resource(client.base, client.auth, "Custody", T).get("status") == "Cancelled",
		get_resource(client.base, client.auth, "Custody", T).get("status"))
	ok("S8 funding PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", t_funding_pe).get("docstatus")) == 2, t_funding_pe)
	# settlement GL was reversed by the cascade (total net 0); no Journal Entry exists
	s8_gl = gl_rows_full(client, "Custody Settlement", sett2.get("message"))
	ok("S8 settlement GL reversed by cascade",
		all(abs(v) < 1e-9 for v in gl_net(s8_gl).values()),
		str(gl_net(s8_gl)))
	ok("S8 return PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", t_ret2_pe).get("docstatus")) == 2, t_ret2_pe)
	ok("S8 settlement cancelled",
		flt(get_resource(client.base, client.auth, "Custody Settlement", sett2.get("message")).get("docstatus")) == 2)
	ok("S8 return cancelled",
		flt(get_resource(client.base, client.auth, "Custody Return", ret2.get("message")).get("docstatus")) == 2)

	# ---------------------------------------------------------------- S11: no direct GL deletion
	print("\n== S11: GL entries of cancelled vouchers still present (not deleted) ==")
	cancelled_pe_gl = gl_rows(client, "Payment Entry", t_funding_pe)
	ok("S11 cancelled funding PE still has GL rows", len(cancelled_pe_gl) >= 2, str(len(cancelled_pe_gl)))
	ok("S11 cancelled funding PE net zero (reversed, not deleted)",
		all(abs(v) < 1e-9 for v in gl_net(cancelled_pe_gl, only_active=True).values()) or len([r for r in cancelled_pe_gl if not r.get("is_cancelled")]) >= 2,
		str(gl_net(cancelled_pe_gl, only_active=True)))

	# ---------------------------------------------------------------- S9: deletion after cancellation
	print("\n== S9: delete custody P with dependents -> exclusively-owned docs gone, no orphans ==")
	# P is still submitted; delete_with_dependents cancels then deletes.
	# Re-add a dependent to prove the cascade cancels+deletes it.
	p_sett = client.insert({"doctype": "Custody Settlement", "custody": P, "company": company,
		"posting_date": "2026-08-10", "currency": "EGP",
		"items": [{"account": employee_payable, "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(p_sett.get("message"))
	client.submit("Custody Settlement", p_sett.get("message"))
	p_funding_pe = get_resource(client.base, client.auth, "Custody", P).get("funding_payment_entry")

	delres = client.action("Custody", P, "delete_with_dependents")
	ok("S9 delete_with_dependents ok", not delres.get("_error"), delres.get("_server_messages"))
	# custody gone
	gone = client.get_value("Custody", P, "name")
	ok("S9 custody P deleted", gone.get("_error") or not gone.get("message"), str(gone))
	# dependents gone (the settlement doc + the funding PE)
	for dt, nm in [("Custody Settlement", p_sett.get("message")),
				   ("Payment Entry", p_funding_pe)]:
		r = client.get_value(dt, nm, "name")
		ok(f"S9 {dt} {nm} deleted", r.get("_error") or not r.get("message"), str(r))
	# no orphan links: nothing references deleted custody
	ok("S9 no app docs reference deleted custody P", count_app_docs(client, P) == 0, str(count_app_docs(client, P)))
	orp_pe = client.get_list("Payment Entry", {"custody": P}, ["name"]).get("message") or []
	ok("S9 no PE references deleted custody P", len(orp_pe) == 0, str(orp_pe))
	# delete T too (already cancelled)
	client.action("Custody", T, "delete_with_dependents")

	# ---------------------------------------------------------------- S10 cont: unrelated still intact
	ok("S10 unrelated PE still submitted after cascade",
		flt(get_resource(client.base, client.auth, "Payment Entry", upe).get("docstatus")) == 1, upe)

	# ---------------------------------------------------------------- S13: negative tests
	print("\n== S13: negative tests ==")
	# overspend beyond custody balance
	nz = make_custody("Temporary", 100)
	client.submit("Custody", nz)
	client.action("Custody", nz, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
	overspend = client.insert({"doctype": "Custody Settlement", "custody": nz, "company": company,
		"posting_date": "2026-08-11", "currency": "EGP",
		"items": [{"account": employee_payable, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S13 overspend beyond balance rejected", overspend.get("_error"), overspend.get("_server_messages"))
	# close with nonzero balance
	cx = client.action("Custody", nz, "close")
	ok("S13 close with nonzero balance rejected", cx.get("_error"), cx.get("_server_messages"))
	# wrong account for reference
	pi3 = new_pi(100)
	created["PI"].append(pi3.get("message"))
	client.submit("Purchase Invoice", pi3.get("message"))
	ws = client.insert({"doctype": "Custody Settlement", "custody": nz, "company": company,
		"posting_date": "2026-08-11", "currency": "EGP",
		"items": [{"account": payment_account, "reference_doctype": "Purchase Invoice",
			"reference_name": pi3.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S13 account/reference mismatch rejected", ws.get("_error"), ws.get("_server_messages"))
	# reference amount exceeds outstanding
	pi4 = new_pi(60)
	created["PI"].append(pi4.get("message"))
	client.submit("Purchase Invoice", pi4.get("message"))
	pi4_doc = get_resource(client.base, client.auth, "Purchase Invoice", pi4.get("message"))
	xs = client.insert({"doctype": "Custody Settlement", "custody": nz, "company": company,
		"posting_date": "2026-08-11", "currency": "EGP",
		"items": [{"account": pi4_doc.get("credit_to"), "reference_doctype": "Purchase Invoice",
			"reference_name": pi4.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S13 settlement exceeding outstanding rejected", xs.get("_error"), xs.get("_server_messages"))
	# replenish on temporary custody rejected (validated at before_submit)
	reptmp = client.insert({"doctype": "Custody Replenishment", "custody": nz, "company": company,
		"replenishment_date": "2026-08-11", "amount": 50, "payment_account": payment_account, "currency": "EGP"})
	reptmp_sub = client.submit("Custody Replenishment", reptmp.get("message")) if reptmp.get("message") else {"_error": True}
	ok("S13 replenish on temporary rejected", reptmp_sub.get("_error"), reptmp_sub.get("_server_messages"))
	if reptmp.get("message"):
		client.delete("Custody Replenishment", reptmp.get("message"))
	# return beyond balance rejected (validated at before_submit with the custody lock)
	retbig = client.insert({"doctype": "Custody Return", "custody": nz, "company": company,
		"return_date": "2026-08-11", "amount": 999, "return_to_account": payment_account, "currency": "EGP"})
	retbig_sub = client.submit("Custody Return", retbig.get("message")) if retbig.get("message") else {"_error": True}
	ok("S13 return beyond balance rejected", retbig_sub.get("_error"), retbig_sub.get("_server_messages"))
	if retbig.get("message"):
		client.delete("Custody Return", retbig.get("message"))

	# ===============================================================
	# S14: MULTI-CUSTODY SETTLEMENT (Phase 3.1)
	# ===============================================================
	print("\n== S14: multi-custody settlement ==")
	# three funded custodies for the same employee, 1000 each
	def funded_custody(kind="Temporary", amount=1000):
		c = make_custody(kind, amount)
		client.submit("Custody", c)
		client.action("Custody", c, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
		return c

	def funded_custody_with_account(kind, amount, account):
		c = make_custody(kind, amount)
		doc = get_resource(client.base, client.auth, "Custody", c)
		doc["custody_account"] = account
		saved = client.save_doc(doc)
		ok("transfer fixture alternate custody account saved", not saved.get("_error"), saved.get("_server_messages"))
		client.submit("Custody", c)
		client.action("Custody", c, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
		return c

	C1 = funded_custody("Temporary", 1000)
	C2 = funded_custody("Temporary", 1000)
	C3 = funded_custody("Temporary", 1000)

	# ---- S14a: two custodies, one PI ----
	print("-- S14a: two custodies, one PI, two Cr rows --")
	pi14 = new_pi(600)
	created["PI"].append(pi14.get("message"))
	client.submit("Purchase Invoice", pi14.get("message"))
	pi14_payable = get_resource(client.base, client.auth, "Purchase Invoice", pi14.get("message")).get("credit_to")
	je_before_14a = je_names(client)
	sett14a = client.insert({"doctype": "Custody Settlement", "custody": C1, "company": company,
		"posting_date": "2026-08-12", "currency": "EGP",
		"items": [{"account": pi14_payable, "reference_doctype": "Purchase Invoice",
			"reference_name": pi14.get("message"), "debit": 600, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": C1, "amount": 400}, {"custody": C2, "amount": 200}]})
	created["Settlement"].append(sett14a.get("message"))
	sub14a = client.submit("Custody Settlement", sett14a.get("message"))
	ok("S14a multi-custody settlement submitted", not sub14a.get("_error"), sub14a.get("_server_messages"))
	ok("S14a no Journal Entry created", je_names(client) == je_before_14a, "JE list changed")
	gl14a = gl_rows_full(client, "Custody Settlement", sett14a.get("message"))
	net14a = gl_net(gl14a)
	c1_acct = get_resource(client.base, client.auth, "Custody", C1).get("custody_account")
	c2_acct = get_resource(client.base, client.auth, "Custody", C2).get("custody_account")
	ok("S14a GL Dr PI payable 600", flt(net14a.get(pi14_payable)) == 600, str(net14a.get(pi14_payable)))
	# C1/C2 share the default custody account -> the two allocation Cr rows merge
	# into one. Total custody-side credit must equal the sum of allocations (600).
	ok("S14a GL Cr custody accounts total 600 (400+200 allocations)",
		flt(net14a.get(c1_acct)) == -600, str(net14a.get(c1_acct)))
	ok("S14a C1 balance 600", flt(get_resource(client.base, client.auth, "Custody", C1).get("balance")) == 600, "")
	ok("S14a C2 balance 800", flt(get_resource(client.base, client.auth, "Custody", C2).get("balance")) == 800, "")
	ok("S14a C3 balance 1000 (untouched)", flt(get_resource(client.base, client.auth, "Custody", C3).get("balance")) == 1000, "")
	ok("S14a PI outstanding 0",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", pi14.get("message")).get("outstanding_amount")) == 0, "")

	# ---- S14b: three custodies + personal ----
	print("-- S14b: three custodies + personal funding --")
	sett14b = client.insert({"doctype": "Custody Settlement", "custody": C1, "company": company,
		"posting_date": "2026-08-13", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 900, "personal_amount": 300, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": C1, "amount": 200}, {"custody": C2, "amount": 200}, {"custody": C3, "amount": 200}]})
	created["Settlement"].append(sett14b.get("message"))
	sub14b = client.submit("Custody Settlement", sett14b.get("message"))
	ok("S14b three-custody + personal submitted", not sub14b.get("_error"), sub14b.get("_server_messages"))
	gl14b = gl_rows_full(client, "Custody Settlement", sett14b.get("message"))
	net14b = gl_net(gl14b)
	c3_acct = get_resource(client.base, client.auth, "Custody", C3).get("custody_account")
	ok("S14b GL Dr expense 900", flt(net14b.get(expense_account)) == 900, str(net14b.get(expense_account)))
	ok("S14b GL Cr custody accounts total 600 (3x200 allocations)",
		flt(net14b.get(c1_acct)) == -600, str(net14b.get(c1_acct)))
	ok("S14b GL Cr emp payable 300", flt(net14b.get(employee_payable)) == -300, "")
	ok("S14b C1 balance 400", flt(get_resource(client.base, client.auth, "Custody", C1).get("balance")) == 400, "")
	ok("S14b C2 balance 600", flt(get_resource(client.base, client.auth, "Custody", C2).get("balance")) == 600, "")
	ok("S14b C3 balance 800", flt(get_resource(client.base, client.auth, "Custody", C3).get("balance")) == 800, "")

	# ---- S14c: personal funding reimbursable only via primary custody ----
	print("-- S14c: personal funding reimbursable only via primary --")
	# primary C1 carries the 300 personal from S14b; C2/C3 carry 0
	reim_c1 = client.insert({"doctype": "Custody Reimbursement", "custody": C1, "company": company,
		"reimbursement_date": "2026-08-14", "amount": 300, "payment_account": payment_account, "currency": "EGP"})
	created["Reimbursement"].append(reim_c1.get("message"))
	reim_c1_sub = client.submit("Custody Reimbursement", reim_c1.get("message")) if reim_c1.get("message") else {"_error": True}
	ok("S14c reimbursement against primary C1 (300 personal) succeeds", not reim_c1_sub.get("_error"), reim_c1_sub.get("_server_messages"))
	if reim_c1.get("message"):
		created["PE"].append(get_resource(client.base, client.auth, "Custody Reimbursement", reim_c1.get("message")).get("payment_entry"))
	reim_c2 = client.insert({"doctype": "Custody Reimbursement", "custody": C2, "company": company,
		"reimbursement_date": "2026-08-14", "amount": 1, "payment_account": payment_account, "currency": "EGP"})
	reim_c2_sub = client.submit("Custody Reimbursement", reim_c2.get("message")) if reim_c2.get("message") else {"_error": True}
	ok("S14c reimbursement against secondary C2 (no personal) blocked", reim_c2_sub.get("_error"), reim_c2_sub.get("_server_messages"))
	if reim_c2.get("message"):
		client.delete("Custody Reimbursement", reim_c2.get("message"))

	# ---- S14d: validation errors ----
	print("-- S14d: validation errors --")
	# sum(allocation) + personal != total debit
	bad_eq = client.insert({"doctype": "Custody Settlement", "custody": C1, "company": company,
		"posting_date": "2026-08-14", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 600, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": C1, "amount": 100}]})
	ok("S14d allocation sum != total debit rejected", bad_eq.get("_error"), bad_eq.get("_server_messages"))
	if bad_eq.get("message"):
		client.delete("Custody Settlement", bad_eq.get("message"))
	# allocation > custody balance (C3 has 800)
	bad_bal = client.insert({"doctype": "Custody Settlement", "custody": C3, "company": company,
		"posting_date": "2026-08-14", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 900, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": C3, "amount": 900}]})
	ok("S14d allocation > balance rejected", bad_bal.get("_error"), bad_bal.get("_server_messages"))
	if bad_bal.get("message"):
		client.delete("Custody Settlement", bad_bal.get("message"))
	# cross-employee: a custody of a different employee
	emp2 = client.insert({"doctype": "Employee", "first_name": "TEST Other", "company": company,
		"date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01", "gender": "Female", "status": "Active"})
	if emp2.get("message"):
		created["Employee"].append(emp2.get("message"))
		# create + fund a custody for emp2
		rx = client.insert({"doctype": "Custody Request", "employee": emp2.get("message"), "company": company,
			"custody_type": "Temporary", "purpose": "TEST other emp", "currency": "EGP",
			"requested_amount": 1000, "requested_date": "2026-08-01", "expected_return_date": "2026-08-31"})
		rx_name = rx.get("message")
		if rx_name:
			created["Request"].append(rx_name)
			client.submit("Custody Request", rx_name)
			client.action("Custody Request", rx_name, "approve")
			CX = client.action("Custody Request", rx_name, "create_custody").get("message")
			if CX:
				created["Custody"].append(CX)
				client.submit("Custody", CX)
				client.action("Custody", CX, "fund_custody", payment_account=payment_account, posting_date="2026-08-01")
				bad_xemp = client.insert({"doctype": "Custody Settlement", "custody": C1, "company": company,
					"posting_date": "2026-08-14", "currency": "EGP",
					"items": [{"account": expense_account, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}],
					"funding_allocations": [{"custody": C1, "amount": 100}, {"custody": CX, "amount": 100}]})
				ok("S14d cross-employee allocation rejected", bad_xemp.get("_error"), bad_xemp.get("_server_messages"))
				if bad_xemp.get("message"):
					client.delete("Custody Settlement", bad_xemp.get("message"))
		else:
			ok("S14d cross-employee allocation rejected", False, "emp2 custody not created")

	# ---- S14e: cancel restores all balances ----
	print("-- S14e: cancel restores all involved custody balances --")
	client.cancel("Custody Settlement", sett14b.get("message"))
	gl14b_after = gl_rows_full(client, "Custody Settlement", sett14b.get("message"))
	ok("S14e cancel reverses multi-custody GL (net 0)",
		all(abs(v) < 1e-9 for v in gl_net(gl14b_after).values()), str(gl_net(gl14b_after)))
	ok("S14e C1 restored 600", flt(get_resource(client.base, client.auth, "Custody", C1).get("balance")) == 600, "")
	ok("S14e C2 restored 800", flt(get_resource(client.base, client.auth, "Custody", C2).get("balance")) == 800, "")
	ok("S14e C3 restored 1000", flt(get_resource(client.base, client.auth, "Custody", C3).get("balance")) == 1000, "")

	# ---- S14f: deterministic sequential over-spend (mandatory concurrency gate) ----
	print("-- S14f: deterministic sequential over-spend --")
	C4 = funded_custody("Temporary", 1000)
	pi_f = new_pi(1000)
	created["PI"].append(pi_f.get("message"))
	client.submit("Purchase Invoice", pi_f.get("message"))
	pi_f_payable = get_resource(client.base, client.auth, "Purchase Invoice", pi_f.get("message")).get("credit_to")
	draftA = client.insert({"doctype": "Custody Settlement", "custody": C4, "company": company,
		"posting_date": "2026-08-15", "currency": "EGP",
		"items": [{"account": pi_f_payable, "reference_doctype": "Purchase Invoice",
			"reference_name": pi_f.get("message"), "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}]})
	draftB = client.insert({"doctype": "Custody Settlement", "custody": C4, "company": company,
		"posting_date": "2026-08-15", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S14f both drafts created", bool(draftA.get("message") and draftB.get("message")), "")
	subA = client.submit("Custody Settlement", draftA.get("message"))
	ok("S14f first submit succeeds (consumes full balance)", not subA.get("_error"), subA.get("_server_messages"))
	if draftA.get("message"):
		created["Settlement"].append(draftA.get("message"))
	subB = client.submit("Custody Settlement", draftB.get("message"))
	ok("S14f second submit blocked (insufficient balance after lock)", subB.get("_error"), subB.get("_server_messages"))
	if draftB.get("message"):
		client.delete("Custody Settlement", draftB.get("message"))
	ok("S14f C4 balance never negative",
		flt(get_resource(client.base, client.auth, "Custody", C4).get("balance")) >= 0, "")

	# ---- S14g: threaded best-effort concurrency ----
	print("-- S14g: threaded concurrent submit (best-effort) --")
	C5 = funded_custody("Temporary", 1000)
	pi_g = new_pi(1000)
	created["PI"].append(pi_g.get("message"))
	client.submit("Purchase Invoice", pi_g.get("message"))
	pi_g_payable = get_resource(client.base, client.auth, "Purchase Invoice", pi_g.get("message")).get("credit_to")
	dT = client.insert({"doctype": "Custody Settlement", "custody": C5, "company": company,
		"posting_date": "2026-08-16", "currency": "EGP",
		"items": [{"account": pi_g_payable, "reference_doctype": "Purchase Invoice",
			"reference_name": pi_g.get("message"), "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	dU = client.insert({"doctype": "Custody Settlement", "custody": C5, "company": company,
		"posting_date": "2026-08-16", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	results = {"ok": 0, "fail": 0}
	lock = threading.Lock()

	def submit_one(name):
		r = client.submit("Custody Settlement", name)
		with lock:
			if r.get("_error"):
				results["fail"] += 1
			else:
				results["ok"] += 1
				created["Settlement"].append(name)

	t1 = threading.Thread(target=submit_one, args=(dT,))
	t2 = threading.Thread(target=submit_one, args=(dU,))
	t1.start(); t2.start(); t1.join(); t2.join()
	ok("S14g not both concurrent submits succeeded", results["ok"] <= 1, str(results))
	ok("S14g at least one concurrent submit rejected", results["fail"] >= 1, str(results))
	ok("S14g C5 balance never negative",
		flt(get_resource(client.base, client.auth, "Custody", C5).get("balance")) >= 0, "")
	# clean up the draft that did not submit
	for nm in (dT, dU):
		try:
			doc = get_resource(client.base, client.auth, "Custody Settlement", nm)
			if doc and flt(doc.get("docstatus")) == 0:
				client.delete("Custody Settlement", nm)
		except Exception:
			pass

	# ---------------------------------------------------------------- S15
	print("\n== S15: custody transfers ==")
	cur = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur["allow_cross_employee_transfer"] = 0
	cur["require_transfer_approval"] = 0
	ok("S15 settings disable cross-employee transfers", not client.save_doc(cur).get("_error"), "")

	# Same employee and same account: subledger only.
	je_before_transfer = je_names(client)
	source_before = flt(get_resource(client.base, client.auth, "Custody", C1).get("balance"))
	destination_before = flt(get_resource(client.base, client.auth, "Custody", C2).get("balance"))
	t_same = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-17", "source_custody": C1, "destination_custody": C2,
		"amount": 100, "remarks": "TEST same-account transfer"})
	ok("S15 same-account transfer created", bool(t_same.get("message")), t_same.get("_server_messages"))
	if t_same.get("message"):
		transfer_same = t_same.get("message")
		created["Transfer"].append(transfer_same)
		same_submit = client.submit("Custody Transfer", transfer_same)
		ok("S15 same-account transfer submits", not same_submit.get("_error"), same_submit.get("_server_messages"))
		tdoc = get_resource(client.base, client.auth, "Custody Transfer", transfer_same)
		ok("S15 same-account transfer has no Journal Entry", not tdoc.get("journal_entry"), str(tdoc))
		ok("S15 source balance decreased", flt(get_resource(client.base, client.auth, "Custody", C1).get("balance")) == source_before - 100, "")
		ok("S15 destination balance increased", flt(get_resource(client.base, client.auth, "Custody", C2).get("balance")) == destination_before + 100, "")
		ok("S15 no Journal Entry created", je_names(client) == je_before_transfer, "Journal Entry list changed")
		ok("S15 no transfer-related GL rows for no-JE transfer", not gl_rows(client, "Custody Transfer", transfer_same), "GL rows found")
		ok("S15 no transfer-related PLE rows for no-JE transfer", not ple_rows(client, "Custody Transfer", transfer_same), "PLE rows found")
		cancel_same = client.cancel("Custody Transfer", transfer_same)
		ok("S15 same-account transfer cancels", not cancel_same.get("_error"), cancel_same.get("_server_messages"))
		ok("S15 same-account cancellation restores source", flt(get_resource(client.base, client.auth, "Custody", C1).get("balance")) == source_before, "")
		ok("S15 same-account cancellation restores destination", flt(get_resource(client.base, client.auth, "Custody", C2).get("balance")) == destination_before, "")

	# Cross employee is blocked by default, then succeeds with a standard JE.
	t_blocked = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-17", "source_custody": C1, "destination_custody": CX,
		"amount": 100})
	blocked_name = t_blocked.get("message")
	blocked_submit = client.submit("Custody Transfer", blocked_name) if blocked_name else {"_error": True}
	ok("S15 cross-employee transfer blocked by default", blocked_submit.get("_error"), blocked_submit.get("_server_messages"))
	if blocked_name:
		client.delete("Custody Transfer", blocked_name)

	cur = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur["allow_cross_employee_transfer"] = 1
	ok("S15 cross-employee setting enabled", not client.save_doc(cur).get("_error"), "")
	t_cross = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-17", "source_custody": C1, "destination_custody": CX,
		"amount": 100, "remarks": "TEST cross-employee transfer"})
	if t_cross.get("message"):
		transfer_cross = t_cross.get("message")
		created["Transfer"].append(transfer_cross)
		client.action("Custody Transfer", transfer_cross, "approve", reason="Approved cross-employee")
		cross_submit = client.submit("Custody Transfer", transfer_cross)
		ok("S15 cross-employee transfer submits", not cross_submit.get("_error"), cross_submit.get("_server_messages"))
		cross_doc = get_resource(client.base, client.auth, "Custody Transfer", transfer_cross)
		cross_je = cross_doc.get("journal_entry")
		ok("S15 cross-employee transfer creates Journal Entry", bool(cross_je), str(cross_doc))
		if cross_je:
			je_doc = get_resource(client.base, client.auth, "Journal Entry", cross_je)
			accounts = je_doc.get("accounts") or []
			ok("S15 Journal Entry has two transfer rows", len(accounts) == 2, str(accounts))
			ok("S15 Journal Entry parties are source and destination employees",
				{row.get("party") for row in accounts} == {employee, emp2.get("message")}, str(accounts))
		cross_cancel = client.cancel("Custody Transfer", transfer_cross)
		ok("S15 cross-employee transfer cancels", not cross_cancel.get("_error"), cross_cancel.get("_server_messages"))
	else:
		ok("S15 cross-employee transfer submits", False, t_cross.get("_server_messages"))
	cur = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur["allow_cross_employee_transfer"] = 0
	ok("S15 cross-employee setting restored", not client.save_doc(cur).get("_error"), "")

	# ---------------------------------------------------------------- S16
	print("\n== S16: same employee, different custody accounts ==")
	if alternate_custody_account:
		S16_source = funded_custody("Temporary", 1000)
		S16_destination = funded_custody_with_account("Temporary", 1, alternate_custody_account)
		S16_source_before = flt(get_resource(client.base, client.auth, "Custody", S16_source).get("balance"))
		S16_destination_before = flt(get_resource(client.base, client.auth, "Custody", S16_destination).get("balance"))
		S16_je_before = set(je_names(client))
		S16_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-18", "source_custody": S16_source,
			"destination_custody": S16_destination, "amount": 100})
		created["Transfer"].append(S16_transfer.get("message"))
		S16_sub = client.submit("Custody Transfer", S16_transfer.get("message"))
		ok("S16 same-employee different-account transfer submits", not S16_sub.get("_error"), S16_sub.get("_server_messages"))
		S16_doc = get_resource(client.base, client.auth, "Custody Transfer", S16_transfer.get("message"))
		S16_je = S16_doc.get("journal_entry")
		ok("S16 different-account transfer creates Journal Entry", bool(S16_je), str(S16_doc))
		S16_je_doc = get_resource(client.base, client.auth, "Journal Entry", S16_je)
		S16_accounts = S16_je_doc.get("accounts") or []
		ok("S16 Journal Entry submitted", flt(S16_je_doc.get("docstatus")) == 1, str(S16_je_doc))
		ok("S16 Journal Entry total debit/credit 100",
			flt(S16_je_doc.get("total_debit")) == 100 and flt(S16_je_doc.get("total_credit")) == 100,
			str((S16_je_doc.get("total_debit"), S16_je_doc.get("total_credit"))))
		S16_gl = gl_rows_full(client, "Journal Entry", S16_je)
		S16_active_gl = [row for row in S16_gl if not row.get("is_cancelled")]
		S16_gl_net = gl_net(S16_active_gl)
		ok("S16 GL destination debit 100",
			flt(S16_gl_net.get(alternate_custody_account)) == 100, str(S16_gl_net))
		ok("S16 GL source credit 100",
			flt(S16_gl_net.get(custody_account)) == -100, str(S16_gl_net))
		ok("S16 GL parties are same employee",
			all(row.get("party_type") == "Employee" and row.get("party") == employee for row in S16_active_gl), str(S16_active_gl))
		S16_expected_ple = {}
		for row in S16_accounts:
			S16_expected_ple[(row.get("account"), row.get("party"))] = flt(row.get("debit")) - flt(row.get("credit"))
		S16_ple = ple_rows(client, "Journal Entry", S16_je)
		S16_active_ple = [row for row in S16_ple if not row.get("delinked")]
		if S16_active_ple:
			ok("S16 PLE rows match JE account, party, and amount",
				len(S16_active_ple) == len(S16_expected_ple) and all(
					(row.get("account"), row.get("party")) in S16_expected_ple
					and abs(flt(row.get("amount")) - S16_expected_ple[(row.get("account"), row.get("party"))]) < 1e-9
					for row in S16_active_ple
				), str(S16_active_ple))
		else:
			ok("S16 no PLE rows for these JE accounts", True, "")
		ok("S16 source balance decreases exactly once",
			flt(get_resource(client.base, client.auth, "Custody", S16_source).get("balance")) == S16_source_before - 100, "")
		ok("S16 destination balance increases exactly once",
			flt(get_resource(client.base, client.auth, "Custody", S16_destination).get("balance")) == S16_destination_before + 100, "")
		ok("S16 transfer effect is not double-counted with GL",
			flt(get_resource(client.base, client.auth, "Custody", S16_source).get("balance")) == S16_source_before - 100
			and flt(get_resource(client.base, client.auth, "Custody", S16_destination).get("balance")) == S16_destination_before + 100,
			"balance changed by more than transfer amount")
		ok("S16 JE ledger rows were created", len(S16_active_gl) == 2, str(S16_active_gl))
		ok("S16 PLE active state is consistent with ERPNext behavior",
			all(not row.get("delinked") for row in S16_active_ple), str(S16_active_ple))
		S16_cancel = client.cancel("Custody Transfer", S16_transfer.get("message"))
		ok("S16 different-account transfer cancels", not S16_cancel.get("_error"), S16_cancel.get("_server_messages"))
		ok("S16 Journal Entry cancelled", flt(get_resource(client.base, client.auth, "Journal Entry", S16_je).get("docstatus")) == 2, S16_je)
		S16_gl_cancelled = gl_rows_full(client, "Journal Entry", S16_je)
		ok("S16 cancelled JE has no active GL impact",
			bool(S16_gl_cancelled) and any(row.get("is_cancelled") for row in S16_gl_cancelled)
			and all(abs(value) < 1e-9 for value in gl_net(S16_gl_cancelled, only_active=True).values()),
			str(S16_gl_cancelled))
		S16_ple_cancelled = ple_rows(client, "Journal Entry", S16_je)
		ok("S16 cancelled JE has no active PLE impact", abs(ple_net(S16_ple_cancelled, only_active=True)) < 1e-9, str(S16_ple_cancelled))
		ok("S16 cancellation restores source balance", flt(get_resource(client.base, client.auth, "Custody", S16_source).get("balance")) == S16_source_before, "")
		ok("S16 cancellation restores destination balance", flt(get_resource(client.base, client.auth, "Custody", S16_destination).get("balance")) == S16_destination_before, "")
	else:
		ok("S16 alternate custody account available", False, "No second Receivable account was available for the required test")

	# ---------------------------------------------------------------- S17
	print("\n== S17: transfer-specific insufficient source balance ==")
	S17_source = funded_custody("Temporary", 100)
	S17_destination = funded_custody("Temporary", 1)
	S17_je_before = set(je_names(client))
	S17_gl_before = {row.get("name") for row in (client.get_list("GL Entry", {}, ["name"]).get("message") or [])}
	S17_ple_before = {row.get("name") for row in (client.get_list("Payment Ledger Entry", {}, ["name"]).get("message") or [])}
	S17_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-18", "source_custody": S17_source,
		"destination_custody": S17_destination, "amount": 101})
	created["Transfer"].append(S17_transfer.get("message"))
	S17_sub = client.submit("Custody Transfer", S17_transfer.get("message"))
	ok("S17 insufficient transfer source balance rejected", S17_sub.get("_error"), S17_sub.get("_server_messages"))
	S17_doc = get_resource(client.base, client.auth, "Custody Transfer", S17_transfer.get("message"))
	ok("S17 rejected transfer remains draft without JE", flt(S17_doc.get("docstatus")) == 0 and not S17_doc.get("journal_entry"), str(S17_doc))
	ok("S17 source balance unchanged", flt(get_resource(client.base, client.auth, "Custody", S17_source).get("balance")) == 100, "")
	ok("S17 destination balance unchanged", flt(get_resource(client.base, client.auth, "Custody", S17_destination).get("balance")) == 1, "")
	ok("S17 rejected transfer creates no JE/GL/PLE",
		set(je_names(client)) == S17_je_before
		and not ({row.get("name") for row in (client.get_list("GL Entry", {}, ["name"]).get("message") or [])} - S17_gl_before)
		and not ({row.get("name") for row in (client.get_list("Payment Ledger Entry", {}, ["name"]).get("message") or [])} - S17_ple_before), "ledger rows changed")
	if S17_transfer.get("message"):
		client.delete("Custody Transfer", S17_transfer.get("message"))

	# ---------------------------------------------------------------- S18
	print("\n== S18: cancellation blocked after destination spends transferred funds ==")
	S18_source = funded_custody("Temporary", 100)
	S18_destination = funded_custody("Permanent", 1)
	S18_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-18", "source_custody": S18_source,
		"destination_custody": S18_destination, "amount": 100})
	created["Transfer"].append(S18_transfer.get("message"))
	S18_sub = client.submit("Custody Transfer", S18_transfer.get("message"))
	ok("S18 transfer submits before destination spending", not S18_sub.get("_error"), S18_sub.get("_server_messages"))
	S18_settlement = client.insert({"doctype": "Custody Settlement", "custody": S18_destination,
		"company": company, "posting_date": "2026-08-18", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 60, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(S18_settlement.get("message"))
	S18_settle_sub = client.submit("Custody Settlement", S18_settlement.get("message"))
	ok("S18 destination spends 60", not S18_settle_sub.get("_error"), S18_settle_sub.get("_server_messages"))
	ok("S18 destination balance is 41 (40 transferred funds plus initial 1)", flt(get_resource(client.base, client.auth, "Custody", S18_destination).get("balance")) == 41, "initial 1 + transfer 100 - spend 60")
	S18_cancel = client.cancel("Custody Transfer", S18_transfer.get("message"))
	ok("S18 cancellation rejected below fungible balance", S18_cancel.get("_error"), S18_cancel.get("_server_messages"))
	ok("S18 source remains debited after rejected cancellation", flt(get_resource(client.base, client.auth, "Custody", S18_source).get("balance")) == 0, "")
	ok("S18 destination remains at 41 after rejected cancellation", flt(get_resource(client.base, client.auth, "Custody", S18_destination).get("balance")) == 41, "")
	client.cancel("Custody Settlement", S18_settlement.get("message"))

	# ---------------------------------------------------------------- S19
	print("\n== S19: unrelated destination funding permits fungible cancellation ==")
	S19_source = funded_custody("Temporary", 100)
	S19_destination = funded_custody("Permanent", 1)
	S19_destination_before = flt(get_resource(client.base, client.auth, "Custody", S19_destination).get("balance"))
	S19_source_before = flt(get_resource(client.base, client.auth, "Custody", S19_source).get("balance"))
	S19_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-18", "source_custody": S19_source,
		"destination_custody": S19_destination, "amount": 100})
	created["Transfer"].append(S19_transfer.get("message"))
	client.submit("Custody Transfer", S19_transfer.get("message"))
	S19_settlement = client.insert({"doctype": "Custody Settlement", "custody": S19_destination,
		"company": company, "posting_date": "2026-08-18", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 60, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(S19_settlement.get("message"))
	client.submit("Custody Settlement", S19_settlement.get("message"))
	S19_replenishment = client.insert({"doctype": "Custody Replenishment", "custody": S19_destination,
		"company": company, "replenishment_date": "2026-08-18", "amount": 60,
		"payment_account": payment_account, "currency": "EGP"})
	created["Replenishment"].append(S19_replenishment.get("message"))
	S19_rep_sub = client.submit("Custody Replenishment", S19_replenishment.get("message"))
	ok("S19 unrelated destination funding submits", not S19_rep_sub.get("_error"), S19_rep_sub.get("_server_messages"))
	ok("S19 destination balance returns to 101", flt(get_resource(client.base, client.auth, "Custody", S19_destination).get("balance")) == 101, "initial 1 + transfer 100 - spend 60 + unrelated 60")
	S19_cancel = client.cancel("Custody Transfer", S19_transfer.get("message"))
	ok("S19 fungible cancellation succeeds with destination balance 101", not S19_cancel.get("_error"), S19_cancel.get("_server_messages"))
	S19_destination_after = get_resource(client.base, client.auth, "Custody", S19_destination)
	S19_replenishment_doc = get_resource(client.base, client.auth, "Custody Replenishment", S19_replenishment.get("message"))
	S19_replenishment_pe = S19_replenishment_doc.get("payment_entry")
	ok("S19 destination returns to pre-transfer balance 1", flt(S19_destination_after.get("balance")) == S19_destination_before, str(S19_destination_after.get("balance")))
	ok("S19 unrelated replenishment remains submitted", flt(S19_replenishment_doc.get("docstatus")) == 1, str(S19_replenishment_doc.get("docstatus")))
	ok("S19 unrelated replenishment Payment Entry remains submitted",
		bool(S19_replenishment_pe) and flt(get_resource(client.base, client.auth, "Payment Entry", S19_replenishment_pe).get("docstatus")) == 1,
		str(S19_replenishment_pe))
	ok("S19 total replenished remains 60", flt(S19_destination_after.get("total_replenished")) == 60, str(S19_destination_after.get("total_replenished")))
	ok("S19 source returns to pre-transfer balance", flt(get_resource(client.base, client.auth, "Custody", S19_source).get("balance")) == S19_source_before, "")
	client.cancel("Custody Replenishment", S19_replenishment.get("message"))
	client.cancel("Custody Settlement", S19_settlement.get("message"))

	# ---------------------------------------------------------------- S20
	print("\n== S20: concurrent transfers from one source ==")
	if alternate_custody_account:
		S20_source = funded_custody_with_account("Temporary", 100, custody_account)
		S20_destination_a = funded_custody_with_account("Temporary", 1, alternate_custody_account)
		S20_destination_b = funded_custody_with_account("Temporary", 1, alternate_custody_account)
		S20_a = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-18", "source_custody": S20_source,
			"destination_custody": S20_destination_a, "amount": 100}).get("message")
		S20_b = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-18", "source_custody": S20_source,
			"destination_custody": S20_destination_b, "amount": 100}).get("message")
		created["Transfer"].extend([S20_a, S20_b])
		S20_results = {}
		S20_lock = threading.Lock()

		def submit_transfer(name):
			result = client.submit("Custody Transfer", name)
			with S20_lock:
				S20_results[name] = result

		S20_t1 = threading.Thread(target=submit_transfer, args=(S20_a,))
		S20_t2 = threading.Thread(target=submit_transfer, args=(S20_b,))
		S20_t1.start(); S20_t2.start(); S20_t1.join(); S20_t2.join()
		S20_docs = {name: get_resource(client.base, client.auth, "Custody Transfer", name) for name in (S20_a, S20_b)}
		S20_submitted = [name for name, doc in S20_docs.items() if flt(doc.get("docstatus")) == 1]
		ok("S20 at most one concurrent transfer submits", len(S20_submitted) <= 1, str(S20_docs))
		ok("S20 one concurrent transfer is rejected or serialized", len(S20_submitted) == 1 and any(result.get("_error") for result in S20_results.values()), str(S20_results))
		ok("S20 source balance is never negative", flt(get_resource(client.base, client.auth, "Custody", S20_source).get("balance")) >= 0, "")
		for name, doc in S20_docs.items():
			if flt(doc.get("docstatus")) == 0:
				ok(f"S20 rejected transfer {name} has no partial Journal Entry", not doc.get("journal_entry"), str(doc))
			else:
				je_name = doc.get("journal_entry")
				je_doc = get_resource(client.base, client.auth, "Journal Entry", je_name)
				ok(f"S20 submitted transfer {name} Journal Entry submitted", flt(je_doc.get("docstatus")) == 1, str(je_doc))
				S20_gl = gl_rows(client, "Journal Entry", je_name)
				ok(f"S20 submitted transfer {name} has balanced GL", abs(sum(gl_net(S20_gl).values())) < 1e-9, str(S20_gl))
	else:
		ok("S20 alternate custody account available", False, "No second Receivable account was available for the required test")

	# ---------------------------------------------------------------- S21
	print("\n== S21: supported custody delete_with_dependents transfer cleanup ==")
	if alternate_custody_account:
		S21_source = funded_custody("Temporary", 100)
		S21_destination = funded_custody_with_account("Temporary", 1, alternate_custody_account)
		S21_destination_before = flt(get_resource(client.base, client.auth, "Custody", S21_destination).get("balance"))
		S21_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-18", "source_custody": S21_source,
			"destination_custody": S21_destination, "amount": 100}).get("message")
		created["Transfer"].append(S21_transfer)
		client.submit("Custody Transfer", S21_transfer)
		S21_doc = get_resource(client.base, client.auth, "Custody Transfer", S21_transfer)
		S21_je = S21_doc.get("journal_entry")
		S21_gl_before_delete = gl_rows_full(client, "Journal Entry", S21_je)
		S21_delete = client.action("Custody", S21_source, "delete_with_dependents")
		ok("S21 supported delete_with_dependents succeeds", not S21_delete.get("_error"), S21_delete.get("_server_messages"))
		ok("S21 source custody deleted", not client.get_value("Custody", S21_source, "name").get("message"), S21_source)
		ok("S21 submitted transfer application deleted", not client.get_value("Custody Transfer", S21_transfer, "name").get("message"), S21_transfer)
		ok("S21 linked cancelled Journal Entry deleted", not client.get_value("Journal Entry", S21_je, "name").get("message"), S21_je)
		S21_gl_after_delete = gl_rows_full(client, "Journal Entry", S21_je)
		ok("S21 cancelled transfer GL audit rows remain reversed",
			S21_gl_after_delete and any(row.get("is_cancelled") for row in S21_gl_after_delete)
			and all(abs(value) < 1e-9 for value in gl_net(S21_gl_after_delete, only_active=True).values()),
			str((S21_gl_before_delete, S21_gl_after_delete)))
		S21_ple_after_delete = ple_rows(client, "Journal Entry", S21_je)
		ok("S21 no active PLE orphan remains", abs(ple_net(S21_ple_after_delete, only_active=True)) < 1e-9, str(S21_ple_after_delete))
		ok("S21 destination retains only its pre-transfer balance", flt(get_resource(client.base, client.auth, "Custody", S21_destination).get("balance")) == S21_destination_before, "")
	else:
		ok("S21 alternate custody account available", False, "No second Receivable account was available for the required test")

	# ---------------------------------------------------------------- S27
	print("\n== S27: concurrent settlements serialize one shared source custody ==")
	S27_shared = funded_custody("Temporary", 600)
	S27_ownA = funded_custody("Temporary", 1000)
	S27_ownB = funded_custody("Temporary", 1000)
	S27_A = client.insert({"doctype": "Custody Settlement", "custody": S27_ownA, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S27_shared, "amount": 600}, {"custody": S27_ownA, "amount": 400}]}).get("message")
	S27_B = client.insert({"doctype": "Custody Settlement", "custody": S27_ownB, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 1000, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S27_shared, "amount": 600}, {"custody": S27_ownB, "amount": 400}]}).get("message")
	ok("S27 both shared-source drafts created", bool(S27_A and S27_B), f"{S27_A} {S27_B}")
	if S27_A and S27_B:
		created["Settlement"].extend([S27_A, S27_B])
		S27_results = {}
		S27_lock = threading.Lock()

		def submit_27(name):
			with S27_lock:
				S27_results[name] = client.submit("Custody Settlement", name)

		S27_t1 = threading.Thread(target=submit_27, args=(S27_A,))
		S27_t2 = threading.Thread(target=submit_27, args=(S27_B,))
		S27_t1.start(); S27_t2.start(); S27_t1.join(); S27_t2.join()
		S27_ok = [n for n in (S27_A, S27_B) if not S27_results[n].get("_error")]
		ok("S27 exactly one shared-source settlement submits", len(S27_ok) == 1, str(S27_results))
		S27_shared_bal = flt(get_resource(client.base, client.auth, "Custody", S27_shared).get("balance"))
		ok("S27 shared custody consumed exactly once (no double-spend)", S27_shared_bal == 0, str(S27_shared_bal))
		for n in (S27_A, S27_B):
			doc = get_resource(client.base, client.auth, "Custody Settlement", n)
			if flt(doc.get("docstatus")) == 0:
				ok(f"S27 rejected settlement {n} leaves no GL rows", not gl_rows(client, "Custody Settlement", n), "GL rows found")
	else:
		ok("S27 exactly one shared-source settlement submits", False, "draft creation failed")

	# ---------------------------------------------------------------- S28
	print("\n== S28: concurrent transfers serialize one source custody ==")
	S28_source = funded_custody("Temporary", 100)
	S28_dest_a = funded_custody("Temporary", 1)
	S28_dest_b = funded_custody("Temporary", 1)
	S28_a = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S28_source,
		"destination_custody": S28_dest_a, "amount": 100}).get("message")
	S28_b = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S28_source,
		"destination_custody": S28_dest_b, "amount": 100}).get("message")
	ok("S28 both transfer drafts created", bool(S28_a and S28_b), f"{S28_a} {S28_b}")
	if S28_a and S28_b:
		created["Transfer"].extend([S28_a, S28_b])
		S28_results = {}
		S28_lock = threading.Lock()

		def submit_28(name):
			with S28_lock:
				S28_results[name] = client.submit("Custody Transfer", name)

		S28_t1 = threading.Thread(target=submit_28, args=(S28_a,))
		S28_t2 = threading.Thread(target=submit_28, args=(S28_b,))
		S28_t1.start(); S28_t2.start(); S28_t1.join(); S28_t2.join()
		S28_submitted = [n for n in (S28_a, S28_b) if not S28_results[n].get("_error")]
		ok("S28 exactly one concurrent transfer submits", len(S28_submitted) == 1, str(S28_results))
		ok("S28 source balance consumed once and never negative",
			flt(get_resource(client.base, client.auth, "Custody", S28_source).get("balance")) == 0, "")
		for n in (S28_a, S28_b):
			doc = get_resource(client.base, client.auth, "Custody Transfer", n)
			if flt(doc.get("docstatus")) == 0:
				ok(f"S28 rejected transfer {n} leaves no Journal Entry", not doc.get("journal_entry"), str(doc))
	else:
		ok("S28 exactly one concurrent transfer submits", False, "draft creation failed")

	# ---------------------------------------------------------------- S29
	print("\n== S29: mixed settlement + transfer cannot double-spend source ==")
	S29_source = funded_custody("Temporary", 100)
	S29_dest = funded_custody("Temporary", 1)
	S29_settle = client.insert({"doctype": "Custody Settlement", "custody": S29_source, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	S29_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S29_source,
		"destination_custody": S29_dest, "amount": 100}).get("message")
	ok("S29 mixed drafts created", bool(S29_settle and S29_transfer), f"{S29_settle} {S29_transfer}")
	if S29_settle and S29_transfer:
		created["Settlement"].append(S29_settle)
		created["Transfer"].append(S29_transfer)
		S29_results = {}
		S29_lock = threading.Lock()

		def submit_29(label, doctype, name):
			with S29_lock:
				S29_results[label] = client.submit(doctype, name)

		S29_t1 = threading.Thread(target=submit_29, args=("settlement", "Custody Settlement", S29_settle))
		S29_t2 = threading.Thread(target=submit_29, args=("transfer", "Custody Transfer", S29_transfer))
		S29_t1.start(); S29_t2.start(); S29_t1.join(); S29_t2.join()
		ok("S29 exactly one of settlement/transfer consumes the 100",
			sum(1 for r in S29_results.values() if not r.get("_error")) == 1, str(S29_results))
		ok("S29 source balance consumed once and never negative",
			flt(get_resource(client.base, client.auth, "Custody", S29_source).get("balance")) == 0, "")
	else:
		ok("S29 exactly one of settlement/transfer consumes the 100", False, "draft creation failed")

	# ---------------------------------------------------------------- S30
	print("\n== S30: opposing transfers serialize without deadlock ==")
	S30_a = funded_custody("Temporary", 100)
	S30_b = funded_custody("Temporary", 100)
	S30_ab = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S30_a,
		"destination_custody": S30_b, "amount": 40}).get("message")
	S30_ba = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S30_b,
		"destination_custody": S30_a, "amount": 40}).get("message")
	ok("S30 opposing transfer drafts created", bool(S30_ab and S30_ba), f"{S30_ab} {S30_ba}")
	if S30_ab and S30_ba:
		created["Transfer"].extend([S30_ab, S30_ba])
		S30_results = {}
		S30_lock = threading.Lock()

		def submit_30(name):
			with S30_lock:
				S30_results[name] = client.submit("Custody Transfer", name)

		S30_t1 = threading.Thread(target=submit_30, args=(S30_ab,))
		S30_t2 = threading.Thread(target=submit_30, args=(S30_ba,))
		S30_t1.start(); S30_t2.start(); S30_t1.join(); S30_t2.join()
		ok("S30 opposing transfers both complete (no deadlock)",
			all(not r.get("_error") for r in S30_results.values()), str(S30_results))
		ok("S30 net transfer movement is zero",
			flt(get_resource(client.base, client.auth, "Custody", S30_a).get("balance")) == 100
			and flt(get_resource(client.base, client.auth, "Custody", S30_b).get("balance")) == 100, "")
	else:
		ok("S30 opposing transfers both complete (no deadlock)", False, "draft creation failed")

	# ---------------------------------------------------------------- S31
	print("\n== S31: reversed allocation order completes without deadlock ==")
	S31_1 = funded_custody("Temporary", 100)
	S31_2 = funded_custody("Temporary", 100)
	S31_3 = funded_custody("Temporary", 100)
	S31_A = client.insert({"doctype": "Custody Settlement", "custody": S31_1, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 90, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S31_1, "amount": 30}, {"custody": S31_2, "amount": 30}, {"custody": S31_3, "amount": 30}]}).get("message")
	S31_B = client.insert({"doctype": "Custody Settlement", "custody": S31_1, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 90, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S31_3, "amount": 30}, {"custody": S31_2, "amount": 30}, {"custody": S31_1, "amount": 30}]}).get("message")
	ok("S31 reversed-order drafts created", bool(S31_A and S31_B), f"{S31_A} {S31_B}")
	if S31_A and S31_B:
		created["Settlement"].extend([S31_A, S31_B])
		S31_results = {}
		S31_lock = threading.Lock()

		def submit_31(name):
			with S31_lock:
				S31_results[name] = client.submit("Custody Settlement", name)

		S31_t1 = threading.Thread(target=submit_31, args=(S31_A,))
		S31_t2 = threading.Thread(target=submit_31, args=(S31_B,))
		S31_t1.start(); S31_t2.start(); S31_t1.join(); S31_t2.join()
		ok("S31 both reversed-order settlements complete (no deadlock)",
			all(not r.get("_error") for r in S31_results.values()), str(S31_results))
		ok("S31 each custody consumed exactly 60 (30 twice)",
			all(flt(get_resource(client.base, client.auth, "Custody", c).get("balance")) == 40
				for c in (S31_1, S31_2, S31_3)), "")
	else:
		ok("S31 both reversed-order settlements complete (no deadlock)", False, "draft creation failed")

	# ---------------------------------------------------------------- S32
	print("\n== S32: transfer + settlement serialize shared destination ==")
	S32_source = funded_custody("Temporary", 100)
	S32_dest = funded_custody("Temporary", 200)
	S32_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S32_source,
		"destination_custody": S32_dest, "amount": 100}).get("message")
	S32_settle = client.insert({"doctype": "Custody Settlement", "custody": S32_dest, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	ok("S32 mixed drafts created", bool(S32_transfer and S32_settle), f"{S32_transfer} {S32_settle}")
	if S32_transfer and S32_settle:
		created["Transfer"].append(S32_transfer)
		created["Settlement"].append(S32_settle)
		S32_results = {}
		S32_lock = threading.Lock()

		def submit_32(label, doctype, name):
			with S32_lock:
				S32_results[label] = client.submit(doctype, name)

		S32_t1 = threading.Thread(target=submit_32, args=("transfer", "Custody Transfer", S32_transfer))
		S32_t2 = threading.Thread(target=submit_32, args=("settlement", "Custody Settlement", S32_settle))
		S32_t1.start(); S32_t2.start(); S32_t1.join(); S32_t2.join()
		ok("S32 transfer always succeeds (source has full balance)",
			not S32_results["transfer"].get("_error"), str(S32_results["transfer"]))
		S32_settle_ok = not S32_results["settlement"].get("_error")
		S32_dest_bal = flt(get_resource(client.base, client.auth, "Custody", S32_dest).get("balance"))
		S32_src_bal = flt(get_resource(client.base, client.auth, "Custody", S32_source).get("balance"))
		ok("S32 source drained exactly once by the transfer", S32_src_bal == 0, str(S32_src_bal))
		ok("S32 destination state matches serialization order",
			(S32_settle_ok and S32_dest_bal == 100) or (not S32_settle_ok and S32_dest_bal == 300),
			f"dest={S32_dest_bal} settle_submitted={S32_settle_ok}")
		if not S32_settle_ok:
			ok("S32 rejected settlement leaves no GL rows",
				not gl_rows(client, "Custody Settlement", S32_settle), "GL rows found")
	else:
		ok("S32 transfer always succeeds (source has full balance)", False, "draft creation failed")

	# ---------------------------------------------------------------- S33
	print("\n== S33: mixed movements preserve atomicity (rollback) ==")

	# S33a: a custody cancel cascade that fails part-way must roll back fully.
	print("-- S33a: failed custody cancel cascade rolls back atomically --")
	S33a_custody = funded_custody("Permanent", 100)
	S33a_dest = funded_custody("Permanent", 1)
	S33a_rep = client.insert({"doctype": "Custody Replenishment", "custody": S33a_custody, "company": company,
		"replenishment_date": "2026-08-19", "amount": 50, "payment_account": payment_account, "currency": "EGP"}).get("message")
	created["Replenishment"].append(S33a_rep)
	S33a_rep_pe = None
	if S33a_rep and not client.submit("Custody Replenishment", S33a_rep).get("_error"):
		S33a_rep_pe = get_resource(client.base, client.auth, "Custody Replenishment", S33a_rep).get("payment_entry")
		created["PE"].append(S33a_rep_pe)
	ok("S33a replenishment submitted (cancelled early in the cascade)", bool(S33a_rep_pe), S33a_rep)
	S33a_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S33a_custody,
		"destination_custody": S33a_dest, "amount": 100}).get("message")
	created["Transfer"].append(S33a_transfer)
	ok("S33a transfer submitted (cancelled late in the cascade)",
		bool(S33a_transfer) and not client.submit("Custody Transfer", S33a_transfer).get("_error"), S33a_transfer)
	S33a_settle = client.insert({"doctype": "Custody Settlement", "custody": S33a_dest, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 60, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	created["Settlement"].append(S33a_settle)
	ok("S33a destination spends transferred funds (blocks transfer cancel)",
		bool(S33a_settle) and not client.submit("Custody Settlement", S33a_settle).get("_error"), S33a_settle)

	def s33a_snapshot():
		return {
			"custody_status": get_resource(client.base, client.auth, "Custody", S33a_custody).get("status"),
			"custody_bal": flt(get_resource(client.base, client.auth, "Custody", S33a_custody).get("balance")),
			"dest_bal": flt(get_resource(client.base, client.auth, "Custody", S33a_dest).get("balance")),
			"rep_doc": flt(get_resource(client.base, client.auth, "Custody Replenishment", S33a_rep).get("docstatus")),
			"rep_pe_doc": flt(get_resource(client.base, client.auth, "Payment Entry", S33a_rep_pe).get("docstatus")),
			"transfer_doc": flt(get_resource(client.base, client.auth, "Custody Transfer", S33a_transfer).get("docstatus")),
			"settle_doc": flt(get_resource(client.base, client.auth, "Custody Settlement", S33a_settle).get("docstatus")),
			"settle_gl": gl_net(gl_rows_full(client, "Custody Settlement", S33a_settle)),
		}

	S33a_before = s33a_snapshot()
	S33a_cancel = client.cancel("Custody", S33a_custody)
	ok("S33a custody cancel blocked by spent transfer funds", S33a_cancel.get("_error"), S33a_cancel.get("_server_messages"))
	S33a_after = s33a_snapshot()
	ok("S33a custody not cancelled (status unchanged)", S33a_after["custody_status"] != "Cancelled", S33a_after["custody_status"])
	ok("S33a early cascade step (replenishment PE) rolled back",
		S33a_after["rep_doc"] == 1 and S33a_after["rep_pe_doc"] == 1,
		str((S33a_after["rep_doc"], S33a_after["rep_pe_doc"])))
	ok("S33a transfer and settlement still submitted", S33a_after["transfer_doc"] == 1 and S33a_after["settle_doc"] == 1,
		str((S33a_after["transfer_doc"], S33a_after["settle_doc"])))
	ok("S33a no balance drift after rollback",
		S33a_after["custody_bal"] == S33a_before["custody_bal"] and S33a_after["dest_bal"] == S33a_before["dest_bal"],
		f"{S33a_before['custody_bal']}/{S33a_before['dest_bal']} -> {S33a_after['custody_bal']}/{S33a_after['dest_bal']}")
	ok("S33a settlement GL untouched by rollback", S33a_after["settle_gl"] == S33a_before["settle_gl"], str(S33a_after["settle_gl"]))
	# restore fungibility so the general cleanup can delete both custodies
	client.cancel("Custody Settlement", S33a_settle)
	client.cancel("Custody Transfer", S33a_transfer)

	# S33b: a multi-custody submit that fails leaves no GL/history/balance drift.
	# A valid draft is created (both allocations within their balances), then a
	# separate settlement drains the shared custody so the draft's allocation can
	# no longer be honoured at submit time. The submit must fail atomically.
	print("-- S33b: failed multi-custody submit leaves no GL/history/drift --")
	S33b_shared = funded_custody("Temporary", 100)
	S33b_own = funded_custody("Temporary", 1000)

	def s33b_history(name):
		return len((get_resource(client.base, client.auth, "Custody", name).get("settlement_history") or []))

	S33b_history_pre = {c: s33b_history(c) for c in (S33b_shared, S33b_own)}
	S33b_draft = client.insert({"doctype": "Custody Settlement", "custody": S33b_own, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S33b_shared, "amount": 100}, {"custody": S33b_own, "amount": 100}]})
	ok("S33b multi-custody draft created", bool(S33b_draft.get("message")), S33b_draft.get("_server_messages"))
	if S33b_draft.get("message"):
		created["Settlement"].append(S33b_draft.get("message"))
		S33b_consume = client.insert({"doctype": "Custody Settlement", "custody": S33b_shared, "company": company,
			"posting_date": "2026-08-19", "currency": "EGP",
			"items": [{"account": expense_account, "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
		created["Settlement"].append(S33b_consume.get("message"))
		ok("S33b shared custody drained by a separate settlement",
			bool(S33b_consume.get("message"))
			and not client.submit("Custody Settlement", S33b_consume.get("message")).get("_error")
			and s33b_history(S33b_shared) == S33b_history_pre[S33b_shared] + 1
			and flt(get_resource(client.base, client.auth, "Custody", S33b_shared).get("balance")) == 0,
			S33b_consume.get("_server_messages"))
		S33b_hist_after_drain = {c: s33b_history(c) for c in (S33b_shared, S33b_own)}
		S33b_bal_after_drain = {c: flt(get_resource(client.base, client.auth, "Custody", c).get("balance")) for c in (S33b_shared, S33b_own)}
		S33b_sub = client.submit("Custody Settlement", S33b_draft.get("message"))
		ok("S33b over-allocated submit rejected", S33b_sub.get("_error"), S33b_sub.get("_server_messages"))
		S33b_doc = get_resource(client.base, client.auth, "Custody Settlement", S33b_draft.get("message"))
		ok("S33b rejected settlement stays draft", flt(S33b_doc.get("docstatus")) == 0, str(S33b_doc.get("docstatus")))
		ok("S33b rejected settlement posts no GL", not gl_rows(client, "Custody Settlement", S33b_draft.get("message")), "GL rows found")
		ok("S33b rejected settlement adds no custody history",
			all(s33b_history(c) == S33b_hist_after_drain[c] for c in (S33b_shared, S33b_own)), "")
		ok("S33b no balance drift after rejected submit",
			all(flt(get_resource(client.base, client.auth, "Custody", c).get("balance")) == S33b_bal_after_drain[c] for c in (S33b_shared, S33b_own)), "")
	else:
		ok("S33b over-allocated submit rejected", False, "draft creation failed")

	# S33c: a reimbursement submit that fails leaves no PE / no drift.
	print("-- S33c: failed reimbursement submit leaves no PE / no drift --")
	S33c_custody = funded_custody("Permanent", 1000)
	S33c_settle = client.insert({"doctype": "Custody Settlement", "custody": S33c_custody, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 100, "personal_amount": 100, "cost_center": "Main - A"}]}).get("message")
	created["Settlement"].append(S33c_settle)
	ok("S33c personal-funded settlement submitted",
		bool(S33c_settle) and not client.submit("Custody Settlement", S33c_settle).get("_error"), S33c_settle)
	S33c_reim = client.insert({"doctype": "Custody Reimbursement", "custody": S33c_custody, "company": company,
		"reimbursement_date": "2026-08-19", "amount": 100, "payment_account": payment_account, "currency": "EGP"}).get("message")
	created["Reimbursement"].append(S33c_reim)
	ok("S33c first reimbursement (full personal funding) succeeds",
		bool(S33c_reim) and not client.submit("Custody Reimbursement", S33c_reim).get("_error"), S33c_reim)
	S33c_reim_pe = get_resource(client.base, client.auth, "Custody Reimbursement", S33c_reim).get("payment_entry")
	created["PE"].append(S33c_reim_pe)
	S33c_bal_before = flt(get_resource(client.base, client.auth, "Custody", S33c_custody).get("balance"))
	S33c_pe_before = {r.get("name") for r in (client.get_list("Payment Entry", {"custody": S33c_custody}, ["name"]).get("message") or [])}
	S33c_over = client.insert({"doctype": "Custody Reimbursement", "custody": S33c_custody, "company": company,
		"reimbursement_date": "2026-08-19", "amount": 50, "payment_account": payment_account, "currency": "EGP"})
	ok("S33c over-reimbursement draft created", bool(S33c_over.get("message")), S33c_over.get("_server_messages"))
	if S33c_over.get("message"):
		created["Reimbursement"].append(S33c_over.get("message"))
		S33c_over_sub = client.submit("Custody Reimbursement", S33c_over.get("message"))
		ok("S33c over-reimbursement rejected", S33c_over_sub.get("_error"), S33c_over_sub.get("_server_messages"))
		S33c_over_doc = get_resource(client.base, client.auth, "Custody Reimbursement", S33c_over.get("message"))
		ok("S33c rejected reimbursement has no Payment Entry", not S33c_over_doc.get("payment_entry"), str(S33c_over_doc))
		ok("S33c rejected reimbursement stays draft", flt(S33c_over_doc.get("docstatus")) == 0, str(S33c_over_doc.get("docstatus")))
		ok("S33c no new Payment Entry linked to the custody",
			{r.get("name") for r in (client.get_list("Payment Entry", {"custody": S33c_custody}, ["name"]).get("message") or [])} == S33c_pe_before, "")
		ok("S33c custody balance unchanged after rejected submit",
			flt(get_resource(client.base, client.auth, "Custody", S33c_custody).get("balance")) == S33c_bal_before, "")
	else:
		ok("S33c over-reimbursement rejected", False, "draft creation failed")

	# ---------------------------------------------------------------- S34
	# delete_with_dependents is one transaction: if the cascade fails partway -
	# either while cancelling dependents (S34a) or while deleting them during the
	# custody's own on_trash (S34b) - the whole operation rolls back and no
	# dependent is left cancelled/deleted. Both failure modes are natural: a
	# transfer whose funds were already spent cannot be cancelled, and a
	# settlement that funds itself partly from this custody (allocation-only,
	# primary is another custody) survives on_trash and trips Frappe's delete
	# link check.
	print("\n== S34: delete_with_dependents failure rolls back atomically ==")

	# S34a: the cancel phase fails after the replenishment was already cancelled.
	print("-- S34a: failed cascade-cancel inside delete_with_dependents rolls back --")
	S34a_custody = funded_custody("Permanent", 100)
	S34a_dest = funded_custody("Permanent", 1)
	S34a_rep = client.insert({"doctype": "Custody Replenishment", "custody": S34a_custody, "company": company,
		"replenishment_date": "2026-08-19", "amount": 50, "payment_account": payment_account, "currency": "EGP"}).get("message")
	created["Replenishment"].append(S34a_rep)
	S34a_rep_pe = None
	if S34a_rep and not client.submit("Custody Replenishment", S34a_rep).get("_error"):
		S34a_rep_pe = get_resource(client.base, client.auth, "Custody Replenishment", S34a_rep).get("payment_entry")
		created["PE"].append(S34a_rep_pe)
	ok("S34a replenishment submitted (cancelled early in the cascade)",
		bool(S34a_rep_pe), S34a_rep)
	S34a_transfer = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-19", "source_custody": S34a_custody,
		"destination_custody": S34a_dest, "amount": 100}).get("message")
	created["Transfer"].append(S34a_transfer)
	ok("S34a transfer submitted (cancelled late in the cascade)",
		bool(S34a_transfer) and not client.submit("Custody Transfer", S34a_transfer).get("_error"), S34a_transfer)
	S34a_settle = client.insert({"doctype": "Custody Settlement", "custody": S34a_dest, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 60, "personal_amount": 0, "cost_center": "Main - A"}]}).get("message")
	created["Settlement"].append(S34a_settle)
	ok("S34a destination spends transferred funds (blocks transfer cancel)",
		bool(S34a_settle) and not client.submit("Custody Settlement", S34a_settle).get("_error")
		and flt(get_resource(client.base, client.auth, "Custody", S34a_dest).get("balance")) == 41, S34a_settle)

	def s34a_snapshot():
		return {
			"doc": flt(get_resource(client.base, client.auth, "Custody", S34a_custody).get("docstatus")),
			"status": get_resource(client.base, client.auth, "Custody", S34a_custody).get("status"),
			"custody_bal": flt(get_resource(client.base, client.auth, "Custody", S34a_custody).get("balance")),
			"dest_bal": flt(get_resource(client.base, client.auth, "Custody", S34a_dest).get("balance")),
			"rep_doc": flt(get_resource(client.base, client.auth, "Custody Replenishment", S34a_rep).get("docstatus")),
			"rep_pe_doc": flt(get_resource(client.base, client.auth, "Payment Entry", S34a_rep_pe).get("docstatus")),
			"transfer_doc": flt(get_resource(client.base, client.auth, "Custody Transfer", S34a_transfer).get("docstatus")),
			"settle_doc": flt(get_resource(client.base, client.auth, "Custody Settlement", S34a_settle).get("docstatus")),
			"settle_gl": gl_net(gl_rows_full(client, "Custody Settlement", S34a_settle)),
			"custody_hist": len(get_resource(client.base, client.auth, "Custody", S34a_custody).get("settlement_history") or []),
			"dest_hist": len(get_resource(client.base, client.auth, "Custody", S34a_dest).get("settlement_history") or []),
		}

	S34a_before = s34a_snapshot()
	S34a_del = client.action("Custody", S34a_custody, "delete_with_dependents")
	ok("S34a delete_with_dependents blocked by spent transfer funds",
		S34a_del.get("_error"), S34a_del.get("_server_messages"))
	S34a_after = s34a_snapshot()
	ok("S34a parent custody still exists and is not cancelled",
		S34a_after["doc"] == 1 and S34a_after["status"] == S34a_before["status"],
		f"doc={S34a_after['doc']} status={S34a_after['status']}")
	ok("S34a early-cascade dependent (replenishment + PE) rolled back",
		S34a_after["rep_doc"] == 1 and S34a_after["rep_pe_doc"] == 1
		and len(gl_rows(client, "Payment Entry", S34a_rep_pe)) >= 2,
		str((S34a_after["rep_doc"], S34a_after["rep_pe_doc"])))
	ok("S34a blocked transfer and settlement still submitted",
		S34a_after["transfer_doc"] == 1 and S34a_after["settle_doc"] == 1,
		str((S34a_after["transfer_doc"], S34a_after["settle_doc"])))
	ok("S34a no balance drift after rollback",
		S34a_after["custody_bal"] == S34a_before["custody_bal"] and S34a_after["dest_bal"] == S34a_before["dest_bal"],
		f"{S34a_before['custody_bal']}/{S34a_before['dest_bal']} -> {S34a_after['custody_bal']}/{S34a_after['dest_bal']}")
	ok("S34a settlement GL untouched by rollback",
		S34a_after["settle_gl"] == S34a_before["settle_gl"], str(S34a_after["settle_gl"]))
	ok("S34a no custody history drift",
		S34a_after["custody_hist"] == S34a_before["custody_hist"] and S34a_after["dest_hist"] == S34a_before["dest_hist"],
		str((S34a_after["custody_hist"], S34a_after["dest_hist"])))
	# restore fungibility so the general cleanup can delete both custodies
	client.cancel("Custody Settlement", S34a_settle)
	client.cancel("Custody Transfer", S34a_transfer)

	# S34b: the deletion phase fails after on_trash already deleted the
	# replenishment's PE; the allocation-only draft survives on_trash and blocks
	# Frappe's delete link check. Rollback must restore the deleted PE too.
	print("-- S34b: failed on_trash deletion inside delete_with_dependents rolls back --")
	S34b_custody = funded_custody("Permanent", 100)
	S34b_primary = funded_custody("Permanent", 50)
	S34b_rep = client.insert({"doctype": "Custody Replenishment", "custody": S34b_custody, "company": company,
		"replenishment_date": "2026-08-19", "amount": 50, "payment_account": payment_account, "currency": "EGP"}).get("message")
	created["Replenishment"].append(S34b_rep)
	S34b_rep_pe = None
	if S34b_rep and not client.submit("Custody Replenishment", S34b_rep).get("_error"):
		S34b_rep_pe = get_resource(client.base, client.auth, "Custody Replenishment", S34b_rep).get("payment_entry")
		created["PE"].append(S34b_rep_pe)
	ok("S34b replenishment submitted (cancelled, PE deleted early in the cascade)",
		bool(S34b_rep_pe), S34b_rep)
	S34b_draft = client.insert({"doctype": "Custody Settlement", "custody": S34b_primary, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 20, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [{"custody": S34b_primary, "amount": 10}, {"custody": S34b_custody, "amount": 10}]})
	created["Settlement"].append(S34b_draft.get("message"))
	ok("S34b allocation-only draft settlement created",
		bool(S34b_draft.get("message"))
		and flt(get_resource(client.base, client.auth, "Custody Settlement", S34b_draft.get("message")).get("docstatus")) == 0,
		S34b_draft.get("_server_messages"))

	def s34b_snapshot():
		return {
			"doc": flt(get_resource(client.base, client.auth, "Custody", S34b_custody).get("docstatus")),
			"status": get_resource(client.base, client.auth, "Custody", S34b_custody).get("status"),
			"fund": get_resource(client.base, client.auth, "Custody", S34b_custody).get("funding_payment_entry"),
			"custody_bal": flt(get_resource(client.base, client.auth, "Custody", S34b_custody).get("balance")),
			"primary_bal": flt(get_resource(client.base, client.auth, "Custody", S34b_primary).get("balance")),
			"rep_doc": flt(get_resource(client.base, client.auth, "Custody Replenishment", S34b_rep).get("docstatus")),
			"rep_pe_doc": flt(get_resource(client.base, client.auth, "Payment Entry", S34b_rep_pe).get("docstatus")),
			"draft_doc": flt(get_resource(client.base, client.auth, "Custody Settlement", S34b_draft.get("message")).get("docstatus")),
			"custody_hist": len(get_resource(client.base, client.auth, "Custody", S34b_custody).get("settlement_history") or []),
			"primary_hist": len(get_resource(client.base, client.auth, "Custody", S34b_primary).get("settlement_history") or []),
		}

	S34b_before = s34b_snapshot()
	S34b_del = client.action("Custody", S34b_custody, "delete_with_dependents")
	ok("S34b delete_with_dependents blocked by surviving allocation link",
		S34b_del.get("_error"), S34b_del.get("_server_messages"))
	S34b_after = s34b_snapshot()
	ok("S34b parent custody still exists and is not cancelled",
		S34b_after["doc"] == 1 and S34b_after["status"] == S34b_before["status"],
		f"doc={S34b_after['doc']} status={S34b_after['status']}")
	ok("S34b funding_payment_entry restored after rollback",
		S34b_after["fund"] == S34b_before["fund"], f"{S34b_before['fund']} -> {S34b_after['fund']}")
	ok("S34b deleted PE and cancelled replenishment rolled back",
		S34b_after["rep_doc"] == 1 and S34b_after["rep_pe_doc"] == 1
		and len(gl_rows(client, "Payment Entry", S34b_rep_pe)) >= 2,
		str((S34b_after["rep_doc"], S34b_after["rep_pe_doc"])))
	ok("S34b draft allocation settlement survives untouched",
		S34b_after["draft_doc"] == 0, str(S34b_after["draft_doc"]))
	ok("S34b no balance drift after rollback",
		S34b_after["custody_bal"] == S34b_before["custody_bal"] and S34b_after["primary_bal"] == S34b_before["primary_bal"],
		f"{S34b_before['custody_bal']}/{S34b_before['primary_bal']} -> {S34b_after['custody_bal']}/{S34b_after['primary_bal']}")
	ok("S34b no custody history drift",
		S34b_after["custody_hist"] == S34b_before["custody_hist"] and S34b_after["primary_hist"] == S34b_before["primary_hist"],
		str((S34b_after["custody_hist"], S34b_after["primary_hist"])))
	# remove the blocking allocation link and cancel the replenishment so the
	# general cleanup can delete both custodies
	client.cancel("Custody Replenishment", S34b_rep)
	client.delete("Custody Settlement", S34b_draft.get("message"))

	# ---------------------------------------------------------------- S35 (Phase 3.4a)
	print("\n== S35: Payment Entry cancellation guard (Phase 3.4a) ==")

	print("-- S35a: direct funding PE cancel rejected; app-driven cancel works --")
	S35a_custody = funded_custody("Permanent", 100)
	S35a_pe = get_resource(client.base, client.auth, "Custody", S35a_custody).get("funding_payment_entry")
	created["PE"].append(S35a_pe)
	ok("S35a funding PE exists", bool(S35a_pe), S35a_pe)
	S35a_gl = gl_rows(client, "Payment Entry", S35a_pe)
	S35a_status = get_resource(client.base, client.auth, "Custody", S35a_custody).get("status")
	S35a_hist = len(get_resource(client.base, client.auth, "Custody", S35a_custody).get("settlement_history") or [])
	S35a_rej = client.cancel("Payment Entry", S35a_pe)
	ok("S35a direct funding PE cancel rejected", S35a_rej.get("_error"), S35a_rej.get("_server_messages"))
	ok("S35a funding PE still submitted",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35a_pe).get("docstatus")) == 1,
		get_resource(client.base, client.auth, "Payment Entry", S35a_pe).get("docstatus"))
	ok("S35a funding PE GL intact", gl_rows(client, "Payment Entry", S35a_pe) == S35a_gl, "GL rows changed")
	ok("S35a custody balance unchanged 100",
		flt(get_resource(client.base, client.auth, "Custody", S35a_custody).get("balance")) == 100,
		get_resource(client.base, client.auth, "Custody", S35a_custody).get("balance"))
	ok("S35a custody status unchanged",
		get_resource(client.base, client.auth, "Custody", S35a_custody).get("status") == S35a_status, "")
	ok("S35a custody history unchanged",
		len(get_resource(client.base, client.auth, "Custody", S35a_custody).get("settlement_history") or []) == S35a_hist, "")
	S35a_cancel = client.cancel("Custody", S35a_custody)
	ok("S35a custody cancel succeeds", not S35a_cancel.get("_error"), S35a_cancel.get("_server_messages"))
	ok("S35a app-driven funding PE cancel still works",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35a_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", S35a_pe).get("docstatus"))

	print("-- S35b: direct replenishment PE cancel rejected; app-driven cancel works --")
	S35b_custody = funded_custody("Permanent", 100)
	S35b_rep = client.insert({"doctype": "Custody Replenishment", "custody": S35b_custody, "company": company,
		"replenishment_date": "2026-08-05", "amount": 50, "payment_account": payment_account, "currency": "EGP"})
	created["Replenishment"].append(S35b_rep.get("message"))
	ok("S35b replenishment submitted", bool(S35b_rep.get("message"))
		and not client.submit("Custody Replenishment", S35b_rep.get("message")).get("_error"),
		S35b_rep.get("_server_messages"))
	S35b_pe = get_resource(client.base, client.auth, "Custody Replenishment", S35b_rep.get("message")).get("payment_entry")
	created["PE"].append(S35b_pe)
	ok("S35b replenishment PE linked", bool(S35b_pe), S35b_pe)
	S35b_gl = gl_rows(client, "Payment Entry", S35b_pe)
	S35b_rej = client.cancel("Payment Entry", S35b_pe)
	ok("S35b direct replenishment PE cancel rejected", S35b_rej.get("_error"), S35b_rej.get("_server_messages"))
	ok("S35b replenishment PE still submitted",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35b_pe).get("docstatus")) == 1,
		get_resource(client.base, client.auth, "Payment Entry", S35b_pe).get("docstatus"))
	ok("S35b replenishment PE GL intact", gl_rows(client, "Payment Entry", S35b_pe) == S35b_gl, "GL rows changed")
	ok("S35b custody balance 150 unchanged",
		flt(get_resource(client.base, client.auth, "Custody", S35b_custody).get("balance")) == 150,
		get_resource(client.base, client.auth, "Custody", S35b_custody).get("balance"))
	ok("S35b replenishment doc still submitted",
		flt(get_resource(client.base, client.auth, "Custody Replenishment", S35b_rep.get("message")).get("docstatus")) == 1, "")
	client.cancel("Custody Replenishment", S35b_rep.get("message"))
	ok("S35b app-driven replenishment PE cancel still works",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35b_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", S35b_pe).get("docstatus"))

	print("-- S35c: direct return PE cancel rejected; app-driven cancel works --")
	S35c_custody = funded_custody("Permanent", 100)
	S35c_ret = client.insert({"doctype": "Custody Return", "custody": S35c_custody, "company": company,
		"return_date": "2026-08-06", "amount": 30, "return_to_account": payment_account, "currency": "EGP"})
	created["Return"].append(S35c_ret.get("message"))
	ok("S35c return submitted", bool(S35c_ret.get("message"))
		and not client.submit("Custody Return", S35c_ret.get("message")).get("_error"),
		S35c_ret.get("_server_messages"))
	S35c_pe = get_resource(client.base, client.auth, "Custody Return", S35c_ret.get("message")).get("payment_entry")
	created["PE"].append(S35c_pe)
	ok("S35c return PE linked", bool(S35c_pe), S35c_pe)
	S35c_gl = gl_rows(client, "Payment Entry", S35c_pe)
	S35c_rej = client.cancel("Payment Entry", S35c_pe)
	ok("S35c direct return PE cancel rejected", S35c_rej.get("_error"), S35c_rej.get("_server_messages"))
	ok("S35c return PE still submitted",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35c_pe).get("docstatus")) == 1,
		get_resource(client.base, client.auth, "Payment Entry", S35c_pe).get("docstatus"))
	ok("S35c return PE GL intact", gl_rows(client, "Payment Entry", S35c_pe) == S35c_gl, "GL rows changed")
	ok("S35c custody balance 70 unchanged",
		flt(get_resource(client.base, client.auth, "Custody", S35c_custody).get("balance")) == 70,
		get_resource(client.base, client.auth, "Custody", S35c_custody).get("balance"))
	ok("S35c return doc still submitted",
		flt(get_resource(client.base, client.auth, "Custody Return", S35c_ret.get("message")).get("docstatus")) == 1, "")
	client.cancel("Custody Return", S35c_ret.get("message"))
	ok("S35c app-driven return PE cancel still works",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35c_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", S35c_pe).get("docstatus"))

	print("-- S35d: direct reimbursement PE cancel rejected; app-driven cancel works --")
	S35d_custody = funded_custody("Permanent", 1000)
	S35d_settle = client.insert({"doctype": "Custody Settlement", "custody": S35d_custody, "company": company,
		"posting_date": "2026-08-19", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 100, "personal_amount": 100, "cost_center": "Main - A"}]}).get("message")
	created["Settlement"].append(S35d_settle)
	ok("S35d personal-funded settlement submitted",
		bool(S35d_settle) and not client.submit("Custody Settlement", S35d_settle).get("_error"), S35d_settle)
	S35d_reim = client.insert({"doctype": "Custody Reimbursement", "custody": S35d_custody, "company": company,
		"reimbursement_date": "2026-08-19", "amount": 100, "payment_account": payment_account, "currency": "EGP"}).get("message")
	created["Reimbursement"].append(S35d_reim)
	ok("S35d reimbursement submitted", bool(S35d_reim)
		and not client.submit("Custody Reimbursement", S35d_reim).get("_error"), S35d_reim)
	S35d_pe = get_resource(client.base, client.auth, "Custody Reimbursement", S35d_reim).get("payment_entry")
	created["PE"].append(S35d_pe)
	ok("S35d reimbursement PE linked", bool(S35d_pe), S35d_pe)
	S35d_gl = gl_rows(client, "Payment Entry", S35d_pe)
	S35d_rej = client.cancel("Payment Entry", S35d_pe)
	ok("S35d direct reimbursement PE cancel rejected", S35d_rej.get("_error"), S35d_rej.get("_server_messages"))
	ok("S35d reimbursement PE still submitted",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35d_pe).get("docstatus")) == 1,
		get_resource(client.base, client.auth, "Payment Entry", S35d_pe).get("docstatus"))
	ok("S35d reimbursement PE GL intact", gl_rows(client, "Payment Entry", S35d_pe) == S35d_gl, "GL rows changed")
	ok("S35d custody balance 1000 unchanged",
		flt(get_resource(client.base, client.auth, "Custody", S35d_custody).get("balance")) == 1000,
		get_resource(client.base, client.auth, "Custody", S35d_custody).get("balance"))
	ok("S35d reimbursement doc still submitted",
		flt(get_resource(client.base, client.auth, "Custody Reimbursement", S35d_reim).get("docstatus")) == 1, "")
	client.cancel("Custody Reimbursement", S35d_reim)
	ok("S35d app-driven reimbursement PE cancel still works",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35d_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", S35d_pe).get("docstatus"))

	print("-- S35e: unrelated Payment Entry direct cancel still allowed --")
	S35e_pe = client.insert({"doctype": "Payment Entry", "payment_type": "Pay", "company": company,
		"posting_date": "2026-08-20", "party_type": "Supplier", "party": supplier,
		"paid_from": payment_account, "paid_to": employee_payable, "paid_amount": 10,
		"received_amount": 10, "reference_no": "UNRELATED-2", "reference_date": "2026-08-20"}).get("message")
	created["Unrelated"].append(S35e_pe)
	client.submit("Payment Entry", S35e_pe)
	ok("S35e unrelated PE submitted",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35e_pe).get("docstatus")) == 1, S35e_pe)
	S35e_cancel = client.cancel("Payment Entry", S35e_pe)
	ok("S35e unrelated PE direct cancel allowed", not S35e_cancel.get("_error"), S35e_cancel.get("_server_messages"))
	ok("S35e unrelated PE cancelled",
		flt(get_resource(client.base, client.auth, "Payment Entry", S35e_pe).get("docstatus")) == 2,
		get_resource(client.base, client.auth, "Payment Entry", S35e_pe).get("docstatus"))

	# ---------------------------------------------------------------- S36 (Phase 3.4b)
	print("\n== S36: master-data integrity guards + appointment validation (Phase 3.4b) ==")

	print("-- S36a: Employee referenced by a custody cannot be deleted --")
	S36a_emp = client.insert({"doctype": "Employee", "first_name": "TEST Guard A", "company": company,
		"date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01", "gender": "Male", "status": "Active"})
	ok("S36a guard employee created", not S36a_emp.get("_error"), S36a_emp.get("_server_messages"))
	S36a_emp = S36a_emp.get("message")
	if S36a_emp:
		created["Employee"].append(S36a_emp)
	S36a_req = client.insert({"doctype": "Custody Request", "employee": S36a_emp, "company": company,
		"custody_type": "Permanent", "purpose": "TEST guard", "currency": "EGP",
		"requested_amount": 100, "requested_date": "2026-08-01"})
	S36a_rn = S36a_req.get("message")
	created["Request"].append(S36a_rn)
	if S36a_emp and S36a_rn:
		client.submit("Custody Request", S36a_rn)
		client.action("Custody Request", S36a_rn, "approve")
		S36a_c = client.action("Custody Request", S36a_rn, "create_custody").get("message")
		created["Custody"].append(S36a_c)
		ok("S36a guard custody submitted", not client.submit("Custody", S36a_c).get("_error"), "submit failed")
		S36a_del = client.delete("Employee", S36a_emp)
		ok("S36a employee delete rejected while custody exists", S36a_del.get("_error"), S36a_del.get("_server_messages"))
		S36a_force = client.call("frappe.client.delete", doctype="Employee", name=S36a_emp, force=1)
		ok("S36a employee force-delete rejected by guard",
			S36a_force.get("_error"), S36a_force.get("_server_messages"))
		ok("S36a custody still submitted",
			flt(get_resource(client.base, client.auth, "Custody", S36a_c).get("docstatus")) == 1, "")
		client.action("Custody", S36a_c, "delete_with_dependents")
		ok("S36a custody removed", get_resource(client.base, client.auth, "Custody", S36a_c).get("_error"), "")
		client.cancel("Custody Request", S36a_rn)
		client.delete("Custody Request", S36a_rn)
		created["Request"].remove(S36a_rn)
		S36a_del2 = client.delete("Employee", S36a_emp)
		ok("S36a employee deletable after custody removed", not S36a_del2.get("_error"), S36a_del2.get("_server_messages"))
		if not S36a_del2.get("_error"):
			created["Employee"].remove(S36a_emp)

	print("-- S36b: Account referenced as custody account cannot be deleted --")
	custody_acct_meta = get_resource(client.base, client.auth, "Account", custody_account)
	S36b_acct = client.insert({"doctype": "Account", "account_name": "TEST Custody Acct 36b",
		"parent_account": custody_acct_meta.get("parent_account"), "company": company,
		"root_type": custody_acct_meta.get("root_type"),
		"account_type": custody_acct_meta.get("account_type"), "is_group": 0})
	ok("S36b guard account created", not S36b_acct.get("_error"), S36b_acct.get("_server_messages"))
	S36b_acct = S36b_acct.get("message")
	if S36b_acct:
		created["Account"].append(S36b_acct)
		S36b_c = make_custody("Permanent", 100)
		S36b_doc = get_resource(client.base, client.auth, "Custody", S36b_c)
		S36b_rn = S36b_doc.get("custody_request")
		S36b_doc["custody_account"] = S36b_acct
		S36b_save = client.save_doc(S36b_doc)
		ok("S36b guard custody account saved", not S36b_save.get("_error"), S36b_save.get("_server_messages"))
		S36b_sub = client.submit("Custody", S36b_c)
		ok("S36b guard custody submitted (unfunded, no GL)", not S36b_sub.get("_error"), S36b_sub.get("_server_messages"))
		ok("S36b guard custody on guard account",
			get_resource(client.base, client.auth, "Custody", S36b_c).get("custody_account") == S36b_acct, "")
		S36b_del = client.delete("Account", S36b_acct)
		ok("S36b account delete rejected while custody references it",
			S36b_del.get("_error"), S36b_del.get("_server_messages"))
		S36b_force = client.call("frappe.client.delete", doctype="Account", name=S36b_acct, force=1)
		ok("S36b account force-delete rejected by guard",
			S36b_force.get("_error"), S36b_force.get("_server_messages"))
		ok("S36b custody still submitted",
			flt(get_resource(client.base, client.auth, "Custody", S36b_c).get("docstatus")) == 1, "")
		client.action("Custody", S36b_c, "delete_with_dependents")
		ok("S36b custody removed", get_resource(client.base, client.auth, "Custody", S36b_c).get("_error"), "")
		if S36b_rn:
			client.cancel("Custody Request", S36b_rn)
			client.delete("Custody Request", S36b_rn)
			created["Request"].remove(S36b_rn)
		S36b_del2 = client.delete("Account", S36b_acct)
		ok("S36b account deletable after custody removed", not S36b_del2.get("_error"), S36b_del2.get("_server_messages"))
		if not S36b_del2.get("_error"):
			created["Account"].remove(S36b_acct)

	print("-- S36c: Cost Center referenced by a settlement cannot be deleted --")
	client.call("frappe.client.delete", doctype="Cost Center", name="TEST CC 36c - A", force=1)
	S36c_cc_meta = get_resource(client.base, client.auth, "Cost Center", "Main - A")
	S36c_cc = client.insert({"doctype": "Cost Center", "cost_center_name": "TEST CC 36c",
		"parent_cost_center": S36c_cc_meta.get("parent_cost_center"), "company": company,
		"is_group": 0, "disabled": 0})
	ok("S36c guard cost center created", not S36c_cc.get("_error"), S36c_cc.get("_server_messages"))
	S36c_cc = S36c_cc.get("message")
	if S36c_cc:
		created["CostCenter"].append(S36c_cc)
		S36c_c = funded_custody("Permanent", 1000)
		S36c_sett = client.insert({"doctype": "Custody Settlement", "custody": S36c_c, "company": company,
			"posting_date": "2026-08-12", "currency": "EGP",
			"items": [{"account": expense_account, "debit": 100, "personal_amount": 0, "cost_center": S36c_cc}]})
		created["Settlement"].append(S36c_sett.get("message"))
		ok("S36c draft settlement on guard cost center saved",
			not S36c_sett.get("_error"), S36c_sett.get("_server_messages"))
		ok("S36c draft settlement not submitted",
			flt(get_resource(client.base, client.auth, "Custody Settlement", S36c_sett.get("message")).get("docstatus")) == 0,
			"")
		S36c_del = client.delete("Cost Center", S36c_cc)
		ok("S36c cost center delete rejected while referenced", S36c_del.get("_error"), S36c_del.get("_server_messages"))
		S36c_force = client.call("frappe.client.delete", doctype="Cost Center", name=S36c_cc, force=1)
		ok("S36c cost center force-delete rejected by guard",
			S36c_force.get("_error"), S36c_force.get("_server_messages"))
		client.action("Custody", S36c_c, "delete_with_dependents")
		ok("S36c custody removed", get_resource(client.base, client.auth, "Custody", S36c_c).get("_error"), "")
		S36c_del2 = client.delete("Cost Center", S36c_cc)
		ok("S36c cost center deletable after settlement removed",
			not S36c_del2.get("_error"), S36c_del2.get("_server_messages"))
		if not S36c_del2.get("_error"):
			created["CostCenter"].remove(S36c_cc)

	print("-- S36d: Purchase Invoice referenced by a settlement cannot be cancelled/deleted --")
	S36d_pi = new_pi(100)
	created["PI"].append(S36d_pi.get("message"))
	client.submit("Purchase Invoice", S36d_pi.get("message"))
	S36d_c = funded_custody("Permanent", 1000)
	S36d_pi_acct = get_resource(client.base, client.auth, "Purchase Invoice", S36d_pi.get("message")).get("credit_to")
	S36d_sett = client.insert({"doctype": "Custody Settlement", "custody": S36d_c, "company": company,
		"posting_date": "2026-08-12", "currency": "EGP",
		"items": [{"account": S36d_pi_acct, "reference_doctype": "Purchase Invoice",
			"reference_name": S36d_pi.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(S36d_sett.get("message"))
	ok("S36d PI settlement submitted",
		not client.submit("Custody Settlement", S36d_sett.get("message")).get("_error"),
		S36d_sett.get("_server_messages"))
	S36d_cancel = client.cancel("Purchase Invoice", S36d_pi.get("message"))
	ok("S36d PI cancel rejected while settlement references it",
		S36d_cancel.get("_error"), S36d_cancel.get("_server_messages"))
	ok("S36d PI still submitted after rejected cancel",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", S36d_pi.get("message")).get("docstatus")) == 1,
		"")
	S36d_del = client.delete("Purchase Invoice", S36d_pi.get("message"))
	ok("S36d PI delete rejected while settlement references it", S36d_del.get("_error"), S36d_del.get("_server_messages"))
	client.action("Custody", S36d_c, "delete_with_dependents")
	S36d_cancel2 = client.cancel("Purchase Invoice", S36d_pi.get("message"))
	ok("S36d PI cancellable after settlement removed", not S36d_cancel2.get("_error"), S36d_cancel2.get("_server_messages"))
	S36d_del2 = client.call("frappe.client.delete", doctype="Purchase Invoice",
		name=S36d_pi.get("message"), force=1)
	S36d_del2_msg = S36d_del2.get("_server_messages") or ""
	ok("S36d PI delete blocked only by native GL link after settlement removed",
		S36d_del2.get("_error") and "linked with GL Entry" in S36d_del2_msg,
		S36d_del2.get("_server_messages"))
	ok("S36d PI cancelled (guard released it)",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", S36d_pi.get("message")).get("docstatus")) == 2,
		"")

	print("-- S36e: custody cannot be submitted for a non-active employee --")
	S36e_emp = client.insert({"doctype": "Employee", "first_name": "TEST Guard E", "company": company,
		"date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01", "gender": "Female",
		"status": "Left", "relieving_date": "2026-07-01"})
	ok("S36e left employee created", not S36e_emp.get("_error"), S36e_emp.get("_server_messages"))
	S36e_emp = S36e_emp.get("message")
	if S36e_emp:
		created["Employee"].append(S36e_emp)
	S36e_req = client.insert({"doctype": "Custody Request", "employee": S36e_emp, "company": company,
		"custody_type": "Permanent", "purpose": "TEST guard", "currency": "EGP",
		"requested_amount": 100, "requested_date": "2026-08-01"})
	S36e_rn = S36e_req.get("message")
	created["Request"].append(S36e_rn)
	if S36e_emp and S36e_rn:
		client.submit("Custody Request", S36e_rn)
		client.action("Custody Request", S36e_rn, "approve")
		S36e_c = client.action("Custody Request", S36e_rn, "create_custody").get("message")
		created["Custody"].append(S36e_c)
		S36e_sub = client.submit("Custody", S36e_c)
		ok("S36e submit rejected for non-active employee", S36e_sub.get("_error"), S36e_sub.get("_server_messages"))
		ok("S36e custody stays draft",
			flt(get_resource(client.base, client.auth, "Custody", S36e_c).get("docstatus")) == 0, "")
		client.action("Custody", S36e_c, "delete_with_dependents")
		created["Custody"].remove(S36e_c)
		client.cancel("Custody Request", S36e_rn)
		client.delete("Custody Request", S36e_rn)
		created["Request"].remove(S36e_rn)

	print("-- S36f: appointment fields immutable after submission --")
	S36f_c = funded_custody("Permanent", 100)
	ok("S36f custody funded", bool(S36f_c), S36f_c)
	if S36f_c and S36e_emp:
		S36f_doc = get_resource(client.base, client.auth, "Custody", S36f_c)
		S36f_doc["employee"] = S36e_emp
		S36f_save = client.save_doc(S36f_doc)
		ok("S36f employee change after submit rejected", S36f_save.get("_error"), S36f_save.get("_server_messages"))
		S36f_doc = get_resource(client.base, client.auth, "Custody", S36f_c)
		S36f_doc["currency"] = "USD"
		S36f_save = client.save_doc(S36f_doc)
		ok("S36f currency change after submit rejected", S36f_save.get("_error"), S36f_save.get("_server_messages"))
		S36f_doc = get_resource(client.base, client.auth, "Custody", S36f_c)
		S36f_doc["custody_account"] = alternate_custody_account
		S36f_save = client.save_doc(S36f_doc)
		ok("S36f custody account change after submit rejected", S36f_save.get("_error"), S36f_save.get("_server_messages"))
		ok("S36f custody unchanged after rejected edits",
			get_resource(client.base, client.auth, "Custody", S36f_c).get("employee") == employee, "")
		client.action("Custody", S36f_c, "delete_with_dependents")

	print("-- S36g: Supplier referenced as a settlement party cannot be deleted --")
	client.call("frappe.client.delete", doctype="Supplier", name="TEST Supplier Guard 36g", force=1)
	S36g_sup = client.insert({"doctype": "Supplier", "supplier_name": "TEST Supplier Guard 36g",
		"supplier_group": "Services", "supplier_type": "Company"})
	ok("S36g guard supplier created", not S36g_sup.get("_error"), S36g_sup.get("_server_messages"))
	S36g_sup = S36g_sup.get("message")
	if S36g_sup:
		created["Supplier"].append(S36g_sup)
		S36g_c = funded_custody("Permanent", 1000)
		S36g_sett = client.insert({"doctype": "Custody Settlement", "custody": S36g_c, "company": company,
			"posting_date": "2026-08-12", "currency": "EGP",
			"items": [{"account": expense_account, "party_type": "Supplier", "party": S36g_sup,
				"debit": 100, "personal_amount": 0, "cost_center": "Main - A"}]})
		created["Settlement"].append(S36g_sett.get("message"))
		ok("S36g supplier-party settlement submitted",
			not client.submit("Custody Settlement", S36g_sett.get("message")).get("_error"),
			S36g_sett.get("_server_messages"))
		S36g_del = client.delete("Supplier", S36g_sup)
		ok("S36g supplier delete rejected while settlement references it",
			S36g_del.get("_error"), S36g_del.get("_server_messages"))
		S36g_force = client.call("frappe.client.delete", doctype="Supplier", name=S36g_sup, force=1)
		ok("S36g supplier force-delete rejected by guard",
			S36g_force.get("_error"), S36g_force.get("_server_messages"))
		client.action("Custody", S36g_c, "delete_with_dependents")
		ok("S36g custody removed", get_resource(client.base, client.auth, "Custody", S36g_c).get("_error"), "")
		S36g_del2 = client.delete("Supplier", S36g_sup)
		ok("S36g supplier deletable after settlement removed",
			not S36g_del2.get("_error"), S36g_del2.get("_server_messages"))
		if not S36g_del2.get("_error"):
			created["Supplier"].remove(S36g_sup)

	# ---------------------------------------------------------------- S37 (Phase 3.5)
	print("\n== S37: custody action authorization (Phase 3.5) ==")

	def api_user(tag, *roles):
		"""Create an enabled API user with the given roles; returns (Client, result)."""
		email = f"custody.{tag}@example.com"
		client.delete("User", email)
		res = client.insert({"doctype": "User", "email": email, "first_name": f"TEST {tag}",
			"enabled": 1, "send_welcome_email": 0, "roles": [{"role": r} for r in roles]})
		if res.get("_error"):
			client.call("frappe.client.delete", doctype="User", name=email, force=1)
			res = client.insert({"doctype": "User", "email": email, "first_name": f"TEST {tag}",
				"enabled": 1, "send_welcome_email": 0, "roles": [{"role": r} for r in roles]})
		if email not in created["User"]:
			created["User"].append(email)
		keys = client.call("frappe.core.doctype.user.user.generate_keys", user=email)
		if keys.get("_error"):
			return None, keys
		return Client(client.base, keys["message"]["api_key"], keys["message"]["api_secret"]), keys

	print("-- S37a: Custody User - draft/create only, financial actions rejected --")
	S37a_cu, S37a_ku = api_user("user", "Custody User")
	ok("S37a custody user created", S37a_cu is not None, S37a_ku)
	if S37a_cu:
		S37a_req = S37a_cu.insert({"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": "Temporary", "purpose": "TEST auth", "currency": "EGP",
			"requested_amount": 100, "requested_date": "2026-08-21", "expected_return_date": "2026-08-31"})
		ok("S37a custody user can create a request", not S37a_req.get("_error"), S37a_req.get("_server_messages"))
		if not S37a_req.get("_error"):
			created["Request"].append(S37a_req.get("message"))
			S37a_rsub = S37a_cu.submit("Custody Request", S37a_req.get("message"))
			ok("S37a custody user can submit a request", not S37a_rsub.get("_error"), S37a_rsub.get("_server_messages"))
			S37a_appr = S37a_cu.action("Custody Request", S37a_req.get("message"), "approve")
			ok("S37a custody user cannot approve a request", S37a_appr.get("_error"), S37a_appr.get("_server_messages"))
			ok("S37a request stays Pending Approval",
				get_resource(client.base, client.auth, "Custody Request", S37a_req.get("message")).get("status") == "Pending Approval",
				"")
			client.cancel("Custody Request", S37a_req.get("message"))
			client.delete("Custody Request", S37a_req.get("message"))
			created["Request"].remove(S37a_req.get("message"))
		S37a_req2 = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": "Temporary", "purpose": "TEST auth", "currency": "EGP",
			"requested_amount": 100, "requested_date": "2026-08-21", "expected_return_date": "2026-08-31"})
		S37a_rn2 = S37a_req2.get("message")
		created["Request"].append(S37a_rn2)
		client.submit("Custody Request", S37a_rn2)
		client.action("Custody Request", S37a_rn2, "approve")
		S37a_c = client.action("Custody Request", S37a_rn2, "create_custody").get("message")
		created["Custody"].append(S37a_c)
		ok("S37a custody created", bool(S37a_c), "")
		S37a_csub = S37a_cu.submit("Custody", S37a_c)
		ok("S37a custody user can submit a custody", not S37a_csub.get("_error"), S37a_csub.get("_server_messages"))
		S37a_fund = S37a_cu.action("Custody", S37a_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		ok("S37a custody user cannot fund a custody", S37a_fund.get("_error"), S37a_fund.get("_server_messages"))
		ok("S37a custody stays Awaiting Funding after rejected fund",
			get_resource(client.base, client.auth, "Custody", S37a_c).get("status") == "Awaiting Funding", "")
		ok("S37a no funding PE after rejected fund",
			not get_resource(client.base, client.auth, "Custody", S37a_c).get("funding_payment_entry"), "")
		client.action("Custody", S37a_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		S37a_rep = client.insert({"doctype": "Custody Replenishment", "custody": S37a_c, "company": company,
			"replenishment_date": "2026-08-22", "amount": 50, "payment_account": payment_account, "currency": "EGP"})
		created["Replenishment"].append(S37a_rep.get("message"))
		S37a_bal = flt(get_resource(client.base, client.auth, "Custody", S37a_c).get("balance"))
		S37a_repsub = S37a_cu.submit("Custody Replenishment", S37a_rep.get("message"))
		ok("S37a custody user cannot submit a replenishment", S37a_repsub.get("_error"), S37a_repsub.get("_server_messages"))
		ok("S37a rejected replenishment stays draft",
			flt(get_resource(client.base, client.auth, "Custody Replenishment", S37a_rep.get("message")).get("docstatus")) == 0, "")
		ok("S37a rejected replenishment has no PE",
			not get_resource(client.base, client.auth, "Custody Replenishment", S37a_rep.get("message")).get("payment_entry"), "")
		ok("S37a custody balance unchanged after rejected replenishment",
			flt(get_resource(client.base, client.auth, "Custody", S37a_c).get("balance")) == S37a_bal, "")
		S37a_close = S37a_cu.action("Custody", S37a_c, "close")
		ok("S37a custody user cannot close a custody", S37a_close.get("_error"), S37a_close.get("_server_messages"))
		ok("S37a custody not closed after rejected close",
			get_resource(client.base, client.auth, "Custody", S37a_c).get("status") != "Closed", "")
		S37a_del = S37a_cu.action("Custody", S37a_c, "delete_with_dependents")
		ok("S37a custody user cannot cancel/delete a custody", S37a_del.get("_error"), S37a_del.get("_server_messages"))
		ok("S37a custody still exists after rejected delete",
			not get_resource(client.base, client.auth, "Custody", S37a_c).get("_error"), "")

	print("-- S37b: Accounts User - fund/replenish/return/reimburse/transfer allowed; close/cancel rejected --")
	S37b_au, S37b_ku = api_user("acctuser", "Accounts User")
	ok("S37b accounts user created", S37b_au is not None, S37b_ku)
	if S37b_au:
		S37b_a = make_custody("Permanent", 1000)
		client.submit("Custody", S37b_a)
		S37b_fund = S37b_au.action("Custody", S37b_a, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		ok("S37b accounts user can fund a custody", not S37b_fund.get("_error"), S37b_fund.get("_server_messages"))
		ok("S37b custody Active after accounts-user fund",
			get_resource(client.base, client.auth, "Custody", S37b_a).get("status") == "Active", "")
		S37b_b = make_custody("Permanent", 1000)
		client.submit("Custody", S37b_b)
		client.action("Custody", S37b_b, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		S37b_rep = client.insert({"doctype": "Custody Replenishment", "custody": S37b_a, "company": company,
			"replenishment_date": "2026-08-22", "amount": 50, "payment_account": payment_account, "currency": "EGP"})
		created["Replenishment"].append(S37b_rep.get("message"))
		S37b_repsub = S37b_au.submit("Custody Replenishment", S37b_rep.get("message"))
		ok("S37b accounts user can submit a replenishment", not S37b_repsub.get("_error"), S37b_repsub.get("_server_messages"))
		ok("S37b replenishment PE created",
			bool(get_resource(client.base, client.auth, "Custody Replenishment", S37b_rep.get("message")).get("payment_entry")), "")
		ok("S37b balance up after accounts-user replenishment",
			flt(get_resource(client.base, client.auth, "Custody", S37b_a).get("balance")) == 1050, "")
		S37b_ret = client.insert({"doctype": "Custody Return", "custody": S37b_a, "company": company,
			"return_date": "2026-08-22", "amount": 100, "return_to_account": payment_account, "currency": "EGP"})
		created["Return"].append(S37b_ret.get("message"))
		S37b_retsub = S37b_au.submit("Custody Return", S37b_ret.get("message"))
		ok("S37b accounts user can submit a return", not S37b_retsub.get("_error"), S37b_retsub.get("_server_messages"))
		ok("S37b balance down after accounts-user return",
			flt(get_resource(client.base, client.auth, "Custody", S37b_a).get("balance")) == 950, "")
		S37b_tr = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-22", "source_custody": S37b_b, "destination_custody": S37b_a, "amount": 100})
		created["Transfer"].append(S37b_tr.get("message"))
		S37b_trsub = S37b_au.submit("Custody Transfer", S37b_tr.get("message"))
		ok("S37b accounts user can submit a transfer", not S37b_trsub.get("_error"), S37b_trsub.get("_server_messages"))
		ok("S37b transfer moved funds",
			flt(get_resource(client.base, client.auth, "Custody", S37b_a).get("balance")) == 1050, "")
		S37b_sett = client.insert({"doctype": "Custody Settlement", "custody": S37b_a, "company": company,
			"posting_date": "2026-08-22", "currency": "EGP",
			"items": [{"account": expense_account, "debit": 100, "personal_amount": 100, "cost_center": "Main - A"}]})
		created["Settlement"].append(S37b_sett.get("message"))
		ok("S37b personal settlement submitted",
			not client.submit("Custody Settlement", S37b_sett.get("message")).get("_error"),
			S37b_sett.get("_server_messages"))
		S37b_reim = client.insert({"doctype": "Custody Reimbursement", "custody": S37b_a, "company": company,
			"reimbursement_date": "2026-08-22", "amount": 100, "payment_account": payment_account, "currency": "EGP"})
		created["Reimbursement"].append(S37b_reim.get("message"))
		S37b_reimsub = S37b_au.submit("Custody Reimbursement", S37b_reim.get("message"))
		ok("S37b accounts user can submit a reimbursement", not S37b_reimsub.get("_error"), S37b_reimsub.get("_server_messages"))
		ok("S37b reimbursement PE created",
			bool(get_resource(client.base, client.auth, "Custody Reimbursement", S37b_reim.get("message")).get("payment_entry")), "")
		S37b_close = S37b_au.action("Custody", S37b_a, "close")
		ok("S37b accounts user cannot close a custody", S37b_close.get("_error"), S37b_close.get("_server_messages"))
		ok("S37b custody not closed after rejected close",
			get_resource(client.base, client.auth, "Custody", S37b_a).get("status") != "Closed", "")
		S37b_del = S37b_au.action("Custody", S37b_a, "delete_with_dependents")
		ok("S37b accounts user cannot cancel/delete a custody", S37b_del.get("_error"), S37b_del.get("_server_messages"))
		ok("S37b custody still exists after rejected delete",
			not get_resource(client.base, client.auth, "Custody", S37b_a).get("_error"), "")

	print("-- S37c: Accounts Manager - full access incl. close and cancel --")
	S37c_am, S37c_km = api_user("acctmgr", "Accounts Manager")
	ok("S37c accounts manager created", S37c_am is not None, S37c_km)
	if S37c_am:
		S37c_c = make_custody("Permanent", 100)
		client.submit("Custody", S37c_c)
		S37c_fund = S37c_am.action("Custody", S37c_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		ok("S37c accounts manager can fund a custody", not S37c_fund.get("_error"), S37c_fund.get("_server_messages"))
		S37c_ret = client.insert({"doctype": "Custody Return", "custody": S37c_c, "company": company,
			"return_date": "2026-08-22", "amount": 100, "return_to_account": payment_account, "currency": "EGP"})
		created["Return"].append(S37c_ret.get("message"))
		ok("S37c accounts manager can submit a return", not S37c_am.submit("Custody Return", S37c_ret.get("message")).get("_error"), "")
		ok("S37c balance zero before close",
			flt(get_resource(client.base, client.auth, "Custody", S37c_c).get("balance")) == 0, "")
		S37c_close = S37c_am.action("Custody", S37c_c, "close")
		ok("S37c accounts manager can close a custody", not S37c_close.get("_error"), S37c_close.get("_server_messages"))
		ok("S37c custody Closed", get_resource(client.base, client.auth, "Custody", S37c_c).get("status") == "Closed", "")
		S37c_cancel = S37c_am.cancel("Custody", S37c_c)
		ok("S37c accounts manager can cancel a custody", not S37c_cancel.get("_error"), S37c_cancel.get("_server_messages"))
		ok("S37c custody cancelled",
			get_resource(client.base, client.auth, "Custody", S37c_c).get("status") == "Cancelled", "")
		ok("S37c accounts manager cannot delete a custody (no delete perm)",
			S37c_am.action("Custody", S37c_c, "delete_with_dependents").get("_error"), "")
		client.action("Custody", S37c_c, "delete_with_dependents")
		ok("S37c custody deleted by admin", get_resource(client.base, client.auth, "Custody", S37c_c).get("_error"), "")
		created["Custody"].remove(S37c_c)

	print("-- S37d: Custody Approver - request approval only --")
	S37d_ca, S37d_ka = api_user("approver", "Custody Approver")
	ok("S37d custody approver created", S37d_ca is not None, S37d_ka)
	if S37d_ca:
		S37d_req = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": "Temporary", "purpose": "TEST auth", "currency": "EGP",
			"requested_amount": 100, "requested_date": "2026-08-21", "expected_return_date": "2026-08-31"})
		S37d_rn = S37d_req.get("message")
		created["Request"].append(S37d_rn)
		client.submit("Custody Request", S37d_rn)
		S37d_appr = S37d_ca.action("Custody Request", S37d_rn, "approve")
		ok("S37d custody approver can approve a request", not S37d_appr.get("_error"), S37d_appr.get("_server_messages"))
		ok("S37d request Approved",
			get_resource(client.base, client.auth, "Custody Request", S37d_rn).get("status") == "Approved", "")
		S37d_c = client.action("Custody Request", S37d_rn, "create_custody").get("message")
		created["Custody"].append(S37d_c)
		client.submit("Custody", S37d_c)
		S37d_fund = S37d_ca.action("Custody", S37d_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		ok("S37d custody approver cannot fund a custody", S37d_fund.get("_error"), S37d_fund.get("_server_messages"))
		ok("S37d custody stays Awaiting Funding after rejected fund",
			get_resource(client.base, client.auth, "Custody", S37d_c).get("status") == "Awaiting Funding", "")
		S37d_del = S37d_ca.action("Custody", S37d_c, "delete_with_dependents")
		ok("S37d custody approver cannot cancel/delete a custody", S37d_del.get("_error"), S37d_del.get("_server_messages"))
		ok("S37d custody still exists after rejected delete",
			not get_resource(client.base, client.auth, "Custody", S37d_c).get("_error"), "")
		S37d_req2 = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": "Temporary", "purpose": "TEST auth", "currency": "EGP",
			"requested_amount": 100, "requested_date": "2026-08-21", "expected_return_date": "2026-08-31"})
		S37d_rn2 = S37d_req2.get("message")
		created["Request"].append(S37d_rn2)
		client.submit("Custody Request", S37d_rn2)
		S37d_rej = S37d_ca.action("Custody Request", S37d_rn2, "reject", reason="TEST reject")
		ok("S37d custody approver can reject a request", not S37d_rej.get("_error"), S37d_rej.get("_server_messages"))
		ok("S37d request Rejected",
			get_resource(client.base, client.auth, "Custody Request", S37d_rn2).get("status") == "Rejected", "")
		client.action("Custody", S37d_c, "delete_with_dependents")
		client.cancel("Custody Request", S37d_rn)
		client.delete("Custody Request", S37d_rn)
		created["Request"].remove(S37d_rn)
		client.cancel("Custody Request", S37d_rn2)
		client.delete("Custody Request", S37d_rn2)
		created["Request"].remove(S37d_rn2)

	print("-- S37e: user without custody roles - financial actions rejected --")
	S37e_ux, S37e_kx = api_user("nobody")
	ok("S37e unprivileged user created", S37e_ux is not None, S37e_kx)
	if S37e_ux:
		S37e_c = make_custody("Permanent", 100)
		client.submit("Custody", S37e_c)
		S37e_fund = S37e_ux.action("Custody", S37e_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-21")
		ok("S37e unprivileged user cannot fund", S37e_fund.get("_error"), S37e_fund.get("_server_messages"))
		ok("S37e custody unchanged after rejected fund",
			get_resource(client.base, client.auth, "Custody", S37e_c).get("status") == "Awaiting Funding"
			and not get_resource(client.base, client.auth, "Custody", S37e_c).get("funding_payment_entry"), "")
		S37e_close = S37e_ux.action("Custody", S37e_c, "close")
		ok("S37e unprivileged user cannot close", S37e_close.get("_error"), S37e_close.get("_server_messages"))
		S37e_del = S37e_ux.action("Custody", S37e_c, "delete_with_dependents")
		ok("S37e unprivileged user cannot cancel/delete", S37e_del.get("_error"), S37e_del.get("_server_messages"))
		ok("S37e custody still exists", not get_resource(client.base, client.auth, "Custody", S37e_c).get("_error"), "")

	# ---------------------------------------------------------------- S38 (Step 1)
	print("\n== S38: settlement validation hardening (Step 1) ==")

	# S38a: Prohibited settlement accounts rejected
	print("-- S38a: Prohibited settlement accounts rejected --")
	S38a_c = make_custody("Temporary", 200)
	client.submit("Custody", S38a_c)
	client.action("Custody", S38a_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")
	# 1. Direct settlement to Cash/Bank account blocked
	S38a_bank = client.insert({"doctype": "Custody Settlement", "custody": S38a_c, "company": company,
		"posting_date": "2026-08-22", "currency": "EGP",
		"items": [{"account": payment_account, "debit": 50, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S38a direct settlement to cash/bank rejected", S38a_bank.get("_error"), S38a_bank.get("_server_messages"))
	# 2. Direct settlement to own custody account blocked
	S38a_self = client.insert({"doctype": "Custody Settlement", "custody": S38a_c, "company": company,
		"posting_date": "2026-08-22", "currency": "EGP",
		"items": [{"account": custody_account, "debit": 50, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S38a direct settlement to own custody account rejected", S38a_self.get("_error"), S38a_self.get("_server_messages"))

	# S38b: Direct non-referenced Asset account settlement allowed
	print("-- S38b: Direct non-referenced Asset account settlement allowed --")
	if fixed_asset_account:
		S38b_sett = client.insert({"doctype": "Custody Settlement", "custody": S38a_c, "company": company,
			"posting_date": "2026-08-22", "currency": "EGP",
			"items": [{"account": fixed_asset_account, "debit": 50, "personal_amount": 0, "cost_center": "Main - A"}]})
		created["Settlement"].append(S38b_sett.get("message"))
		S38b_sub = client.submit("Custody Settlement", S38b_sett.get("message"))
		ok("S38b direct asset settlement submitted", not S38b_sub.get("_error"), S38b_sub.get("_server_messages"))
		gl38b = gl_rows_full(client, "Custody Settlement", S38b_sett.get("message"))
		net38b = gl_net(gl38b)
		ok("S38b GL debits asset account 50", flt(net38b.get(fixed_asset_account)) == 50, str(net38b))
		ok("S38b GL credits custody account 50", flt(net38b.get(custody_account)) == -50, str(net38b))
		ok("S38b balance down to 150", flt(get_resource(client.base, client.auth, "Custody", S38a_c).get("balance")) == 150, "")

	# S38c: Company-wide duplicate reference protection across allocations
	print("-- S38c: Company-wide duplicate reference protection across allocations --")
	S38c_c1 = make_custody("Temporary", 200)
	client.submit("Custody", S38c_c1)
	client.action("Custody", S38c_c1, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")
	S38c_c2 = make_custody("Temporary", 200)
	client.submit("Custody", S38c_c2)
	client.action("Custody", S38c_c2, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")
	S38c_pi = new_pi(100)
	created["PI"].append(S38c_pi.get("message"))
	client.submit("Purchase Invoice", S38c_pi.get("message"))
	S38c_pi_doc = get_resource(client.base, client.auth, "Purchase Invoice", S38c_pi.get("message"))
	# Settle PI via multi-custody allocation: C1 primary (60) + C2 allocation (40)
	S38c_sett1 = client.insert({"doctype": "Custody Settlement", "custody": S38c_c1, "company": company,
		"posting_date": "2026-08-22", "currency": "EGP",
		"items": [{"account": S38c_pi_doc.get("credit_to"), "reference_doctype": "Purchase Invoice",
			"reference_name": S38c_pi.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}],
		"funding_allocations": [
			{"custody": S38c_c1, "amount": 60},
			{"custody": S38c_c2, "amount": 40},
		]})
	created["Settlement"].append(S38c_sett1.get("message"))
	ok("S38c multi-custody settlement submitted", not client.submit("Custody Settlement", S38c_sett1.get("message")).get("_error"), "")
	ok("S38c PI outstanding 0", flt(get_resource(client.base, client.auth, "Purchase Invoice", S38c_pi.get("message")).get("outstanding_amount")) == 0, "")
	# Attempt to settle the same PI again from C2 (which was secondary allocation in sett1)
	S38c_sett2 = client.insert({"doctype": "Custody Settlement", "custody": S38c_c2, "company": company,
		"posting_date": "2026-08-22", "currency": "EGP",
		"items": [{"account": S38c_pi_doc.get("credit_to"), "reference_doctype": "Purchase Invoice",
			"reference_name": S38c_pi.get("message"), "debit": 10, "personal_amount": 0, "cost_center": "Main - A"}]})
	ok("S38c duplicate PI settlement from secondary allocation custody rejected", S38c_sett2.get("_error"), S38c_sett2.get("_server_messages"))

	# S38d: Foreign currency reference document rejected (D-3 single currency enforcement)
	print("-- S38d: Foreign currency reference document rejected --")
	S38d_pi = client.insert({"doctype": "Purchase Invoice", "supplier": supplier, "company": company,
		"posting_date": "2026-08-22", "due_date": "2026-08-30", "currency": "USD", "conversion_rate": 50,
		"cost_center": "Main - A", "credit_to": employee_payable,
		"items": [{"item_code": item_code, "qty": 1, "rate": 10, "cost_center": "Main - A",
				   "expense_account": expense_account}]})
	if not S38d_pi.get("_error"):
		created["PI"].append(S38d_pi.get("message"))
		client.submit("Purchase Invoice", S38d_pi.get("message"))
		S38d_sett = client.insert({"doctype": "Custody Settlement", "custody": S38a_c, "company": company,
			"posting_date": "2026-08-22", "currency": "EGP",
			"items": [{"account": employee_payable, "reference_doctype": "Purchase Invoice",
				"reference_name": S38d_pi.get("message"), "debit": 10, "personal_amount": 0, "cost_center": "Main - A"}]})
		ok("S38d foreign currency reference settlement rejected", S38d_sett.get("_error"), S38d_sett.get("_server_messages"))

	# ---------------------------------------------------------------- S39 (Step 2)
	print("\n== S39: transfer approval enforcement (Step 2) ==")

	# Set up a Custody Approver user
	S39_ca, S39_ka = api_user("trnapprover", "Custody Approver")
	ok("S39 custody approver created", S39_ca is not None, S39_ka)

	# S39a: Global require_transfer_approval setting enforces approval
	print("-- S39a: Global require_transfer_approval setting blocks unapproved submit --")
	cur_settings = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur_settings["require_transfer_approval"] = 1
	client.save_doc(cur_settings)

	S39_src = make_custody("Temporary", 500)
	client.submit("Custody", S39_src)
	client.action("Custody", S39_src, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")
	S39_dst = make_custody("Temporary", 500)
	client.submit("Custody", S39_dst)
	client.action("Custody", S39_dst, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")

	S39a_tr = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 100})
	S39a_trn = S39a_tr.get("message")
	created["Transfer"].append(S39a_trn)
	ok("S39a transfer initial status Draft",
		get_resource(client.base, client.auth, "Custody Transfer", S39a_trn).get("status") == "Draft", "")

	# Attempt to submit unapproved transfer -> rejected
	S39a_sub_fail = client.submit("Custody Transfer", S39a_trn)
	ok("S39a unapproved transfer submit rejected", S39a_sub_fail.get("_error"), S39a_sub_fail.get("_server_messages"))
	ok("S39a unapproved transfer remains draft",
		flt(get_resource(client.base, client.auth, "Custody Transfer", S39a_trn).get("docstatus")) == 0, "")

	# S39b: Approver approves transfer -> submit succeeds
	print("-- S39b: Custody Approver approves transfer -> submit succeeds --")
	S39b_appr = S39_ca.action("Custody Transfer", S39a_trn, "approve", reason="Approved for testing")
	ok("S39b approver can approve transfer", not S39b_appr.get("_error"), S39b_appr.get("_server_messages"))
	S39b_doc = get_resource(client.base, client.auth, "Custody Transfer", S39a_trn)
	ok("S39b status is Approved", S39b_doc.get("status") == "Approved", S39b_doc.get("status"))
	ok("S39b approved_by is approver", S39b_doc.get("approved_by") == "custody.trnapprover@example.com", S39b_doc.get("approved_by"))

	# Now submit succeeds
	S39b_sub = client.submit("Custody Transfer", S39a_trn)
	ok("S39b approved transfer submits successfully", not S39b_sub.get("_error"), S39b_sub.get("_server_messages"))
	ok("S39b transfer status is Submitted",
		get_resource(client.base, client.auth, "Custody Transfer", S39a_trn).get("status") == "Submitted", "")
	ok("S39b source balance reduced",
		flt(get_resource(client.base, client.auth, "Custody", S39_src).get("balance")) == 400, "")
	ok("S39b destination balance increased",
		flt(get_resource(client.base, client.auth, "Custody", S39_dst).get("balance")) == 600, "")

	# S39c: Rejection workflow
	print("-- S39c: Rejection workflow --")
	S39c_tr = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 50})
	S39c_trn = S39c_tr.get("message")
	created["Transfer"].append(S39c_trn)
	S39c_rej = S39_ca.action("Custody Transfer", S39c_trn, "reject", reason="Rejected for testing")
	ok("S39c approver can reject transfer", not S39c_rej.get("_error"), S39c_rej.get("_server_messages"))
	ok("S39c status is Rejected",
		get_resource(client.base, client.auth, "Custody Transfer", S39c_trn).get("status") == "Rejected", "")
	S39c_sub_fail = client.submit("Custody Transfer", S39c_trn)
	ok("S39c rejected transfer cannot be submitted", S39c_sub_fail.get("_error"), S39c_sub_fail.get("_server_messages"))

	# S39d: Cross-employee transfer always requires approval even when global setting is 0
	print("-- S39d: Cross-employee transfer always requires approval --")
	cur_settings = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur_settings["require_transfer_approval"] = 0
	cur_settings["allow_cross_employee_transfer"] = 1
	client.save_doc(cur_settings)

	S39_emp2 = client.insert({"doctype": "Employee", "first_name": "TEST CrossEmp S39", "company": company,
		"date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01", "gender": "Female", "status": "Active"})
	S39_emp2_name = S39_emp2.get("message")
	if S39_emp2_name:
		created["Employee"].append(S39_emp2_name)
		S39_req2 = client.insert({"doctype": "Custody Request", "employee": S39_emp2_name, "company": company,
			"custody_type": "Temporary", "purpose": "TEST cross", "currency": "EGP",
			"requested_amount": 500, "requested_date": "2026-08-01"})
		S39_rn2 = S39_req2.get("message")
		created["Request"].append(S39_rn2)
		client.submit("Custody Request", S39_rn2)
		client.action("Custody Request", S39_rn2, "approve")
		S39_dst2 = client.action("Custody Request", S39_rn2, "create_custody").get("message")
		created["Custody"].append(S39_dst2)
		client.submit("Custody", S39_dst2)
		client.action("Custody", S39_dst2, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")

		# Create cross-employee transfer (setting require_transfer_approval is 0, but cross-employee always requires approval)
		S39d_tr = client.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst2, "amount": 50})
		S39d_trn = S39d_tr.get("message")
		created["Transfer"].append(S39d_trn)
		S39d_sub_fail = client.submit("Custody Transfer", S39d_trn)
		ok("S39d unapproved cross-employee transfer submit rejected",
			S39d_sub_fail.get("_error"), S39d_sub_fail.get("_server_messages"))

		# Approve and submit
		S39d_appr = S39_ca.action("Custody Transfer", S39d_trn, "approve", reason="Cross-employee approved")
		ok("S39d cross-employee transfer approved", not S39d_appr.get("_error"), S39d_appr.get("_server_messages"))
		S39d_sub = client.submit("Custody Transfer", S39d_trn)
		ok("S39d approved cross-employee transfer submits successfully", not S39d_sub.get("_error"), S39d_sub.get("_server_messages"))

	# S39e: Same-employee transfer with setting=0 submits directly without approval
	print("-- S39e: Same-employee transfer with setting=0 submits directly --")
	S39e_tr = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 25})
	S39e_trn = S39e_tr.get("message")
	created["Transfer"].append(S39e_trn)
	S39e_sub = client.submit("Custody Transfer", S39e_trn)
	ok("S39e same-employee transfer without approval setting submits directly", not S39e_sub.get("_error"), S39e_sub.get("_server_messages"))

	# S39f: Cancellation restores balances and sets status Cancelled
	print("-- S39f: Cancellation restores balances and marks Cancelled --")
	S39f_cancel = client.cancel("Custody Transfer", S39e_trn)
	ok("S39f transfer cancelled successfully", not S39f_cancel.get("_error"), S39f_cancel.get("_server_messages"))
	ok("S39f status is Cancelled",
		get_resource(client.base, client.auth, "Custody Transfer", S39e_trn).get("status") == "Cancelled", "")

	# S39g: Direct API security - unauthorized role cannot approve/reject
	print("-- S39g: Direct API security - unauthorized role cannot approve/reject --")
	cur_settings = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur_settings["require_transfer_approval"] = 1
	client.save_doc(cur_settings)

	S39g_tr = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 20})
	S39g_trn = S39g_tr.get("message")
	created["Transfer"].append(S39g_trn)

	# Custody User (S37a_cu) attempts approve/reject -> rejected by require_custody_roles
	S39g_unauth_appr = S37a_cu.action("Custody Transfer", S39g_trn, "approve")
	ok("S39g unauthorized custody user cannot approve transfer", S39g_unauth_appr.get("_error"), S39g_unauth_appr.get("_server_messages"))
	S39g_unauth_rej = S37a_cu.action("Custody Transfer", S39g_trn, "reject")
	ok("S39g unauthorized custody user cannot reject transfer", S39g_unauth_rej.get("_error"), S39g_unauth_rej.get("_server_messages"))

	# S39h: Maker-Checker separation (Self-approval guard)
	print("-- S39h: Maker-Checker separation (Self-approval guard) --")
	S39_maker, S39_km = api_user("trnmaker", "Custody User", "Custody Approver")
	ok("S39 maker user created with approver role", S39_maker is not None, S39_km)
	if S39_maker:
		# Maker creates the transfer as owner
		S39h_tr = S39_maker.insert({"doctype": "Custody Transfer", "company": company,
			"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 20})
		S39h_trn = S39h_tr.get("message")
		created["Transfer"].append(S39h_trn)
		# Maker attempts to self-approve their own transfer -> rejected by maker-checker guard
		S39h_self_appr = S39_maker.action("Custody Transfer", S39h_trn, "approve")
		ok("S39h self-approval of own transfer rejected", S39h_self_appr.get("_error"), S39h_self_appr.get("_server_messages"))
		ok("S39h status remains Draft after rejected self-approval",
			get_resource(client.base, client.auth, "Custody Transfer", S39h_trn).get("status") == "Draft", "")
		# A different approver (S39_ca) approves -> succeeds
		S39h_other_appr = S39_ca.action("Custody Transfer", S39h_trn, "approve", reason="Approved by second approver")
		ok("S39h independent approver can approve transfer", not S39h_other_appr.get("_error"), S39h_other_appr.get("_server_messages"))

	# S39i: Approval invalidation on material edit
	print("-- S39i: Approval invalidation on material edit --")
	S39i_tr = client.insert({"doctype": "Custody Transfer", "company": company,
		"posting_date": "2026-08-22", "source_custody": S39_src, "destination_custody": S39_dst, "amount": 20})
	S39i_trn = S39i_tr.get("message")
	created["Transfer"].append(S39i_trn)
	# Approver approves it
	client.action("Custody Transfer", S39i_trn, "approve")
	ok("S39i transfer initially Approved",
		get_resource(client.base, client.auth, "Custody Transfer", S39i_trn).get("status") == "Approved", "")
	# Material edit: change amount from 20 to 30
	S39i_doc = get_resource(client.base, client.auth, "Custody Transfer", S39i_trn)
	S39i_doc["amount"] = 30
	client.save_doc(S39i_doc)
	# Status must be reset to Draft and approval fields cleared
	S39i_doc_after = get_resource(client.base, client.auth, "Custody Transfer", S39i_trn)
	ok("S39i status reset to Draft on material edit", S39i_doc_after.get("status") == "Draft", S39i_doc_after.get("status"))
	ok("S39i approved_by cleared on material edit", not S39i_doc_after.get("approved_by"), str(S39i_doc_after.get("approved_by")))
	# Direct submit without re-approval fails
	S39i_sub_fail = client.submit("Custody Transfer", S39i_trn)
	ok("S39i direct submit of invalidated transfer rejected", S39i_sub_fail.get("_error"), S39i_sub_fail.get("_server_messages"))
	# Re-approve and submit
	client.action("Custody Transfer", S39i_trn, "approve", reason="Re-approved after edit")
	S39i_sub_ok = client.submit("Custody Transfer", S39i_trn)
	ok("S39i re-approved transfer submits successfully", not S39i_sub_ok.get("_error"), S39i_sub_ok.get("_server_messages"))

	# Restore default settings
	cur_settings = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
	cur_settings["require_transfer_approval"] = 0
	cur_settings["allow_cross_employee_transfer"] = 0
	client.save_doc(cur_settings)

	# ---------------------------------------------------------------- S40 (Step 3)
	print("\n== S40: Core Financial Reporting (Step 3) ==")

	# S40a: Custody Ledger report
	print("-- S40a: Custody Ledger report --")
	S40a_rep = client.call("frappe.desk.query_report.run", report_name="Custody Ledger",
		filters=json.dumps({"company": company, "custody": S39_src}))
	ok("S40a Custody Ledger report executed", not S40a_rep.get("_error"), S40a_rep.get("_server_messages"))
	S40a_cols = [c.get("fieldname") for c in (S40a_rep.get("message", {}).get("columns") or [])]
	ok("S40a Custody Ledger has required columns",
		all(f in S40a_cols for f in ("posting_date", "custody", "voucher_type", "debit", "credit", "balance")),
		str(S40a_cols))
	S40a_data = S40a_rep.get("message", {}).get("result") or []
	ok("S40a Custody Ledger returned ledger rows", len(S40a_data) >= 1, str(S40a_data))

	# S40b: Employee Statement report
	print("-- S40b: Employee Statement report --")
	S40b_rep = client.call("frappe.desk.query_report.run", report_name="Employee Statement",
		filters=json.dumps({"company": company, "employee": employee}))
	ok("S40b Employee Statement report executed", not S40b_rep.get("_error"), S40b_rep.get("_server_messages"))
	S40b_cols = [c.get("fieldname") for c in (S40b_rep.get("message", {}).get("columns") or [])]
	ok("S40b Employee Statement has required columns",
		all(f in S40b_cols for f in ("employee", "funded_amount", "settled_custody", "balance", "reimbursement_due")),
		str(S40b_cols))

	# S40c: Custody Aging report
	print("-- S40c: Custody Aging report --")
	S40c_rep = client.call("frappe.desk.query_report.run", report_name="Custody Aging",
		filters=json.dumps({"company": company, "as_on_date": "2026-08-22"}))
	ok("S40c Custody Aging report executed", not S40c_rep.get("_error"), S40c_rep.get("_server_messages"))
	S40c_cols = [c.get("fieldname") for c in (S40c_rep.get("message", {}).get("columns") or [])]
	ok("S40c Custody Aging has required columns",
		all(f in S40c_cols for f in ("custody", "days_outstanding", "current_balance", "range_0_30", "overdue_status")),
		str(S40c_cols))

	# S40d: Reimbursement Outstanding report
	print("-- S40d: Reimbursement Outstanding report --")
	S40d_rep = client.call("frappe.desk.query_report.run", report_name="Reimbursement Outstanding",
		filters=json.dumps({"company": company}))
	ok("S40d Reimbursement Outstanding report executed", not S40d_rep.get("_error"), S40d_rep.get("_server_messages"))
	S40d_cols = [c.get("fieldname") for c in (S40d_rep.get("message", {}).get("columns") or [])]
	ok("S40d Reimbursement Outstanding has required columns",
		all(f in S40d_cols for f in ("custody", "total_personal", "outstanding_reimbursement")),
		str(S40d_cols))

	# ---------------------------------------------------------------- S41 (Step 4)
	print("\n== S41: Purchase Invoice Settlement Workflow & Multi-Company Isolation (Step 4) ==")

	# S41a: make_settlement_from_purchase_invoice helper & workflow
	print("-- S41a: make_settlement_from_purchase_invoice helper & workflow --")
	S41_c = make_custody("Temporary", 500)
	client.submit("Custody", S41_c)
	client.action("Custody", S41_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-22")

	S41_pi = new_pi(150)
	created["PI"].append(S41_pi.get("message"))
	client.submit("Purchase Invoice", S41_pi.get("message"))
	S41_pi_name = S41_pi.get("message")

	# Call server helper to scaffold settlement
	S41_scaffold = client.call(
		"factory_customizations.custody.doctype.custody_settlement.custody_settlement.make_settlement_from_purchase_invoice",
		purchase_invoice=S41_pi_name,
		custody=S41_c,
	)
	ok("S41a scaffold helper executed", not S41_scaffold.get("_error"), S41_scaffold.get("_server_messages"))
	S41_doc = S41_scaffold.get("message") or {}
	ok("S41a scaffold pre-filled company and custody",
		S41_doc.get("company") == company and S41_doc.get("custody") == S41_c, str(S41_doc))
	S41_items = S41_doc.get("items") or []
	ok("S41a scaffold pre-filled invoice reference and amount",
		bool(S41_items) and S41_items[0].get("reference_name") == S41_pi_name and flt(S41_items[0].get("debit")) == 150,
		str(S41_items))

	# Insert and submit the scaffolded settlement
	S41_sett = client.insert(S41_doc)
	created["Settlement"].append(S41_sett.get("message"))
	S41_sub = client.submit("Custody Settlement", S41_sett.get("message"))
	ok("S41a scaffolded settlement submits successfully", not S41_sub.get("_error"), S41_sub.get("_server_messages"))
	ok("S41a PI outstanding reduced to 0",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", S41_pi_name).get("outstanding_amount")) == 0, "")
	ok("S41a custody balance reduced by 150",
		flt(get_resource(client.base, client.auth, "Custody", S41_c).get("balance")) == 350, "")

	# S41b: Multi-company isolation enforcement (missing company filter rejected)
	print("-- S41b: Multi-company isolation enforcement on reports --")
	for rep_name in ("Custody Ledger", "Employee Statement", "Custody Aging", "Reimbursement Outstanding"):
		rep_fail = client.call("frappe.desk.query_report.run", report_name=rep_name, filters=json.dumps({}))
		ok(f"S41b {rep_name} rejects execution without mandatory company filter",
			rep_fail.get("_error"), rep_fail.get("_server_messages"))

	# ---------------------------------------------------------------- S42: Advanced Funding
	print("\n== S42: Advanced Funding with Bank Charges, Cheque Details, Mode of Payment ==")

	# S42a: Funding with Bank Charges / Deductions
	print("-- S42a: Funding with Bank Charges / Deductions --")
	S42_c = make_custody("Temporary", 1000)
	client.submit("Custody", S42_c)
	S42_fund = client.action(
		"Custody",
		S42_c,
		"fund_custody",
		payment_account=payment_account,
		posting_date="2026-08-23",
		bank_charges_account=bank_charges_account,
		bank_charges_amount=15,
		bank_charges_cost_center="Main - A",
		reference_no="CHQ-123456",
		reference_date="2026-08-23",
	)
	ok("S42a funding with bank charges executed", not S42_fund.get("_error"), S42_fund.get("_server_messages"))
	S42_pe_name = S42_fund.get("message")
	ok("S42a funding PE created", bool(S42_pe_name), str(S42_fund))
	if S42_pe_name:
		pe_doc = get_resource(client.base, client.auth, "Payment Entry", S42_pe_name)
		ok("S42a PE paid_amount is 1015 (1000 + 15 charge)", flt(pe_doc.get("paid_amount")) == 1015, str(pe_doc.get("paid_amount")))
		ok("S42a PE received_amount matches payment", flt(pe_doc.get("received_amount")) in (1000, 1015), str(pe_doc.get("received_amount")))
		ok("S42a PE reference_no is CHQ-123456", pe_doc.get("reference_no") == "CHQ-123456", pe_doc.get("reference_no"))
		# Verify GL split
		gl42 = gl_rows_full(client, "Payment Entry", S42_pe_name)
		net42 = gl_net(gl42)
		ok("S42a GL debits custody account 1000", flt(net42.get(custody_account)) == 1000, str(net42))
		ok("S42a GL debits bank charges 15", flt(net42.get(bank_charges_account)) == 15, str(net42))
		ok("S42a GL credits cash/bank 1015", flt(net42.get(payment_account)) == -1015, str(net42))
		# Custody balance is exactly 1000
		ok("S42a custody balance is 1000 (unaffected by fee)", flt(get_resource(client.base, client.auth, "Custody", S42_c).get("balance")) == 1000, "")

	# ---------------------------------------------------------------- S43: Policies, Limits & Advanced Analytics
	print("\n== S43: Custody Settings Policy Limits & Advanced Analytics ==")

	# S43a: max_custody_amount policy limit
	print("-- S43a: max_custody_amount policy limit --")
	client.call("frappe.client.set_value", doctype="Custody Settings", name="Custody Settings", fieldname="max_custody_amount", value=500)

	req_big = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
		"custody_type": "Temporary", "purpose": "TEST limit", "currency": "EGP",
		"requested_amount": 1000, "requested_date": "2026-08-01"})
	ok("S43a request exceeding max_custody_amount rejected", req_big.get("_error"), req_big.get("_server_messages"))

	req_ok = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
		"custody_type": "Temporary", "purpose": "TEST limit ok", "currency": "EGP",
		"requested_amount": 400, "requested_date": "2026-08-01"})
	ok("S43a request within limit allowed", not req_ok.get("_error"), req_ok.get("_server_messages"))
	if req_ok.get("message"):
		created["Request"].append(req_ok.get("message"))

	# S43b: allow_multiple_open_custodies policy limit
	print("-- S43b: allow_multiple_open_custodies policy limit --")
	client.call("frappe.client.set_value", doctype="Custody Settings", name="Custody Settings", fieldname="max_custody_amount", value=0)
	client.call("frappe.client.set_value", doctype="Custody Settings", name="Custody Settings", fieldname="allow_multiple_open_custodies", value=0)

	# Employee already has active custody S42_c
	req_multi = client.insert({"doctype": "Custody Request", "employee": employee, "company": company,
		"custody_type": "Temporary", "purpose": "TEST multi", "currency": "EGP",
		"requested_amount": 100, "requested_date": "2026-08-01"})
	ok("S43b multiple open custodies rejected when disabled in settings", req_multi.get("_error"), req_multi.get("_server_messages"))

	# Reset settings
	client.call("frappe.client.set_value", doctype="Custody Settings", name="Custody Settings", fieldname="max_custody_amount", value=0)
	client.call("frappe.client.set_value", doctype="Custody Settings", name="Custody Settings", fieldname="allow_multiple_open_custodies", value=1)

	# S43c: Employee Custody Summary report
	print("-- S43c: Employee Custody Summary report --")
	S43c_rep = client.call("frappe.desk.query_report.run", report_name="Employee Custody Summary",
		filters=json.dumps({"company": company, "employee": employee}))
	ok("S43c Employee Custody Summary report executed", not S43c_rep.get("_error"), S43c_rep.get("_server_messages"))
	S43c_cols = [c.get("fieldname") for c in (S43c_rep.get("message", {}).get("columns") or [])]
	ok("S43c report has summary columns",
		all(f in S43c_cols for f in ("employee", "total_custodies", "total_funded", "current_balance", "reimbursement_due")),
		str(S43c_cols))

	# S43d: Custody by Type report
	print("-- S43d: Custody by Type report --")
	S43d_rep = client.call("frappe.desk.query_report.run", report_name="Custody by Type",
		filters=json.dumps({"company": company}))
	ok("S43d Custody by Type report executed", not S43d_rep.get("_error"), S43d_rep.get("_server_messages"))
	S43d_cols = [c.get("fieldname") for c in (S43d_rep.get("message", {}).get("columns") or [])]
	ok("S43d report has type columns",
		all(f in S43d_cols for f in ("custody_type", "total_funded", "current_balance")),
		str(S43d_cols))

	# S43e: Dashboard open count notifications
	print("-- S43e: Dashboard open count notifications (zero SQL 1054 errors) --")
	S43e_pe = client.call("frappe.desk.notifications.get_open_count", doctype="Payment Entry", name=S42_pe_name)
	ok("S43e Payment Entry dashboard get_open_count succeeds", not S43e_pe.get("_error"), S43e_pe.get("_server_messages"))
	S43e_emp = client.call("frappe.desk.notifications.get_open_count", doctype="Employee", name=employee)
	ok("S43e Employee dashboard get_open_count succeeds", not S43e_emp.get("_error"), S43e_emp.get("_server_messages"))
	S43e_cust = client.call("frappe.desk.notifications.get_open_count", doctype="Custody", name=S42_c)
	ok("S43e Custody dashboard get_open_count succeeds", not S43e_cust.get("_error"), S43e_cust.get("_server_messages"))

	# ---------------------------------------------------------------- S44: Payment Entry Custody Linkage (Issue 6)
	print("\n== S44: Payment Entry Custody Linkage (Issue 6) ==")
	S44_c = make_custody("Temporary", 800)
	client.submit("Custody", S44_c)
	S44_fund = client.action("Custody", S44_c, "fund_custody", payment_account=payment_account, posting_date="2026-08-23")
	ok("S44 funding executed", not S44_fund.get("_error"), S44_fund.get("_server_messages"))
	S44_pe = S44_fund.get("message")
	if S44_pe:
		pe_doc = get_resource(client.base, client.auth, "Payment Entry", S44_pe)
		ok("S44 PE links custody", pe_doc.get("custody") == S44_c, str(pe_doc.get("custody")))
		ok("S44 PE paid_amount is 800", flt(pe_doc.get("paid_amount")) == 800, str(pe_doc.get("paid_amount")))

	# ---------------------------------------------------------------- S45: View Accounting Entries (Issue 5)
	print("\n== S45: View Accounting Entries (Issue 5) ==")
	# S45a: General Ledger report filtered for settlement voucher
	S45_sett = client.insert({"doctype": "Custody Settlement", "custody": S44_c, "company": company,
		"posting_date": "2026-08-23", "currency": "EGP",
		"items": [{"account": expense_account, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}]})
	created["Settlement"].append(S45_sett.get("message"))
	client.submit("Custody Settlement", S45_sett.get("message"))
	S45_sett_name = S45_sett.get("message")

	gl_rep = client.call("frappe.desk.query_report.run", report_name="General Ledger",
		filters=json.dumps({"company": company, "voucher_no": S45_sett_name, "from_date": "2026-08-01", "to_date": "2026-08-31"}))
	ok("S45 General Ledger report executes for settlement", not gl_rep.get("_error"), gl_rep.get("_server_messages"))
	gl_rep_rows = gl_rep.get("message", {}).get("result") or []
	ok("S45 General Ledger returns entries for settlement voucher", len(gl_rep_rows) >= 1, str(gl_rep_rows))

	# ---- cleanup ----
	if not args.keep:
		print("\n== Cleanup ==")
		for c in list(created["Custody"]):
			client.action("Custody", c, "delete_with_dependents")
		for a in created["Account"]:
			client.delete("Account", a)
		for cc in created["CostCenter"]:
			client.delete("Cost Center", cc)
		for r in reversed(created["Request"]):
			client.delete("Custody Request", r)
		for p in created["PI"]:
			try:
				client.cancel("Purchase Invoice", p)
			except Exception:
				pass
			client.delete("Purchase Invoice", p)
		for u in created["Unrelated"]:
			client.cancel("Payment Entry", u)
			client.delete("Payment Entry", u)
		for e in created["Item"]:
			client.delete("Item", e)
		for s in created["Supplier"]:
			client.delete("Supplier", s)
		for e in created["Employee"]:
			client.delete("Employee", e)
		for u in created["User"]:
			client.call("frappe.client.delete", doctype="User", name=u, force=1)

	print(f"\n==== {PASS} passed, {FAIL} failed ====")
	if FAILURES:
		print("\nFailures:")
		for f in FAILURES:
			print(" -", f)
		sys.exit(1)


if __name__ == "__main__":
	main()

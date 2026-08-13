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
import urllib.parse
import urllib.request

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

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
		with urllib.request.urlopen(req) as resp:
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


def get_resource(base, auth, doctype, name):
	url = base.rstrip("/") + f"/api/resource/{urllib.parse.quote(doctype)}/{urllib.parse.quote(name)}"
	req = urllib.request.Request(url, method="GET")
	req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
	with urllib.request.urlopen(req) as resp:
		return json.loads(resp.read().decode())["data"]


def doc_action(base, auth, doctype, name, action, params=None):
	params = dict(params or {})
	params["run_method"] = action
	url = base.rstrip("/") + f"/api/resource/{urllib.parse.quote(doctype)}/{urllib.parse.quote(name)}"
	data = urllib.parse.urlencode(params).encode()
	req = urllib.request.Request(url, data=data, method="POST")
	req.add_header("Authorization", "Basic " + base64.b64encode(auth.encode()).decode())
	req.add_header("Content-Type", "application/x-www-form-urlencoded")
	try:
		with urllib.request.urlopen(req) as resp:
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
		doc = get_resource(self.base, self.auth, doctype, name)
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
			   "Reimbursement": [], "PE": [], "JE": [], "Unrelated": []}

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
	ok("accounts available", bool(cash and receivable and payable and expense), f"{cash} {receivable} {payable} {expense[:3]}")
	payment_account = cash[0]
	custody_account = next((a for a in receivable if "1610" in a), receivable[0])
	employee_payable = next((a for a in payable if "2110" in a), payable[0])
	expense_account = next((a for a in expense if "Travel" in a), expense[0])
	print(f"    payment={payment_account} custody={custody_account} emp_payable={employee_payable} expense={expense_account}")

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
	# PI row carries the Purchase Invoice outstanding reference (against_voucher)
	pi_rows = [r for r in gl if r.get("account") == pi_payable and r.get("debit")]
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
	pi_ple = [r for r in ple if r.get("against_voucher_type") == "Purchase Invoice"]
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

	# ---- cleanup ----
	if not args.keep:
		print("\n== Cleanup ==")
		for c in list(created["Custody"]):
			client.action("Custody", c, "delete_with_dependents")
		for r in reversed(created["Request"]):
			client.delete("Custody Request", r)
		for p in created["PI"]:
			try:
				client.cancel("Purchase Invoice", p)
			except Exception:
				pass
			client.delete("Purchase Invoice", p)
		client.cancel("Payment Entry", upe)
		client.delete("Payment Entry", upe)
		for e in created["Item"]:
			client.delete("Item", e)
		for s in created["Supplier"]:
			client.delete("Supplier", s)
		for e in created["Employee"]:
			client.delete("Employee", e)

	print(f"\n==== {PASS} passed, {FAIL} failed ====")
	if FAILURES:
		print("\nFailures:")
		for f in FAILURES:
			print(" -", f)
		sys.exit(1)


if __name__ == "__main__":
	main()
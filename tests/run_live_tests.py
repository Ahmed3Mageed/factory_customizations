#!/usr/bin/env python3
"""API-driven test suite for the Custody Management app on a live Frappe site.

Run this AFTER the factory_customizations app is installed on the target site:

    python3 tests/run_live_tests.py [--site https://xxx.frappe.cloud] [--keep]

Credentials are read from the parent .env file (ERPNEXT_SITE / ERPNEXT_API_KEY /
ERPNEXT_API_SECRET). Uses only the Python standard library.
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
	if os.path.exists(path):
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
			# v1 resource endpoints return the method result under "data"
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
	"""Run a whitelisted document method via the REST resource endpoint.

	POST /api/resource/{doctype}/{name} with `run_method=<action>` executes the
	whitelisted method on the document (frappe.api.v1.execute_doc_method).
	"""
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
			# v1 resource endpoints return the method result under "data"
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
		# frappe.client.insert returns the full document; the suite uses the name
		if not res.get("_error") and isinstance(res.get("message"), dict):
			res["message"] = res["message"].get("name")
		return res

	def submit(self, doctype, name):
		doc = get_resource(self.base, self.auth, doctype, name)
		doc["docstatus"] = 1
		return self.call("frappe.client.submit", doc=json.dumps(doc))

	def cancel(self, doctype, name):
		return self.call("frappe.client.cancel", doctype=doctype, name=name)

	def get_value(self, doctype, name, field):
		return self.call("frappe.client.get_value", doctype=doctype, name=name, fieldname=field)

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


def main():
	parser = argparse.ArgumentParser()
	parser.add_argument("--site", default=None)
	parser.add_argument("--env", default=os.path.join(BASE_DIR, "..", ".env"))
	parser.add_argument("--keep", action="store_true", help="keep test records")
	args = parser.parse_args()

	env = load_env(args.env)
	site = args.site or env.get("ERPNEXT_SITE")
	key = env.get("ERPNEXT_API_KEY")
	secret = env.get("ERPNEXT_API_SECRET")
	if not all([site, key, secret]):
		sys.exit("Missing ERPNEXT_SITE / ERPNEXT_API_KEY / ERPNEXT_API_SECRET in env.")

	client = Client(site, key, secret)
	created = {"Employee": [], "Supplier": [], "Item": [], "PI": [], "Custody": [], "Settlement": [], "Request": [], "JE": []}

	print(f"== Setup on {site} ==")
	company = "A"

	# ---- accounts ----
	accts = client.call("frappe.client.get_list", doctype="Account",
		filters=json.dumps({"company": company}), fields=json.dumps(["name", "account_type", "root_type", "is_group"]), limit_page_length="0")
	acct = {a["name"]: a for a in accts.get("message", [])}
	def by_type(t):
		return [a["name"] for a in accts.get("message", []) if a.get("account_type") == t and not a.get("is_group")]
	cash = by_type("Cash") + by_type("Bank")
	receivable = by_type("Receivable")
	payable = by_type("Payable")
	ok("accounts available", bool(cash and receivable and payable), f"cash={cash} recv={receivable} pay={payable}")
	payment_account = cash[0]
	custody_account = next((a for a in receivable if "1610" in a), receivable[0])
	employee_payable = next((a for a in payable if "2110" in a), payable[0])
	print(f"    payment={payment_account} custody={custody_account} emp_payable={employee_payable}")

	# ---- employee, supplier, item ----
	emp_res = client.insert({
		"doctype": "Employee", "first_name": "TEST Custodian",
		"company": company, "date_of_joining": "2026-01-01", "date_of_birth": "1990-01-01",
		"gender": "Male", "status": "Active",
	})
	ok("employee created", not emp_res.get("_error"), emp_res.get("_server_messages"))
	employee = emp_res.get("message")
	if employee:
		created["Employee"].append(employee)

	sup_res = client.insert({
		"doctype": "Supplier", "supplier_name": "TEST Supplier", "supplier_group": "Services",
		"supplier_type": "Company",
	})
	ok("supplier created", not sup_res.get("_error"), sup_res.get("_server_messages"))
	supplier = sup_res.get("message")
	if supplier:
		created["Supplier"].append(supplier)

	item_res = client.insert({
		"doctype": "Item", "item_name": "TEST Stationery", "item_code": "TEST-ITEM-1",
		"item_group": "All Item Groups", "stock_uom": "Nos", "is_stock_item": 0, "is_purchase_item": 1,
	})
	ok("item created", not item_res.get("_error"), item_res.get("_server_messages"))
	item = item_res.get("message")
	if item:
		created["Item"].append(item)

	# ---- custody settings ----
	settings = client.get_value("Custody Settings", "Custody Settings", "name")
	if settings.get("message"):
		cur = get_resource(client.base, client.auth, "Custody Settings", "Custody Settings")
		rows = cur.get("defaults") or []
		rows = [r for r in rows if r.get("company") != company]
		rows.append({"company": company, "custody_account": custody_account,
			"employee_payable_account": employee_payable, "payment_account": payment_account,
			"return_to_account": payment_account})
		cur["defaults"] = rows
		upd = client.call("frappe.client.save", doc=json.dumps(cur))
		ok("custody settings saved", not upd.get("_error"), upd.get("_server_messages"))

	# ---- helpers ----
	def new_request(custody_type="Temporary", amount=1000):
		return client.insert({
			"doctype": "Custody Request", "employee": employee, "company": company,
			"custody_type": custody_type, "purpose": "TEST purpose", "currency": "EGP",
			"requested_amount": amount, "requested_date": "2026-08-01",
			"expected_return_date": "2026-08-31" if custody_type == "Temporary" else None,
		})

	def submit_custody(name):
		res = client.submit("Custody", name)
		return res

	def new_pi(amount, supplier_name=supplier):
		pi = client.insert({
			"doctype": "Purchase Invoice", "supplier": supplier_name, "company": company,
			"posting_date": "2026-08-02", "due_date": "2026-08-30", "currency": "EGP",
			"cost_center": "Main - A", "credit_to": employee_payable,
			"items": [{"item_code": item, "qty": 1, "rate": amount,
				"cost_center": "Main - A", "expense_account": "Travel Expenses - A"}],
		})
		return pi

	print("\n== Scenario 1: request -> approval -> issue ==")
	r1 = new_request()
	req_name = r1.get("message")
	created["Request"].append(req_name)
	ok("request created", bool(req_name), r1)

	s1 = client.submit("Custody Request", req_name)
	ok("request submitted -> Pending Approval",
		not s1.get("_error") and get_resource(client.base, client.auth, "Custody Request", req_name).get("status") == "Pending Approval", s1.get("_server_messages"))

	a1 = client.action("Custody Request", req_name, "approve", reason="approved by test")
	ok("request approved", not a1.get("_error"), a1.get("_server_messages"))

	c1 = client.action("Custody Request", req_name, "create_custody")
	custody = c1.get("message")
	created["Custody"].append(custody)
	ok("custody created from request", bool(custody), c1)

	sc = submit_custody(custody)
	ok("custody submitted -> issued", not sc.get("_error"), sc.get("_server_messages"))
	cust_doc = get_resource(client.base, client.auth, "Custody", custody)
	ok("custody status Issued", cust_doc.get("status") == "Issued", cust_doc.get("status"))
	ok("custody JE created", bool(cust_doc.get("journal_entry")), cust_doc)
	je = cust_doc.get("journal_entry")
	created["JE"].append(je)
	je_lines = (client.call("frappe.client.get", doctype="Journal Entry", name=je).get("message") or {}).get("accounts") or []
	accounts_in_je = {l["account"] for l in je_lines}
	ok("issue JE Dr Custody / Cr Cash", custody_account in accounts_in_je and payment_account in accounts_in_je, accounts_in_je)
	ok("issue JE debits exactly amount", sum(l.get("debit") or 0 for l in je_lines) == 1000, je_lines)

	print("\n== Scenario 2: temporary settlement against Purchase Invoice ==")
	pi = new_pi(600)
	created["PI"].append(pi.get("message"))
	s_pi = client.submit("Purchase Invoice", pi.get("message"))
	ok("purchase invoice submitted", not s_pi.get("_error"), s_pi.get("_server_messages"))
	pi_doc = get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message"))
	pi_payable = pi_doc.get("credit_to")

	sett = client.insert({
		"doctype": "Custody Settlement", "custody": custody, "company": company,
		"posting_date": "2026-08-03", "currency": "EGP",
		"items": [{"account": pi_payable, "reference_doctype": "Purchase Invoice",
			"reference_name": pi.get("message"), "debit": 600, "personal_amount": 0,
			"cost_center": "Main - A"}],
	})
	created["Settlement"].append(sett.get("message"))
	ss = client.submit("Custody Settlement", sett.get("message"))
	ok("settlement submitted", not ss.get("_error"), ss.get("_server_messages"))
	sett_doc = get_resource(client.base, client.auth, "Custody Settlement", sett.get("message"))
	ok("settlement JE created", bool(sett_doc.get("journal_entry")), sett_doc)
	created["JE"].append(sett_doc.get("journal_entry"))
	ok("PI outstanding reduced after settlement",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", pi.get("message")).get("outstanding_amount")) == 0,
		f"PI outstanding: {get_resource(client.base, client.auth, 'Purchase Invoice', pi.get('message')).get('outstanding_amount')}")
	ok("settlement balances (Dr PI payable / Cr Custody)",
		flt(sett_doc.get("custody_consumed")) == 600 and flt(sett_doc.get("total_personal")) == 0, sett_doc)
	ok("custody balance after settle = 400", flt(get_resource(client.base, client.auth, "Custody", custody).get("balance")) == 400,
		get_resource(client.base, client.auth, "Custody", custody).get("balance"))
	ok("temporary custody status Partially Settled",
		get_resource(client.base, client.auth, "Custody", custody).get("status") == "Partially Settled",
		get_resource(client.base, client.auth, "Custody", custody).get("status"))

	print("\n== Scenario 3: settle + return remaining cash ==")
	sett2 = client.insert({
		"doctype": "Custody Settlement", "custody": custody, "company": company,
		"posting_date": "2026-08-04", "currency": "EGP",
		"items": [{"account": employee_payable, "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}],
		"returned_amount": 300,
	})
	created["Settlement"].append(sett2.get("message"))
	ss2 = client.submit("Custody Settlement", sett2.get("message"))
	ok("return settlement submitted", not ss2.get("_error"), ss2.get("_server_messages"))
	ok("temporary custody Settled (balance 0)", get_resource(client.base, client.auth, "Custody", custody).get("status") == "Settled",
		get_resource(client.base, client.auth, "Custody", custody).get("status"))
	ok("balance 0", flt(get_resource(client.base, client.auth, "Custody", custody).get("balance")) == 0,
		get_resource(client.base, client.auth, "Custody", custody).get("balance"))
	ok("close works at zero balance", not client.action("Custody", custody, "close").get("_error"),
		client.action("Custody", custody, "close"))
	ok("status Closed", get_resource(client.base, client.auth, "Custody", custody).get("status") == "Closed",
		get_resource(client.base, client.auth, "Custody", custody).get("status"))

	print("\n== Scenario 4: permanent custody + replenishment + personal funding + reimbursement ==")
	pr = new_request("Permanent", 1000)
	req_name2 = pr.get("message")
	created["Request"].append(req_name2)
	client.submit("Custody Request", req_name2)
	client.action("Custody Request", req_name2, "approve")
	pc = client.action("Custody Request", req_name2, "create_custody").get("message")
	created["Custody"].append(pc)
	submit_custody(pc)
	ok("permanent custody Active", get_resource(client.base, client.auth, "Custody", pc).get("status") == "Active",
		get_resource(client.base, client.auth, "Custody", pc).get("status"))

	# settle 600 fully from custody
	pi2 = new_pi(600)
	created["PI"].append(pi2.get("message"))
	client.submit("Purchase Invoice", pi2.get("message"))
	pi2_doc = get_resource(client.base, client.auth, "Purchase Invoice", pi2.get("message"))
	ps1 = client.insert({
		"doctype": "Custody Settlement", "custody": pc, "company": company, "posting_date": "2026-08-05",
		"currency": "EGP",
		"items": [{"account": pi2_doc.get("credit_to"), "reference_doctype": "Purchase Invoice",
			"reference_name": pi2.get("message"), "debit": 600, "personal_amount": 0, "cost_center": "Main - A"}],
	})
	created["Settlement"].append(ps1.get("message"))
	client.submit("Custody Settlement", ps1.get("message"))
	ok("PI outstanding reduced after settlement",
		flt(get_resource(client.base, client.auth, "Purchase Invoice", pi2.get("message")).get("outstanding_amount")) == 0,
		f"PI outstanding: {get_resource(client.base, client.auth, 'Purchase Invoice', pi2.get('message')).get('outstanding_amount')}")
	ok("permanent balance after settle = 400", flt(get_resource(client.base, client.auth, "Custody", pc).get("balance")) == 400,
		get_resource(client.base, client.auth, "Custody", pc).get("balance"))

	# replenish 300
	rep = get_resource(client.base, client.auth, "Custody", pc)
	rep["replenishments"] = [{"replenishment_date": "2026-08-06", "amount": 300, "payment_account": payment_account}]
	upd = client.call("frappe.client.save", doc=json.dumps(rep))
	ok("replenishment row added", not upd.get("_error"), upd.get("_server_messages"))
	rr = client.action("Custody", pc, "replenish")
	ok("replenish submitted", not rr.get("_error"), rr.get("_server_messages"))
	ok("permanent balance after replenish = 700", flt(get_resource(client.base, client.auth, "Custody", pc).get("balance")) == 700,
		get_resource(client.base, client.auth, "Custody", pc).get("balance"))

	# personal-funded overspend: 1500 debit, 800 personal -> custody_consumed 700 (== balance)
	ps2 = client.insert({
		"doctype": "Custody Settlement", "custody": pc, "company": company, "posting_date": "2026-08-07",
		"currency": "EGP",
		"items": [{"account": employee_payable, "debit": 1500, "personal_amount": 800, "cost_center": "Main - A"}],
	})
	created["Settlement"].append(ps2.get("message"))
	ss3 = client.submit("Custody Settlement", ps2.get("message"))
	ok("personal-funded overspend settlement allowed", not ss3.get("_error"), ss3.get("_server_messages"))
	ok("permanent balance after personal settle = 0", flt(get_resource(client.base, client.auth, "Custody", pc).get("balance")) == 0,
		get_resource(client.base, client.auth, "Custody", pc).get("balance"))
	ok("total_personal = 800", flt(get_resource(client.base, client.auth, "Custody", pc).get("total_personal")) == 800,
		get_resource(client.base, client.auth, "Custody", pc).get("total_personal"))

	# reimbursement within personal funding
	reim = get_resource(client.base, client.auth, "Custody", pc)
	reim["reimbursements"] = [{"reimbursement_date": "2026-08-08", "amount": 800, "payment_account": payment_account}]
	client.call("frappe.client.save", doc=json.dumps(reim))
	re = client.action("Custody", pc, "reimburse")
	ok("reimbursement submitted", not re.get("_error"), re.get("_server_messages"))

	# reimbursement beyond personal funding -> must fail
	reim2 = get_resource(client.base, client.auth, "Custody", pc)
	reim2["reimbursements"].append({"reimbursement_date": "2026-08-08", "amount": 200, "payment_account": payment_account})
	client.call("frappe.client.save", doc=json.dumps(reim2))
	re2 = client.action("Custody", pc, "reimburse")
	ok("reimbursement beyond personal funding rejected", re2.get("_error"), re2)

	print("\n== Scenario 5: negative tests ==")
	# overspend fully from custody
	pz = new_request("Temporary", 100)
	req_name3 = pz.get("message")
	created["Request"].append(req_name3)
	client.submit("Custody Request", req_name3)
	client.action("Custody Request", req_name3, "approve")
	zc = client.action("Custody Request", req_name3, "create_custody").get("message")
	created["Custody"].append(zc)
	submit_custody(zc)
	zs = client.insert({
		"doctype": "Custody Settlement", "custody": zc, "company": company, "posting_date": "2026-08-09",
		"currency": "EGP", "items": [{"account": employee_payable, "debit": 200, "personal_amount": 0, "cost_center": "Main - A"}],
	})
	ok("overspend beyond custody balance rejected", zs.get("_error"), zs)

	# close with nonzero balance rejected
	cx = client.action("Custody", zc, "close")
	ok("close with nonzero balance rejected", cx.get("_error"), cx)

	# wrong account for reference rejected
	pi3 = new_pi(100)
	created["PI"].append(pi3.get("message"))
	client.submit("Purchase Invoice", pi3.get("message"))
	ws = client.insert({
		"doctype": "Custody Settlement", "custody": zc, "company": company, "posting_date": "2026-08-09",
		"currency": "EGP",
		"items": [{"account": payment_account, "reference_doctype": "Purchase Invoice",
			"reference_name": pi3.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}],
	})
	ok("account/reference mismatch rejected", ws.get("_error"), ws)

	# reference amount exceeds outstanding rejected
	pi4 = new_pi(60)
	created["PI"].append(pi4.get("message"))
	client.submit("Purchase Invoice", pi4.get("message"))
	pi4_doc = get_resource(client.base, client.auth, "Purchase Invoice", pi4.get("message"))
	xs = client.insert({
		"doctype": "Custody Settlement", "custody": zc, "company": company, "posting_date": "2026-08-09",
		"currency": "EGP",
		"items": [{"account": pi4_doc.get("credit_to"), "reference_doctype": "Purchase Invoice",
			"reference_name": pi4.get("message"), "debit": 100, "personal_amount": 0, "cost_center": "Main - A"}],
	})
	ok("settlement exceeding outstanding rejected", xs.get("_error"), xs)

	print("\n== Scenario 6: cancellation ==")
	# cancel the personal-funded settlement on permanent custody
	cc = client.cancel("Custody Settlement", ps2.get("message"))
	ok("settlement cancelled", not cc.get("_error"), cc.get("_server_messages"))
	ok("permanent balance restored to 700", flt(get_resource(client.base, client.auth, "Custody", pc).get("balance")) == 700,
		get_resource(client.base, client.auth, "Custody", pc).get("balance"))

	# cancel custody with submitted settlements -> rejected
	cc2 = client.cancel("Custody", pc)
	ok("custody cancel blocked while settlements exist", cc2.get("_error"), cc2)

	# cancel the plain settlement, then the temporary custody fully
	cc3 = client.cancel("Custody Settlement", sett2.get("message"))
	cc4 = client.cancel("Custody Settlement", sett.get("message"))
	cc5 = client.cancel("Custody", custody)
	ok("temporary custody fully cancelled after settlements cancelled",
		not cc3.get("_error") and not cc4.get("_error") and not cc5.get("_error"),
		(cc3.get("_server_messages"), cc4.get("_server_messages"), cc5.get("_server_messages")))

	# ---- cleanup ----
	if not args.keep:
		print("\n== Cleanup ==")
		# cancel settlements, custodies, requests, PIs, then delete created records
		for s in reversed(created["Settlement"]):
			client.cancel("Custody Settlement", s)
			client.call("frappe.client.delete", doctype="Custody Settlement", name=s)
		for c in reversed(created["Custody"]):
			client.cancel("Custody", c)
			client.call("frappe.client.delete", doctype="Custody", name=c)
		for r in reversed(created["Request"]):
			client.cancel("Custody Request", r)
			client.call("frappe.client.delete", doctype="Custody Request", name=r)
		for p in reversed(created["PI"]):
			client.cancel("Purchase Invoice", p)
			client.call("frappe.client.delete", doctype="Purchase Invoice", name=p)
		for e in reversed(created["Item"]):
			client.call("frappe.client.delete", doctype="Item", name=e)
		for s in reversed(created["Supplier"]):
			client.call("frappe.client.delete", doctype="Supplier", name=s)
		for e in reversed(created["Employee"]):
			client.call("frappe.client.delete", doctype="Employee", name=e)

	print(f"\n==== {PASS} passed, {FAIL} failed ====")
	if FAILURES:
		print("\nFailures:")
		for f in FAILURES:
			print(" -", f)
		sys.exit(1)


def flt(v):
	try:
		return float(v or 0)
	except (TypeError, ValueError):
		return 0.0


if __name__ == "__main__":
	main()

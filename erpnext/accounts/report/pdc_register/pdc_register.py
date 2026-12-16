# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from erpnext.accounts.report.utils import validate_date_range

FIELDS = [
	"name",
	"direction",
	"party",
	"bank_account",
	"cheque_no",
	"cheque_date",
	"amount",
	"status",
	"payment_entry",
]


def execute(filters=None):
	frappe.has_permission("Post Dated Cheque", throw=True)
	validate_date_range(filters)
	return get_columns(), get_data(filters or {})


def get_columns():
	return [
		{
			"label": _("Post Dated Cheque"),
			"fieldname": "name",
			"fieldtype": "Link",
			"options": "Post Dated Cheque",
			"width": 160,
		},
		{"label": _("Direction"), "fieldname": "direction", "fieldtype": "Data", "width": 90},
		{"label": _("Party"), "fieldname": "party", "fieldtype": "Data", "width": 160},
		{
			"label": _("Bank Account"),
			"fieldname": "bank_account",
			"fieldtype": "Link",
			"options": "Bank Account",
			"width": 160,
		},
		{"label": _("Cheque No"), "fieldname": "cheque_no", "fieldtype": "Data", "width": 110},
		{"label": _("Cheque Date"), "fieldname": "cheque_date", "fieldtype": "Date", "width": 100},
		{"label": _("Amount"), "fieldname": "amount", "fieldtype": "Currency", "width": 120},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{
			"label": _("Payment Entry"),
			"fieldname": "payment_entry",
			"fieldtype": "Link",
			"options": "Payment Entry",
			"width": 160,
		},
	]


def get_data(filters):
	conditions = []
	if filters.get("party"):
		conditions.append(["Post Dated Cheque", "party", "=", filters.get("party")])
	if filters.get("status"):
		conditions.append(["Post Dated Cheque", "status", "=", filters.get("status")])
	if filters.get("from_date"):
		conditions.append(["Post Dated Cheque", "cheque_date", ">=", filters.get("from_date")])
	if filters.get("to_date"):
		conditions.append(["Post Dated Cheque", "cheque_date", "<=", filters.get("to_date")])

	return frappe.qb.get_query(
		"Post Dated Cheque",
		fields=FIELDS,
		filters=conditions,
		order_by="cheque_date asc, name asc",
		ignore_permissions=False,
	).run(as_dict=True)

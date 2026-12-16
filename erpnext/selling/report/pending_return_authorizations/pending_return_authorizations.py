# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import IfNull
from frappe.utils import flt


def execute(filters: dict | None = None):
	filters = frappe._dict(filters or {})
	return get_columns(), get_data(filters)


def get_columns() -> list[dict]:
	return [
		{
			"label": _("Return Authorization"),
			"fieldname": "return_authorization",
			"fieldtype": "Link",
			"options": "Return Authorization",
			"width": 160,
		},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 110},
		{"label": _("Date"), "fieldname": "transaction_date", "fieldtype": "Date", "width": 100},
		{
			"label": _("Customer"),
			"fieldname": "customer",
			"fieldtype": "Link",
			"options": "Customer",
			"width": 150,
		},
		{
			"label": _("Delivery Note"),
			"fieldname": "delivery_note",
			"fieldtype": "Link",
			"options": "Delivery Note",
			"width": 150,
		},
		{
			"label": _("Item Code"),
			"fieldname": "item_code",
			"fieldtype": "Link",
			"options": "Item",
			"width": 140,
		},
		{"label": _("Condition"), "fieldname": "condition", "fieldtype": "Data", "width": 90},
		{"label": _("Approved Qty"), "fieldname": "approved_qty", "fieldtype": "Float", "width": 110},
		{"label": _("Returned Qty"), "fieldname": "returned_qty", "fieldtype": "Float", "width": 110},
		{"label": _("Pending Qty"), "fieldname": "pending_qty", "fieldtype": "Float", "width": 110},
	]


def get_data(filters: frappe._dict) -> list[dict]:
	ra = frappe.qb.DocType("Return Authorization")
	ra_item = frappe.qb.DocType("Return Authorization Item")

	query = (
		frappe.qb.from_(ra_item)
		.join(ra)
		.on(ra.name == ra_item.parent)
		.select(
			ra.name.as_("return_authorization"),
			ra.status,
			ra.transaction_date,
			ra.customer,
			ra.delivery_note,
			ra_item.item_code,
			ra_item.condition,
			ra_item.approved_qty,
			ra_item.returned_qty,
		)
		.where(ra.docstatus == 1)
		.where(ra.status.isin(["Approved", "Partly Returned"]))
		.where(IfNull(ra_item.approved_qty, 0) > IfNull(ra_item.returned_qty, 0))
		.orderby(ra.transaction_date, ra.name, ra_item.idx)
	)

	# only what the user may read: user permissions and sharing apply
	permitted = frappe.get_list("Return Authorization", filters={"docstatus": 1}, pluck="name", limit=0)
	if not permitted:
		return []
	query = query.where(ra.name.isin(permitted))

	for fieldname in ("company", "customer", "delivery_note"):
		if filters.get(fieldname):
			query = query.where(ra[fieldname] == filters[fieldname])

	if filters.get("from_date"):
		query = query.where(ra.transaction_date >= filters.from_date)
	if filters.get("to_date"):
		query = query.where(ra.transaction_date <= filters.to_date)

	precision = frappe.get_precision("Return Authorization Item", "approved_qty")
	rows = query.run(as_dict=True)
	for row in rows:
		row.pending_qty = flt(flt(row.approved_qty) - flt(row.returned_qty), precision)

	return rows

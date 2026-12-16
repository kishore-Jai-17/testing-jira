# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import flt, getdate

from erpnext.accounts.doctype.rebate_agreement.rebate_calculation import (
	calculate_rebate,
	fetch_invoice_lines,
	get_item_groups,
	line_matches,
)


def execute(filters: dict | None = None):
	filters = frappe._dict(filters or {})
	validate_filters(filters)
	return get_columns(), get_data(filters)


def validate_filters(filters):
	if not filters.company:
		frappe.throw(_("Company is mandatory"))

	# The query builder skips user permissions, and the API can omit the filter checks
	frappe.has_permission("Rebate Agreement", "report", throw=True)
	frappe.has_permission("Company", "select", filters.company, throw=True)

	if filters.from_date and filters.to_date and getdate(filters.from_date) > getdate(filters.to_date):
		frappe.throw(_("From Date cannot be after To Date"))


def get_columns() -> list[dict]:
	return [
		{
			"label": _("Rebate Agreement"),
			"fieldname": "agreement",
			"fieldtype": "Link",
			"options": "Rebate Agreement",
			"width": 160,
		},
		{"label": _("Party Type"), "fieldname": "party_type", "fieldtype": "Data", "width": 90},
		{
			"label": _("Party"),
			"fieldname": "party",
			"fieldtype": "Dynamic Link",
			"options": "party_type",
			"width": 160,
		},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 90},
		{"label": _("From Date"), "fieldname": "from_date", "fieldtype": "Date", "width": 100},
		{"label": _("To Date"), "fieldname": "to_date", "fieldtype": "Date", "width": 100},
		{
			"label": _("Earned"),
			"fieldname": "earned",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Settled"),
			"fieldname": "settled",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Pending"),
			"fieldname": "pending",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 120,
		},
		{
			"label": _("Currency"),
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"hidden": 1,
		},
	]


def get_agreements(filters) -> list[frappe._dict]:
	"""Agreements the user may read: user permissions and permission queries apply."""
	conditions = {"company": filters.company, "status": ["in", ["Active", "Expired"]]}

	if filters.party_type:
		conditions["party_type"] = filters.party_type
	if filters.party:
		conditions["party"] = filters.party
	if filters.status:
		conditions["status"] = filters.status
	if filters.from_date:
		conditions["to_date"] = [">=", getdate(filters.from_date)]
	if filters.to_date:
		conditions["from_date"] = ["<=", getdate(filters.to_date)]

	return frappe.get_list(
		"Rebate Agreement",
		filters=conditions,
		fields=[
			"name",
			"party_type",
			"party",
			"company",
			"status",
			"from_date",
			"to_date",
			"item",
			"item_group",
		],
		order_by="from_date asc, name asc",
		limit_page_length=0,
	)


def get_slabs(agreement_names: list[str]) -> dict[str, list]:
	slab = frappe.qb.DocType("Rebate Slab")
	rows = (
		frappe.qb.from_(slab)
		.select(slab.parent, slab.minimum_amount, slab.rebate_percent)
		.where(slab.parenttype == "Rebate Agreement")
		.where(slab.parent.isin(agreement_names))
		.orderby(slab.idx)
	).run(as_dict=True)

	slabs = {}
	for row in rows:
		slabs.setdefault(row.parent, []).append(row)
	return slabs


def get_settled(agreement_names: list[str]) -> dict[str, float]:
	settlement = frappe.qb.DocType("Rebate Settlement")
	rows = (
		frappe.qb.from_(settlement)
		.select(settlement.agreement, Sum(settlement.rebate_amount).as_("settled"))
		.where(settlement.docstatus == 1)
		.where(settlement.agreement.isin(agreement_names))
		.groupby(settlement.agreement)
	).run(as_dict=True)

	return {row.agreement: flt(row.settled) for row in rows}


def get_earned_lines(agreements) -> dict[tuple, list]:
	"""One query per party type, for all parties, companies and the widest date range."""
	lines = {}
	for party_type in ("Customer", "Supplier"):
		subset = [row for row in agreements if row.party_type == party_type]
		if not subset:
			continue

		lines[party_type] = fetch_invoice_lines(
			party_type,
			sorted({row.party for row in subset}),
			sorted({row.company for row in subset}),
			min(getdate(row.from_date) for row in subset),
			max(getdate(row.to_date) for row in subset),
		)
	return lines


def get_data(filters) -> list[dict]:
	agreements = get_agreements(filters)
	if not agreements:
		return []

	names = [row.name for row in agreements]
	slabs = get_slabs(names)
	settled = get_settled(names)
	invoice_lines = get_earned_lines(agreements)

	precision = frappe.get_precision("Rebate Settlement", "rebate_amount") or 2
	group_cache = {}
	currencies = {}

	data = []
	for agreement in agreements:
		item_groups = get_item_groups(agreement.item_group, group_cache)
		total = sum(
			flt(line.net_amount)
			for line in invoice_lines.get(agreement.party_type, [])
			if getdate(agreement.from_date) <= getdate(line.posting_date) <= getdate(agreement.to_date)
			and line_matches(agreement, line, item_groups)
		)

		earned = calculate_rebate(slabs.get(agreement.name, []), total, precision).amount
		settled_amount = flt(settled.get(agreement.name), precision)

		if agreement.company not in currencies:
			currencies[agreement.company] = frappe.get_cached_value(
				"Company", agreement.company, "default_currency"
			)

		data.append(
			{
				"agreement": agreement.name,
				"party_type": agreement.party_type,
				"party": agreement.party,
				"status": agreement.status,
				"from_date": agreement.from_date,
				"to_date": agreement.to_date,
				"earned": earned,
				"settled": settled_amount,
				"pending": flt(earned - settled_amount, precision),
				"currency": currencies[agreement.company],
			}
		)

	return data

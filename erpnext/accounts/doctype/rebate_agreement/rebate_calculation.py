# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Shared rebate rules.

The settlement and the Rebate Accrual report both call this module, so the lines
that qualify and the rebate they earn are worked out in one place.
"""

import frappe
from frappe.utils import flt, getdate
from frappe.utils.nestedset import get_descendants_of

INVOICE_DOCTYPES = {
	"Customer": ("Sales Invoice", "Sales Invoice Item", "customer"),
	"Supplier": ("Purchase Invoice", "Purchase Invoice Item", "supplier"),
}


def get_item_groups(item_group: str | None, cache: dict | None = None) -> set[str] | None:
	"""The item group and every group below it; None when the agreement has no item group."""
	if not item_group:
		return None

	if cache is not None and item_group in cache:
		return cache[item_group]

	groups = {item_group, *(get_descendants_of("Item Group", item_group) or [])}
	if cache is not None:
		cache[item_group] = groups

	return groups


def fetch_invoice_lines(
	party_type: str,
	parties: list[str],
	companies: list[str],
	from_date,
	to_date,
	item: str | None = None,
	item_groups: set[str] | None = None,
) -> list[frappe._dict]:
	"""Lines of submitted invoices in the date range (inclusive), in one query.

	Returns are included: their net amounts are already negative.
	"""
	invoice_doctype, item_doctype, party_field = INVOICE_DOCTYPES[party_type]

	invoice = frappe.qb.DocType(invoice_doctype)
	line = frappe.qb.DocType(item_doctype)

	query = (
		frappe.qb.from_(line)
		.inner_join(invoice)
		.on(line.parent == invoice.name)
		.select(
			line.name.as_("invoice_item"),
			line.parent.as_("invoice"),
			line.item_code,
			line.item_group,
			line.base_net_amount.as_("net_amount"),
			invoice.posting_date,
			invoice.is_return,
			invoice.company,
			invoice[party_field].as_("party"),
		)
		.where(invoice.docstatus == 1)
		.where(line.parenttype == invoice_doctype)
		.where(invoice[party_field].isin(parties))
		.where(invoice.company.isin(companies))
		.where(invoice.posting_date >= getdate(from_date))
		.where(invoice.posting_date <= getdate(to_date))
		.orderby(invoice.posting_date)
		.orderby(line.parent)
		.orderby(line.idx)
	)

	if item:
		query = query.where(line.item_code == item)
	if item_groups:
		query = query.where(line.item_group.isin(list(item_groups)))

	rows = query.run(as_dict=True)
	for row in rows:
		row.invoice_doctype = invoice_doctype

	return rows


def line_matches(agreement, row: frappe._dict, item_groups: set[str] | None) -> bool:
	if row.party != agreement.party or row.company != agreement.company:
		return False
	if agreement.item and row.item_code != agreement.item:
		return False
	if item_groups is not None and row.item_group not in item_groups:
		return False
	return True


def get_qualifying_lines(agreement, from_date, to_date) -> list[frappe._dict]:
	"""Lines of submitted invoices of the agreement's party that fall in the period."""
	item_groups = get_item_groups(agreement.item_group)
	rows = fetch_invoice_lines(
		agreement.party_type,
		[agreement.party],
		[agreement.company],
		from_date,
		to_date,
		item=agreement.item,
		item_groups=item_groups,
	)
	lines = [row for row in rows if line_matches(agreement, row, item_groups)]
	lines.sort(key=lambda row: (getdate(row.posting_date), row.invoice, row.invoice_item))
	return lines


def calculate_rebate(slabs, total: float, precision: int) -> frappe._dict:
	"""The highest slab whose minimum the total reaches applies to the whole total.

	Below the lowest minimum the rebate is zero. Only the amount is rounded.
	"""
	percent = 0.0
	for slab in sorted(slabs, key=lambda slab: flt(slab.minimum_amount)):
		if flt(total) >= flt(slab.minimum_amount):
			percent = flt(slab.rebate_percent)

	if flt(total) <= 0:
		percent = 0.0

	return frappe._dict(percent=percent, amount=flt(flt(total) * percent / 100, precision))

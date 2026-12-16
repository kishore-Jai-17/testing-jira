// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Rebate Settlement", {
	setup(frm) {
		frm.set_query("agreement", () => {
			let filters = { status: ["in", ["Active", "Expired"]] };
			if (frm.doc.company) filters.company = frm.doc.company;
			return { filters: filters };
		});
	},

	refresh(frm) {
		if (frm.doc.docstatus === 0 && !frm.is_new()) {
			frm.add_custom_button(__("Get Invoice Lines"), () =>
				frm.events.get_invoice_lines(frm),
			);
		}
	},

	agreement(frm) {
		if (!frm.doc.agreement) return;

		frappe.db
			.get_value("Rebate Agreement", frm.doc.agreement, [
				"from_date",
				"to_date",
			])
			.then(({ message }) => {
				if (!frm.doc.from_date) frm.set_value("from_date", message.from_date);
				if (!frm.doc.to_date) frm.set_value("to_date", message.to_date);
			});
	},

	get_invoice_lines(frm) {
		frm.call({
			doc: frm.doc,
			method: "get_invoice_lines",
			freeze: true,
			freeze_message: __("Loading invoice lines"),
			callback: () => {
				frm.dirty();
				frm.refresh();
			},
		});
	},
});

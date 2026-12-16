// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Post Dated Cheque", {
	setup(frm) {
		frm.set_query("bank_account", () => ({
			filters: { company: frm.doc.company, is_company_account: 1, disabled: 0 },
		}));
		frm.set_query("party_type", () => ({
			filters: { name: ["in", ["Customer", "Supplier"]] },
		}));
	},

	direction(frm) {
		if (!frm.is_new()) return;
		frm.set_value(
			"party_type",
			frm.doc.direction === "Issued" ? "Supplier" : "Customer",
		);
		frm.set_value("party", null);
		frm.clear_table("references");
		frm.refresh_field("references");
	},

	refresh(frm) {
		if (frm.is_new()) return;

		const call = (method, args) =>
			frappe
				.call({ doc: frm.doc, method, args, freeze: true })
				.then(() => frm.reload_doc());

		if (["Received", "Issued"].includes(frm.doc.status)) {
			frm.add_custom_button(
				__("Deposit"),
				() => call("deposit"),
				__("Actions"),
			);
			frm.add_custom_button(
				__("Return"),
				() =>
					frappe.confirm(__("Return this cheque to the party?"), () =>
						call("return_cheque"),
					),
				__("Actions"),
			);
			frm.add_custom_button(
				__("Cancel"),
				() =>
					frappe.confirm(__("Cancel this cheque?"), () =>
						call("cancel_cheque"),
					),
				__("Actions"),
			);
		}

		if (frm.doc.status === "Deposited") {
			frm.add_custom_button(
				__("Clear"),
				() =>
					frappe.prompt(
						{
							fieldname: "clearance_date",
							fieldtype: "Date",
							label: __("Clearance Date"),
							default: frappe.datetime.get_today(),
							reqd: 1,
						},
						(values) =>
							call("clear", { clearance_date: values.clearance_date }),
						__("Clear Cheque"),
					),
				__("Actions"),
			);
			frm.add_custom_button(
				__("Bounce"),
				() =>
					frappe.prompt(
						{
							fieldname: "reason",
							fieldtype: "Small Text",
							label: __("Reason"),
							reqd: 1,
						},
						(values) => call("bounce", { reason: values.reason }),
						__("Bounce Cheque"),
					),
				__("Actions"),
			);
		}
	},
});

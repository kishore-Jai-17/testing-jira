// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Rebate Agreement", {
	setup(frm) {
		frm.set_query("rebate_account", () => {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		frm.set_query("cost_center", () => {
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
				},
			};
		});

		frm.set_query("party_type", () => {
			return {
				filters: {
					name: ["in", ["Customer", "Supplier"]],
				},
			};
		});
	},

	refresh(frm) {
		if (frm.is_new()) return;

		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Activate"), () =>
				frm.events.run_action(frm, "activate"),
			);
		}

		if (["Draft", "Active"].includes(frm.doc.status)) {
			frm.add_custom_button(__("Cancel Agreement"), () =>
				frappe.confirm(__("Cancel this Rebate Agreement?"), () =>
					frm.events.run_action(frm, "cancel_agreement"),
				),
			);
		}

		if (["Active", "Expired"].includes(frm.doc.status)) {
			frm.add_custom_button(
				__("Rebate Settlement"),
				() =>
					frappe.new_doc("Rebate Settlement", {
						agreement: frm.doc.name,
					}),
				__("Create"),
			);
		}
	},

	party_type(frm) {
		frm.set_value("party", null);
	},

	item(frm) {
		if (frm.doc.item) frm.set_value("item_group", null);
	},

	item_group(frm) {
		if (frm.doc.item_group) frm.set_value("item", null);
	},

	run_action(frm, method) {
		frm.call({
			doc: frm.doc,
			method: method,
			freeze: true,
			callback: () => frm.reload_doc(),
		});
	},
});

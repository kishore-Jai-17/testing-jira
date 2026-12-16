from frappe import _


def get_data():
	return {
		"fieldname": "return_authorization",
		"transactions": [
			{"label": _("Returns"), "items": ["Delivery Note"]},
		],
	}

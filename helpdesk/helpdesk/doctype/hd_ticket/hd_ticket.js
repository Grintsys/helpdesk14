// Copyright (c) 2023, Frappe Technologies and contributors
// For license information, please see license.txt

frappe.ui.form.on("HD Ticket", {
	setup(frm) {
		frm.set_query("tipo_servicio", () => ({
			filters: {
				categoria: "Tipo de Servicio",
				activo: 1,
			},
		}));
		frm.set_query("etiqueta", "etiqueta", () => ({
			filters: {
				activo: 1,
			},
		}));
	},
});

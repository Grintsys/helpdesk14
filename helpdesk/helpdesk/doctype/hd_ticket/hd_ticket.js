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
	},
	refresh(frm) {
		if (!frm.is_new()) {
			frm.add_custom_button(__("Pre-clasificar con IA"), () => {
				frappe.call({
					method: "helpdesk.helpdesk.hooks.ai_classifier.reclassify_ticket_now",
					args: { ticket_name: frm.doc.name },
					freeze: true,
					freeze_message: __("Analizando ticket con Leaf AI (Gemini)..."),
					callback(r) {
						if (r.message && r.message.status === "ok") {
							frappe.show_alert({
								message: __("Ticket pre-clasificado con IA. Puedes editar cualquier campo si lo necesitas."),
								indicator: "green",
							});
							frm.reload_doc();
						}
					},
				});
			});
		}
	},
});

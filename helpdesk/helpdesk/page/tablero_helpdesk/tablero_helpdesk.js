frappe.pages["tablero-helpdesk"].on_page_load = function (wrapper) {
	var page = frappe.ui.make_app_page({
		parent: wrapper,
		title: __("Tablero Ejecutivo HelpDesk"),
		single_column: true,
	});
	wrapper.helpdesk_dashboard = new TableroHelpDeskApp(page, wrapper);
};

class TableroHelpDeskApp {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = wrapper;
		this.api_base = "helpdesk.helpdesk.page.tablero_helpdesk.tablero_helpdesk";
		this.active_view = "overview";
		this.last_data = null;
		this.search_term = "";
		this._initializing = true;

		this.setup_header_actions();
		this.setup_ui_layout();
		this.setup_filter_controls();
		this.set_date_range("this_year", false);
		this.bind_events();

		this._initializing = false;
		this.load_data();
	}

	esc(val) {
		return frappe.utils.escape_html(String(val === null || val === undefined ? "" : val));
	}

	fmt_num(val, decimals = 0) {
		return flt(val || 0).toLocaleString("es-HN", {
			minimumFractionDigits: decimals,
			maximumFractionDigits: decimals,
		});
	}

	setup_header_actions() {
		var me = this;
		this.page.set_primary_action(
			__("Actualizar Panel"),
			function () {
				me.load_data();
			},
			"refresh"
		);

		this.page.add_inner_button(__("Este Mes"), () => me.set_date_range("this_month", true));
		this.page.add_inner_button(__("Mes Anterior"), () => me.set_date_range("last_month", true));
		this.page.add_inner_button(__("Últimos 90 Días"), () => me.set_date_range("last_90", true));
		this.page.add_inner_button(__("Año Actual"), () => me.set_date_range("this_year", true));
		this.page.add_inner_button(__("Histórico"), () => me.set_date_range("all", true));

		this.page.add_menu_item(__("Exportar Excel (.xlsx)"), () => me.export_xlsx());
		this.page.add_menu_item(__("Imprimir Panel"), () => window.print());
	}

	setup_ui_layout() {
		var html = `
			<style>
				.hd-shell {
					font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Arial, sans-serif;
					display: flex;
					background: #f4f7fa;
					border-radius: 14px;
					overflow: hidden;
					border: 1px solid #dbe5ec;
					box-shadow: 0 6px 24px rgba(15, 35, 60, 0.07);
					min-height: 76vh;
				}
				.hd-sidebar {
					width: 240px;
					flex-shrink: 0;
					background: linear-gradient(175deg, #083244 0%, #0f455e 60%, #145e66 100%);
					color: #fff;
					display: flex;
					flex-direction: column;
					padding: 18px 14px;
				}
				.hd-brand {
					display: flex;
					align-items: center;
					padding: 4px 8px 16px;
					border-bottom: 1px solid rgba(255,255,255,0.15);
					margin-bottom: 14px;
				}
				.hd-brand-icon {
					width: 38px;
					height: 38px;
					border-radius: 10px;
					background: linear-gradient(135deg, #14b8a6 0%, #0d9488 100%);
					display: flex;
					align-items: center;
					justify-content: center;
					font-size: 16px;
					font-weight: 800;
					color: #fff;
					margin-right: 10px;
					flex-shrink: 0;
				}
				.hd-brand-title { font-weight: 700; font-size: 13.5px; line-height: 1.25; }
				.hd-brand-sub { font-size: 11px; color: rgba(255,255,255,0.72); }
				.hd-nav-btn {
					display: flex;
					align-items: center;
					gap: 9px;
					width: 100%;
					text-align: left;
					padding: 10px 12px;
					margin-bottom: 6px;
					border: 0;
					border-radius: 9px;
					background: transparent;
					color: rgba(255,255,255,0.82);
					font-size: 13px;
					font-weight: 600;
					cursor: pointer;
					transition: all 0.15s ease;
				}
				.hd-nav-btn:hover { background: rgba(255,255,255,0.12); color: #fff; }
				.hd-nav-btn.active {
					background: rgba(255,255,255,0.18);
					color: #fff;
					box-shadow: inset 3px 0 0 #2dd4bf;
				}
				.hd-main { flex: 1; min-width: 0; padding: 20px 22px; overflow-x: auto; }
				.hd-filters {
					display: grid;
					grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
					gap: 10px;
					background: #fff;
					padding: 12px 14px 4px;
					border-radius: 12px;
					border: 1px solid #e2e8f0;
					margin-bottom: 18px;
				}
				.hd-kpi-grid {
					display: grid;
					grid-template-columns: repeat(auto-fit, minmax(175px, 1fr));
					gap: 14px;
					margin-bottom: 20px;
				}
				.hd-kpi {
					background: #fff;
					border-radius: 12px;
					padding: 16px 18px;
					border: 1px solid #e2e8f0;
					border-top: 4px solid #083244;
					box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
				}
				.hd-kpi-label { font-size: 11.5px; font-weight: 700; text-transform: uppercase; letter-spacing: 0.04em; color: #64748b; }
				.hd-kpi-value { font-size: 26px; font-weight: 800; color: #083244; margin: 6px 0 2px; line-height: 1.1; }
				.hd-kpi-sub { font-size: 12px; color: #64748b; }
				.hd-panels-2 { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 18px; }
				@media (max-width: 900px) {
					.hd-shell { flex-direction: column; }
					.hd-sidebar { width: 100%; }
					.hd-panels-2 { grid-template-columns: 1fr; }
				}
				.hd-card {
					background: #fff;
					border-radius: 12px;
					padding: 18px 20px;
					border: 1px solid #e2e8f0;
					box-shadow: 0 2px 8px rgba(15, 23, 42, 0.04);
					margin-bottom: 16px;
				}
				.hd-card-title { font-size: 15px; font-weight: 700; color: #083244; margin-bottom: 14px; display: flex; justify-content: space-between; align-items: center; }
				.hd-bar-row { margin-bottom: 12px; }
				.hd-bar-meta { display: flex; justify-content: space-between; font-size: 13px; margin-bottom: 4px; color: #334155; font-weight: 600; }
				.hd-bar-track { height: 10px; background: #e2e8f0; border-radius: 999px; overflow: hidden; }
				.hd-bar-fill { height: 100%; border-radius: 999px; transition: width 0.35s ease; }
				.hd-table-wrap { overflow-x: auto; }
				.hd-table { width: 100%; border-collapse: collapse; font-size: 13px; }
				.hd-table th {
					text-align: left;
					padding: 10px 12px;
					background: #f8fafc;
					color: #475569;
					font-size: 11.5px;
					text-transform: uppercase;
					letter-spacing: 0.04em;
					border-bottom: 1px solid #e2e8f0;
				}
				.hd-table td { padding: 10px 12px; border-bottom: 1px solid #f1f5f9; color: #1e293b; vertical-align: middle; }
				.hd-table tr:hover td { background: #f8fafc; }
				.hd-num { text-align: right; font-variant-numeric: tabular-nums; font-weight: 600; }
				.hd-badge { display: inline-block; padding: 3px 10px; border-radius: 999px; font-size: 11.5px; font-weight: 700; }
				.hd-badge-Open { background: #dbeafe; color: #1d4ed8; }
				.hd-badge-Replied { background: #fef3c7; color: #92400e; }
				.hd-badge-Resolved { background: #dcfce7; color: #166534; }
				.hd-badge-Closed { background: #e2e8f0; color: #475569; }
				.hd-search {
					width: 260px;
					max-width: 100%;
					padding: 7px 12px;
					border: 1px solid #cbd5e1;
					border-radius: 8px;
					font-size: 13px;
				}
				.hd-link { color: #083244; font-weight: 700; text-decoration: none; }
				.hd-link:hover { text-decoration: underline; color: #0d9488; }
			</style>

			<div class="hd-shell">
				<aside class="hd-sidebar">
					<div class="hd-brand">
						<div class="hd-brand-icon">HD</div>
						<div>
							<div class="hd-brand-title">HelpDesk GRINTSYS</div>
							<div class="hd-brand-sub">Analítica de Soporte</div>
						</div>
					</div>
					<button class="hd-nav-btn active" data-view="overview"><i class="fa fa-dashboard"></i> Resumen Ejecutivo</button>
					<button class="hd-nav-btn" data-view="by_customer"><i class="fa fa-building"></i> Por Cliente</button>
					<button class="hd-nav-btn" data-view="by_service"><i class="fa fa-cogs"></i> Servicios y Categorías</button>
					<button class="hd-nav-btn" data-view="tickets"><i class="fa fa-ticket"></i> Detalle de Tickets</button>
				</aside>
				<div class="hd-main">
					<div class="hd-filters" id="hd-filter-bar"></div>
					<div id="hd-content-area">
						<div style="padding:40px;text-align:center;color:#64748b;">Cargando indicadores de HelpDesk...</div>
					</div>
				</div>
			</div>
		`;
		$(this.page.body).html(html);
	}

	setup_filter_controls() {
		var me = this;
		var $bar = $(this.wrapper).find("#hd-filter-bar");
		this.filters = {};

		const defs = [
			{ fieldname: "from_date", label: __("Desde"), fieldtype: "Date" },
			{ fieldname: "to_date", label: __("Hasta"), fieldtype: "Date" },
			{ fieldname: "cliente", label: __("Cliente"), fieldtype: "Link", options: "Customer" },
			{
				fieldname: "tipo_servicio",
				label: __("Tipo de Servicio"),
				fieldtype: "Link",
				options: "Etiqueta",
				get_query: () => ({ filters: { categoria: "Tipo de Servicio", activo: 1 } }),
			},
			{
				fieldname: "status",
				label: __("Estado"),
				fieldtype: "Select",
				options: "\nOpen\nReplied\nResolved\nClosed",
			},
			{ fieldname: "ticket_type", label: __("Categoría"), fieldtype: "Link", options: "HD Ticket Type" },
		];

		defs.forEach((df) => {
			var $cell = $("<div></div>").appendTo($bar);
			var ctrl = frappe.ui.form.make_control({
				parent: $cell,
				df: Object.assign({}, df, {
					change: function () {
						if (!me._initializing) me.load_data();
					},
				}),
				render_input: true,
			});
			ctrl.refresh();
			me.filters[df.fieldname] = ctrl;
		});
	}

	bind_events() {
		var me = this;
		$(this.wrapper).on("click", ".hd-nav-btn", function () {
			me.active_view = $(this).data("view");
			$(me.wrapper).find(".hd-nav-btn").removeClass("active");
			$(this).addClass("active");
			me.render();
		});

		$(this.wrapper).on("input", "#hd-ticket-search", function () {
			me.search_term = ($(this).val() || "").toLowerCase();
			me.render_tickets_table();
		});
	}

	set_date_range(preset, reload) {
		var today_str = frappe.datetime.get_today();
		var from_str = null;
		var to_str = today_str;

		if (preset === "this_month") {
			from_str = frappe.datetime.month_start(today_str);
		} else if (preset === "last_month") {
			var prev = frappe.datetime.add_months(today_str, -1);
			from_str = frappe.datetime.month_start(prev);
			to_str = frappe.datetime.month_end(prev);
		} else if (preset === "last_90") {
			from_str = frappe.datetime.add_days(today_str, -90);
		} else if (preset === "this_year") {
			from_str = today_str.slice(0, 4) + "-01-01";
		} else if (preset === "all") {
			from_str = "";
			to_str = "";
		}

		this._initializing = true;
		this.filters.from_date.set_value(from_str || "");
		this.filters.to_date.set_value(to_str || "");
		this._initializing = false;
		if (reload) this.load_data();
	}

	get_filter_values() {
		return {
			from_date: this.filters.from_date.get_value() || null,
			to_date: this.filters.to_date.get_value() || null,
			cliente: this.filters.cliente.get_value() || null,
			tipo_servicio: this.filters.tipo_servicio.get_value() || null,
			status: this.filters.status.get_value() || null,
			ticket_type: this.filters.ticket_type.get_value() || null,
		};
	}

	load_data() {
		var me = this;
		frappe.call({
			method: this.api_base + ".get_dashboard_data",
			args: this.get_filter_values(),
			callback: function (r) {
				me.last_data = r.message || null;
				me.render();
			},
		});
	}

	export_xlsx() {
		var args = this.get_filter_values();
		var qs = Object.keys(args)
			.filter((k) => args[k])
			.map((k) => encodeURIComponent(k) + "=" + encodeURIComponent(args[k]))
			.join("&");
		window.open("/api/method/" + this.api_base + ".export_xlsx" + (qs ? "?" + qs : ""), "_blank");
	}

	render() {
		if (!this.last_data) return;
		var $area = $(this.wrapper).find("#hd-content-area");
		if (this.active_view === "overview") {
			$area.html(this.build_overview_html(this.last_data));
		} else if (this.active_view === "by_customer") {
			$area.html(this.build_customer_html(this.last_data));
		} else if (this.active_view === "by_service") {
			$area.html(this.build_service_html(this.last_data));
		} else {
			$area.html(this.build_tickets_wrapper_html());
			this.render_tickets_table();
		}
	}

	build_overview_html(d) {
		var k = d.kpis;
		var total = k.total_tickets || 1;
		var statusBars = d.status_breakdown
			.map((s) => {
				var pct = Math.round((s.count / total) * 100);
				return `
					<div class="hd-bar-row">
						<div class="hd-bar-meta">
							<span>${this.esc(s.label)}</span>
							<span>${this.fmt_num(s.count)} (${pct}%)</span>
						</div>
						<div class="hd-bar-track">
							<div class="hd-bar-fill" style="width:${pct}%;background:${s.color};"></div>
						</div>
					</div>
				`;
			})
			.join("");

		var maxHrs = Math.max.apply(null, d.by_service.map((x) => x.horas_total).concat([1]));
		var serviceBars = d.by_service.length
			? d.by_service
					.slice(0, 6)
					.map((s) => {
						var pct = Math.round((s.horas_total / maxHrs) * 100);
						return `
							<div class="hd-bar-row">
								<div class="hd-bar-meta">
									<span>${this.esc(s.tipo_servicio)}</span>
									<span>${this.fmt_num(s.horas_total, 2)} h · ${this.fmt_num(s.total)} tkt</span>
								</div>
								<div class="hd-bar-track">
									<div class="hd-bar-fill" style="width:${pct}%;background:#0d9488;"></div>
								</div>
							</div>
						`;
					})
					.join("")
			: '<div style="color:#64748b;font-size:13px;">Sin datos en el período.</div>';

		var topCustomers = d.by_customer
			.slice(0, 8)
			.map(
				(c) => `
				<tr>
					<td><strong>${this.esc(c.cliente)}</strong></td>
					<td class="hd-num">${this.fmt_num(c.total)}</td>
					<td class="hd-num" style="color:${c.pendientes ? "#dc2626" : "#16a34a"};">${this.fmt_num(c.pendientes)}</td>
					<td class="hd-num">${this.fmt_num(c.peso_total, 2)}</td>
					<td class="hd-num">${this.fmt_num(c.horas_total, 2)} h</td>
				</tr>
			`
			)
			.join("");

		return `
			<div class="hd-kpi-grid">
				<div class="hd-kpi" style="border-top-color:#083244;">
					<div class="hd-kpi-label">Total Tickets</div>
					<div class="hd-kpi-value">${this.fmt_num(k.total_tickets)}</div>
					<div class="hd-kpi-sub">${this.fmt_num(k.unique_customers)} clientes atendidos</div>
				</div>
				<div class="hd-kpi" style="border-top-color:#dc2626;">
					<div class="hd-kpi-label">Sin Resolver</div>
					<div class="hd-kpi-value" style="color:#dc2626;">${this.fmt_num(k.pending_total)}</div>
					<div class="hd-kpi-sub">${this.fmt_num(k.open_count)} abiertos · ${this.fmt_num(k.replied_count)} respondidos</div>
				</div>
				<div class="hd-kpi" style="border-top-color:#16a34a;">
					<div class="hd-kpi-label">Resueltos / Cerrados</div>
					<div class="hd-kpi-value" style="color:#15803d;">${this.fmt_num(k.done_total)}</div>
					<div class="hd-kpi-sub">Tasa resolución: ${this.fmt_num(k.resolution_rate, 1)}%</div>
				</div>
				<div class="hd-kpi" style="border-top-color:#0d9488;">
					<div class="hd-kpi-label">Horas de Soporte</div>
					<div class="hd-kpi-value">${this.fmt_num(k.total_hours, 2)} h</div>
					<div class="hd-kpi-sub">Prom: ${this.fmt_num(k.avg_hours, 2)} h / ticket</div>
				</div>
				<div class="hd-kpi" style="border-top-color:#d97706;">
					<div class="hd-kpi-label">Peso Acumulado</div>
					<div class="hd-kpi-value">${this.fmt_num(k.total_weight, 2)}</div>
					<div class="hd-kpi-sub">Prom: ${this.fmt_num(k.avg_weight, 2)} pts / ticket</div>
				</div>
			</div>

			<div class="hd-panels-2">
				<div class="hd-card">
					<div class="hd-card-title">Distribución por Estado</div>
					${statusBars}
				</div>
				<div class="hd-card">
					<div class="hd-card-title">Horas por Tipo de Servicio</div>
					${serviceBars}
				</div>
			</div>

			<div class="hd-card">
				<div class="hd-card-title">
					<span>Top Clientes por Esfuerzo de Soporte</span>
					<span style="font-size:12px;color:#64748b;font-weight:500;">${this.fmt_num(k.unassigned_customer)} sin cliente asignado</span>
				</div>
				<div class="hd-table-wrap">
					<table class="hd-table">
						<thead>
							<tr>
								<th>Cliente</th>
								<th class="hd-num">Tickets</th>
								<th class="hd-num">Sin Resolver</th>
								<th class="hd-num">Peso Total</th>
								<th class="hd-num">Horas Soporte</th>
							</tr>
						</thead>
						<tbody>${topCustomers || '<tr><td colspan="5" style="text-align:center;color:#64748b;">Sin datos</td></tr>'}</tbody>
					</table>
				</div>
			</div>
		`;
	}

	build_customer_html(d) {
		var rows = d.by_customer
			.map(
				(c) => `
				<tr>
					<td><strong>${this.esc(c.cliente)}</strong></td>
					<td class="hd-num">${this.fmt_num(c.total)}</td>
					<td class="hd-num" style="color:${c.pendientes ? "#dc2626" : "#16a34a"};">${this.fmt_num(c.pendientes)}</td>
					<td class="hd-num">${this.fmt_num(c.resueltos)}</td>
					<td class="hd-num">${this.fmt_num(c.peso_total, 2)}</td>
					<td class="hd-num">${this.fmt_num(c.horas_total, 2)} h</td>
					<td>${this.esc(c.ultimo_ticket)}</td>
				</tr>
			`
			)
			.join("");

		return `
			<div class="hd-card">
				<div class="hd-card-title">Resumen de Soporte por Cliente (Listo para Facturación)</div>
				<div class="hd-table-wrap">
					<table class="hd-table">
						<thead>
							<tr>
								<th>Cliente</th>
								<th class="hd-num">Total Tickets</th>
								<th class="hd-num">Sin Resolver</th>
								<th class="hd-num">Resueltos / Cerrados</th>
								<th class="hd-num">Peso Total</th>
								<th class="hd-num">Horas Soporte</th>
								<th>Último Ticket</th>
							</tr>
						</thead>
						<tbody>${rows || '<tr><td colspan="7" style="text-align:center;color:#64748b;">Sin tickets</td></tr>'}</tbody>
					</table>
				</div>
			</div>
		`;
	}

	build_service_html(d) {
		var srvRows = d.by_service
			.map(
				(s) => `
				<tr>
					<td><strong>${this.esc(s.tipo_servicio)}</strong></td>
					<td class="hd-num">${this.fmt_num(s.total)}</td>
					<td class="hd-num" style="color:${s.pendientes ? "#dc2626" : "#16a34a"};">${this.fmt_num(s.pendientes)}</td>
					<td class="hd-num">${this.fmt_num(s.resueltos)}</td>
					<td class="hd-num">${this.fmt_num(s.peso_total, 2)}</td>
					<td class="hd-num">${this.fmt_num(s.horas_total, 2)} h</td>
				</tr>
			`
			)
			.join("");

		var typeRows = d.by_type
			.map(
				(t) => `
				<tr>
					<td><strong>${this.esc(t.ticket_type)}</strong></td>
					<td class="hd-num">${this.fmt_num(t.total)}</td>
					<td class="hd-num">${this.fmt_num(t.pendientes)}</td>
					<td class="hd-num">${this.fmt_num(t.peso_total, 2)}</td>
					<td class="hd-num">${this.fmt_num(t.horas_total, 2)} h</td>
				</tr>
			`
			)
			.join("");

		return `
			<div class="hd-card">
				<div class="hd-card-title">Desglose por Tipo de Servicio</div>
				<div class="hd-table-wrap">
					<table class="hd-table">
						<thead>
							<tr>
								<th>Tipo de Servicio</th>
								<th class="hd-num">Total Tickets</th>
								<th class="hd-num">Sin Resolver</th>
								<th class="hd-num">Resueltos</th>
								<th class="hd-num">Peso Total</th>
								<th class="hd-num">Horas Soporte</th>
							</tr>
						</thead>
						<tbody>${srvRows || '<tr><td colspan="6" style="text-align:center;color:#64748b;">Sin datos</td></tr>'}</tbody>
					</table>
				</div>
			</div>
			<div class="hd-card">
				<div class="hd-card-title">Desglose por Categoría de Problema</div>
				<div class="hd-table-wrap">
					<table class="hd-table">
						<thead>
							<tr>
								<th>Categoría</th>
								<th class="hd-num">Total Tickets</th>
								<th class="hd-num">Sin Resolver</th>
								<th class="hd-num">Peso Total</th>
								<th class="hd-num">Horas Soporte</th>
							</tr>
						</thead>
						<tbody>${typeRows || '<tr><td colspan="5" style="text-align:center;color:#64748b;">Sin datos</td></tr>'}</tbody>
					</table>
				</div>
			</div>
		`;
	}

	build_tickets_wrapper_html() {
		return `
			<div class="hd-card">
				<div class="hd-card-title">
					<span>Detalle de Tickets</span>
					<input id="hd-ticket-search" class="hd-search" type="text" placeholder="Buscar por #ticket, cliente o asunto..." value="${this.esc(this.search_term)}" />
				</div>
				<div class="hd-table-wrap" id="hd-tickets-table-body"></div>
			</div>
		`;
	}

	render_tickets_table() {
		if (!this.last_data) return;
		var term = this.search_term || "";
		var list = this.last_data.tickets.filter((t) => {
			if (!term) return true;
			return (
				(t.name || "").toLowerCase().includes(term) ||
				(t.subject || "").toLowerCase().includes(term) ||
				(t.cliente_erp || "").toLowerCase().includes(term) ||
				(t.tipo_servicio || "").toLowerCase().includes(term)
			);
		});

		var rows = list
			.map(
				(t) => `
				<tr>
					<td><a class="hd-link" href="/app/hd-ticket/${encodeURIComponent(t.name)}">#${this.esc(t.name)}</a></td>
					<td>${this.esc(t.cliente_erp || "—")}</td>
					<td>${this.esc(t.subject)}</td>
					<td>${this.esc(t.tipo_servicio || "—")}</td>
					<td><span class="hd-badge hd-badge-${this.esc(t.status)}">${this.esc(t.status_label)}</span></td>
					<td class="hd-num">${this.fmt_num(t.peso_ticket, 2)}</td>
					<td class="hd-num">${this.fmt_num(t.horas_soporte, 2)} h</td>
					<td>${this.esc(t.creation)}</td>
				</tr>
			`
			)
			.join("");

		$(this.wrapper)
			.find("#hd-tickets-table-body")
			.html(`
				<table class="hd-table">
					<thead>
						<tr>
							<th>Ticket</th>
							<th>Cliente</th>
							<th>Asunto</th>
							<th>Tipo de Servicio</th>
							<th>Estado</th>
							<th class="hd-num">Peso</th>
							<th class="hd-num">Horas</th>
							<th>Fecha</th>
						</tr>
					</thead>
					<tbody>${rows || '<tr><td colspan="8" style="text-align:center;color:#64748b;">Sin tickets que coincidan</td></tr>'}</tbody>
				</table>
			`);
	}
}

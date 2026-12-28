from io import BytesIO

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today
import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

STATUS_LABELS_ES = {
	"Open": "Abierto",
	"Replied": "Respondido",
	"Resolved": "Resuelto",
	"Closed": "Cerrado",
}


def _check_permissions():
	if not frappe.has_permission("HD Ticket", "read"):
		frappe.throw(_("No tienes permisos para consultar Tickets de HelpDesk."), frappe.PermissionError)


def _build_where(from_date=None, to_date=None, cliente=None, tipo_servicio=None, status=None, ticket_type=None):
	clauses = ["1=1"]
	params = {}

	if from_date:
		clauses.append("DATE(creation) >= %(from_date)s")
		params["from_date"] = str(getdate(from_date))
	if to_date:
		clauses.append("DATE(creation) <= %(to_date)s")
		params["to_date"] = str(getdate(to_date))
	if cliente:
		clauses.append("IFNULL(cliente_erp, '') = %(cliente)s")
		params["cliente"] = cliente
	if tipo_servicio:
		clauses.append("IFNULL(tipo_servicio, '') = %(tipo_servicio)s")
		params["tipo_servicio"] = tipo_servicio
	if status:
		clauses.append("status = %(status)s")
		params["status"] = status
	if ticket_type:
		clauses.append("IFNULL(ticket_type, '') = %(ticket_type)s")
		params["ticket_type"] = ticket_type

	return " AND ".join(clauses), params


@frappe.whitelist()
def get_dashboard_data(
	from_date=None,
	to_date=None,
	cliente=None,
	tipo_servicio=None,
	status=None,
	ticket_type=None,
):
	_check_permissions()
	where_sql, params = _build_where(from_date, to_date, cliente, tipo_servicio, status, ticket_type)

	tickets = frappe.db.sql(
		f"""
		SELECT
			name,
			subject,
			status,
			priority,
			ticket_type,
			IFNULL(cliente_erp, '') AS cliente_erp,
			IFNULL(tipo_servicio, '') AS tipo_servicio,
			IFNULL(peso_ticket, 0) AS peso_ticket,
			IFNULL(horas_soporte, 0) AS horas_soporte,
			IFNULL(raised_by, '') AS raised_by,
			creation,
			modified
		FROM `tabHD Ticket`
		WHERE {where_sql}
		ORDER BY creation DESC
		""",
		params,
		as_dict=True,
	)

	total_tickets = len(tickets)
	open_count = 0
	replied_count = 0
	resolved_count = 0
	closed_count = 0
	total_hours = 0.0
	total_weight = 0.0
	unassigned_customer = 0
	unique_customers = set()

	by_customer_map = {}
	by_service_map = {}
	by_type_map = {}
	by_month_map = {}

	ticket_rows = []
	for t in tickets:
		st = t.status or "Open"
		hrs = flt(t.horas_soporte)
		wt = flt(t.peso_ticket)
		cust = t.cliente_erp or "Sin Cliente Asignado"
		srv = t.tipo_servicio or "Sin Tipo de Servicio"
		ttype = t.ticket_type or "Sin Categoría"
		ym = str(t.creation)[:7] if t.creation else "Sin Fecha"

		if st == "Open":
			open_count += 1
		elif st == "Replied":
			replied_count += 1
		elif st == "Resolved":
			resolved_count += 1
		elif st == "Closed":
			closed_count += 1

		is_pending = st in ("Open", "Replied")
		total_hours += hrs
		total_weight += wt

		if t.cliente_erp:
			unique_customers.add(t.cliente_erp)
		else:
			unassigned_customer += 1

		# Aggregate by customer
		c_agg = by_customer_map.setdefault(
			cust,
			{
				"cliente": cust,
				"has_customer": bool(t.cliente_erp),
				"total": 0,
				"pendientes": 0,
				"resueltos": 0,
				"peso_total": 0.0,
				"horas_total": 0.0,
				"ultimo_ticket": str(t.creation)[:16],
			},
		)
		c_agg["total"] += 1
		if is_pending:
			c_agg["pendientes"] += 1
		else:
			c_agg["resueltos"] += 1
		c_agg["peso_total"] += wt
		c_agg["horas_total"] += hrs

		# Aggregate by service type
		s_agg = by_service_map.setdefault(
			srv,
			{
				"tipo_servicio": srv,
				"total": 0,
				"pendientes": 0,
				"resueltos": 0,
				"peso_total": 0.0,
				"horas_total": 0.0,
			},
		)
		s_agg["total"] += 1
		if is_pending:
			s_agg["pendientes"] += 1
		else:
			s_agg["resueltos"] += 1
		s_agg["peso_total"] += wt
		s_agg["horas_total"] += hrs

		# Aggregate by ticket type
		tt_agg = by_type_map.setdefault(
			ttype,
			{"ticket_type": ttype, "total": 0, "pendientes": 0, "horas_total": 0.0, "peso_total": 0.0},
		)
		tt_agg["total"] += 1
		if is_pending:
			tt_agg["pendientes"] += 1
		tt_agg["horas_total"] += hrs
		tt_agg["peso_total"] += wt

		# Aggregate by month
		m_agg = by_month_map.setdefault(ym, {"mes": ym, "total": 0, "horas": 0.0, "peso": 0.0})
		m_agg["total"] += 1
		m_agg["horas"] += hrs
		m_agg["peso"] += wt

		ticket_rows.append(
			{
				"name": str(t.name),
				"subject": t.subject or "",
				"status": st,
				"status_label": STATUS_LABELS_ES.get(st, st),
				"cliente_erp": t.cliente_erp or "",
				"tipo_servicio": t.tipo_servicio or "",
				"ticket_type": t.ticket_type or "",
				"peso_ticket": wt,
				"horas_soporte": hrs,
				"raised_by": t.raised_by or "",
				"creation": str(t.creation)[:16] if t.creation else "",
			}
		)

	pending_total = open_count + replied_count
	done_total = resolved_count + closed_count
	resolution_rate = round((done_total / total_tickets) * 100, 1) if total_tickets else 0.0
	avg_hours = round(total_hours / total_tickets, 2) if total_tickets else 0.0
	avg_weight = round(total_weight / total_tickets, 2) if total_tickets else 0.0

	by_customer = sorted(by_customer_map.values(), key=lambda x: (x["horas_total"], x["total"]), reverse=True)
	by_service = sorted(by_service_map.values(), key=lambda x: (x["horas_total"], x["total"]), reverse=True)
	by_type = sorted(by_type_map.values(), key=lambda x: x["total"], reverse=True)
	by_month = sorted(by_month_map.values(), key=lambda x: x["mes"])

	return {
		"kpis": {
			"total_tickets": total_tickets,
			"open_count": open_count,
			"replied_count": replied_count,
			"pending_total": pending_total,
			"resolved_count": resolved_count,
			"closed_count": closed_count,
			"done_total": done_total,
			"resolution_rate": resolution_rate,
			"total_hours": round(total_hours, 2),
			"avg_hours": avg_hours,
			"total_weight": round(total_weight, 2),
			"avg_weight": avg_weight,
			"unique_customers": len(unique_customers),
			"unassigned_customer": unassigned_customer,
		},
		"status_breakdown": [
			{"status": "Open", "label": "Abierto", "count": open_count, "color": "#2563eb"},
			{"status": "Replied", "label": "Respondido", "count": replied_count, "color": "#d97706"},
			{"status": "Resolved", "label": "Resuelto", "count": resolved_count, "color": "#16a34a"},
			{"status": "Closed", "label": "Cerrado", "count": closed_count, "color": "#64748b"},
		],
		"by_customer": by_customer,
		"by_service": by_service,
		"by_type": by_type,
		"by_month": by_month,
		"tickets": ticket_rows,
	}


@frappe.whitelist()
def export_xlsx(
	from_date=None,
	to_date=None,
	cliente=None,
	tipo_servicio=None,
	status=None,
	ticket_type=None,
):
	_check_permissions()
	data = get_dashboard_data(from_date, to_date, cliente, tipo_servicio, status, ticket_type)

	wb = openpyxl.Workbook()
	header_fill = PatternFill(start_color="083244", end_color="083244", fill_type="solid")
	header_font = Font(color="FFFFFF", bold=True, size=11)

	def _style_sheet(ws, headers, rows):
		ws.append(headers)
		for col_idx in range(1, len(headers) + 1):
			cell = ws.cell(row=1, column=col_idx)
			cell.fill = header_fill
			cell.font = header_font
			cell.alignment = Alignment(horizontal="center", vertical="center")
		for r in rows:
			ws.append(r)
		for col_idx in range(1, len(headers) + 1):
			max_len = max((len(str(ws.cell(row=row_i, column=col_idx).value or "")) for row_i in range(1, ws.max_row + 1)), default=12)
			ws.column_dimensions[get_column_letter(col_idx)].width = min(max(max_len + 4, 14), 48)

	# Sheet 1: Por Cliente
	ws1 = wb.active
	ws1.title = "Por Cliente"
	_style_sheet(
		ws1,
		["Cliente", "Total Tickets", "Sin Resolver", "Resueltos / Cerrados", "Peso Total", "Horas Soporte", "Último Ticket"],
		[
			[r["cliente"], r["total"], r["pendientes"], r["resueltos"], round(r["peso_total"], 2), round(r["horas_total"], 2), r["ultimo_ticket"]]
			for r in data["by_customer"]
		],
	)

	# Sheet 2: Por Tipo de Servicio
	ws2 = wb.create_sheet("Por Tipo de Servicio")
	_style_sheet(
		ws2,
		["Tipo de Servicio", "Total Tickets", "Sin Resolver", "Resueltos / Cerrados", "Peso Total", "Horas Soporte"],
		[
			[r["tipo_servicio"], r["total"], r["pendientes"], r["resueltos"], round(r["peso_total"], 2), round(r["horas_total"], 2)]
			for r in data["by_service"]
		],
	)

	# Sheet 3: Detalle de Tickets
	ws3 = wb.create_sheet("Detalle de Tickets")
	_style_sheet(
		ws3,
		["Ticket", "Cliente", "Asunto", "Estado", "Tipo de Servicio", "Categoría", "Peso", "Horas", "Correo", "Fecha Creación"],
		[
			[t["name"], t["cliente_erp"] or "Sin Cliente", t["subject"], t["status_label"], t["tipo_servicio"], t["ticket_type"], t["peso_ticket"], t["horas_soporte"], t["raised_by"], t["creation"]]
			for t in data["tickets"]
		],
	)

	buf = BytesIO()
	wb.save(buf)
	frappe.local.response.filename = f"tablero-helpdesk-{today()}.xlsx"
	frappe.local.response.filecontent = buf.getvalue()
	frappe.local.response.type = "binary"

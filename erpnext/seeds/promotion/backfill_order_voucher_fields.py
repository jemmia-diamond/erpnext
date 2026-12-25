import frappe
from frappe.utils import flt

from erpnext.selling.doctype.sales_order.services.order_tier_voucher import MARKER, TIER_TITLE


def execute():
	"""Fill the hidden order voucher fields on Promotions made by the Sales Order voucher buttons
	before the fields existed (description starts with MARKER).

	Custom: exact amount (no % in title) or the "(CTKM tuỳ chỉnh)" comment on the Promotion; else Tier.
	Plain SQL: frappe.get_all right after the schema sync saw no columns for tabPromotion.
	"""
	custom_names = set(
		frappe.db.sql(
			"""select reference_name from `tabComment`
			where reference_doctype = 'Promotion' and comment_type = 'Comment' and content like %s""",
			("%CTKM tuỳ chỉnh%",),
			pluck=True,
		)
	)
	promos = frappe.db.sql(
		"""select name, title, description from `tabPromotion`
		where description like %s and ifnull(order_voucher_type, '') = ''""",
		(f"{MARKER}%",),
		as_dict=True,
	)
	for promo in promos:
		match = TIER_TITLE.search(promo.title or "")
		percent = flt(match.group(1).replace(",", ".")) if match else 0
		frappe.db.sql(
			"""update `tabPromotion` set order_voucher_type = %s, order_voucher_percent = %s,
			order_voucher_sales_order = %s where name = %s""",
			(
				"Custom" if not percent or promo.name in custom_names else "Tier",
				percent,
				promo.description[len(MARKER) :].strip() or None,
				promo.name,
			),
		)

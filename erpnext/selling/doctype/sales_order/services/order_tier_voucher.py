# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Order-value tier voucher (e.g. 120tr+ → 2%) for a Sales Order, created from the
"Tạo CTKM theo % đơn" button on a Sales Order Item.

Haravan allows one discount per line, so the tier discount is baked into the
LINEDISCOUNT by sales. In ERP it used to be recorded by hand as a one-off
"Voucher X (2% đơn hàng) - ORDERxxx" Promotion. This creates that Promotion
(priority set per tier, default G4) and adds it to the chosen line.
"""

import json
import re

import frappe
from frappe import _
from frappe.utils import cint, escape_html, flt, get_fullname, get_url, getdate

from erpnext.utilities import lark

DEFAULT_PRIORITY = "G4"
# Per-order voucher groups: applied after the tier voucher, so not part of its base.
VOUCHER_PRIORITIES = {"G4", "G6"}
MARKER = "Auto-created order tier voucher for Sales Order"
# Promotion.order_voucher_type
TIER, CUSTOM = "Tier", "Custom"
# Selling Settings "Max Vouchers per Order Group" left empty.
DEFAULT_MAX_VOUCHERS = 3
# Hand-made tier vouchers: "Voucher 3.162.000 (2% đơn hàng) - ...", "(2% đơn)", "(1% tổng đơn)"
TIER_TITLE = re.compile(r"\(\s*(\d+(?:[.,]\d+)?)\s*%\s*(?:tổng\s+)?đơn", re.IGNORECASE)

# Sales Order Item `type` values that are loose diamonds ("trừ vào viên").
DIAMOND_TYPES = {
	"kim cương viên",
	"round",
	"oval",
	"marquise",
	"cushion",
	"radiant",
	"princess",
	"emerald",
	"pear",
	"heart",
	"asscher",
}


@frappe.whitelist()
def get_tier_percents():
	"""Tier %s, so the client script can tell a tier CTKM on a line the same way the server does."""
	rules = frappe.get_cached_doc("Selling Settings").order_tier_voucher_rules or []
	return sorted({flt(rule.discount_percent) for rule in rules})


@frappe.whitelist()
def preview_order_tier_voucher(
	sales_order_name, item_name=None, percent=None, custom=0, amount=None, priority=None, lines=None
):
	"""What the button would create, for sales to review before confirming. Creates nothing.

	percent: the operator's choice in the dialog; empty = the tier detected from the order value.
	custom: any % (or, with amount, any exact amount) typed by the operator ("Tạo CTKM tuỳ chỉnh"), no tier needed.
	priority: G4 or G6 chosen in the dialog; empty = the tier rule's (custom: G4).
	lines: this order's lines as on screen (see _use_screen_lines).
	"""
	sales_order = frappe.get_doc("Sales Order", sales_order_name)
	sales_order.check_permission("read")
	_use_screen_lines(sales_order, lines)
	plan = _plan(
		sales_order,
		item_name=item_name,
		percent=percent,
		custom=frappe.utils.cint(custom),
		amount=amount,
		priority=priority,
	)
	target = plan.target
	price_now = _line_unit_price(target, plan.promos, skip_vouchers=False)
	price_after = price_now - plan.amount / flt(target.qty or 1)
	return {
		"title": plan.title,
		"priority": plan.priority,
		"percent": plan.percent,
		"fixed_amount": plan.fixed_amount,
		"effective_percent": round(plan.amount * 100 / plan.order_value, 2) if plan.order_value else None,
		"detected_percent": flt(plan.detected_rule.discount_percent) if plan.detected_rule else None,
		"percents": plan.percents,
		"order_value": plan.order_value,
		"group_orders": plan.group_orders,
		"amount": plan.amount,
		"item_name": target.item_name,
		"price_list_rate": flt(target.price_list_rate),
		"price_now": price_now,
		"price_after": price_after,
		"rate": flt(target.rate),
		"diff": abs(flt(target.rate) - price_after) * flt(target.qty or 1),
	}


@frappe.whitelist()
def create_order_tier_voucher_for(
	sales_order_name, item_name=None, percent=None, custom=0, amount=None, priority=None, lines=None
):
	"""Manual button: with item_name the voucher goes on that line; otherwise on the main diamond line."""
	sales_order = frappe.get_doc("Sales Order", sales_order_name)
	sales_order.check_permission("write")
	_use_screen_lines(sales_order, lines)
	custom = frappe.utils.cint(custom)
	promotion, target = create_order_tier_voucher(
		sales_order, item_name=item_name, percent=percent, custom=custom, amount=amount, priority=priority
	)
	_notify_voucher(promotion, sales_order, custom)
	return {
		"name": promotion.name,
		"title": promotion.title,
		"item": target.name,
		"new_promotions": target.new_promotions,
	}


def create_order_tier_voucher(
	sales_order, item_name=None, percent=None, custom=False, amount=None, priority=None
):
	"""Create the tier voucher and add it to a line (the given item, or the main diamond line).

	Throws the reason when it doesn't apply. Returns (promotion, target item).
	"""
	plan = _plan(
		sales_order, item_name=item_name, percent=percent, custom=custom, amount=amount, priority=priority
	)

	promotion = frappe.get_doc(
		{
			"doctype": "Promotion",
			"title": plan.title,
			"description": f"{MARKER} {sales_order.name}",
			"priority": plan.priority,
			"scope": "Line Item",
			"discount_type": "Fix Amount",
			"discount_amount": plan.amount,
			"promotion_type": "Khác",
			"start_date": plan.today,
			"end_date": plan.today,
			# One-off voucher for this order: off the active list right away (MKT, 15/12).
			# Still findable for re-created orders in the same month (promotion_query ignores is_active).
			"is_active": 0,
			"is_expired": 1,
			"promotion_month": frappe.db.get_value("Promotion Month", {"title": plan.month_label}),
			"promotion_group": plan.settings.order_tier_voucher_promotion_group,
			"order_voucher_type": CUSTOM if custom else TIER,
			"order_voucher_percent": plan.percent or 0,
			"order_voucher_sales_order": sales_order.name,
		}
	).insert(ignore_permissions=True)

	plan.target.db_set(
		"new_promotions",
		json.dumps([*_get_promotions(plan.target), promotion.name]),
		update_modified=False,
	)
	return promotion, plan.target


# Line fields the dialog may send as they are on screen (unsaved edits included).
SCREEN_LINE_FIELDS = ("new_promotions", "qty", "rate", "amount", "price_list_rate")


def _use_screen_lines(sales_order, lines):
	"""Use this order's lines as on screen instead of as saved: {item name: {new_promotions, qty, ...}}.

	Sales often add / remove promotion pills and click the button before saving. Read from the DB,
	a removed voucher still counts (ORDER118761: the 890.352 voucher counted twice, false "lệch" warning).
	The new voucher is then added to the on-screen list, so the DB matches what the form will save.
	"""
	if not lines:
		return
	if isinstance(lines, str):
		lines = json.loads(lines)
	for item in sales_order.get("items") or []:
		screen = lines.get(item.name)
		if not isinstance(screen, dict):
			continue
		for field in SCREEN_LINE_FIELDS:
			if field in screen:
				value = screen[field]
				item.set(field, json.dumps(value) if field == "new_promotions" else flt(value))


def _notify_voucher(promotion, sales_order, custom):
	"""Every voucher (tier or custom): a comment on the Promotion (who, which order) and a message to the MKT Lark group."""
	kind = "CTKM tuỳ chỉnh" if custom else "CTKM % đơn"
	order = sales_order.get("order_number") or sales_order.name
	user = get_fullname(frappe.session.user)
	order_link = f'<a href="/desk/sales-order/{sales_order.name}">{escape_html(order)}</a>'
	settings = (
		frappe.db.get_value(
			"Selling Settings",
			None,
			["order_tier_voucher_no_comment", "order_tier_voucher_lark_chat_id"],
			as_dict=True,
		)
		or frappe._dict()
	)
	if not cint(settings.order_tier_voucher_no_comment):
		promotion.add_comment(
			"Comment",
			_("{0} vừa tạo voucher này ({1}) cho đơn {2}.").format(escape_html(user), kind, order_link),
		)
	chat_id = settings.order_tier_voucher_lark_chat_id
	if chat_id and lark.is_configured():
		frappe.enqueue(
			"erpnext.selling.doctype.sales_order.services.order_tier_voucher.notify_voucher",
			queue="short",
			enqueue_after_commit=True,
			chat_id=chat_id,
			text=f"{user} vừa tạo voucher ({kind})\n"
			f"Đơn: {order}\n"
			f"Voucher: {promotion.title}\n"
			f"{get_url(f'/desk/promotion/{promotion.name}')}",
		)


def notify_voucher(chat_id, text):
	"""Background job: a failed Lark message is logged, never blocks the voucher."""
	try:
		lark.send_group_text(chat_id, text)
	except Exception:
		frappe.log_error(title="Lark: order voucher notification")


def _plan(sales_order, item_name=None, percent=None, custom=False, amount=None, priority=None):
	"""Work out the voucher (amount, title, target line) without creating anything.

	custom: the operator's % (any 0-100) or exact amount is used as is, whatever the order value.
	priority: G4 or G6 from the dialog, over the tier rule's.
	"""

	def skip(reason):
		frappe.throw(reason, title=_("Không tạo được CTKM"))

	settings = frappe.get_cached_doc("Selling Settings")

	excluded = _normalized_lines(settings.order_tier_voucher_excluded_types)
	lines = [
		item
		for item in sales_order.get("items") or []
		if flt(item.amount) > 0 and _norm(item.get("type")) not in excluded
	]
	if not lines:
		return skip(_("Đơn không có sản phẩm nào được tính CTKM % đơn hàng"))

	if item_name:
		target = next((item for item in lines if item.name == item_name), None)
		if not target:
			return skip(_("Sản phẩm này không được tính CTKM % đơn hàng"))
	else:
		diamonds = [item for item in lines if _norm(item.get("type")) in DIAMOND_TYPES]
		target = max(diamonds or lines, key=lambda item: flt(item.amount))

	# Split orders: the tier is on the whole group (uncancelled orders only), and the voucher limit too.
	other_lines, group_orders = _other_group_lines(sales_order, excluded)
	group_lines = lines + other_lines

	# Up to N vouchers per group (MKT, 23/12: sales split the discount over stone / setting).
	vouchers = _find_vouchers(group_lines)
	max_vouchers = cint(settings.order_tier_voucher_max_per_group) or DEFAULT_MAX_VOUCHERS
	if len(vouchers) >= max_vouchers:
		return skip(
			_("Nhóm đơn đã đủ {0} voucher: {1}").format(max_vouchers, "; ".join(v.title for v in vouchers))
		)

	promos = _load_promotions(group_lines)
	order_value = sum(_line_value_before_vouchers(item, promos) for item in group_lines)
	rules = settings.order_tier_voucher_rules or []
	detected_rule = _match_rule(rules, order_value)
	if priority and priority not in VOUCHER_PRIORITIES:
		return skip(_("Priority chỉ được chọn G4 hoặc G6"))
	fixed_amount = bool(custom and amount not in (None, ""))
	if fixed_amount:
		rule = frappe._dict(discount_percent=None, priority=DEFAULT_PRIORITY)
	elif custom:
		rule = frappe._dict(discount_percent=flt(percent), priority=DEFAULT_PRIORITY)
		if not 0 < rule.discount_percent < 100:
			return skip(_("Nhập mức % lớn hơn 0 và nhỏ hơn 100"))
	elif percent not in (None, ""):
		# Operator's choice in the dialog: any % from the tier table.
		rule = next((r for r in rules if flt(r.discount_percent) == flt(percent)), None)
		if not rule:
			return skip(_("Mức {0}% không có trong danh sách CTKM % đơn hàng").format(percent))
	else:
		rule = detected_rule
	if not rule:
		return skip(_("Giá trị đơn {0} chưa đạt mức CTKM % đơn hàng nào").format(_vnd(order_value)))
	if not custom:
		# Each tier % once per group; other vouchers go through "Tạo CTKM tuỳ chỉnh".
		used = next((v for v in vouchers if v.percent == flt(rule.discount_percent)), None)
		if used:
			return skip(
				_("Mức {0}% đã được tạo cho nhóm đơn: {1}").format(
					f"{flt(rule.discount_percent):g}", used.title
				)
			)

	if fixed_amount:
		# Exact amount typed by the operator, kept as is (no rounding).
		amount = flt(amount)
		if not 0 < amount < flt(target.amount):
			return skip(_("Nhập số tiền lớn hơn 0 và nhỏ hơn giá dòng {0}").format(_vnd(flt(target.amount))))
	else:
		amount = round(order_value * flt(rule.discount_percent) / 100, -3)
	if amount <= 0:
		return skip(_("Số tiền CTKM bằng 0"))

	today = getdate()
	month_label = f"{today.month:02d}.{today.year}"
	group_name = (
		sales_order.get("split_order_group_name") or sales_order.get("order_number") or sales_order.name
	)
	label = "" if fixed_amount else f" ({flt(rule.discount_percent):g}% đơn hàng)"
	return frappe._dict(
		settings=settings,
		target=target,
		promos=promos,
		rule=rule,
		detected_rule=detected_rule,
		percent=None if fixed_amount else flt(rule.discount_percent),
		fixed_amount=fixed_amount,
		percents=sorted({flt(r.discount_percent) for r in rules}),
		order_value=order_value,
		group_orders=group_orders,
		amount=amount,
		priority=priority or rule.priority or DEFAULT_PRIORITY,
		today=today,
		month_label=month_label,
		title=f"{month_label}: Voucher {_vnd(amount)}{label} - {group_name}",
	)


def _other_group_lines(sales_order, excluded):
	"""Eligible lines of the other uncancelled orders in the same split group, and the group's order numbers.

	Same group total as the Appointment client script: split_order_group_name, cancelled_status = Uncancelled.
	"""
	this_order = sales_order.get("order_number") or sales_order.name
	group_name = sales_order.get("split_order_group_name")
	if not group_name:
		return [], [this_order]

	others = frappe.get_all(
		"Sales Order",
		filters={
			"split_order_group_name": group_name,
			"cancelled_status": "Uncancelled",
			"name": ["!=", sales_order.name],
		},
		fields=["name", "order_number"],
		order_by="creation asc",
	)
	if not others:
		return [], [this_order]

	items = frappe.get_all(
		"Sales Order Item",
		filters={"parenttype": "Sales Order", "parent": ["in", [o.name for o in others]]},
		fields=["name", "parent", "item_name", "type", "qty", "amount", "price_list_rate", "new_promotions"],
	)
	lines = [item for item in items if flt(item.amount) > 0 and _norm(item.type) not in excluded]
	return lines, [this_order, *(o.order_number or o.name for o in others)]


def _load_promotions(lines):
	names = list({name for item in lines for name in _get_promotions(item)})
	if not names:
		return {}
	return {
		p.name: p
		for p in frappe.get_all(
			"Promotion",
			filters={"name": ["in", names]},
			fields=[
				"name",
				"priority",
				"discount_type",
				"discount_percent",
				"discount_amount",
				"order_voucher_type",
			],
		)
	}


def _line_value_before_vouchers(item, promos):
	"""Line price after its promotions, before per-order vouchers.

	ORDER118720: 203,950,000 → 18% → 0.5% → 5% = 158,082,665 (vouchers after that are skipped).
	A line with no promotions other than vouchers counts at its actual amount, so adding a voucher
	doesn't move the base of the next one.
	"""
	if not any(not _is_voucher(promos.get(name)) for name in _get_promotions(item)):
		return flt(item.amount)
	return _line_unit_price(item, promos, skip_vouchers=True) * flt(item.qty)


def _is_voucher(promo):
	"""Per-order voucher (G4 / G6 or button-created): applied after the tier base. Unknown promotions are not."""
	return bool(promo and (promo.priority in VOUCHER_PRIORITIES or promo.order_voucher_type))


def _line_unit_price(item, promos, skip_vouchers):
	"""Unit price after the line's promotions, as the client script's "Sau khuyến mãi"."""
	price = flt(item.price_list_rate)
	for name in _get_promotions(item):
		promo = promos.get(name)
		if not promo:
			continue
		if skip_vouchers and _is_voucher(promo):
			continue
		price = _apply_line_promotion(price, promo)
	return price


def _apply_line_promotion(price, promo):
	"""Same as apply_promo_discount(price, p, "Line Item") in the Sales Order client script."""
	percent_off = price * (1 - flt(promo.discount_percent) / 100)
	amount_off = price - flt(promo.discount_amount)
	if promo.priority == "G1":
		return percent_off
	if promo.priority == "G2":
		return amount_off
	if promo.priority in ("G3", "G4", "G6", "G7"):
		if promo.discount_type == "Percentage":
			return percent_off
		if promo.discount_type == "Fix Amount":
			return amount_off
	return price


def _find_vouchers(lines):
	"""Order vouchers already on the lines (each counted once): button-created (order_voucher_type),
	or hand-made "(x% đơn)" by title.

	percent: the voucher's order %, None for an exact-amount voucher.
	"""
	names = list({name for item in lines for name in _get_promotions(item)})
	if not names:
		return []
	vouchers = []
	for promo in frappe.get_all(
		"Promotion",
		filters={"name": ["in", names]},
		fields=["title", "order_voucher_type", "order_voucher_percent"],
		order_by="creation asc",
	):
		if promo.order_voucher_type:
			percent = flt(promo.order_voucher_percent) or None
		elif match := TIER_TITLE.search(promo.title or ""):
			percent = flt(match.group(1).replace(",", "."))
		else:
			continue
		vouchers.append(frappe._dict(title=promo.title, type=promo.order_voucher_type, percent=percent))
	return vouchers


def _match_rule(rules, order_value):
	for rule in rules or []:
		if order_value >= flt(rule.from_amount) and (
			not flt(rule.to_amount) or order_value < flt(rule.to_amount)
		):
			return rule


def _get_promotions(item):
	value = item.get("new_promotions")
	if not value:
		return []
	if isinstance(value, str):
		try:
			value = json.loads(value)
		except ValueError:
			return []
	return list(value) if isinstance(value, list) else []


def _vnd(amount):
	return f"{amount:,.0f}".replace(",", ".")


def _norm(value):
	return (value or "").strip().lower()


def _normalized_lines(text):
	return {_norm(line) for line in (text or "").splitlines() if _norm(line)}

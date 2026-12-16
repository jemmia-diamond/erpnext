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
from frappe.utils import flt, getdate

DEFAULT_PRIORITY = "G4"
# Per-order voucher groups: applied after the tier voucher, so not part of its base.
VOUCHER_PRIORITIES = {"G4", "G6"}
MARKER = "Auto-created order tier voucher for Sales Order"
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
def preview_order_tier_voucher(sales_order_name, item_name=None, percent=None):
	"""What the button would create, for sales to review before confirming. Creates nothing.

	percent: the operator's choice in the dialog; empty = the tier detected from the order value.
	"""
	sales_order = frappe.get_doc("Sales Order", sales_order_name)
	sales_order.check_permission("read")
	plan = _plan(sales_order, item_name=item_name, percent=percent)
	target = plan.target
	price_now = _line_unit_price(target, plan.promos, skip_vouchers=False)
	price_after = price_now - plan.amount / flt(target.qty or 1)
	return {
		"title": plan.title,
		"priority": plan.priority,
		"percent": flt(plan.rule.discount_percent),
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
def create_order_tier_voucher_for(sales_order_name, item_name=None, percent=None):
	"""Manual button: with item_name the voucher goes on that line; otherwise on the main diamond line."""
	sales_order = frappe.get_doc("Sales Order", sales_order_name)
	sales_order.check_permission("write")
	promotion, target = create_order_tier_voucher(sales_order, item_name=item_name, percent=percent)
	return {
		"name": promotion.name,
		"title": promotion.title,
		"item": target.name,
		"new_promotions": target.new_promotions,
	}


def create_order_tier_voucher(sales_order, item_name=None, percent=None):
	"""Create the tier voucher and add it to a line (the given item, or the main diamond line).

	Throws the reason when it doesn't apply. Returns (promotion, target item).
	"""
	plan = _plan(sales_order, item_name=item_name, percent=percent)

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
		}
	).insert(ignore_permissions=True)

	plan.target.db_set(
		"new_promotions",
		json.dumps([*_get_promotions(plan.target), promotion.name]),
		update_modified=False,
	)
	return promotion, plan.target


def _plan(sales_order, item_name=None, percent=None):
	"""Work out the voucher (amount, title, target line) without creating anything."""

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

	# Split orders: the tier is on the whole group (uncancelled orders only), one voucher per group.
	other_lines, group_orders = _other_group_lines(sales_order, excluded)
	group_lines = lines + other_lines

	existing = _find_tier_voucher(group_lines, settings.order_tier_voucher_rules)
	if existing:
		return skip(_("Đơn / nhóm đơn đã có CTKM: {0}").format(existing))

	promos = _load_promotions(group_lines)
	order_value = sum(_line_value_before_vouchers(item, promos) for item in group_lines)
	rules = settings.order_tier_voucher_rules or []
	detected_rule = _match_rule(rules, order_value)
	if percent not in (None, ""):
		# Operator's choice in the dialog: any % from the tier table.
		rule = next((r for r in rules if flt(r.discount_percent) == flt(percent)), None)
		if not rule:
			return skip(_("Mức {0}% không có trong danh sách CTKM % đơn hàng").format(percent))
	else:
		rule = detected_rule
	if not rule:
		return skip(_("Giá trị đơn {0} chưa đạt mức CTKM % đơn hàng nào").format(_vnd(order_value)))

	amount = round(order_value * flt(rule.discount_percent) / 100, -3)
	if amount <= 0:
		return skip(_("Số tiền CTKM bằng 0"))

	today = getdate()
	month_label = f"{today.month:02d}.{today.year}"
	group_name = (
		sales_order.get("split_order_group_name") or sales_order.get("order_number") or sales_order.name
	)
	return frappe._dict(
		settings=settings,
		target=target,
		promos=promos,
		rule=rule,
		detected_rule=detected_rule,
		percents=sorted({flt(r.discount_percent) for r in rules}),
		order_value=order_value,
		group_orders=group_orders,
		amount=amount,
		priority=rule.priority or DEFAULT_PRIORITY,
		today=today,
		month_label=month_label,
		title=f"{month_label}: Voucher {_vnd(amount)} ({flt(rule.discount_percent):g}% đơn hàng) - {group_name}",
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
				"description",
			],
		)
	}


def _line_value_before_vouchers(item, promos):
	"""Line price after its promotions, before per-order vouchers.

	ORDER118720: 203,950,000 → 18% → 0.5% → 5% = 158,082,665 (vouchers after that are skipped).
	A line with no promotions yet (e.g. at insert) counts at its actual amount.
	"""
	if not _get_promotions(item):
		return flt(item.amount)
	return _line_unit_price(item, promos, skip_vouchers=True) * flt(item.qty)


def _line_unit_price(item, promos, skip_vouchers):
	"""Unit price after the line's promotions, as the client script's "Sau khuyến mãi"."""
	price = flt(item.price_list_rate)
	for name in _get_promotions(item):
		promo = promos.get(name)
		if not promo:
			continue
		if skip_vouchers and (
			promo.priority in VOUCHER_PRIORITIES or (promo.description or "").startswith(MARKER)
		):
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


def _find_tier_voucher(lines, rules):
	"""Title of a tier voucher already on any line: auto-created, or hand-made at a tier %."""
	names = list({name for item in lines for name in _get_promotions(item)})
	if not names:
		return
	tier_percents = {flt(rule.discount_percent) for rule in rules or []}
	for promo in frappe.get_all(
		"Promotion", filters={"name": ["in", names]}, fields=["title", "description"]
	):
		if (promo.description or "").startswith(MARKER):
			return promo.title
		match = TIER_TITLE.search(promo.title or "")
		if match and flt(match.group(1).replace(",", ".")) in tier_percents:
			return promo.title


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

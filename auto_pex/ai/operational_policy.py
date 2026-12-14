"""Validated operational settings, with legacy defaults and bounded resource use."""

from auto_pex.ai.schema import DraftError

# field: (installation default, minimum, hard resource ceiling)
LIMITS = {
	"max_catalog_medications": (150, 1, 1000),
	"report_max_files": (20, 1, 100),
	"report_max_file_mib": (10, 1, 50),
	"report_max_total_mib": (40, 1, 200),
	"report_max_pages": (20, 1, 100),
	"report_max_total_pages": (100, 1, 500),
	"generation_timeout_seconds": (10800, 60, 21600),
}
ROUTE_FIELDS = {
	"route_encounter_type": ("sr_encounter_type", "Order"),
	"route_encounter_place": ("sr_encounter_place", "Online"),
	"route_sales_type": ("sr_sales_type", "Repeat"),
}
DEFAULT_PAYMENT_MAPPINGS = [
	{"mapping_type": "Attachment Field", "value": name}
	for name in ("mmp_payment_proof", "sr_payment_proof", "sr_pe_payment_proof")
] + [
	{"mapping_type": "Child Table Field", "value": "enc_multi_payments"},
	{"mapping_type": "Child DocType", "value": "SR Multi Mode Payment"},
	{"mapping_type": "Child DocType", "value": "SR Patient Payment View"},
]


def limit(settings, field):
	default, minimum, maximum = LIMITS[field]
	value = (settings or {}).get(field)
	if value is None or value == "":
		return default
	if type(value) is not int or not minimum <= value <= maximum:
		raise DraftError(f"{field} must be a whole number between {minimum:,} and {maximum:,}.")
	return value


def route(settings=None):
	result = {}
	for field, (target, default) in ROUTE_FIELDS.items():
		value = (settings or {}).get(field)
		value = default if value is None else value
		if not isinstance(value, str) or not value.strip() or len(value) > 140:
			raise DraftError(f"Select a valid {field}.")
		result[target] = value.strip()
	return result


def allowed_uoms(settings=None):
	rows = (settings or {}).get("allowed_item_uoms")
	if rows is None:
		return ["PCS", "Nos"]
	if not isinstance(rows, list) or not 1 <= len(rows) <= 100:
		raise DraftError("Allowed Item Units must contain between 1 and 100 UOMs.")
	values = [row.get("uom") for row in rows]
	if any(not isinstance(value, str) or not value.strip() for value in values):
		raise DraftError("Select a UOM in every Allowed Item Units row.")
	if len({value.casefold() for value in values}) != len(values):
		raise DraftError("Allowed Item Units must not contain duplicates.")
	return sorted(values)


def payment_mappings(settings=None):
	rows = (settings or {}).get("payment_attachment_mappings")
	rows = DEFAULT_PAYMENT_MAPPINGS if rows is None else rows
	if not isinstance(rows, list) or len(rows) > 100:
		raise DraftError("Payment Attachment Mappings must contain at most 100 rows.")
	result, seen = [], set()
	for row in rows:
		kind, value = row.get("mapping_type"), row.get("value")
		if kind not in ("Attachment Field", "Child Table Field", "Child DocType"):
			raise DraftError("Select a valid payment attachment mapping type.")
		if not isinstance(value, str) or not value.strip() or len(value) > 140:
			raise DraftError("Enter an exact field name or child DocType for each payment mapping.")
		value = value.strip()
		if kind != "Child DocType" and not all(c.isascii() and (c.isalnum() or c == "_") for c in value):
			raise DraftError("Payment field mappings must be exact ERP field names.")
		if (kind, value) in seen:
			raise DraftError("Payment Attachment Mappings must not contain duplicates.")
		seen.add((kind, value))
		result.append({"mapping_type": kind, "value": value})
	return sorted(result, key=lambda row: (row["mapping_type"], row["value"]))


def policy(settings=None):
	result = {field: limit(settings, field) for field in LIMITS}
	if result["report_max_file_mib"] > result["report_max_total_mib"]:
		raise DraftError("Maximum total report size must be at least the per-file size limit.")
	if result["report_max_pages"] > result["report_max_total_pages"]:
		raise DraftError("Maximum total report pages must be at least the per-PDF page limit.")
	print_format = (settings or {}).get("prescription_print_format")
	if print_format is None:
		print_format = "Bharat Patient Encounter"
	if not isinstance(print_format, str) or not print_format.strip() or len(print_format) > 140:
		raise DraftError("Select a Prescription Print Format.")
	return {
		**result,
		"route": route(settings),
		"allowed_item_uoms": allowed_uoms(settings),
		"payment_attachment_mappings": payment_mappings(settings),
		"prescription_print_format": print_format.strip(),
	}

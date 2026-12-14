"""Bounded reads from configured S3 and the supported Interakt media store."""

import time
from urllib.parse import quote, unquote, urlsplit

import boto3
import frappe
import requests
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from auto_pex.ai.schema import DraftError

INTERAKT_MEDIA_HOST = "interaktprodmediastorage.blob.core.windows.net"


def _interakt_source(url):
	try:
		parsed = urlsplit(url)
		return (
			parsed.scheme == "https"
			and parsed.netloc == INTERAKT_MEDIA_HOST
			and not parsed.username
			and not parsed.password
			and not parsed.fragment
			and bool(parsed.path.strip("/"))
		)
	except ValueError:
		return False


def _read_interakt(url, max_bytes):
	"""Keep the stored SAS query intact; never forward ERP credentials or follow redirects."""
	try:
		with requests.Session() as session:
			# No .netrc credentials, environment authentication or inherited proxy headers.
			session.trust_env = False
			started = time.monotonic()
			with session.get(url, stream=True, timeout=(10, 30), allow_redirects=False) as response:
				if response.status_code in (401, 403):
					raise DraftError(
						"Interakt denied access to the clinical attachment; its signed link may have expired. Refresh the attachment source and retry."
					)
				if response.status_code == 404:
					raise DraftError("Clinical attachment is missing from Interakt storage.")
				if 300 <= response.status_code < 400:
					raise DraftError(
						"Clinical attachment storage returned a redirect, which is not permitted."
					)
				if response.status_code != 200:
					raise DraftError(
						"Interakt storage could not provide the complete clinical attachment (HTTP status "
						+ str(response.status_code)
						+ ")."
					)
				declared = response.headers.get("Content-Length")
				length = int(declared) if declared is not None else None
				if length is not None and (length <= 0 or length > max_bytes):
					raise DraftError(
						f"Clinical attachment is empty or exceeds {max_bytes / (1024 * 1024):g} MiB. No report was truncated."
					)
				content = bytearray()
				for chunk in response.iter_content(65536):
					if time.monotonic() - started > 60:
						raise DraftError(
							"Clinical attachment download exceeded the time limit. Retry before generating a draft."
						)
					content.extend(chunk)
					if len(content) > max_bytes:
						raise DraftError(
							f"Clinical attachment exceeds {max_bytes / (1024 * 1024):g} MiB. No report was truncated."
						)
				if not content:
					raise DraftError("Clinical attachment storage returned an empty file.")
				if (
					length is not None
					and not response.headers.get("Content-Encoding")
					and len(content) != length
				):
					raise DraftError(
						"Clinical attachment download was incomplete. Retry before generating a draft."
					)
				return bytes(content)
	except (requests.RequestException, ValueError):
		raise DraftError(
			"Worker could not complete the clinical attachment download from Interakt. Check connectivity and the stored link."
		) from None


def source_key(url):
	"""Match the clinic uploader's s3://<key> convention and configured bucket URLs."""
	bucket = frappe.conf.get("aws_s3_bucket")
	region = frappe.conf.get("aws_s3_region")
	if not bucket or not region:
		raise DraftError("Clinical attachment storage is not configured (S3 bucket/region missing).")
	try:
		parsed = urlsplit(url)
		if parsed.query or parsed.fragment or parsed.username or parsed.password:
			raise ValueError
		if url.startswith("s3://"):
			# The clinic uploader stores the entire object key after s3://, without a bucket.
			key = unquote(url[5:])
		elif parsed.scheme == "https" and parsed.netloc in {
			f"{bucket}.s3.amazonaws.com",
			f"{bucket}.s3.{region}.amazonaws.com",
		}:
			key = unquote(parsed.path.lstrip("/"))
		else:
			raise ValueError
		if not key or key.startswith("/") or any(part in (".", "..") for part in key.split("/")):
			raise ValueError
		if any(ord(char) < 32 for char in key):
			raise ValueError
		return key
	except ValueError:
		raise DraftError(
			"Clinical attachment URL is not a supported stored reference in the configured S3 bucket. "
			"Use the clinic uploader's stored attachment URL."
		) from None


def source_aliases(url):
	"""Recognize payment/report references to the same stored object without fetching it."""
	if not url.startswith(("s3://", "https://")) or _interakt_source(url):
		return [url]
	try:
		key = source_key(url)
	except DraftError:
		return [url]
	bucket, region = frappe.conf.get("aws_s3_bucket"), frappe.conf.get("aws_s3_region")
	encoded = quote(key, safe="/")
	return list(
		dict.fromkeys(
			[
				url,
				"s3://" + key,
				"s3://" + encoded,
				f"https://{bucket}.s3.amazonaws.com/{encoded}",
				f"https://{bucket}.s3.{region}.amazonaws.com/{encoded}",
			]
		)
	)


def read_external(url, max_bytes):
	"""Caller must authorize the encounter and File before invoking this reader."""
	if _interakt_source(url):
		return _read_interakt(url, max_bytes)
	key = source_key(url)
	if not all(frappe.conf.get(field) for field in ("aws_s3_access_key_id", "aws_s3_secret_access_key")):
		raise DraftError("Clinical attachment storage credentials are not configured for the worker.")
	try:
		client = boto3.client(
			"s3",
			aws_access_key_id=frappe.conf.get("aws_s3_access_key_id"),
			aws_secret_access_key=frappe.conf.get("aws_s3_secret_access_key"),
			region_name=frappe.conf.get("aws_s3_region"),
			config=Config(
				connect_timeout=10, read_timeout=30, retries={"mode": "standard", "total_max_attempts": 2}
			),
		)
		try:
			response = client.get_object(Bucket=frappe.conf.get("aws_s3_bucket"), Key=key)
			body = response["Body"]
			try:
				length = response.get("ContentLength")
				if length is not None and (length <= 0 or length > max_bytes):
					raise DraftError(
						f"Clinical attachment is empty or exceeds {max_bytes / (1024 * 1024):g} MiB. No report was truncated."
					)
				content = body.read(max_bytes + 1)
				if not content or len(content) > max_bytes:
					raise DraftError(
						f"Clinical attachment is empty or exceeds {max_bytes / (1024 * 1024):g} MiB. No report was truncated."
					)
				if length is not None and len(content) != length:
					raise DraftError(
						"Clinical attachment download was incomplete. Retry before generating a draft."
					)
				return content
			finally:
				body.close()
		finally:
			client.close()
	except ClientError as exc:
		code = str((exc.response.get("Error") or {}).get("Code", ""))
		if code in {"404", "NoSuchKey", "NotFound"}:
			message = "Clinical attachment is missing from configured S3 storage."
		elif code in {"403", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch", "ExpiredToken"}:
			message = "Worker access to the clinical attachment was denied by S3. Check storage credentials and object permissions."
		elif code in {"NoSuchBucket", "PermanentRedirect", "AuthorizationHeaderMalformed"}:
			message = "Clinical attachment storage bucket or region configuration is incorrect."
		else:
			message = "Configured S3 storage could not read the clinical attachment. Retry or check storage availability."
		raise DraftError(message) from None
	except (BotoCoreError, OSError):
		raise DraftError(
			"Worker could not complete the clinical attachment download from S3. Check connectivity and storage configuration."
		) from None

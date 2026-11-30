"""External attachment reads with synthetic bytes and no external services."""

from unittest.mock import MagicMock, patch

import frappe
import requests
from botocore.exceptions import ClientError, ReadTimeoutError

from auto_pex.ai import reports, storage
from auto_pex.ai.schema import DraftError
from auto_pex.ai.test_reports import ReportBase, file_doc, pdf

URL = "https://interaktprodmediastorage.blob.core.windows.net/container/report.pdf?sig=test-only&se=2099"
S3_CONFIG = {
	"aws_s3_bucket": "test-bucket",
	"aws_s3_region": "ap-south-1",
	"aws_s3_access_key_id": "test-only",
	"aws_s3_secret_access_key": "test-only",
}


class StorageTests(ReportBase):
	def http(self, status=200, chunks=None, headers=None):
		response = MagicMock(status_code=status, headers=headers or {})
		response.iter_content.return_value = chunks if chunks is not None else [pdf()]
		session = MagicMock()
		session.get.return_value.__enter__.return_value = response
		session.__enter__.return_value = session
		return session, response

	def test_interakt_preserves_signed_url_and_never_sends_erp_credentials(self):
		content = pdf()
		session, response = self.http(chunks=[content], headers={"Content-Length": str(len(content))})
		with patch.object(storage.requests, "Session", return_value=session):
			self.assertEqual(storage.read_external(URL, reports.MAX_FILE_BYTES), content)
		session.get.assert_called_once_with(URL, stream=True, timeout=(10, 30), allow_redirects=False)
		self.assertFalse(session.trust_env)
		session.get.return_value.__exit__.assert_called_once()

	def test_untrusted_sources_never_make_http_or_s3_requests(self):
		for url in (
			"https://example.org/report.pdf",
			"http://" + storage.INTERAKT_MEDIA_HOST + "/report",
			"https://" + storage.INTERAKT_MEDIA_HOST + ".evil.test/report",
			"https://user:pass@" + storage.INTERAKT_MEDIA_HOST + "/report",
			"https://" + storage.INTERAKT_MEDIA_HOST + ":443/report",
			URL + "#fragment",
			"https://127.0.0.1/report",
			"file:///etc/passwd",
		):
			with (
				self.subTest(url=url),
				patch.object(storage.requests, "Session") as http,
				patch.object(storage.boto3, "client") as s3,
			):
				with self.assertRaises(DraftError):
					storage.read_external(url, reports.MAX_FILE_BYTES)
				http.assert_not_called()
				s3.assert_not_called()

	def test_interakt_status_errors_identify_reason_without_leaking_signed_url(self):
		for status, reason in (
			(403, "signed link"),
			(404, "missing"),
			(302, "redirect"),
			(500, "HTTP status 500"),
			(206, "complete"),
		):
			session, response = self.http(status)
			with self.subTest(status=status), patch.object(storage.requests, "Session", return_value=session):
				with self.assertRaisesRegex(DraftError, reason) as error:
					storage.read_external(URL, reports.MAX_FILE_BYTES)
				self.assertNotIn("sig=", str(error.exception))
				response.iter_content.assert_not_called()

	def test_interakt_size_empty_partial_and_timeout_fail_closed(self):
		for chunks, headers in (
			([b"12345"], {}),
			([], {}),
			([b"12"], {"Content-Length": "3"}),
			([b"12"], {"Content-Length": "5"}),
			([b"12"], {"Content-Length": "invalid"}),
		):
			session, _ = self.http(chunks=chunks, headers=headers)
			with (
				self.subTest(headers=headers, chunks=chunks),
				patch.object(storage.requests, "Session", return_value=session),
				self.assertRaises(DraftError),
			):
				storage.read_external(URL, 4)
		session, _ = self.http()
		session.get.side_effect = requests.Timeout(URL)
		with (
			patch.object(storage.requests, "Session", return_value=session),
			self.assertRaises(DraftError) as error,
		):
			storage.read_external(URL, reports.MAX_FILE_BYTES)
		self.assertNotIn(URL, str(error.exception))
		session, _ = self.http(chunks=[b"ok"])
		with (
			patch.object(storage.requests, "Session", return_value=session),
			patch.object(storage.time, "monotonic", side_effect=[0, 61]),
			self.assertRaisesRegex(DraftError, "time limit"),
		):
			storage.read_external(URL, reports.MAX_FILE_BYTES)

	def test_file_permission_checked_before_external_read(self):
		doc = file_doc()
		doc.file_url = URL
		doc.check_permission.side_effect = frappe.PermissionError
		with patch.object(storage, "read_external") as read, self.assertRaises(frappe.PermissionError):
			reports.read_file(doc)
		read.assert_not_called()

	def test_s3_configured_key_aliases_and_bounded_read(self):
		content = pdf()
		for url in (
			"s3://clinic/report%20one.pdf",
			"https://test-bucket.s3.ap-south-1.amazonaws.com/clinic/report%20one.pdf",
		):
			body = MagicMock()
			body.read.return_value = content
			client = MagicMock()
			client.get_object.return_value = {"Body": body, "ContentLength": len(content)}
			with (
				patch.object(frappe, "conf", S3_CONFIG),
				patch.object(storage.boto3, "client", return_value=client),
			):
				self.assertEqual(storage.read_external(url, reports.MAX_FILE_BYTES), content)
				self.assertIn("s3://clinic/report%20one.pdf", storage.source_aliases(url))
			client.get_object.assert_called_once_with(Bucket="test-bucket", Key="clinic/report one.pdf")
			body.read.assert_called_once_with(reports.MAX_FILE_BYTES + 1)
			body.close.assert_called_once()
			client.close.assert_called_once()

	def test_s3_rejects_other_hosts_paths_and_missing_credentials(self):
		for url in (
			"https://other-bucket.s3.amazonaws.com/report.pdf",
			"s3://clinic/../report.pdf",
			"s3://clinic/%2e%2e/report.pdf",
			"s3://clinic/report?sig=secret",
		):
			with (
				patch.object(frappe, "conf", S3_CONFIG),
				patch.object(storage.boto3, "client") as client,
				self.assertRaises(DraftError),
			):
				storage.read_external(url, reports.MAX_FILE_BYTES)
			client.assert_not_called()
		with (
			patch.object(frappe, "conf", {**S3_CONFIG, "aws_s3_secret_access_key": None}),
			self.assertRaisesRegex(DraftError, "credentials"),
		):
			storage.read_external("s3://clinic/report.pdf", reports.MAX_FILE_BYTES)

	def test_s3_errors_are_specific_and_redacted(self):
		for code, reason in (
			("NoSuchKey", "missing"),
			("AccessDenied", "denied"),
			("NoSuchBucket", "configuration"),
			("SlowDown", "availability"),
		):
			client = MagicMock()
			client.get_object.side_effect = ClientError(
				{"Error": {"Code": code, "Message": URL}}, "GetObject"
			)
			with (
				patch.object(frappe, "conf", S3_CONFIG),
				patch.object(storage.boto3, "client", return_value=client),
				self.assertRaisesRegex(DraftError, reason) as error,
			):
				storage.read_external("s3://clinic/report.pdf", reports.MAX_FILE_BYTES)
			self.assertNotIn(URL, str(error.exception))
			client.close.assert_called_once()

	def test_s3_stream_closed_for_oversized_truncated_and_failed_reads(self):
		for declared, content in ((5, b"12345"), (3, b"12"), (None, b"12345"), (0, b"")):
			body = MagicMock()
			body.read.return_value = content
			client = MagicMock()
			client.get_object.return_value = {"Body": body, "ContentLength": declared}
			with (
				patch.object(frappe, "conf", S3_CONFIG),
				patch.object(storage.boto3, "client", return_value=client),
				self.assertRaises(DraftError),
			):
				storage.read_external("s3://clinic/report.pdf", 4)
			body.close.assert_called_once()
			client.close.assert_called_once()
		body.read.side_effect = ReadTimeoutError(endpoint_url="https://storage.test/sensitive")
		client.get_object.return_value = {"Body": body, "ContentLength": 3}
		with (
			patch.object(frappe, "conf", S3_CONFIG),
			patch.object(storage.boto3, "client", return_value=client),
			self.assertRaisesRegex(DraftError, "connectivity") as error,
		):
			storage.read_external("s3://clinic/report.pdf", 4)
		self.assertNotIn("sensitive", str(error.exception))

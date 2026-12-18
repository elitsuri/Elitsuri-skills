import json
import os
import struct
import sys
import tempfile
import unittest
import zlib

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import privacy_shield as ps  # noqa: E402

RULES = ps.Rules({
    "forbidden_terms": [
        {"term": "שם בדוי אסור", "category": "personal_name"},
        {"term": "ExampleCorpInternal", "category": "employer"},
    ],
    "warn_terms": [{"term": "הלקוח הגדול שלנו", "category": "client_hint"}],
    "allowed_terms": ["System Business", "שם בדוי אסור לפרסום הוא כלל"],
})


def kinds(findings):
    return [f["kind"] for f in findings]


class TestTextScan(unittest.TestCase):
    def test_forbidden_with_niqqud_and_hyphen(self):
        f = ps.scan_text("כתב שֵׁם־בָּדוּי־אָסוּר את הפוסט", RULES, "x")
        self.assertIn("forbidden_term:personal_name", kinds(f))

    def test_allowed_phrase_masks_forbidden(self):
        f = ps.scan_text("שם בדוי אסור לפרסום הוא כלל אצלנו", RULES, "x")
        self.assertNotIn("forbidden_term:personal_name", kinds(f))

    def test_allowed_elsewhere_still_blocks_second_occurrence(self):
        text = "שם בדוי אסור לפרסום הוא כלל\nאבל שם בדוי אסור עצמו"
        f = ps.scan_text(text, RULES, "x")
        self.assertEqual(kinds(f).count("forbidden_term:personal_name"), 1)

    def test_email_phone_and_token_url_block(self):
        f = ps.scan_text(
            "user@example.com 050-1234567 "
            "https://example.com/?token=FAKE123", RULES, "x")
        for kind in ("email_address", "phone_number",
                     "url_sensitive_param"):
            self.assertIn(kind, kinds(f))

    def test_tracking_url_warns_not_blocks(self):
        f = ps.scan_text("https://example.com/?utm_source=ig", RULES, "x")
        self.assertIn("url_tracking_param", kinds(f))
        self.assertEqual(ps.summarize(f)[0], "warn")

    def test_warn_term(self):
        f = ps.scan_text("עשינו את זה עבור הלקוח הגדול שלנו", RULES, "x")
        self.assertEqual(ps.summarize(f)[0], "warn")

    def test_clean_text_passes(self):
        f = ps.scan_text("אוטומציה חוסכת לעסק שעות בכל שבוע", RULES, "x")
        self.assertEqual(f, [])
        self.assertEqual(ps.summarize(f)[0], "pass")

    def test_report_never_contains_sensitive_value(self):
        f = ps.scan_text("שם בדוי אסור user@example.com", RULES, "x")
        blob = json.dumps(f, ensure_ascii=False) + ps.render_text(
            f, *ps.summarize(f))
        self.assertNotIn("שם בדוי אסור", blob)
        self.assertNotIn("user@example.com", blob)


class TestRulesFailClosed(unittest.TestCase):
    def test_empty_forbidden_refused(self):
        with self.assertRaises(ValueError):
            ps.Rules({"forbidden_terms": []})

    def test_missing_rules_file_refused(self):
        with self.assertRaises(ValueError):
            ps.load_rules("/nonexistent/rules.private.json")

    def test_short_term_refused(self):
        with self.assertRaises(ValueError):
            ps.Rules({"forbidden_terms": ["אב"]})


def make_png(chunk_type, payload):
    def chunk(ctype, data):
        return (struct.pack(">I", len(data)) + ctype + data
                + struct.pack(">I", zlib.crc32(ctype + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(chunk_type, payload) + chunk(b"IEND", b""))


class TestFileScan(unittest.TestCase):
    def _scan(self, name, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, name)
            with open(path, "wb") as fh:
                fh.write(data)
            return ps.scan_file(path, RULES)

    def test_suspicious_filename_blocks_even_if_content_clean(self):
        f = self._scan("examplecorpinternal-draft.md", "תוכן נקי".encode())
        self.assertIn("forbidden_term:employer", kinds(f))

    def test_png_text_metadata_with_forbidden_term(self):
        png = make_png(b"tEXt", "Author\x00ExampleCorpInternal".encode())
        f = self._scan("post.png", png)
        self.assertIn("forbidden_term:employer", kinds(f))
        self.assertIn("png_text_metadata", kinds(f))

    def test_png_exif_gps_blocks(self):
        f = self._scan("photo.png", make_png(b"eXIf", b"II*\x00GPS data"))
        self.assertIn("png_exif_gps", kinds(f))

    def test_jpeg_exif_gps_blocks(self):
        segment = b"Exif\x00\x00GPSLatitude"
        jpeg = (b"\xff\xd8\xff\xe1" + struct.pack(">H", len(segment) + 2)
                + segment + b"\xff\xd9")
        f = self._scan("photo.jpg", jpeg)
        self.assertIn("jpeg_exif_gps", kinds(f))

    def test_pdf_author_field_warns_and_term_blocks(self):
        pdf = b"%PDF-1.4 /Author (ExampleCorpInternal)"
        f = self._scan("offer.pdf", pdf)
        self.assertIn("pdf_metadata_field", kinds(f))
        self.assertIn("forbidden_term:employer", kinds(f))

    def test_unsupported_binary_is_unchecked_not_clean(self):
        f = self._scan("clip.bin", b"\x00\x01\x02")
        self.assertIn("unsupported_file_unchecked", kinds(f))
        self.assertEqual(ps.summarize(f)[0], "warn")

    def test_clean_text_file_passes(self):
        f = self._scan("post.md", "פוסט נקי על אוטומציות".encode())
        self.assertEqual(ps.summarize(f)[0], "pass")


if __name__ == "__main__":
    unittest.main()


class TestReviewerRegressions(unittest.TestCase):
    def _scan(self, name, data):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, name)
            with open(path, "wb") as fh:
                fh.write(data)
            return ps.scan_file(path, RULES)

    def test_report_never_prints_sensitive_filename(self):
        f = self._scan("examplecorpinternal-draft.md", "נקי".encode())
        blob = json.dumps(f) + ps.render_text(f, *ps.summarize(f))
        self.assertNotIn("examplecorpinternal", blob.lower())

    def test_scan_dir_missing_or_empty_fails_closed(self):
        with self.assertRaises(ValueError):
            ps.scan_dir("/nonexistent-dir-xyz", RULES)
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                ps.scan_dir(tmp, RULES)

    def test_hidden_dir_is_scanned_not_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            hidden = os.path.join(tmp, ".hidden")
            os.makedirs(hidden)
            with open(os.path.join(hidden, "a.md"), "w",
                      encoding="utf-8") as fh:
                fh.write("ExampleCorpInternal")
            f, _ = ps.scan_dir(tmp, RULES)
            self.assertIn("forbidden_term:employer", kinds(f))

    def test_sensitive_directory_name_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            sub = os.path.join(tmp, "examplecorpinternal")
            os.makedirs(sub)
            with open(os.path.join(sub, "a.md"), "w",
                      encoding="utf-8") as fh:
                fh.write("נקי")
            f, _ = ps.scan_dir(tmp, RULES)
            self.assertIn("forbidden_term:employer", kinds(f))
            self.assertNotIn("examplecorpinternal",
                             json.dumps(f).lower())

    def test_allowed_cannot_disable_gate(self):
        for bad in ({"allowed_terms": "System Business"},
                    {"allowed_terms": ["שם בדוי אסור"]},
                    {"allowed_terms": ["בדוי אסור"]}):
            data = {"forbidden_terms": ["שם בדוי אסור"], **bad}
            with self.assertRaises(ValueError):
                ps.Rules(data)

    def test_punctuation_zero_width_and_split_lines(self):
        for text in ("שם, בדוי. אסור", "ExampleCorp​Internal",
                     "שם בדוי\nאסור"):
            f = ps.scan_text(text, RULES, "x")
            self.assertEqual(ps.summarize(f)[0], "block", text)

    def test_binary_gps_tag_blocks(self):
        segment = b"Exif\x00\x00II*\x00\x25\x88\x04\x00"
        jpeg = (b"\xff\xd8\xff\xe1" + struct.pack(">H", len(segment) + 2)
                + segment + b"\xff\xd9")
        f = self._scan("photo.jpg", jpeg)
        self.assertIn("jpeg_exif_gps", kinds(f))

    def test_personal_link_without_scheme_and_token_path(self):
        f = ps.scan_text("wa.me/972500000000", RULES, "x")
        self.assertIn("personal_messaging_link", kinds(f))
        f = ps.scan_text("https://example.com/token/FAKE12345678",
                         RULES, "x")
        self.assertIn("url_token_in_path", kinds(f))

    def test_svg_is_scanned_as_text(self):
        f = self._scan("logo.svg",
                       "<svg><title>ExampleCorpInternal</title></svg>"
                       .encode())
        self.assertIn("forbidden_term:employer", kinds(f))

    def test_warn_exit_code_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            rules_path = os.path.join(tmp, "rules.json")
            with open(rules_path, "w", encoding="utf-8") as fh:
                json.dump({"forbidden_terms": ["ExampleCorpInternal"]}, fh)
            os.chmod(rules_path, 0o600)
            code = ps.main(["scan-text", "--rules", rules_path,
                            "--text", "https://example.com/?utm_source=ig"])
            self.assertEqual(code, 1)


class TestSecondReviewRegressions(unittest.TestCase):
    def test_single_word_term_split_by_punctuation(self):
        rules = ps.Rules({"forbidden_terms": ["AlphaSecretName"]})
        for text in ("Alpha.SecretName", "Alpha_Secret_Name",
                     "AlphaSecret\nName", "Alpha Secret Name"):
            f = ps.scan_text(text, rules, "x")
            self.assertEqual(ps.summarize(f)[0], "block", text)

    def test_utf16_text_file_scanned_and_warned(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "draft.txt")
            with open(path, "wb") as fh:
                fh.write("ExampleCorpInternal".encode("utf-16"))
            f = ps.scan_file(path, RULES)
            self.assertIn("forbidden_term:employer", kinds(f))

    def test_symlink_dir_warns_not_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = os.path.join(tmp, "real")
            os.makedirs(real)
            with open(os.path.join(real, "a.md"), "w",
                      encoding="utf-8") as fh:
                fh.write("נקי")
            os.symlink(real, os.path.join(tmp, "linkdir"))
            f, _ = ps.scan_dir(tmp, RULES)
            self.assertIn("symlink_directory_unchecked", kinds(f))

    def test_token_path_without_scheme_and_dotted_phone(self):
        f = ps.scan_text("example.com/token/abcdefgh123456", RULES, "x")
        self.assertIn("url_token_in_path", kinds(f))
        f = ps.scan_text("050.123.4567", RULES, "x")
        self.assertIn("phone_number", kinds(f))


class TestThirdReviewRegressions(unittest.TestCase):
    def test_sensitive_param_without_scheme(self):
        for text in ("example.com/path?token=FAKE123",
                     "example.com/?api_key=FAKE123",
                     "example.com/?secret=FAKE123"):
            f = ps.scan_text(text, RULES, "x")
            self.assertIn("url_sensitive_param", kinds(f), text)

    def test_split_by_bullet_or_emoji(self):
        rules = ps.Rules({"forbidden_terms": ["zorblax"]})
        for text in ("zor•blax", "zor·blax", "zor🔥blax"):
            f = ps.scan_text(text, rules, "x")
            self.assertEqual(ps.summarize(f)[0], "block", text)

    def test_hebrew_utf16_no_bom_no_ascii(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "draft.txt")
            with open(path, "wb") as fh:
                fh.write("שםבדויאסור".encode("utf-16-le"))
            rules = ps.Rules({"forbidden_terms": ["שםבדויאסור"]})
            f = ps.scan_file(path, rules)
            self.assertNotEqual(ps.summarize(f)[0], "pass")

    def test_parenthesised_phone(self):
        f = ps.scan_text("(050) 123.4567", RULES, "x")
        self.assertIn("phone_number", kinds(f))

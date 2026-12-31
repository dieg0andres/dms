import signal
import subprocess
from pathlib import Path
from unittest.mock import patch

from django.test import SimpleTestCase

from .demand_pdf import PDFConversionError, convert_to_pdf


@patch("main.demand_pdf.libreoffice_path", return_value="/path/to/soffice")
class PDFConversionTests(SimpleTestCase):
    def test_per_request_folders_are_private_and_discarded(self, _path):
        folders = []
        pdf = b"%PDF-1.7\n...\n%%EOF\n"

        def render(executable, folder):
            self.assertEqual(executable, "/path/to/soffice")
            self.assertEqual(folder.stat().st_mode & 0o077, 0)
            self.assertEqual((folder / "letter.docx").read_bytes(), b"saved letter")
            self.assertNotIn(folder, folders)
            folders.append(folder)
            (folder / "letter.pdf").write_bytes(pdf)
            return 0

        with patch("main.demand_pdf._render", side_effect=render):
            for _ in range(2):
                self.assertEqual(convert_to_pdf(b"saved letter"), pdf)
                self.assertFalse(folders[-1].exists())

    def test_failed_missing_and_truncated_output_is_never_served(self, _path):
        for status, data in ((1, b"%PDF-1.7\n%%EOF"), (0, None), (0, b"not a PDF"), (0, b"%PDF-1.7\n")):
            with self.subTest(status=status, data=data):
                def render(executable, folder):
                    if data is not None:
                        (folder / "letter.pdf").write_bytes(data)
                    return status

                with patch("main.demand_pdf._render", side_effect=render) as runner:
                    with self.assertRaises(PDFConversionError):
                        convert_to_pdf(b"saved letter")
                    self.assertFalse(runner.call_args.args[1].exists())

    def test_timeout_stops_the_converter_group_and_cleans_up(self, _path):
        with patch("main.demand_pdf.subprocess.Popen") as start, patch("main.demand_pdf.os.killpg") as stop:
            writer = start.return_value.__enter__.return_value
            writer.wait.side_effect = subprocess.TimeoutExpired("soffice", 20)
            with self.assertRaisesMessage(PDFConversionError, "timed out"):
                convert_to_pdf(b"saved letter")
            stop.assert_called_once_with(writer.pid, signal.SIGKILL)
            self.assertTrue(start.call_args.kwargs["start_new_session"])
            folder = Path(start.call_args.kwargs["cwd"])
            self.assertIn(f"-env:UserInstallation={(folder / 'profile').as_uri()}", start.call_args.args[0])
            self.assertNotIn("DJANGO_SECRET_KEY", start.call_args.kwargs["env"])
            self.assertFalse(folder.exists())

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from llm.base import ProviderUnavailable
from llm.checkpoint import AnalysisCache
from llm.gemini import GeminiProvider
from maintenance import identify
from stages import scenes, script
from stages.transcribe import run as transcribe


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ctx = Mock(workdir=Path(self.tmp.name), duration=100)
        self.ctx.cfg.job_id = "00000000-0000-0000-0000-000000000000"
        self.ctx.cfg.file_id = "input"
        self.ctx.drive.return_value.list_folder.return_value = []
        self.provider = GeminiProvider("example", "model")
        self.provider._pace = Mock()
        self.ctx.llm.return_value = self.provider

    @patch("llm.gemini.time.sleep")
    @patch("llm.gemini.requests.post")
    def test_stop_all_batches(self, post, sleep):
        post.return_value = Mock(status_code=429, headers={}, text="quota")
        def frame(src, t, out):
            out.write_bytes(b"jpg")
            return True
        with patch.object(scenes,"_detect",return_value=[(5,10)]*35), patch.object(
                scenes,"_extract_frame",side_effect=frame):
            with self.assertRaisesRegex(ProviderUnavailable, "429"):
                scenes.run(self.ctx)
        self.assertEqual(post.call_count,4)
        self.assertEqual(sleep.call_count,3)

    @patch("llm.gemini.requests.post")
    def test_daily_limit(self, post):
        post.return_value = Mock(status_code=429, headers={}, text="RequestsPerDay")
        self.ctx.get.side_effect = {"outline":{},"transcript":[]}.get
        with self.assertRaisesRegex(ProviderUnavailable, "429"):
            script._commentary(self.ctx,[dict(center=9,text="A car turns around the corner.")])
        self.assertEqual(post.call_count,1)

    @patch("llm.gemini.time.sleep")
    @patch("llm.gemini.requests.post")
    def test_checkpoint_after_transient_error(self, post, sleep):
        response = Mock(status_code=200)
        response.json.return_value = {"candidates":[{"content":{"parts":[{"text":'{"ok":1}'}]}}]}
        post.side_effect = [Mock(status_code=503, headers={}),response]
        drive = self.ctx.drive()
        self.provider.cache = cache = AnalysisCache(self.ctx)
        kw = dict(images=[(b"photo","image/jpeg")],json_mode=True)
        self.provider.generate("describe",**kw)
        cache.flush()
        blob = drive.upload_small.call_args.args[2]
        self.assertNotIn(b"describe",blob)
        item = dict(id="checkpoint",name=cache.name,isAppAuthorized=True,
                    mimeType="application/json",modifiedTime="2026-12-18")
        self.assertEqual(identify(item),self.ctx.cfg.job_id)
        drive.list_folder.return_value = [item]
        drive.download.side_effect = lambda fid,dest: dest.write_bytes(blob)
        self.provider.cache = AnalysisCache(self.ctx)
        self.assertEqual(self.provider.generate("describe",**kw),'{"ok":1}')
        self.assertEqual(post.call_count,2)
        self.ctx.cfg.file_id = "other"
        self.assertFalse(AnalysisCache(self.ctx).entries)

    def test_transcription_uses_command_runner(self):
        self.ctx.srt_path.return_value = None
        with patch("stages.transcribe.run_command",side_effect=RuntimeError("ffmpeg test")) as run:
            with self.assertRaisesRegex(RuntimeError, "ffmpeg test"):
                transcribe(self.ctx)
        self.assertEqual(run.call_args.args[0][0],"ffmpeg")

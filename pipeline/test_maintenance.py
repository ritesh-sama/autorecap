import unittest
from datetime import datetime, timezone
from unittest.mock import Mock
from maintenance import identify, maintain, DAY
from status import WorkerClient, WorkerError
from pipeline import _maybe_chain

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.client = WorkerClient("https://example.invalid", "", "a"*8 + "-aaaa-aaaa-aaaa-" + "a"*12)
        self.client._req = Mock(return_value={"ok": True})
        old = (datetime.now(timezone.utc) - 2*DAY).isoformat()
        self.job = dict(id=self.client.job_id, file_id="source", status="completed",
                        finished_at=old, updated_at=old)
        self.client.get_config = Mock(return_value={"job": self.job})
        self.item = dict(name=f"autorecap-work-{self.client.job_id}.json", id="temp",
                         mimeType="application/json", isAppAuthorized=True, modifiedTime=old)
        self.drive = Mock()

    def test_dispatch(self):
        for previous, stage in [("script", "tts"), ("tts", "visuals")]:
            self.job.update(status="running", message=f"Chained run dispatched (stage={stage}).")
            ctx = Mock(client=self.client, settings={"split_mode":"always"}, elapsed_min=55)
            self.assertTrue(_maybe_chain(ctx, previous))
            body = self.client._req.call_args.args[2]
            self.assertEqual((body["status"], body["result"]["next_stage"]), ("running",stage))

    def test_failed_dispatch(self):
        self.job.update(status="failed")
        with self.assertRaises(WorkerError):
            self.client.dispatch_next("tts",65,"handoff")

    def test_legacy(self):
        self.job.update(status="running", stage="tts", message="Chaining run: old")
        self.client.dispatch_next = Mock()
        maintain(self.client,self.drive,[self.item],False)
        self.client.dispatch_next.assert_called_once()
        self.drive._request.assert_not_called()

    def test_cleanup(self):
        self.assertEqual(identify(self.item), self.client.job_id)
        for changes in [dict(name="video.mp4"),dict(isAppAuthorized=False),dict(mimeType="video/mp4")]:
            self.assertIsNone(identify({**self.item,**changes}))
        for state in ["running","queued","awaiting_review","upload_failed_quota","failed"]:
            self.job.update(status=state)
            maintain(self.client,self.drive,[self.item],True)
        self.job.update(status="completed")
        maintain(self.client,self.drive,[dict(self.item,id="source"),dict(self.item,modifiedTime=datetime.now(timezone.utc).isoformat())],True)
        self.drive._request.assert_not_called()
        maintain(self.client,self.drive,[self.item],True)
        self.drive._request.assert_called_once()
        self.assertEqual(self.drive._request.call_args.kwargs["json"],{"trashed":True})

if __name__ == "__main__":
    unittest.main()

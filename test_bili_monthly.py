import io
import unittest
from unittest.mock import patch

import bili_monthly as app


def nav(balance):
    return {"code": 0, "data": {"isLogin": True, "mid": 7, "wallet": {"coupon_balance": balance}}}


EMPTY = {"code": 0, "data": {"list": []}}
OK = {"code": 0, "data": {"status": 4}}


class Notifications(unittest.TestCase):
    def run_case(self, replies, dry=False):
        cfg = {"charge_up_mid": 123, "cookies_path": "fake", "bark_key": "example"}
        with (patch.object(app, "load_config", return_value=cfg),
              patch.object(app, "load_cookies", return_value=("", {"bili_jct": "fake"})),
              patch.object(app, "http", side_effect=replies) as api,
              patch.object(app, "notify") as push,
              patch("sys.argv", ["test"] + (["--dry-run"] if dry else [])),
              patch("sys.stdout", new_callable=io.StringIO) as report,
              patch("sys.stderr", new_callable=io.StringIO),
              self.assertRaises(SystemExit)):
            app.main()
        self.assertEqual(len(replies), api.call_count)
        if any(isinstance(r, dict) and r.get("code") == -101 for r in replies):
            self.assertIn("重新登录", report.getvalue())
        return [call.args[1] for call in push.call_args_list]

    def test_verified(self):
        claim = {"code": 0, "data": {"list": [{"type": 1, "state": 0}]}}
        self.assertEqual(self.run_case([nav(0), claim, {"code": 0}, nav(5), OK, nav(0), EMPTY]),
                         ["B站充电成功"])

    def test_expired_after_verification(self):
        replies = [nav(5), EMPTY, nav(5), OK, nav(0), {"code": -101}]
        self.assertEqual(self.run_case(replies), ["B站 Cookie 已失效", "B站充电成功"])

    def test_expired(self):
        for prefix in ([], [nav(5)], [nav(5), EMPTY, nav(5)]):
            self.assertEqual(self.run_case(prefix + [{"code": -101}]), ["B站 Cookie 已失效"])

    def test_silent(self):
        start = [nav(5), EMPTY, nav(5)]
        for replies in ([TimeoutError()], [{"code": -412, "data": {"isLogin": False}}],
                        [nav(0), EMPTY], [nav(5), {"code": -500}],
                        [nav(5), EMPTY, TimeoutError()], start + [TimeoutError(), EMPTY],
                        start + [{"code": 0, "data": {"status": 1}}, EMPTY],
                        start + [OK, nav(5), EMPTY], start + [OK, nav(None), EMPTY],
                        start + [OK, TimeoutError(), EMPTY]):
            with self.subTest(replies=replies):
                self.assertEqual(self.run_case(replies), [])
        self.assertEqual(self.run_case([{"code": -101}], dry=True), [])
        self.assertEqual(self.run_case([nav(5), EMPTY, EMPTY], dry=True), [])

    def test_bark_error_redacted(self):
        with (patch.object(app.http_client, "HTTPSConnection") as conn,
              patch("sys.stderr", new_callable=io.StringIO) as log):
            conn.return_value.request.side_effect = OSError("private-example")
            app.notify({"bark_key": "private-example"}, "标题", "内容")
            self.assertNotIn("private-example", log.getvalue())
            self.assertIn("失败", log.getvalue())
            conn.return_value.request.assert_called_once()

"""Socket-disconnect regression checks. Run manually; no live server required."""
import unittest
from unittest.mock import Mock, patch
from http.server import BaseHTTPRequestHandler

from dashboard import Handler


class DashboardDisconnectTests(unittest.TestCase):
    def handler(self):
        handler = Handler.__new__(Handler)
        handler.send_response = Mock()
        handler.send_header = Mock()
        handler.end_headers = Mock()
        handler.wfile = Mock()
        handler.close_connection = False
        return handler

    def test_aborted_body_write_does_not_send_a_second_response(self):
        handler = self.handler()
        handler.wfile.write.side_effect = ConnectionAbortedError(10053, "Connection aborted")
        handler._json({"connected": True})
        handler._error("Any later error", 500)
        handler.send_response.assert_called_once_with(200)
        handler.wfile.write.assert_called_once()
        self.assertTrue(handler.close_connection)

    def test_disconnect_during_header_flush_is_handled(self):
        for error in (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            with self.subTest(error=error):
                handler = self.handler()
                handler.end_headers.side_effect = error("Client disconnected")
                handler._json({"connected": True})
                handler.wfile.write.assert_not_called()
                self.assertTrue(handler._client_disconnected)

    def test_normal_response_keeps_headers_and_json_body(self):
        handler = self.handler()
        handler._json({"ok": True})
        handler.send_response.assert_called_once_with(200)
        handler.send_header.assert_any_call("Content-Type", "application/json; charset=utf-8")
        handler.wfile.write.assert_called_once_with(b'{"ok": true}')
        self.assertFalse(handler.close_connection)

    def test_disconnect_during_request_read_does_not_escape(self):
        handler = self.handler()
        with patch.object(BaseHTTPRequestHandler, "handle_one_request", side_effect=ConnectionResetError()):
            handler.handle_one_request()
        self.assertTrue(handler.close_connection)

    def test_new_request_resets_response_state(self):
        handler = self.handler()
        handler._response_started = True
        handler._client_disconnected = True
        with patch.object(BaseHTTPRequestHandler, "handle_one_request"):
            handler.handle_one_request()
        self.assertFalse(handler._response_started)
        self.assertFalse(handler._client_disconnected)


if __name__ == "__main__":
    unittest.main()

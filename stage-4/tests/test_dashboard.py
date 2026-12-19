import io
import unittest
from html.parser import HTMLParser
from types import SimpleNamespace

from api import API
from app import Handler
from dashboard import CSP, HTML, PAGE


class DashboardParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = {}
        self.hidden_testids = set()
        self.options = []
        self.resources = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        inherited_hidden = self.stack[-1][1] if self.stack else False
        hidden = inherited_hidden or "hidden" in attributes
        testid = attributes.get("data-testid")
        if testid:
            self.elements.setdefault(testid, []).append((tag, attributes))
            if hidden:
                self.hidden_testids.add(testid)
        if tag == "option":
            self.options.append(attributes.get("value"))
        for name in ("src", "href"):
            if name in attributes:
                self.resources.append(attributes[name])
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append((tag, hidden))

    def handle_endtag(self, tag):
        if self.stack and self.stack[-1][0] == tag:
            self.stack.pop()


class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.parser = DashboardParser()
        self.parser.feed(PAGE)

    def test_unauthenticated_route_and_complete_static_surface(self):
        status, page = API(object()).dispatch("GET", "/dashboard", {}, b"")
        self.assertEqual(status, 200)
        self.assertIsInstance(page, HTML)
        required = {
            "dashboard-token", "dashboard-open", "dashboard-refresh", "dashboard-error",
            "summary-day", "summary-open-exposures", "summary-overdue",
            "summary-exploited-open", "summary-risk", "exposures-ecosystem", "exposures",
            "exposures-empty",
        }
        self.assertEqual(required - set(self.parser.elements), set())
        for testid in required:
            self.assertEqual(len(self.parser.elements[testid]), 1, testid)
        self.assertEqual(self.parser.elements["dashboard-token"][0][0], "input")
        self.assertEqual(self.parser.elements["dashboard-token"][0][1]["type"], "text")
        self.assertEqual(self.parser.elements["dashboard-open"][0][0], "button")
        self.assertEqual(self.parser.elements["dashboard-refresh"][0][0], "button")
        self.assertEqual(self.parser.elements["exposures-ecosystem"][0][0], "select")

    def test_initially_hidden_fleet_error_and_exact_ecosystems(self):
        initially_hidden = {
            "dashboard-error", "summary-day", "summary-open-exposures", "summary-overdue",
            "summary-exploited-open", "summary-risk", "exposures-ecosystem", "exposures",
            "exposures-empty",
        }
        self.assertTrue(initially_hidden <= self.parser.hidden_testids)
        self.assertEqual(self.parser.options, ["", "plain", "wren", "heron", "crane"])
        self.assertFalse(any(testid.startswith("exposure-") for testid in self.parser.elements))

    def test_page_has_no_cross_host_dependencies(self):
        self.assertEqual(self.parser.resources, [])
        self.assertNotIn("http://", PAGE)
        self.assertNotIn("https://", PAGE)
        self.assertNotIn("url(", PAGE)
        self.assertIn("connect-src 'self'", CSP)
        self.assertIn("default-src 'self'", CSP)

    def test_javascript_backslash_string_is_not_consumed_by_python(self):
        self.assertIn(r'else if (char === "\\")', PAGE)
        self.assertNotIn(r'else if (char === "\")', PAGE)

    def test_summary_script_lookups_resolve_to_elements(self):
        for testid in ("summary-day", "summary-open-exposures", "summary-overdue",
                       "summary-exploited-open", "summary-risk"):
            _tag, attributes = self.parser.elements[testid][0]
            self.assertEqual(attributes.get("id"), testid)

    def test_dynamic_rows_use_api_fields_limit_and_state_precedence(self):
        self.assertIn("exposureData.exposures.slice(0, 50).map(exposureRow)", PAGE)
        self.assertIn('row.setAttribute("data-testid", `exposure-${identity}`)', PAGE)
        self.assertIn('`exposure-${identity}-${name}`', PAGE)
        for suffix in ("package", "version", "due", "state"):
            self.assertIn(f'["{suffix}"', PAGE)
        self.assertIn('exposure.exploited ? "exploited" : (exposure.overdue ? "overdue" : "open")',
                      PAGE)
        self.assertIn('`${exposure.ecosystem} ${exposure.package}`', PAGE)
        self.assertIn('new URLSearchParams({limit: "50"})', PAGE)
        self.assertIn("if (controller) controller.abort()", PAGE)

    def test_empty_result_is_outside_rows_and_toggled_after_success(self):
        tag, attributes = self.parser.elements["exposures-empty"][0]
        self.assertEqual(tag, "p")
        self.assertEqual(attributes.get("id"), "exposures-empty")
        self.assertEqual(attributes.get("role"), "status")
        self.assertIn("hidden", attributes)
        rows_at = PAGE.index('<div id="exposures"')
        empty_at = PAGE.index('<p id="exposures-empty"')
        self.assertLess(PAGE.index("</div>", rows_at), empty_at)
        self.assertLess(empty_at, PAGE.index("</section>", rows_at))
        for snippet in (
                'const emptyBox = byId("exposures-empty");',
                "emptyBox.hidden = true;",
                'emptyBox.textContent = "";',
                "emptyBox.hidden = rows.length > 0;",
                '"No open exposures match the selected ecosystem."',
                "render(summary, exposureData, ecosystem);"):
            self.assertIn(snippet, PAGE)

    def test_html_response_metadata(self):
        handler = object.__new__(Handler)
        handler.path = "/dashboard"
        handler.command = "GET"
        handler.headers = {}
        handler.rfile = io.BytesIO()
        handler.wfile = io.BytesIO()
        handler.connection = SimpleNamespace(settimeout=lambda _value: None)
        handler.server = SimpleNamespace(
            api=SimpleNamespace(dispatch=lambda *_args: (200, HTML(PAGE))))
        handler.sent = {"headers": {}}
        handler.send_response = lambda status: handler.sent.update(status=status)
        handler.send_header = lambda name, value: handler.sent["headers"].update({name: value})
        handler.end_headers = lambda: None
        handler.close_connection = False
        handler._handle()
        self.assertEqual(handler.sent["status"], 200)
        self.assertEqual(handler.sent["headers"]["Content-Type"], "text/html; charset=utf-8")
        self.assertEqual(handler.sent["headers"]["Content-Security-Policy"], CSP)
        self.assertEqual(handler.sent["headers"]["X-Content-Type-Options"], "nosniff")
        self.assertEqual(handler.wfile.getvalue(), PAGE.encode("utf-8"))


if __name__ == "__main__":
    unittest.main()

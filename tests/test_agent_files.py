import os
import re
import unittest

from fbx_ccxt.client import Client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNIPPET = os.path.join(ROOT, "agents", "AGENTS-snippet.md")
SKILL = os.path.join(ROOT, "agents", "skill", "SKILL.md")
AGENTS_README = os.path.join(ROOT, "agents", "README.md")
REPO_README = os.path.join(ROOT, "README.md")

PILOT_ROUTES = {
    "/v1/backup-position": {"GET"},
    "/v1/balance": {"GET"},
    "/v1/book": {"GET"},
    "/v1/candles": {"GET"},
    "/v1/faucet": {"POST"},
    "/v1/feedback": {"POST"},
    "/v1/fills": {"GET"},
    "/v1/guest": {"DELETE", "POST"},
    "/v1/history": {"GET"},
    "/v1/leaderboard": {"GET"},
    "/v1/live": {"GET"},
    "/v1/markets": {"GET"},
    "/v1/orders": {"DELETE", "POST"},
    "/v1/orders/history": {"GET"},
    "/v1/orders/open": {"GET"},
    "/v1/orders/{id}": {"DELETE", "PATCH"},
    "/v1/status": {"GET"},
    "/v1/ticker": {"GET"},
    "/v1/trades": {"GET"},
}
PILOT_PAGES = {"/agents/", "/llms.txt", "/llms-full.txt", "/openapi.json", "/docs/quickstart/", "/challenge/"}
HOST = "https://pilot.fbatchex.com"


def read(path):
    with open(path, encoding="utf-8") as f:
        return f.read()


def method_path_mentions(text):
    return re.findall(r"\b(GET|POST|DELETE|PATCH)\s+(/v1/[A-Za-z0-9_/{}-]+)", text)


def curl_calls(text):
    calls = []
    for line in text.splitlines():
        if "curl" not in line:
            continue
        method = re.search(r"-X\s+([A-Z]+)", line)
        for url in re.findall(r"https://pilot\.fbatchex\.com(/v1/[A-Za-z0-9_/{}-]+)", line):
            calls.append((method.group(1) if method else "GET", url))
    return calls


def pilot_urls(text):
    return re.findall(r"https://pilot\.fbatchex\.com(/[^\s)`\"'>]*)", text)


class AgentFiles(unittest.TestCase):
    def test_the_snippet_is_under_25_lines_and_the_skill_under_120(self):
        self.assertLess(len(read(SNIPPET).splitlines()), 25)
        self.assertLess(len(read(SKILL).splitlines()), 120)

    def test_every_method_and_route_named_exists_in_the_pinned_pilot_route_list(self):
        for path in (SNIPPET, SKILL):
            text = read(path)
            found = method_path_mentions(text) + curl_calls(text)
            self.assertTrue(found, path)
            for method, route in found:
                self.assertIn(route, PILOT_ROUTES, f"{path}: {route}")
                self.assertIn(method, PILOT_ROUTES[route], f"{path}: {method} {route}")

    def test_the_snippet_names_the_three_calls(self):
        text = read(SNIPPET)
        routes = {route for _, route in method_path_mentions(text) + curl_calls(text)}
        self.assertTrue({"/v1/guest", "/v1/book"} <= routes)
        self.assertTrue("python3 examples/hello_fill.py" in text or "POST /v1/orders" in text)

    def test_every_pilot_page_linked_exists_and_carries_the_right_ref(self):
        for path, ref in ((SNIPPET, "agents-snippet"), (SKILL, "agent-skill")):
            urls = pilot_urls("\n".join(line for line in read(path).splitlines() if "-X POST" not in line))
            self.assertTrue(urls, path)
            for url in urls:
                route, _, query = url.partition("?")
                self.assertTrue(route in PILOT_PAGES or route.split("?")[0] in PILOT_ROUTES, f"{path}: {url}")
                self.assertIn(f"ref={ref}", query, f"{path}: {url}")

    def test_every_repo_file_and_client_method_named_exists(self):
        for path in (SNIPPET, SKILL, AGENTS_README):
            text = read(path)
            for rel in re.findall(r"\b((?:examples|agents|fbx_ccxt)/[A-Za-z0-9_./-]+\.(?:py|md))", text):
                self.assertTrue(os.path.exists(os.path.join(ROOT, rel)), f"{path}: {rel}")
            for name in re.findall(r"\bclient\.([a-z_]+)\(", text):
                self.assertTrue(hasattr(Client, name), f"{path}: client.{name}")

    def test_the_skill_front_matter_follows_the_agent_skills_format(self):
        text = read(SKILL)
        match = re.match(r"---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(match)
        fields = dict(re.findall(r"^([a-z-]+):\s*(.+)$", match.group(1), re.M))
        self.assertRegex(fields["name"], r"^[a-z0-9]+(-[a-z0-9]+)*$")
        self.assertLessEqual(len(fields["name"]), 64)
        self.assertTrue(0 < len(fields["description"]) <= 1024)
        self.assertIn("Use when", fields["description"])

    def test_both_files_say_pilot_and_test_money_only(self):
        for path in (SNIPPET, SKILL):
            text = read(path).lower()
            self.assertIn("pilot", text)
            self.assertIn("test money", text)

    def test_the_repo_readme_links_the_folder_on_its_first_screen(self):
        self.assertIn("For AI agents: see [agents/](agents/)", "\n".join(read(REPO_README).splitlines()[:12]))


if __name__ == "__main__":
    unittest.main()

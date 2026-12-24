import unittest

from scripts import t3_access_verify as access


class AccessTest(unittest.TestCase):
    def test_same_project_aliases_remain_separate(self):
        windows = {"A": ["WIN-A1", "WIN-A2"], "B": ["WIN-B1", "WIN-B2"]}
        mac = {"A": ["MAC-A1"], "B": ["MAC-B1"]}
        self.assertEqual(access.merge(windows, mac), {
            "windows": windows, "mac": mac,
        })
        for invalid in (windows, {"A": ["MAC-A1"]},
                        {"A": ["MAC-B1"], "B": ["MAC-B1"]},
                        {"A": ["MAC-A1", "MAC-A1"], "B": ["MAC-B1"]}):
            with self.assertRaises(ValueError):
                access.merge(windows, invalid)

    def test_fixture_pages_are_stable_and_require_all_six_seeds(self):
        windows = {"B": ["WIN-B2", "WIN-B1"], "A": ["WIN-A2", "WIN-A1"]}
        mac = {"B": ["MAC-B1"], "A": ["MAC-A1"]}
        combined = access.merge(windows, mac)
        for page, expected in [(2, ["WIN-B1", "WIN-B2"]), (1, ["WIN-A1", "WIN-A2"]),
                               (3, ["MAC-A1", "MAC-B1"]), (4, []), (2, ["WIN-B1", "WIN-B2"])]:
            self.assertEqual(access.fixture_page(combined, page), expected)
        with self.assertRaises(ValueError):
            access.fixture_page(combined, 0)
        windows["B"].remove("WIN-B2")
        with self.assertRaises(ValueError):
            access.fixture_page(access.merge(windows, mac), 1)

    def test_saved_link_requires_fresh_local_identity_before_and_after_show(self):
        link = "https://app.t3.codes/threads/local/mcp%3Aone"
        row = {"projectId": "p", "threadId": "mcp:one", "link": link}
        calls = []

        def client(*args):
            calls.append(args)
            if args[0] == "list":
                return [row]
            return {"thread": row, "messages": ["original"]}

        def reopen(environment="local", project="p", thread="mcp:one", url=link):
            return access.reopen(client, environment, project, thread, url)

        self.assertEqual(reopen()["messages"], ["original"])
        self.assertEqual(calls, [("list", "--project", "p"), ("show", "mcp:one")])
        calls.clear()
        for change in (dict(environment="other"), dict(project="other"),
                       dict(url=link.replace("%3A", ":")),
                       dict(thread="other"), dict(url=link + "?redirect"),
                       dict(url=link.replace("app.t3.codes", "other.example"))):
            with self.assertRaises(ValueError):
                reopen(**change)
        self.assertFalse(any(call[0] == "show" for call in calls))
        for key in row:
            with self.assertRaises(ValueError):
                access.reopen(lambda *args: [row] if args[0] == "list" else
                              {"thread": dict(row, **{key: "wrong"})},
                              "local", "p", "mcp:one", link)

    def test_even_tagged_questions_stay_in_t3(self):
        for count in (1, 0, None):
            for title in ("[ORDINARY WIN-A2] Pick a fruit?", "Which next?", "Approve?"):
                row = {"title": title, "pendingRequestCount": count}
                self.assertEqual(access.question_policy(row),
                                 {"action": "manual in T3", "permissions": "unknown",
                                  "pending": count})

    def test_snapshot_requires_every_saved_seed_and_exports_only_aliases(self):
        saved = {"A": ("p", {"WIN-A1": ("mcp:one", "https://app.t3.codes/threads/e/mcp%3Aone")}),
                 "B": ("q", {"WIN-B1": ("mcp:two", "https://app.t3.codes/threads/e/mcp%3Atwo")})}
        rows = [{"projectId": project, "threadId": tid, "link": url}
                for project, seeds in saved.values() for tid, url in seeds.values()]
        messages = ["WIN-A1 [ORDINARY WIN-A1]", "WIN-B1"]

        def client(action, *args):
            if action == "list":
                return [r for r in rows if r["projectId"] == args[-1]]
            i = 0 if args[0] == "mcp:one" else 1
            return {"thread": rows[i], "messages": [{"role": "user", "text": messages[i]}]}

        self.assertEqual(access.snapshot(client, "e", saved),
                         {"A": ["WIN-A1"], "B": ["WIN-B1"]})
        messages[1] = "WIN-A1"
        with self.assertRaises(ValueError):
            access.snapshot(client, "e", saved)
        rows.pop()
        with self.assertRaises(ValueError):
            access.snapshot(client, "e", saved)
